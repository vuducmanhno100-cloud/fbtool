"""Nhật ký sự kiện (đọc tăng dần từ bảng events) + checkbox filter theo acc."""
import tkinter as tk
from tkinter import ttk

from .common import COLORS
from .dialogs import ImageViewer

MAX_LINES = 1500


class LogView(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=6)
        self.app = app
        self._filter_cb = None

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 4))
        self.filter_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Chỉ hiện acc đang chọn", variable=self.filter_var,
                        command=self._on_filter_change).pack(side="left")
        self._hint = ttk.Label(bar, text="(bỏ chọn để xem tất cả acc)", style="Muted.TLabel")
        self._hint.pack(side="left", padx=8)

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.text = tk.Text(body, wrap="word", state="disabled", relief="flat", height=10,
                            font=("Consolas", 9) if app.is_windows else None)
        sb = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        self.text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.text.tag_configure("warn", foreground=COLORS["warn"])
        self.text.tag_configure("error", foreground=COLORS["err"])
        self.text.tag_configure("time", foreground=COLORS["muted"])
        self.text.tag_configure("shot", foreground=COLORS["link"], underline=True)
        self.text.tag_bind("shot", "<Enter>", lambda _e: self.text.configure(cursor="hand2"))
        self.text.tag_bind("shot", "<Leave>", lambda _e: self.text.configure(cursor=""))
        self._n = 0

    def set_on_filter_change(self, cb):
        self._filter_cb = cb

    def filter_by_account(self) -> bool:
        return self.filter_var.get()

    def _on_filter_change(self):
        if self._filter_cb:
            self._filter_cb()

    def clear(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self._n = 0

    def append(self, rows: list[dict]):
        if not rows:
            return
        at_bottom = self.text.yview()[1] > 0.98
        self.text.configure(state="normal")
        for e in rows:
            acc = self.app.labels.get(e["account"], e["account"]) if e["account"] else None
            who = " ".join(p for p in (acc, f"job #{e['job_id']}" if e["job_id"] else None) if p)
            self.text.insert("end", f"[{e['created_at'][5:16]}] ", ("time",))
            self.text.insert("end", (who + ": " if who else "") + e["message"], (e["level"],))
            if e["screenshot"]:
                self._n += 1
                tag = f"shot{self._n}"
                self.text.insert("end", "  [ảnh]", ("shot", tag))
                self.text.tag_bind(tag, "<Button-1>", lambda _e, f=e["screenshot"]: ImageViewer(self, f))
            self.text.insert("end", "\n")
        lines = int(self.text.index("end-1c").split(".")[0])
        if lines > MAX_LINES:
            self.text.delete("1.0", f"{lines - MAX_LINES}.0")
        self.text.configure(state="disabled")
        if at_bottom:
            self.text.see("end")