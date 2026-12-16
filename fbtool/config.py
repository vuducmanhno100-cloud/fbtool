"""Đường dẫn, cấu hình chung + per-account.
Mặc định ở đây; %APPDATA%\\FBCommentTool\\config.json chỉ lưu phần khác mặc định,
nên bản mới đổi mặc định (pattern, timeout...) vẫn có hiệu lực với config cũ."""
import copy
import json
import os
import re
import sys
import threading

from . import APP_NAME

# Dữ liệu theo từng user Windows, tách khỏi thư mục cài (Program Files không ghi được, gỡ app không mất dữ liệu).
if os.environ.get("APPDATA"):
    DATA_DIR = os.path.join(os.environ["APPDATA"], APP_NAME)
else:
    DATA_DIR = os.path.join(os.path.expanduser("~"), "." + APP_NAME)

DB_PATH = os.path.join(DATA_DIR, "fb_tool.db")
PROFILES_DIR = os.path.join(DATA_DIR, "profiles")
SCREENSHOTS_DIR = os.path.join(DATA_DIR, "screenshots")
# "log" thay cho "logs": đường dẫn ...\\FBCommentTool\\logs cũ bị một chương trình ngoài giữ quyền / làm treo khi truy cập
LOG_DIR = os.path.join(DATA_DIR, "log")
UPDATE_DIR = os.path.join(DATA_DIR, "update")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")

FROZEN = getattr(sys, "frozen", False)
# Gốc chứa file đóng gói kèm (assets/, seed.db): _MEIPASS khi chạy EXE, thư mục repo khi dev
RESOURCE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Trạng thái chặn job; không cho chỉnh trong config vì là logic của tool.
NEED_FIX_STATUSES = ("checkpoint", "logged_out", "no_profile", "duplicate")
BLOCK_STATUSES = ("restricted", "group_restricted") + NEED_FIX_STATUSES

ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,32}$")


def resource_path(rel: str) -> str:
    return os.path.join(RESOURCE_DIR, rel)


def _writable_dir(d: str) -> bool:
    try:
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, f".w{os.getpid()}")
        with open(probe, "w") as f:
            f.write("x")
        os.remove(probe)
        return True
    except OSError:
        return False


def ensure_dirs():
    global LOG_DIR
    for d in (DATA_DIR, PROFILES_DIR, SCREENSHOTS_DIR, UPDATE_DIR):
        os.makedirs(d, exist_ok=True)
    # logs/ bị chương trình khác khóa / sai quyền thì dùng thư mục dự phòng — log không được làm app chết.
    local = os.environ.get("LOCALAPPDATA")
    for d in (LOG_DIR, os.path.join(local, APP_NAME, "log") if local else None):
        if d and _writable_dir(d):
            LOG_DIR = d
            return



TEMP_NOTE = ""


def ensure_temp_dir():
    """Playwright/Camoufox tạo thư mục tạm mỗi lần mở trình duyệt. Dùng thư mục tạm riêng của app thay cho
    %TEMP% chung của Windows (có thể hỏng quyền / bị phần mềm diệt virus chặn → EPERM mkdtemp, trình duyệt không mở)."""
    import shutil
    import tempfile
    import time
    own = os.path.join(DATA_DIR, "tmp")
    try:
        os.makedirs(own, exist_ok=True)
        cutoff = time.time() - 86400
        for name in os.listdir(own):  # rác > 1 ngày của lần chạy trước (app bị tắt ngang); không đụng đồ đang dùng
            path = os.path.join(own, name)
            if os.path.getmtime(path) < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        # KHÔNG dùng tempfile.mkdtemp để thử: trên Windows, lỗi quyền khi tạo thư mục bị nó coi là "trùng tên"
        # và thử lại gần như vô hạn → treo app.
        probe = os.path.join(own, f"probe{os.getpid()}")
        os.makedirs(probe, exist_ok=True)
        os.rmdir(probe)
    except OSError as e:
        global TEMP_NOTE
        TEMP_NOTE = f"không dùng được {own}: {e}"
        return  # không dùng được thì giữ %TEMP% mặc định
    for k in ("TEMP", "TMP"):
        os.environ[k] = own
    tempfile.tempdir = own


DEFAULTS = {
    "CLOSE_TO_TRAY": True,  # bấm X: thu xuống khay hệ thống, tool vẫn chạy job

    "MIN_DELAY_BETWEEN_JOBS_RANGE": (40, 60),
    "STEP_DELAY_RANGE": (4.0, 8.0),
    "ELEMENT_TIMEOUT_SECONDS": 20,
    "PAGE_LOAD_TIMEOUT_SECONDS": 45,
    # Kiểm tra comment ngẫu nhiên: sau VERIFY_AFTER_MINUTES phút comment vào danh sách để acc khác bốc kiểm tra;
    # quá VERIFY_DEADLINE_MINUTES phút chưa ai bốc thì giao ngay. Bị ẩn khi HIDDEN_CONFIRMATIONS acc khác không thấy.
    "VERIFY_AFTER_MINUTES": 10,
    "VERIFY_DEADLINE_MINUTES": 120,
    "CHECKS_PER_HOUR_PER_ACC": 6,
    "HIDDEN_CONFIRMATIONS": 2,
    "AUTO_START_HEALTH_CHECK": True,
    "AUTO_CLOSE_BROWSER_ON_BLOCK": True,
    "BROWSER_IDLE_CLOSE_MINUTES": 0,  # đóng trình duyệt rảnh để tiết kiệm RAM; 0 = luôn mở

    "DUPLICATE_WINDOW_MINUTES": 60,
    "SHUTDOWN_TIMEOUT": 90,
    "MAX_RETRIES": 2,
    "RETRY_DELAY_SECONDS": 30,
    "COMMENT_QUEUE_MAX": 10,
    "BG_QUEUE_MAX": 5,

    "HEALTH_RETRY_MINUTES": 5,
    "LOGIN_WINDOW_TIMEOUT_MINUTES": 15,
    "BROWSE_WINDOW_TIMEOUT_MINUTES": 60,  # [Mở trình duyệt]: quá giờ tự đóng tab để job không chờ mãi

    "CROSS_CHECK_ENABLED": True,
    "CROSS_CHECK_INTERVAL_MINUTES": 1440,
# ── AUTO COMMENT ──────────────────────────────────────────────
    "AUTO_COMMENT_INTERVAL_RANGE": (400, 600),
    "AUTO_COMMENT_MAX_PER_ACCOUNT_PER_DAY": 50,
    "AUTO_COMMENT_MAX_PER_GROUP_PER_DAY": 5,
    "GROUP_SCAN_INTERVAL_MINUTES": 30,
    "GROUP_SCAN_MAX_SCROLLS": 5,
    "GROUP_SCAN_MAX_POSTS_PER_SCAN": 20,
    "GROUP_SCAN_STEP_PAUSE_SECONDS": 1.5,
    "SEEN_POSTS_RETENTION_DAYS": 60,
# ── NEWSFEED AUTO COMMENT ─────────────────────────────────
    "NEWSFEED_ENABLED": True,
    "NEWSFEED_SESSION_MINUTES_RANGE": (50, 70),      # 50:00.000 – 70:00.000
    "NEWSFEED_REST_MINUTES_RANGE": (15, 20),         # 15:00.000 – 20:00.000
    "NEWSFEED_PAUSE_BETWEEN_POSTS_RANGE": (2, 5),    # giây, pause nhỏ giữa các bài
    "NEWSFEED_MAX_AGE_HOURS": 6,                     # bỏ qua bài > 6h
    "NEWSFEED_MIN_LIKES": 50,                        # ngưỡng like tối thiểu (normal)
    "NEWSFEED_POTENTIAL_LIKES": 20,                  # potential: >= 20 like
    "NEWSFEED_POTENTIAL_WINDOW_MINUTES": 5,          # ... trong <= 5 phút
    "NEWSFEED_POTENTIAL_PRIORITY": 2_000_000.0,      # potential luôn > normal (normal = like×1.0, max like << 2M)
    "NEWSFEED_NORMAL_PRIORITY_SCALE": 1.0,
    "MANUAL_JOB_PRIORITY": 3_000_000.0,              # manual luôn > potential
    "DATA_RETENTION_HOURS": 24,      # xóa job đã xong, nhật ký, lịch sử kiểm tra, ảnh quá N giờ (dọn mỗi giờ)

    "AUTO_UPDATE": True,
    "UPDATE_CHECK_HOURS": 6,
    "UPDATE_REPO": "vuducmanhno100-cloud/fbtool",

    "HEALTH_CHECK_DEFAULT": {
        "enabled": True,
        "interval_minutes": 1440,
        "check_before_job_if_older_than_minutes": 1440,
        "steps": ["me"],
    },
    "RESTRICTION_PATTERNS": [
        "you're temporarily restricted", "you are temporarily restricted",
        "temporarily blocked", "your account has been restricted",
        "your account is restricted", "we limited", "we've limited",
        "you can't comment", "you can't post", "violated our community standards",
        "tạm thời bị hạn chế", "tạm thời bị chặn", "tài khoản của bạn bị hạn chế",
        "bạn không thể bình luận", "bạn không thể đăng", "vi phạm tiêu chuẩn cộng đồng",
    ],
    "GROUP_RESTRICTION_PATTERNS": [
        "you can't post in groups right now", "can't post or comment in groups",
        "bạn không thể đăng trong nhóm", "không thể đăng hoặc bình luận trong nhóm",
    ],
    "CONTENT_UNAVAILABLE_PATTERNS": [
        "this content isn't available", "content isn't available right now",
        "this page isn't available", "nội dung này hiện không khả dụng",
        "trang này không hiển thị", "nội dung không khả dụng",
    ],
    "JOIN_GROUP_PATTERNS": ["join group", "tham gia nhóm"],

    "ACCOUNTS": {"acc1": {}, "acc2": {}, "acc3": {}},
}

HEALTH_STEPS = ("me", "support", "groups_feed")

_lock = threading.RLock()
_cfg = copy.deepcopy(DEFAULTS)


def load():
    global _cfg
    cfg = copy.deepcopy(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                user = json.load(f)
            for k, v in user.items():
                if k not in DEFAULTS:
                    continue  # key cũ đã bỏ
                if k == "HEALTH_CHECK_DEFAULT" and isinstance(v, dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
        except Exception as e:
            print(f"config.json lỗi, dùng mặc định: {e}")
    with _lock:
        _cfg = cfg
    return cfg


def save():
    with _lock:
        data = {k: copy.deepcopy(v) for k, v in _cfg.items()
                if k == "ACCOUNTS" or v != DEFAULTS.get(k)}
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)


def get(key):
    with _lock:
        return copy.deepcopy(_cfg[key])


def accounts() -> list[str]:
    with _lock:
        return list(_cfg["ACCOUNTS"].keys())


def account_raw(acc: str) -> dict:
    with _lock:
        return copy.deepcopy(_cfg["ACCOUNTS"].get(acc, {}))


def health_config(acc: str) -> dict:
    with _lock:
        hc = copy.deepcopy(_cfg["HEALTH_CHECK_DEFAULT"])
        override = _cfg["ACCOUNTS"].get(acc, {})
        for k in hc:
            if k in override:
                hc[k] = copy.deepcopy(override[k])
    return hc


def update_account(acc: str, values: dict):
    with _lock:
        _cfg["ACCOUNTS"].setdefault(acc, {}).update(values)
        save()


def next_account_id() -> str:
    with _lock:
        n = 1
        while f"acc{n}" in _cfg["ACCOUNTS"]:
            n += 1
        return f"acc{n}"


def add_account(acc: str, profile_url: str = "", display_name: str = ""):
    if not ACCOUNT_ID_RE.match(acc):
        raise ValueError("account_id chỉ gồm chữ, số, _ và -, tối đa 32 ký tự")
    with _lock:
        if acc in _cfg["ACCOUNTS"]:
            raise ValueError(f"{acc} đã tồn tại")
        entry = {}
        if profile_url:
            entry["profile_url"] = profile_url
        if display_name:
            entry["display_name"] = display_name
        _cfg["ACCOUNTS"][acc] = entry
        save()


def remove_account(acc: str):
    with _lock:
        _cfg["ACCOUNTS"].pop(acc, None)
        save()
