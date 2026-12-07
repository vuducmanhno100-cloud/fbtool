"""Mỗi account = 1 AsyncCamoufox persistent context, profile cố định
%APPDATA%\\FBCommentTool\\profiles\\<account_id>.
Binary Camoufox không đóng gói vào bản cài mà nằm trong cache của camoufox
(%LOCALAPPDATA%\\camoufox) để cập nhật độc lập, bản cài nhỏ gọn."""
import asyncio
import os

from camoufox.async_api import AsyncCamoufox
from playwright.async_api import BrowserContext, Page

from .. import config
from . import events as ev


class ProfileMissing(Exception):
    pass


class ProfileLocked(Exception):
    pass


def ensure_browser() -> tuple[str, bool]:
    """Đảm bảo đã có đúng bản Camoufox mà thư viện camoufox hiện tại yêu cầu.
    Thiếu / cũ thì tải về. Trả (thư mục cài, có_tải_mới). Hàm blocking — gọi qua to_thread."""
    from camoufox.pkgman import CamoufoxFetcher, camoufox_path
    try:
        return str(camoufox_path(download_if_missing=False)), False
    except Exception:
        pass
    try:
        path = camoufox_path(download_if_missing=True)
    except Exception:
        CamoufoxFetcher().install()
        path = camoufox_path(download_if_missing=False)
    return str(path), True


class BrowserManager:
    def __init__(self):
        self._cms: dict[str, AsyncCamoufox] = {}
        self._contexts: dict[str, BrowserContext] = {}
        self._start_locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()
        self.ready = False  # True khi đã có binary Camoufox

    @staticmethod
    def profile_dir(acc: str) -> str:
        return os.path.join(config.PROFILES_DIR, acc)

    def profile_exists(self, acc: str) -> bool:
        return os.path.isdir(self.profile_dir(acc))

    def is_running(self, acc: str) -> bool:
        return acc in self._contexts

    async def start_account(self, acc: str, create_profile: bool = False) -> BrowserContext:
        if not self.ready:
            raise RuntimeError("Camoufox chưa sẵn sàng (đang tải hoặc tải lỗi)")
        lock = self._start_locks.setdefault(acc, asyncio.Lock())
        async with lock:
            if acc in self._contexts:
                return self._contexts[acc]
            pdir = self.profile_dir(acc)
            if not os.path.isdir(pdir):
                if not create_profile:
                    raise ProfileMissing(f"thiếu thư mục profile {pdir}")
                os.makedirs(pdir, exist_ok=True)

            cm = AsyncCamoufox(
                headless=False,
                persistent_context=True,
                user_data_dir=pdir,
                locale="vi-VN",
                humanize=True,
                block_webrtc=True,
                disable_coop=True,
            )
            try:
                ctx = await cm.__aenter__()
            except Exception as e:
                msg = str(e).lower()
                if "lock" in msg or "already running" in msg or "in use" in msg:
                    raise ProfileLocked(f"profile {acc} đang bị khóa bởi tiến trình khác") from e
                raise

            ctx.set_default_timeout(config.get("ELEMENT_TIMEOUT_SECONDS") * 1000)
            ctx.set_default_navigation_timeout(config.get("PAGE_LOAD_TIMEOUT_SECONDS") * 1000)
            ctx.on("close", lambda _c, a=acc: self._on_closed(a))
            # profile có thể khôi phục nhiều tab cũ — chỉ giữ 1 tab
            for p in list(ctx.pages)[1:]:
                try:
                    await p.close()
                except Exception:
                    pass

            self._cms[acc] = cm
            self._contexts[acc] = ctx
            ev.info("system", "đã mở Camoufox", account=acc)
            return ctx

    def _on_closed(self, acc):
        """Browser bị user tắt tay hoặc crash (stop_account đã pop trước nên không vào đây)."""
        if self._contexts.pop(acc, None) is None:
            return
        cm = self._cms.pop(acc, None)
        if cm is not None:
            async def cleanup():
                try:
                    await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=5)
                except Exception:
                    pass
            try:
                t = asyncio.get_running_loop().create_task(cleanup())
                self._tasks.add(t)
                t.add_done_callback(self._tasks.discard)
            except RuntimeError:
                pass
        ev.warn("system", "browser đã đóng (bị tắt tay hoặc crash)", account=acc)

    async def new_page(self, acc: str) -> Page:
        ctx = self._contexts.get(acc) or await self.start_account(acc)
        return await ctx.new_page()

    async def cookies(self, acc: str):
        ctx = self._contexts.get(acc)
        return await ctx.cookies("https://www.facebook.com") if ctx else []

    async def stop_account(self, acc: str):
        self._contexts.pop(acc, None)
        cm = self._cms.pop(acc, None)
        if cm is None:
            return
        try:
            await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=15)
        except asyncio.TimeoutError:
            ev.warn("system", "đóng browser quá 15s — có thể còn chạy ngầm, kiểm tra Task Manager "
                              "nếu lần sau báo profile bị khóa", account=acc)
        except Exception:
            pass
        ev.info("system", "đã đóng Camoufox", account=acc)

    async def stop(self):
        for acc in list(self._contexts):
            await self.stop_account(acc)
