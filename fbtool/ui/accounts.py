"""Bảng tài khoản + các thao tác trên acc đang chọn."""
import tkinter as tk
from tkinter import messagebox, ttk

from .common import COLORS, STATUS_LABEL, ago, scrolled_tree, sync_tree
from .dialogs import AddAccountDialog, HistoryDialog, ImageViewer, SettingsDialog

ACTIONS = [("pause", "Tạm dừng"), ("check", "Check ngay"), ("fix", "Fix (đăng nhập)"), ("browser", "Mở trình duyệt"),
           ("enable", "Bật lại"),
           ("evidence", "Bằng chứng"), ("history", "Lịch sử"), ("settings", "Cấu hình")]


class AccountsView(ttk.LabelFrame):
    def __init__(self, parent, app):
        super().__init__(parent, text="Tài khoản", padding=8)
        self.app, self.svc = app, app.svc
        self.rows: dict[str, dict] = {}
        self.tree = scrolled_tree(self, [
            ("name", "Tài khoản", 220, "w"),
            ("status", "Trạng thái", 220, "w"),
            ("today", "Cmt hôm nay", 100, "center"),
            ("checked", "Kiểm tra lúc", 130, "w"),
        ], height=5)
        self.tree.tag_configure("ok", foreground=COLORS["ok"])
        self.tree.tag_configure("warn", foreground=COLORS["warn"])
        self.tree.tag_configure("err", foreground=COLORS["err"], background=COLORS["blocked_bg"])

        bar = ttk.Frame(self)
        bar.pack(side="bottom", fill="x", pady=(6, 0))
        self.tree.container.pack(fill="both", expand=True)
        self.buttons = {}
        for key, text in ACTIONS:
            self.buttons[key] = ttk.Button(bar, text=text, command=lambda k=key: self.action(k))
            self.buttons[key].pack(side="left", padx=(0, 4))
        ttk.Button(bar, text="+ Thêm tài khoản", command=self.add_account).pack(side="right")

        self.menu = tk.Menu(self, tearoff=False)
        for key, text in ACTIONS:
            self.menu.add_command(label=text, command=lambda k=key: self.action(k))
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda _e: self.action("settings"))
        self.tree.bind("<Button-3>", self._popup)
        self._update_buttons()

    # ------------------------------------------------------------ selection
    def _on_select(self, _e=None):
        self._update_buttons()
        a = self.selected()
        self.app.on_account_selected(a["account"] if a else None)

    # ------------------------------------------------------------ dữ liệu
    def refresh(self, accs: list[dict]):
        self.rows = {a["account"]: a for a in accs}
        out = []
        for a in accs:
            if a["window_mode"] == "browse":
                status = "Đang mở trình duyệt — dùng xong thì đóng tab"
            elif a["login_window_open"]:
                status = "Đang mở cửa sổ đăng nhập — đăng nhập xong thì đóng tab"
            else:
                status = STATUS_LABEL.get(a["status"], a["status"])
                if a["disabled"] and a["status"] not in ("no_profile", "duplicate"):
                    status += " · đã tắt"
                elif a["busy"]:
                    status += " · đang chạy"
                elif a["queued"]:
                    status += f" · {a['queued']} job chờ"
                if a["paused"]:
                    status = "⏸ Tạm dừng · " + status + (" (đang chạy nốt, chờ chút)" if a["busy"] else "")
            tag = "err" if a["blocked"] else ("ok" if a["status"] == "healthy" and not a["paused"] else "warn")
            out.append((a["account"], (a["label"], status, f"{a['today_comments']}/{a['daily_limit']}",
                                       ago(a["last_checked"])), (tag,)))
        sync_tree(self.tree, out)
        # Đảm bảo luôn có 1 acc được chọn (default = acc đầu tiên khi mở app / sau khi acc bị xóa)
        if accs and not self.tree.selection():
            self.tree.selection_set(accs[0]["account"])
        self._update_buttons()

    def selected(self) -> dict | None:
        sel = self.tree.selection()
        return self.rows.get(sel[0]) if sel else None

    def _update_buttons(self):
        a = self.selected()
        paused = bool(a and a["paused"])
        label = "Tiếp tục" if paused else "Tạm dừng"
        self.buttons["pause"].configure(text=label)
        self.menu.entryconfigure(0, label=label)
        state = {
            "pause": a,
            "check": a and not a["disabled"] and not paused,
            "fix": a and a["need_fix"] and not a["login_window_open"],
            "browser": a and not a["login_window_open"] and a["status"] != "no_profile",
            "enable": a and a["disabled"] and not a["need_fix"],
            "evidence": a and a["evidence_screenshot"],
            "history": a, "settings": a,
        }
        for i, (k, _t) in enumerate(ACTIONS):
            self.buttons[k].state(["!disabled"] if state[k] else ["disabled"])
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
        acc, name, run = a["account"], a["label"], self.app.runner.run
        if key == "pause":
            if a["paused"]:
                run(self.svc.resume(acc), lambda _r: self.app.flash(f"{name} chạy tiếp"))
            else:
                run(self.svc.pause(acc), lambda _r: self.app.flash(
                    f"Đã tạm dừng {name} — job chưa gửi dừng ngay và giữ trong hàng đợi; giờ có thể mở trình duyệt / tắt app"))
        elif key == "check":
            run(self.svc.check_now(acc), lambda _r: self.app.flash(f"Đã xếp lịch kiểm tra {name}"))
        elif key == "fix":
            run(self.svc.fix(acc), lambda _r: self.app.flash(
                f"Đang mở trình duyệt của {name} — đăng nhập xong thì đóng tab Facebook đó"))
        elif key == "browser":
            run(self.svc.open_browser(acc), lambda _r: self.app.flash(
                f"Đang mở trình duyệt của {name} — dùng xong thì đóng tab (job đang chạy sẽ làm xong rồi mới mở; "
                f"muốn mở ngay thì bấm Tạm dừng trước)"))
        elif key == "enable":
            run(self.svc.enable(acc), lambda _r: self.app.flash(f"Đã bật lại {name}, đang kiểm tra"))
        elif key == "evidence" and a["evidence_screenshot"]:
            ImageViewer(self, a["evidence_screenshot"])
        elif key == "history":
            HistoryDialog(self, name, self.svc.health_history(acc), self.svc.cross_history(acc), self.svc.labels())
        elif key == "settings":
            SettingsDialog(self, a, self._save_settings, self._delete)
        self.app.refresh_soon()

    def _save_settings(self, acc, values: dict, dlg):
        def ok(_r):
            dlg.destroy()
            self.app.flash("Đã lưu cấu hình")
            self.app.refresh_soon()
        self.app.runner.run(self.svc.save_settings(acc, **values), ok, parent=dlg)

    def _delete(self, acc, keep_profile, dlg):
        name = self.rows.get(acc, {}).get("label", acc)

        def ok(_r):
            dlg.destroy()
            self.app.flash(f"Đã xóa {name}")
            self.app.refresh_soon()
        self.app.flash(f"Đang xóa {name} (chờ job đang chạy dừng)…")
        self.app.runner.run(self.svc.delete_account(acc, keep_profile), ok, parent=dlg)

    def add_account(self):
        def submit(display_name, url, dlg):
            def ok(_acc):
                dlg.destroy()
                self.app.refresh_soon()
                messagebox.showinfo("Thêm tài khoản", "Đã thêm. Chọn tài khoản mới rồi bấm 'Fix (đăng nhập)' để "
                                                      "đăng nhập Facebook — tên sẽ tự lấy từ Facebook.", parent=self)
            self.app.runner.run(self.svc.add_account(display_name, url), ok, parent=dlg)
        AddAccountDialog(self, submit)