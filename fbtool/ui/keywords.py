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
        self.menu.add_command(label="Sửa", command=self._edit_selected)
        self.menu.add_command(label="Bật / Tắt", command=self._toggle_selected)
        self.menu.add_command(label="Xóa", command=self._delete_selected)

        self._entry = None
        self._edit_iid = None
        self._edit_col = None

    # ------------------------------------------------------------ dữ liệu
    def refresh(self):
        self.rows = self.svc.keywords()
        self.tree.delete(*self.tree.get_children())
        for k in self.rows:
            self.tree.insert(
                "", "end", iid=str(k["id"]),
                values=(k["keyword"], k["comment_text"].replace("\n", " "),
                        k["priority"], "✓" if k["enabled"] else ""),
            )

    def _selected(self):
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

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
        x, y, w, h = self.tree.bbox(iid, col_name)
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

    def _commit_edit(self):
        if not self._editing or not self._entry:
            return
        new = self._entry.get().strip()
        iid, col = self._edit_iid, self._edit_col
        self._cancel_edit()
        kid = int(iid)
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
                vals = {col: new}
                self.app.runner.run(
                    self.svc.save_keyword(kid, vals.get("keyword", row["keyword"]),
                                          vals.get("comment", row["comment_text"]),
                                          priority=row["priority"], enabled=bool(row["enabled"])),
                    lambda _r: self.refresh(),
                )
        except ValueError:
            messagebox.showwarning("Ưu tiên", "Ưu tiên phải là số nguyên.", parent=self)

    def _cancel_edit(self):
        self._editing = False
        self._edit_iid = self._edit_col = None
        if self._entry:
            self._entry.destroy()
            self._entry = None

    # ------------------------------------------------------------ thao tác
    def add_row(self):
        self._start_new_row()

    def _start_new_row(self):
        # dòng trống cuối bảng
        iid = f"new_{len(self.tree.get_children())}"
        self.tree.insert("", "end", iid=iid, values=("", "", 0, "✓"))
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
        if iid:
            self.tree.selection_set(iid)
            self.menu.tk_popup(e.x_root, e.y_root)