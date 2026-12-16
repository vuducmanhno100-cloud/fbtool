"""Health check từng account. Gọi khi đang giữ page_lock của acc đó."""
import re
import time
from datetime import datetime, timedelta

from .. import config
from . import db
from . import events as ev
from . import fb

STEP_URLS = {
    "me": "https://www.facebook.com/me",
    "support": "https://www.facebook.com/support",
    "groups_feed": "https://www.facebook.com/groups/feed/",
}


async def _profile_name(page) -> str | None:
    """Tên tài khoản từ tiêu đề trang cá nhân: "(3) Vũ Đức Mạnh | Facebook" → "Vũ Đức Mạnh"."""
    try:
        title = await page.title()
    except Exception:
        return None
    name = re.sub(r"^\(\d+\+?\)\s*", "", title).split(" | ")[0].strip()
    if not name or name.lower() in ("facebook", "log in", "login", "đăng nhập", "log into facebook"):
        return None
    return name[:80]


async def _check_steps(mgr, acc, steps):
    """Trả (result, step_failed, evidence, screenshot)."""
    page = await mgr.browser.new_page(acc)
    try:
        for step in steps:
            await fb.goto(page, STEP_URLS[step])
            await mgr.step_pause()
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
            if step == "me":
                name = await _profile_name(page)
                if name:
                    db.update_acc(acc, fb_name=name)
        return "healthy", None, None, None
    finally:
        try:
            await page.close()
        except Exception:
            pass


async def run(mgr, acc, trigger, steps, reschedule=True):
    if acc not in mgr.rt:
        return "unknown"
    st = db.get_acc(acc)
    if not mgr.browser.is_running(acc):
        if st["disabled"] or not mgr.browser.profile_exists(acc):
            return st["status"]
        try:
            await mgr.browser.start_account(acc)
        except Exception as e:
            db.update_acc(acc, status="unknown", last_error=f"browser_crash: {e}",
                          next_check_at=db.ts(datetime.now() + timedelta(minutes=config.get("HEALTH_RETRY_MINUTES"))))
            ev.error("system", f"browser_crash: {e}", account=acc)
            return "unknown"

    prev = st["status"]
    db.update_acc(acc, status="checking")
    started = db.now()
    t0 = time.monotonic()
    ev.info("account", f"health check ({trigger}, {'/'.join(steps)})", account=acc)
    retry_min = config.get("HEALTH_RETRY_MINUTES")
    now = datetime.now()
    nxt = now + timedelta(minutes=config.health_config(acc)["interval_minutes"])
    error = None
    try:
        result, step_failed, evidence, shot = await _check_steps(mgr, acc, steps)
    except Exception as e:
        result, step_failed, evidence, shot = "unknown", None, None, None
        error = f"{type(e).__name__}: {e}"[:300]

    db.add_health_check(account=acc, trigger=trigger, result=result, step_failed=step_failed,
                        evidence_text=evidence or error, screenshot=shot, started_at=started)
    common = dict(last_checked=db.now(), last_check_duration_ms=int((time.monotonic() - t0) * 1000))

    if result == "unknown":
        # Acc có thể vừa bị disable trong lúc check (vd job chạy song song phát hiện checkpoint →
        # disable_account đóng context → tab health chết → exception). Không ghi đè status đã chốt.
        if db.get_acc(acc)["disabled"]:
            ev.warn("account", f"health check lỗi nhưng acc đã bị disable: {error}", account=acc)
            return "unknown"
        # lỗi khi check → không tính là bị hạn chế, thử lại sớm
        db.update_acc(acc, status="unknown", last_error=error,
                      next_check_at=db.ts(now + timedelta(minutes=retry_min)), **common)
        ev.warn("account", f"health check lỗi: {error}", account=acc)
        return "unknown"

    if result in ("logged_out", "checkpoint"):
        db.update_acc(acc, evidence_text=evidence, evidence_screenshot=shot, last_error=None,
                      next_check_at=db.ts(nxt), **common)
        await mgr.disable_account(acc, result, evidence)
        return result

    if result in ("restricted", "group_restricted"):
        flags = (st["consecutive_flags"] or 0) + 1
        if flags < 2:
            # Nghi vấn lần 1: giữ status cũ, hẹn check lại đúng các bước đã phát hiện.
            # next_check_at đẩy ra 2×retry để scheduler không chen vào check sớm hơn
            # (trước đây scheduler check lại sau 30s và chốt khóa acc ngay).
            keep = prev if prev != "checking" else "unknown"
            db.update_acc(acc, status=keep, consecutive_flags=flags, evidence_text=evidence,
                          evidence_screenshot=shot, last_error=None,
                          next_check_at=db.ts(now + timedelta(minutes=retry_min * 2)), **common)
            ev.warn("account", f"nghi vấn {result} (lần 1) — check lại sau {retry_min} phút · \"{evidence[:100]}\"",
                    account=acc, screenshot=shot)
            mgr.call_later(retry_min * 60, mgr.push_health, acc, "recheck",
                           list(dict.fromkeys(["me", step_failed])))
            return keep
        db.update_acc(acc, consecutive_flags=flags, evidence_text=evidence, evidence_screenshot=shot,
                      last_error=None, next_check_at=db.ts(nxt), **common)
        await mgr.disable_account(acc, result, evidence)
        return result

    uid = None
    try:
        uid = next((c["value"] for c in await mgr.browser.cookies(acc) if c["name"] == "c_user"), None)
    except Exception:
        pass
    if uid:
        # chống đăng nhập cùng 1 tài khoản FB vào 2 profile
        owner = next((o["account"] for o in db.all_acc_status()
                      if o["account"] != acc and o["fb_user_id"] == uid and o["account"] in config.accounts()), None)
        if owner:
            db.update_acc(acc, last_error=f"trùng tài khoản FB với {owner} — đăng nhập acc khác bằng [Fix]",
                          **common)
            await mgr.disable_account(acc, "duplicate", f"trùng tài khoản FB với {owner}")
            return "duplicate"

    upd = dict(status="healthy", consecutive_flags=0, last_error=None, evidence_text=None,
               evidence_screenshot=None, **common)
    if uid:
        upd["fb_user_id"] = uid
    if reschedule:
        upd["next_check_at"] = db.ts(nxt)
    db.update_acc(acc, **upd)
    ev.info("account", "health check OK" + (" → healthy" if prev not in ("healthy", "checking") else ""),
            account=acc)
    return "healthy"
