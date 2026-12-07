"""Cửa sổ chính. Luồng UI chỉ đọc DB và gửi tác vụ sang core; không bao giờ chờ core (không treo giao diện)."""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from .. import APP_TITLE, __version__, config, winutil
from ..core import events as ev
from ..core.db import DBClosed
from .accounts import AccountsView
from .common import AsyncRunner, apply_theme, set_icon
from .compose import ComposeView
from .jobs import JobsView
from .log import LogView
from .tray import Tray

PHASE_TEXT = {
    "starting": "Đang khởi động…", "update_check": "Đang kiểm tra bản cập nhật…",
    "browser": "Đang kiểm tra / tải Camoufox (lần đầu cần mạng)…", "ready": "Sẵn sàng",
}


class MainWindow:
    def __init__(self, runtime, start_hidden=False):
        self.runtime, self.svc = runtime, runtime.service
        self.is_windows = sys.platform == "win32"
        self.root = tk.Tk(className=config.APP_NAME)
        self.root.title(f"{APP_TITLE} {__version__}")
        self.root.geometry("1220x800")
        self.root.minsize(980, 660)
        apply_theme(self.root)
        set_icon(self.root)
        self.runner = AsyncRunner(self.root, runtime)

        self._calls: queue.Queue = queue.Queue()
        self._last_event = 0
        self._last_refresh = 0.0
        self._refresh_due = True
        self._closing = False
        self._tray_hint_shown = False
        self._flash_job = None
        self._versions_shown_for = None

        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.bind_all("<F5>", lambda _e: self.refresh_soon())
        runtime.on_exit_request = lambda: self.call_in_ui(self.quit, False)

        self.tray = Tray(on_show=lambda: self.call_in_ui(self.show),
                         on_open_dir=lambda: winutil.open_path(config.DATA_DIR),
                         on_quit=lambda: self.call_in_ui(self.quit))
        try:
            self.tray.start()
        except Exception as e:
            ev.log.warning(f"không tạo được icon khay hệ thống: {e}")
        if start_hidden and self.tray.running:
            self.root.withdraw()
        self.root.after(100, self._pump)
        self.root.after(200, self._tick)

    # ------------------------------------------------------------ bố cục
    def _build(self):
        top = ttk.Frame(self.root, padding=(10, 8, 10, 4))
        top.pack(fill="x")
        ttk.Label(top, text=APP_TITLE, style="Title.TLabel").pack(side="left")
        ttk.Button(top, text="Mở thư mục dữ liệu", command=lambda: winutil.open_path(config.DATA_DIR)).pack(
            side="left", padx=(16, 4))
        ttk.Button(top, text="Export dữ liệu", command=self.export).pack(side="left", padx=4)
        self.update_btn = ttk.Button(top, text="Cập nhật", command=self.update_now)
        self.status = ttk.Label(top, text="", style="Muted.TLabel")
        self.status.pack(side="right")

        bottom = ttk.Frame(self.root, padding=(10, 2, 10, 6))
        bottom.pack(side="bottom", fill="x")
        self.flash_lbl = ttk.Label(bottom, text="", style="Info.TLabel")
        self.flash_lbl.pack(side="left")
        self.ver_lbl = ttk.Label(bottom, text="", style="Muted.TLabel")
        self.ver_lbl.pack(side="right")

        paned = ttk.Panedwindow(self.root, orient="vertical")
        paned.pack(fill="both", expand=True, padx=10, pady=4)
        self.accounts = AccountsView(paned, self)
        self.compose = ComposeView(paned, self)
        nb = ttk.Notebook(paned)
        self.jobs = JobsView(nb, self)
        self.log = LogView(nb, self)
        nb.add(self.jobs, text="Jobs")
        nb.add(self.log, text="Nhật ký")
        paned.add(self.accounts, weight=2)
        paned.add(self.compose, weight=1)
        paned.add(nb, weight=3)

    # ------------------------------------------------------------ vòng lặp UI
    def call_in_ui(self, fn, *args):
        """Gọi được từ luồng bất kỳ (tray, core)."""
        self._calls.put((fn, args))

    def _pump(self):
        while True:
            try:
                fn, args = self._calls.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args)
            except Exception as e:
                ev.log.exception(f"lỗi UI: {e}")
        self.root.after(100, self._pump)

    def refresh_soon(self):
        self._refresh_due = True

    def _tick(self):
        try:
            rows = self.svc.events_since(self._last_event)
            if rows:
                self._last_event = rows[-1]["id"]
                self.log.append(rows)
                self._refresh_due = True
            if self._refresh_due or time.monotonic() - self._last_refresh > 2:
                self.refresh()
        except DBClosed:
            pass
        except Exception as e:
            ev.log.exception(f"lỗi làm mới giao diện: {e}")
        if not self._closing:
            self.root.after(700, self._tick)

    def refresh(self):
        accs = self.svc.accounts()
        self.accounts.refresh(accs)
        self.compose.refresh(accs)
        self.jobs.refresh(self.svc.jobs())
        self._update_status()
        self._refresh_due = False
        self._last_refresh = time.monotonic()

    def _update_status(self):
        s = self.svc.system()
        text = PHASE_TEXT.get(s["phase"], s["phase"])
        if s["error"]:
            err = s["error"]
            text = "⚠ " + (err if len(err) <= 90 else err[:89] + "…")
        self.status.configure(text=text, style="Error.TLabel" if s["error"] else "Muted.TLabel")
        upd = s["update"]
        if upd and s["frozen"]:
            self.update_btn.configure(text=f"Cập nhật lên {upd['version']}")
            if not self.update_btn.winfo_ismapped():
                self.update_btn.pack(side="right", padx=8)
        elif self.update_btn.winfo_ismapped():
            self.update_btn.pack_forget()
        if self._versions_shown_for != s["phase"]:
            self._versions_shown_for = s["phase"]
            v = self.svc.versions()
            self.ver_lbl.configure(text=f"v{v['app']} · camoufox {v['camoufox'] or '?'} "
                                        f"(browser {v['camoufox_browser'] or 'chưa có'}) · playwright {v['playwright'] or '?'}")

    def flash(self, msg: str, ms=6000):
        self.flash_lbl.configure(text=msg)
        if self._flash_job:
            self.root.after_cancel(self._flash_job)
        self._flash_job = self.root.after(ms, lambda: self.flash_lbl.configure(text=""))

    # ------------------------------------------------------------ cửa sổ
    def show(self):
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def on_close(self):
        if config.get("CLOSE_TO_TRAY") and self.tray.running:
            self.root.withdraw()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.notify("Tool vẫn chạy nền ở khay hệ thống. Chuột phải icon → Thoát để tắt hẳn.")
            return
        self.quit()

    def quit(self, confirm=True):
        if self._closing:
            return
        if confirm:
            self.show()
            if not messagebox.askyesno(APP_TITLE, "Thoát FB Comment Tool?\nJob đang chạy sẽ được chạy nốt tới bước an "
                                                  f"toàn (tối đa {config.get('SHUTDOWN_TIMEOUT')} giây).",
                                       parent=self.root):
                return
        self._closing = True
        self.root.configure(cursor="watch")
        self.status.configure(text="Đang tắt… chờ task đang chạy xong", style="Error.TLabel")
        done = threading.Event()
        threading.Thread(target=lambda: (self.runtime.stop(), done.set()), daemon=True, name="shutdown").start()

        def wait():
            if not done.is_set():
                self.root.after(200, wait)
                return
            self.tray.stop()
            self.root.destroy()
        wait()

    # ------------------------------------------------------------ hệ thống
    def export(self):
        self.flash("Đang export dữ liệu…", 60000)

        def ok(path):
            self.flash("Export xong")
            if messagebox.askyesno("Export dữ liệu", f"Đã lưu:\n{path}\n\nMở thư mục chứa file?", parent=self.root):
                winutil.open_path(os.path.dirname(path))
        self.runner.run(self.svc.export_data(), ok)

    def update_now(self):
        if messagebox.askyesno("Cập nhật", "Cập nhật ngay? App sẽ chạy nốt task đang dở, tự thoát, cài bản mới "
                                           "rồi mở lại.", parent=self.root):
            self.runner.run(self.svc.update_now())

    def run(self):
        self.root.mainloop()
