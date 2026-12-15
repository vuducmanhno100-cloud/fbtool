"""Bảng từ khóa → comment, sửa trực tiếp trên bảng (inline edit)."""
import tkinter as tk
from tkinter import messagebox, ttk


class KeywordsView(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=6)
        self.app, self.svc = app, app.svc
        self.rows: list[dict] = []
        self._editing = False

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 6))
        self.add_btn = ttk.Button(bar, text="+ Thêm từ khóa", command=self.add_row)
        self.add_btn.pack(side="left")
        ttk.Label(bar, text="Nhấp đúp vào ô để sửa. Enter để lưu, Esc để hủy.",
                  style="Muted.TLabel").pack(side="left", padx=10)

        self.tree = ttk.Treeview(
            self,
            columns=("keyword", "comment", "priority", "enabled"),
            show="headings",
            height=12,
        )
        for col, text, w, anchor in [
            ("keyword", "Từ khóa", 220, "w"),
            ("comment", "Comment", 500, "w"),
            ("priority", "Ưu tiên", 80, "center"),
            ("enabled", "Bật", 60, "center"),
        ]:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=w, anchor=anchor)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", self._on_double_click)
        self.tree.bind("<Button-3>", self._popup)

        self.menu = tk.Menu(self, tearoff=False)
        self._entry = None
        self._edit_iid = None
        self._edit_col = None

    # ------------------------------------------------------------ dữ liệu
    def refresh(self):
        # Vòng làm mới của MainWindow chạy ~2 giây/lần. Nếu đang sửa trực tiếp mà xóa/insert lại
        # Treeview thì dòng đang nhập (nhất là dòng "new_N" chưa lưu) biến mất => không thêm được từ khóa.
        if self._editing:
            return
        self.rows = self.svc.keywords()
        wanted = {str(k["id"]) for k in self.rows}
        # Xóa row đã lưu không còn trong DB, nhưng giữ các row "new_N" người dùng đang nhập dở.
        for iid in self.tree.get_children():
            if not iid.startswith("new_") and iid not in wanted:
                self.tree.delete(iid)
        for idx, k in enumerate(self.rows):
            iid = str(k["id"])
            values = (k["keyword"], k["comment_text"].replace("\n", " "),
                      k["priority"], "✓" if k["enabled"] else "")
            if self.tree.exists(iid):
                if tuple(self.tree.item(iid, "values")) != tuple(str(v) for v in values):
                    self.tree.item(iid, values=values)
                if self.tree.index(iid) != idx:
                    self.tree.move(iid, "", idx)
            else:
                self.tree.insert("", idx, iid=iid, values=values)

    def _selected(self):
        sel = self.tree.selection()
        if not sel:
            return None
        try:
            return int(sel[0])
        except ValueError:
            return None  # row "new_N" chưa lưu → không phải id hợp lệ

    # ------------------------------------------------------------ inline edit
    def _on_double_click(self, event):
        if self._editing:
            return
        iid = self.tree.identify_row(event.y)
        col = self.tree.identify_column(event.x)
        if not iid or col == "#0":
            return
        col_name = self.tree["columns"][int(col[1:]) - 1]
        self._start_edit(iid, col_name)

    def _start_edit(self, iid, col_name):
        if col_name not in ("keyword", "comment", "priority"):
            return
        # row có thể đang off-screen → bbox() rỗng → đưa vào view trước
        self.tree.see(iid)
        self.tree.update_idletasks()
        bbox = self.tree.bbox(iid, col_name)
        if not bbox:
            return
        x, y, w, h = bbox
        if not w:
            return
        value = self.tree.set(iid, col_name)
        self._editing = True
        self._edit_iid, self._edit_col = iid, col_name
        self._entry = ttk.Entry(self.tree)
        self._entry.place(x=x, y=y, width=w, height=h)
        self._entry.insert(0, value)
        self._entry.select_range(0, "end")
        self._entry.focus_set()
        self._entry.bind("<Return>", lambda _e: self._commit_edit())
        self._entry.bind("<Escape>", lambda _e: self._cancel_edit())
        self._entry.bind("<FocusOut>", lambda _e: self._commit_edit())

    def _destroy_entry(self):
        """Chỉ dọn widget Entry — không đụng row trong tree."""
        self._editing = False
        self._edit_iid = self._edit_col = None
        if self._entry:
            self._entry.destroy()
            self._entry = None

    def _cancel_edit(self):
        """Esc: dọn Entry; nếu là row mới (chưa lưu) thì xóa luôn row."""
        iid = self._edit_iid
        self._destroy_entry()
        if iid and iid.startswith("new_") and self.tree.exists(iid):
            self.tree.delete(iid)

    def _commit_edit(self):
        if not self._editing or not self._entry:
            return
        new = self._entry.get().strip()
        iid, col = self._edit_iid, self._edit_col
        self._destroy_entry()
        if not self.tree.exists(iid):
            return

        # ── NEW ROW (iid = "new_N") ──
        if iid.startswith("new_"):
            vals = self.tree.item(iid, "values")
            keyword = (vals[0] or "").strip()
            comment = (vals[1] or "").strip()
            pri = vals[2]
            if col == "keyword":
                keyword = new
            elif col == "comment":
                comment = new
            elif col == "priority":
                pri = new
            if not keyword or not comment:
                # thiếu field → lưu lại giá trị vào tree, chờ user sửa cột còn lại
                self.tree.item(iid, values=(keyword, comment, pri, "✓"))
                return
            try:
                pri_int = int(pri)
            except (ValueError, TypeError):
                pri_int = 0

            def saved(_r, row_iid=iid):
                if self.tree.exists(row_iid):
                    self.tree.delete(row_iid)
                self.refresh()

            self.app.runner.run(
                self.svc.save_keyword(None, keyword, comment, pri_int, True),
                saved,
            )
            return

        # ── EDIT EXISTING ──
        try:
            kid = int(iid)
        except ValueError:
            return  # không phải id hợp lệ, bỏ qua
        row = next((k for k in self.rows if k["id"] == kid), None)
        if not row:
            return
        try:
            if col == "priority":
                val = int(new)
                self.app.runner.run(
                    self.svc.save_keyword(kid, row["keyword"], row["comment_text"],
                                          priority=val, enabled=bool(row["enabled"])),
                    lambda _r: self.refresh(),
                )
            elif col in ("keyword", "comment"):
                self.app.runner.run(
                    self.svc.save_keyword(kid,
                                          new if col == "keyword" else row["keyword"],
                                          new if col == "comment" else row["comment_text"],
                                          priority=row["priority"], enabled=bool(row["enabled"])),
                    lambda _r: self.refresh(),
                )
        except ValueError:
            messagebox.showwarning("Ưu tiên", "Ưu tiên phải là số nguyên.", parent=self)

    # ------------------------------------------------------------ thao tác
    def add_row(self):
        self._start_new_row()

    def _start_new_row(self):
        # tìm iid "new_N" chưa tồn tại (tránh trùng khi user mở nhiều row chưa lưu)
        n = len(self.tree.get_children())
        while self.tree.exists(f"new_{n}"):
            n += 1
        iid = f"new_{n}"
        self.tree.insert("", "end", iid=iid, values=("", "", 0, "✓"))
        self.tree.see(iid)
        self.tree.update_idletasks()
        self._start_edit(iid, "keyword")

    def _edit_selected(self):
        kid = self._selected()
        if kid:
            self._start_edit(str(kid), "keyword")

    def _toggle_selected(self):
        kid = self._selected()
        if not kid:
            return
        row = next((k for k in self.rows if k["id"] == kid), None)
        if not row:
            return
        self.app.runner.run(
            self.svc.save_keyword(kid, row["keyword"], row["comment_text"],
                                  priority=row["priority"], enabled=not row["enabled"]),
            lambda _r: self.refresh(),
        )

    def _delete_selected(self):
        kid = self._selected()
        if not kid:
            return
        if not messagebox.askyesno("Xóa từ khóa", "Xóa từ khóa này?", parent=self):
            return
        self.app.runner.run(self.svc.delete_keyword(kid), lambda _r: self.refresh())

    def _popup(self, e):
        iid = self.tree.identify_row(e.y)
        if not iid:
            return
        if self._editing:
            self._cancel_edit()
        self.tree.selection_set(iid)
        # rebuild menu theo context (new_ row không có Sửa/Bật/Xóa hợp lệ)
        self.menu.delete(0, "end")
        if iid.startswith("new_"):
            self.menu.add_command(label="Hủy dòng này", command=lambda: self.tree.delete(iid))
        else:
            self.menu.add_command(label="Sửa", command=self._edit_selected)
            self.menu.add_command(label="Bật / Tắt", command=self._toggle_selected)
            self.menu.add_command(label="Xóa", command=self._delete_selected)
        self.menu.tk_popup(e.x_root, e.y_root)
