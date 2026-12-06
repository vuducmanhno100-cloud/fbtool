"""Nút [Fix] / lần đầu: mở browser của chính profile acc để user tự login/xác minh.
User đóng tab → kiểm tra trùng acc → health check (16.1, 16.4). Tool không tự xử lý checkpoint."""
import asyncio

import config
import database as db
import event_logger as ev
import fb_actions as fb

_active: set[str] = set()


def is_open(acc) -> bool:
    return acc in _active


async def run_fix(mgr, acc):
    if acc in _active:
        return
    _active.add(acc)
    try:
        # FIX: check rt None trước khi dùng — acc có thể bị xóa trong lúc chờ
        rt = mgr.rt.get(acc)
        if not rt:
            ev.warn("account", "Fix bỏ qua: acc không còn trong runtime (đã bị xóa?)", account=acc)
            return

        async with rt.page_lock:  # không cho job/check chạy song song khi user đang login
            first_time = not mgr.browser.profile_exists(acc)
            await mgr.browser.start_account(acc, create_profile=True)
            if first_time:
                ev.info("account", "tạo profile lần đầu", account=acc)
            page = await mgr.browser.new_page(acc)
            await fb.goto(page, "https://www.facebook.com/")
            ev.info("account", "đã mở cửa sổ đăng nhập — login/xác minh xong thì ĐÓNG TAB đó", account=acc)
            closed = asyncio.Event()
            page.on("close", lambda _p: closed.set())
            try:
                await asyncio.wait_for(closed.wait(), timeout=config.get("LOGIN_WINDOW_TIMEOUT_MINUTES") * 60)
            except asyncio.TimeoutError:
                ev.warn("account", "hết thời gian chờ đăng nhập, vẫn chạy health check", account=acc)
                try:
                    await page.close()
                except Exception:
                    pass

            # chống login cùng 1 FB acc vào 2 profile (16.4)
            uid = None
            for c in await mgr.browser.cookies(acc):
                if c["name"] == "c_user":
                    uid = c["value"]
            if uid:
                for other in db.all_acc_status():
                    if other["account"] != acc and other["fb_user_id"] == uid and other["account"] in config.accounts():
                        db.update_acc(acc, status="unknown", disabled=1,
                                      last_error=f"trùng tài khoản FB với {other['account']}")
                        ev.error("account", f"tài khoản FB này đã dùng ở {other['account']} → từ chối", account=acc)
                        await mgr.browser.stop_account(acc)
                        return
                db.update_acc(acc, fb_user_id=uid)

            db.update_acc(acc, disabled=0, status="unknown", consecutive_flags=0, last_error=None)
            import health_checker
            await health_checker.run(mgr, acc, "on_demand", ["me", "support", "groups_feed"])
    except Exception as e:
        ev.error("account", f"Fix lỗi: {e}", account=acc)
    finally:
        _active.discard(acc)