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
    Binary Camoufox thực tế có tên 'firefox.exe'/'firefox' (Camoufox bundle
    Firefox đã patch), không phải 'camoufox.exe'. Vì vậy phải tìm cả 2 tên."""
    if not os.path.isdir(d):
        return None
    fallback = []
    for root, _dirs, files in os.walk(d):
        for f in files:
            lf = f.lower()
            # Ưu tiên camoufox.exe / camoufox
            if lf in ("camoufox.exe", "camoufox"):
                return os.path.join(root, f)
            # Camoufox bundle thực tế là firefox.exe / firefox
            if lf in ("firefox.exe", "firefox"):
                return os.path.join(root, f)
            # Fallback: file bắt đầu bằng camoufox/firefox
            if lf.startswith(("camoufox", "firefox")):
                fallback.append(os.path.join(root, f))
    return fallback[0] if fallback else None


def _bundled_camoufox_exe() -> str | None:
    """Trong EXE: Camoufox binary được bundle trong camoufox_bin/ (xem build.spec).
    Dev: trả None → Camoufox tự dùng binary trong cache."""
    if not getattr(sys, "frozen", False):
        return None
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return None
    bundled = os.path.join(base, "camoufox_bin")
    exe = _find_binary_in_dir(bundled)
    if exe is None:
        listing = os.listdir(bundled) if os.path.isdir(bundled) else "(missing)"
        ev.warn("system",
                f"Không tìm thấy binary Camoufox trong bundle {bundled} "
                f"(nội dung: {listing}). Build lại bằng build.bat.")
    return exe


class BrowserManager:
    def __init__(self):
        self._cms: dict[str, AsyncCamoufox] = {}
        self._contexts: dict[str, BrowserContext] = {}
        self._start_locks: dict[str, asyncio.Lock] = {}
        self._executable = _bundled_camoufox_exe()

    async def start(self):
        """Verify Camoufox binary sẵn sàng. Fail sớm với message rõ ràng."""
        # 1. Bundle trong EXE
        if self._executable is not None:
            if not os.path.isfile(self._executable):
                raise RuntimeError(
                    f"Bundle Camoufox lỗi: {self._executable} không tồn tại. "
                    "Build lại bằng build.bat."
                )
            ev.info("system", f"Camoufox bundle: {self._executable}")
            return

        # 2. Cache (dev mode hoặc EXE không bundle)
        try:
            from camoufox.pkgman import camoufox_path
            p = camoufox_path()
            if p and os.path.isfile(str(p)):
                self._executable = str(p)
                ev.info("system", f"Camoufox cache: {p}")
                return
        except ImportError:
            pass
        except Exception as e:
            ev.warn("system", f"camoufox_path() lỗi: {e}")

        # 3. Path phổ biến — fallback cuối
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
                self._executable = cand
                ev.info("system", f"Camoufox tìm thấy: {cand}")
                return

        raise RuntimeError(
            "Không tìm thấy Camoufox binary.\n"
            "Dev:  chạy  python -m camoufox fetch\n"
            "EXE:  build lại bằng build.bat (đã tự chạy camoufox fetch)."
        )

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

            # Camoufox launch options. LƯU Ý:
            # - KHÔNG set viewport: Camoufox tự randomize theo fingerprint, set tay phá stealth.
            # - KHÔNG set user_agent: Camoufox tự sinh theo fingerprint OS/locale.
            # - humanize=True: cursor/keystroke như người (~+15% latency, đáng cho FB).
            # - block_webrtc=True: chặn WebRTC leak IP nội bộ.
            # - disable_coop=True: tránh FB popup login lỗi Cross-Origin-Opener-Policy.
            # - geoip chỉ set khi có proxy (không set vì user dùng IP VN thật).
            kwargs = dict(
                headless=False,           # BẮT BUỘC false — headless bị FB detect
                persistent_context=True,
                user_data_dir=pdir,
                locale="vi-VN",
                humanize=True,
                block_webrtc=True,
                disable_coop=True,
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
            cm = self._cms.pop(acc, None)
            # Browser tự đóng (user tắt window / crash). Cố gọi __aexit__ để dọn process,
            # nhưng nếu browser đã chết thì có thể treo → chạy trong task nền với timeout.
            if cm is not None:
                async def _cleanup():
                    try:
                        await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=5)
                    except Exception:
                        pass
                try:
                    asyncio.create_task(_cleanup())
                except RuntimeError:
                    pass  # không có event loop (shutdown) → bỏ qua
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
                # Timeout 15s: nếu browser treo (FB tab đang chặn close) → force kill,
                # tránh tool bị treo cứng khi shutdown hoặc đóng acc.
                await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=15)
            except Exception:
                pass
            ev.info("system", "đã đóng Camoufox", account=acc)

    async def stop(self):
        for acc in list(self._contexts):
            await self.stop_account(acc)