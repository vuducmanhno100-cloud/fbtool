"""SQLite là nguồn sự thật; queue trong RAM chỉ chứa job_id.
seed.db (schema tạo sẵn) đi kèm bản cài, được chép ra APPDATA ở lần chạy đầu."""
import os
import shutil
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Callable

from .. import config

SCHEMA_VERSION = 8

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    post_url TEXT NOT NULL,
    comment_text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    submit_attempted_at TIMESTAMP,
    comment_permalink TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    not_before TIMESTAMP,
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
    disabled INTEGER NOT NULL DEFAULT 0,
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

MIGRATIONS: dict[int, "str | Callable"] = {
    1: "ALTER TABLE accounts_status ADD COLUMN fb_name TEXT;",
    2: "ALTER TABLE jobs ADD COLUMN verify_at TIMESTAMP;",
    3: """
        ALTER TABLE jobs ADD COLUMN comment_id TEXT;
        CREATE TABLE IF NOT EXISTS comment_checks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER NOT NULL, checker TEXT NOT NULL,
            result TEXT NOT NULL,
            method TEXT,
            note TEXT, screenshot TEXT, checked_at TIMESTAMP NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_cc_job ON comment_checks(job_id, checker);
    """,
    4: """ 
        CREATE TABLE IF NOT EXISTS keyword_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword TEXT NOT NULL,
            comment_text TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            priority INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_keyword_enabled
            ON keyword_rules(enabled, priority DESC);

        CREATE TABLE IF NOT EXISTS group_watchers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_url TEXT NOT NULL,
            account TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            interval_minutes INTEGER NOT NULL DEFAULT 30,
            max_scrolls INTEGER NOT NULL DEFAULT 5,
            last_scan_at TIMESTAMP,
            next_scan_at TIMESTAMP,
            last_scan_result TEXT,
            created_at TIMESTAMP NOT NULL,
            UNIQUE(group_url, account)
        );
        CREATE INDEX IF NOT EXISTS idx_watcher_due
            ON group_watchers(enabled, next_scan_at);

        CREATE TABLE IF NOT EXISTS seen_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id TEXT NOT NULL UNIQUE,
            group_url TEXT NOT NULL,
            post_url TEXT NOT NULL,
            post_excerpt TEXT,
            matched_keyword TEXT,
            job_id INTEGER,
            account TEXT,
            status TEXT NOT NULL DEFAULT 'seen',
            first_seen_at TIMESTAMP NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_seen_posts_group
            ON seen_posts(group_url, first_seen_at);
    """,
}
MIGRATIONS[5] = """
    ALTER TABLE jobs ADD COLUMN priority REAL NOT NULL DEFAULT 0;
    ALTER TABLE jobs ADD COLUMN like_count INTEGER;
    ALTER TABLE jobs ADD COLUMN time_ago_min INTEGER;
    ALTER TABLE jobs ADD COLUMN post_time TIMESTAMP;
    ALTER TABLE jobs ADD COLUMN is_potential INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE jobs ADD COLUMN source TEXT NOT NULL DEFAULT 'manual';
    CREATE INDEX IF NOT EXISTS idx_jobs_priority ON jobs(account, status, priority DESC, created_at);

    CREATE TABLE IF NOT EXISTS commented_urls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_url TEXT NOT NULL,
        account TEXT NOT NULL,
        job_id INTEGER,
        commented_at TIMESTAMP NOT NULL,
        UNIQUE(post_url, account)
    );
    CREATE INDEX IF NOT EXISTS idx_commented_urls_account ON commented_urls(account, post_url);
"""
MIGRATIONS[6] = """
    CREATE TABLE IF NOT EXISTS commented_urls_new (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_url TEXT NOT NULL UNIQUE,
        account TEXT NOT NULL,
        job_id INTEGER,
        commented_at TIMESTAMP NOT NULL
    );
    INSERT OR IGNORE INTO commented_urls_new (post_url, account, job_id, commented_at)
        SELECT post_url, account, job_id, commented_at FROM commented_urls;
    DROP TABLE commented_urls;
    ALTER TABLE commented_urls_new RENAME TO commented_urls;
    CREATE INDEX IF NOT EXISTS idx_commented_urls_account ON commented_urls(account, post_url);
"""


def _migrate_7(conn: sqlite3.Connection, default_account: str):
    """Migration v7→v8: keyword_rules thêm account + UNIQUE(account, keyword).
    Keyword cũ → gán hết vào default_account (acc đầu tiên trong config)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS keyword_rules_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account TEXT NOT NULL,
            keyword TEXT NOT NULL,
            comment_text TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            priority INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP NOT NULL,
            UNIQUE(account, keyword)
        );
    """)
    conn.execute("""
        INSERT OR IGNORE INTO keyword_rules_new (account, keyword, comment_text, enabled, priority, created_at)
        SELECT ?, keyword, comment_text, enabled, priority, created_at FROM keyword_rules
    """, (default_account,))
    conn.executescript("""
        DROP TABLE keyword_rules;
        ALTER TABLE keyword_rules_new RENAME TO keyword_rules;
        CREATE INDEX IF NOT EXISTS idx_keyword_enabled ON keyword_rules(account, enabled, priority DESC);
    """)

MIGRATIONS[7] = _migrate_7


_conn: sqlite3.Connection | None = None
_lock = threading.RLock()


class DBClosed(RuntimeError):
    pass


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def parse(s: str | None) -> datetime | None:
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _apply_schema(conn: sqlite3.Connection, default_account: str = "acc1"):
    conn.executescript(SCHEMA)
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
    while ver < SCHEMA_VERSION:
        if ver in MIGRATIONS:
            m = MIGRATIONS[ver]
            if callable(m):
                m(conn, default_account)
            else:
                conn.executescript(m)
        ver += 1
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def build_seed(path: str):
    """Gọi lúc build (build.bat) để tạo seed.db nhúng vào EXE."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if os.path.exists(path):
        os.remove(path)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
    _apply_schema(conn, default_account="acc1")
    conn.commit()
    conn.execute("VACUUM")
    conn.close()


def init():
    global _conn
    if not os.path.exists(config.DB_PATH):
        seed = config.resource_path("seed.db")
        if os.path.exists(seed):
            shutil.copyfile(seed, config.DB_PATH)
    conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    if conn.execute("PRAGMA auto_vacuum").fetchone()[0] != 2:
        conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
        conn.execute("VACUUM")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    accs = config.accounts()
    default_acc = accs[0] if accs else "acc1"
    _apply_schema(conn, default_account=default_acc)
    with _lock:
        _conn = conn


def close():
    global _conn
    with _lock:
        if _conn:
            _conn.close()
            _conn = None


def _c() -> sqlite3.Connection:
    if _conn is None:
        raise DBClosed("database chưa mở hoặc đã đóng")
    return _conn


def q(sql, params=()):
    with _lock:
        return [dict(r) for r in _c().execute(sql, params).fetchall()]


def q1(sql, params=()):
    rows = q(sql, params)
    return rows[0] if rows else None


def x(sql, params=()):
    with _lock:
        cur = _c().execute(sql, params)
        return cur.lastrowid if sql.lstrip().upper().startswith("INSERT") else cur.rowcount


def backup_to(path: str):
    dst = sqlite3.connect(path)
    try:
        with _lock:
            _c().backup(dst)
    finally:
        dst.close()


def prune(hours: int) -> dict:
    cutoff = ts(datetime.now() - timedelta(hours=hours))
    old_jobs = "SELECT id FROM jobs WHERE status IN ('done','failed','cancelled','uncertain') " \
               "AND visibility != 'checking' AND COALESCE(finished_at, created_at) < ?"
    n = {
        "checks": x(f"DELETE FROM comment_checks WHERE checked_at < ? OR job_id IN ({old_jobs})", (cutoff, cutoff)),
        "jobs": x(f"DELETE FROM jobs WHERE id IN ({old_jobs})", (cutoff,)),
        "events": x("DELETE FROM events WHERE created_at < ?", (cutoff,)),
        "health": x("DELETE FROM health_checks WHERE started_at < ?", (cutoff,)),
        "cross": x("DELETE FROM cross_checks WHERE created_at < ?", (cutoff,)),
    }
    with _lock:
        _c().execute("PRAGMA incremental_vacuum")
        _c().execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return n


def referenced_screenshots() -> set[str]:
    return {r["evidence_screenshot"] for r in q("SELECT evidence_screenshot FROM accounts_status "
                                                "WHERE evidence_screenshot IS NOT NULL")}


# ---------------------------------------------------------------- meta
def meta_get(key, default=None):
    r = q1("SELECT value FROM meta WHERE key=?", (key,))
    return r["value"] if r else default


def meta_set(key, value):
    x("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
      (key, value))


def create_job(account, post_url, comment_text, not_before=None, priority=None,
               like_count=None, time_ago_min=None, post_time=None, is_potential=False,
               source="manual") -> int:
    if priority is None:
        priority = config.get("MANUAL_JOB_PRIORITY") if source == "manual" else 0
    return x("""INSERT INTO jobs(account,post_url,comment_text,status,not_before,created_at,
                priority,like_count,time_ago_min,post_time,is_potential,source)
                VALUES(?,?,?,'queued',?,?,?,?,?,?,?,?)""",
             (account, post_url, comment_text, not_before, now(), priority,
              like_count, time_ago_min, post_time, 1 if is_potential else 0, source))


def get_job(job_id):
    return q1("SELECT * FROM jobs WHERE id=?", (job_id,))


def update_job(job_id, **fields):
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    x(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))


def cancel_job(job_id, reason) -> bool:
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


def count_queued(account=None) -> int:
    if account is None:
        return q1("SELECT COUNT(*) c FROM jobs WHERE status IN ('queued','running')")["c"]
    return q1("SELECT COUNT(*) c FROM jobs WHERE account=? AND status='queued'", (account,))["c"]


def queued_ready(account, limit):
    return q("""SELECT id, priority FROM jobs WHERE account=? AND status='queued'
                AND (not_before IS NULL OR not_before <= ?)
                ORDER BY priority DESC, created_at, id LIMIT ?""",
             (account, now(), limit))


def list_jobs(limit=100, account=None, status=None):
    sql, p = "SELECT * FROM jobs WHERE 1=1", []
    if account:
        sql += " AND account=?"
        p.append(account)
    if status:
        sql += " AND status=?"
        p.append(status)
    sql += " ORDER BY id DESC LIMIT ?"
    p.append(limit)
    return q(sql, p)


def latest_done_job(account, hours=24):
    since = ts(datetime.now() - timedelta(hours=hours))
    return q1("""SELECT * FROM jobs WHERE account=? AND status='done' AND finished_at > ?
                 ORDER BY id DESC LIMIT 1""", (account, since))


def close_running_jobs(account=None, reason="interrupted by restart") -> tuple[int, int]:
    t = now()
    where, p = "status='running'", []
    if account:
        where += " AND account=?"
        p.append(account)
    failed = x(f"UPDATE jobs SET status='failed', error=?, finished_at=?, step=NULL, visibility='unverified' "
               f"WHERE {where} AND submit_attempted_at IS NULL", (f"{reason} (chưa submit)", t, *p))
    uncertain = x(f"UPDATE jobs SET status='uncertain', error=?, finished_at=?, step=NULL "
                  f"WHERE {where} AND submit_attempted_at IS NOT NULL", (f"{reason} (sau submit)", t, *p))
    return failed, uncertain


def recover_jobs():
    failed, uncertain = close_running_jobs()
    queued = q1("SELECT COUNT(*) c FROM jobs WHERE status='queued'")["c"]
    x("""UPDATE jobs SET visibility = CASE WHEN EXISTS (SELECT 1 FROM comment_checks c WHERE c.job_id = jobs.id
         AND c.result = 'hidden') THEN 'suspect' ELSE 'pending' END WHERE visibility = 'checking'""")
    x("""UPDATE jobs SET visibility='unverified' WHERE status IN ('done','uncertain')
         AND visibility='pending' AND verify_at IS NULL""")
    return failed, uncertain, queued


def verify_pool(within_hours: int) -> list[dict]:
    since = ts(datetime.now() - timedelta(hours=within_hours))
    return q("""SELECT * FROM jobs WHERE status IN ('done','uncertain') AND visibility IN ('pending','suspect')
                AND verify_at IS NOT NULL AND verify_at <= ? AND finished_at > ? ORDER BY verify_at""",
             (now(), since))


def add_comment_check(job_id, checker, result, method, note=None, screenshot=None):
    x("""INSERT INTO comment_checks(job_id,checker,result,method,note,screenshot,checked_at)
         VALUES(?,?,?,?,?,?,?)""", (job_id, checker, result, method, note, screenshot, now()))


def comment_checks(job_id) -> list[dict]:
    return q("SELECT * FROM comment_checks WHERE job_id=? ORDER BY id", (job_id,))


def checkers_of(job_ids: list[int]) -> dict[int, set[str]]:
    if not job_ids:
        return {}
    marks = ",".join("?" * len(job_ids))
    out: dict[int, set[str]] = {}
    for r in q(f"SELECT job_id, checker FROM comment_checks WHERE job_id IN ({marks})", tuple(job_ids)):
        out.setdefault(r["job_id"], set()).add(r["checker"])
    return out


# ---------------------------------------------------------------- accounts_status
def ensure_account_row(account):
    x("INSERT OR IGNORE INTO accounts_status(account,status,status_since) VALUES(?,'unknown',?)",
      (account, now()))


def get_acc(account):
    ensure_account_row(account)
    return q1("SELECT * FROM accounts_status WHERE account=?", (account,))


def update_acc(account, **fields):
    if not fields:
        return
    ensure_account_row(account)
    if "status" in fields and get_acc(account)["status"] != fields["status"]:
        fields["status_since"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    x(f"UPDATE accounts_status SET {cols} WHERE account=?", (*fields.values(), account))


def label(account) -> str:
    return config.account_raw(account).get("display_name") or get_acc(account).get("fb_name") or account


def all_acc_status():
    return q("SELECT * FROM accounts_status")


def delete_account_rows(account):
    x("DELETE FROM accounts_status WHERE account=?", (account,))


# ---------------------------------------------------------------- history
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


def events_since(since_id, limit=200, account=None):
    if account:
        return q("SELECT * FROM events WHERE id>? AND (account=? OR account IS NULL) ORDER BY id LIMIT ?",
                 (since_id, account, limit))
    return q("SELECT * FROM events WHERE id>? ORDER BY id LIMIT ?", (since_id, limit))


def recent_events(limit=200, account=None):
    if account:
        return list(reversed(q("SELECT * FROM events WHERE account=? OR account IS NULL ORDER BY id DESC LIMIT ?",
                               (account, limit))))
    return list(reversed(q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))))


# ══════════════════════════════════════════════════════════════
# AUTO COMMENT — keyword_rules (per-account)
# ══════════════════════════════════════════════════════════════
def create_keyword(account, keyword, comment_text, priority=0, enabled=True) -> int:
    return x("INSERT INTO keyword_rules(account,keyword,comment_text,priority,enabled,created_at) "
             "VALUES(?,?,?,?,?,?)",
             (account, keyword.strip(), comment_text.strip(), int(priority),
              1 if enabled else 0, now()))


def list_keywords(only_enabled=False, account=None):
    sql, p = "SELECT * FROM keyword_rules", []
    conds = []
    if only_enabled:
        conds.append("enabled=1")
    if account:
        conds.append("account=?")
        p.append(account)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY priority DESC, id DESC"
    return q(sql, p)


def get_keyword(kid):
    return q1("SELECT * FROM keyword_rules WHERE id=?", (kid,))


def update_keyword(kid, **fields):
    if not fields:
        return
    if "enabled" in fields:
        fields["enabled"] = 1 if fields["enabled"] else 0
    cols = ", ".join(f"{k}=?" for k in fields)
    x(f"UPDATE keyword_rules SET {cols} WHERE id=?", (*fields.values(), kid))


def delete_keyword(kid):
    x("DELETE FROM keyword_rules WHERE id=?", (kid,))


# ══════════════════════════════════════════════════════════════
# AUTO COMMENT — group_watchers (per-account, DB đã có account)
# ══════════════════════════════════════════════════════════════
def create_watcher(group_url, account, interval_minutes=30, max_scrolls=5) -> int:
    next_at = ts(datetime.now() + timedelta(minutes=interval_minutes))
    return x("""INSERT INTO group_watchers(group_url,account,interval_minutes,
                max_scrolls,next_scan_at,created_at) VALUES(?,?,?,?,?,?)""",
             (group_url.strip(), account, int(interval_minutes),
              int(max_scrolls), next_at, now()))


def list_watchers(account=None):
    if account:
        return q("SELECT * FROM group_watchers WHERE account=? ORDER BY id DESC", (account,))
    return q("SELECT * FROM group_watchers ORDER BY id DESC")


def get_watcher(wid):
    return q1("SELECT * FROM group_watchers WHERE id=?", (wid,))


def update_watcher(wid, **fields):
    if not fields:
        return
    if "enabled" in fields:
        fields["enabled"] = 1 if fields["enabled"] else 0
    cols = ", ".join(f"{k}=?" for k in fields)
    x(f"UPDATE group_watchers SET {cols} WHERE id=?", (*fields.values(), wid))


def delete_watcher(wid):
    x("DELETE FROM group_watchers WHERE id=?", (wid,))


def due_watchers():
    return q("""SELECT * FROM group_watchers
                WHERE enabled=1 AND (next_scan_at IS NULL OR next_scan_at <= ?)
                ORDER BY next_scan_at""", (now(),))


# ══════════════════════════════════════════════════════════════
# AUTO COMMENT — seen_posts
# ══════════════════════════════════════════════════════════════
def try_mark_seen(post_id, group_url, post_url, excerpt, account) -> bool:
    with _lock:
        cur = _c().execute(
            """INSERT OR IGNORE INTO seen_posts
               (post_id,group_url,post_url,post_excerpt,account,status,first_seen_at)
               VALUES(?,?,?,?,?,'seen',?)""",
            (post_id, group_url, post_url, excerpt, account, now()),
        )
        return cur.rowcount > 0


def update_seen_post(post_id, **fields):
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    x(f"UPDATE seen_posts SET {cols} WHERE post_id=?", (*fields.values(), post_id))


def list_seen_posts(limit=100, group_url=None):
    sql, p = "SELECT * FROM seen_posts", []
    if group_url:
        sql += " WHERE group_url=?"
        p.append(group_url)
    sql += " ORDER BY id DESC LIMIT ?"
    p.append(limit)
    return q(sql, p)


def cleanup_seen_posts(days=60):
    cutoff = ts(datetime.now() - timedelta(days=days))
    return x("DELETE FROM seen_posts WHERE first_seen_at < ?", (cutoff,))


# ══════════════════════════════════════════════════════════════
# AUTO COMMENT — counters
# ══════════════════════════════════════════════════════════════
def count_comments_today_account(account) -> int:
    return q1("""SELECT COUNT(*) c FROM jobs
                 WHERE account=? AND status='done'
                 AND DATE(finished_at) = DATE('now','localtime')""", (account,))["c"]


def count_comments_today_group(group_url) -> int:
    return q1("""SELECT COUNT(*) c FROM seen_posts sp
                 JOIN jobs j ON j.id = sp.job_id
                 WHERE sp.group_url=? AND j.status='done'
                 AND DATE(j.finished_at) = DATE('now','localtime')""", (group_url,))["c"]


def next_scheduled_time(account) -> datetime | None:
    since = ts(datetime.now() - timedelta(hours=24))
    r = q1("""SELECT MAX(COALESCE(not_before, finished_at, started_at)) t
              FROM jobs WHERE account=? AND status IN ('queued','running','done')
              AND created_at > ?""", (account, since))
    return parse(r["t"]) if r and r["t"] else None


def mark_url_commented(post_url, account, job_id=None) -> bool:
    with _lock:
        cur = _c().execute(
            "INSERT OR IGNORE INTO commented_urls(post_url, account, job_id, commented_at) VALUES(?,?,?,?)",
            (post_url, account, job_id, now()))
        return cur.rowcount > 0


def update_commented_url_job(post_url, job_id):
    x("UPDATE commented_urls SET job_id=? WHERE post_url=?", (job_id, post_url))


def unmark_url(post_url):
    x("DELETE FROM commented_urls WHERE post_url=?", (post_url,))


def cleanup_commented_urls(days=60):
    cutoff = ts(datetime.now() - timedelta(days=days))
    return x("DELETE FROM commented_urls WHERE commented_at < ?", (cutoff,))