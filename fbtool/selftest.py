"""`FBCommentTool.exe --selftest` (make selftest gọi): kiểm tra seed DB + mở Camoufox headless.
Kết quả ghi vào logs/selftest.txt, mã thoát 0 = OK."""
import asyncio
import os
import traceback

from . import __version__, config


def run() -> int:
    out = os.path.join(config.LOG_DIR, "selftest.txt")
    try:
        from camoufox.async_api import AsyncCamoufox

        from .core.browser import ensure_browser

        if config.FROZEN and not os.path.exists(config.resource_path("seed.db")):
            raise RuntimeError("thiếu seed.db trong bản build")
        path, _ = ensure_browser()

        async def launch():
            async with AsyncCamoufox(headless=True, humanize=False) as b:
                page = await b.new_page()
                await page.goto("about:blank")
                return await page.evaluate("() => navigator.userAgent")

        ua = asyncio.run(launch())
        msg, code = f"OK {__version__}\nUA: {ua}\nCamoufox: {path}", 0
    except Exception:
        msg, code = "FAIL:\n" + traceback.format_exc(), 1
    with open(out, "w", encoding="utf-8") as f:
        f.write(msg + "\n")
    return code
