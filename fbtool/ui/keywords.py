"""Bảng từ khóa → comment (per-account), sửa trực tiếp trên bảng (inline edit).

Keyword = các từ đơn cách nhau bằng space. VD "thất lạc mèo trắng nhà".
Match: keyword >= 4 từ → bài phải chứa >= 4 từ; < 4 từ → bài phải chứa TẤT CẢ."""
import tkinter as tk
from tkinter import messagebox, ttk


class KeywordsView(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=6)
        self.app, self.svc = app, app.svc
        self.rows: list[dict] = []
        self._editing = False
        self._account: str | None = None

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 6))
        self.add_btn = ttk.Button(bar, text="+ Thêm từ khóa", command=self.add_row)
        self.add_btn.pack(side="left")
        ttk.Label(bar, text="Nhập các từ cách nhau bằng dấu cách. VD: thất lạc mèo trắng nhà "
                            "(≥ 4 từ match, hoặc tất cả nếu < 4 từ).",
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
    def refresh(self, account: str | None = None):
        # Đổi acc khi đang sửa dở → hủy edit (tránh lưu nhầm vào acc mới).
        if account != self._account and self._editing:
            self._cancel_edit()
        self._account = account
        if self._editing:
            return
        self.rows = self.svc.keywords(account=account)
        wanted = {str(k["id"]) for k in self.rows}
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
            return None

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
        self._editing = False
        self._edit_iid = self._edit_col = None
        if self._entry:
            self._entry.destroy()
            self._entry = None

    def _cancel_edit(self):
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
                self.tree.item(iid, values=(keyword, comment, pri, "✓"))
                return
            try:
                pri_int = int(pri)
            except (ValueError, TypeError):
                pri_int = 0

            def saved(_r, row_iid=iid):
                if self.tree.exists(row_iid):
                    self.tree.delete(row_iid)
                self.refresh(account=self._account)

            account = self._account or self.app.current_account
            self.app.runner.run(
                self.svc.save_keyword(None, keyword, comment, pri_int, True, account=account),
                saved,
            )
            return

        try:
            kid = int(iid)
        except ValueError:
            return
        row = next((k for k in self.rows if k["id"] == kid), None)
        if not row:
            return
        try:
            if col == "priority":
                val = int(new)
                self.app.runner.run(
                    self.svc.save_keyword(kid, row["keyword"], row["comment_text"],
                                          priority=val, enabled=bool(row["enabled"])),
                    lambda _r: self.refresh(account=self._account),
                )
            elif col in ("keyword", "comment"):
                self.app.runner.run(
                    self.svc.save_keyword(kid,
                                          new if col == "keyword" else row["keyword"],
                                          new if col == "comment" else row["comment_text"],
                                          priority=row["priority"], enabled=bool(row["enabled"])),
                    lambda _r: self.refresh(account=self._account),
                )
        except ValueError:
            messagebox.showwarning("Ưu tiên", "Ưu tiên phải là số nguyên.", parent=self)

    # ------------------------------------------------------------ thao tác
    def add_row(self):
        self._start_new_row()

    def _start_new_row(self):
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
            lambda _r: self.refresh(account=self._account),
        )

    def _delete_selected(self):
        kid = self._selected()
        if not kid:
            return
        if not messagebox.askyesno("Xóa từ khóa", "Xóa từ khóa này?", parent=self):
            return
        self.app.runner.run(self.svc.delete_keyword(kid),
                            lambda _r: self.refresh(account=self._account))

    def _popup(self, e):
        iid = self.tree.identify_row(e.y)
        if not iid:
            return
        if self._editing:
            self._cancel_edit()
        self.tree.selection_set(iid)
        self.menu.delete(0, "end")
        if iid.startswith("new_"):
            self.menu.add_command(label="Hủy dòng này", command=lambda: self.tree.delete(iid))
        else:
            self.menu.add_command(label="Sửa", command=self._edit_selected)
            self.menu.add_command(label="Bật / Tắt", command=self._toggle_selected)
            self.menu.add_command(label="Xóa", command=self._delete_selected)
        self.menu.tk_popup(e.x_root, e.y_root)