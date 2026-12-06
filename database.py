"""SQLite: jobs, accounts_status, events, health_checks, cross_checks (mục 7, 13, 16).
DB là nguồn sự thật; queue trong RAM chỉ chứa job_id (15.8)."""
import sqlite3
import threading
from datetime import datetime, timedelta

import config

_conn: sqlite3.Connection | None = None
_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    post_url TEXT NOT NULL,
    comment_text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',   -- queued/running/done/failed/uncertain/cancelled
    submit_attempted_at TIMESTAMP,
    comment_permalink TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    not_before TIMESTAMP,                    -- retry: không chạy trước thời điểm này
    visibility TEXT NOT NULL DEFAULT 'pending',
    visibility_checked_by TEXT,
    error TEXT,
    screenshot TEXT,
    step TEXT,
    created_at TIMESTAMP NOT NULL,
    started_at TIMESTAMP,
    finished_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_jobs_acc_url ON jobs(account, post_url, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, account);

CREATE TABLE IF NOT EXISTS accounts_status (
    account TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'unknown',
    disabled INTEGER NOT NULL DEFAULT 0,     -- 1 = đã tắt browser (16.1), chờ user bật lại
    status_since TIMESTAMP,
    last_checked TIMESTAMP,
    next_check_at TIMESTAMP,
    consecutive_flags INTEGER NOT NULL DEFAULT 0,
    last_check_duration_ms INTEGER,
    last_error TEXT,
    evidence_screenshot TEXT,
    evidence_text TEXT,
    fb_user_id TEXT,
    last_cross_check TIMESTAMP,
    cross_check_warnings INTEGER NOT NULL DEFAULT 0,
    cross_check_summary TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT, category TEXT, account TEXT, job_id INTEGER,
    message TEXT, screenshot TEXT, created_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS health_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT, trigger TEXT, result TEXT, step_failed TEXT,
    evidence_text TEXT, screenshot TEXT, started_at TIMESTAMP, finished_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_hc_acc ON health_checks(account, id);

CREATE TABLE IF NOT EXISTS cross_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checker TEXT, target TEXT, profile_result TEXT, comment_result TEXT,
    job_id INTEGER, screenshot TEXT, created_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def parse(s: str | None) -> datetime | None:
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S") if s else None


def init():
    global _conn
    _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, isolation_level=None)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.execute("PRAGMA synchronous=NORMAL")
    _conn.executescript(SCHEMA)


def close():
    global _conn
    with _lock:
        if _conn:
            _conn.close()
            _conn = None


def q(sql, params=()):
    with _lock:
        return [dict(r) for r in _conn.execute(sql, params).fetchall()]


def q1(sql, params=()):
    rows = q(sql, params)
    return rows[0] if rows else None


def x(sql, params=()):
    """Execute + commit ngay (autocommit). Trả về lastrowid / rowcount."""
    with _lock:
        cur = _conn.execute(sql, params)
        return cur.lastrowid if sql.lstrip().upper().startswith("INSERT") else cur.rowcount


# ---------------------------------------------------------------- meta
def meta_get(key, default=None):
    r = q1("SELECT value FROM meta WHERE key=?", (key,))
    return r["value"] if r else default


def meta_set(key, value):
    x("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
      (key, value))


# ---------------------------------------------------------------- jobs
def create_job(account, post_url, comment_text) -> int:
    return x("INSERT INTO jobs(account,post_url,comment_text,status,created_at) VALUES(?,?,?,'queued',?)",
             (account, post_url, comment_text, now()))


def get_job(job_id):
    return q1("SELECT * FROM jobs WHERE id=?", (job_id,))


def update_job(job_id, **fields):
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    x(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))


def cancel_job(job_id, reason) -> bool:
    # AND status='queued' → không hủy nhầm job vừa chuyển sang running (15.8)
    return x("UPDATE jobs SET status='cancelled', error=?, finished_at=? WHERE id=? AND status='queued'",
             (reason, now(), job_id)) > 0


def cancel_queued_for_account(account, reason) -> int:
    return x("UPDATE jobs SET status='cancelled', error=?, finished_at=? WHERE account=? AND status='queued'",
             (reason, now(), account))


def find_duplicate(account, post_url, window_minutes):
    since = ts(datetime.now() - timedelta(minutes=window_minutes))
    return q1("""SELECT id, status FROM jobs WHERE account=? AND post_url=?
                 AND status IN ('queued','running','done','uncertain') AND created_at > ?
                 ORDER BY id DESC LIMIT 1""", (account, post_url, since))


def count_queued(account) -> int:
    return q1("SELECT COUNT(*) c FROM jobs WHERE account=? AND status='queued'", (account,))["c"]


def queued_ready(account, limit):
    return q("""SELECT id FROM jobs WHERE account=? AND status='queued'
                AND (not_before IS NULL OR not_before <= ?) ORDER BY created_at, id LIMIT ?""",
             (account, now(), limit))


def list_jobs(limit=100, account=None, status=None):
    sql, p = "SELECT * FROM jobs WHERE 1=1", []
    if account:
        sql += " AND account=?"; p.append(account)
    if status:
        sql += " AND status=?"; p.append(status)
    sql += " ORDER BY id DESC LIMIT ?"; p.append(limit)
    return q(sql, p)


def latest_done_job(account, hours=24):
    since = ts(datetime.now() - timedelta(hours=hours))
    return q1("""SELECT * FROM jobs WHERE account=? AND status='done' AND finished_at > ?
                 ORDER BY id DESC LIMIT 1""", (account, since))


def recover_jobs():
    """15.1 — chạy lúc startup, trước khi start worker."""
    t = now()
    failed = x("""UPDATE jobs SET status='failed', error='interrupted by restart', finished_at=?
                  WHERE status='running' AND submit_attempted_at IS NULL""", (t,))
    uncertain = x("""UPDATE jobs SET status='uncertain', error='interrupted after submit', finished_at=?
                     WHERE status='running' AND submit_attempted_at IS NOT NULL""", (t,))
    queued = q("SELECT id, account FROM jobs WHERE status='queued' ORDER BY created_at, id")
    # visibility đang pending của job đã xong mà chưa check → để unverified thay vì treo mãi
    x("UPDATE jobs SET visibility='unverified' WHERE status='done' AND visibility='pending'")
    return failed, uncertain, queued


# ---------------------------------------------------------------- accounts_status
def ensure_account_row(account):
    x("INSERT OR IGNORE INTO accounts_status(account,status,status_since) VALUES(?,'unknown',?)",
      (account, now()))


def get_acc(account):
    ensure_account_row(account)
    return q1("SELECT * FROM accounts_status WHERE account=?", (account,))


def get_acc_status(account) -> str:
    return get_acc(account)["status"]


def update_acc(account, **fields):
    ensure_account_row(account)
    if "status" in fields:
        cur = get_acc(account)
        if cur["status"] != fields["status"]:
            fields["status_since"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    x(f"UPDATE accounts_status SET {cols} WHERE account=?", (*fields.values(), account))


def all_acc_status():
    return q("SELECT * FROM accounts_status")


def delete_account_rows(account):
    x("DELETE FROM accounts_status WHERE account=?", (account,))


# ---------------------------------------------------------------- history tables
def add_health_check(**f):
    return x("""INSERT INTO health_checks(account,trigger,result,step_failed,evidence_text,screenshot,
                started_at,finished_at) VALUES(?,?,?,?,?,?,?,?)""",
             (f["account"], f["trigger"], f["result"], f.get("step_failed"), f.get("evidence_text"),
              f.get("screenshot"), f["started_at"], now()))


def health_history(account, limit=50):
    return q("SELECT * FROM health_checks WHERE account=? ORDER BY id DESC LIMIT ?", (account, limit))


def add_cross_check(**f):
    return x("""INSERT INTO cross_checks(checker,target,profile_result,comment_result,job_id,screenshot,created_at)
                VALUES(?,?,?,?,?,?,?)""",
             (f["checker"], f["target"], f.get("profile_result"), f.get("comment_result"),
              f.get("job_id"), f.get("screenshot"), now()))


def cross_history(account, limit=30):
    return q("SELECT * FROM cross_checks WHERE target=? OR checker=? ORDER BY id DESC LIMIT ?",
             (account, account, limit))


# ---------------------------------------------------------------- events
def add_event(level, category, message, account=None, job_id=None, screenshot=None):
    return x("INSERT INTO events(level,category,account,job_id,message,screenshot,created_at) VALUES(?,?,?,?,?,?,?)",
             (level, category, account, job_id, message, screenshot, now()))


def events_since(since_id, limit=200):
    return q("SELECT * FROM events WHERE id>? ORDER BY id LIMIT ?", (since_id, limit))


def recent_events(limit=200):
    return list(reversed(q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))))
