"""Mỗi account = 1 persistent context Camoufox, profile cố định %APPDATA%\\FBCommentTool\\profiles\\<account_id>.

Cơ chế tiết kiệm RAM & giữ process:
- 1 tiến trình Playwright (node) dùng chung cho mọi acc.
- Mỗi acc 1 cửa sổ Camoufox (persistent context, headless=False).
- Tab keeper (about:blank) giữ process camoufox sống khi acc nghỉ — không bao giờ bị lease/đóng.
  Keeper ưu tiên TÁI DỤNG tab about:blank sẵn có (từ persistent context) để tránh mở thêm cửa sổ.
- Tab thao tác (job / feed / health) mở/đóng theo nhu cầu; khi đóng, keeper vẫn giữ process.
- Keeper bị user tắt tay → tự tạo lại (nếu context còn sống và acc vẫn muốn keeper).
Binary Camoufox không đóng gói vào bản cài mà nằm trong cache của camoufox (%LOCALAPPDATA%\\camoufox)."""
import asyncio
import os
import time

from camoufox.async_api import AsyncNewBrowser
from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from .. import config
from . import events as ev

# Thiết lập Firefox giảm RAM + ưu tiên mở tab mới trong cùng cửa sổ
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
    # Ưu tiên tab trong cùng cửa sổ (giảm nguy cơ mỗi page mở 1 cửa sổ mới)
    "browser.startup.homepage": "about:blank",
    "browser.startup.page": 0,                # 0 = about:blank khi khởi động
    "browser.tabs.loadInBackground": True,
    "browser.tabs.loadDivertedInBackground": True,
    "browser.tabs.insertRelatedAfterCurrent": True,
    "browser.link.open_newwindow": 3,         # 3 = mở tab mới (trong cửa sổ hiện tại)
    "browser.link.open_newwindow.restriction": 0,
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
        self._leased: dict[str, set[Page]] = {}
        self._last_used: dict[str, float] = {}
        self._bring_tasks: set[asyncio.Task] = set()
        self.ready = False
        # Keeper: tab trắng giữ process camoufox sống khi acc nghỉ
        self._keepers: dict[str, Page] = {}
        self._keeper_wanted: dict[str, bool] = {}
        self._lease_locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------ profile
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

    def _lease_lock(self, acc: str) -> asyncio.Lock:
        return self._lease_locks.setdefault(acc, asyncio.Lock())

    def has_keeper(self, acc: str) -> bool:
        k = self._keepers.get(acc)
        return k is not None and not k.is_closed()

    # ------------------------------------------------------------ playwright
    async def _playwright(self) -> Playwright:
        async with self._pw_lock:
            if self._pw is None:
                self._pw = await async_playwright().start()
            return self._pw

    # ------------------------------------------------------------ keeper tab
    def _on_keeper_close(self, acc: str, page: Page):
        """Keeper bị đóng (user tắt tay / crash tab) → xóa khỏi cache và tự tạo lại nếu cần."""
        if self._keepers.get(acc) is page:
            self._keepers.pop(acc, None)
            if self._keeper_wanted.get(acc) and acc in self._contexts:
                try:
                    asyncio.get_running_loop().create_task(self._recreate_keeper(acc))
                except RuntimeError:
                    pass

    async def _ensure_keeper(self, acc: str, ctx: BrowserContext) -> Page:
        """Đảm bảo acc có tab keeper. Ưu tiên tái dụng tab about:blank sẵn có (tránh mở thêm cửa sổ).
        PHẢI gọi trong _lease_lock(acc)."""
        k = self._keepers.get(acc)
        if k is not None and not k.is_closed():
            return k

        # Ưu tiên tái dụng tab about:blank chưa được lease (thường là tab khởi tạo của persistent context)
        leased = self._leased.get(acc, set())
        for p in ctx.pages:
            if p in leased or p.is_closed():
                continue
            try:
                url = p.url or ""
            except Exception:
                url = ""
            if url in ("about:blank", ""):
                self._keepers[acc] = p
                p.once("close", lambda _p, a=acc, pg=p: self._on_keeper_close(a, pg))
                ev.info("system", "tái dụng tab about:blank làm keeper", account=acc)
                return p

        # Không có tab phù hợp → tạo keeper mới
        page = await ctx.new_page()
        try:
            await page.goto("about:blank")
        except Exception:
            pass
        self._keepers[acc] = page
        page.once("close", lambda _p, a=acc, pg=page: self._on_keeper_close(a, pg))
        ev.info("system", "tạo tab keeper mới", account=acc)
        return page

    async def _recreate_keeper(self, acc: str):
        await asyncio.sleep(0.5)
        ctx = self._contexts.get(acc)
        if ctx and self._keeper_wanted.get(acc):
            async with self._lease_lock(acc):
                if self._contexts.get(acc) is ctx and self._keeper_wanted.get(acc):
                    try:
                        await self._ensure_keeper(acc, ctx)
                    except Exception as e:
                        ev.warn("system", f"không tạo lại được tab keeper: {e}", account=acc)

    async def ensure_keeper(self, acc: str):
        """Đảm bảo acc có tab keeper. Gọi khi bắt đầu session newfeed."""
        self._keeper_wanted[acc] = True
        ctx = self._contexts.get(acc) or await self.start_account(acc)
        async with self._lease_lock(acc):
            await self._ensure_keeper(acc, ctx)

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
            # Giữ đúng 1 tab, đưa về about:blank (sẵn sàng làm keeper)
            pages = list(ctx.pages)
            for p in pages[1:]:
                try:
                    await p.close()
                except Exception:
                    pass
            if pages:
                try:
                    if pages[0].url not in ("about:blank", ""):
                        await pages[0].goto("about:blank")
                except Exception:
                    pass
            self._contexts[acc] = ctx
            self._touch(acc)
            ev.info("system", "đã mở trình duyệt", account=acc)
            # Nếu acc đang muốn keeper (session newfeed đã từng chạy) → tạo lại
            if self._keeper_wanted.get(acc):
                try:
                    async with self._lease_lock(acc):
                        await self._ensure_keeper(acc, ctx)
                except Exception as e:
                    ev.warn("system", f"không tạo được tab keeper: {e}", account=acc)
            return ctx

    def _on_closed(self, acc):
        self._leased.pop(acc, None)
        self._keepers.pop(acc, None)
        if self._contexts.pop(acc, None) is not None:
            ev.warn("system", "trình duyệt đã đóng (bị tắt tay hoặc crash)", account=acc)

    # ------------------------------------------------------------ tab lease
    async def new_page(self, acc: str) -> Page:
        """Lấy tab đang rảnh (không phải keeper) để dùng, hoặc tạo tab mới.
        Tab được trả lại khi caller page.close().

        Luôn đảm bảo có keeper tồn tại → process camoufox không chết khi caller đóng tab cuối.
        KHÔNG tạo placeholder tab (chỉ dựa vào keeper).
        """
        ctx = self._contexts.get(acc) or await self.start_account(acc)
        async with self._lease_lock(acc):
            leased = self._leased.setdefault(acc, set())

            # Đảm bảo keeper tồn tại trước (ưu tiên tái dụng about:blank sẵn có → tránh mở thêm cửa sổ)
            keeper = self._keepers.get(acc)
            has_keeper = keeper is not None and not keeper.is_closed()
            if not has_keeper:
                keeper = await self._ensure_keeper(acc, ctx)

            # Tìm tab rảnh (không phải keeper, không leased, chưa closed)
            page = next((p for p in ctx.pages
                         if p is not keeper and p not in leased and not p.is_closed()), None)

            if page is None:
                # Không có tab rảnh → tạo tab mới
                # (nếu Camoufox vẫn mở cửa sổ mới, ta không thể tránh trong Playwright API)
                page = await ctx.new_page()

            leased.add(page)

        def release(p, a=acc, ls=leased):
            ls.discard(p)
            self._touch(a)
            try:
                if self._contexts.get(a) is not None:
                    other = next((q for q in ls if not q.is_closed()), None)
                    if other is not None:
                        self._bring_front_soon(other)
            except Exception:
                pass
        page.once("close", release)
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
        self._keepers.pop(acc, None)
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