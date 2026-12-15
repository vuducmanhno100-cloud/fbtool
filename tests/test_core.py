import asyncio, os, sys, json, shutil, tempfile, types
TMP = tempfile.mkdtemp(); os.environ["APPDATA"] = TMP
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
from datetime import datetime, timedelta

from fbtool import config; config.ensure_dirs()
# ---- config chỉ lưu phần khác mặc định
config.load(); config.update_account("acc1", {"profile_url": "https://www.facebook.com/x"})
saved = json.load(open(config.CONFIG_PATH, encoding='utf-8'))
assert set(saved) == {"ACCOUNTS"}, saved
# key cũ bị bỏ khi load
json.dump({"BLOCK_JOB_STATUSES": ["x"], "MAX_RETRIES": 7, "ACCOUNTS": {"acc1": {}, "acc2": {}}}, open(config.CONFIG_PATH, "w", encoding="utf-8"))
config.load(); assert config.get("MAX_RETRIES") == 7 and "BLOCK_JOB_STATUSES" not in config._cfg
os.remove(config.CONFIG_PATH); config.load()
print("OK config")

from fbtool.core import db
seed = os.path.join(TMP, "seed.db"); db.build_seed(seed)
config.resource_path = lambda rel, _r=config.resource_path: seed if rel == "seed.db" else _r(rel)
db.init(); assert db.q1("PRAGMA user_version")["user_version"] == db.SCHEMA_VERSION
print("OK seed db copied + schema", db.SCHEMA_VERSION)
assert "fb_name" in db.get_acc("acc1"), "thiếu cột fb_name"
import asyncio as _a
from fbtool.core import health as _h
class _P:
    def __init__(s, t): s.t=t
    async def title(s): return s.t
for t, want in [("(3) Vũ Đức Mạnh | Facebook","Vũ Đức Mạnh"),("Facebook",None),("Log into Facebook | Facebook",None),("Nguyễn A | Facebook","Nguyễn A")]:
    assert _a.run(_h._profile_name(_P(t)))==want, (t,)
print("OK đọc tên Facebook từ tiêu đề")

from fbtool.core import fb
assert fb._matches("con mèo", "con mèo") and not fb._matches("con mèocon mèo", "con mèo") and not fb._matches("", "con mèo")
print("OK chặn dán đôi")
assert fb.key_fragment("dòng 1\nđây là dòng dài nhất của comment\nok") == "đây là dòng dài nhất của comment"

class FakePage:
    url = "https://www.facebook.com/groups/1/posts/2"
    def on(self, *a): pass
    def remove_listener(self, *a): pass
    keyboard = types.SimpleNamespace(press=None)
    async def close(self): pass
    async def reload(self, **k): pass

class FakeBrowser:
    ready = True
    def __init__(self): self.running=set(); self.cookie_uid={}
    def profile_dir(self, a): return os.path.join(config.PROFILES_DIR, a)
    def profile_exists(self, a): return os.path.isdir(self.profile_dir(a))
    def is_running(self, a): return a in self.running
    async def start_account(self, a, create_profile=False):
        os.makedirs(self.profile_dir(a), exist_ok=True) if create_profile else None
        self.running.add(a)
    async def new_page(self, a):
        p = FakePage(); 
        async def press(k): pass
        p.keyboard = types.SimpleNamespace(press=press); return p
    async def cookies(self, a): return [{"name":"c_user","value":self.cookie_uid[a]}] if a in self.cookie_uid else []
    async def stop_account(self, a, reason=""): self.running.discard(a)
    async def stop(self): self.running.clear()

for a in ("acc1","acc2","acc3"): os.makedirs(os.path.join(config.PROFILES_DIR, a), exist_ok=True)
config._cfg["STEP_DELAY_RANGE"]=(0, 0); config._cfg["MIN_DELAY_BETWEEN_JOBS_RANGE"]=(0, 0)
config._cfg["RETRY_DELAY_SECONDS"]=0
config._cfg["AUTO_COMMENT_INTERVAL_RANGE"]=(0, 0)   # test chờ job chạy ngay

from fbtool.core import health as hc, manager as worker
async def nosleep(*a, **k): return None

async def test_health_and_jobs():
    b = FakeBrowser(); m = worker.Manager(b); m.prepare(); await m.start()
    # ---- bug 1: nghi vấn lần 1 không bị scheduler chen vào sau 30s
    async def restricted(mgr, acc, steps): return "restricted","me","you're temporarily restricted",None
    real = hc._check_steps; hc._check_steps = restricted
    db.update_acc("acc1", status="healthy", next_check_at=db.ts(datetime.now()-timedelta(minutes=1)))
    r = await hc.run(m, "acc1", "scheduled", ["me"])
    nxt = db.parse(db.get_acc("acc1")["next_check_at"])
    assert r == "healthy" and nxt > datetime.now() + timedelta(minutes=5), nxt
    assert len(m._timers) == 1  # đã hẹn recheck
    r = await hc.run(m, "acc1", "recheck", ["me"])
    assert r == "restricted" and db.get_acc("acc1")["disabled"] == 1
    print("OK health: lần 1 hẹn lại đúng giờ, lần 2 mới chốt")
    # ---- trùng tài khoản FB
    async def healthy(mgr, acc, steps): return "healthy",None,None,None
    hc._check_steps = healthy
    b.cookie_uid = {"acc2": "100", "acc3": "100"}
    assert await hc.run(m, "acc2", "on_demand", ["me"]) == "healthy"
    assert await hc.run(m, "acc3", "on_demand", ["me"]) == "duplicate"
    st = db.get_acc("acc3"); assert st["status"]=="duplicate" and st["disabled"]==1
    print("OK chống trùng tài khoản FB")
    # ---- job flow
    db.update_acc("acc3", status="healthy", disabled=0, fb_user_id=None); b.cookie_uid={}
    async def ok(*a, **k): return True
    async def none(*a, **k): return None
    box = types.SimpleNamespace(click=nosleep)
    state = {"box_text": True}
    async def box_contains(bx, t):
        v = state["box_text"]; state["box_text"] = False; return v
    async def type_comment(p, bx, t): return True  # bước nhập nội dung: thay bằng stub
    async def find_box(p): return box
    state["box_text"] = False
    async def found(p, t, scrolls=6): return {"found": True, "permalink": "https://www.facebook.com/x?comment_id=1"}
    worker.fb = types.SimpleNamespace(goto=nosleep, url_kind=lambda u: None, is_reel=lambda u: False, open_comments=ok,
        comment_id_from_url=fb.comment_id_from_url, comment_permalink=fb.comment_permalink, content_unavailable=none,
        find_comment_box=find_box, type_comment=type_comment, box_contains=box_contains, screenshot=none,
        find_comment_text=found, switch_sort_all=nosleep, needs_join_group=none)
    db.update_acc("acc2", last_checked=db.now(), status="healthy")
    jid = db.create_job("acc2", "https://www.facebook.com/p/1", "xin chào\nmọi người")
    m.refill("acc2")
    for _ in range(50):
        await asyncio.sleep(0.05)
        if db.get_job(jid)["status"] not in ("queued","running"): break
    j = db.get_job(jid); assert j["status"]=="done" and j["comment_permalink"], j
    assert j["visibility"]=="pending" and j["verify_at"] and not j["screenshot"], j
    print("OK job done, chưa chụp ảnh, hẹn kiểm tra lúc", j["verify_at"])
    from fbtool.core import visibility as vis
    shots=[]
    async def look(mgr, checker, job, want_shot):
        tag = f"job{job['id']}_check_by_{checker}"; shots.append((checker, tag)); return "visible", f"{tag}.png", None, "id"
    vis._look_for_comment = look
    m.dispatch_verifications(); assert db.get_job(jid)["visibility"]=="pending"   # chưa tới giờ
    db.update_job(jid, verify_at=db.ts(datetime.now()-timedelta(seconds=1)))
    m.dispatch_verifications()
    for _ in range(40):
        await asyncio.sleep(0.05)
        if db.get_job(jid)["visibility"] not in ("pending","checking"): break
    j = db.get_job(jid)
    assert j["visibility"]=="visible" and j["visibility_checked_by"]=="acc3" and j["screenshot"]==f"job{jid}_check_by_acc3.png" and len(shots)==1, (j, shots)
    m.dispatch_verifications(); await asyncio.sleep(0.2); assert len(shots)==1
    print("OK đủ 10 phút → kiểm tra đúng 1 lần bởi acc khác, 1 ảnh:", j["screenshot"])
    # ---- lỗi sau submit → uncertain + có lên lịch visibility
    async def boom(p, t, scrolls=6): raise RuntimeError("page crashed")
    worker.fb.find_comment_text = boom
    jid2 = db.create_job("acc2", "https://www.facebook.com/p/2", "abc")
    m.refill("acc2")
    for _ in range(50):
        await asyncio.sleep(0.05)
        if db.get_job(jid2)["status"] not in ("queued","running"): break
    j2 = db.get_job(jid2); assert j2["status"]=="uncertain" and j2["visibility"]=="pending" and j2["verify_at"], j2
    db.update_job(jid2, verify_at=db.ts(datetime.now()-timedelta(seconds=1))); m._next_check.clear(); m.dispatch_verifications()
    for _ in range(40):
        await asyncio.sleep(0.05)
        if db.get_job(jid2)["status"]=="done": break
    assert db.get_job(jid2)["status"]=="done"; print("OK chưa chắc → đã đăng sau lần kiểm tra 10 phút")
    print("OK lỗi sau submit → uncertain:", j2["error"][:50])
    # ---- xóa acc khi job đang chạy → job không kẹt running
    gate = asyncio.Event()
    async def slow_goto(p, u): await gate.wait()
    worker.fb.goto = slow_goto
    jid3 = db.create_job("acc2", "https://www.facebook.com/p/3", "def"); m.refill("acc2")
    for _ in range(50):
        await asyncio.sleep(0.05)
        if db.get_job(jid3)["status"] == "running": break
    assert db.get_job(jid3)["status"]=="running"
    config._cfg["SHUTDOWN_TIMEOUT"]=0.3
    await m.remove_account("acc2")
    assert db.get_job(jid3)["status"]=="failed", db.get_job(jid3)
    print("OK xóa acc khi đang chạy → job:", db.get_job(jid3)["status"], "-", db.get_job(jid3)["error"])
    hc._check_steps = real
    await m.shutdown()

asyncio.run(test_health_and_jobs())

# ---- updater
from fbtool.core import updater
assert updater.parse_version("v2.10.0") > updater.parse_version("2.9.9")
from fbtool import __version__ as V; assert updater.is_newer({"version": "9.0.0"}) and not updater.is_newer({"version": V})
import io, hashlib
payload = b"MZ fake exe"
good = hashlib.sha256(payload).hexdigest()
class R(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self,*a): pass
def fake_open(url, timeout=20):
    return R((good if url.endswith(".sha256") else "") .encode()+b"  FBCommentTool.exe\n") if url.endswith(".sha256") else R(payload)
updater._open = fake_open
p = updater.download({"version":"9.9.9","setup_url":"x/Setup.exe","sha_url":"x/Setup.exe.sha256"})
assert open(p,"rb").read()==payload
updater._open = lambda url, timeout=20: R(b"0"*64) if url.endswith(".sha256") else R(payload)
try: updater.download({"version":"9.9.9","setup_url":"x","sha_url":"x.sha256"}); raise SystemExit("phải lỗi sai hash")
except RuntimeError as e: print("OK updater từ chối sai hash:", e)
try: updater.download({"version":"9.9.9","setup_url":"x","sha_url":None}); raise SystemExit("phải lỗi")
except RuntimeError as e: print("OK updater từ chối thiếu .sha256")
calls=[]
updater.subprocess.Popen = lambda *a, **k: calls.append((a,k))
updater.launch_installer(p, "currentuser")
bat = open(os.path.join(config.UPDATE_DIR,"apply_update.bat"), encoding="utf-8").read()
assert "/CURRENTUSER" in bat and "/SILENT" in bat and calls
print("OK updater script:\n" + bat)
