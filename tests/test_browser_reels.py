import os, sys, tempfile, sqlite3, asyncio
TMP = tempfile.mkdtemp(); os.environ["APPDATA"] = TMP
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
from fbtool import config; config.ensure_dirs(); config.load()
from fbtool.core import db, fb, browser as br
# --- DB cũ v1 (máy người dùng) được nâng lên v2
c = sqlite3.connect(config.DB_PATH); c.executescript(db.SCHEMA); c.execute("PRAGMA user_version=1")
c.execute("INSERT INTO accounts_status(account,status) VALUES('acc1','healthy')"); c.commit(); c.close()
db.init(); assert db.q1("PRAGMA user_version")["user_version"] == db.SCHEMA_VERSION and db.get_acc("acc1")["status"] == "healthy"
db.update_acc("acc1", fb_name="Vũ Đức Mạnh"); print("OK nâng DB v1→mới nhất, giữ dữ liệu:", db.get_acc("acc1")["fb_name"])
# --- dùng lại tab rảnh, không mở cửa sổ thứ 2
class P:
    def __init__(s, n): s.n=n; s.closed=False; s.h=[]; s.front=False
    def is_closed(s): return s.closed
    def once(s, ev, cb): s.h.append(cb)
    async def bring_to_front(s): s.front = True
    async def close(s):
        s.closed=True; ctx.pages.remove(s); [h(s) for h in s.h]
class Ctx:
    def __init__(s): s.pages=[P("blank")]; s.made=0
    async def new_page(s):
        s.made+=1; p=P(f"new{s.made}"); s.pages.append(p); return p
ctx = Ctx(); b = br.BrowserManager(); b._contexts["acc1"]=ctx
async def t():
    p1 = await b.new_page("acc1"); assert p1.n=="blank" and ctx.made==1 and p1.front  # dùng tab trống + tạo tab giữ chỗ
    assert len(ctx.pages)==2, "phải còn 1 tab giữ chỗ để đóng tab làm việc không tắt trình duyệt"
    p2 = await b.new_page("acc1"); assert p2.n=="new1"          # tab giữ chỗ đang dùng → mở thêm tab giữ chỗ mới
    await p1.close(); await p2.close()
    p3 = await b.new_page("acc1"); assert ctx.made==3 and p3.n=="new2" and len(ctx.pages)==2
asyncio.run(t()); print("OK dùng lại tab trống, không sinh cửa sổ thừa")
# --- tự đóng trình duyệt rảnh, giữ nguyên trình duyệt đang bận
import time as _t
from fbtool.core import manager as mg
class C2:
    def __init__(s): s.pages=[]; s.closed=False
    async def close(s): s.closed=True
async def idle_test():
    b2 = br.BrowserManager(); m = mg.Manager(b2); m._loop = asyncio.get_running_loop()
    for a in ("acc1","acc2"): m.rt[a] = m._add_runtime.__func__ and None
    m.rt = {}
    for a in ("acc1","acc2"):
        rt = mg.AccountRuntime(acc=a, comment_queue=asyncio.Queue(), bg_queue=asyncio.Queue()); m.rt[a]=rt
        b2._contexts[a] = C2(); b2._last_used[a] = _t.monotonic() - 600
    config._cfg["BROWSER_IDLE_CLOSE_MINUTES"] = 3
    await m.rt["acc2"].page_lock.acquire()          # acc2 đang chạy job
    await m._close_idle_browsers()
    assert not b2.is_running("acc1") and b2.is_running("acc2")
    m.rt["acc2"].page_lock.release(); b2._last_used["acc2"] = _t.monotonic()   # vừa dùng xong
    await m._close_idle_browsers(); assert b2.is_running("acc2")
asyncio.run(idle_test()); print("OK đóng trình duyệt rảnh > 3 phút, giữ trình duyệt đang bận / vừa dùng")
# --- reels
from fbtool.core.service import is_fb_url
assert fb.is_reel("https://www.facebook.com/reel/123456789") and fb.is_reel("https://fb.watch/abcXYZ/")
assert fb.is_reel("https://m.facebook.com/reels/987") and not fb.is_reel("https://www.facebook.com/groups/1/posts/2")
assert is_fb_url("https://fb.watch/abc/") and is_fb_url("https://www.facebook.com/reel/1") and not is_fb_url("https://evil.com/reel/1")
config._cfg["ELEMENT_TIMEOUT_SECONDS"] = 2
events=[]
class RP:
    """Trang reel giả: pos = toạ độ nút Bình luận (None = không có); bấm đúng chỗ thì ô nhập hiện ra."""
    def __init__(s, url, pos=(1200, 815), open_=False, role_ok=False): s.url=url; s.pos=pos; s.open=open_; s.role_ok=role_ok
    async def evaluate(s, js, arg=None):
        if arg is None: return s.open          # _TEXTBOX_VISIBLE_JS
        assert arg == fb.REEL_COMMENT_LABEL
        return {"x": s.pos[0], "y": s.pos[1], "label": "Bình luận"} if s.pos else None
    @property
    def mouse(s):
        page = s
        class M:
            async def click(self, x, y):
                events.append(("click", x, y)); page.open = (x, y) == page.pos
            async def wheel(self, x, y): events.append("wheel")
        return M()
    def get_by_role(s, role, name=None):
        page = s
        class L:
            async def count(self): return 1 if page.role_ok else 0
            @property
            def last(self): return self
            async def is_visible(self): return True
            async def click(self): events.append("role-click"); page.open = True
        return L()
    def locator(s, sel):
        class L:
            @property
            def first(self): return self
            async def hover(self, timeout=0): events.append("hover")
        return L()
_real_sleep2 = asyncio.sleep
async def _fast(*_): await _real_sleep2(0)
fb.asyncio.sleep = _fast
assert asyncio.run(fb.open_comments(RP("https://www.facebook.com/groups/1/posts/2"))) and events==[]
assert asyncio.run(fb.open_comments(RP("https://www.facebook.com/reel/2011490862889586"))) and events==[("click",1200,815)]
events.clear(); assert asyncio.run(fb.open_comments(RP("https://www.facebook.com/reel/1", open_=True))) and events==[]
events.clear(); assert not asyncio.run(fb.open_comments(RP("https://www.facebook.com/reel/1", pos=None)))
events.clear(); asyncio.run(fb._scroll_comments(RP("https://www.facebook.com/reel/1"))); assert events==["hover","wheel"]
print('OK reels: bấm 1 lần đúng nút "Bình luận, N bình luận", bỏ qua nếu khung đã mở, báo lỗi nếu không có nút')
