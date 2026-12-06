"""Health check từng account (mục 3, 13, 16.2). Gọi khi đang giữ page_lock[acc]."""
import time
from datetime import datetime, timedelta

import config
import database as db
import event_logger as ev
import fb_actions as fb

STEP_URLS = {
    "me": "https://www.facebook.com/me",
    "support": "https://www.facebook.com/support",
    "groups_feed": "https://www.facebook.com/groups/feed/",
}


async def _check_steps(mgr, acc, steps):
    """Trả về (result, step_failed, evidence, screenshot)."""
    page = await mgr.browser.new_page(acc)
    try:
        for i, step in enumerate(steps):
            await fb.goto(page, STEP_URLS[step])
            await mgr._step_pause_plain()
            kind = fb.url_kind(page.url)
            if kind:  # logged_out / checkpoint — tín hiệu chắc chắn
                return kind, step, page.url, await fb.screenshot(page, f"{acc}_health_{kind}")
            text = await fb.body_text(page)
            if step == "groups_feed":
                hit = fb.find_pattern(text, config.get("GROUP_RESTRICTION_PATTERNS"))
                if hit:
                    return "group_restricted", step, hit, await fb.screenshot(page, f"{acc}_health_group")
            hit = fb.find_pattern(text, config.get("RESTRICTION_PATTERNS"))
            if hit:
                return "restricted", step, hit, await fb.screenshot(page, f"{acc}_health_restricted")
        return "healthy", None, None, None
    finally:
        try:
            await page.close()
        except Exception:
            pass


async def run(mgr, acc, trigger, steps, reschedule=True):
    st = db.get_acc(acc)
    if not mgr.browser.is_running(acc):
        if st["disabled"] or not mgr.browser.profile_exists(acc):
            return st["status"]
        try:
            await mgr.browser.start_account(acc)
        except Exception as e:
            db.update_acc(acc, status="unknown", last_error=f"browser_crash: {e}")
            ev.error("system", f"browser_crash: {e}", account=acc)
            return "unknown"

    prev = st["status"]
    db.update_acc(acc, status="checking")
    started = db.now()
    t0 = time.monotonic()
    ev.info("account", f"health check ({trigger}, {'/'.join(steps)})", account=acc)
    retry_min = config.get("HEALTH_RETRY_MINUTES")
    interval = config.health_config(acc)["interval_minutes"]
    now = datetime.now()
    try:
        result, step_failed, evidence, shot = await _check_steps(mgr, acc, steps)
        error = None
    except Exception as e:
        result, step_failed, evidence, shot, error = "unknown", None, None, None, f"{type(e).__name__}: {e}"[:300]

    dur = int((time.monotonic() - t0) * 1000)
    db.add_health_check(account=acc, trigger=trigger, result=result, step_failed=step_failed,
                        evidence_text=evidence or error, screenshot=shot, started_at=started)
    common = dict(last_checked=db.now(), last_check_duration_ms=dur)
    nxt = now + timedelta(minutes=interval)

    if result == "unknown":
        # lỗi check → không tính restricted, thử lại sớm
        db.update_acc(acc, status="unknown", last_error=error,
                      next_check_at=db.ts(now + timedelta(minutes=retry_min)), **common)
        ev.warn("account", f"health check lỗi: {error}", account=acc)
        return "unknown"

    if result in ("logged_out", "checkpoint"):
        db.update_acc(acc, evidence_text=evidence, evidence_screenshot=shot, last_error=None,
                      next_check_at=db.ts(nxt), **common)
        await mgr.disable_account(acc, result, evidence)  # chốt ngay, tạm dừng lịch tới khi [Fix]
        return result

    if result in ("restricted", "group_restricted"):
        flags = (st["consecutive_flags"] or 0) + 1
        if flags < 2:
            # nghi vấn lần 1: giữ status cũ, check lại sau 5 phút
            keep = prev if prev not in ("checking",) else "unknown"
            db.update_acc(acc, status=keep, consecutive_flags=flags, evidence_text=evidence,
                          evidence_screenshot=shot, last_error=None, **common)
            ev.warn("account", f"nghi vấn {result} (lần 1) — check lại sau {retry_min} phút · \"{evidence[:100]}\"",
                    account=acc, screenshot=shot)
            # check lại đúng các bước đã phát hiện (không chờ sang ngày hôm sau).
            # FIX: reschedule=True — nếu recheck trả về healthy thì phải reset next_check_at,
            # tránh scheduler spam check mỗi 30s vì next_check_at đã qua.
            recheck_steps = list(dict.fromkeys(["me", step_failed]))
            mgr._loop.call_later(retry_min * 60, mgr.push_health, acc, "scheduled", recheck_steps, True)
            return keep
        db.update_acc(acc, consecutive_flags=flags, evidence_text=evidence, evidence_screenshot=shot,
                      last_error=None, next_check_at=db.ts(nxt), **common)
        await mgr.disable_account(acc, result, evidence)
        return result

    # healthy
    upd = dict(status="healthy", consecutive_flags=0, last_error=None, evidence_text=None,
               evidence_screenshot=None, **common)
    if reschedule:
        upd["next_check_at"] = db.ts(nxt)
    try:
        for c in await mgr.browser.cookies(acc):
            if c["name"] == "c_user":
                upd["fb_user_id"] = c["value"]
    except Exception:
        pass
    db.update_acc(acc, **upd)
    if prev not in ("healthy", "checking"):
        ev.info("account", "health check OK → healthy", account=acc)
    else:
        ev.info("account", "health check OK", account=acc)
    return "healthy"