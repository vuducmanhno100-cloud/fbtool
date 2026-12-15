"""[Mở trình duyệt] và [Fix]: cửa sổ cho người dùng thao tác tay trên profile acc."""
import asyncio, os, sys, tempfile, types
os.environ["APPDATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fbtool import config; config.ensure_dirs(); config.load()
from fbtool.core import db, login, fb, health
seed = os.path.join(os.environ["APPDATA"], "seed.db"); db.build_seed(seed)
config.resource_path = lambda rel, _r=config.resource_path: seed if rel == "seed.db" else _r(rel)
db.init(); config.update_account("acc1", {})
class Pg:
    def __init__(s): s.h = None
    def on(s, ev, h): s.h = h
    async def close(s): s.h(s)
class B:
    started = []
    def profile_exists(s, a): return True
    async def start_account(s, a, create_profile=False): s.started.append((a, create_profile))
    async def new_page(s, a): s.p = Pg(); return s.p
class RT: page_lock = asyncio.Lock()
async def nogo(p, u): pass
fb.goto = nogo
called = []
async def hc(*a, **k): called.append(a)
health.run = hc
async def main():
    m = types.SimpleNamespace(browser=B(), rt={"acc1": RT()}, shutting_down=False)
    before = dict(db.get_acc("acc1"))
    t = asyncio.create_task(login.run_browse(m, "acc1")); await asyncio.sleep(0.05)
    assert login.mode("acc1") == "browse" and RT.page_lock.locked(), "phải giữ khóa khi đang mở"
    await login.run_browse(m, "acc1")                      # bấm lần 2 không mở thêm cửa sổ
    assert len(B.started) == 1 and B.started[0] == ("acc1", False)
    await m.browser.p.close(); await t                      # người dùng đóng tab
    assert not login.is_open("acc1") and not RT.page_lock.locked() and not called
    after = db.get_acc("acc1"); assert after["status"] == before["status"] and after["disabled"] == before["disabled"]
    print("OK mở trình duyệt: giữ khóa job khi mở, không mở trùng, đóng tab → nhả khóa, không đổi trạng thái, không health check")
    t = asyncio.create_task(login.run_fix(m, "acc1")); await asyncio.sleep(0.05)
    assert login.mode("acc1") == "fix"; await m.browser.p.close(); await t
    assert called, "Fix vẫn phải health check sau khi đóng tab"
    print("OK Fix vẫn chạy như cũ (đóng tab → health check)")
asyncio.run(main())


# ---------------- [Tạm dừng] khi job đang chạy → dừng ngay (chưa gửi), job giữ trong hàng đợi
from datetime import datetime
from fbtool.core import manager as worker
for a in ("acc1", "acc2"):
    os.makedirs(os.path.join(config.PROFILES_DIR, a), exist_ok=True)
config.update_account("acc2", {})
config._cfg["STEP_DELAY_RANGE"] = (0, 0); config._cfg["MIN_DELAY_BETWEEN_JOBS_RANGE"] = (0, 0)
config._cfg["AUTO_COMMENT_INTERVAL_RANGE"] = (0, 0)   # test chờ job chạy ngay

class Page:
    url = "https://www.facebook.com/groups/1/posts/2"
    def __init__(s): s.handlers = {}
    def on(s, ev, h): s.handlers[ev] = h
    def remove_listener(s, *a): pass
    async def close(s):
        h = s.handlers.get("close")
        if h: h(s)
    async def reload(s, **k): pass
    keyboard = types.SimpleNamespace(press=None)

class Browser:
    ready = True
    def __init__(s): s.pages = []
    def profile_dir(s, a): return os.path.join(config.PROFILES_DIR, a)
    def profile_exists(s, a): return True
    def is_running(s, a): return True
    def idle_seconds(s, a): return 0
    async def start_account(s, a, create_profile=False): pass
    async def new_page(s, a):
        p = Page()
        async def press(k): pass
        p.keyboard = types.SimpleNamespace(press=press); s.pages.append(p); return p
    async def cookies(s, a): return []
    async def stop_account(s, a, reason=""): pass
    async def stop(s): pass

async def nosleep(*a, **k): return None
async def ok(*a, **k): return True
async def none(*a, **k): return None
typing = {"started": asyncio.Event(), "block": True, "typed": 0}
async def type_comment(p, bx, t):                    # đang gõ dở thì người dùng bấm Tạm dừng
    typing["started"].set()
    while typing["block"]:
        await asyncio.sleep(0.02)
    typing["typed"] += 1
    return True
async def box_contains(bx, t): return False
async def find_box(p): return types.SimpleNamespace(click=nosleep)
async def found(p, t, scrolls=6): return {"found": True, "permalink": "https://www.facebook.com/x?comment_id=1"}
stub = types.SimpleNamespace(goto=nosleep, url_kind=lambda u: None, is_reel=lambda u: False, open_comments=ok,
    comment_id_from_url=fb.comment_id_from_url, comment_permalink=fb.comment_permalink, content_unavailable=none,
    find_comment_box=find_box, type_comment=type_comment, box_contains=box_contains, screenshot=none,
    find_comment_text=found, switch_sort_all=nosleep, needs_join_group=none)

async def pause_flow():
    b = Browser(); m = worker.Manager(b); m.prepare()
    worker.fb = stub; login.fb = stub
    for a in ("acc1", "acc2"):
        db.update_acc(a, status="healthy", disabled=0, last_checked=db.now())
    await m.start()
    jid = db.create_job("acc1", "https://www.facebook.com/p/9", "xin chào")
    jid2 = db.create_job("acc1", "https://www.facebook.com/p/10", "job thứ 2")
    m.refill("acc1")
    await asyncio.wait_for(typing["started"].wait(), 5)
    await m.pause_account("acc1")
    for _ in range(50):
        await asyncio.sleep(0.02)
        if db.get_job(jid)["status"] == "queued" and not m.rt["acc1"].page_lock.locked():
            break
    j = db.get_job(jid)
    assert j["status"] == "queued" and "tạm dừng" in (j["error"] or "") and typing["typed"] == 0, j
    assert db.get_job(jid2)["status"] == "queued" and m.is_paused("acc1")
    print("OK Tạm dừng khi đang gõ dở → dừng ngay (chưa gửi), job vẫn trong hàng đợi, khóa được nhả")
    typing["block"] = False
    m.refill("acc1"); assert not m.push_health("acc1", "on_demand")
    await asyncio.sleep(0.3)
    assert db.get_job(jid)["status"] == db.get_job(jid2)["status"] == "queued" and typing["typed"] == 0
    print("OK đang tạm dừng: không chạy job, không nhận health check / kiểm tra mới")
    browse = asyncio.create_task(login.run_browse(m, "acc1"))     # tạm dừng rồi mở trình duyệt → mở ngay
    for _ in range(50):
        await asyncio.sleep(0.02)
        if login.mode("acc1") == "browse" and m.rt["acc1"].page_lock.locked(): break
    assert m.rt["acc1"].page_lock.locked(); await b.pages[-1].close(); await browse
    assert db.get_job(jid)["status"] == "queued", "đóng tab nhưng vẫn tạm dừng → job chưa chạy"
    print("OK tạm dừng rồi mở trình duyệt: mở ngay; đóng tab xong vẫn tạm dừng")
    m.resume_account("acc1")
    for _ in range(150):
        await asyncio.sleep(0.03)
        if db.get_job(jid)["status"] == db.get_job(jid2)["status"] == "done": break
    assert db.get_job(jid)["status"] == db.get_job(jid2)["status"] == "done" and typing["typed"] == 2
    print("OK Tiếp tục → 2 job chạy lại và đăng xong, mỗi job đúng 1 lần")
    rt = m.rt["acc1"]; rt.current = worker.JobCtx(999, "acc1", submitted=True)
    assert not m.interrupt_job("acc1", "paused") and rt.current.cancel_reason is None
    rt.current = None
    print("OK job đã bấm gửi thì không bị dừng giữa chừng")
    await m.shutdown()

asyncio.run(pause_flow())
