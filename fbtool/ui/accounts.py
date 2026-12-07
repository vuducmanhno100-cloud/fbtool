"""Bảng tài khoản + các thao tác trên acc đang chọn."""
import tkinter as tk
from tkinter import messagebox, ttk

from .common import COLORS, STATUS_LABEL, ago, scrolled_tree, sync_tree
from .dialogs import AddAccountDialog, HistoryDialog, ImageViewer, SettingsDialog


class AccountsView(ttk.LabelFrame):
    def __init__(self, parent, app):
        super().__init__(parent, text="Tài khoản", padding=8)
        self.app, self.svc = app, app.svc
        self.rows: dict[str, dict] = {}
        self.tree = scrolled_tree(self, [
            ("acc", "Tài khoản", 110, "w"), ("status", "Trạng thái", 170, "w"), ("browser", "Trình duyệt", 95, "w"),
            ("checked", "Check gần nhất", 120, "w"), ("next", "Lần tới", 110, "w"), ("cross", "Check chéo", 200, "w"),
            ("queue", "Hàng chờ", 90, "center"), ("note", "Ghi chú", 300, "w")], height=5)
        self.tree.tag_configure("ok", foreground=COLORS["ok"])
        self.tree.tag_configure("warn", foreground=COLORS["warn"])
        self.tree.tag_configure("err", foreground=COLORS["err"], background=COLORS["blocked_bg"])

        bar = ttk.Frame(self)
        bar.pack(side="bottom", fill="x", pady=(6, 0))  # pack trước bảng để không bị đẩy khuất khi thiếu chỗ
        self.tree.container.pack(fill="both", expand=True)
        self.buttons = {}
        for key, text in [("check", "Check"), ("fix", "Fix (đăng nhập)"), ("enable", "Bật lại"),
                          ("evidence", "Bằng chứng"), ("history", "Lịch sử"), ("settings", "Cấu hình")]:
            self.buttons[key] = ttk.Button(bar, text=text, command=lambda k=key: self.action(k))
            self.buttons[key].pack(side="left", padx=(0, 4))
        ttk.Button(bar, text="+ Thêm acc", command=self.add_account).pack(side="right")

        self.menu = tk.Menu(self, tearoff=False)
        for key, text in [("check", "Check ngay"), ("fix", "Fix (đăng nhập)"), ("enable", "Bật lại"),
                          ("evidence", "Xem bằng chứng"), ("history", "Lịch sử"), ("settings", "Cấu hình…")]:
            self.menu.add_command(label=text, command=lambda k=key: self.action(k))
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._update_buttons())
        self.tree.bind("<Double-1>", lambda _e: self.action("settings"))
        self.tree.bind("<Button-3>", self._popup)
        self._update_buttons()

    # ------------------------------------------------------------ dữ liệu
    def refresh(self, accs: list[dict]):
        self.rows = {a["account"]: a for a in accs}
        out = []
        for a in accs:
            status = STATUS_LABEL.get(a["status"], a["status"]) + (" · tắt" if a["disabled"] else "")
            if a["busy"]:
                status += " · bận"
            tag = "err" if a["blocked"] else ("ok" if a["status"] == "healthy" else "warn")
            hc = a["health_config"]
            note = a["last_error"] or (f"⚠ {a['evidence_text'][:120]}" if a["evidence_text"] else "")
            if a["login_window_open"]:
                note = "Đang mở cửa sổ đăng nhập — đăng nhập xong thì đóng tab"
            out.append((a["account"], (
                a["account"], status, "đang mở" if a["browser_running"] else "tắt", ago(a["last_checked"]),
                ago(a["next_check_at"]) if hc["enabled"] else "tắt tự động", a["cross_check_summary"] or "—",
                a["queued"], note), (tag,)))
        sync_tree(self.tree, out)
        self._update_buttons()

    def selected(self) -> dict | None:
        sel = self.tree.selection()
        return self.rows.get(sel[0]) if sel else None

    def _update_buttons(self):
        a = self.selected()
        state = {
            "check": a and not a["disabled"],
            "fix": a and a["need_fix"] and not a["login_window_open"],
            "enable": a and a["disabled"] and not a["need_fix"],
            "evidence": a and a["evidence_screenshot"],
            "history": a, "settings": a,
        }
        for k, b in self.buttons.items():
            b.state(["!disabled"] if state[k] else ["disabled"])
        for i, k in enumerate(["check", "fix", "enable", "evidence", "history", "settings"]):
            self.menu.entryconfigure(i, state="normal" if state[k] else "disabled")

    def _popup(self, e):
        iid = self.tree.identify_row(e.y)
        if iid:
            self.tree.selection_set(iid)
            self.menu.tk_popup(e.x_root, e.y_root)

    # ------------------------------------------------------------ thao tác
    def action(self, key):
        a = self.selected()
        if not a:
            return
        acc, run = a["account"], self.app.runner.run
        if key == "check":
            run(self.svc.check_now(acc), lambda _r: self.app.flash(f"Đã xếp lịch health check cho {acc}"))
        elif key == "fix":
            run(self.svc.fix(acc), lambda _r: self.app.flash(
                f"Đang mở trình duyệt của {acc} — đăng nhập xong thì đóng tab Facebook đó"))
        elif key == "enable":
            run(self.svc.enable(acc), lambda _r: self.app.flash(f"Đã bật lại {acc}, đang health check"))
        elif key == "evidence" and a["evidence_screenshot"]:
            ImageViewer(self, a["evidence_screenshot"])
        elif key == "history":
            HistoryDialog(self, acc, self.svc.health_history(acc), self.svc.cross_history(acc))
        elif key == "settings":
            SettingsDialog(self, a, self._save_settings, self._delete)
        self.app.refresh_soon()

    def _save_settings(self, acc, enabled, interval, prejob, steps, url, dlg):
        def ok(_r):
            dlg.destroy()
            self.app.flash(f"Đã lưu cấu hình {acc}")
            self.app.refresh_soon()
        self.app.runner.run(self.svc.save_settings(acc, enabled, interval, prejob, steps, url), ok, parent=dlg)

    def _delete(self, acc, keep_profile, dlg):
        def ok(_r):
            dlg.destroy()
            self.app.flash(f"Đã xóa {acc}")
            self.app.refresh_soon()
        self.app.flash(f"Đang xóa {acc} (chờ job đang chạy dừng)…")
        self.app.runner.run(self.svc.delete_account(acc, keep_profile), ok, parent=dlg)

    def add_account(self):
        def submit(acc, url, dlg):
            def ok(_r):
                dlg.destroy()
                self.app.refresh_soon()
                messagebox.showinfo("Thêm tài khoản", f"Đã thêm {acc}. Chọn acc rồi bấm 'Fix (đăng nhập)' để đăng nhập.",
                                    parent=self)
            self.app.runner.run(self.svc.add_account(acc, url), ok, parent=dlg)
        AddAccountDialog(self, submit)
