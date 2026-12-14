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
LOG_DIR = os.path.join(DATA_DIR, "logs")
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


def ensure_dirs():
    for d in (DATA_DIR, PROFILES_DIR, SCREENSHOTS_DIR, LOG_DIR, UPDATE_DIR):
        os.makedirs(d, exist_ok=True)


DEFAULTS = {
    "CLOSE_TO_TRAY": True,  # bấm X: thu xuống khay hệ thống, tool vẫn chạy job

    "MIN_DELAY_BETWEEN_JOBS": 60,
    "STEP_DELAY_SECONDS": 5,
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
    "BROWSER_IDLE_CLOSE_MINUTES": 3,  # đóng trình duyệt rảnh để tiết kiệm RAM; 0 = luôn mở

    "DUPLICATE_WINDOW_MINUTES": 60,
    "SHUTDOWN_TIMEOUT": 90,
    "MAX_RETRIES": 2,
    "RETRY_DELAY_SECONDS": 30,
    "COMMENT_QUEUE_MAX": 10,
    "BG_QUEUE_MAX": 5,

    "HEALTH_RETRY_MINUTES": 5,
    "LOGIN_WINDOW_TIMEOUT_MINUTES": 15,

    "CROSS_CHECK_ENABLED": True,
    "CROSS_CHECK_INTERVAL_MINUTES": 1440,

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
        # ── AUTO COMMENT (mới) ─────────────────────────────────────
    # Cách nhau cố định giữa các comment của cùng acc (cả manual lẫn auto).
    # Scan ra N bài khớp → lịch: now+10p, +20p, +30p…
    "AUTO_COMMENT_INTERVAL_SECONDS": 600,          # 10 phút

    # Rate limit AUTO: 50 comment/acc/ngày (tất cả nguồn auto).
    # Manual (user bấm Gửi) bypass — không tính vào limit này.
    "AUTO_COMMENT_MAX_PER_ACCOUNT_PER_DAY": 50,

    # Rate limit GROUP (tuỳ chọn — nếu > 0 thì áp dụng thêm cho mỗi group_url)
    "AUTO_COMMENT_MAX_PER_GROUP_PER_DAY": 5,

    # Scan group
    "GROUP_SCAN_INTERVAL_MINUTES": 30,      # vào group mỗi 30 phút
    "GROUP_SCAN_MAX_SCROLLS": 5,            # scroll mỗi scan
    "GROUP_SCAN_MAX_POSTS_PER_SCAN": 20,    # extract tối đa
    "GROUP_SCAN_STEP_PAUSE_SECONDS": 1.5,   # pause giữa scroll (min)

    # Cleanup
    "SEEN_POSTS_RETENTION_DAYS": 60,
    # ────────────────────────────────────────────────────────────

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
