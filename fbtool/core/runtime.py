"""Chạy toàn bộ lõi (DB, Camoufox, worker, scheduler, updater) trên 1 event loop ở luồng nền.
UI ở luồng chính chỉ giao tiếp qua submit() và đọc DB."""
import asyncio
import concurrent.futures
import threading

from .. import __version__ as APP_VERSION
from .. import config
from . import db, updater
from . import events as ev
from .browser import BrowserManager, ensure_browser
from .manager import Manager
from .service import Service


class CoreRuntime:
    def __init__(self):
        self.browser = BrowserManager()
        self.mgr = Manager(self.browser)
        self.service = Service(self)
        self.phase = "starting"  # starting → update_check → browser → ready
        self.error: str | None = None
        self.on_exit_request = None  # UI gán: core (vd updater) muốn app thoát
        self.db_ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ luồng nền
    def start(self):
        self._thread = threading.Thread(target=self._run, name="core-loop", daemon=True)
        self._thread.start()
        if not self.db_ready.wait(30):
            raise RuntimeError("core không khởi động được (xem logs/app.log)")

    def _run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.set_exception_handler(lambda _l, c: ev.log.error(f"lỗi nền: {c.get('message')} {c.get('exception') or ''}"))
        self._loop = loop
        try:
            loop.run_until_complete(self._boot())
        except Exception as e:
            ev.log.exception(f"core boot lỗi: {e}")
            self.error = f"khởi động lỗi: {e}"
            self.db_ready.set()
            return
        loop.run_forever()
        loop.close()

    async def _boot(self):
        db.init()
        self.mgr.prepare()
        ev.info("system", f"FB Comment Tool {APP_VERSION} đã khởi động")
        self.db_ready.set()
        self.mgr.spawn(self._startup())

    async def _startup(self):
        """Cập nhật (nếu có) → đảm bảo Camoufox → mở browser các acc."""
        self.phase = "update_check"
        if await updater.check_and_apply(self.mgr, self.request_exit, startup=True):
            return
        self.phase = "browser"
        while not self.mgr.shutting_down:
            try:
                path, fetched = await asyncio.to_thread(ensure_browser)
                self.error = None
                ev.info("system", ("đã tải Camoufox mới: " if fetched else "Camoufox: ") + path)
                break
            except Exception as e:
                self.error = f"không tải được Camoufox: {e}"
                ev.error("system", f"{self.error} — thử lại sau 60 giây")
                await asyncio.sleep(60)
        if self.mgr.shutting_down:
            return
        self.browser.ready = True
        await self.mgr.start()
        self.phase = "ready"
        if config.FROZEN:
            self.mgr.spawn(updater.loop(self.mgr, self.request_exit))

    # ------------------------------------------------------------ gọi từ luồng UI
    def submit(self, coro) -> concurrent.futures.Future:
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def request_exit(self):
        if self.on_exit_request:
            self.on_exit_request()

    def stop(self):
        """Tắt êm: chờ job đang chạy tới bước an toàn (tối đa SHUTDOWN_TIMEOUT), đóng browser, đóng DB."""
        if not self._loop or not self._loop.is_running():
            return

        async def shutdown():
            await self.mgr.shutdown()
            db.close()
        try:
            self.submit(shutdown()).result(timeout=config.get("SHUTDOWN_TIMEOUT") + 30)
        except Exception as e:
            ev.log.error(f"tắt không êm: {e}")
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=10)
