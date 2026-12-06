"""FB Comment Tool v2 — FastAPI entry, dashboard, tray, graceful shutdown."""
import asyncio
import os
import shutil
import signal
import socket
import sys
import threading
import webbrowser
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import config
config.ensure_dirs()
config.load()

import database as db
import event_logger as ev
import login_window
from browser_manager import BrowserManager, ProfileMissing
from worker import Manager

browser = BrowserManager()
mgr = Manager(browser)
server: uvicorn.Server | None = None


@asynccontextmanager
async def lifespan(app):
    db.init()
    await browser.start()
    await mgr.start()
    ev.info("system", f"Tool đã khởi động — dashboard http://{dash_host()}:{config.get('PORT')}")
    yield
    await mgr.shutdown()
    db.close()


app = FastAPI(title="FB Comment Tool", lifespan=lifespan)


def dash_host():
    h = config.get("HOST")
    return "127.0.0.1" if h in ("0.0.0.0", "") else h


def check_running():
    if mgr.shutting_down:
        raise HTTPException(503, "Tool đang tắt")


def require_acc(acc):
    if acc not in config.accounts():
        raise HTTPException(404, f"không có account {acc}")


# ================================================================ jobs
class JobIn(BaseModel):
    account: str
    post_url: str
    comment_text: str
    force: bool = False


@app.post("/api/jobs")
async def create_job(j: JobIn):
    check_running()
    require_acc(j.account)
    url = j.post_url.strip()
    text = j.comment_text.strip()
    if not url.startswith("http") or "facebook.com" not in url:
        raise HTTPException(400, "post_url phải là link facebook.com")
    if not text:
        raise HTTPException(400, "comment trống")
    st = db.get_acc(j.account)
    if st["disabled"] or st["status"] in config.get("BLOCK_JOB_STATUSES"):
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
async def list_jobs(limit: int = 100, account: str | None = None, status: str | None = None):
    return db.list_jobs(min(limit, 500), account, status)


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
    check_running()
    j = db.get_job(job_id)
    if not j or j["status"] not in ("failed", "uncertain", "cancelled"):
        raise HTTPException(409, "chỉ gửi lại job failed/uncertain/cancelled")
    if j["status"] == "uncertain" and not confirm:
        raise HTTPException(409, {"code": "need_confirm", "message": "Có thể bị trùng — xác nhận để gửi lại"})
    return await create_job(JobIn(account=j["account"], post_url=j["post_url"],
                                  comment_text=j["comment_text"], force=True))


# ================================================================ accounts
def acc_view(acc):
    st = db.get_acc(acc)
    rt = mgr.rt.get(acc)
    st.update(
        health_config=config.health_config(acc),
        profile_url=config.account_raw(acc).get("profile_url", ""),
        browser_running=browser.is_running(acc),
        login_window_open=login_window.is_open(acc),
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
    check_running()
    require_acc(acc)
    st = db.get_acc(acc)
    if st["disabled"]:
        raise HTTPException(409, "acc đang tắt — dùng [Bật lại] hoặc [Fix]")
    mgr.push_health(acc, "on_demand")
    return {"ok": True}


@app.post("/api/accounts/{acc}/fix")
async def fix(acc: str):
    check_running()
    require_acc(acc)
    if login_window.is_open(acc):
        raise HTTPException(409, "cửa sổ đăng nhập đang mở")
    asyncio.create_task(login_window.run_fix(mgr, acc))
    return {"ok": True}


@app.post("/api/accounts/{acc}/enable")
async def enable(acc: str):
    check_running()
    require_acc(acc)
    st = db.get_acc(acc)
    if st["status"] in ("checkpoint", "logged_out", "no_profile"):
        raise HTTPException(409, "acc cần [Fix] (đăng nhập/xác minh tay)")
    try:
        await mgr.enable_account(acc)
    except ProfileMissing as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.get("/api/accounts/{acc}/health-history")
async def health_history(acc: str, limit: int = 50):
    return db.health_history(acc, min(limit, 500))


@app.get("/api/accounts/{acc}/cross-history")
async def cross_history(acc: str, limit: int = 30):
    return db.cross_history(acc, min(limit, 200))


class HealthCfg(BaseModel):
    enabled: bool | None = None
    interval_minutes: int | None = None
    check_before_job_if_older_than_minutes: int | None = None
    steps: list[str] | None = None
    profile_url: str | None = None


@app.put("/api/accounts/{acc}/health-config")
async def put_health_config(acc: str, cfg: HealthCfg):
    require_acc(acc)
    vals = {k: v for k, v in cfg.model_dump().items() if v is not None}
    if "steps" in vals:
        vals["steps"] = [s for s in vals["steps"] if s in ("me", "support", "groups_feed")] or ["me"]
    if "interval_minutes" in vals and vals["interval_minutes"] < 30:
        raise HTTPException(400, "interval tối thiểu 30 phút")

    # Bug fix: chỉ dời lịch khi giá trị interval THỰC SỰ thay đổi.
    # Dashboard luôn gửi interval_minutes mỗi lần bấm Lưu → trước đây sửa mỗi
    # profile_url cũng làm next_check_at bị dời thành now + interval.
    old_interval = config.health_config(acc).get("interval_minutes")
    interval_changed = "interval_minutes" in vals and vals["interval_minutes"] != old_interval

    config.update_account(acc, vals)

    if interval_changed:
        new_next = datetime.now() + timedelta(minutes=vals["interval_minutes"])
        db.update_acc(acc, next_check_at=db.ts(new_next))

    # Bật lại health check mà chưa có lịch → đặt lịch luôn
    if vals.get("enabled") is True:
        st = db.get_acc(acc)
        if not st["next_check_at"]:
            hc = config.health_config(acc)
            new_next = datetime.now() + timedelta(minutes=hc["interval_minutes"])
            db.update_acc(acc, next_check_at=db.ts(new_next))

    ev.info("account", f"cập nhật cấu hình: {vals}", account=acc)
    return acc_view(acc)


class AccIn(BaseModel):
    account: str
    profile_url: str = ""


@app.post("/api/accounts")
async def add_account(a: AccIn):
    check_running()
    try:
        config.add_account(a.account.strip(), a.profile_url.strip())
    except ValueError as e:
        raise HTTPException(400, str(e))
    await mgr.add_account_runtime(a.account.strip(), start_browser=False)
    ev.info("account", "thêm acc — bấm [Fix] để đăng nhập", account=a.account)
    return acc_view(a.account.strip())


@app.delete("/api/accounts/{acc}")
async def delete_account(acc: str, confirm: bool = False, keep_profile: bool = True):
    require_acc(acc)
    if not confirm:
        raise HTTPException(400, "cần confirm=true")
    db.cancel_queued_for_account(acc, "account_removed")
    await mgr.remove_account_runtime(acc)
    config.remove_account(acc)
    db.delete_account_rows(acc)
    if not keep_profile:
        shutil.rmtree(browser.profile_dir(acc), ignore_errors=True)
    ev.warn("account", f"đã xóa acc khỏi tool (giữ profile: {keep_profile})", account=acc)
    return {"ok": True}


# ================================================================ events (long-poll)
@app.get("/api/events")
async def events(since: int = 0, wait: int = Query(25, le=30)):
    if since <= 0:
        return db.recent_events(200)
    for _ in range(wait * 2):
        rows = db.events_since(since)
        if rows or mgr.shutting_down:
            return rows
        await asyncio.sleep(0.5)
    return []


# ================================================================ system
@app.get("/api/system")
async def system():
    return {"data_dir": config.DATA_DIR, "shutting_down": mgr.shutting_down,
            "config": {k: config.get(k) for k in ("MIN_DELAY_BETWEEN_JOBS", "STEP_DELAY_SECONDS",
                                                  "RECHECK_VISIBILITY_MINUTES", "DUPLICATE_WINDOW_MINUTES",
                                                  "COMMENT_QUEUE_MAX")}}


@app.post("/api/system/open-data-dir")
async def open_data_dir():
    open_folder(config.DATA_DIR)
    return {"ok": True}


@app.post("/api/system/export")
async def export_data():
    """Zip toàn bộ AppData\\FBCommentTool ra Desktop.

    Giữ page_lock của từng acc trong suốt lúc nén để worker không mở lại browser
    (Windows giữ lock file session/cookie khi browser mở → backup thiếu dữ liệu).
    Acc đang bận (không acquire được lock trong 1s) bị bỏ qua + cảnh báo trên dashboard.
    Sau khi nén, mở lại browser các acc đã tạm đóng rồi release lock.
    """
    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    os.makedirs(desktop, exist_ok=True)
    out = os.path.join(desktop, f"FBCommentTool_backup_{datetime.now():%Y%m%d_%H%M%S}.zip")

    running = [acc for acc in config.accounts() if browser.is_running(acc)]

    held_locks: list[str] = []
    busy_skipped: list[str] = []
    closed: list[str] = []
    skipped = 0

    # Acquire lock từng acc (timeout ngắn). Giữ lock đến hết hàm.
    for acc in running:
        rt = mgr.rt.get(acc)
        if not rt:
            continue
        try:
            await asyncio.wait_for(rt.page_lock.acquire(), timeout=1.0)
            held_locks.append(acc)
        except asyncio.TimeoutError:
            busy_skipped.append(acc)

    # Đóng browser các acc đã acquire lock
    for acc in list(held_locks):
        try:
            await browser.stop_account(acc)
            closed.append(acc)
        except Exception as e:
            ev.warn("system", f"không đóng được browser {acc} để export: {e}", account=acc)
            # Đóng fail → release lock ngay, không giữ
            try:
                mgr.rt[acc].page_lock.release()
            except Exception:
                pass
            held_locks.remove(acc)

    try:
        def do_zip():
            n = 0
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                for root, _dirs, files in os.walk(config.DATA_DIR):
                    for f in files:
                        p = os.path.join(root, f)
                        try:
                            z.write(p, os.path.relpath(p, config.DATA_DIR))
                        except (PermissionError, OSError):
                            n += 1
            return n
        skipped = await asyncio.to_thread(do_zip)
    finally:
        # Mở lại browser (nếu acc không bị disable) rồi release lock
        for acc in held_locks:
            try:
                st = db.get_acc(acc)
                if not st["disabled"] and browser.profile_exists(acc):
                    await browser.start_account(acc)
            except Exception as e:
                ev.warn("system", f"không mở lại được browser {acc} sau export: {e}", account=acc)
            finally:
                try:
                    mgr.rt[acc].page_lock.release()
                except Exception:
                    pass

    msg = f"Export data → {out}"
    if closed:
        msg += f" (tạm đóng {len(closed)} browser)"
    if busy_skipped:
        msg += f" — BỎ QUA {len(busy_skipped)} acc đang bận ({', '.join(busy_skipped)}): session của các acc này có thể không đầy đủ"
    if skipped:
        msg += f" — bỏ qua {skipped} file bị khóa"
    ev.info("system", msg)
    return {"path": out, "skipped": skipped, "browser_closed": len(closed), "busy_skipped": busy_skipped}


@app.post("/api/system/quit")
async def quit_app():
    request_exit()
    return {"ok": True}


app.mount("/screenshots", StaticFiles(directory=config.SCREENSHOTS_DIR), name="screenshots")


@app.get("/")
async def index():
    return FileResponse(config.resource_path(os.path.join("static", "index.html")))


@app.exception_handler(HTTPException)
async def http_exc(_req, exc: HTTPException):
    d = exc.detail
    body = d if isinstance(d, dict) else {"message": d}
    return JSONResponse(body, status_code=exc.status_code)


# ================================================================ process helpers
def open_folder(path):
    if sys.platform == "win32":
        os.startfile(path)  # noqa
    elif sys.platform == "darwin":
        os.system(f'open "{path}"')
    else:
        os.system(f'xdg-open "{path}" >/dev/null 2>&1 &')


def request_exit():
    if server:
        server.should_exit = True


def port_in_use(host, port) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return False
        except OSError:
            return True


def selftest() -> int:
    """`FBCommentTool.exe --selftest`: kiểm tra EXE mở được Camoufox bundle rồi thoát.
    Kết quả ghi vào logs\\selftest.txt (EXE --windowed không có console)."""
    import traceback
    from browser_manager import _bundled_camoufox_exe
    from camoufox.async_api import AsyncCamoufox

    out = os.path.join(config.LOG_DIR, "selftest.txt")
    try:
        exe = _bundled_camoufox_exe()
        if not exe:
            raise RuntimeError("Không tìm thấy Camoufox binary trong EXE (camoufox_bin/)")

        async def run():
            cm = AsyncCamoufox(headless=True, executable_path=exe, humanize=False)
            ctx = await cm.__aenter__()
            try:
                page = await ctx.new_page()
                await page.goto("about:blank")
                ua = await page.evaluate("() => navigator.userAgent")
                return ua
            finally:
                await cm.__aexit__(None, None, None)

        ua = asyncio.run(run())
        msg, code = f"OK: Camoufox {ua}", 0
    except Exception:
        msg, code = "FAIL:\n" + traceback.format_exc(), 1
    with open(out, "w", encoding="utf-8") as f:
        f.write(msg + "\n")
    return code


def main():
    global server
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    ev.setup_logging()
    host, port = config.get("HOST"), config.get("PORT")
    url = f"http://{dash_host()}:{port}"
    if port_in_use(host, port):
        webbrowser.open(url)
        return

    if sys.platform == "win32" and hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda *_: request_exit())

    cfg = uvicorn.Config(app, host=host, port=port, log_level="warning",
                         timeout_graceful_shutdown=5, log_config=None)
    server = uvicorn.Server(cfg)

    try:
        import tray
        tray.start(url, open_folder_cb=lambda: open_folder(config.DATA_DIR), quit_cb=request_exit)
    except Exception as e:
        ev.log.warning(f"không khởi động được tray: {e}")

    if config.get("OPEN_DASHBOARD_ON_START"):
        threading.Timer(2.5, lambda: webbrowser.open(url)).start()

    server.run()
    try:
        import tray
        tray.stop()
    except Exception:
        pass


if __name__ == "__main__":
    main()