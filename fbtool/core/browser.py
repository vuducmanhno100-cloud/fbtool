"""Mỗi account = 1 persistent context Camoufox, profile cố định %APPDATA%\\FBCommentTool\\profiles\\<account_id>.

Thiết kế 1 CỬA SỔ / ACC:
- 1 tiến trình Playwright (node) dùng chung cho mọi acc.
- Mỗi acc 1 cửa sổ Camoufox (persistent context, headless=False) chứa ĐÚNG 1 PAGE duy nhất.
- Mọi thao tác (job / feed / health / visibility / group_scan / login) dùng chung page đó,
  tuần tự hóa bằng page_lock của Manager, navigate qua lại trên cùng page.
- KHÔNG close page sau mỗi thao tác; page sống suốt đời context → giữ process camoufox.
- User đóng cửa sổ (đóng page cuối) → context close → lần get_page() sau tự mở lại cửa sổ mới.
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
        self._pages: dict[str, Page] = {}           # page duy nhất per acc
        self._start_locks: dict[str, asyncio.Lock] = {}
        self.ready = False

    # ------------------------------------------------------------ profile
    @staticmethod
    def profile_dir(acc: str) -> str:
        return os.path.join(config.PROFILES_DIR, acc)

    def profile_exists(self, acc: str) -> bool:
        return os.path.isdir(self.profile_dir(acc))

    def is_running(self, acc: str) -> bool:
        return acc in self._contexts

    # ------------------------------------------------------------ playwright
    async def _playwright(self) -> Playwright:
        async with self._pw_lock:
            if self._pw is None:
                self._pw = await async_playwright().start()
            return self._pw

    # ------------------------------------------------------------ start / stop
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

            # Giữ ĐÚNG 1 page duy nhất (Playwright persistent context thường có sẵn 1 page)
            pages = list(ctx.pages)
            if pages:
                page = pages[0]
                for p in pages[1:]:
                    try:
                        await p.close()
                    except Exception:
                        pass
                try:
                    if page.url not in ("about:blank", ""):
                        await page.goto("about:blank")
                except Exception:
                    pass
            else:
                page = await ctx.new_page()
                try:
                    await page.goto("about:blank")
                except Exception:
                    pass

            self._contexts[acc] = ctx
            self._pages[acc] = page
            ev.info("system", "đã mở trình duyệt", account=acc)
            return ctx

    def _on_closed(self, acc):
        """Context đóng (user đóng cửa sổ cuối hoặc crash). stop_account đã pop trước nên không vào đây."""
        self._pages.pop(acc, None)
        if self._contexts.pop(acc, None) is not None:
            ev.info("system", "trình duyệt đã đóng", account=acc)

    async def get_page(self, acc: str) -> Page:
        """Trả page duy nhất của acc. Tự mở context / tạo page nếu chưa có (hoặc page vừa chết)."""
        ctx = self._contexts.get(acc)
        if ctx is None:
            await self.start_account(acc)
            return self._pages[acc]
        page = self._pages.get(acc)
        if page is not None and not page.is_closed():
            return page
        # Page chết (user đóng cửa sổ) nhưng context còn → tạo page mới trong context
        lock = self._start_locks.setdefault(acc, asyncio.Lock())
        async with lock:
            page = self._pages.get(acc)
            if page is not None and not page.is_closed():
                return page
            ctx = self._contexts.get(acc)
            if ctx is None:
                # Context vừa chết trong lúc chờ → mở lại
                await self.start_account(acc)
                return self._pages[acc]
            page = await ctx.new_page()
            try:
                await page.goto("about:blank")
            except Exception:
                pass
            self._pages[acc] = page
            return page

    async def cookies(self, acc: str):
        ctx = self._contexts.get(acc)
        return await ctx.cookies("https://www.facebook.com") if ctx else []

    async def stop_account(self, acc: str, reason: str = ""):
        self._pages.pop(acc, None)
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