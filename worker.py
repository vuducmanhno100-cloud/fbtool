"""Queue + worker + scheduler cho từng account."""
import asyncio
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

import config
import database as db
import event_logger as ev
import fb_actions as fb
import health_checker
import visibility_checker
from browser_manager import BrowserManager, ProfileLocked, ProfileMissing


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
    bg_waiting: bool = False      # bg task đang chờ lock → comment worker nhường lượt
    pending_health: bool = False  # đã có health check trong queue / đang chạy
    current: JobCtx | None = None
    tasks: list = field(default_factory=list)


def is_network_error(exc) -> bool:
    if isinstance(exc, (PlaywrightTimeout, asyncio.TimeoutError, TimeoutError)):
        return True
    if isinstance(exc, PlaywrightError):
        m = str(exc)
        return any(s in m for s in ("net::ERR", "NS_ERROR", "NS_BINDING", "Connection"))
    return False


class Manager:
    def __init__(self, browser: BrowserManager):
        self.browser = browser
        self.rt: dict[str, AccountRuntime] = {}
        self.shutting_down = False
        self.ready = asyncio.Event()  # set khi Camoufox sẵn sàng và browser đã mở
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: set[asyncio.Task] = set()
        self._timers: set[asyncio.TimerHandle] = set()
        self._scheduler_task: asyncio.Task | None = None
        self.update_info: dict | None = None

    # ------------------------------------------------------------ tiện ích
    def spawn(self, coro) -> asyncio.Task:
        """create_task có giữ tham chiếu (tránh task bị GC giữa chừng)."""
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    def call_later(self, delay, fn, *args):
        def run():
            self._timers.discard(handle)
            if not self.shutting_down:
                fn(*args)
        handle = self._loop.call_later(delay, run)
        self._timers.add(handle)

    async def step_pause(self):
        await asyncio.sleep(config.get("STEP_DELAY_SECONDS"))

    def is_busy(self) -> bool:
        return any(rt.page_lock.locked() for rt in self.rt.values()) or db.count_queued() > 0

    # ------------------------------------------------------------ vòng đời
    def prepare(self):
        """Đồng bộ, chạy trong lifespan trước khi nhận request: recovery + tạo runtime (chưa mở browser)."""
        self._loop = asyncio.get_running_loop()
        failed, uncertain, queued = db.recover_jobs()
        for acc in config.accounts():
            st = db.get_acc(acc)
            if st["status"] not in config.BLOCK_STATUSES or st["status"] == "no_profile":
                db.update_acc(acc, status="unknown")
            self._add_runtime(acc)
        if failed or uncertain or queued:
            ev.info("system", f"Recovery: {queued} job chờ chạy lại, {failed} failed, {uncertain} uncertain")

    async def start(self):
        """Gọi sau khi Camoufox sẵn sàng: mở browser, lên lịch health check, chạy scheduler."""
        accs = list(self.rt)
        interval_default = config.get("HEALTH_CHECK_DEFAULT")["interval_minutes"]
        for i, acc in enumerate(accs):
            await self._open_browser(acc)
            if not db.get_acc(acc)["next_check_at"]:
                offset = i * interval_default / max(1, len(accs))  # rải đều, tránh check cùng lúc
                db.update_acc(acc, next_check_at=db.ts(datetime.now() + timedelta(minutes=offset)))

        if config.get("AUTO_START_HEALTH_CHECK"):
            now = datetime.now()
            for acc in accs:
                if not self.acc_active(acc) or not config.health_config(acc)["enabled"]:
                    continue
                nxt = db.parse(db.get_acc(acc)["next_check_at"])
                if not nxt or now >= nxt:
                    self.push_health(acc, "scheduled")
                else:
                    self.push_health(acc, "startup", reschedule=False)

        if not db.meta_get("next_cross_check_at"):
            half = config.get("CROSS_CHECK_INTERVAL_MINUTES") / 2
            db.meta_set("next_cross_check_at", db.ts(datetime.now() + timedelta(minutes=half)))
        self._scheduler_task = self.spawn(self._scheduler())
        self.ready.set()
        for acc in accs:
            self.refill(acc)

    def _add_runtime(self, acc) -> AccountRuntime:
        rt = AccountRuntime(acc=acc,
                            comment_queue=asyncio.Queue(maxsize=config.get("COMMENT_QUEUE_MAX")),
                            bg_queue=asyncio.Queue(maxsize=config.get("BG_QUEUE_MAX")))
        self.rt[acc] = rt
        rt.tasks = [self.spawn(self._comment_worker(rt)), self.spawn(self._bg_worker(rt))]
        if not self.browser.profile_exists(acc):
            db.update_acc(acc, status="no_profile", disabled=1,
                          last_error="chưa có profile — bấm [Fix] để đăng nhập lần đầu")
        elif db.get_acc(acc)["status"] == "no_profile":
            db.update_acc(acc, status="unknown", disabled=0, last_error=None)
        return rt

    async def _open_browser(self, acc):
        st = db.get_acc(acc)
        if st["disabled"] or not self.browser.profile_exists(acc):
            return
        try:
            await self.browser.start_account(acc)
        except ProfileLocked as e:
            db.update_acc(acc, status="unknown", last_error=str(e))
            ev.error("system", f"{e}. Kiểm tra xem có tiến trình Camoufox cũ còn chạy không.", account=acc)
        except Exception as e:
            db.update_acc(acc, status="unknown", last_error=f"browser_crash: {e}")
            ev.error("system", f"browser_crash khi mở: {e}", account=acc)

    async def add_account(self, acc):
        if acc in self.rt:
            return
        self._add_runtime(acc)
        self.refill(acc)

    async def remove_account(self, acc):
        rt = self.rt.pop(acc, None)
        if rt:
            if rt.current and not rt.current.submitted:
                rt.current.cancel_reason = "account_removed"
            try:  # chờ job/check đang chạy dừng ở bước an toàn kế tiếp
                await asyncio.wait_for(rt.page_lock.acquire(), timeout=config.get("SHUTDOWN_TIMEOUT"))
                rt.page_lock.release()
            except asyncio.TimeoutError:
                pass
            for t in rt.tasks:
                t.cancel()
            await asyncio.gather(*rt.tasks, return_exceptions=True)
            db.close_running_jobs(acc, "acc bị xóa khi đang chạy")
        await self.browser.stop_account(acc)

    async def shutdown(self):
        if self.shutting_down:
            return
        self.shutting_down = True
        ev.info("system", "Đang tắt tool: chờ task đang chạy xong...")
        for h in list(self._timers):
            h.cancel()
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
            ev.warn("system", "Quá SHUTDOWN_TIMEOUT, đóng cưỡng bức.")
        tasks = [t for rt in self.rt.values() for t in rt.tasks]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        db.close_running_jobs(reason="tool tắt khi đang chạy")
        await self.browser.stop()

    # ------------------------------------------------------------ trạng thái acc
    def is_blocked(self, acc) -> bool:
        st = db.get_acc(acc)
        return bool(st["disabled"]) or st["status"] in config.BLOCK_STATUSES

    def acc_active(self, acc) -> bool:
        return acc in self.rt and not self.is_blocked(acc)

    async def disable_account(self, acc, status, evidence=None):
        if db.get_acc(acc)["disabled"]:
            return
        db.update_acc(acc, status=status, disabled=1)
        n = db.cancel_queued_for_account(acc, f"account_blocked: {status}")
        ev.error("account", f"chốt {status} → tắt acc, hủy {n} job đang chờ"
                 + (f" · \"{evidence[:120]}\"" if evidence else ""), account=acc)
        rt = self.rt.get(acc)
        if not rt:
            return
        rt.in_queue.clear()
        while not rt.comment_queue.empty():
            rt.comment_queue.get_nowait()
        # chuyển visibility check đang chờ sang acc khác; không còn ai thì đánh unverified
        while not rt.bg_queue.empty():
            t = rt.bg_queue.get_nowait()
            if t["type"] != "visibility":
                continue
            nxt = [c for c in t["candidates"] if self.acc_active(c)]
            pushed = bool(nxt) and self.push_bg(nxt[0], {**t, "candidates": nxt[1:]})
            if not pushed and not t.get("recheck"):
                db.update_job(t["job_id"], visibility="unverified")
        rt.pending_health = False
        if rt.current and not rt.current.submitted:
            rt.current.cancel_reason = "account_blocked"
        if not config.get("AUTO_CLOSE_BROWSER_ON_BLOCK"):
            return
        if not rt.page_lock.locked():
            await self.browser.stop_account(acc)
            return

        async def close_when_free():
            try:
                await asyncio.wait_for(rt.page_lock.acquire(), timeout=config.get("SHUTDOWN_TIMEOUT"))
            except asyncio.TimeoutError:
                await self.browser.stop_account(acc)
                return
            try:
                if db.get_acc(acc)["disabled"]:  # user có thể đã bật lại trong lúc chờ
                    await self.browser.stop_account(acc)
            finally:
                rt.page_lock.release()
        self.spawn(close_when_free())

    async def enable_account(self, acc):
        if not self.browser.profile_exists(acc):
            raise ProfileMissing("chưa có profile, dùng [Fix] để đăng nhập")
        rt = self.rt.get(acc)
        if not rt:
            raise RuntimeError("acc chưa có runtime")
        async with rt.page_lock:
            db.update_acc(acc, disabled=0, consecutive_flags=0)
            await self.browser.start_account(acc)
        ev.info("account", "user bật lại acc → chạy health check", account=acc)
        self.push_health(acc, "on_demand")

    # ------------------------------------------------------------ queue
    def refill(self, acc):
        rt = self.rt.get(acc)
        if not rt or self.shutting_down or not self.ready.is_set():
            return
        space = rt.comment_queue.maxsize - rt.comment_queue.qsize()
        if space <= 0:
            return
        for row in db.queued_ready(acc, rt.comment_queue.maxsize * 2):
            if space <= 0:
                break
            if row["id"] in rt.in_queue:
                continue
            rt.comment_queue.put_nowait(row["id"])
            rt.in_queue.add(row["id"])
            space -= 1

    def push_bg(self, acc, task: dict) -> bool:
        rt = self.rt.get(acc)
        if not rt or self.shutting_down:
            return False
        if task["type"] == "health" and rt.pending_health:
            return True
        try:
            rt.bg_queue.put_nowait(task)
        except asyncio.QueueFull:
            ev.warn("system", f"bg_queue đầy, bỏ task {task['type']}", account=acc)
            return False
        if task["type"] == "health":
            rt.pending_health = True
        return True

    def push_health(self, acc, trigger, steps=None, reschedule=True):
        if steps is None:
            steps = list(config.HEALTH_STEPS) if trigger == "on_demand" else config.health_config(acc)["steps"]
        return self.push_bg(acc, {"type": "health", "trigger": trigger, "steps": steps, "reschedule": reschedule})

    def visibility_candidates(self, poster) -> list[str]:
        others = [a for a in self.rt if a != poster and self.acc_active(a)]
        # ưu tiên acc healthy, rồi acc rảnh nhất
        return sorted(others, key=lambda a: (db.get_acc(a)["status"] != "healthy", self.rt[a].bg_queue.qsize()))

    def schedule_visibility(self, job_id, poster, recheck=False, delay=0):
        if not self.visibility_candidates(poster):
            if not recheck:
                db.update_job(job_id, visibility="unverified")
                ev.warn("visibility", "visibility_unverified: không có acc khác để check", account=poster, job_id=job_id)
            return

        def push():
            c = self.visibility_candidates(poster)
            pushed = bool(c) and self.push_bg(c[0], {"type": "visibility", "job_id": job_id,
                                                     "candidates": c[1:], "recheck": recheck})
            if not pushed and not recheck:
                db.update_job(job_id, visibility="unverified")

        if delay:
            self.call_later(delay, push)
        else:
            push()

    # ------------------------------------------------------------ workers
    async def _comment_worker(self, rt: AccountRuntime):
        acc = rt.acc
        await self.ready.wait()
        while not self.shutting_down and acc in self.rt:
            job_id = await rt.comment_queue.get()
            rt.in_queue.discard(job_id)
            ran = False
            try:
                job = db.get_job(job_id)
                if not job or job["status"] != "queued":
                    continue
                nb = db.parse(job["not_before"])
                if nb and nb > datetime.now():
                    continue  # refill sẽ đưa vào lại khi tới giờ
                if self.is_blocked(acc):
                    db.cancel_job(job_id, "account_blocked")
                    continue
                while rt.bg_waiting and not self.shutting_down:
                    await asyncio.sleep(0.5)
                async with rt.page_lock:
                    if self.shutting_down or acc not in self.rt:
                        break
                    await self.ensure_fresh_health(acc)
                    if self.is_blocked(acc):
                        db.cancel_job(job_id, "account_blocked")
                    elif db.get_job(job_id)["status"] == "queued":
                        ran = True
                        await self._run_comment_job(rt, job_id)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                ev.error("system", f"comment_worker lỗi không mong muốn: {e}", account=acc, job_id=job_id)
            finally:
                self.refill(acc)
            if ran:
                await asyncio.sleep(config.get("MIN_DELAY_BETWEEN_JOBS"))

    async def _bg_worker(self, rt: AccountRuntime):
        acc = rt.acc
        await self.ready.wait()
        while not self.shutting_down and acc in self.rt:
            task = await rt.bg_queue.get()
            try:
                if self.is_blocked(acc) and task["type"] != "health":
                    continue
                rt.bg_waiting = True
                async with rt.page_lock:
                    rt.bg_waiting = False
                    if self.shutting_down or acc not in self.rt:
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
                # reset sau khi chạy xong để scheduler không đẩy thêm check trùng lúc đang chạy
                if task["type"] == "health":
                    rt.pending_health = False

    async def ensure_fresh_health(self, acc):
        st = db.get_acc(acc)
        last = db.parse(st["last_checked"])
        max_age = timedelta(minutes=config.health_config(acc)["check_before_job_if_older_than_minutes"])
        if st["status"] in ("unknown", "checking") or not last or datetime.now() - last > max_age:
            await health_checker.run(self, acc, "pre_job", ["me"])

    async def _job_step(self, ctx: JobCtx, step_name: str):
        db.update_job(ctx.job_id, step=step_name)
        ev.info("job", f"bước: {step_name}", account=ctx.acc, job_id=ctx.job_id)
        await self.step_pause()
        reason = ctx.cancel_reason or ("shutdown" if self.shutting_down else None)
        if reason and not ctx.submitted:
            raise TaskCancelled(reason)

    async def _run_comment_job(self, rt: AccountRuntime, job_id):
        acc = rt.acc
        job = db.get_job(job_id)
        text = job["comment_text"]
        ctx = JobCtx(job_id, acc)
        rt.current = ctx
        db.update_job(job_id, status="running", started_at=db.now(), error=None, step="start")
        ev.info("job", f"bắt đầu → {job['post_url']}", account=acc, job_id=job_id)
        page = None
        shot = None
        try:
            page = await self.browser.new_page(acc)
            await fb.goto(page, job["post_url"])
            await self._job_step(ctx, "a. mở bài viết")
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
            await self._job_step(ctx, "b. check login")
            box = await fb.find_comment_box(page)
            if not box:
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_nobox")
                reason = "comment_box_not_found" + (" (chưa join group?)" if await fb.needs_join_group(page) else "")
                self._finish(job_id, "failed", reason, shot)
                return
            await box.click()
            await self._job_step(ctx, "c. click comment box")
            await fb.type_comment(page, text)
            if not await fb.box_contains(box, text):
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_paste")
                self._finish(job_id, "failed", "paste_failed: nội dung trong ô không khớp", shot)
                return
            await self._job_step(ctx, "d. paste comment")

            # Từ đây trở đi KHÔNG tự gửi lại: đã bấm Enter thì kết quả chỉ là done/uncertain.
            db.update_job(job_id, submit_attempted_at=db.now(), step="e. submit")
            ctx.submitted = True
            await page.keyboard.press("Enter")
            ev.info("job", "đã bấm Enter", account=acc, job_id=job_id)
            await self._job_step(ctx, "e. đã submit")
            db.update_job(job_id, step="f. verify")
            shot = await fb.screenshot(page, f"{acc}_job{job_id}_after")

            if await fb.box_contains(box, text):
                self._finish(job_id, "uncertain", "submit_failed: chữ vẫn trong ô nhập sau Enter — "
                                                  "tool KHÔNG tự bấm lại, kiểm tra tay", shot)
                self.schedule_visibility(job_id, acc)
                return

            found = await fb.find_comment_text(page, text, scrolls=3)
            if not found["found"]:
                await asyncio.sleep(5)
                await page.reload(wait_until="domcontentloaded")
                await self.step_pause()
                await fb.switch_sort_all(page)
                found = await fb.find_comment_text(page, text, scrolls=8)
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
                self.schedule_visibility(job_id, acc)
        except TaskCancelled as tc:
            if tc.reason == "shutdown":
                self._finish(job_id, "failed", "shutdown (chưa submit, gửi lại an toàn)", shot)
            else:
                self._finish(job_id, "cancelled", tc.reason, shot)
        except Exception as e:
            if page is not None and shot is None:
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_error")
            if ctx.submitted:
                self._finish(job_id, "uncertain", f"post_uncertain: lỗi sau submit: {type(e).__name__}: {e}"[:500], shot)
                self.schedule_visibility(job_id, acc)
            elif is_network_error(e) and job["attempts"] < config.get("MAX_RETRIES"):
                n = job["attempts"] + 1
                delay = config.get("RETRY_DELAY_SECONDS")
                db.update_job(job_id, status="queued", attempts=n, step=None, error=str(e)[:300],
                              not_before=db.ts(datetime.now() + timedelta(seconds=delay)))
                ev.warn("job", f"retry {n}/{config.get('MAX_RETRIES')}: {str(e)[:150]}", account=acc, job_id=job_id)
                self.call_later(delay + 1, self.refill, acc)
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
        if status in ("failed", "cancelled", "uncertain"):
            level = {"failed": "error"}.get(status, "warn")
            ev.event(level, "job", f"{status.upper()}: {error}", account=job["account"],
                     job_id=job_id, screenshot=shot)

    # ------------------------------------------------------------ scheduler
    async def _scheduler(self):
        while not self.shutting_down:
            try:
                now = datetime.now()
                ev.check_disk_space()
                for acc in list(self.rt):
                    self.refill(acc)
                    if not self.acc_active(acc) or not config.health_config(acc)["enabled"]:
                        continue
                    nxt = db.parse(db.get_acc(acc)["next_check_at"])
                    if not nxt or now >= nxt:
                        self.push_health(acc, "scheduled")
                if config.get("CROSS_CHECK_ENABLED"):
                    nxt = db.parse(db.meta_get("next_cross_check_at"))
                    if not nxt or now >= nxt:
                        visibility_checker.schedule_cross_checks(self)
                        db.meta_set("next_cross_check_at", db.ts(
                            now + timedelta(minutes=config.get("CROSS_CHECK_INTERVAL_MINUTES"))))
                last_maint = db.parse(db.meta_get("last_maintenance"))
                if not last_maint or now - last_maint > timedelta(days=1):
                    db.meta_set("last_maintenance", db.now())
                    await asyncio.to_thread(self._maintenance)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                ev.error("system", f"scheduler lỗi: {e}")
            await asyncio.sleep(30)

    @staticmethod
    def _maintenance():
        """Dọn screenshot / event cũ để ổ không đầy dần."""
        cutoff = time.time() - config.get("SCREENSHOT_KEEP_DAYS") * 86400
        removed = 0
        for entry in os.scandir(config.SCREENSHOTS_DIR):
            try:
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    os.remove(entry.path)
                    removed += 1
            except OSError:
                pass
        db.prune(config.get("EVENT_KEEP_DAYS"))
        if removed:
            ev.info("system", f"dọn {removed} screenshot cũ")
