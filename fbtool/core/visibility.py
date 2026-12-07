"""Kiểm tra comment sau khi đăng (1 lần, kèm 1 ảnh chụp; phát hiện bị ẩn) + check chéo giữa các acc."""
import asyncio
from datetime import datetime

from .. import config
from . import db
from . import events as ev
from . import fb


async def _look_for_comment(mgr, checker, post_url, text, tag):
    """Trả (visible|hidden|unverified, screenshot, ghi_chú)."""
    page = await mgr.browser.new_page(checker)
    try:
        await fb.goto(page, post_url)
        await asyncio.sleep(2)
        kind = fb.url_kind(page.url)
        if kind:
            return "unverified", None, f"{checker} bị {kind}"
        if await fb.content_unavailable(page):
            return "unverified", await fb.screenshot(page, tag), f"{checker} không xem được bài (chưa join group?)"
        if fb.is_reel(page.url):
            if not await fb.open_comments(page):
                return "unverified", await fb.screenshot(page, tag), f"{checker} không mở được khung bình luận reel"
        elif await fb.needs_join_group(page):
            return "unverified", await fb.screenshot(page, tag), f"{checker} chưa join group"
        await fb.switch_sort_all(page)
        await asyncio.sleep(1)
        r = await fb.find_comment_text(page, text, scrolls=5)
        return ("visible" if r["found"] else "hidden"), await fb.screenshot(page, tag), None
    finally:
        try:
            await page.close()
        except Exception:
            pass


async def run_visibility(mgr, checker, task):
    """Chạy VERIFY_AFTER_MINUTES phút sau khi đăng: mở bài, tìm comment, chụp 1 ảnh, cập nhật trạng thái job."""
    job = db.get_job(task["job_id"])
    if not job or job["status"] not in ("done", "uncertain"):
        return
    jid, poster = job["id"], job["account"]
    who = db.label(checker)
    try:
        result, shot, note = await _look_for_comment(
            mgr, checker, job["post_url"], job["comment_text"], f"job{jid}_check_by_{checker}")
    except Exception as e:
        result, shot, note = "unverified", None, f"lỗi: {e}"

    if result == "unverified":
        nxt = [c for c in task.get("candidates", []) if mgr.acc_active(c)]
        if nxt and mgr.push_bg(nxt[0], {**task, "candidates": nxt[1:]}):
            return
        db.update_job(jid, visibility="unverified", visibility_checked_by=checker, screenshot=shot or job["screenshot"])
        ev.warn("visibility", f"không kiểm tra được comment: {note} — tự kiểm tra tay",
                account=poster, job_id=jid, screenshot=shot)
        return

    fields = dict(visibility=result, visibility_checked_by=checker)
    if shot:
        fields["screenshot"] = shot
    if job["status"] == "uncertain" and result == "visible":
        fields.update(status="done", error=None)
        ev.info("visibility", f"chưa chắc → đã đăng ✓ ({who} thấy comment)", account=poster, job_id=jid, screenshot=shot)
    elif result == "hidden":
        if job["status"] == "uncertain":
            ev.warn("visibility", f"{who} không thấy comment — nhiều khả năng CHƯA đăng · xem ảnh + tự kiểm tra",
                    account=poster, job_id=jid, screenshot=shot)
        elif checker == poster:
            ev.error("visibility", "comment không còn trên bài (bị xóa hoặc đang chờ duyệt)",
                     account=poster, job_id=jid, screenshot=shot)
        else:
            ev.error("visibility", f"comment bị ẩn: {who} không thấy comment", account=poster, job_id=jid,
                     screenshot=shot)
    else:
        ev.info("visibility", f"comment hiển thị ✓ (kiểm tra bởi {who})", account=poster, job_id=jid, screenshot=shot)
    db.update_job(jid, **fields)


def schedule_cross_checks(mgr):
    healthy = [a for a in mgr.rt if mgr.acc_active(a) and db.get_acc(a)["status"] == "healthy"]
    if len(healthy) < 2:
        ev.info("account", "cross_check_skipped: cần ít nhất 2 acc healthy")
        return
    shift = datetime.now().toordinal() % len(healthy)
    order = healthy[shift:] + healthy[:shift]
    pairs = [(order[i], order[(i + 1) % len(order)]) for i in range(len(order))]
    for checker, target in pairs:
        mgr.push_bg(checker, {"type": "cross", "target": target})
    ev.info("account", "lên lịch check chéo: " + ", ".join(f"{c}→{t}" for c, t in pairs))


async def run_cross_check(mgr, checker, target):
    if target not in mgr.rt:
        return
    profile_url = config.account_raw(target).get("profile_url")
    profile_result, comment_result, job_id, shot = "skipped", "comment_unverified", None, None
    if profile_url:
        page = await mgr.browser.new_page(checker)
        try:
            await fb.goto(page, profile_url)
            await asyncio.sleep(2)
            if fb.url_kind(page.url):
                profile_result = "error"
            elif await fb.content_unavailable(page):
                profile_result = "profile_not_visible"
            else:
                profile_result = "profile_visible"
            shot = await fb.screenshot(page, f"cross_{checker}_to_{target}")
        except Exception as e:
            profile_result = "error"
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
            pass

    db.add_cross_check(checker=checker, target=target, profile_result=profile_result,
                       comment_result=comment_result, job_id=job_id, screenshot=shot)
    t = datetime.now().strftime("%H:%M")
    if profile_result == "profile_not_visible" or comment_result == "comment_not_visible":
        warns = (db.get_acc(target)["cross_check_warnings"] or 0) + 1
        what = "profile không hiển thị" if profile_result == "profile_not_visible" else "comment không hiển thị"
        db.update_acc(target, last_cross_check=db.now(), cross_check_warnings=warns,
                      cross_check_summary=f"⚠ {what} với {checker} ({t})")
        if warns >= 2:
            ev.error("account", f"cross_check_warning {warns} lần liên tiếp: {what} với {checker} — nên bấm [Check]",
                     account=target, screenshot=shot)
        else:
            ev.warn("account", f"cross_check_warning: {what} với {checker} (không tự chặn acc)",
                    account=target, screenshot=shot)
    else:
        db.update_acc(target, last_cross_check=db.now(), cross_check_warnings=0,
                      cross_check_summary=f"✓ bởi {checker} ({t})")
        note = "" if profile_url else " · chưa cấu hình profile_url"
        ev.info("account", f"check chéo OK bởi {checker} ({profile_result}, {comment_result}){note}",
                account=target)
