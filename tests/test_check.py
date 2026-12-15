import os, sys, tempfile, asyncio, base64, sqlite3, time, random
from datetime import datetime, timedelta
TMP = tempfile.mkdtemp(); os.environ["APPDATA"] = TMP
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
from fbtool import config; config.ensure_dirs(); config.load()
from fbtool.core import db, fb, manager as mg, visibility as vis
# ---------------- comment_id helpers
b64 = base64.b64encode(b"comment:1122334455_987654321").decode()
assert b64.startswith("Y29tbWVudDo") and fb.normalize_comment_id(b64) == "987654321" and fb.normalize_comment_id("123") == "123"
body = '{"data":{"comment_create":{"feedback_comment_edge":{"node":{"id":"%s","legacy_fbid":"987654321","body":{"text":"con mèo"}}}}}}' % b64
assert fb.extract_comment_id(body) == "987654321" and fb.extract_comment_id('{"legacy_fbid":"555"}') is None and fb.extract_comment_id("{}") is None
assert fb.comment_id_from_url("https://www.facebook.com/groups/1/posts/2/?comment_id=%s&__cft__[0]=AZx" % b64.replace("=", "%3D")) == "987654321"
p = fb.comment_permalink("https://www.facebook.com/groups/1/posts/2/?__cft__[0]=AZx&__tn__=R]-R&comment_id=111", "987654321")
assert p == "https://www.facebook.com/groups/1/posts/2/?comment_id=987654321", p
p2 = fb.comment_permalink("https://www.facebook.com/permalink.php?story_fbid=77&id=88&__tn__=x", "9")
assert p2 == "https://www.facebook.com/permalink.php?story_fbid=77&id=88&comment_id=9", p2
print("OK comment_id: giải mã base64, đọc từ GraphQL / link, link chuẩn bỏ tham số theo dõi:", p)
# ---------------- DB v3 → v4, auto_vacuum
c = sqlite3.connect(config.DB_PATH); c.executescript(db.SCHEMA); c.executescript(db.MIGRATIONS[1]); c.executescript(db.MIGRATIONS[2])
c.execute("PRAGMA user_version=3"); c.commit(); c.close()
db.init()
assert db.q1("PRAGMA user_version")["user_version"] >= 4 and db.q1("PRAGMA auto_vacuum")["auto_vacuum"] == 2
assert "comment_id" in [r["name"] for r in db.q("PRAGMA table_info(jobs)")] and db.q("SELECT name FROM sqlite_master WHERE name='comment_checks'")
print("OK DB nâng lên v4 (comment_id, comment_checks), bật auto_vacuum")
# ---------------- dispatcher
for a in ("A", "B", "C"):
    os.makedirs(os.path.join(config.PROFILES_DIR, a), exist_ok=True)
config._cfg["ACCOUNTS"] = {"A": {}, "B": {}, "C": {}}
def mkjob(acc, mins_ago, cid="1"):
    j = db.create_job(acc, "https://www.facebook.com/groups/1/posts/2/", f"hi {acc} {mins_ago}")
    t = datetime.now() - timedelta(minutes=mins_ago)
    db.update_job(j, status="done", finished_at=db.ts(t), visibility="pending", comment_id=cid + str(j),
                  comment_permalink=f"https://www.facebook.com/groups/1/posts/2/?comment_id={cid}{j}",
                  verify_at=db.ts(t + timedelta(minutes=10)))
    return j
class FB:
    ready = True
    def is_running(s, a): return True
    def profile_exists(s, a): return True
async def main():
    m = mg.Manager(FB()); m._loop = asyncio.get_running_loop()
    for a in ("A", "B", "C"):
        m.rt[a] = mg.AccountRuntime(acc=a, comment_queue=asyncio.Queue(10), bg_queue=asyncio.Queue(10))
        db.update_acc(a, status="healthy", disabled=0)
    m.ready.set()
    j_new = mkjob("A", 5)      # chưa đủ 10 phút
    j1 = mkjob("A", 30); j2 = mkjob("B", 40)
    random.seed(1)
    m.dispatch_verifications()
    got = {a: [t["job_id"] for t in m.rt[a].bg_queue._queue] for a in m.rt}
    assigned = [j for v in got.values() for j in v]
    assert j_new not in assigned, "comment chưa đủ 10 phút không được bốc"
    assert j1 not in got["A"] and j2 not in got["B"], "không tự kiểm tra comment của mình"
    assert len(assigned) == len(set(assigned)) == 2, got
    print("OK bốc ngẫu nhiên:", got, "(không bốc comment của chính mình, không trùng, bỏ comment < 10 phút)")
    for a in m.rt: m.rt[a].bg_queue._queue.clear()
    for j in (j1, j2): db.update_job(j, visibility="pending")
    m.dispatch_verifications()
    second = {a: [t["job_id"] for t in m.rt[a].bg_queue._queue] for a in m.rt}
    pickers = [a for a, v in got.items() if v]
    assert all(not m.rt[a].bg_queue.qsize() for a in pickers), "giới hạn nhịp: acc vừa bốc phải chờ lượt sau"
    print("OK giới hạn nhịp: acc đã bốc phải chờ; vòng 2 chỉ acc còn lượt bốc:", second)
    for a in m.rt: m.rt[a].bg_queue._queue.clear()
    for j in (j1, j2): db.update_job(j, visibility="pending")
    # ---- acc đang mở trình duyệt cho người dùng không nhận việc kiểm tra
    from fbtool.core import login
    login._active["C"] = "browse"; m._next_check.clear(); m.dispatch_verifications()
    assert not m.rt["C"].bg_queue.qsize(), "acc đang mở trình duyệt không được giao kiểm tra"
    login._active.pop("C"); print("OK acc đang mở trình duyệt / Fix không bị giao việc kiểm tra")
    for a in m.rt: m.rt[a].bg_queue._queue.clear()
    for j in (j1, j2): db.update_job(j, visibility="pending")
    m._next_check.clear()
    # ---- kết luận theo số acc xác nhận
    results = {}
    async def look(mgr, checker, job, want_shot):
        r = results[checker]; return r, (f"shot_{checker}.jpg" if want_shot(r) else None), ("lỗi" if r == "unverified" else None), "id"
    vis._look_for_comment = look
    results.update(B="hidden", C="hidden", A="visible")
    await vis.run_visibility(m, "B", {"job_id": j1, "prev": "pending"})
    j = db.get_job(j1); assert j["visibility"] == "suspect" and j["screenshot"] == "shot_B.jpg", j
    m._next_check.clear(); m.dispatch_verifications()
    queued = {a: [t["job_id"] for t in m.rt[a].bg_queue._queue] for a in m.rt}
    assert j1 not in queued["B"] and j1 not in queued["A"], "B đã kiểm tra j1, A là chủ"
    await vis.run_visibility(m, "C", {"job_id": j1, "prev": "suspect"})
    j = db.get_job(j1); assert j["visibility"] == "hidden", j
    assert len(db.comment_checks(j1)) == 2 and db.get_job(j1)["screenshot"] == "shot_B.jpg"
    print("OK 1 acc không thấy → nghi bị ẩn; acc thứ 2 cũng không thấy → bị ẩn (chỉ 1 ảnh bằng chứng)")
    results.update(C="visible")
    db.update_job(j2, status="uncertain")
    await vis.run_visibility(m, "C", {"job_id": j2, "prev": "pending"})
    j = db.get_job(j2); assert j["visibility"] == "visible" and j["status"] == "done"
    results.update(A="unverified")
    j3 = mkjob("B", 50)
    await vis.run_visibility(m, "A", {"job_id": j3, "prev": "pending"})
    assert db.get_job(j3)["visibility"] == "pending"
    print("OK thấy → hiển thị (chưa chắc → đã đăng); không xem được → trả lại hàng đợi cho acc khác")
    # ---- quá hạn, hết acc khác → chủ tự kiểm tra / chốt
    for a in m.rt: m.rt[a].bg_queue._queue.clear()
    db.update_acc("C", disabled=1)
    j4 = mkjob("A", 200)                   # quá hạn 120 phút; B đã kiểm tra rồi
    db.add_comment_check(j4, "B", "hidden", "id")
    db.update_job(j4, visibility="suspect")
    m._next_check.clear(); m.dispatch_verifications()
    assert [t["job_id"] for t in m.rt["A"].bg_queue._queue] == [j4] or any(t["job_id"] == j4 for t in m.rt["A"].bg_queue._queue), "hết acc khác → chủ tự kiểm tra"
    print("OK quá hạn mà không còn acc khác → chủ comment tự kiểm tra")
asyncio.run(main())
# ---------------- retention
old = db.ts(datetime.now() - timedelta(hours=30))
keep_q = db.create_job("A", "https://www.facebook.com/p/1", "q"); db.x("UPDATE jobs SET created_at=? WHERE id=?", (old, keep_q))
gone = db.create_job("A", "https://www.facebook.com/p/2", "d"); db.update_job(gone, status="done", finished_at=old, visibility="visible")
db.add_comment_check(gone, "B", "visible", "id"); db.x("UPDATE comment_checks SET checked_at=? WHERE job_id=?", (old, gone))
db.add_event("info", "system", "cũ"); db.x("UPDATE events SET created_at=?", (old,))
for name, age in (("old.jpg", 30), ("new.jpg", 1), ("evidence.jpg", 30)):
    pth = os.path.join(config.SCREENSHOTS_DIR, name); open(pth, "wb").write(b"x"); t = time.time() - age * 3600; os.utime(pth, (t, t))
db.update_acc("A", evidence_screenshot="evidence.jpg")
mg.Manager._maintenance()
assert db.get_job(keep_q) and not db.get_job(gone) and not db.comment_checks(gone)
assert sorted(os.listdir(config.SCREENSHOTS_DIR)) == ["evidence.jpg", "new.jpg"]
assert os.path.getsize(config.DB_PATH + "-wal") == 0 if os.path.exists(config.DB_PATH + "-wal") else True
print("OK dọn > 24 giờ: xóa job xong + lịch sử + nhật ký + ảnh cũ; giữ job đang chờ và ảnh bằng chứng của acc; WAL về 0")
