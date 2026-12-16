"""Queue + worker + scheduler cho từng account."""
import asyncio
import os
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import unquote

from playwright.async_api import Error as PlaywrightError, Page, TimeoutError as PlaywrightTimeout

from .. import config
from . import db
from . import events as ev
from . import fb
from . import health
from . import login
from . import visibility
from .browser import BrowserManager, ProfileMissing

# Chỉ mutation tạo comment (vd useCometUFICreateCommentMutation), không nhận query/mutation khác có chữ comment.
_CREATE_COMMENT_RE = re.compile(r"(Create\w*Comment|Comment\w*Create)\w*Mutation", re.I)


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
    comment_queue: asyncio.PriorityQueue          # đổi từ asyncio.Queue → PriorityQueue
    bg_queue: asyncio.Queue
    page_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    health_lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # MỚI: health chạy song song với job
    in_queue: set = field(default_factory=set)
    bg_waiting: bool = False
    pending_health: bool = False
    current: JobCtx | None = None
    job_task: asyncio.Task | None = None
    tasks: list = field(default_factory=list)
    resting: bool = False                          # đang trong giờ nghỉ 15–20 phút
    feed_page: Page | None = None                  # tab newfeed giữ suốt session để cuộn liên tục

def is_network_error(exc) -> bool:
    if isinstance(exc, (PlaywrightTimeout, asyncio.TimeoutError, TimeoutError)):
        return True
    if isinstance(exc, PlaywrightError):
        m = str(exc)
        return any(s in m for s in ("net::ERR", "NS_ERROR", "NS_BINDING", "Connection"))
    return False
def match_keyword(text: str, rules: list[dict]) -> dict | None:
    """Keyword = các từ đơn cách nhau bằng space (split() gộp space liên tiếp).
    Match khi:
      - Keyword >= 4 từ: bài phải chứa >= 4 từ trong keyword.
      - Keyword < 4 từ: bài phải chứa TẤT CẢ từ trong keyword.
    So khớp substring (không cần liền kề, không cần đúng thứ tự, không phân biệt hoa/thường).
    Trả về rule priority cao nhất (bằng priority thì keyword dài hơn thắng)."""
    norm = fb.normalize(text)
    if not norm:
        return None
    matches = []
    for r in rules:
        kw = (r["keyword"] or "").strip()
        if not kw:
            continue
        words = kw.split()
        if not words:
            continue
        n = len(words)
        matched = sum(1 for w in words if w.lower() in norm)
        threshold = min(4, n)
        if matched >= threshold:
            matches.append(r)
    if not matches:
        return None
    return max(matches, key=lambda r: (r["priority"], len(r["keyword"])))

def is_potential(like_count: int, time_ago_min: int | None) -> bool:
    """Bài tiềm năng: rate like/phút >= ngưỡng (mặc định 20/5 = 4).
    Lưu ý: time_ago_min = 0 (bài 'vừa xong') vẫn tính là potential."""
    if not like_count or time_ago_min is None:
        return False
    if time_ago_min > config.get("NEWSFEED_POTENTIAL_WINDOW_MINUTES"):
        return False
    threshold = config.get("NEWSFEED_POTENTIAL_LIKES") / config.get("NEWSFEED_POTENTIAL_WINDOW_MINUTES")
    return (like_count / max(time_ago_min, 1)) >= threshold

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
        self._next_check: dict[str, float] = {}  # acc → lúc (monotonic) được bốc comment kiểm tra tiếp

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
        lo, hi = config.get("STEP_DELAY_RANGE")
        await asyncio.sleep(random.uniform(lo, hi))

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
        """Gọi sau khi Camoufox sẵn sàng: lên lịch health check, chạy scheduler.
        Không mở sẵn trình duyệt — chỉ mở khi có việc (tiết kiệm RAM)."""
        accs = list(self.rt)
        interval_default = config.get("HEALTH_CHECK_DEFAULT")["interval_minutes"]
        for i, acc in enumerate(accs):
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
                            comment_queue=asyncio.PriorityQueue(maxsize=config.get("COMMENT_QUEUE_MAX")),
                            bg_queue=asyncio.Queue(maxsize=config.get("BG_QUEUE_MAX")))
        self.rt[acc] = rt
        rt.tasks = [self.spawn(self._comment_worker(rt)), self.spawn(self._bg_worker(rt))]
        if not self.browser.profile_exists(acc):
            db.update_acc(acc, status="no_profile", disabled=1,
                          last_error="chưa có profile — bấm [Fix] để đăng nhập lần đầu")
        elif db.get_acc(acc)["status"] == "no_profile":
            db.update_acc(acc, status="unknown", disabled=0, last_error=None)
        return rt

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

    @staticmethod
    def is_paused(acc) -> bool:
        return bool(config.account_raw(acc).get("paused"))

    async def pause_account(self, acc):
        """[Tạm dừng]: không nhận job / kiểm tra mới; job đang chạy chưa bấm gửi thì dừng ngay và về hàng đợi.
        Job đã bấm gửi thì chạy nốt phần xác nhận (vài giây) — dừng giữa chừng có thể gửi trùng."""
        config.update_account(acc, {"paused": True})
        rt = self.rt.get(acc)
        if not rt:
            return
        stopped = self.interrupt_job(acc, "paused")
        while not rt.comment_queue.empty():
            rt.comment_queue.get_nowait()
        rt.in_queue.clear()
        while not rt.bg_queue.empty():  # kiểm tra comment đang chờ → trả lại cho acc khác
            t = rt.bg_queue.get_nowait()
            if t["type"] == "visibility":
                db.update_job(t["job_id"], visibility=t.get("prev", "pending"))
        rt.pending_health = False
        ev.info("account", "tạm dừng" + (" — đã dừng job đang chạy (chưa gửi), job quay lại hàng đợi" if stopped else ""),
                account=acc)

    def resume_account(self, acc):
        config.update_account(acc, {"paused": False})
        ev.info("account", "tiếp tục chạy", account=acc)
        self.refill(acc)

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
        # kiểm tra comment đang chờ ở acc này → trả về hàng đợi, scheduler giao cho acc khác
        while not rt.bg_queue.empty():
            t = rt.bg_queue.get_nowait()
            if t["type"] == "visibility":
                db.update_job(t["job_id"], visibility=t.get("prev", "pending"))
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
        if not rt or self.shutting_down or not self.ready.is_set() or self.is_paused(acc) or rt.resting:
            return
        space = rt.comment_queue.maxsize - rt.comment_queue.qsize()
        if space <= 0:
            return
        for row in db.queued_ready(acc, rt.comment_queue.maxsize * 2):
            if space <= 0:
                break
            if row["id"] in rt.in_queue:
                continue
            rt.comment_queue.put_nowait((-row["priority"], row["id"]))  # heap sort: priority cao → pop trước
            rt.in_queue.add(row["id"])
            space -= 1

    def push_bg(self, acc, task: dict) -> bool:
        rt = self.rt.get(acc)
        if not rt or self.shutting_down or self.is_paused(acc):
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

    # ------------------------------------------------------------ kiểm tra comment ngẫu nhiên
    def _assign_check(self, job: dict, checker: str) -> bool:
        db.update_job(job["id"], visibility="checking")
        if self.push_bg(checker, {"type": "visibility", "job_id": job["id"], "prev": job["visibility"]}):
            return True
        db.update_job(job["id"], visibility=job["visibility"])  # hàng đợi đầy → vòng sau thử lại
        return False

    def dispatch_verifications(self):
        """Mỗi vòng scheduler (30s):
        1. Comment quá hạn (VERIFY_DEADLINE_MINUTES) được giao ngay cho 1 acc khác đang rảnh.
        2. Mỗi acc đến lượt (nhịp ngẫu nhiên ~CHECKS_PER_HOUR_PER_ACC/giờ) bốc ngẫu nhiên 1 comment của acc KHÁC mà nó
           chưa kiểm tra; comment chờ càng lâu càng dễ được bốc. Chủ comment không tự kiểm tra (luôn thấy comment
           của mình kể cả khi bị ẩn với người khác).
        3. Quá hạn mà không còn acc khác nào kiểm tra được → chủ comment tự kiểm tra (chỉ phát hiện bị xóa),
           hoặc chốt kết quả."""
        pool = db.verify_pool(config.get("DATA_RETENTION_HOURS"))
        if not pool:
            return
        checked = db.checkers_of([j["id"] for j in pool])
        active = [a for a in self.rt if self.acc_active(a)]
        # acc đang tạm dừng / đang mở trình duyệt cho người dùng không nhận việc kiểm tra
        free = {a for a in active if not self.rt[a].bg_queue.qsize() and not login.is_open(a) and not self.is_paused(a)}
        now = datetime.now()
        deadline = timedelta(minutes=config.get("VERIFY_DEADLINE_MINUTES"))

        def waited(j):  # số phút đã chờ kể từ lúc đủ tuổi kiểm tra
            return max(0.0, (now - db.parse(j["verify_at"])).total_seconds() / 60)

        def eligible(j, acc):
            return acc != j["account"] and acc not in checked.get(j["id"], set())

        taken = set()
        for j in sorted((j for j in pool if waited(j) >= deadline.total_seconds() / 60), key=waited, reverse=True):
            checkers = [a for a in active if eligible(j, a)]
            idle = [a for a in checkers if a in free]
            if idle:
                a = random.choice(idle)
                if self._assign_check(j, a):
                    taken.add(j["id"])
                    free.discard(a)
            elif not checkers:
                self._settle_without_checkers(j, checked.get(j["id"], set()), active)
                taken.add(j["id"])

        per_hour = max(1, config.get("CHECKS_PER_HOUR_PER_ACC"))
        tick = time.monotonic()
        for a in random.sample(sorted(free), len(free)):
            if tick < self._next_check.get(a, 0):
                continue
            cands = [j for j in pool if j["id"] not in taken and eligible(j, a)]
            if not cands:
                continue
            j = random.choices(cands, weights=[waited(c) + 1 for c in cands])[0]
            if self._assign_check(j, a):
                taken.add(j["id"])
                self._next_check[a] = tick + 3600 / per_hour * random.uniform(0.6, 1.4)

    def _settle_without_checkers(self, job: dict, done_by: set[str], active: list[str]):
        poster = job["account"]
        if poster in active and poster not in done_by and poster in self.rt and not self.rt[poster].bg_queue.qsize():
            self._assign_check(job, poster)  # tự kiểm tra: chỉ biết comment còn hay đã bị xóa
            return
        if job["visibility"] == "suspect":
            db.update_job(job["id"], visibility="hidden")
            ev.error("visibility", "comment bị ẩn (chỉ 1 acc xác nhận — không còn acc nào khác để kiểm tra)",
                     account=poster, job_id=job["id"])
        else:
            db.update_job(job["id"], visibility="unverified")
            ev.warn("visibility", "không còn acc nào kiểm tra được comment — tự kiểm tra tay",
                    account=poster, job_id=job["id"])

    # ------------------------------------------------------------ workers
    async def _comment_worker(self, rt: AccountRuntime):
        acc = rt.acc
        await self.ready.wait()

        session_end = None
        rest_until = None
        next_comment_time = 0.0
        scan_enabled = config.get("NEWSFEED_ENABLED")

        while not self.shutting_down and acc in self.rt:
            now = time.monotonic()
            now_dt = datetime.now()

            # ── Tạm dừng / bị chặn: đóng tab newfeed đang giữ, nhả trình duyệt cho việc khác ──
            if rt.feed_page is not None and (self.is_paused(acc) or self.is_blocked(acc)):
                await self._close_feed_page(rt)

            # ── Đang nghỉ giữa 2 session ──
            if rest_until and now_dt < rest_until:
                await asyncio.sleep(5)
                continue
            if rest_until and now_dt >= rest_until:
                rest_until = None
                rt.resting = False
                ev.info("auto", "hết giờ nghỉ, tiếp tục session", account=acc)
                self.refill(acc)

            # ── Bắt đầu session nếu chưa có ──
            if scan_enabled and session_end is None and not rt.resting:
                duration = random.uniform(*config.get("NEWSFEED_SESSION_MINUTES_RANGE")) * 60
                session_end = now + duration
                ev.info("auto", f"bắt đầu session newfeed {duration/60:.1f} phút", account=acc)
                # Mở tab keeper (about:blank) ngay khi session bắt đầu — giữ process camoufox sống
                # suốt session và cả lúc nghỉ (khi tab feed đóng). Acc bị block/pause thì không mở.
                if not self.is_blocked(acc) and not self.is_paused(acc):
                    try:
                        await self.browser.ensure_keeper(acc)
                    except Exception as e:
                        ev.warn("auto", f"không mở được tab keeper: {e}", account=acc)

            # ── Hết session → nghỉ + clear queue ──
            if session_end is not None and now >= session_end:
                await self._close_feed_page(rt)
                rest_min = random.uniform(*config.get("NEWSFEED_REST_MINUTES_RANGE"))
                rest_until = datetime.now() + timedelta(minutes=rest_min)
                session_end = None
                rt.resting = True
                while not rt.comment_queue.empty():
                    rt.comment_queue.get_nowait()
                rt.in_queue.clear()
                ev.info("auto", f"nghỉ {rest_min:.1f} phút (queue đã clear, browser sẽ tự đóng sau 3 phút)",
                        account=acc)
                continue

            # ── Đủ delay giữa 2 comment chưa? ──
            can_comment = now >= next_comment_time

            # ── Pop job (chỉ khi đủ delay + không bị pause/block) ──
            job_id = None
            if can_comment and not rt.resting and not self.is_paused(acc) and not self.is_blocked(acc):
                try:
                    _neg_prio, job_id = rt.comment_queue.get_nowait()
                    rt.in_queue.discard(job_id)
                except asyncio.QueueEmpty:
                    pass

            if job_id is not None:
                job = db.get_job(job_id)
                if not job or job["status"] != "queued":
                    self.refill(acc)
                    continue
                if self.is_blocked(acc):
                    db.cancel_job(job_id, "account_blocked")
                    self.refill(acc)
                    continue

                # Check 6h — bài quá cũ thì fail, pop tiếp
                if job.get("post_time"):
                    pt = db.parse(job["post_time"])
                    if pt:
                        age_h = (now_dt - pt).total_seconds() / 3600
                        if age_h >= config.get("NEWSFEED_MAX_AGE_HOURS"):
                            db.update_job(job_id, status="failed", error=f"post_expired: {age_h:.1f}h",
                                          finished_at=db.now())
                            ev.info("job", f"bỏ qua bài quá {age_h:.1f}h (>= {config.get('NEWSFEED_MAX_AGE_HOURS')}h)",
                                    account=acc, job_id=job_id)
                            self.refill(acc)
                            continue

                while rt.bg_waiting and not self.shutting_down:
                    await asyncio.sleep(0.5)
                async with rt.page_lock:
                    if self.shutting_down or acc not in self.rt:
                        break
                    if self.is_paused(acc):
                        if job_id not in rt.in_queue:    # tránh duplicate khi pause/resume nhiều lần
                            prio = db.get_job(job_id)["priority"] or 0
                            rt.comment_queue.put_nowait((-prio, job_id))
                            rt.in_queue.add(job_id)
                        continue
                    await self.ensure_fresh_health(acc)
                    if self.is_blocked(acc):
                        db.cancel_job(job_id, "account_blocked")
                    elif db.get_job(job_id)["status"] == "queued":
                        rt.job_task = asyncio.create_task(self._run_comment_job(rt, job_id))
                        try:
                            await asyncio.wait({rt.job_task})
                        except asyncio.CancelledError:
                            rt.job_task.cancel()
                            raise
                        finally:
                            rt.job_task = None
                # Delay ngẫu nhiên 400–600s trước comment tiếp theo
                lo, hi = config.get("AUTO_COMMENT_INTERVAL_RANGE")
                next_comment_time = time.monotonic() + random.uniform(lo, hi)
                self.refill(acc)
                continue

            # ── Không comment → scroll newfeed nếu đang trong session ──
            if (scan_enabled and session_end is not None and not self.is_paused(acc)
                    and not self.is_blocked(acc) and not rt.resting):
                await self._scan_newfeed_chunk(rt)
            else:
                await asyncio.sleep(1)

    async def _scan_newfeed_chunk(self, rt: AccountRuntime):
        """Cuộn newfeed liên tục trong suốt session, extract posts, tạo job cho bài match (atomic claim URL).
        Tab newfeed được giữ lại giữa các lần quét (rt.feed_page) để không tải lại từ đầu feed và
        không đóng trình duyệt sau mỗi lần quét."""
        acc = rt.acc
        rules = db.list_keywords(only_enabled=True, account=acc)
        if not rules:
            # Chưa có từ khóa nào thì không cần giữ trình duyệt mở chỉ để cuộn newfeed.
            # Không giữ page_lock lúc chờ để job thủ công không bị chặn.
            if rt.feed_page is not None:
                await self._close_feed_page(rt)
            await asyncio.sleep(1)
            return
        async with rt.page_lock:
            if self.shutting_down or acc not in self.rt:
                return
            if self.is_paused(acc) or self.is_blocked(acc) or rt.resting:
                return
            page = rt.feed_page
            try:
                is_closed = page is None or page.is_closed()
            except Exception:
                is_closed = True
            fresh = is_closed
            if fresh:
                rt.feed_page = None
                page = await self.browser.new_page(acc)
                rt.feed_page = page
            try:
                if fresh:
                    await fb.goto(page, "https://www.facebook.com/")
                    await asyncio.sleep(2)
                # Kiểm tra mỗi lần quét (không chỉ lần mở đầu): tab đang cuộn có thể bị chuyển sang login/checkpoint.
                kind = fb.url_kind(page.url)
                if kind:
                    ev.warn("auto", f"newfeed redirect {kind} — tắt acc", account=acc)
                    await self._close_feed_page(rt)
                    await self.disable_account(acc, kind, f"newfeed redirect {page.url}")
                    return

                await fb.human_scroll(page, scrolls=random.randint(1, 2),
                                      pause_range=config.get("NEWSFEED_PAUSE_BETWEEN_POSTS_RANGE"))
                posts = await fb.extract_posts_from_newfeed(page, max_posts=15)

                created = 0
                for post in posts:
                    time_ago = post.get("time_ago_min")
                    if time_ago is None or time_ago >= config.get("NEWSFEED_MAX_AGE_HOURS") * 60:
                        continue  # quá 6h hoặc không rõ thời gian
                    rule = match_keyword(post["text"], rules)
                    if not rule:
                        continue

                    like_count = post.get("like_count", 0)
                    is_pot = is_potential(like_count, time_ago)
                    if like_count < config.get("NEWSFEED_MIN_LIKES") and not is_pot:
                        continue

                    # Atomic claim — 2 acc chạy cùng lúc chỉ 1 acc thắng
                    if not db.mark_url_commented(post["post_url"], acc):
                        continue

                    if is_pot:
                        priority = config.get("NEWSFEED_POTENTIAL_PRIORITY") + like_count
                    else:
                        priority = like_count * config.get("NEWSFEED_NORMAL_PRIORITY_SCALE")

                    post_time = db.ts(datetime.now() - timedelta(minutes=time_ago))
                    try:
                        job_id = db.create_job(
                            acc, post["post_url"], rule["comment_text"],
                            priority=priority, like_count=like_count, time_ago_min=time_ago,
                            post_time=post_time, is_potential=is_pot, source="newfeed",
                        )
                        db.update_commented_url_job(post["post_url"], job_id)
                    except Exception:
                        db.unmark_url(post["post_url"])  # rollback claim
                        raise
                    created += 1
                    ev.info("auto",
                            f"khớp '{rule['keyword']}' → job #{job_id} "
                            f"(like={like_count}, {time_ago}min, "
                            f"{'POTENTIAL' if is_pot else 'normal'})",
                            account=acc, job_id=job_id)

                if created:
                    self.refill(acc)
            except Exception as e:
                ev.error("auto", f"scan newfeed lỗi: {e}", account=acc)
                # Tab lỗi/đã chết → bỏ để lần sau mở tab mới, tránh kẹt session với tab hỏng.
                await self._close_feed_page(rt)

    async def _close_feed_page(self, rt: AccountRuntime):
        page, rt.feed_page = rt.feed_page, None
        if page is not None:
            try:
                await page.close()
            except Exception:
                pass
    async def _bg_worker(self, rt: AccountRuntime):
        acc = rt.acc
        await self.ready.wait()
        while not self.shutting_down and acc in self.rt:
            task = await rt.bg_queue.get()
            try:
                if self.is_blocked(acc) and task["type"] != "health":
                    continue
                if task["type"] == "health":
                    # Health chạy SONG SONG với job: không dùng page_lock, không set bg_waiting
                    # (job không chờ health; health mở tab riêng trong cùng cửa sổ acc).
                    async with rt.health_lock:
                        if self.shutting_down or acc not in self.rt:
                            break
                        if self.is_paused(acc):
                            continue
                        await health.run(self, acc, task["trigger"], task["steps"],
                                         reschedule=task.get("reschedule", True))
                else:
                    rt.bg_waiting = True
                    async with rt.page_lock:
                        rt.bg_waiting = False
                        if self.shutting_down or acc not in self.rt:
                            break
                        if self.is_paused(acc):
                            if task["type"] == "visibility":
                                db.update_job(task["job_id"], visibility=task.get("prev", "pending"))
                            continue
                        if task["type"] == "visibility":
                            await visibility.run_visibility(self, acc, task)
                        elif task["type"] == "cross":
                            await visibility.run_cross_check(self, acc, task["target"])
                        elif task["type"] == "group_scan":
                            await self._run_group_scan(acc, task["watcher_id"])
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
            await health.run(self, acc, "pre_job", ["me"])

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
        sniffer = None
        try:
            page = await self.browser.new_page(acc)
            await fb.goto(page, job["post_url"])
            await self._job_step(ctx, "a. mở bài viết / reel")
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
            reel = fb.is_reel(page.url)
            if reel and not await fb.open_comments(page):
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_reel")
                self._finish(job_id, "failed", "reel_comment_button_not_found: không mở được khung bình luận của reel",
                             shot)
                return
            box = await fb.find_comment_box(page)
            if not box:
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_nobox")
                hint = " (reel tắt bình luận?)" if reel else (" (chưa join group?)" if await fb.needs_join_group(page) else "")
                reason = "comment_box_not_found" + hint
                self._finish(job_id, "failed", reason, shot)
                return
            await box.click()
            await self._job_step(ctx, "c. click comment box")
            # Type có thể mất 40–60s cho comment ~200 ký tự → bọc timeout để tránh treo page_lock
            type_timeout = min(30 + len(text) * 0.5, 600)   # tối đa 10 phút
            try:
                typed = await asyncio.wait_for(
                    fb.type_comment(page, box, text), timeout=type_timeout)
            except asyncio.TimeoutError:
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_type_timeout")
                self._finish(job_id, "failed",
                             f"type_timeout: quá {type_timeout:.0f}s để gõ xong", shot)
                return
            if not typed:
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_type")
                self._finish(job_id, "failed", "type_failed: nội dung trong ô không khớp "
                                               "(thiếu hoặc bị nhân đôi) — đã xóa ô, chưa gửi", shot)
                return
            await self._job_step(ctx, "d. type comment")

            # Từ đây trở đi KHÔNG tự gửi lại: đã bấm Enter thì kết quả chỉ là done/uncertain.
            captured: dict = {}
            sniffer = self._comment_id_sniffer(captured)
            page.on("response", sniffer)
            db.update_job(job_id, submit_attempted_at=db.now(), step="e. submit")
            ctx.submitted = True
            await page.keyboard.press("Enter")
            ev.info("job", "đã bấm Enter", account=acc, job_id=job_id)
            await self._job_step(ctx, "e. đã submit")
            db.update_job(job_id, step="f. verify")
            # Xác nhận nhanh để báo trạng thái (không chụp ảnh); ảnh + kiểm tra chính thức sau VERIFY_AFTER_MINUTES.
            later = f"acc khác sẽ kiểm tra sau {config.get('VERIFY_AFTER_MINUTES')} phút"
            if await fb.box_contains(box, text):
                self._finish(job_id, "uncertain", "submit_failed: chữ vẫn trong ô nhập sau Enter — tool KHÔNG tự "
                                                  f"bấm lại · {later}", None)
                return
            found = await fb.find_comment_text(page, text, scrolls=3)
            if not found["found"]:
                await asyncio.sleep(5)
                await page.reload(wait_until="domcontentloaded")
                await self.step_pause()
                await fb.open_comments(page)  # reel: tải lại thì khung bình luận đóng, mở lại
                await fb.switch_sort_all(page)
                found = await fb.find_comment_text(page, text, scrolls=8)
            cid = captured.get("id") or fb.comment_id_from_url(found.get("permalink"))
            if cid:
                db.update_job(job_id, comment_id=cid, comment_permalink=fb.comment_permalink(page.url, cid))
                ev.info("job", f"comment_id {cid} (lấy từ {captured.get('source') or 'link trên trang'})",
                        account=acc, job_id=job_id)
            elif found["found"]:
                ev.warn("job", "không lấy được comment_id — lần kiểm tra sẽ tìm theo nội dung (kém chắc chắn hơn)",
                        account=acc, job_id=job_id)
            if found["found"] or cid:
                self._finish(job_id, "done", None, None)
                ev.info("job", f"đã đăng ✓ — {later}", account=acc, job_id=job_id)
            else:
                self._finish(job_id, "uncertain", "post_uncertain: đã gửi nhưng chưa thấy comment (có thể chờ duyệt) "
                                                  f"— KHÔNG tự gửi lại · {later}", None)
        except asyncio.CancelledError:
            if ctx.cancel_reason == "paused" and not ctx.submitted:
                self._requeue_paused(job_id, acc)
            raise
        except TaskCancelled as tc:
            if tc.reason == "paused":
                self._requeue_paused(job_id, acc)
            elif tc.reason == "shutdown":
                self._finish(job_id, "failed", "shutdown (chưa submit, gửi lại an toàn)", shot)
            else:
                self._finish(job_id, "cancelled", tc.reason, shot)
        except Exception as e:
            if page is not None and shot is None and not ctx.submitted:  # đã gửi thì chỉ chụp ở lần kiểm tra sau
                shot = await fb.screenshot(page, f"{acc}_job{job_id}_error")
            if ctx.submitted:
                self._finish(job_id, "uncertain", f"post_uncertain: lỗi sau submit: {type(e).__name__}: {e}"[:500], None)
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
            if sniffer is not None:  # tab có thể được dùng lại cho việc khác → gỡ bộ bắt phản hồi
                try:
                    page.remove_listener("response", sniffer)
                except Exception:
                    pass
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    pass

    @staticmethod
    def _requeue_paused(job_id, acc):
        db.update_job(job_id, status="queued", step=None, started_at=None,
                      error="tạm dừng (chưa gửi) — chạy lại từ đầu khi bấm Tiếp tục")
        ev.info("job", "dừng ngay (chưa gửi) do tạm dừng — chạy lại khi bấm Tiếp tục", account=acc, job_id=job_id)

    def interrupt_job(self, acc, reason) -> bool:
        """Dừng ngay job comment đang chạy của acc nếu CHƯA bấm gửi. Đã bấm Enter thì để chạy nốt."""
        rt = self.rt.get(acc)
        if not rt or not rt.current or rt.current.submitted:
            return False
        rt.current.cancel_reason = reason
        if rt.job_task and not rt.job_task.done():
            rt.job_task.cancel()
        return True

    @staticmethod
    def _comment_id_sniffer(captured: dict):
        """Bắt ID comment vừa tạo từ phản hồi GraphQL (lệnh tạo comment) — chính xác hơn đọc giao diện.
        Lưu 1 mẫu phản hồi vào logs/ để đối chiếu khi Facebook đổi định dạng."""
        async def on_response(resp):
            if captured.get("id") or "/api/graphql" not in resp.url:
                return
            try:
                req = resp.request
                name = req.headers.get("x-fb-friendly-name", "")
                if not name:
                    m = re.search(r"fb_api_req_friendly_name=([^&]+)", req.post_data or "")
                    name = unquote(m.group(1)) if m else ""
                if not _CREATE_COMMENT_RE.search(name):
                    return
                body = await resp.text()
                cid = fb.extract_comment_id(body)
                sample = os.path.join(config.LOG_DIR, "graphql_comment_sample.txt")
                if cid or not os.path.exists(sample):
                    with open(sample, "w", encoding="utf-8") as f:
                        f.write(f"{name}\n{resp.url}\nextracted={cid}\n\n{body[:20000]}")
                if cid:
                    captured.update(id=cid, source=f"GraphQL {name}".strip())
            except Exception:
                pass
        return on_response

    def _finish(self, job_id, status, error, shot):
        fields = dict(status=status, error=error, finished_at=db.now(), step=None)
        if shot:
            fields["screenshot"] = shot
        if status in ("done", "uncertain"):
            fields["visibility"] = "pending"
            fields["verify_at"] = db.ts(datetime.now() + timedelta(minutes=config.get("VERIFY_AFTER_MINUTES")))
        else:
            fields["visibility"] = "unverified"
        db.update_job(job_id, **fields)
        job = db.get_job(job_id)
        if status in ("failed", "cancelled", "uncertain"):
            level = {"failed": "error"}.get(status, "warn")
            ev.event(level, "job", f"{status.upper()}: {error}", account=job["account"],
                     job_id=job_id, screenshot=shot)
        # ══════════════════════════════════════════════════════════════
    # AUTO COMMENT — group scan
    # ══════════════════════════════════════════════════════════════
    async def _run_group_scan(self, acc, watcher_id):
        """Scan group feed, extract posts, match keyword, tạo comment job
        với not_before random 400–600s sau job gần nhất của acc. Chạy dưới page_lock[acc]."""
        w = db.get_watcher(watcher_id)
        if not w or not w["enabled"]:
            return

        # Dời next_scan NGAY để scheduler không push trùng trong lúc scan
        interval_min = w["interval_minutes"] or config.get("GROUP_SCAN_INTERVAL_MINUTES")
        db.update_watcher(watcher_id,
                          next_scan_at=db.ts(datetime.now() + timedelta(minutes=interval_min)))

        page = None
        try:
            page = await self.browser.new_page(acc)
            await fb.goto(page, w["group_url"])
            await self.step_pause()

            kind = fb.url_kind(page.url)
            if kind:
                db.update_watcher(watcher_id, last_scan_result=f"skip: {kind}")
                return
            if await fb.content_unavailable(page):
                db.update_watcher(watcher_id, last_scan_result="skip: content unavailable")
                return
            if await fb.needs_join_group(page):
                db.update_watcher(watcher_id, last_scan_result="skip: chưa join group")
                return

            posts = await fb.extract_posts_from_feed(
                page,
                max_posts=config.get("GROUP_SCAN_MAX_POSTS_PER_SCAN"),
                scrolls=w["max_scrolls"] or config.get("GROUP_SCAN_MAX_SCROLLS"),
                step_pause=config.get("GROUP_SCAN_STEP_PAUSE_SECONDS"),
            )

            rules = db.list_keywords(only_enabled=True, account=acc)
            interval_lo, interval_hi = config.get("AUTO_COMMENT_INTERVAL_RANGE")
            limit_acc = config.get("AUTO_COMMENT_MAX_PER_ACCOUNT_PER_DAY")
            limit_grp = config.get("AUTO_COMMENT_MAX_PER_GROUP_PER_DAY") or 0

            new_count = matched = job_count = skipped_limit = 0
            for post in posts:
                if not db.try_mark_seen(post["post_id"], w["group_url"],
                                        post["post_url"], post["text"][:200], acc):
                    continue
                new_count += 1

                rule = match_keyword(post["text"], rules)
                if not rule:
                    continue
                matched += 1

                # Rate limit acc (auto)
                if db.count_comments_today_account(acc) >= limit_acc:
                    skipped_limit += 1
                    db.update_seen_post(post["post_id"],
                                        matched_keyword=rule["keyword"], status="skipped")
                    ev.warn("auto", f"rate limit acc {acc} — skip {post['post_id']}",
                            account=acc)
                    continue
                # Rate limit group (tuỳ chọn)
                if limit_grp and db.count_comments_today_group(w["group_url"]) >= limit_grp:
                    skipped_limit += 1
                    db.update_seen_post(post["post_id"],
                                        matched_keyword=rule["keyword"], status="skipped")
                    ev.warn("auto", f"rate limit group {w['group_url']} — skip {post['post_id']}",
                            account=acc)
                    continue

                # MỚI: interval random riêng cho từng job (400–600s, có mili giây)
                interval_s = random.uniform(interval_lo, interval_hi)
                earliest = datetime.now() + timedelta(seconds=interval_s)
                last = db.next_scheduled_time(acc)
                if last:
                    after_last = last + timedelta(seconds=interval_s)
                    if after_last > earliest:
                        earliest = after_last

                job_id = db.create_job(acc, post["post_url"], rule["comment_text"],
                       not_before=db.ts(earliest), source="group")
                db.update_seen_post(post["post_id"],
                                    matched_keyword=rule["keyword"],
                                    job_id=job_id, status="comment_scheduled")
                job_count += 1
                ev.info("auto",
                        f"khớp '{rule['keyword']}' → job #{job_id} (chạy {earliest:%H:%M:%S})",
                        account=acc, job_id=job_id)

            db.update_watcher(
                watcher_id,
                last_scan_at=db.now(),
                last_scan_result=(f"{new_count} bài mới, {matched} khớp, "
                                  f"{job_count} job, {skipped_limit} skip limit"),
            )
            ev.info("auto", f"scan {w['group_url']}: {new_count} mới, {matched} khớp, "
                            f"{job_count} job, {skipped_limit} skip limit", account=acc)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            ev.error("auto", f"scan lỗi: {e}", account=acc)
            db.update_watcher(
                watcher_id,
                next_scan_at=db.ts(datetime.now() + timedelta(minutes=5)),
                last_scan_result=f"error: {e}"[:200],
            )
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    pass
    # ------------------------------------------------------------- scheduler
    
    async def _scheduler(self):
        while not self.shutting_down:
            try:
                now = datetime.now()
                ev.check_disk_space()
                self.dispatch_verifications()
                # KHÔNG tự đóng browser khi rảnh — tab keeper giữ process camoufox sống.
                # (BROWSER_IDLE_CLOSE_MINUTES giữ trong config default 0, code không gọi đóng.)
                for acc in list(self.rt):
                    self.refill(acc)
                    if not self.acc_active(acc) or not config.health_config(acc)["enabled"]:
                        continue
                    nxt = db.parse(db.get_acc(acc)["next_check_at"])
                    if not nxt or now >= nxt:
                        self.push_health(acc, "scheduled")
                # Group scan — mỗi watcher đến hạn
                for w in db.due_watchers():
                    acc = w["account"]
                    if not self.acc_active(acc):
                        db.update_watcher(w["id"],
                                          next_scan_at=db.ts(datetime.now() + timedelta(minutes=10)))
                        continue
                    self.push_bg(acc, {"type": "group_scan", "watcher_id": w["id"]})
                if config.get("CROSS_CHECK_ENABLED"):
                    nxt = db.parse(db.meta_get("next_cross_check_at"))
                    if not nxt or now >= nxt:
                        visibility.schedule_cross_checks(self)
                        db.meta_set("next_cross_check_at", db.ts(
                            now + timedelta(minutes=config.get("CROSS_CHECK_INTERVAL_MINUTES"))))
                last_maint = db.parse(db.meta_get("last_maintenance"))
                if not last_maint or now - last_maint > timedelta(hours=1):
                    db.meta_set("last_maintenance", db.now())
                    await asyncio.to_thread(self._maintenance)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                ev.error("system", f"scheduler lỗi: {e}")
            await asyncio.sleep(30)

    @staticmethod
    def _maintenance():
        """Mỗi giờ: xóa mọi dữ liệu quá DATA_RETENTION_HOURS giờ (job đã xong, lịch sử kiểm tra, nhật ký, ảnh),
        trừ job còn chờ / đang chạy và ảnh bằng chứng của acc đang bị chặn; rồi thu gọn file DB."""
        hours = config.get("DATA_RETENTION_HOURS")
        cutoff = time.time() - hours * 3600
        keep = db.referenced_screenshots()
        removed = 0
        for entry in os.scandir(config.SCREENSHOTS_DIR):
            try:
                if entry.is_file() and entry.name not in keep and entry.stat().st_mtime < cutoff:
                    os.remove(entry.path)
                    removed += 1
            except OSError:
                pass
        # Dọn các bảng phụ TRƯỚC db.prune() để bước checkpoint/VACUUM cuối đưa luôn WAL về 0.
        n2 = db.cleanup_seen_posts(config.get("SEEN_POSTS_RETENTION_DAYS"))
        n3 = db.cleanup_commented_urls(config.get("SEEN_POSTS_RETENTION_DAYS"))
        n = db.prune(hours)
        if removed or n["jobs"] or n["events"]:
            ev.log.info(f"[system] dọn dữ liệu quá {hours} giờ: {n['jobs']} job, {n['checks']} lượt kiểm tra, "
                        f"{n['events']} nhật ký, {removed} ảnh")
        if n2:
            ev.log.info(f"[system] dọn seen_posts quá {config.get('SEEN_POSTS_RETENTION_DAYS')} ngày: {n2}")
        if n3:
            ev.log.info(f"[system] dọn commented_urls quá {config.get('SEEN_POSTS_RETENTION_DAYS')} ngày: {n3}")
