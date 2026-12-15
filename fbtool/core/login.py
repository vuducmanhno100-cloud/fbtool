"""Cửa sổ trình duyệt cho người dùng thao tác tay trên profile của acc:
- [Fix]: tự đăng nhập / xác minh, đóng tab xong → health check (gồm kiểm tra trùng tài khoản FB).
- [Mở trình duyệt]: dùng Facebook bình thường, đóng tab là xong, không đổi trạng thái acc.
Trong lúc cửa sổ mở, tool giữ khóa trang của acc nên không job/check nào chạy chen vào."""
import asyncio

from .. import config
from . import db
from . import events as ev
from . import fb
from . import health

_active: dict[str, str] = {}   # acc -> "fix" | "browse"


def is_open(acc) -> bool:
    return acc in _active


def mode(acc) -> str | None:
    return _active.get(acc)


async def _hold_window(mgr, acc, timeout_minutes: int, create_profile: bool) -> bool:
    """Mở 1 tab Facebook, chờ người dùng đóng tab (hoặc hết giờ). True nếu acc vẫn còn & tool chưa tắt."""
    await mgr.browser.start_account(acc, create_profile=create_profile)
    page = await mgr.browser.new_page(acc)
    closed = asyncio.Event()
    page.on("close", lambda _p: closed.set())
    await fb.goto(page, "https://www.facebook.com/")
    try:
        await asyncio.wait_for(closed.wait(), timeout=timeout_minutes * 60)
    except asyncio.TimeoutError:
        ev.warn("account", f"cửa sổ mở quá {timeout_minutes} phút — tự đóng để job tiếp tục", account=acc)
        try:
            await page.close()
        except Exception:
            pass
    return acc in mgr.rt and not mgr.shutting_down


async def run_fix(mgr, acc):
    if acc in _active:
        return
    rt = mgr.rt.get(acc)
    if not rt:
        return
    _active[acc] = "fix"
    try:
        async with rt.page_lock:  # không cho job/check chạy song song khi user đang login
            first_time = not mgr.browser.profile_exists(acc)
            if first_time:
                ev.info("account", "tạo profile lần đầu", account=acc)
            ev.info("account", "mở cửa sổ đăng nhập — login/xác minh xong thì ĐÓNG TAB đó", account=acc)
            if not await _hold_window(mgr, acc, config.get("LOGIN_WINDOW_TIMEOUT_MINUTES"), create_profile=True):
                return
            db.update_acc(acc, disabled=0, status="unknown", consecutive_flags=0, last_error=None)
            await health.run(mgr, acc, "on_demand", list(config.HEALTH_STEPS))
    except Exception as e:
        ev.error("account", f"Fix lỗi: {e}", account=acc)
    finally:
        _active.pop(acc, None)


async def run_browse(mgr, acc):
    if acc in _active:
        return
    rt = mgr.rt.get(acc)
    if not rt:
        return
    _active[acc] = "browse"
    try:
        if rt.page_lock.locked():
            ev.info("account", "đang chạy nốt job/check — trình duyệt mở khi xong "
                               "(muốn mở ngay: bấm [Tạm dừng] trước)", account=acc)
        async with rt.page_lock:
            ev.info("account", "mở trình duyệt cho người dùng — dùng xong thì ĐÓNG TAB đó", account=acc)
            await _hold_window(mgr, acc, config.get("BROWSE_WINDOW_TIMEOUT_MINUTES"), create_profile=False)
            ev.info("account", "đã đóng trình duyệt người dùng, job tiếp tục", account=acc)
    except Exception as e:
        ev.error("account", f"Mở trình duyệt lỗi: {e}", account=acc)
    finally:
        _active.pop(acc, None)
