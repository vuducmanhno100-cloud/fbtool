"""Mỗi account = 1 persistent context Camoufox, profile cố định %APPDATA%\\FBCommentTool\\profiles\\<account_id>.

Tiết kiệm RAM:
- 1 tiến trình Playwright (node) dùng chung cho mọi acc thay vì mỗi acc 1 cái.
- Trình duyệt chỉ mở khi có việc; rảnh quá BROWSER_IDLE_CLOSE_MINUTES thì manager tự đóng.
- Firefox chạy 1 tiến trình nội dung, cache RAM nhỏ, không tự phát video.
Binary Camoufox không đóng gói vào bản cài mà nằm trong cache của camoufox (%LOCALAPPDATA%\\camoufox)."""
import asyncio
import os
import time

from camoufox.async_api import AsyncNewBrowser
from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from .. import config
from . import events as ev

# Thiết lập Firefox giảm RAM (không ảnh hưởng thao tác comment)
LOW_MEMORY_PREFS = {
    "fission.autostart": False,               # không tách mỗi site 1 tiến trình
    "dom.ipc.processCount": 1,
    "dom.ipc.processCount.webIsolated": 1,
    "browser.cache.memory.capacity": 32768,   # KB
    "browser.sessionhistory.max_entries": 5,
    "browser.sessionhistory.max_total_viewers": 0,
    "browser.sessionstore.max_tabs_undo": 0,
    "browser.sessionstore.resume_from_crash": False,
    "media.autoplay.default": 5,              # chặn tự phát video / âm thanh
    "media.autoplay.blocking_policy": 2,
    "network.prefetch-next": False,
    "network.dns.disablePrefetch": True,
}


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
        self._pw: Playwright | None = None
        self._pw_lock = asyncio.Lock()
        self._contexts: dict[str, BrowserContext] = {}
        self._start_locks: dict[str, asyncio.Lock] = {}
        self._leased: dict[str, set[Page]] = {}   # tab đang được job / check sử dụng
        self._last_used: dict[str, float] = {}
        self._bring_tasks: set[asyncio.Task] = set()
        self.ready = False  # True khi đã có binary Camoufox

    @staticmethod
    def profile_dir(acc: str) -> str:
        return os.path.join(config.PROFILES_DIR, acc)

    def profile_exists(self, acc: str) -> bool:
        return os.path.isdir(self.profile_dir(acc))

    def is_running(self, acc: str) -> bool:
        return acc in self._contexts

    def idle_seconds(self, acc: str) -> float:
        if self._leased.get(acc):
            return 0.0
        return time.monotonic() - self._last_used.get(acc, time.monotonic())

    def _touch(self, acc):
        self._last_used[acc] = time.monotonic()

    async def _playwright(self) -> Playwright:
        async with self._pw_lock:
            if self._pw is None:
                self._pw = await async_playwright().start()
            return self._pw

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
            try:
                ctx = await AsyncNewBrowser(
                    await self._playwright(),
                    headless=False,
                    persistent_context=True,
                    user_data_dir=pdir,
                    locale="vi-VN",
                    humanize=True,
                    block_webrtc=True,
                    disable_coop=True,
                    firefox_user_prefs=LOW_MEMORY_PREFS,
                )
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
            self._contexts[acc] = ctx
            self._touch(acc)
            ev.info("system", "đã mở trình duyệt", account=acc)
            return ctx

    def _on_closed(self, acc):
        """Trình duyệt bị user tắt tay hoặc crash (stop_account đã pop trước nên không vào đây)."""
        self._leased.pop(acc, None)
        if self._contexts.pop(acc, None) is not None:
            ev.warn("system", "trình duyệt đã đóng (bị tắt tay hoặc crash)", account=acc)

    async def new_page(self, acc: str) -> Page:
        """Dùng lại tab đang rảnh (vd tab trống có sẵn khi mở trình duyệt) thay vì mở thêm cửa sổ.
        Tab được trả lại khi caller page.close().

        Luôn giữ lại 1 tab trống: Firefox/Camoufox thoát cả trình duyệt khi cửa sổ/tab cuối cùng bị đóng.
        Nếu caller đóng tab duy nhất thì browser sẽ chết giữa lúc job / health check / newfeed session
        đang chạy (và bị log nhầm là "bị tắt tay hoặc crash")."""
        ctx = self._contexts.get(acc) or await self.start_account(acc)
        leased = self._leased.setdefault(acc, set())
        page = next((p for p in ctx.pages if p not in leased and not p.is_closed()), None) or await ctx.new_page()
        # Trước khi cho thuê tab này, bảo đảm còn ít nhất 1 tab khác chưa dùng để giữ trình duyệt sống.
        if not any(p is not page and p not in leased and not p.is_closed() for p in ctx.pages):
            await ctx.new_page()
        leased.add(page)

        def release(p):
            leased.discard(p)
            self._touch(acc)
            # Tab giữ chỗ vừa lộ ra sau khi tab làm việc đóng → đưa tab làm việc còn lại lên trước,
            # để tab trống luôn nằm ở nền (nếu acc đang giữ tab newfeed chạy suốt session chẳng hạn).
            try:
                if self._contexts.get(acc) is not None:
                    other = next((q for q in leased if not q.is_closed()), None)
                    if other is not None:
                        self._bring_front_soon(other)
            except Exception:
                pass
        page.once("close", release)
        # ctx.new_page() có thể vừa kích hoạt tab giữ chỗ; đưa tab làm việc lên trước
        # để tab trống chạy nền, không chiếm màn hình.
        await self._bring_front(page)
        self._touch(acc)
        return page

    async def _bring_front(self, page: Page):
        try:
            await page.bring_to_front()
        except Exception:
            pass

    def _bring_front_soon(self, page: Page):
        try:
            task = asyncio.get_running_loop().create_task(self._bring_front(page))
        except RuntimeError:
            return
        self._bring_tasks.add(task)
        task.add_done_callback(self._bring_tasks.discard)

    async def cookies(self, acc: str):
        ctx = self._contexts.get(acc)
        return await ctx.cookies("https://www.facebook.com") if ctx else []

    async def stop_account(self, acc: str, reason: str = ""):
        self._leased.pop(acc, None)
        ctx = self._contexts.pop(acc, None)
        if ctx is None:
            return
        try:
            await asyncio.wait_for(ctx.close(), timeout=15)
        except asyncio.TimeoutError:
            ev.warn("system", "đóng trình duyệt quá 15s — có thể còn chạy ngầm, kiểm tra Task Manager "
                              "nếu lần sau báo profile bị khóa", account=acc)
        except Exception:
            pass
        ev.info("system", "đã đóng trình duyệt" + (f" ({reason})" if reason else ""), account=acc)

    async def stop(self):
        for acc in list(self._contexts):
            await self.stop_account(acc)
        if self._pw is not None:
            try:
                await asyncio.wait_for(self._pw.stop(), timeout=10)
            except Exception:
                pass
            self._pw = None
