"""Visibility check (ghosting, mục 2) + check chéo giữa các acc (16.3)."""
import asyncio
from datetime import datetime

import config
import database as db
import event_logger as ev
import fb_actions as fb


async def _look_for_comment(mgr, checker, post_url, text, tag):
    page = await mgr.browser.new_page(checker)
    try:
        await fb.goto(page, post_url)
        # FIX: visibility check không cần pause dài như comment job — chỉ cần
        # page load xong để check DOM. Giảm 5s → 2s.
        await asyncio.sleep(2)
        if fb.url_kind(page.url):
            return "unverified", None, f"{checker} bị {fb.url_kind(page.url)}"
        if await fb.content_unavailable(page):
            return "unverified", await fb.screenshot(page, tag), f"{checker} không xem được bài (chưa join group?)"
        if await fb.needs_join_group(page):
            return "unverified", await fb.screenshot(page, tag), f"{checker} chưa join group"
        await fb.switch_sort_all(page)
        # FIX: pause ngắn sau switch sort — trước đây 5s, giảm còn 1s.
        await asyncio.sleep(1)
        # FIX: scrolls 8 → 5 — đủ cho hầu hết trường hợp, giảm lock hold ~5s.
        # Comment job cùng acc không bị block quá lâu.
        r = await fb.find_comment_text(page, text, scrolls=5)
        shot = await fb.screenshot(page, tag)
        return ("visible" if r["found"] else "hidden"), shot, None
    finally:
        try:
            await page.close()
        except Exception:
            pass


async def run_visibility(mgr, checker, task):
    job = db.get_job(task["job_id"])
    if not job or job["status"] not in ("done", "uncertain"):
        return
    is_uncertain = job["status"] == "uncertain"
    recheck = task.get("recheck")

    try:
        result, shot, note = await _look_for_comment(
            mgr, checker, job["post_url"], job["comment_text"], f"vis_job{job['id']}_by_{checker}")
    except Exception as e:
        result, shot, note = "unverified", None, f"lỗi: {e}"

    if result == "unverified":
        nxt = [c for c in task.get("candidates", []) if mgr.acc_active(c)]
        if nxt:
            mgr.push_bg(nxt[0], {**task, "candidates": nxt[1:]})
            return
        if recheck:
            ev.info("visibility", f"re-check không thực hiện được ({note})", account=job["account"], job_id=job["id"])
            return
        db.update_job(job["id"], visibility="unverified", visibility_checked_by=checker)
        ev.warn("visibility", f"visibility_unverified: {note} — tự kiểm tra tay",
                account=job["account"], job_id=job["id"], screenshot=shot)
        return

    old = job["visibility"]

    if is_uncertain and result == "visible":
        db.update_job(job["id"], status="done", visibility="visible",
                      visibility_checked_by=checker,
                      error=f"[verified visible by {checker}] " + (job["error"] or ""))
        ev.info("visibility",
                f"job #{job['id']} uncertain → done (comment thấy bởi {checker})",
                account=job["account"], job_id=job["id"], screenshot=shot)
        return

    db.update_job(job["id"], visibility=result, visibility_checked_by=checker)
    label = "re-check " if recheck else ""

    if result == "hidden":
        if is_uncertain:
            ev.warn("visibility",
                    f"{label}comment không thấy bởi {checker} — job uncertain, "
                    f"nhiều khả năng CHƯA đăng (không phải ghosting) · xem screenshot + tự kiểm tra",
                    account=job["account"], job_id=job["id"], screenshot=shot)
        else:
            ev.error("visibility",
                     f"ghosting_detected: {label}acc {checker} không thấy comment",
                     account=job["account"], job_id=job["id"], screenshot=shot)
    else:
        msg = f"{label}visibility = visible (checked by {checker})"
        if recheck and old == "hidden":
            msg += " — trước đó hidden"
        ev.info("visibility", msg, account=job["account"], job_id=job["id"], screenshot=shot)


def schedule_cross_checks(mgr):
    healthy = [a for a in mgr.rt if mgr.acc_active(a) and db.get_acc_status(a) == "healthy"]
    if len(healthy) < 2:
        ev.info("account", "cross_check_skipped: cần ít nhất 2 acc healthy")
        return
    shift = datetime.now().toordinal() % len(healthy)
    order = healthy[shift:] + healthy[:shift]
    for i, checker in enumerate(order):
        target = order[(i + 1) % len(order)]
        mgr.push_bg(checker, {"type": "cross", "target": target})
    ev.info("account", "lên lịch check chéo: " + ", ".join(
        f"{order[i]}→{order[(i + 1) % len(order)]}" for i in range(len(order))))


async def run_cross_check(mgr, checker, target):
    profile_url = config.account_raw(target).get("profile_url")
    profile_result, comment_result, job_id, shot = "error", "comment_unverified", None, None
    page = await mgr.browser.new_page(checker)
    try:
        if profile_url:
            await fb.goto(page, profile_url)
            await asyncio.sleep(2)  # ngắn hơn _step_pause_plain(5s) — chỉ cần profile render
            if fb.url_kind(page.url):
                profile_result = "error"
            elif await fb.content_unavailable(page):
                profile_result = "profile_not_visible"
            else:
                profile_result = "profile_visible"
            shot = await fb.screenshot(page, f"cross_{checker}_to_{target}")
        else:
            profile_result = "error"
            ev.warn("account", f"check chéo: {target} chưa cấu hình profile_url", account=target)
    except Exception as e:
        ev.warn("account", f"check chéo profile lỗi: {e}", account=target)
    finally:
        try:
            await page.close()
        except Exception:
            pass

    job = db.latest_done_job(target, hours=24)
    if job:
        job_id = job["id"]
        try:
            r, s2, _ = await _look_for_comment(mgr, checker, job["post_url"], job["comment_text"],
                                               f"cross_job{job_id}_by_{checker}")
            comment_result = {"visible": "comment_visible", "hidden": "comment_not_visible"}.get(r, "comment_unverified")
            shot = s2 or shot
        except Exception:
            comment_result = "comment_unverified"

    db.add_cross_check(checker=checker, target=target, profile_result=profile_result,
                       comment_result=comment_result, job_id=job_id, screenshot=shot)
    st = db.get_acc(target)
    bad = profile_result == "profile_not_visible" or comment_result == "comment_not_visible"
    t = datetime.now().strftime("%H:%M")
    if bad:
        warns = (st["cross_check_warnings"] or 0) + 1
        what = "profile không hiển thị" if profile_result == "profile_not_visible" else "comment không hiển thị"
        db.update_acc(target, last_cross_check=db.now(), cross_check_warnings=warns,
                      cross_check_summary=f"⚠ {what} với {checker} ({t})")
        if warns >= 2:
            ev.error("account", f"cross_check_warning {warns} ngày liên tiếp: {what} với {checker} — nên bấm [Check]",
                     account=target, screenshot=shot)
        else:
            ev.warn("account", f"cross_check_warning: {what} với {checker} (không tự chặn acc)",
                    account=target, screenshot=shot)
    else:
        db.update_acc(target, last_cross_check=db.now(), cross_check_warnings=0,
                      cross_check_summary=f"✓ bởi {checker} ({t})")
        ev.info("account", f"check chéo OK bởi {checker} ({profile_result}, {comment_result})", account=target)