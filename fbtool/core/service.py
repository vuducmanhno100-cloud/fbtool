"""Các thao tác nghiệp vụ mà UI gọi.

- Hàm async (thay đổi trạng thái): chạy trên event loop của core qua runtime.submit().
- Hàm đọc (snapshot, list...): đọc thẳng DB, gọi được từ luồng UI.
Lỗi nghiệp vụ ném ServiceError với thông báo hiển thị được cho người dùng."""
import asyncio
import os
import shutil
import tempfile
import zipfile
from datetime import datetime, timedelta
from importlib.metadata import PackageNotFoundError, version
from urllib.parse import urlparse

from .. import __version__ as APP_VERSION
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
    return u.scheme in ("http", "https") and (host == "facebook.com" or host.endswith(".facebook.com"))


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
            raise ServiceError("cửa sổ đăng nhập của acc này đang mở — đóng tab đó trước")

    # ------------------------------------------------------------ đọc (luồng UI)
    def accounts(self) -> list[dict]:
        out = []
        for acc in config.accounts():
            st = db.get_acc(acc)
            rt = self.mgr.rt.get(acc)
            st.update(
                health_config=config.health_config(acc),
                profile_url=config.account_raw(acc).get("profile_url", ""),
                browser_running=self.browser.is_running(acc),
                login_window_open=login.is_open(acc),
                blocked=bool(st["disabled"]) or st["status"] in config.BLOCK_STATUSES,
                need_fix=st["status"] in config.NEED_FIX_STATUSES,
                queued=db.count_queued(acc),
                busy=bool(rt and rt.page_lock.locked()),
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

    @staticmethod
    def versions() -> dict:
        out = {"app": APP_VERSION}
        for pkg in ("camoufox", "playwright"):
            try:
                out[pkg] = version(pkg)
            except PackageNotFoundError:
                out[pkg] = None
        try:
            from camoufox.pkgman import installed_verstr
            out["camoufox_browser"] = installed_verstr()
        except Exception:
            out["camoufox_browser"] = None
        return out

    # ------------------------------------------------------------ jobs (core loop)
    async def create_job(self, account, post_url, comment_text, force=False) -> int:
        self._check_running()
        self._require_acc(account)
        url, text = (post_url or "").strip(), (comment_text or "").strip()
        if len(url) > MAX_URL or not is_fb_url(url):
            raise ServiceError("Link bài viết phải là link facebook.com")
        if not text:
            raise ServiceError("Nội dung comment trống")
        if len(text) > MAX_COMMENT:
            raise ServiceError(f"Comment dài quá {MAX_COMMENT} ký tự")
        st = db.get_acc(account)
        if self.mgr.is_blocked(account):
            raise ServiceError(f"{account} đang {st['status']}" + (" (đã tắt)" if st["disabled"] else ""),
                               code="account_blocked")
        if not force:
            dup = db.find_duplicate(account, url, config.get("DUPLICATE_WINDOW_MINUTES"))
            if dup:
                raise ServiceError(f"{account} đã/đang comment bài này (job #{dup['id']}, {dup['status']})",
                                   code="duplicate", job_id=dup["id"])
        if db.count_queued(account) >= config.get("COMMENT_QUEUE_MAX"):
            raise ServiceError(f"{account} đang có {config.get('COMMENT_QUEUE_MAX')} job chờ, vui lòng đợi")
        job_id = db.create_job(account, url, text)
        ev.info("job", "tạo job" + (" (force)" if force else ""), account=account, job_id=job_id)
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
        self.mgr.push_health(acc, "on_demand")

    async def fix(self, acc):
        self._check_ready()
        self._require_acc(acc)
        self._require_login_closed(acc)
        self.mgr.spawn(login.run_fix(self.mgr, acc))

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

    async def save_settings(self, acc, enabled: bool, interval_minutes: int, pre_job_minutes: int,
                            steps: list[str], profile_url: str):
        self._require_acc(acc)
        if interval_minutes < 30:
            raise ServiceError("Chu kỳ health check tối thiểu 30 phút")
        if pre_job_minutes < 0:
            raise ServiceError("Số phút 'check trước job' không được âm")
        profile_url = (profile_url or "").strip()
        if profile_url and not is_fb_url(profile_url):
            raise ServiceError("profile_url phải là link facebook.com")
        vals = dict(enabled=bool(enabled), interval_minutes=int(interval_minutes),
                    check_before_job_if_older_than_minutes=int(pre_job_minutes),
                    steps=[s for s in steps if s in config.HEALTH_STEPS] or ["me"], profile_url=profile_url)
        old = config.health_config(acc)
        config.update_account(acc, vals)
        hc = config.health_config(acc)
        if hc["interval_minutes"] != old["interval_minutes"] or (hc["enabled"] and not db.get_acc(acc)["next_check_at"]):
            db.update_acc(acc, next_check_at=db.ts(datetime.now() + timedelta(minutes=hc["interval_minutes"])))
        ev.info("account", f"cập nhật cấu hình: {vals}", account=acc)

    async def add_account(self, acc, profile_url=""):
        self._check_running()
        acc, profile_url = (acc or "").strip(), (profile_url or "").strip()
        if profile_url and not is_fb_url(profile_url):
            raise ServiceError("profile_url phải là link facebook.com")
        try:
            config.add_account(acc, profile_url)
        except ValueError as e:
            raise ServiceError(str(e))
        await self.mgr.add_account(acc)
        ev.info("account", "thêm acc — bấm [Fix] để đăng nhập", account=acc)

    async def delete_account(self, acc, keep_profile=True):
        self._require_acc(acc)
        self._require_login_closed(acc)
        db.cancel_queued_for_account(acc, "account_removed")
        await self.mgr.remove_account(acc)
        config.remove_account(acc)
        db.delete_account_rows(acc)
        if not keep_profile:
            shutil.rmtree(self.browser.profile_dir(acc), ignore_errors=True)
        ev.warn("account", f"đã xóa acc khỏi tool (giữ profile: {keep_profile})", account=acc)

    # ------------------------------------------------------------ hệ thống (core loop)
    async def export_data(self) -> str:
        out = os.path.join(winutil.desktop_dir(), f"FBCommentTool_backup_{datetime.now():%Y%m%d_%H%M%S}.zip")
        held, busy, closed = [], [], []
        # Firefox khóa file profile khi đang chạy → tạm đóng browser của acc đang rảnh
        for acc, rt in list(self.mgr.rt.items()):
            try:
                await asyncio.wait_for(rt.page_lock.acquire(), timeout=1.0)
                held.append(acc)
            except asyncio.TimeoutError:
                busy.append(acc)
        for acc in held:
            if self.browser.is_running(acc):
                await self.browser.stop_account(acc)
                closed.append(acc)
        try:
            skipped = await asyncio.to_thread(_zip_data_dir, out)
        finally:
            for acc in closed:
                if acc in self.mgr.rt and not db.get_acc(acc)["disabled"]:
                    try:
                        await self.browser.start_account(acc)
                    except Exception as e:
                        ev.warn("system", f"không mở lại được browser sau export: {e}", account=acc)
            for acc in held:
                rt = self.mgr.rt.get(acc)
                if rt and rt.page_lock.locked():
                    rt.page_lock.release()
        msg = f"Export data → {out}"
        if closed:
            msg += f" (tạm đóng {len(closed)} browser)"
        if busy:
            msg += f" — BỎ QUA {len(busy)} acc đang bận ({', '.join(busy)}): session có thể không đầy đủ"
        if skipped:
            msg += f" — bỏ qua {skipped} file bị khóa"
        ev.info("system", msg)
        return out

    async def update_now(self):
        self._check_running()
        if not config.FROZEN:
            raise ServiceError("Bản dev: cập nhật bằng git pull rồi chạy lại make dev")
        info = self.mgr.update_info or await updater.check(self.mgr)
        if not info:
            raise ServiceError("Đang dùng bản mới nhất")
        if not await updater.apply(self.mgr, self.rt.request_exit, info):
            raise ServiceError("Cập nhật không thực hiện được — xem nhật ký")


_EXPORT_SKIP_DIRS = {"update"}
_EXPORT_SKIP_FILES = {os.path.basename(config.DB_PATH) + s for s in ("", "-wal", "-shm")} | {"app.lock"}


def _zip_data_dir(out: str) -> int:
    skipped = 0
    with tempfile.TemporaryDirectory() as tmp:
        snap = os.path.join(tmp, os.path.basename(config.DB_PATH))
        db.backup_to(snap)  # bản sao nhất quán, gồm cả phần còn trong WAL
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, os.path.basename(config.DB_PATH))
            for root, dirs, files in os.walk(config.DATA_DIR):
                if root == config.DATA_DIR:
                    dirs[:] = [d for d in dirs if d not in _EXPORT_SKIP_DIRS]
                for f in files:
                    if root == config.DATA_DIR and f in _EXPORT_SKIP_FILES:
                        continue
                    p = os.path.join(root, f)
                    try:
                        z.write(p, os.path.relpath(p, config.DATA_DIR))
                    except OSError:
                        skipped += 1
    return skipped
