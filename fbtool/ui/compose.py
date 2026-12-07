"""Khung gửi comment."""
import tkinter as tk
from tkinter import messagebox, ttk

from ..core.service import ServiceError


class ComposeView(ttk.LabelFrame):
    def __init__(self, parent, app):
        super().__init__(parent, text="Gửi comment", padding=8)
        self.app, self.svc = app, app.svc
        self.columnconfigure(1, weight=1)

        ttk.Label(self, text="Tài khoản").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.acc = ttk.Combobox(self, state="readonly", width=24)
        self.acc.grid(row=0, column=1, sticky="w", pady=2)
        ttk.Label(self, text="Link bài viết").grid(row=1, column=0, sticky="w", padx=(0, 8))
        self.url = ttk.Entry(self)
        self.url.grid(row=1, column=1, sticky="we", pady=2)
        ttk.Label(self, text="Nội dung").grid(row=2, column=0, sticky="nw", padx=(0, 8), pady=(4, 0))
        box = ttk.Frame(self)
        box.grid(row=2, column=1, sticky="nsew", pady=(4, 0))
        self.text = tk.Text(box, height=4, wrap="word", undo=True, relief="solid", borderwidth=1, font="TkTextFont")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        self.text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.rowconfigure(2, weight=1)

        bar = ttk.Frame(self)
        bar.grid(row=3, column=1, sticky="we", pady=(6, 0))
        self.send_btn = ttk.Button(bar, text="Gửi  (Ctrl+Enter)", command=self.send)
        self.send_btn.pack(side="right")
        ttk.Label(bar, text="Dán comment đã viết sẵn. Xuống dòng bằng Enter.", style="Muted.TLabel").pack(side="left")
        for w in (self.url, self.text, self.acc):
            w.bind("<Control-Return>", lambda _e: (self.send(), "break")[1])

    def refresh(self, accs: list[dict]):
        names = [a["account"] for a in accs if not a["blocked"]]
        if list(self.acc["values"]) != names:
            self.acc["values"] = names
        if self.acc.get() not in names:
            self.acc.set(names[0] if names else "")

    def send(self, force=False):
        acc, url, text = self.acc.get(), self.url.get().strip(), self.text.get("1.0", "end").strip()
        if not acc:
            messagebox.showwarning("Gửi comment", "Chưa có tài khoản nào sẵn sàng.", parent=self)
            return
        self.send_btn.state(["disabled"])

        def ok(job_id):
            self.send_btn.state(["!disabled"])
            self.url.delete(0, "end")
            self.text.delete("1.0", "end")
            self.app.flash(f"Đã tạo job #{job_id} cho {acc}")
            self.app.refresh_soon()

        def err(e):
            self.send_btn.state(["!disabled"])
            if isinstance(e, ServiceError) and e.code == "duplicate":
                if messagebox.askyesno("Có thể trùng comment", f"{e}\n\nVẫn gửi?", parent=self):
                    self.send(force=True)
                return True
            return False
        self.app.runner.run(self.svc.create_job(acc, url, text, force=force), ok, err)
