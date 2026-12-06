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


def _bundled_camoufox_exe() -> str | None:
    """Trong EXE: Camoufox binary được bundle trong camoufox_bin/ (xem build.spec).
    Dev: trả None → Camoufox tự dùng binary trong cache."""
    if not getattr(sys, "frozen", False):
        return None
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return None
    d = os.path.join(base, "camoufox_bin")
    if not os.path.isdir(d):
        return None
    for name in os.listdir(d):
        p = os.path.join(d, name)
        if os.path.isfile(p) and (
            name.lower() == "camoufox.exe"
            or name.lower() == "camoufox"
            or name.lower().startswith("camoufox")
        ):
            return p
    return None


class BrowserManager:
    def __init__(self):
        self._cms: dict[str, AsyncCamoufox] = {}
        self._contexts: dict[str, BrowserContext] = {}
        self._start_locks: dict[str, asyncio.Lock] = {}
        self._executable = _bundled_camoufox_exe()

    async def start(self):
        if self._executable is None:
            try:
                from camoufox.pkgman import camoufox_path
                p = camoufox_path()
                if not p or not os.path.exists(p):
                    raise RuntimeError(
                        "Camoufox binary chưa có. Chạy: python -m camoufox fetch"
                    )
            except Exception as e:
                raise RuntimeError(f"Không tìm thấy Camoufox binary: {e}") from e

    @staticmethod
    def profile_dir(acc: str) -> str:
        return os.path.join(config.PROFILES_DIR, acc)

    def profile_exists(self, acc: str) -> bool:
        return os.path.isdir(self.profile_dir(acc))

    def is_running(self, acc: str) -> bool:
        return acc in self._contexts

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

            kwargs = dict(
                headless=False,
                persistent_context=True,
                user_data_dir=pdir,
                locale="vi-VN",
                humanize=True,
            )
            if self._executable:
                kwargs["executable_path"] = self._executable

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
            self._cms.pop(acc, None)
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
                await cm.__aexit__(None, None, None)
            except Exception:
                pass
            ev.info("system", "đã đóng Camoufox", account=acc)

    async def stop(self):
        for acc in list(self._contexts):
            await self.stop_account(acc)