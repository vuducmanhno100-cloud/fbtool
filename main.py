"""FB Comment Tool — FastAPI + dashboard + tray + tự cập nhật."""
import asyncio
import os
import shutil
import signal
import socket
import sys
import tempfile
import threading
import webbrowser
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from urllib.parse import urlparse

# EXE không console: stdout/stderr = None, vài thư viện ghi ra sẽ crash
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import config

config.ensure_dirs()
config.load()

import database as db
import event_logger as ev
import login_window
import updater
from browser_manager import BrowserManager, ProfileMissing, ensure_browser
from version import APP_VERSION
from worker import Manager

browser = BrowserManager()
mgr = Manager(browser)
server: uvicorn.Server | None = None
startup_state = {"phase": "starting", "error": None}


async def startup_sequence():
    """Chạy nền sau khi dashboard đã mở: cập nhật → đảm bảo Camoufox → mở browser."""
    if await updater.check_and_apply(mgr, request_exit, startup=True):
        startup_state["phase"] = "updating"
        return
    startup_state["phase"] = "browser"
    while not mgr.shutting_down:
        try:
            path, fetched = await asyncio.to_thread(ensure_browser)
            startup_state["error"] = None
            ev.info("system", ("đã tải Camoufox mới: " if fetched else "Camoufox: ") + path)
            break
        except Exception as e:
            startup_state["error"] = f"không tải được Camoufox: {e}"
            ev.error("system", f"{startup_state['error']} — thử lại sau 60 giây")
            await asyncio.sleep(60)
    if mgr.shutting_down:
        return
    browser.ready = True
    await mgr.start()
    startup_state["phase"] = "ready"
    mgr.spawn(updater.loop(mgr, request_exit))


@asynccontextmanager
async def lifespan(_app):
    db.init()
    mgr.prepare()
    ev.info("system", f"FB Comment Tool {APP_VERSION} — dashboard http://{dash_host()}:{config.get('PORT')}")
    mgr.spawn(startup_sequence())
    yield
    await mgr.shutdown()
    db.close()


app = FastAPI(title="FB Comment Tool", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def dash_host():
    h = config.get("HOST")
    return "127.0.0.1" if h in ("0.0.0.0", "") else h


@app.middleware("http")
async def guard(request: Request, call_next):
    """Chặn trang web lạ gọi API (CSRF / DNS rebinding).
    Request thay đổi dữ liệu phải có header X-FBTool (trình duyệt không cho site khác tự gắn)."""
    host_hdr = request.headers.get("host", "")
    if config.get("HOST") in ("127.0.0.1", "localhost"):
        if urlparse(f"//{host_hdr}").hostname not in ("127.0.0.1", "localhost"):
            return JSONResponse({"message": "host không hợp lệ"}, status_code=403)
    if request.method not in ("GET", "HEAD"):
        origin = request.headers.get("origin")
        if request.headers.get("x-fbtool") != "1" or (origin and urlparse(origin).netloc != host_hdr):
            return JSONResponse({"message": "request bị chặn"}, status_code=403)
    return await call_next(request)


@app.exception_handler(HTTPException)
async def http_exc(_req, exc: HTTPException):
    body = exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}
    return JSONResponse(body, status_code=exc.status_code)


def check_running():
    if mgr.shutting_down:
        raise HTTPException(503, "Tool đang tắt")


def check_ready():
    check_running()
    if not mgr.ready.is_set():
        raise HTTPException(409, startup_state["error"] or "Tool đang khởi động, chờ chút")


def require_acc(acc):
    if acc not in config.accounts():
        raise HTTPException(404, f"không có account {acc}")


def require_login_closed(acc):
    if login_window.is_open(acc):
        raise HTTPException(409, "cửa sổ đăng nhập của acc này đang mở — đóng tab đó trước")


def is_fb_url(url: str) -> bool:
    u = urlparse(url)
    host = (u.hostname or "").lower()
    return u.scheme in ("http", "https") and (host == "facebook.com" or host.endswith(".facebook.com"))


# ---------------------------------------------------------------- jobs
class JobIn(BaseModel):
    account: str
    post_url: str = Field(max_length=2000)
    comment_text: str = Field(max_length=8000)
    force: bool = False


@app.post("/api/jobs")
async def create_job(j: JobIn):
    check_running()
    require_acc(j.account)
    url, text = j.post_url.strip(), j.comment_text.strip()
    if not is_fb_url(url):
        raise HTTPException(400, "post_url phải là link facebook.com")
    if not text:
        raise HTTPException(400, "comment trống")
    st = db.get_acc(j.account)
    if mgr.is_blocked(j.account):
        raise HTTPException(409, {"code": "account_blocked",
                                  "message": f"{j.account} đang {st['status']}" + (" (đã tắt)" if st["disabled"] else "")})
    if not j.force:
        dup = db.find_duplicate(j.account, url, config.get("DUPLICATE_WINDOW_MINUTES"))
        if dup:
            raise HTTPException(409, {"code": "duplicate", "job_id": dup["id"], "status": dup["status"],
                                      "message": f"{j.account} đã/đang comment bài này (job #{dup['id']}, {dup['status']})"})
    if db.count_queued(j.account) >= config.get("COMMENT_QUEUE_MAX"):
        raise HTTPException(429, f"{j.account} đang có {config.get('COMMENT_QUEUE_MAX')} job chờ, vui lòng đợi")
    job_id = db.create_job(j.account, url, text)
    ev.info("job", "tạo job" + (" (force)" if j.force else ""), account=j.account, job_id=job_id)
    mgr.refill(j.account)
    return {"id": job_id, "status": "queued"}


@app.get("/api/jobs")
async def list_jobs(limit: int = Query(100, ge=1, le=500), account: str | None = None, status: str | None = None):
    return db.list_jobs(limit, account, status)


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: int):
    j = db.get_job(job_id)
    if not j:
        raise HTTPException(404, "không có job")
    return j


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: int):
    if not db.cancel_job(job_id, "user_cancelled"):
        raise HTTPException(409, "chỉ hủy được job đang queued")
    ev.info("job", "user hủy job", job_id=job_id, account=db.get_job(job_id)["account"])
    return {"ok": True}


@app.post("/api/jobs/{job_id}/mark-done")
async def mark_done(job_id: int):
    j = db.get_job(job_id)
    if not j or j["status"] != "uncertain":
        raise HTTPException(409, "chỉ áp dụng cho job uncertain")
    db.update_job(job_id, status="done", error="user xác nhận đã đăng", visibility="unverified")
    ev.info("job", "user đánh dấu đã đăng", account=j["account"], job_id=job_id)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/resend")
async def resend(job_id: int, confirm: bool = False):
    j = db.get_job(job_id)
    if not j or j["status"] not in ("failed", "uncertain", "cancelled"):
        raise HTTPException(409, "chỉ gửi lại job failed/uncertain/cancelled")
    if j["status"] == "uncertain" and not confirm:
        raise HTTPException(409, {"code": "need_confirm", "message": "Có thể bị trùng — xác nhận để gửi lại"})
    return await create_job(JobIn(account=j["account"], post_url=j["post_url"],
                                  comment_text=j["comment_text"], force=True))


# ---------------------------------------------------------------- accounts
def acc_view(acc):
    st = db.get_acc(acc)
    rt = mgr.rt.get(acc)
    st.update(
        health_config=config.health_config(acc),
        profile_url=config.account_raw(acc).get("profile_url", ""),
        browser_running=browser.is_running(acc),
        login_window_open=login_window.is_open(acc),
        blocked=mgr.is_blocked(acc),
        need_fix=st["status"] in config.NEED_FIX_STATUSES,
        queued=db.count_queued(acc),
        bg_pending=rt.bg_queue.qsize() if rt else 0,
        busy=bool(rt and rt.page_lock.locked()),
    )
    return st


@app.get("/api/accounts/status")
async def accounts_status():
    return [acc_view(a) for a in config.accounts()]


@app.post("/api/accounts/{acc}/check")
async def check_now(acc: str):
    check_ready()
    require_acc(acc)
    if db.get_acc(acc)["disabled"]:
        raise HTTPException(409, "acc đang tắt — dùng [Bật lại] hoặc [Fix]")
    mgr.push_health(acc, "on_demand")
    return {"ok": True}


@app.post("/api/accounts/{acc}/fix")
async def fix(acc: str):
    check_ready()
    require_acc(acc)
    require_login_closed(acc)
    mgr.spawn(login_window.run_fix(mgr, acc))
    return {"ok": True}


@app.post("/api/accounts/{acc}/enable")
async def enable(acc: str):
    check_ready()
    require_acc(acc)
    require_login_closed(acc)
    if db.get_acc(acc)["status"] in config.NEED_FIX_STATUSES:
        raise HTTPException(409, "acc cần [Fix] (đăng nhập/xác minh tay)")
    try:
        await mgr.enable_account(acc)
    except ProfileMissing as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.get("/api/accounts/{acc}/health-history")
async def health_history(acc: str, limit: int = Query(50, ge=1, le=500)):
    return db.health_history(acc, limit)


@app.get("/api/accounts/{acc}/cross-history")
async def cross_history(acc: str, limit: int = Query(30, ge=1, le=200)):
    return db.cross_history(acc, limit)


class HealthCfg(BaseModel):
    enabled: bool | None = None
    interval_minutes: int | None = Field(None, ge=30)
    check_before_job_if_older_than_minutes: int | None = Field(None, ge=0)
    steps: list[str] | None = None
    profile_url: str | None = None


@app.put("/api/accounts/{acc}/health-config")
async def put_health_config(acc: str, cfg: HealthCfg):
    require_acc(acc)
    vals = {k: v for k, v in cfg.model_dump().items() if v is not None}
    if "steps" in vals:
        vals["steps"] = [s for s in vals["steps"] if s in config.HEALTH_STEPS] or ["me"]
    if "profile_url" in vals:
        vals["profile_url"] = vals["profile_url"].strip()
        if vals["profile_url"] and not is_fb_url(vals["profile_url"]):
            raise HTTPException(400, "profile_url phải là link facebook.com")

    old = config.health_config(acc)
    config.update_account(acc, vals)
    hc = config.health_config(acc)
    if hc["interval_minutes"] != old["interval_minutes"] or (hc["enabled"] and not db.get_acc(acc)["next_check_at"]):
        db.update_acc(acc, next_check_at=db.ts(datetime.now() + timedelta(minutes=hc["interval_minutes"])))
    ev.info("account", f"cập nhật cấu hình: {vals}", account=acc)
    return acc_view(acc)


class AccIn(BaseModel):
    account: str
    profile_url: str = ""


@app.post("/api/accounts")
async def add_account(a: AccIn):
    check_running()
    acc, url = a.account.strip(), a.profile_url.strip()
    if url and not is_fb_url(url):
        raise HTTPException(400, "profile_url phải là link facebook.com")
    try:
        config.add_account(acc, url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    await mgr.add_account(acc)
    ev.info("account", "thêm acc — bấm [Fix] để đăng nhập", account=acc)
    return acc_view(acc)


@app.delete("/api/accounts/{acc}")
async def delete_account(acc: str, confirm: bool = False, keep_profile: bool = True):
    require_acc(acc)
    require_login_closed(acc)
    if not confirm:
        raise HTTPException(400, "cần confirm=true")
    db.cancel_queued_for_account(acc, "account_removed")
    await mgr.remove_account(acc)
    config.remove_account(acc)
    db.delete_account_rows(acc)
    if not keep_profile:
        shutil.rmtree(browser.profile_dir(acc), ignore_errors=True)
    ev.warn("account", f"đã xóa acc khỏi tool (giữ profile: {keep_profile})", account=acc)
    return {"ok": True}


# ---------------------------------------------------------------- events / system
@app.get("/api/events")
async def events(since: int = Query(0, ge=0), wait: int = Query(25, ge=0, le=30)):
    if since == 0:
        return db.recent_events(200)
    for _ in range(wait * 2):
        rows = db.events_since(since)
        if rows or mgr.shutting_down:
            return rows
        await asyncio.sleep(0.5)
    return []


def component_versions() -> dict:
    from importlib.metadata import PackageNotFoundError, version
    out = {"app": APP_VERSION}
    for pkg in ("camoufox", "playwright", "fastapi", "uvicorn"):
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


@app.get("/api/system")
async def system():
    return {
        "data_dir": config.DATA_DIR,
        "shutting_down": mgr.shutting_down,
        "phase": startup_state["phase"],
        "startup_error": startup_state["error"],
        "frozen": config.FROZEN,
        "versions": await asyncio.to_thread(component_versions),
        "update": mgr.update_info,
        "shutdown_timeout": config.get("SHUTDOWN_TIMEOUT"),
    }


@app.post("/api/system/update")
async def update_now():
    check_running()
    if not config.FROZEN:
        raise HTTPException(409, "bản dev: cập nhật bằng git pull rồi chạy lại run_dev.bat")
    if not await updater.check_and_apply(mgr, request_exit, force=True):
        raise HTTPException(409, "không có bản mới hoặc cập nhật lỗi — xem event log")
    return {"ok": True}


@app.post("/api/system/open-data-dir")
async def open_data_dir():
    open_folder(config.DATA_DIR)
    return {"ok": True}


def desktop_dir() -> str:
    if sys.platform == "win32":
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and buf.value:  # CSIDL_DESKTOPDIRECTORY
            return buf.value
    path = os.path.join(os.path.expanduser("~"), "Desktop")
    os.makedirs(path, exist_ok=True)
    return path


EXPORT_SKIP_DIRS = {"update"}
EXPORT_SKIP_FILES = {os.path.basename(config.DB_PATH) + s for s in ("", "-wal", "-shm")} | {"app.lock"}


@app.post("/api/system/export")
async def export_data():
    out = os.path.join(desktop_dir(), f"FBCommentTool_backup_{datetime.now():%Y%m%d_%H%M%S}.zip")
    held, busy, closed = [], [], []

    # Firefox khóa file profile khi đang chạy → tạm đóng browser của acc đang rảnh
    for acc, rt in list(mgr.rt.items()):
        try:
            await asyncio.wait_for(rt.page_lock.acquire(), timeout=1.0)
            held.append(acc)
        except asyncio.TimeoutError:
            busy.append(acc)
    for acc in held:
        if browser.is_running(acc):
            await browser.stop_account(acc)
            closed.append(acc)

    try:
        def do_zip():
            skipped = 0
            with tempfile.TemporaryDirectory() as tmp:
                snap = os.path.join(tmp, os.path.basename(config.DB_PATH))
                db.backup_to(snap)
                with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                    z.write(snap, os.path.basename(config.DB_PATH))
                    for root, dirs, files in os.walk(config.DATA_DIR):
                        if root == config.DATA_DIR:
                            dirs[:] = [d for d in dirs if d not in EXPORT_SKIP_DIRS]
                        for f in files:
                            if root == config.DATA_DIR and f in EXPORT_SKIP_FILES:
                                continue
                            p = os.path.join(root, f)
                            try:
                                z.write(p, os.path.relpath(p, config.DATA_DIR))
                            except OSError:
                                skipped += 1
            return skipped
        skipped = await asyncio.to_thread(do_zip)
    finally:
        for acc in closed:
            if acc in mgr.rt and not db.get_acc(acc)["disabled"]:
                try:
                    await browser.start_account(acc)
                except Exception as e:
                    ev.warn("system", f"không mở lại được browser sau export: {e}", account=acc)
        for acc in held:
            rt = mgr.rt.get(acc)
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
    return {"path": out, "skipped": skipped, "browser_closed": len(closed), "busy_skipped": busy}


@app.post("/api/system/quit")
async def quit_app():
    request_exit()
    return {"ok": True}


app.mount("/screenshots", StaticFiles(directory=config.SCREENSHOTS_DIR), name="screenshots")


@app.get("/")
async def index():
    return FileResponse(config.resource_path(os.path.join("static", "index.html")))


# ---------------------------------------------------------------- process
def open_folder(path):
    if sys.platform == "win32":
        os.startfile(path)  # noqa
    else:
        import subprocess
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])


def request_exit():
    if server:
        server.should_exit = True


def acquire_single_instance():
    """Khóa file thay cho kiểm tra port: uvicorn chỉ mở port sau lifespan nên kiểm tra port
    không chặn được lần bấm đúp thứ 2 khi app đang khởi động."""
    f = open(config.LOCK_PATH, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def port_in_use(host, port) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return False
        except OSError:
            return True


def selftest() -> int:
    """`FBCommentTool.exe --selftest` (build.bat gọi): kiểm tra seed DB + mở Camoufox headless."""
    import traceback
    from camoufox.async_api import AsyncCamoufox

    out = os.path.join(config.LOG_DIR, "selftest.txt")
    try:
        seed = config.resource_path("seed.db")
        if config.FROZEN and not os.path.exists(seed):
            raise RuntimeError("thiếu seed.db trong EXE")
        path, _ = ensure_browser()

        async def run():
            async with AsyncCamoufox(headless=True, humanize=False) as b:
                page = await b.new_page()
                await page.goto("about:blank")
                return await page.evaluate("() => navigator.userAgent")

        ua = asyncio.run(run())
        msg, code = f"OK {APP_VERSION}\nUA: {ua}\nCamoufox: {path}", 0
    except Exception:
        msg, code = "FAIL:\n" + traceback.format_exc(), 1
    with open(out, "w", encoding="utf-8") as f:
        f.write(msg + "\n")
    return code


def main():
    global server
    ev.setup_logging()
    if "--selftest" in sys.argv:
        sys.exit(selftest())

    host, port = config.get("HOST"), config.get("PORT")
    url = f"http://{dash_host()}:{port}"
    lock = acquire_single_instance()
    if lock is None:  # đã có một bản đang chạy
        webbrowser.open(url)
        return
    if port_in_use(host, port):
        ev.log.error(f"port {port} đang bị chương trình khác dùng — đổi PORT trong {config.CONFIG_PATH}")
        return

    if sys.platform == "win32" and hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda *_: request_exit())

    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning",
                                           timeout_graceful_shutdown=5, log_config=None))
    tray = None
    try:
        import tray
        tray.start(url, open_folder_cb=lambda: open_folder(config.DATA_DIR), quit_cb=request_exit)
    except Exception as e:
        ev.log.warning(f"không khởi động được tray: {e}")
    if config.get("OPEN_DASHBOARD_ON_START"):
        threading.Timer(2.0, lambda: webbrowser.open(url)).start()

    try:
        server.run()
    finally:
        if tray:
            tray.stop()
        lock.close()


if __name__ == "__main__":
    main()
