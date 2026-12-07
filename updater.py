"""Tự cập nhật EXE từ GitHub Releases của UPDATE_REPO.

Release cần 2 asset: FBCommentTool.exe và FBCommentTool.exe.sha256 (build.bat tạo sẵn).
Thiếu file .sha256 hoặc sai hash thì KHÔNG cập nhật. Bản Camoufox đi kèm được
browser_manager.ensure_browser() kiểm tra / tải lại mỗi lần mở app."""
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request

import config
import event_logger as ev
from version import APP_VERSION

EXE_ASSET = "FBCommentTool.exe"
SHA_ASSET = EXE_ASSET + ".sha256"
_UA = {"User-Agent": f"FBCommentTool/{APP_VERSION}", "Accept": "application/vnd.github+json"}


def parse_version(v: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", v or "")[:4]) or (0,)


def _open(url: str, timeout=20):
    return urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=timeout)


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
        "exe_url": assets.get(EXE_ASSET),
        "sha_url": assets.get(SHA_ASSET),
    }


def is_newer(info: dict | None) -> bool:
    return bool(info) and parse_version(info["version"]) > parse_version(APP_VERSION)


def download(info: dict) -> str:
    if not info.get("exe_url") or not info.get("sha_url"):
        raise RuntimeError(f"release {info['version']} thiếu {EXE_ASSET} hoặc {SHA_ASSET}")
    with _open(info["sha_url"]) as r:
        expected = r.read().decode("utf-8", "ignore").split()[0].strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise RuntimeError("file .sha256 không hợp lệ")
    dst = os.path.join(config.UPDATE_DIR, "FBCommentTool.new.exe")
    h = hashlib.sha256()
    with _open(info["exe_url"], timeout=60) as r, open(dst + ".part", "wb") as f:
        while chunk := r.read(1 << 20):
            h.update(chunk)
            f.write(chunk)
    if h.hexdigest() != expected:
        os.remove(dst + ".part")
        raise RuntimeError("sai SHA-256, bỏ bản tải về")
    os.replace(dst + ".part", dst)
    return dst


def launch_swap(new_exe: str):
    """Chạy script nền: chờ app thoát hẳn → thay EXE → mở lại. Lỗi thì giữ bản cũ."""
    exe = sys.executable
    pids = {os.getpid(), os.getppid()}  # EXE --onefile có tiến trình cha (bootloader) giữ file
    log = os.path.join(config.LOG_DIR, "update.log")
    wait = "\r\n".join(
        f'tasklist /FI "PID eq {p}" /NH | find "{p}" >nul && goto wait' for p in pids)
    script = f"""@echo off
chcp 65001 >nul
setlocal
set N=0
:wait
set /a N+=1
if %N% GEQ 180 goto fail
timeout /t 1 /nobreak >nul
{wait}
move /y "{exe}" "{exe}.old" >nul || goto fail
move /y "{new_exe}" "{exe}" >nul || (move /y "{exe}.old" "{exe}" >nul & goto fail)
del "{exe}.old" >nul 2>&1
echo %date% %time% updated OK >> "{log}"
start "" "{exe}"
exit /b 0
:fail
echo %date% %time% update FAILED, giu ban cu >> "{log}"
start "" "{exe}"
exit /b 1
"""
    bat = os.path.join(config.UPDATE_DIR, "apply_update.bat")
    # chcp 65001 + UTF-8: đường dẫn có dấu (vd C:\Users\Mạnh) vẫn đúng
    with open(bat, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(script.replace("\r\n", "\n"))
    # EXE mới phải tự giải nén lại, không dùng lại thư mục tạm của tiến trình này
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(["cmd", "/c", bat], env=env, creationflags=flags, close_fds=True)


async def check_and_apply(mgr, request_exit, startup=False, force=False) -> bool:
    """True nếu đã bắt đầu cập nhật (app sẽ tự thoát và mở lại)."""
    if not config.FROZEN:
        return False
    if not (force or config.get("AUTO_UPDATE")):
        return False
    try:
        info = await asyncio.to_thread(latest_release)
    except Exception as e:
        ev.warn("system", f"không kiểm tra được bản cập nhật: {e}")
        return False
    if not is_newer(info):
        mgr.update_info = None
        return False
    mgr.update_info = info
    if not (startup or force) and mgr.is_busy():
        ev.info("system", f"có bản mới {info['version']} — sẽ cập nhật khi tool rảnh")
        return False
    ev.info("system", f"đang tải bản mới {info['version']} (hiện tại {APP_VERSION})...")
    try:
        path = await asyncio.to_thread(download, info)
        launch_swap(path)
    except Exception as e:
        ev.error("system", f"cập nhật lỗi: {e}")
        return False
    ev.info("system", f"đã tải xong {info['version']} — tool sẽ tự khởi động lại")
    request_exit()
    return True


async def loop(mgr, request_exit):
    while not mgr.shutting_down:
        await asyncio.sleep(max(1, config.get("UPDATE_CHECK_HOURS")) * 3600)
        if await check_and_apply(mgr, request_exit):
            return
