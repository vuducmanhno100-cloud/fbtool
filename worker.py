"""Queue + worker + scheduler cho từng account (mục 9, 12, 13, 15, 16).

Mỗi account:
  comment_queue — job user submit (job_id), giữa 2 job nghỉ MIN_DELAY_BETWEEN_JOBS (ngoài lock)
  bg_queue      — health_check / visibility / cross_check
  page_lock     — tại 1 thời điểm chỉ 1 task dùng browser của acc
"""
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

import config
import database as db
import event_logger as ev
import fb_actions as fb
from browser_manager import BrowserManager, ProfileMissing, ProfileLocked


class TaskCancelled(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass
class JobCtx:
    job_id: int
    acc: str
    submitted: bool = False
    cancel_reason: str | None = None


@dataclass
class AccountRuntime:
    acc: str
    comment_queue: asyncio.Queue
    bg_queue: asyncio.Queue
    page_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    in_queue: set = field(default_factory=set)
    bg_waiting: bool = False
    pending_health: bool = False
    current: JobCtx | None = None
    tasks: list = field(default_factory=list)


def is_network_error(exc) -> bool:
    if isinstance(exc, (PlaywrightTimeout, asyncio.TimeoutError, TimeoutError)):
        return True
    if isinstance(exc, PlaywrightError):
        m = str(exc)
        return "net::ERR" in m or "NS_ERROR" in m or "NS_BINDING" in m or "Connection" in m
    return False


class Manager:
    def __init__(self, browser: BrowserManager):
        self.browser = browser
        self.rt: dict[str, AccountRuntime] = {}
        self.shutting_down = False
        self._scheduler_task = None
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------ lifecycle
    def _make_runtime(self, acc):
        return AccountRuntime(
            acc=acc,
            comment_queue=asyncio.Queue(maxsize=config.get("COMMENT_QUEUE_MAX")),
            bg_queue=asyncio.Queue(maxsize=config.get("BG_QUEUE_MAX")),
        )

    async def start(self):
        self._loop = asyncio.get_running_loop()
        self._recover()
        accs = config.accounts()
        interval_default = config.get("HEALTH_CHECK_DEFAULT")["interval_minutes"]
        for i, acc in enumerate(accs):
            await self.add_account_runtime(acc, start_browser=True)
            st = db.get_acc(acc)
            if not st["next_check_at"]:
                # Stagger lịch: acc0 check ngay, acc i check sau i*interval/n.
                offset = i * interval_default / max(1, len(accs))
                db.update_acc(acc, next_check_at=db.ts(datetime.now() + timedelta(minutes=offset)))

        if config.get("AUTO_START_HEALTH_CHECK"):
            # Mục 15.7: mọi acc phải có kết quả check ngay sau khi mở tool.
            # - Acc đã tới hạn (hoặc chưa có lịch): check bình thường → health_checker
            #   tự dời next_check_at = now + interval (reschedule=True).
            # - Acc CHƯA tới hạn: vẫn check để có status trên dashboard, nhưng
            #   reschedule=False để GIỮ NGUYÊN next_check_at (preserve stagger).
            #   Lưu ý: reschedule=False chỉ có tác dụng ở nhánh healthy của health_checker
            #   (nhánh logged_out/checkpoint/restricted luôn update next_check_at —
            #   chấp nhận được vì acc đã có vấn đề thì lịch stagger không còn quan trọng).
            now = datetime.now()
            for acc in accs:
                if not self.acc_active(acc):
                    continue
                nxt = db.parse(db.get_acc(acc)["next_check_at"])
                if not nxt or now >= nxt:
                    self.push_health(acc, "scheduled")
                else:
                    self.push_health(acc, "startup", reschedule=False)

        if not db.meta_get("next_cross_check_at"):
            half = config.get("CROSS_CHECK_INTERVAL_MINUTES") / 2
            db.meta_set("next_cross_check_at", db.ts(datetime.now() + timedelta(minutes=half)))
        self._scheduler_task = asyncio.create_task(self._scheduler())

    def _recover(self):
        failed, uncertain, queued = db.recover_jobs()
        for acc in config.accounts():
            st = db.get_acc(acc)
            if st["status"] not in config.get("BLOCK_JOB_STATUSES") or st["status"] == "no_profile":
                db.update_acc(acc, status="unknown", consecutive_flags=st["consecutive_flags"] or 0)
        if failed or uncertain or queued:
            ev.info("system", f"Recovery: {len(queued)} job re-enqueue, {failed} failed, {uncertain} uncertain")

    async def add_account_runtime(self, acc, start_browser=True):
        if acc in self.rt:
            return
        rt = self._make_runtime(acc)
        self.rt[acc] = rt
        rt.tasks = [asyncio.create_task(self._comment_worker(acc)),
                    asyncio.create_task(self._bg_worker(acc))]
        st = db.get_acc(acc)
        if not self.browser.profile_exists(acc):
            db.update_acc(acc, status="no_profile", disabled=1,
                          last_error="chưa có profile — bấm [Fix] để đăng nhập lần đầu")
            return
        if st["status"] == "no_profile":
            db.update_acc(acc, status="unknown", disabled=0)
        if start_browser and not st["disabled"]:
            try:
                await self.browser.start_account(acc)
            except ProfileLocked as e:
                db.update_acc(acc, status="unknown", last_error=str(e))
                ev.error("system", f"{e}. Kiểm tra xem tool có đang chạy ở cửa sổ khác không.", account=acc)
            except Exception as e:
                db.update_acc(acc, status="unknown", last_error=f"browser_crash: {e}")
                ev.error("system", f"browser_crash khi mở: {e}", account=acc)
        self.refill(acc)

    async def remove_account_runtime(self, acc):
        rt = self.rt.pop(acc, None)
        if rt:
            for t in rt.tasks:
                t.cancel()
        await self.browser.stop_account(acc)

    async def shutdown(self):
        if self.shutting_down:
            return
        self.shutting_down = True
        ev.info("system", "Đang tắt tool: chờ task đang chạy xong...")
        if self._scheduler_task:
            self._scheduler_task.cancel()
        for rt in self.rt.values():
            if rt.current and not rt.current.submitted:
                rt.current.cancel_reason = "shutdown"

        async def wait_all():
            for rt in self.rt.values():
                async with rt.page_lock:
                    pass
        try:
            await asyncio.wait_for(wait_all(), timeout=config.get("SHUTDOWN_TIMEOUT"))
        except asyncio.TimeoutError:
            ev.warn("system", "Quá SHUTDOWN_TIMEOUT, force close. Job dở sẽ được recovery lần sau.")
        for rt in self.rt.values():
            for t in rt.tasks:
                t.cancel()
        await self.browser.stop()

    # ------------------------------------------------------------ helpers
    def acc_active(self, acc) -> bool:
        st = db.get_acc(acc)
        return acc in self.rt and not st["disabled"] and st["status"] not in config.get("BLOCK_JOB_STATUSES")

    def is_blocked(self, acc) -> bool:
        st = db.get_acc(acc)
        return bool(st["disabled"]) or st["status"] in config.get("BLOCK_JOB_STATUSES")

    def refill(self, acc):
        rt = self.rt.get(acc)
        if not rt or self.shutting_down:
            return
        space = rt.comment_queue.maxsize - rt.comment_queue.qsize()
        if space <= 0:
            return
        for row in db.queued_ready(acc, rt.comment_queue.maxsize * 2):
            if space <= 0:
                break
            if row["id"] in rt.in_queue:
                continue
            try:
                rt.comment_queue.put_nowait(row["id"])
                rt.in_queue.add(row["id"])
                space -= 1
            except asyncio.QueueFull:
                break

    def push_bg(self, acc, task: dict) -> bool:
        rt = self.rt.get(acc)
        if not rt:
            return False
        if task["type"] == "health" and rt.pending_health:
            return True
        try:
            rt.bg_queue.put_nowait(task)
            if task["type"] == "health":
                rt.pending_health = True
            return True
        except asyncio.QueueFull:
            ev.warn("system", f"bg_queue đầy, bỏ task {task['type']}", account=acc)
            return False

    def push_health(self, acc, trigger, steps=None, reschedule=True):
        if steps is None:
            steps = config.health_config(acc)["steps"] if trigger != "on_demand" else ["me", "support", "groups_feed"]
        return self.push_bg(acc, {"type": "health", "trigger": trigger, "steps": steps, "reschedule": reschedule})

    def visibility_candidates(self, poster) -> list[str]:
        cands = [a for a in self.rt if a != poster and self.acc_active(a)
                 and db.get_acc_status(a) == "healthy"]
        cands += [a for a in self.rt if a != poster and self.acc_active(a) and a not in cands]
        return sorted(cands, key=lambda a: self.rt[a].bg_queue.qsize())

    def schedule_visibility(self, job_id, poster, recheck=False, delay=0):
        cands = self.visibility_candidates(poster)
        if not cands:
            if not recheck:
                db.update_job(job_id, visibility="unverified")
                ev.warn("visibility", "visibility_unverified: không có acc khác để check", account=poster, job_id=job_id)
            return

        def _push():
            if self.shutting_down:
                return
            c = self.visibility_candidates(poster)
            if c:
                self.push_bg(c[0], {"type": "visibility", "job_id": job_id, "candidates": c[1:], "recheck": recheck})

        if delay:
            self._loop.call_later(delay, _push)
        else:
            _push()

    # ------------------------------------------------------------ disable / enable (16.1)
    async def disable_account(self, acc, status, evidence=None):
        st = db.get_acc(acc)
        if st["disabled"]:
            return
        db.update_acc(acc, status=status, disabled=1)
        n = db.cancel_queued_for_account(acc, f"account_blocked: {status}")
        rt = self.rt.get(acc)
        ev.error("account", f"chốt {status} → tắt acc, hủy {n} job đang chờ"
                 + (f" · \"{evidence[:120]}\"" if evidence else ""), account=acc)
        if not rt:
            return
        rt.in_queue.clear()
        while not rt.bg_queue.empty():
            t = rt.bg_queue.get_nowait()
            if t["type"] == "visibility":
                nxt = [c for c in t["candidates"] if self.acc_active(c)]
                if nxt:
                    self.push_bg(nxt[0], {**t, "candidates": nxt[1:]})
                elif not t.get("recheck"):
                    db.update_job(t["job_id"], visibility="unverified")
        rt.pending_health = False
        if rt.current and not rt.current.submitted:
            rt.current.cancel_reason = "account_blocked"
        if not config.get("AUTO_CLOSE_BROWSER_ON_BLOCK"):
            return

        async def close_when_free():
            try:
                await asyncio.wait_for(rt.page_lock.acquire(), timeout=config.get("SHUTDOWN_TIMEOUT"))
                try:
                    await self.browser.stop_account(acc)
                finally:
                    rt.page_lock.release()
            except asyncio.TimeoutError:
                await self.browser.stop_account(acc)

        if rt.page_lock.locked():
            asyncio.create_task(close_when_free())
        else:
            await self.browser.stop_account(acc)

    async def enable_account(self, acc):
        if not self.browser.profile_exists(acc):
            raise ProfileMissing("chưa có profile, dùng [Fix] để đăng nhập")
        rt = self.rt.get(acc)
        if not rt:
            raise RuntimeError("acc chưa có runtime")
        # Acquire page_lock khi mở lại browser — tránh race với export
        async with rt.page_lock:
            db.update_acc(acc, disabled=0)
            await self.browser.start_account(acc)
        ev.info("account", "user bật lại acc → chạy health check", account=acc)
        self.push_health(acc, "on_demand")

    # ------------------------------------------------------------ workers
    async def _comment_worker(self, acc):
        rt = self.rt[acc]
        while not self.shutting_down:
            job_id = await rt.comment_queue.get()
            rt.in_queue.discard(job_id)
            try:
                job = db.get_job(job_id)
                if not job or job["status"] != "queued":
                    continue
                if job["not_before"] and db.parse(job["not_before"]) > datetime.now():
                    continue
                if self.is_blocked(acc):
                    db.cancel_job(job_id, "account_blocked")
                    continue
                while rt.bg_waiting and not self.shutting_down:
                    await asyncio.sleep(0.5)
                if self.shutting_down:
                    break
                ran = False
                async with rt.page_lock:
                    await self.ensure_fresh_health(acc)
                    if self.is_blocked(acc):
                        db.cancel_job(job_id, "account_blocked")
                    elif db.get_job(job_id)["status"] == "queued":
                        ran = True
                        await self._run_comment_job(acc, job_id)
                if ran:
                    await asyncio.sleep(config.get("MIN_DELAY_BETWEEN_JOBS"))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                ev.error("system", f"comment_worker lỗi không mong muốn: {e}", account=acc, job_id=job_id)
            finally:
                self.refill(acc)

    async def _bg_worker(self, acc):
        import health_checker, visibility_checker
        rt = self.rt[acc]
        while not self.shutting_down:
            task = await rt.bg_queue.get()
            if task["type"] == "health":
                rt.pending_health = False
            if acc not in self.rt or (self.is_blocked(acc) and task["type"] != "health"):
                continue
            try:
                rt.bg_waiting = True
                async with rt.page_lock:
                    rt.bg_waiting = False
                    if self.shutting_down:
                        break
                    if task["type"] == "health":
                        await health_checker.run(self, acc, task["trigger"], task["steps"],
                                                 reschedule=task.get("reschedule", True))
                    elif task["type"] == "visibility":
                        await visibility_checker.run_visibility(self, acc, task)
                    elif task["type"] == "cross":
                        await visibility_checker.run_cross_check(self, acc, task["target"])
            except asyncio.CancelledError:
                raise
            except Exception as e:
                ev.error("system", f"bg task {task['type']} lỗi: {e}", account=acc)
            finally:
                rt.bg_waiting = False

    async def ensure_fresh_health(self, acc):
        import health_checker
        st = db.get_acc(acc)
        hc = config.health_config(acc)
        last = db.parse(st["last_checked"])
        stale = (not last or datetime.now() - last > timedelta(minutes=hc["check_before_job_if_older_than_minutes"]))
        if st["status"] in ("unknown", "checking") or stale:
            await health_checker.run(self, acc, "pre_job", ["me"])

    # ------------------------------------------------------------ comment job (mục 9, 12, 14)
    async def _step_pause_plain(self):
        await asyncio.sleep(config.get("STEP_DELAY_SECONDS"))

    async def _step_pause(self, ctx: JobCtx, step_name: str):
        db.update_job(ctx.job_id, step=step_name)
        ev.info("job", f"bước: {step_name}", account=ctx.acc, job_id=ctx.job_id)
        await asyncio.sleep(config.get("STEP_DELAY_SECONDS"))
        reason = ctx.cancel_reason or ("shutdown" if self.shutting_down else None)
        if reason and not ctx.submitted:
            raise TaskCancelled(reason)

    async def _run_comment_job(self, acc, job_id):
        rt = self.rt[acc]
        job = db.get_job(job_id)
        ctx = JobCtx(job_id, acc)
        rt.current = ctx
        db.update_job(job_id, status="running", started_at=db.now(), error=None, step="start")
        ev.info("job", f"bắt đầu → {job['post_url']}", account=acc, job_id=job_id)
        page = None
        shot = None
        try:
            page = await self.browser.new_page(acc)
            # a. mở bài
            await fb.goto(page, job["post_url"])
            await self._step_pause(ctx, "a. mở bài viết")
            # b. check login
            kind = fb.url_kind(page.url)
            if kind:
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_{kind}")
                self._finish(job_id, "failed", "session_expired" if kind == "logged_out" else "checkpoint", shot)
                db.update_acc(acc, last_checked=db.now())
                await self.disable_account(acc, kind, f"redirect {page.url}")
                return
            if await fb.content_unavailable(page):
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_unavailable")
                self._finish(job_id, "failed", "post_unavailable: bài không mở được với acc này", shot)
                return
            await self._step_pause(ctx, "b. check login")
            # c. tìm comment box
            box = await fb.find_comment_box(page)
            if not box:
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_nobox")
                reason = "comment_box_not_found" + (" (chưa join group?)" if await fb.needs_join_group(page) else "")
                self._finish(job_id, "failed", reason, shot)
                return
            await box.click()
            await self._step_pause(ctx, "c. click comment box")
            # d. paste
            await fb.type_comment(page, box, job["comment_text"])
            if not await fb.box_contains(box, job["comment_text"][:60]):
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_paste")
                self._finish(job_id, "failed", "paste_failed: nội dung trong ô không khớp", shot)
                return
            await self._step_pause(ctx, "d. paste comment")
            # e. ghi submit_attempted_at + COMMIT trước khi bấm Enter (mục 12)
            if ctx.cancel_reason or self.shutting_down:
                raise TaskCancelled(ctx.cancel_reason or "shutdown")
            db.update_job(job_id, submit_attempted_at=db.now(), step="e. submit")
            ctx.submitted = True
            await page.keyboard.press("Enter")
            ev.info("job", "đã bấm Enter", account=acc, job_id=job_id)
            await self._step_pause(ctx, "e. đã submit")
            # f. verify
            db.update_job(job_id, step="f. verify")
            shot = await fb.screenshot(page, f"{acc}_job{job_id}_after")

            # CHECK 1: dùng lại biến `box` cũ (không gọi find_comment_box lần 2)
            box_still_has_text = False
            try:
                box_still_has_text = await fb.box_contains(box, job["comment_text"][:60])
            except Exception:
                pass
            if box_still_has_text:
                # Chữ vẫn trong ô nhập → nhiều khả năng Enter không gửi được.
                # KHÔNG khẳng định chắc chắn chưa post. Đánh uncertain + schedule
                # visibility check để acc khác xác minh.
                self._finish(job_id, "uncertain",
                             "submit_failed: chữ vẫn trong ô nhập sau Enter "
                             "(Enter không gửi được) — tool KHÔNG tự bấm lại, kiểm tra tay", shot)
                self.schedule_visibility(job_id, acc)
                ev.warn("job", "submit_failed — chữ vẫn trong ô nhập, KHÔNG retry",
                        account=acc, job_id=job_id, screenshot=shot)
                return

            # CHECK 2: tìm comment trong feed
            found = await fb.find_comment_text(page, job["comment_text"], scrolls=3)
            if not found["found"]:
                await asyncio.sleep(5)
                await page.reload(wait_until="domcontentloaded")
                await asyncio.sleep(config.get("STEP_DELAY_SECONDS"))
                await fb.switch_sort_all(page)
                found = await fb.find_comment_text(page, job["comment_text"], scrolls=8)
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_verify2") or shot
            if found["found"]:
                db.update_job(job_id, comment_permalink=found.get("permalink"))
                self._finish(job_id, "done", None, shot)
                ev.info("job", "posted ✓", account=acc, job_id=job_id, screenshot=shot)
                self.schedule_visibility(job_id, acc)
                rmin = config.get("RECHECK_VISIBILITY_MINUTES")
                if rmin:
                    self.schedule_visibility(job_id, acc, recheck=True, delay=rmin * 60)
            else:
                self._finish(job_id, "uncertain", "post_uncertain: đã submit nhưng chưa thấy comment "
                             "(có thể đang chờ duyệt) — KHÔNG tự gửi lại", shot)
                # Fix 3: schedule visibility check để acc khác xác minh
                # (nếu acc khác thấy comment → job tự chuyển done, không cần user check tay)
                self.schedule_visibility(job_id, acc)
                ev.warn("job", "post_uncertain — đã queue visibility check, chờ acc khác xác minh",
                        account=acc, job_id=job_id, screenshot=shot)
        except TaskCancelled as tc:
            if tc.reason == "shutdown":
                self._finish(job_id, "failed", "shutdown (chưa submit, gửi lại an toàn)", shot)
            else:
                self._finish(job_id, "cancelled", tc.reason, shot)
        except Exception as e:
            if page is not None and shot is None:
                try:
                    shot = await fb.screenshot(page, f"{acc}_job{job_id}_error")
                except Exception:
                    shot = None
            if ctx.submitted:
                self._finish(job_id, "uncertain", f"post_uncertain: lỗi sau submit: {type(e).__name__}: {e}"[:500], shot)
            elif is_network_error(e) and job["attempts"] < config.get("MAX_RETRIES"):
                n = job["attempts"] + 1
                nb = db.ts(datetime.now() + timedelta(seconds=config.get("RETRY_DELAY_SECONDS")))
                db.update_job(job_id, status="queued", attempts=n, not_before=nb, error=str(e)[:300], step=None)
                ev.warn("job", f"retry {n}/{config.get('MAX_RETRIES')}: {str(e)[:150]}", account=acc, job_id=job_id)
                self._loop.call_later(config.get("RETRY_DELAY_SECONDS") + 1, self.refill, acc)
            else:
                err = "timeout" if is_network_error(e) else f"{type(e).__name__}: {e}"
                if "closed" in str(e).lower():
                    err = f"page_closed: {e}"
                self._finish(job_id, "failed", err[:500], shot)
        finally:
            rt.current = None
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    pass

    def _finish(self, job_id, status, error, shot):
        fields = dict(status=status, error=error, finished_at=db.now(), step=None)
        if shot:
            fields["screenshot"] = shot
        if status != "done":
            fields["visibility"] = "pending" if status == "uncertain" else "unverified"
        db.update_job(job_id, **fields)
        job = db.get_job(job_id)
        if status in ("failed", "cancelled"):
            ev.event("error" if status == "failed" else "warn", "job", f"{status.upper()}: {error}",
                     account=job["account"], job_id=job_id, screenshot=shot)

    # ------------------------------------------------------------ scheduler (13, 16.3)
    async def _scheduler(self):
        import visibility_checker
        while not self.shutting_down:
            try:
                now = datetime.now()
                try:
                    ev.check_disk_space()
                except AttributeError:
                    pass
                except Exception as e:
                    ev.warn("system", f"check_disk_space lỗi: {e}")

                for acc in list(self.rt):
                    self.refill(acc)
                    if not self.acc_active(acc) or not self.browser.is_running(acc):
                        continue
                    hc = config.health_config(acc)
                    nxt = db.parse(db.get_acc(acc)["next_check_at"])
                    if hc["enabled"] and (not nxt or now >= nxt):
                        self.push_health(acc, "scheduled")
                if config.get("CROSS_CHECK_ENABLED"):
                    nxt = db.parse(db.meta_get("next_cross_check_at"))
                    if not nxt or now >= nxt:
                        visibility_checker.schedule_cross_checks(self)
                        db.meta_set("next_cross_check_at", db.ts(
                            now + timedelta(minutes=config.get("CROSS_CHECK_INTERVAL_MINUTES"))))
            except Exception as e:
                ev.error("system", f"scheduler lỗi: {e}")
            await asyncio.sleep(30)