"""Khung gửi comment: 1 nội dung, chọn 1 hoặc nhiều tài khoản cùng đăng."""
import tkinter as tk
from tkinter import messagebox, ttk

PER_ROW = 4


class ComposeView(ttk.LabelFrame):
    def __init__(self, parent, app):
        super().__init__(parent, text="Gửi comment", padding=8)
        self.app, self.svc = app, app.svc
        self.columnconfigure(1, weight=1)
        self.vars: dict[str, tk.BooleanVar] = {}
        self._shown: list[tuple[str, str]] = []

        ttk.Label(self, text="Đăng bằng").grid(row=0, column=0, sticky="nw", padx=(0, 8), pady=(2, 0))
        self.acc_box = ttk.Frame(self)
        self.acc_box.grid(row=0, column=1, sticky="we")
        self.all_var = tk.BooleanVar(value=False)
        ttk.Label(self, text="Link bài / reel").grid(row=1, column=0, sticky="w", padx=(0, 8))
        self.url = ttk.Entry(self)
        self.url.grid(row=1, column=1, sticky="we", pady=(6, 2))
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
        self.hint = ttk.Label(bar, text="", style="Muted.TLabel")
        self.hint.pack(side="left")
        for w in (self.url, self.text):
            w.bind("<Control-Return>", lambda _e: (self.send(), "break")[1])

    # ------------------------------------------------------------ danh sách acc
    def refresh(self, accs: list[dict]):
        usable = [(a["account"], a["label"]) for a in accs if not a["blocked"]]
        if usable != self._shown:
            self._rebuild(usable)
        self._update_hint()

    def _rebuild(self, usable):
        prev = {acc for acc, v in self.vars.items() if v.get()}
        first_time = not self._shown and not self.vars
        for w in self.acc_box.winfo_children():
            w.destroy()
        self._shown, self.vars = usable, {}
        if not usable:
            ttk.Label(self.acc_box, text="Chưa có tài khoản nào sẵn sàng", style="Muted.TLabel").grid(row=0, column=0)
            return
        for i, (acc, label) in enumerate(usable):
            v = tk.BooleanVar(value=acc in prev or (first_time and i == 0))
            self.vars[acc] = v
            ttk.Checkbutton(self.acc_box, text=label, variable=v, command=self._on_pick).grid(
                row=i // PER_ROW, column=i % PER_ROW, sticky="w", padx=(0, 14))
        if len(usable) > 1:
            ttk.Checkbutton(self.acc_box, text="Tất cả", variable=self.all_var, command=self._toggle_all).grid(
                row=0, column=PER_ROW, sticky="w")
        self._on_pick()

    def _toggle_all(self):
        for v in self.vars.values():
            v.set(self.all_var.get())
        self._update_hint()

    def _on_pick(self):
        self.all_var.set(bool(self.vars) and all(v.get() for v in self.vars.values()))
        self._update_hint()

    def selected(self) -> list[str]:
        return [acc for acc, v in self.vars.items() if v.get()]

    def _update_hint(self):
        n = len(self.selected())
        self.hint.configure(text=f"Sẽ tạo {n} job (mỗi tài khoản 1 job)" if n > 1 else
                            "Dán comment đã viết sẵn. Xuống dòng bằng Enter.")

    # ------------------------------------------------------------ gửi
    def send(self, accounts: list[str] | None = None, force=False):
        accounts = accounts or self.selected()
        url, text = self.url.get().strip(), self.text.get("1.0", "end").strip()
        if not accounts:
            messagebox.showwarning("Gửi comment", "Chọn ít nhất 1 tài khoản.", parent=self)
            return
        labels = self.svc.labels()
        self.send_btn.state(["disabled"])

        def done(res):
            self.send_btn.state(["!disabled"])
            if res["created"]:
                self.app.flash(f"Đã tạo {len(res['created'])} job: " +
                               ", ".join(labels.get(a, a) for a, _ in res["created"]))
                self.app.refresh_soon()
            if res["errors"]:
                messagebox.showwarning("Không tạo được job", "\n".join(e for _, e in res["errors"]), parent=self)
            if res["duplicates"]:
                if messagebox.askyesno("Có thể trùng comment", "\n".join(e for _, e in res["duplicates"]) +
                                       "\n\nVẫn gửi cho các tài khoản này?", parent=self):
                    self.send([a for a, _ in res["duplicates"]], force=True)
                    return
            if res["created"] and not res["duplicates"] and not res["errors"]:
                self.url.delete(0, "end")
                self.text.delete("1.0", "end")

        def err(_e):
            self.send_btn.state(["!disabled"])
            return False
        self.app.runner.run(self.svc.create_jobs(accounts, url, text, force=force), done, err)
