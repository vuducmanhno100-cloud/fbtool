"""Các thao tác nghiệp vụ mà UI gọi.

- Hàm async (thay đổi trạng thái): chạy trên event loop của core qua runtime.submit().
- Hàm đọc (snapshot, list...): đọc thẳng DB, gọi được từ luồng UI.
Lỗi nghiệp vụ ném ServiceError với thông báo hiển thị được cho người dùng."""
import shutil
from datetime import datetime, timedelta
from urllib.parse import urlparse

from .. import config, winutil
from . import db, login, updater
from . import events as ev
from .browser import ProfileMissing

MAX_URL = 2000
MAX_COMMENT = 8000


class ServiceError(Exception):
    def __init__(self, message, code=None, **data):
        super().__init__(message)
        self.code = code
        self.data = data


def is_fb_url(url: str) -> bool:
    u = urlparse(url)
    host = (u.hostname or "").lower()
    return u.scheme in ("http", "https") and (
        host in ("facebook.com", "fb.watch") or host.endswith((".facebook.com", ".fb.watch")))


class Service:
    def __init__(self, runtime):
        self.rt = runtime

    @property
    def mgr(self):
        return self.rt.mgr

    @property
    def browser(self):
        return self.rt.browser

    # ------------------------------------------------------------ kiểm tra chung
    def _check_running(self):
        if self.mgr.shutting_down:
            raise ServiceError("Tool đang tắt")

    def _check_ready(self):
        self._check_running()
        if not self.mgr.ready.is_set():
            raise ServiceError(self.rt.error or "Tool đang khởi động, chờ chút")

    @staticmethod
    def _require_acc(acc):
        if acc not in config.accounts():
            raise ServiceError(f"không có account {acc}")

    @staticmethod
    def _require_login_closed(acc):
        if login.is_open(acc):
            raise ServiceError("trình duyệt của acc này đang mở cho người dùng — đóng tab đó trước")

    # ------------------------------------------------------------ đọc (luồng UI)
    @staticmethod
    def label(acc: str, st: dict | None = None) -> str:
        return config.account_raw(acc).get("display_name") or (st or db.get_acc(acc)).get("fb_name") or acc

    def labels(self) -> dict[str, str]:
        return {acc: self.label(acc) for acc in config.accounts()}

    def accounts(self) -> list[dict]:
        out = []
        for acc in config.accounts():
            st = db.get_acc(acc)
            rt = self.mgr.rt.get(acc)
            st.update(
                label=self.label(acc, st),
                display_name=config.account_raw(acc).get("display_name", ""),
                health_config=config.health_config(acc),
                profile_url=config.account_raw(acc).get("profile_url", ""),
                browser_running=self.browser.is_running(acc),
                login_window_open=login.is_open(acc),
                paused=self.mgr.is_paused(acc),
                window_mode=login.mode(acc),
                blocked=bool(st["disabled"]) or st["status"] in config.BLOCK_STATUSES,
                need_fix=st["status"] in config.NEED_FIX_STATUSES,
                queued=db.count_queued(acc),
                busy=bool(rt and rt.page_lock.locked()),
                today_comments=db.count_comments_today_account(acc),
                daily_limit=config.get("AUTO_COMMENT_MAX_PER_ACCOUNT_PER_DAY"),
            )
            out.append(st)
        return out

    @staticmethod
    def jobs(limit=200) -> list[dict]:
        return db.list_jobs(limit)

    @staticmethod
    def job(job_id) -> dict | None:
        return db.get_job(job_id)

    @staticmethod
    def job_checks(job_id) -> list[dict]:
        return db.comment_checks(job_id)

    @staticmethod
    def events_since(last_id: int) -> list[dict]:
        return db.events_since(last_id) if last_id else db.recent_events(300)

    @staticmethod
    def health_history(acc, limit=100):
        return db.health_history(acc, limit)

    @staticmethod
    def cross_history(acc, limit=50):
        return db.cross_history(acc, limit)

    def system(self) -> dict:
        return {"phase": self.rt.phase, "error": self.rt.error, "update": self.mgr.update_info,
                "frozen": config.FROZEN, "install_mode": winutil.install_mode()}

    # ------------------------------------------------------------ jobs (core loop)
    async def create_job(self, account, post_url, comment_text, force=False) -> int:
        self._check_running()
        self._require_acc(account)
        url, text = (post_url or "").strip(), (comment_text or "").strip()
        if len(url) > MAX_URL or not is_fb_url(url):
            raise ServiceError("Link phải là bài viết / reel trên facebook.com (hoặc fb.watch)", code="invalid")
        if not text:
            raise ServiceError("Nội dung comment trống", code="invalid")
        if len(text) > MAX_COMMENT:
            raise ServiceError(f"Comment dài quá {MAX_COMMENT} ký tự", code="invalid")
        st = db.get_acc(account)
        name = self.label(account, st)
        if self.mgr.is_blocked(account):
            raise ServiceError(f"{name} đang {st['status']}" + (" (đã tắt)" if st["disabled"] else ""),
                               code="account_blocked")
        if not force:
            dup = db.find_duplicate(account, url, config.get("DUPLICATE_WINDOW_MINUTES"))
            if dup:
                raise ServiceError(f"{name} đã/đang comment bài này (job #{dup['id']}, {dup['status']})",
                                   code="duplicate", job_id=dup["id"])
        if db.count_queued(account) >= config.get("COMMENT_QUEUE_MAX"):
            raise ServiceError(f"{name} đang có {config.get('COMMENT_QUEUE_MAX')} job chờ, vui lòng đợi")
        job_id = db.create_job(account, url, text)
        ev.info("job", "tạo job" + (" (force)" if force else ""), account=account, job_id=job_id)
        self.mgr.refill(account)
        return job_id

    async def create_job(self, account, post_url, comment_text, force=False, priority=None,
                        source="manual", like_count=None, time_ago_min=None, post_time=None,
                        is_potential=False) -> int:
        self._check_running()
        self._require_acc(account)
        url, text = (post_url or "").strip(), (comment_text or "").strip()
        if len(url) > MAX_URL or not is_fb_url(url):
            raise ServiceError("Link phải là bài viết / reel trên facebook.com (hoặc fb.watch)", code="invalid")
        if not text:
            raise ServiceError("Nội dung comment trống", code="invalid")
        if len(text) > MAX_COMMENT:
            raise ServiceError(f"Comment dài quá {MAX_COMMENT} ký tự", code="invalid")
        st = db.get_acc(account)
        name = self.label(account, st)
        if self.mgr.is_blocked(account):
            raise ServiceError(f"{name} đang {st['status']}" + (" (đã tắt)" if st["disabled"] else ""),
                            code="account_blocked")
        if not force:
            dup = db.find_duplicate(account, url, config.get("DUPLICATE_WINDOW_MINUTES"))
            if dup:
                raise ServiceError(f"{name} đã/đang comment bài này (job #{dup['id']}, {dup['status']})",
                                code="duplicate", job_id=dup["id"])
        if db.count_queued(account) >= config.get("COMMENT_QUEUE_MAX"):
            raise ServiceError(f"{name} đang có {config.get('COMMENT_QUEUE_MAX')} job chờ, vui lòng đợi")
        if priority is None:
            priority = config.get("MANUAL_JOB_PRIORITY") if source == "manual" else 0
        job_id = db.create_job(account, url, text, priority=priority, like_count=like_count,
                            time_ago_min=time_ago_min, post_time=post_time,
                            is_potential=is_potential, source=source)
        ev.info("job", "tạo job" + (" (force)" if force else "") + f" [{source}]",
                account=account, job_id=job_id)
        self.mgr.refill(account)
        return job_id

    async def cancel_job(self, job_id):
        if not db.cancel_job(job_id, "user_cancelled"):
            raise ServiceError("Chỉ hủy được job đang chờ (queued)")
        ev.info("job", "user hủy job", job_id=job_id, account=db.get_job(job_id)["account"])

    async def mark_done(self, job_id):
        j = db.get_job(job_id)
        if not j or j["status"] != "uncertain":
            raise ServiceError("Chỉ áp dụng cho job uncertain")
        db.update_job(job_id, status="done", error="user xác nhận đã đăng", visibility="unverified")
        ev.info("job", "user đánh dấu đã đăng", account=j["account"], job_id=job_id)

    async def resend(self, job_id) -> int:
        """UI phải tự hỏi xác nhận trước khi gửi lại job uncertain (có thể trùng comment)."""
        j = db.get_job(job_id)
        if not j or j["status"] not in ("failed", "uncertain", "cancelled"):
            raise ServiceError("Chỉ gửi lại job failed / uncertain / cancelled")
        return await self.create_job(j["account"], j["post_url"], j["comment_text"], force=True)

    # ------------------------------------------------------------ accounts (core loop)
    async def check_now(self, acc):
        self._check_ready()
        self._require_acc(acc)
        if db.get_acc(acc)["disabled"]:
            raise ServiceError("Acc đang tắt — dùng [Bật lại] hoặc [Fix]")
        if self.mgr.is_paused(acc):
            raise ServiceError("Acc đang tạm dừng — bấm [Tiếp tục] trước")
        self.mgr.push_health(acc, "on_demand")

    async def pause(self, acc):
        self._check_ready()
        self._require_acc(acc)
        await self.mgr.pause_account(acc)

    async def resume(self, acc):
        self._check_ready()
        self._require_acc(acc)
        self.mgr.resume_account(acc)

    async def fix(self, acc):
        self._check_ready()
        self._require_acc(acc)
        self._require_login_closed(acc)
        self.mgr.spawn(login.run_fix(self.mgr, acc))

    async def open_browser(self, acc):
        """Mở trình duyệt của acc để người dùng tự dùng; không đổi trạng thái acc."""
        self._check_ready()
        self._require_acc(acc)
        self._require_login_closed(acc)
        if not self.browser.profile_exists(acc):
            raise ServiceError("acc chưa có profile — bấm [Fix (đăng nhập)] trước")
        self.mgr.spawn(login.run_browse(self.mgr, acc))

    async def enable(self, acc):
        self._check_ready()
        self._require_acc(acc)
        self._require_login_closed(acc)
        if db.get_acc(acc)["status"] in config.NEED_FIX_STATUSES:
            raise ServiceError("Acc cần [Fix] (đăng nhập / xác minh tay)")
        try:
            await self.mgr.enable_account(acc)
        except ProfileMissing as e:
            raise ServiceError(str(e))

    async def save_settings(self, acc, display_name: str, enabled: bool, interval_minutes: int,
                            pre_job_minutes: int, steps: list[str], profile_url: str):
        self._require_acc(acc)
        if interval_minutes < 30:
            raise ServiceError("Chu kỳ health check tối thiểu 30 phút")
        if pre_job_minutes < 0:
            raise ServiceError("Số phút 'check trước job' không được âm")
        profile_url = (profile_url or "").strip()
        if profile_url and not is_fb_url(profile_url):
            raise ServiceError("profile_url phải là link facebook.com")
        vals = dict(display_name=(display_name or "").strip()[:80], enabled=bool(enabled), interval_minutes=int(interval_minutes),
                    check_before_job_if_older_than_minutes=int(pre_job_minutes),
                    steps=[s for s in steps if s in config.HEALTH_STEPS] or ["me"], profile_url=profile_url)
        old = config.health_config(acc)
        config.update_account(acc, vals)
        hc = config.health_config(acc)
        if hc["interval_minutes"] != old["interval_minutes"] or (hc["enabled"] and not db.get_acc(acc)["next_check_at"]):
            db.update_acc(acc, next_check_at=db.ts(datetime.now() + timedelta(minutes=hc["interval_minutes"])))
        ev.info("account", f"cập nhật cấu hình: {vals}", account=acc)

    async def add_account(self, display_name="", profile_url="") -> str:
        """Mã acc (tên thư mục profile) tự sinh acc1, acc2...; người dùng chỉ thấy tên hiển thị."""
        self._check_running()
        display_name, profile_url = (display_name or "").strip()[:80], (profile_url or "").strip()
        if profile_url and not is_fb_url(profile_url):
            raise ServiceError("profile_url phải là link facebook.com")
        acc = config.next_account_id()
        try:
            config.add_account(acc, profile_url, display_name)
        except ValueError as e:
            raise ServiceError(str(e))
        await self.mgr.add_account(acc)
        ev.info("account", f"thêm acc {display_name or acc} — bấm [Fix] để đăng nhập", account=acc)
        return acc

    async def delete_account(self, acc, keep_profile=True):
        self._require_acc(acc)
        self._require_login_closed(acc)
        name = self.label(acc)
        db.cancel_queued_for_account(acc, "account_removed")
        await self.mgr.remove_account(acc)
        config.remove_account(acc)
        db.delete_account_rows(acc)
        if not keep_profile:
            shutil.rmtree(self.browser.profile_dir(acc), ignore_errors=True)
        ev.warn("account", f"đã xóa {name} khỏi tool (giữ profile: {keep_profile})", account=acc)

    # ------------------------------------------------------------ hệ thống (core loop)
    async def update_now(self):
        self._check_running()
        if not config.FROZEN:
            raise ServiceError("Bản dev: cập nhật bằng git pull rồi chạy lại make dev")
        info = self.mgr.update_info or await updater.check(self.mgr)
        if not info:
            raise ServiceError("Đang dùng bản mới nhất")
        if not await updater.apply(self.mgr, self.rt.request_exit, info):
            raise ServiceError("Cập nhật không thực hiện được — xem nhật ký")

    # ══════════════════════════════════════════════════════════════
    # AUTO COMMENT — keywords / watchers / stats
    # ══════════════════════════════════════════════════════════════

    @staticmethod
    def keywords() -> list[dict]:
        return db.list_keywords()

    async def save_keyword(self, kid, keyword, comment_text, priority=0, enabled=True):
        keyword, comment_text = (keyword or "").strip(), (comment_text or "").strip()
        if not keyword or not comment_text:
            raise ServiceError("Từ khóa và comment không được trống", code="invalid")
        try:
            priority = int(priority)
        except (ValueError, TypeError):
            raise ServiceError("Ưu tiên phải là số nguyên", code="invalid")
        if kid:
            if not db.get_keyword(kid):
                raise ServiceError("Không có từ khóa này")
            db.update_keyword(kid, keyword=keyword, comment_text=comment_text,
                              priority=priority, enabled=bool(enabled))
        else:
            kid = db.create_keyword(keyword, comment_text, priority, bool(enabled))
        ev.info("auto", f"lưu keyword '{keyword[:40]}'")
        return kid

    async def delete_keyword(self, kid):
        db.delete_keyword(kid)

    @staticmethod
    def watchers() -> list[dict]:
        return db.list_watchers()

    async def save_watcher(self, wid, group_url, account, interval_minutes=30,
                           max_scrolls=5, enabled=True):
        self._require_acc(account)
        url = (group_url or "").strip()
        if "facebook.com/groups/" not in url:
            raise ServiceError("Link phải là group facebook (facebook.com/groups/...)",
                               code="invalid")
        try:
            interval_minutes = int(interval_minutes)
            max_scrolls = int(max_scrolls)
        except (ValueError, TypeError):
            raise ServiceError("Chu kỳ và scroll phải là số nguyên", code="invalid")
        if interval_minutes < 5:
            raise ServiceError("Chu kỳ tối thiểu 5 phút", code="invalid")
        if not 1 <= max_scrolls <= 20:
            raise ServiceError("Scroll mỗi scan trong khoảng 1–20", code="invalid")
        if wid:
            if not db.get_watcher(wid):
                raise ServiceError("Không có nhóm này")
            db.update_watcher(wid, group_url=url, account=account,
                              interval_minutes=interval_minutes,
                              max_scrolls=max_scrolls, enabled=bool(enabled))
        else:
            try:
                wid = db.create_watcher(url, account, interval_minutes, max_scrolls)
            except Exception as e:
                if "UNIQUE" in str(e):
                    raise ServiceError("Cặp (nhóm, acc) này đã tồn tại")
                raise
            if not enabled:
                db.update_watcher(wid, enabled=False)
        ev.info("auto", f"lưu watcher {url} → {account}", account=account)
        return wid

    async def delete_watcher(self, wid):
        db.delete_watcher(wid)

    def auto_stats(self) -> list[dict]:
        limit = config.get("AUTO_COMMENT_MAX_PER_ACCOUNT_PER_DAY")
        return [{
            "account": acc,
            "label": self.label(acc),
            "today": db.count_comments_today_account(acc),
            "limit": limit,
        } for acc in config.accounts()]

    @staticmethod
    def seen_posts(limit=100, group_url=None) -> list[dict]:
        return db.list_seen_posts(limit, group_url)
