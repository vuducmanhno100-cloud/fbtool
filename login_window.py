"""Nút [Fix] / lần đầu: mở browser của chính profile acc để user tự đăng nhập / xác minh.
User đóng tab → health check (gồm kiểm tra trùng tài khoản FB). Tool không tự vượt checkpoint."""
import asyncio

import config
import database as db
import event_logger as ev
import fb_actions as fb
import health_checker

_active: set[str] = set()


def is_open(acc) -> bool:
    return acc in _active


async def run_fix(mgr, acc):
    if acc in _active:
        return
    rt = mgr.rt.get(acc)
    if not rt:
        return
    _active.add(acc)
    try:
        async with rt.page_lock:  # không cho job/check chạy song song khi user đang login
            first_time = not mgr.browser.profile_exists(acc)
            await mgr.browser.start_account(acc, create_profile=True)
            if first_time:
                ev.info("account", "tạo profile lần đầu", account=acc)
            page = await mgr.browser.new_page(acc)
            closed = asyncio.Event()
            page.on("close", lambda _p: closed.set())
            await fb.goto(page, "https://www.facebook.com/")
            ev.info("account", "đã mở cửa sổ đăng nhập — login/xác minh xong thì ĐÓNG TAB đó", account=acc)
            try:
                await asyncio.wait_for(closed.wait(), timeout=config.get("LOGIN_WINDOW_TIMEOUT_MINUTES") * 60)
            except asyncio.TimeoutError:
                ev.warn("account", "hết thời gian chờ đăng nhập, vẫn chạy health check", account=acc)
                try:
                    await page.close()
                except Exception:
                    pass
            if acc not in mgr.rt or mgr.shutting_down:  # acc bị xóa / tool đang tắt
                return
            db.update_acc(acc, disabled=0, status="unknown", consecutive_flags=0, last_error=None)
            await health_checker.run(mgr, acc, "on_demand", list(config.HEALTH_STEPS))
    except Exception as e:
        ev.error("account", f"Fix lỗi: {e}", account=acc)
    finally:
        _active.discard(acc)
