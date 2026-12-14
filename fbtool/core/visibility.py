"""Kiểm tra comment (acc khác mở đúng comment theo comment_id → phát hiện bị ẩn) + check chéo giữa các acc.
Thuật toán chọn acc / comment ngẫu nhiên nằm ở manager.dispatch_verifications."""
import asyncio
from datetime import datetime

from .. import config
from . import db
from . import events as ev
from . import fb


async def _look_for_comment(mgr, checker, job: dict, want_shot) -> tuple[str, str | None, str | None, str]:
    """Trả (visible|hidden|unverified, ảnh, ghi chú, cách kiểm tra id|text).
    Có comment_id: mở link ?comment_id=... (Facebook đưa đúng comment đó lên đầu) và tìm đúng ID — không nhầm với
    comment cùng nội dung của acc khác. Không có ID: tìm theo nội dung như cũ.
    want_shot(result) quyết định có chụp ảnh không (mỗi comment chỉ cần 1 ảnh)."""
    cid = job.get("comment_id")
    method = "id" if cid else "text"
    tag = f"job{job['id']}_check_by_{checker}"
    page = await mgr.browser.new_page(checker)
    try:
        await fb.goto(page, job["comment_permalink"] if cid and job.get("comment_permalink") else job["post_url"])
        await asyncio.sleep(2)
        kind = fb.url_kind(page.url)
        if kind:
            return "unverified", None, f"{db.label(checker)} bị {kind}", method
        if await fb.content_unavailable(page):
            return "unverified", None, f"{db.label(checker)} không xem được bài (chưa join group?)", method
        if fb.is_reel(page.url):
            if not await fb.open_comments(page):
                return "unverified", None, f"{db.label(checker)} không mở được khung bình luận reel", method
        elif await fb.needs_join_group(page):
            return "unverified", None, f"{db.label(checker)} chưa join group", method
        found = bool(cid) and await fb.find_comment_by_id(page, cid, scrolls=3)
        if not found:  # không có ID, hoặc ID sai / Facebook đổi HTML → tìm theo nội dung rồi mới kết luận
            if cid:
                method = "id+text"
                await fb.goto(page, job["post_url"])
                await asyncio.sleep(2)
                if fb.is_reel(page.url):
                    await fb.open_comments(page)
            await fb.switch_sort_all(page)
            await asyncio.sleep(1)
            found = (await fb.find_comment_text(page, job["comment_text"], scrolls=5))["found"]
        result = "visible" if found else "hidden"
        shot = await fb.screenshot(page, tag) if want_shot(result) else None
        return result, shot, None, method
    finally:
        try:
            await page.close()
        except Exception:
            pass


async def run_visibility(mgr, checker, task):
    """1 lượt kiểm tra do dispatcher giao: ghi vào comment_checks rồi tính lại kết luận của comment."""
    job = db.get_job(task["job_id"])
    if not job or job["status"] not in ("done", "uncertain"):
        return
    jid, poster = job["id"], job["account"]
    prev = task.get("prev", "pending")
    history = db.comment_checks(jid)
    have_hidden_shot = any(c["result"] == "hidden" and c["screenshot"] for c in history)

    def want_shot(result):  # ảnh đầu tiên của comment + 1 ảnh bằng chứng khi phát hiện bị ẩn
        return not job["screenshot"] or (result == "hidden" and not have_hidden_shot)

    try:
        result, shot, note, method = await _look_for_comment(mgr, checker, job, want_shot)
    except Exception as e:
        result, shot, note, method = "unverified", None, f"lỗi: {e}", "id" if job.get("comment_id") else "text"
    db.add_comment_check(jid, checker, result, method, note, shot)
    if shot:
        db.update_job(jid, screenshot=shot)

    who = db.label(checker)
    how = "" if method == "id" else " (tìm theo nội dung)"
    if result == "unverified":
        db.update_job(jid, visibility=prev)  # trả lại hàng đợi, acc khác sẽ bốc
        ev.info("visibility", f"{who} không kiểm tra được: {note}", account=poster, job_id=jid)
        return

    if checker == poster:  # chủ comment tự kiểm tra (không còn acc nào khác) — chỉ biết còn hay đã bị xóa
        if result == "visible":
            db.update_job(jid, visibility="visible", visibility_checked_by=checker,
                          **({"status": "done", "error": None} if job["status"] == "uncertain" else {}))
            ev.info("visibility", "comment còn trên bài (chính chủ kiểm tra — không phát hiện được bị ẩn)",
                    account=poster, job_id=jid, screenshot=shot)
        else:
            db.update_job(jid, visibility="hidden", visibility_checked_by=checker)
            ev.error("visibility", "comment không còn trên bài (bị xóa hoặc đang chờ duyệt)",
                     account=poster, job_id=jid, screenshot=shot)
        return

    if result == "visible":
        fields = dict(visibility="visible", visibility_checked_by=checker)
        if job["status"] == "uncertain":
            fields.update(status="done", error=None)
        db.update_job(jid, **fields)
        ev.info("visibility", f"comment hiển thị ✓ ({who} thấy{how})", account=poster, job_id=jid, screenshot=shot)
        return

    hidden_by = {c["checker"] for c in db.comment_checks(jid) if c["result"] == "hidden" and c["checker"] != poster}
    need = max(1, config.get("HIDDEN_CONFIRMATIONS"))
    if len(hidden_by) >= need:
        db.update_job(jid, visibility="hidden", visibility_checked_by=checker)
        names = ", ".join(db.label(a) for a in sorted(hidden_by))
        if job["status"] == "uncertain":
            ev.warn("visibility", f"{names} đều không thấy comment — nhiều khả năng CHƯA đăng{how}",
                    account=poster, job_id=jid, screenshot=shot)
        else:
            ev.error("visibility", f"comment bị ẩn: {names} đều không thấy{how}", account=poster, job_id=jid,
                     screenshot=shot)
    else:
        db.update_job(jid, visibility="suspect", visibility_checked_by=checker)
        ev.warn("visibility", f"{who} không thấy comment{how} — chờ thêm {need - len(hidden_by)} acc khác xác nhận",
                account=poster, job_id=jid, screenshot=shot)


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
            r, s2, _, _ = await _look_for_comment(mgr, checker, job, lambda _r: True)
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
