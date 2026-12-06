"""Mỗi account = 1 AsyncCamoufox persistent context với profile cố định
%APPDATA%\\FBCommentTool\\profiles\\<account_id> (16.4).
Camoufox = Firefox build riêng, đã randomize fingerprint, không có navigator.webdriver."""
import asyncio
import os
import sys

from camoufox.async_api import AsyncCamoufox
from playwright.async_api import BrowserContext, Page

import config
import event_logger as ev


class ProfileMissing(Exception):
    pass


class ProfileLocked(Exception):
    pass


def _find_binary_in_dir(d: str) -> str | None:
    """Tìm binary Camoufox trong 1 thư mục (đệ quy).
    Camoufox bundle có thể chứa cả camoufox.exe LẪN firefox.exe (binary patch).
    Ưu tiên camoufox.exe, fallback firefox.exe."""
    if not os.path.isdir(d):
        return None
    camoufox_hits, firefox_hits = [], []
    for root, _dirs, files in os.walk(d):
        for f in files:
            lf = f.lower()
            full = os.path.join(root, f)
            if lf in ("camoufox.exe", "camoufox"):
                camoufox_hits.append(full)
            elif lf in ("firefox.exe", "firefox"):
                firefox_hits.append(full)
    if camoufox_hits:
        return camoufox_hits[0]
    if firefox_hits:
        return firefox_hits[0]
    return None


def _bundled_camoufox_exe() -> str | None:
    """Trong EXE: binary Camoufox bundle trong camoufox_bin/ (xem build.spec).
    Dev: trả None → resolve_camoufox_exe() sẽ fallback cache."""
    if not getattr(sys, "frozen", False):
        return None
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return None
    bundled = os.path.join(base, "camoufox_bin")
    exe = _find_binary_in_dir(bundled)
    if exe is None:
        try:
            listing = os.listdir(bundled) if os.path.isdir(bundled) else "(missing)"
        except Exception:
            listing = "(lỗi đọc)"
        ev.warn("system",
                f"Không tìm thấy binary Camoufox trong bundle {bundled} "
                f"(nội dung: {listing}). Build lại bằng build.bat.")
    return exe


def resolve_camoufox_exe() -> str:
    """Trả path binary Camoufox. Raise RuntimeError nếu không tìm thấy.
    Dùng chung cho BrowserManager.start() và main.selftest()."""
    # 1. Bundle trong EXE
    if getattr(sys, "frozen", False):
        exe = _bundled_camoufox_exe()
        if exe and os.path.isfile(exe):
            return exe

    # 2. Cache Camoufox (dev mode)
    try:
        from camoufox.pkgman import camoufox_path
        p = camoufox_path()
        if p and os.path.isfile(str(p)):
            return str(p)
    except ImportError:
        pass
    except Exception as e:
        ev.warn("system", f"camoufox_path() lỗi: {e}")

    # 3. Path phổ biến
    candidates = [
        os.path.expanduser("~/.cache/camoufox/camoufox"),
        os.path.expanduser("~/.cache/camoufox/firefox"),
        os.path.expandvars(r"%LOCALAPPDATA%\camoufox\camoufox.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\camoufox\firefox.exe"),
        os.path.expandvars(r"%USERPROFILE%\.cache\camoufox\camoufox.exe"),
        os.path.expandvars(r"%USERPROFILE%\.cache\camoufox\firefox.exe"),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return cand

    raise RuntimeError(
        "Không tìm thấy Camoufox binary.\n"
        "Dev:  chạy  python -m camoufox fetch\n"
        "EXE:  build lại bằng build.bat (đã tự chạy camoufox fetch)."
    )


class BrowserManager:
    def __init__(self):
        self._cms: dict[str, AsyncCamoufox] = {}
        self._contexts: dict[str, BrowserContext] = {}
        self._start_locks: dict[str, asyncio.Lock] = {}
        self._executable: str | None = None

    async def start(self):
        self._executable = resolve_camoufox_exe()
        ev.info("system", f"Camoufox binary: {self._executable}")

    @staticmethod
    def profile_dir(acc: str) -> str:
        return os.path.join(config.PROFILES_DIR, acc)

    def profile_exists(self, acc: str) -> bool:
        return os.path.isdir(self.profile_dir(acc))

    def is_running(self, acc: str) -> bool:
        return acc in self._contexts

    def _launch_kwargs(self, pdir: str) -> dict:
        kwargs = dict(
            headless=False,
            persistent_context=True,
            user_data_dir=pdir,
            locale="vi-VN",
            humanize=True,
            block_webrtc=True,
            disable_coop=True,
        )
        if self._executable:
            kwargs["executable_path"] = self._executable
        return kwargs

    async def start_account(self, acc: str, create_profile: bool = False) -> BrowserContext:
        lock = self._start_locks.setdefault(acc, asyncio.Lock())
        async with lock:
            if acc in self._contexts:
                return self._contexts[acc]

            pdir = self.profile_dir(acc)
            if not os.path.isdir(pdir):
                if not create_profile:
                    raise ProfileMissing(f"thiếu thư mục profile {pdir}")
                os.makedirs(pdir, exist_ok=True)

            kwargs = self._launch_kwargs(pdir)

            # FIX: fallback tất cả kwarg có thể bị Camoufox version cũ từ chối
            # (executable_path, block_webrtc, disable_coop). Trước đây chỉ fallback
            # executable_path → crash nếu version cũ thiếu kwarg khác.
            try:
                cm = AsyncCamoufox(**kwargs)
            except TypeError as e:
                err = str(e).lower()
                fallback_keys = ("executable_path", "block_webrtc", "disable_coop")
                removed = []
                for k in fallback_keys:
                    if k in kwargs and k in err:
                        removed.append(k)
                if not removed:
                    raise
                for k in removed:
                    val = kwargs.pop(k)
                    if k == "executable_path" and val:
                        os.environ["CAMOUFOX_PATH"] = val
                ev.warn("system",
                        f"Camoufox không nhận kwarg {removed} — fallback. "
                        f"Cân nhắc nâng cấp camoufox.", account=acc)
                cm = AsyncCamoufox(**kwargs)

            try:
                ctx = await cm.__aenter__()
            except Exception as e:
                msg = str(e).lower()
                if "lock" in msg or "already running" in msg or "in use" in msg:
                    raise ProfileLocked(
                        f"profile {acc} đang bị khóa bởi tiến trình khác"
                    ) from e
                raise

            ctx.set_default_timeout(config.get("ELEMENT_TIMEOUT_SECONDS") * 1000)
            ctx.set_default_navigation_timeout(config.get("PAGE_LOAD_TIMEOUT_SECONDS") * 1000)
            ctx.on("close", lambda _c, a=acc: self._on_closed(a))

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
        if self._contexts.pop(acc, None) is not None:
            cm = self._cms.pop(acc, None)
            if cm is not None:
                async def _cleanup():
                    try:
                        await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=5)
                    except Exception:
                        pass
                try:
                    asyncio.create_task(_cleanup())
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
        if cm is not None:
            try:
                await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=15)
            except asyncio.TimeoutError:
                # FIX: trước đây im lặng → khó debug khi profile bị lock lần sau
                ev.warn("system",
                        f"stop_account timeout cho {acc} — browser có thể vẫn chạy ngầm, "
                        f"kiểm tra Task Manager nếu profile bị lock", account=acc)
            except Exception:
                pass
            ev.info("system", "đã đóng Camoufox", account=acc)

    async def stop(self):
        for acc in list(self._contexts):
            await self.stop_account(acc)