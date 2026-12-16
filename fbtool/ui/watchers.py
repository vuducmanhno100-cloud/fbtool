"""Bảng nhóm theo dõi + dialog thêm/sửa (per-account filter)."""
import tkinter as tk
from tkinter import messagebox, ttk

from .common import ago, scrolled_tree, sync_tree
from .dialogs import _Dialog


class WatchersView(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=6)
        self.app, self.svc = app, app.svc
        self.rows: dict[str, dict] = {}

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="+ Thêm nhóm", command=self.add_watcher).pack(side="left")
        ttk.Button(bar, text="Sửa", command=self.edit_selected).pack(side="left", padx=6)
        ttk.Button(bar, text="Xóa", command=self.delete_selected).pack(side="left")

        self.tree = scrolled_tree(self, [
            ("group", "Nhóm", 300, "w"),
            ("acc", "Acc", 120, "w"),
            ("interval", "Chu kỳ", 80, "center"),
            ("next", "Scan tới", 120, "w"),
            ("result", "Kết quả lần trước", 300, "w"),
            ("enabled", "Bật", 50, "center"),
        ], height=8)
        self.tree.container.pack(fill="both", expand=True)

    def refresh(self, account=None):
        list_ = self.svc.watchers(account=account)
        self.rows = {str(w["id"]): w for w in list_}
        out = []
        for w in list_:
            url = w["group_url"].replace("https://www.facebook.com", "").replace("https://facebook.com", "")
            out.append((str(w["id"]), (
                url, self.svc.label(w["account"]),
                f"{w['interval_minutes']}p",
                ago(w["next_scan_at"]) if w["enabled"] else "—",
                w["last_scan_result"] or "—",
                "✓" if w["enabled"] else "",
            ), ()))
        sync_tree(self.tree, out)

    def _selected(self):
        sel = self.tree.selection()
        return self.rows.get(sel[0]) if sel else None

    def add_watcher(self):
        WatcherDialog(self, self, None, default_account=self.app.current_account)

    def edit_selected(self):
        w = self._selected()
        if w:
            WatcherDialog(self, self, w)

    def delete_selected(self):
        w = self._selected()
        if not w:
            return
        if not messagebox.askyesno("Xóa nhóm", "Xóa nhóm này khỏi danh sách theo dõi?", parent=self):
            return
        self.app.runner.run(self.svc.delete_watcher(w["id"]), lambda _r: self.app.refresh_soon())


class WatcherDialog(_Dialog):
    def __init__(self, parent, view: WatchersView, watcher: dict | None, default_account: str | None = None):
        super().__init__(parent, "Sửa nhóm" if watcher else "Thêm nhóm")
        self.view, self.watcher = view, watcher
        b = self.body
        b.columnconfigure(1, weight=1)

        ttk.Label(b, text="Link nhóm:").grid(row=0, column=0, sticky="w")
        self.url = ttk.Entry(b, width=60)
        self.url.grid(row=0, column=1, sticky="we", pady=4)
        if watcher:
            self.url.insert(0, watcher["group_url"])

        ttk.Label(b, text="Tài khoản:").grid(row=1, column=0, sticky="w")
        self.acc = ttk.Combobox(b, state="readonly", width=30,
                                values=[a["account"] for a in view.svc.accounts()])
        self.acc.grid(row=1, column=1, sticky="w", pady=4)
        if watcher:
            self.acc.set(watcher["account"])
        elif default_account:
            self.acc.set(default_account)
        elif view.svc.accounts():
            self.acc.current(0)

        ttk.Label(b, text="Chu kỳ (phút):").grid(row=2, column=0, sticky="w")
        self.interval = ttk.Spinbox(b, from_=5, to=1440, increment=5, width=10)
        self.interval.grid(row=2, column=1, sticky="w", pady=4)
        self.interval.set(watcher["interval_minutes"] if watcher else 30)

        ttk.Label(b, text="Scroll mỗi scan:").grid(row=3, column=0, sticky="w")
        self.scrolls = ttk.Spinbox(b, from_=1, to=20, width=10)
        self.scrolls.grid(row=3, column=1, sticky="w", pady=4)
        self.scrolls.set(watcher["max_scrolls"] if watcher else 5)

        self.enabled = tk.BooleanVar(value=watcher["enabled"] if watcher else True)
        ttk.Checkbutton(b, text="Bật", variable=self.enabled).grid(row=4, column=0, sticky="w", pady=8)

        bar = ttk.Frame(b)
        bar.grid(row=5, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(bar, text="Lưu", command=self._save, default="active").pack(side="right")
        ttk.Button(bar, text="Hủy", command=self.destroy).pack(side="right", padx=6)
        self.present()

    def _save(self):
        try:
            self.view.app.runner.run(
                self.view.svc.save_watcher(
                    self.watcher["id"] if self.watcher else None,
                    self.url.get(), self.acc.get(),
                    int(self.interval.get()), int(self.scrolls.get()),
                    self.enabled.get(),
                ),
                lambda _r: (self.destroy(), self.view.app.refresh_soon()),
                parent=self,
            )
        except Exception as e:
            messagebox.showwarning("Nhóm", str(e), parent=self)