"""Tự cập nhật từ GitHub Releases của UPDATE_REPO.

Release cần 2 asset: FBCommentTool-Setup.exe và FBCommentTool-Setup.exe.sha256 (make release tạo sẵn).
Thiếu .sha256 hoặc sai hash thì KHÔNG cập nhật. Có bản mới → tải bộ cài, app thoát,
bộ cài chạy im lặng đúng chế độ đã cài (cho user / mọi user) rồi mở lại app."""
import asyncio
import hashlib
import json
import os
import re
import subprocess
import urllib.request

from .. import __version__ as APP_VERSION
from .. import config, winutil
from . import events as ev

SETUP_ASSET = "FBCommentTool-Setup.exe"
SHA_ASSET = SETUP_ASSET + ".sha256"
_HEADERS = {"User-Agent": f"FBCommentTool/{APP_VERSION}", "Accept": "application/vnd.github+json"}


def parse_version(v: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", v or "")[:4]) or (0,)


def _open(url: str, timeout=20):
    return urllib.request.urlopen(urllib.request.Request(url, headers=_HEADERS), timeout=timeout)


def latest_release() -> dict | None:
    repo = config.get("UPDATE_REPO")
    if not repo:
        return None
    with _open(f"https://api.github.com/repos/{repo}/releases/latest") as r:
        data = json.load(r)
    assets = {a["name"]: a["browser_download_url"] for a in data.get("assets", [])}
    return {
        "version": data.get("tag_name", "").lstrip("vV"),
        "url": data.get("html_url"),
        "notes": (data.get("body") or "")[:1000],
        "setup_url": assets.get(SETUP_ASSET),
        "sha_url": assets.get(SHA_ASSET),
    }


def is_newer(info: dict | None) -> bool:
    return bool(info) and parse_version(info["version"]) > parse_version(APP_VERSION)


def download(info: dict) -> str:
    if not info.get("setup_url") or not info.get("sha_url"):
        raise RuntimeError(f"release {info['version']} thiếu {SETUP_ASSET} hoặc {SHA_ASSET}")
    with _open(info["sha_url"]) as r:
        expected = r.read().decode("utf-8", "ignore").split()[0].strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise RuntimeError("file .sha256 không hợp lệ")
    dst = os.path.join(config.UPDATE_DIR, SETUP_ASSET)
    h = hashlib.sha256()
    with _open(info["setup_url"], timeout=60) as r, open(dst + ".part", "wb") as f:
        while chunk := r.read(1 << 20):
            h.update(chunk)
            f.write(chunk)
    if h.hexdigest() != expected:
        os.remove(dst + ".part")
        raise RuntimeError("sai SHA-256, bỏ bản tải về")
    os.replace(dst + ".part", dst)
    return dst


def launch_installer(setup: str, mode: str):
    """Script nền: chờ app thoát hẳn (bộ cài từ chối chạy khi còn mutex của app) → chạy bộ cài im lặng."""
    pid = os.getpid()
    scope = "/ALLUSERS" if mode == "allusers" else "/CURRENTUSER"
    log = os.path.join(config.LOG_DIR, "update.log")
    script = f"""@echo off
chcp 65001 >nul
set N=0
:wait
set /a N+=1
if %N% GEQ 180 goto fail
timeout /t 1 /nobreak >nul
tasklist /FI "PID eq {pid}" /NH | find "{pid}" >nul && goto wait
"{setup}" /SILENT /SUPPRESSMSGBOXES /NORESTART {scope} /LOG="{log}"
exit /b %ERRORLEVEL%
:fail
echo app khong thoat sau 180 giay, huy cap nhat >> "{log}"
exit /b 1
"""
    bat = os.path.join(config.UPDATE_DIR, "apply_update.bat")
    with open(bat, "w", encoding="utf-8", newline="\r\n") as f:  # chcp 65001: đường dẫn có dấu vẫn đúng
        f.write(script)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(["cmd", "/c", bat], creationflags=flags, close_fds=True)


async def check(mgr) -> dict | None:
    """Kiểm tra bản mới, lưu vào mgr.update_info. Trả info nếu có bản mới hơn."""
    try:
        info = await asyncio.to_thread(latest_release)
    except Exception as e:
        ev.warn("system", f"không kiểm tra được bản cập nhật: {e}")
        return None
    mgr.update_info = info if is_newer(info) else None
    return mgr.update_info


async def apply(mgr, request_exit, info: dict) -> bool:
    mode = winutil.install_mode()
    if mode is None:
        ev.info("system", f"có bản mới {info['version']} — bản đang chạy không cài bằng bộ cài, "
                          f"tải thủ công tại {info['url']}")
        return False
    ev.info("system", f"đang tải bản mới {info['version']} (hiện tại {APP_VERSION})...")
    try:
        setup = await asyncio.to_thread(download, info)
        launch_installer(setup, mode)
    except Exception as e:
        ev.error("system", f"cập nhật lỗi: {e}")
        return False
    ev.info("system", f"đã tải xong {info['version']} — app sẽ tự thoát, cài bản mới rồi mở lại")
    request_exit()
    return True


async def check_and_apply(mgr, request_exit, startup=False, force=False) -> bool:
    """True nếu đã bắt đầu cập nhật (app sẽ thoát)."""
    if not config.FROZEN or not (force or config.get("AUTO_UPDATE")):
        return False
    info = await check(mgr)
    if not info:
        return False
    if not (startup or force) and mgr.is_busy():
        ev.info("system", f"có bản mới {info['version']} — sẽ cập nhật khi tool rảnh")
        return False
    return await apply(mgr, request_exit, info)


async def loop(mgr, request_exit):
    while not mgr.shutting_down:
        await asyncio.sleep(max(1, config.get("UPDATE_CHECK_HOURS")) * 3600)
        if await check_and_apply(mgr, request_exit):
            return

