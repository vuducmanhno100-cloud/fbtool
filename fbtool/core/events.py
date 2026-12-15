"""Ghi event vào DB (dashboard long-poll) + file log."""
import errno
import logging
import os
import shutil
import sqlite3
import sys
from logging.handlers import RotatingFileHandler

from .. import config
from . import db

log = logging.getLogger("fbtool")
_FMT = logging.Formatter("%(asctime)s %(levelname)s %(message)s")


def setup_logging():
    log.setLevel(logging.INFO)
    if log.handlers:
        return
    # app.log có thể đang bị chương trình khác giữ / khóa (Windows: PermissionError) → thử tên khác,
    # vẫn không được thì chạy không có file log thay vì làm app (và selftest) chết ngay lúc mở.
    for name in ("app.log", f"app-{os.getpid()}.log"):
        try:
            fh = RotatingFileHandler(os.path.join(config.LOG_DIR, name), maxBytes=5_000_000,
                                     backupCount=3, encoding="utf-8")
        except OSError:
            continue
        fh.setFormatter(_FMT)
        log.addHandler(fh)
        break
    if sys.stderr is not None and getattr(sys.stderr, "name", "") != os.devnull:
        sh = logging.StreamHandler()
        sh.setFormatter(_FMT)
        log.addHandler(sh)


def event(level: str, category: str, message: str, account=None, job_id=None, screenshot=None):
    """level: info/warn/error · category: account/job/visibility/system"""
    prefix = " ".join(p for p in (account, f"job #{job_id}" if job_id else None) if p)
    line = f"[{category}] {prefix + ': ' if prefix else ''}{message}"
    log.log({"warn": logging.WARNING, "error": logging.ERROR}.get(level, logging.INFO), line)
    try:
        return db.add_event(level, category, message, account, job_id, screenshot)
    except db.DBClosed:
        return None
    except Exception as e:  # DB lỗi không được làm chết worker
        if _is_disk_full(e):
            _report_disk_full(e)
        else:
            log.error(f"không ghi được event vào DB: {e}")
        return None


def info(cat, msg, **kw):
    return event("info", cat, msg, **kw)


def warn(cat, msg, **kw):
    return event("warn", cat, msg, **kw)


def error(cat, msg, **kw):
    return event("error", cat, msg, **kw)


_disk_low_reported = False
_db_full_logged = False


def _is_disk_full(exc) -> bool:
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return True
    return isinstance(exc, sqlite3.OperationalError) and "full" in str(exc).lower()


def _free_mb() -> int:
    try:
        return shutil.disk_usage(config.DATA_DIR).free // (1024 * 1024)
    except Exception:
        return -1


def _report_disk_full(exc):
    global _db_full_logged
    if not _db_full_logged:
        _db_full_logged = True
        log.critical(f"[system] disk_full: {exc} (còn {_free_mb()} MB trống ở {config.DATA_DIR})")


def check_disk_space(min_free_mb: int = 500):
    """Gọi định kỳ: cảnh báo trước khi ổ đầy, báo lại khi đã hồi phục."""
    global _disk_low_reported, _db_full_logged
    free = _free_mb()
    if free < 0:
        return
    if free < min_free_mb:
        if not _disk_low_reported:
            _disk_low_reported = True
            error("system", f"disk_full: ổ chứa dữ liệu chỉ còn {free} MB — dọn bớt screenshots/logs")
    elif _disk_low_reported or _db_full_logged:
        _disk_low_reported = _db_full_logged = False
        info("system", f"dung lượng ổ đã ổn ({free} MB trống)")
