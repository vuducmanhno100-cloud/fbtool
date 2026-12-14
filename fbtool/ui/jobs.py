"""Bảng job + thao tác hủy / gửi lại / đánh dấu đã đăng."""
import tkinter as tk
from tkinter import messagebox, ttk

from .. import winutil
from .common import COLORS, JOB_LABEL, one_line, scrolled_tree, sync_tree
from .dialogs import ImageViewer, JobDetailDialog

FILTERS = [("Tất cả", None)] + [(v, k) for k, v in JOB_LABEL.items()]


class JobsView(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=6)
        self.app, self.svc = app, app.svc
        self.rows: dict[str, dict] = {}
        self.labels: dict[str, str] = {}

        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 6))
        ttk.Label(top, text="Lọc:").pack(side="left")
        self.filter = ttk.Combobox(top, state="readonly", width=14, values=[f[0] for f in FILTERS])
        self.filter.current(0)
        self.filter.pack(side="left", padx=(4, 12))
        self.filter.bind("<<ComboboxSelected>>", lambda _e: self.app.refresh_soon())
        self.buttons = {}
        for key, text in [("cancel", "Hủy"), ("resend", "Gửi lại"), ("done", "Đánh dấu đã đăng"),
                          ("post", "Mở bài / reel"), ("shot", "Xem ảnh"), ("detail", "Chi tiết")]:
            self.buttons[key] = ttk.Button(top, text=text, command=lambda k=key: self.action(k))
            self.buttons[key].pack(side="left", padx=(0, 4))

        self.tree = scrolled_tree(self, [
            ("id", "#", 55, "e"), ("time", "Giờ", 60, "center"), ("acc", "Tài khoản", 170, "w"),
            ("status", "Trạng thái", 200, "w"), ("text", "Nội dung", 360, "w"), ("info", "Lỗi / bước", 360, "w")],
            height=10)
        self.tree.container.pack(fill="both", expand=True)
        self.tree.tag_configure("done", foreground=COLORS["ok"])
        self.tree.tag_configure("failed", foreground=COLORS["err"])
        self.tree.tag_configure("uncertain", background=COLORS["uncertain_bg"])
        self.tree.tag_configure("cancelled", foreground=COLORS["muted"])
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._update_buttons())
        self.tree.bind("<Double-1>", lambda _e: self.action("detail"))
        self.menu = tk.Menu(self, tearoff=False)
        for key, text in [("detail", "Chi tiết"), ("post", "Mở bài / reel"), ("shot", "Xem ảnh"), ("cancel", "Hủy"),
                          ("resend", "Gửi lại"), ("done", "Đánh dấu đã đăng")]:
            self.menu.add_command(label=text, command=lambda k=key: self.action(k))
        self.tree.bind("<Button-3>", self._popup)
        self._update_buttons()

    def refresh(self, jobs: list[dict], labels: dict[str, str]):
        self.labels = labels
        status = FILTERS[self.filter.current()][1]
        if status:
            jobs = [j for j in jobs if j["status"] == status]
        self.rows = {str(j["id"]): j for j in jobs}
        out = []
        for j in jobs:
            st = JOB_LABEL.get(j["status"], j["status"])
            if j["status"] in ("done", "uncertain"):
                vis = j["visibility"]
                if vis == "pending" and j.get("verify_at"):
                    st += f" · kiểm tra từ {j['verify_at'][11:16]}"
                elif vis == "checking":
                    st += " · đang kiểm tra"
                elif vis == "suspect":
                    st += " · nghi bị ẩn"
                elif vis == "hidden":
                    st += " · bị ẩn ⚠"
                elif vis == "visible":
                    st += " ✓"
            info = j["step"] if j["status"] == "running" else (j["error"] or "")
            if j["attempts"]:
                info = f"[thử lại {j['attempts']}] {info}"
            out.append((str(j["id"]), (
                j["id"], j["created_at"][11:16], labels.get(j["account"], j["account"]), st,
                one_line(j["comment_text"]), one_line(info, 200)), (j["status"],)))
        sync_tree(self.tree, out)
        self._update_buttons()

    def selected(self) -> dict | None:
        sel = self.tree.selection()
        return self.rows.get(sel[0]) if sel else None

    def _update_buttons(self):
        j = self.selected()
        s = j["status"] if j else None
        state = {"cancel": s == "queued", "resend": s in ("failed", "uncertain", "cancelled"), "done": s == "uncertain",
                 "post": bool(j), "shot": bool(j and j["screenshot"]), "detail": bool(j)}
        for k, b in self.buttons.items():
            b.state(["!disabled"] if state[k] else ["disabled"])
        for i, k in enumerate(["detail", "post", "shot", "cancel", "resend", "done"]):
            self.menu.entryconfigure(i, state="normal" if state[k] else "disabled")

    def _popup(self, e):
        iid = self.tree.identify_row(e.y)
        if iid:
            self.tree.selection_set(iid)
            self.menu.tk_popup(e.x_root, e.y_root)

    def action(self, key):
        j = self.selected()
        if not j:
            return
        jid, run = j["id"], self.app.runner.run
        if key == "cancel":
            run(self.svc.cancel_job(jid), lambda _r: self.app.flash(f"Đã hủy job #{jid}"))
        elif key == "done":
            run(self.svc.mark_done(jid), lambda _r: self.app.flash(f"Job #{jid} → đã đăng"))
        elif key == "resend":
            if j["status"] == "uncertain" and not messagebox.askyesno(
                    "Gửi lại", "Job này ĐÃ bấm gửi nhưng chưa xác nhận được.\nGửi lại có thể bị TRÙNG comment.\n\n"
                               "Bạn đã tự kiểm tra bài viết chưa? Vẫn gửi lại?", icon="warning", parent=self):
                return
            run(self.svc.resend(jid), lambda new_id: self.app.flash(f"Đã tạo job #{new_id}"))
        elif key == "post":
            winutil.open_url(j["post_url"])
        elif key == "shot" and j["screenshot"]:
            ImageViewer(self, j["screenshot"])
        elif key == "detail":
            JobDetailDialog(self, self.svc.job(jid) or j, self.labels, self.svc.job_checks(jid))
        self.app.refresh_soon()
