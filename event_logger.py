"""Ghi event vào DB (dashboard long-poll) + file log (mục 4)."""
import errno
import logging
import os
import shutil
import sqlite3
import sys
from logging.handlers import RotatingFileHandler

import config
import database as db

log = logging.getLogger("fbtool")


def setup_logging():
    log.setLevel(logging.INFO)
    if log.handlers:
        return
    fh = RotatingFileHandler(os.path.join(config.LOG_DIR, "app.log"), maxBytes=5_000_000,
                             backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(fh)
    if sys.stderr is not None:  # EXE --windowed không có console
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(sh)


def event(level: str, category: str, message: str, account=None, job_id=None, screenshot=None):
    """level: info/warn/error · category: account/job/visibility/system"""
    prefix = " ".join(p for p in (account, f"job #{job_id}" if job_id else None) if p)
    line = f"[{category}] {prefix + ': ' if prefix else ''}{message}"
    getattr(log, {"warn": "warning"}.get(level, level), log.info)(line)
    try:
        return db.add_event(level, category, message, account, job_id, screenshot)
    except Exception as e:  # DB lỗi không được làm chết worker
        if is_disk_full(e):
            _report_disk_full(e)
        else:
            log.error(f"không ghi được event vào DB: {e}")


_disk_full_reported = False   # đã báo dashboard (ổ sắp đầy)
_db_full_logged = False       # đã ghi log lỗi DB do ổ đầy


def is_disk_full(exc) -> bool:
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return True
    return isinstance(exc, sqlite3.OperationalError) and "full" in str(exc).lower()


def _report_disk_full(exc):
    """Ổ đầy: DB không ghi được → chỉ ghi file log (nếu còn ghi được), báo 1 lần.
    check_disk_space() trong scheduler sẽ báo lên dashboard khi ghi được lại."""
    global _db_full_logged
    try:
        free_mb = shutil.disk_usage(config.DATA_DIR).free // (1024 * 1024)
    except Exception:
        free_mb = -1
    if not _db_full_logged:
        _db_full_logged = True
        log.critical(f"[system] disk_full: {exc} (còn {free_mb} MB trống ở {config.DATA_DIR})")


def check_disk_space(min_free_mb: int = 500):
    """Gọi định kỳ (scheduler): cảnh báo trước khi ổ đầy hẳn; báo lại khi đã hồi phục."""
    global _disk_full_reported, _db_full_logged
    try:
        free_mb = shutil.disk_usage(config.DATA_DIR).free // (1024 * 1024)
    except Exception:
        return
    if free_mb < min_free_mb:
        if not _disk_full_reported:
            _disk_full_reported = True
            error("system", f"disk_full: ổ chứa dữ liệu chỉ còn {free_mb} MB — dọn bớt screenshots/logs")
    elif _disk_full_reported or _db_full_logged:
        _disk_full_reported = False
        _db_full_logged = False
        info("system", f"dung lượng ổ đã ổn ({free_mb} MB trống)")


def info(cat, msg, **kw):
    return event("info", cat, msg, **kw)


def warn(cat, msg, **kw):
    return event("warn", cat, msg, **kw)


def error(cat, msg, **kw):
    return event("error", cat, msg, **kw)
