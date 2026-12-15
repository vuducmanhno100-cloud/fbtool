"""Regression: newfeed session giữ tab/browser sống và thêm từ khóa không bị vòng refresh xoá."""
import asyncio, os, sys, tempfile, types
TMP = tempfile.mkdtemp(); os.environ["APPDATA"] = TMP
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)

from fbtool import config; config.ensure_dirs(); config.load()
from fbtool.core import browser as br, db, manager as mg
from fbtool.ui.keywords import KeywordsView

seed = os.path.join(TMP, "seed.db"); db.build_seed(seed)
config.resource_path = lambda rel, _r=config.resource_path: seed if rel == "seed.db" else _r(rel)
db.init()


# ---------------- BrowserManager.new_page: đóng tab làm việc không làm chết trình duyệt
class FakeCtx:
    def __init__(s): s.pages, s.active = [], None
    async def new_page(s):
        p = FakeCtxPage(s); s.pages.append(p); s.active = p; return p


class FakeCtxPage:
    def __init__(s, ctx): s.ctx, s._closed, s._handlers = ctx, False, {}
    def is_closed(s): return s._closed
    def once(s, ev, fn): s._handlers[ev] = fn
    async def bring_to_front(s): s.ctx.active = s
    async def close(s):
        if s._closed: return
        s._closed = True
        if s in s.ctx.pages: s.ctx.pages.remove(s)
        fn = s._handlers.pop("close", None)
        if fn: fn(s)


async def test_browser_keepalive():
    bm = br.BrowserManager(); ctx = FakeCtx(); await ctx.new_page()
    bm._contexts["acc1"] = ctx
    page = await bm.new_page("acc1")
    assert len(ctx.pages) == 2, "phải có thêm tab giữ chỗ trước khi thuê tab làm việc"
    assert ctx.active is page, "tab làm việc phải ở trước, tab giữ chỗ chạy nền"
    page2 = await bm.new_page("acc1")
    assert ctx.active is page2 and page2 is not page, "tab giữ chỗ cũ được dùng làm việc, tab giữ chỗ mới ở nền"
    await page2.close()
    await asyncio.sleep(0)
    assert ctx.active is page, "đóng tab làm việc phải đưa tab làm việc còn lại lên trước, không lộ tab trống"
    await page.close()
    assert len(ctx.pages) == 1 and bm.is_running("acc1"), "đóng tab làm việc không được làm tắt trình duyệt"
    assert not bm._leased["acc1"], "tab đã đóng phải được trả lại"
    page3 = await bm.new_page("acc1")
    assert page3 in ctx.pages and len(ctx.pages) == 2, "lần sau dùng lại tab giữ chỗ + tạo tab giữ chỗ mới"
    await page3.close()
    print("OK BrowserManager giữ tab trống: đóng tab job/health không tắt trình duyệt")


# ---------------- Newfeed: tab được giữ suốt session, cuộn tiếp không tải lại từ đầu
class FakePage:
    def __init__(s): s.url = "https://www.facebook.com/"; s.closed = False
    def is_closed(s): return s.closed
    async def close(s): s.closed = True


class FakeBrowser:
    def __init__(s): s.pages = []
    async def new_page(s, acc):
        p = FakePage(); s.pages.append(p); return p


async def nosleep(*a, **k): return None


async def test_feed_page_reused():
    calls = {"goto": 0, "scroll": 0}
    async def goto(page, url): calls["goto"] += 1
    async def scroll(page, **kw): calls["scroll"] += 1
    async def extract(page, **kw): return []
    old_fb, old_sleep = mg.fb, mg.asyncio.sleep
    mg.fb = types.SimpleNamespace(goto=goto, url_kind=lambda u: None,
                                  human_scroll=scroll, extract_posts_from_newfeed=extract)
    mg.asyncio.sleep = nosleep
    try:
        config._cfg["NEWSFEED_PAUSE_BETWEEN_POSTS_RANGE"] = (0, 0)
        db.create_keyword("mèo", "hay quá", 0, True)
        b = FakeBrowser(); m = mg.Manager(b)
        m.rt["acc1"] = mg.AccountRuntime(
            acc="acc1", comment_queue=asyncio.PriorityQueue(),
            bg_queue=asyncio.Queue())
        rt = m.rt["acc1"]
        await m._scan_newfeed_chunk(rt)
        first = rt.feed_page
        await m._scan_newfeed_chunk(rt)
        assert rt.feed_page is first and not first.closed, "phải dùng lại tab newfeed, không đóng giữa session"
        assert len(b.pages) == 1, "chỉ mở 1 tab newfeed cho cả session"
        assert calls == {"goto": 1, "scroll": 2}, calls
        print("OK newfeed giữ 1 tab: lần quét sau cuộn tiếp, không goto lại từ đầu, không tắt browser")
        db.delete_keyword(db.list_keywords()[0]["id"])
        await m._scan_newfeed_chunk(rt)
        assert rt.feed_page is None and first.closed, "hết từ khóa thì đóng tab newfeed để tiết kiệm RAM"
        print("OK không còn từ khóa → đóng tab newfeed")
    finally:
        mg.fb = old_fb
        mg.asyncio.sleep = old_sleep


# ---------------- KeywordsView: refresh định kỳ không xoá dòng đang nhập / dòng mới chưa lưu
class FakeTree:
    def __init__(s): s.rows, s.order = {}, []
    def get_children(s): return tuple(s.order)
    def exists(s, iid): return iid in s.rows
    def delete(s, *iids):
        for iid in iids:
            if iid in s.rows:
                s.rows.pop(iid); s.order.remove(iid)
    def insert(s, parent, index, iid=None, values=()):
        s.rows[iid] = tuple(values)
        if iid in s.order: s.order.remove(iid)
        s.order.insert(len(s.order) if index == "end" else int(index), iid)
        return iid
    def item(s, iid, option=None, **kw):
        if option == "values": return s.rows[iid]
        if "values" in kw:
            s.rows[iid] = tuple(kw["values"])
            return None
        return None
    def index(s, iid): return s.order.index(iid)
    def move(s, iid, parent, index):
        s.order.remove(iid); s.order.insert(index, iid)


class FakeEntry:
    def __init__(s, text): s.text = text
    def get(s): return s.text
    def destroy(s): pass


class FakeSvc:
    def __init__(s): s.rows, s.saved = [], []
    def keywords(s): return s.rows
    def save_keyword(s, kid, keyword, comment, priority=0, enabled=True):
        s.saved.append((kid, keyword, comment, priority, enabled)); return "CORO"


class FakeRunner:
    def __init__(s): s.calls = []
    def run(s, coro, on_ok=None, on_err=None, parent=None):
        s.calls.append((coro, on_ok, on_err, parent))


def test_keywords_view():
    svc = FakeSvc(); app = types.SimpleNamespace(svc=svc, runner=FakeRunner())
    v = KeywordsView.__new__(KeywordsView)
    v.svc, v.app, v.tree = svc, app, FakeTree()
    v.rows, v._editing, v._edit_iid, v._edit_col, v._entry = [], False, None, None, None

    v.tree.insert("", "end", iid="new_0", values=("", "", 0, "✓"))
    svc.rows = [{"id": 1, "keyword": "cũ", "comment_text": "x", "priority": 0, "enabled": 1}]
    v._editing = True
    v.refresh()
    assert v.tree.get_children() == ("new_0",), "đang sửa thì không được refresh/xoá dòng"
    v._editing = False
    v.refresh()
    assert v.tree.get_children() == ("1", "new_0"), "refresh định kỳ phải giữ dòng mới chưa lưu"

    # Nhập từ khóa trước (comment còn trống) → dòng mới vẫn được giữ, chưa gọi save
    v._editing, v._entry, v._edit_iid, v._edit_col = True, FakeEntry("mèo"), "new_0", "keyword"
    v._commit_edit()
    assert v.tree.item("new_0", "values")[0] == "mèo" and not app.runner.calls
    v.refresh()
    assert v.tree.exists("new_0"), "refresh giữa lúc nhập từ khoá và comment không được xoá dòng"

    # Nhập comment → lưu; callback xoá dòng tạm và hiện dòng đã lưu
    v._editing, v._entry, v._edit_iid, v._edit_col = True, FakeEntry("hay quá"), "new_0", "comment"
    v._commit_edit()
    assert svc.saved and svc.saved[-1][:3] == (None, "mèo", "hay quá"), svc.saved
    svc.rows = [{"id": 2, "keyword": "mèo", "comment_text": "hay quá", "priority": 0, "enabled": 1}]
    app.runner.calls[-1][1](2)
    assert not v.tree.exists("new_0") and v.tree.exists("2"), v.tree.get_children()
    print("OK thêm từ khóa: dòng mới không bị refresh xoá, lưu xong thay bằng dòng thật")


async def main():
    await test_browser_keepalive()
    await test_feed_page_reused()


asyncio.run(main())
test_keywords_view()
