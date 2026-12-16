"""Thao tác trang Facebook dùng chung cho comment job / health / visibility.
FB đổi giao diện thì sửa selector ở file này."""
import asyncio
import base64
import os
import re
import time
import random
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from playwright.async_api import Page

from .. import config

COMMENT_BOX_SELECTORS = [
    'div[role="textbox"][contenteditable="true"][aria-label*="comment" i]',
    'div[role="textbox"][contenteditable="true"][aria-label*="bình luận" i]',
    'div[role="textbox"][contenteditable="true"][aria-placeholder*="comment" i]',
    'div[role="textbox"][contenteditable="true"][aria-placeholder*="bình luận" i]',
    'form div[role="textbox"][contenteditable="true"]',
]

# Nút Bình luận của reel — nhãn lấy từ DOM thật (12/2026), giống nhau ở cả reel dọc lẫn tab Reels (ngang):
#   aria-label="Bình luận, 13 bình luận"   role="button"   (cột nút bên phải video: Thích / Bình luận / Chia sẻ / ...)
# Giao diện tiếng Anh: "Comment, 13 comments". Reel chưa có bình luận có thể chỉ là "Bình luận".
# Nếu có nhiều nút khớp (vd bài viết nằm phía sau reel), lấy nút đang hiển thị nằm bên phải nhất.
REEL_COMMENT_LABEL = r"^(Bình luận|Comment)(,|$)"
_REEL_COMMENT_BUTTON_JS = """
(pattern) => {
  const want = new RegExp(pattern, 'i');
  const visible = el => {
    const r = el.getBoundingClientRect(), st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight && r.right > 0 &&
           r.left < innerWidth && st.visibility !== 'hidden' && st.display !== 'none';
  };
  const cands = [...document.querySelectorAll('[role="button"][aria-label]')]
    .filter(el => want.test(el.getAttribute('aria-label').trim()) && visible(el));
  if (!cands.length) return null;
  cands.sort((a, b) => b.getBoundingClientRect().right - a.getBoundingClientRect().right);
  const r = cands[0].getBoundingClientRect();
  return {x: r.left + r.width / 2, y: r.top + r.height / 2, label: cands[0].getAttribute('aria-label')};
}
"""

_TEXTBOX_VISIBLE_JS = """
() => [...document.querySelectorAll('div[role="textbox"][contenteditable="true"]')]
  .some(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && r.top < innerHeight; })
"""

SORT_MENU_TEXTS = ["Most relevant", "Phù hợp nhất", "Top comments", "Bình luận hàng đầu"]
SORT_ALL_TEXTS = ["All comments", "Tất cả bình luận", "Newest", "Mới nhất"]


def normalize(text: str) -> str:
    """Chuẩn hoá text về NFC để so khớp ổn định giữa input user (NFC) và inner_text
    (có thể NFD tuỳ trình duyệt / IME). Collapse khoảng trắng, lowercase."""
    text = unicodedata.normalize("NFC", text or "")
    return re.sub(r"\s+", " ", text).strip().lower()

def key_fragment(text: str, limit: int = 80) -> str:
    """Đoạn đặc trưng để dò comment: dòng dài nhất (FB tách mỗi dòng thành 1 phần tử riêng
    và cắt comment dài bằng 'Xem thêm', nên không dò cả đoạn nhiều dòng)."""
    lines = [normalize(l) for l in (text or "").splitlines()]
    return max(lines, key=len, default="")[:limit]


def is_newfeed(url: str) -> bool:
    """URL có phải newfeed facebook (trang chủ) không."""
    if not url:
        return False
    u = urlparse(url)
    if (u.hostname or "").lower() not in ("facebook.com", "www.facebook.com", "m.facebook.com"):
        return False
    return u.path in ("", "/")


def url_kind(url: str) -> str | None:
    u = url.lower()
    if "/checkpoint" in u:
        return "checkpoint"
    if "/login" in u or "login.php" in u:
        return "logged_out"
    return None


async def goto(page: Page, url: str):
    await page.goto(url, wait_until="domcontentloaded")
    # FB không bao giờ "networkidle" (long-poll) → chỉ chờ sự kiện load, tối đa 10s
    try:
        await page.wait_for_load_state("load", timeout=10_000)
    except Exception:
        pass


async def screenshot(page: Page, name: str) -> str | None:
    """JPEG 60%: nhẹ hơn PNG ~5-8 lần, đủ rõ để đọc chữ."""
    fn = f"{name}_{int(time.time() * 1000)}.jpg"
    try:
        await page.screenshot(path=os.path.join(config.SCREENSHOTS_DIR, fn), type="jpeg", quality=60)
        return fn
    except Exception:
        return None


async def body_text(page: Page) -> str:
    try:
        return normalize(await page.evaluate("() => document.body ? document.body.innerText : ''"))
    except Exception:
        return ""


def find_pattern(text: str, patterns: list[str]) -> str | None:
    for p in patterns:
        idx = text.find(p.lower())
        if idx >= 0:
            return text[max(0, idx - 40): idx + len(p) + 80]
    return None


async def _textbox_visible(page: Page) -> bool:
    try:
        return bool(await page.evaluate(_TEXTBOX_VISIBLE_JS))
    except Exception:
        return False


async def _wait_textbox(page: Page, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if await _textbox_visible(page):
            return True
        await asyncio.sleep(0.5)
    return False


async def open_comments(page: Page) -> bool:
    """Reel: ô bình luận chỉ hiện sau khi bấm nút Bình luận ở cột nút bên phải video. Bài viết thường: bỏ qua.
    Dùng page.url (link fb.watch / share đã chuyển hướng về /reel/...). Trả False nếu là reel mà không mở được.
    Chỉ bấm 1 lần — bấm lại sẽ đóng khung bình luận."""
    if not is_reel(page.url):
        return True
    if await _wait_textbox(page, 2):
        return True  # khung bình luận đã mở sẵn
    deadline = time.monotonic() + config.get("ELEMENT_TIMEOUT_SECONDS")
    while time.monotonic() < deadline:
        try:
            pos = await page.evaluate(_REEL_COMMENT_BUTTON_JS, REEL_COMMENT_LABEL)
        except Exception:
            pos = None
        if pos:
            await page.mouse.click(pos["x"], pos["y"])
            return await _wait_textbox(page, 8)
        await asyncio.sleep(1)  # video / cột nút chưa tải xong
    return False


async def _scroll_comments(page: Page):
    """Bài viết: cuộn cả trang. Reel: bình luận nằm trong khung riêng → đưa chuột vào khung rồi mới cuộn."""
    if is_reel(page.url):
        try:
            await page.locator('div[role="article"]').first.hover(timeout=2000)
        except Exception:
            pass
    await page.mouse.wheel(0, 1500)


async def find_comment_box(page: Page):
    deadline = time.monotonic() + config.get("ELEMENT_TIMEOUT_SECONDS")
    while time.monotonic() < deadline:
        for sel in COMMENT_BOX_SELECTORS:
            loc = page.locator(sel)
            if await loc.count() == 0:
                continue
            first = loc.first
            try:
                await first.scroll_into_view_if_needed(timeout=3000)
                if await first.is_visible():
                    return first
            except Exception:
                continue
        await asyncio.sleep(1)
    return None


# Giả lập Ctrl+V: trình soạn thảo của FB (Lexical) đọc clipboardData của sự kiện paste và chèn đúng 1 lần.
# (keyboard.insert_text trên Firefox bị FB xử lý 2 lần → "con mèocon mèo")
_PASTE_JS = """
(text) => {
  const el = document.activeElement;
  if (!el || !el.isContentEditable) return false;
  const dt = new DataTransfer();
  dt.setData('text/plain', text);
  el.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));
  return true;
}
"""


async def _box_text(box) -> str:
    try:
        return normalize(await box.inner_text())
    except Exception:
        return ""


async def _clear_box(page: Page, box):
    await box.click()
    await page.keyboard.press("Control+A")
    await page.keyboard.press("Delete")


def _matches(got: str, want: str) -> bool:
    """Ô nhập phải chứa đúng 1 lần nội dung, không thừa đáng kể (chặn bị nhân đôi)."""
    return bool(want) and got.count(want) == 1 and len(got) <= len(want) + 10


async def type_comment(page: Page, box, text: str) -> bool:
    """Gõ từng ký tự giống người: delay random 80-200ms + pause giữa từ/câu.
    - Chuẩn hoá \\t \\r trước khi gõ (tránh Tab di chuyển focus, \\r submit form).
    - Emoji / non-BMP: insert_text (keyboard.type fail/sai với emoji).
    - Verify bằng _matches sau khi gõ xong; fail → clear_box + return False.
    - Exception (page crash, cancel) → cố clear_box rồi re-raise."""
    # Chuẩn hoá trước khi gõ
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    want = normalize(text)
    lines = text.split("\n")
    try:
        for i, line in enumerate(lines):
            # random pause trước khi bắt đầu dòng (như đang nghĩ)
            await asyncio.sleep(random.uniform(0.3, 1.0))
            words = line.split(" ")
            for wi, word in enumerate(words):
                for ch in word:
                    if ord(ch) > 0xFFFF:
                        # Emoji / ký tự ngoài BMP: insert_text thay vì type
                        await page.keyboard.insert_text(ch)
                    else:
                        await page.keyboard.type(ch)
                    await asyncio.sleep(random.uniform(0.08, 0.20))
                # pause giữa các từ
                if wi < len(words) - 1:
                    await page.keyboard.type(" ")
                    await asyncio.sleep(random.uniform(0.15, 0.40))
                # pause sau dấu câu
                if word and word[-1] in ".,!?;:":
                    await asyncio.sleep(random.uniform(0.4, 1.2))
            if i < len(lines) - 1:
                await page.keyboard.press("Shift+Enter")
        # chờ DOM ổn định trước khi verify (1s, rộng hơn 0.5s cũ)
        await asyncio.sleep(1.0)
        if _matches(await _box_text(box), want):
            return True
        await _clear_box(page, box)
        return False
    except Exception:
        try:
            await _clear_box(page, box)
        except Exception:
            pass
        raise


async def box_contains(box, text: str) -> bool:
    try:
        return key_fragment(text, 60) in normalize(await box.inner_text())
    except Exception:
        return False


async def switch_sort_all(page: Page) -> bool:
    for t in SORT_MENU_TEXTS:
        btn = page.get_by_text(t, exact=True)
        try:
            if await btn.count() == 0 or not await btn.first.is_visible():
                continue
            await btn.first.click()
            await asyncio.sleep(1.5)
            for t2 in SORT_ALL_TEXTS:
                opt = page.get_by_text(t2, exact=False)
                if await opt.count() > 0:
                    await opt.first.click()
                    await asyncio.sleep(2)
                    return True
        except Exception:
            continue
    return False


# ------------------------------------------------------------ comment_id
# Facebook ghi ID comment theo 2 dạng: số ("1234567890") hoặc base64 của "comment:<post>_<comment>"
# (luôn bắt đầu bằng "Y29tbWVudDo"). Tool luôn quy về dạng số.
_B64_COMMENT_PREFIX = "Y29tbWVudDo"
_DROP_PARAMS = {"comment_id", "reply_comment_id", "notif_id", "notif_t", "ref", "mibextid", "rdid", "share_url",
                "paipv", "eav", "sfnsn", "extid", "acontext"}


def normalize_comment_id(raw: str | None) -> str | None:
    if not raw:
        return None
    raw = raw.strip()
    if raw.isdigit():
        return raw
    if raw.startswith(_B64_COMMENT_PREFIX):
        try:
            decoded = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", "ignore")
        except Exception:
            return None
        tail = decoded.split(":", 1)[-1].split("_")[-1]
        return tail if tail.isdigit() else None
    return None


def extract_comment_id(graphql_body: str) -> str | None:
    """ID comment vừa tạo, đọc từ phản hồi GraphQL của lệnh tạo comment."""
    for m in re.finditer(r'"id"\s*:\s*"(' + _B64_COMMENT_PREFIX + r'[A-Za-z0-9+/=_-]+)"', graphql_body or ""):
        cid = normalize_comment_id(m.group(1))
        if cid:
            return cid
    return None


def comment_id_from_url(url: str | None) -> str | None:
    if not url:
        return None
    return normalize_comment_id(dict(parse_qsl(urlparse(url).query)).get("comment_id"))


def comment_permalink(page_url: str, comment_id: str) -> str:
    """Link bài / reel + ?comment_id=... — bỏ tham số theo dõi gắn với phiên người đăng (__cft__, __tn__...)
    để acc khác mở được. Giữ tham số cần thiết của bài (vd story_fbid, id của permalink.php)."""
    u = urlparse(page_url)
    params = [(k, v) for k, v in parse_qsl(u.query) if not k.startswith("__") and k not in _DROP_PARAMS]
    params.append(("comment_id", comment_id))
    return urlunparse(u._replace(query=urlencode(params), fragment=""))


# Tìm comment theo ID: mọi link trong comment (thời gian "Vừa xong", "Trả lời"...) đều mang comment_id
_FIND_ID_JS = """
(target) => {
  const norm = v => {
    if (!v) return null;
    if (/^\\d+$/.test(v)) return v;
    if (v.startsWith('""" + _B64_COMMENT_PREFIX + """')) {
      try { const t = atob(v.replace(/-/g, '+').replace(/_/g, '/')).split(':').pop().split('_').pop();
            return /^\\d+$/.test(t) ? t : null; } catch (e) { return null; }
    }
    return null;
  };
  for (const a of document.querySelectorAll('a[href*="comment_id="]')) {
    let id = null;
    try { id = norm(new URL(a.href).searchParams.get('comment_id')); } catch (e) {}
    if (id === target && !a.closest('[contenteditable="true"]')) return true;
  }
  return false;
}
"""


async def find_comment_by_id(page: Page, comment_id: str, scrolls: int = 3) -> bool:
    for i in range(scrolls + 1):
        try:
            if await page.evaluate(_FIND_ID_JS, comment_id):
                return True
        except Exception:
            pass
        if i < scrolls:
            await _scroll_comments(page)
            await asyncio.sleep(1.5)
    return False


# Bỏ qua phần tử nằm trong [contenteditable] (ô nhập) để không nhận nhầm
# chữ còn kẹt trong ô khi Enter không gửi được.
_FIND_JS = """
(needle) => {
  const norm = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
  if (!needle) return {found: false};
  let best = null;
  for (const el of document.querySelectorAll('div[dir="auto"], span[dir="auto"]')) {
    if (el.closest('[contenteditable="true"]')) continue;
    if (norm(el.innerText).includes(needle) && (!best || el.innerText.length < best.innerText.length)) best = el;
  }
  if (!best) return {found: false};
  // link comment_id chỉ lấy trong khối của chính comment đó (role="article"), tránh lấy nhầm comment bên cạnh
  const art = best.closest('[role="article"]');
  const a = art && art.querySelector('a[href*="comment_id="]');
  return {found: true, permalink: a ? a.href : null};
}
"""


async def find_comment_text(page: Page, text: str, scrolls: int = 6) -> dict:
    needle = key_fragment(text)
    for i in range(scrolls + 1):
        try:
            r = await page.evaluate(_FIND_JS, needle)
            if r.get("found"):
                return r
        except Exception:
            pass
        if i < scrolls:
            await _scroll_comments(page)
            await asyncio.sleep(1.5)
    return {"found": False, "permalink": None}


async def content_unavailable(page: Page) -> str | None:
    return find_pattern(await body_text(page), config.get("CONTENT_UNAVAILABLE_PATTERNS"))


async def needs_join_group(page: Page) -> bool:
    if find_pattern(await body_text(page), config.get("JOIN_GROUP_PATTERNS")) is None:
        return False
    return await page.locator('div[role="textbox"][contenteditable="true"]').count() == 0
# ══════════════════════════════════════════════════════════════
# AUTO COMMENT — human-like scroll + extract posts từ group feed
# ══════════════════════════════════════════════════════════════
GROUP_POST_CONTAINER_SELECTORS = [
    'div[role="article"][aria-posinset]',
    'div[role="feed"] > div > div[role="article"]',
]


async def human_scroll(page: Page, scrolls: int = 5, step_pause: float = 1.5,
                       pause_range: tuple[float, float] | None = None):
    """Scroll giống người đọc: random distance + step count, pause ngẫu nhiên,
    10% xác suất scroll ngược lại (đọc kỹ).
    pause_range: nếu cung cấp (lo, hi) giây → dùng random.uniform(lo, hi)
                 thay vì step_pause..step_pause*2."""
    for _ in range(scrolls):
        dist = random.randint(1200, 2000)
        steps = random.randint(3, 6)
        step_dist = dist // steps
        for _ in range(steps):
            await page.mouse.wheel(0, step_dist)
            await asyncio.sleep(random.uniform(0.06, 0.18))
        if pause_range:
            await asyncio.sleep(random.uniform(*pause_range))
        else:
            await asyncio.sleep(random.uniform(step_pause, step_pause * 2))
        if random.random() < 0.1:
            await page.mouse.wheel(0, -random.randint(300, 800))
            await asyncio.sleep(random.uniform(1.0, 2.0))


async def _try_expand_see_more(art) -> bool:
    for label in ("Xem thêm", "See more"):
        try:
            # chỉ tìm trong khối nội dung bài đăng (không nhầm comment)
            body = art.locator('div[data-ad-preview="message"]').first
            if await body.count() == 0:
                body = art  # fallback
            btn = body.get_by_text(label, exact=True)
            if await btn.count() > 0:
                await btn.first.click(timeout=2000)
                return True
        except Exception:
            continue
    return False


async def extract_posts_from_feed(page: Page, max_posts: int = 20,
                                  scrolls: int = 5, step_pause: float = 1.5) -> list[dict]:
    """Scroll group feed, extract list {post_id, post_url, text}.
    Tự động click 'Xem thêm'/'See more' nếu bài bị cắt để đọc text đầy đủ.
    Best-effort — selector có thể gãy khi FB đổi UI."""
    seen_ids = set()
    results = []

    for i in range(scrolls + 1):
        articles = []
        for sel in GROUP_POST_CONTAINER_SELECTORS:
            try:
                loc = page.locator(sel)
                if await loc.count() > 0:
                    articles = await loc.all()
                    break
            except Exception:
                continue

        for art in articles:
            if len(results) >= max_posts:
                break
            try:
                href = await art.evaluate("""el => {
                    const a = el.querySelector('a[href*="/posts/"], a[href*="permalink"]');
                    return a ? a.href : null;
                }""")
                if not href:
                    continue
                # Hỗ trợ cả pfbid (URL FB mới) — không chỉ số thuần
                m = re.search(r'/(?:posts|permalink)/([0-9a-zA-Z_-]+)', href)
                if not m:
                    continue
                post_id = m.group(1)
                if post_id in seen_ids:
                    continue
                seen_ids.add(post_id)

                # Extract text lần đầu (chỉ lấy ~500 chars để nhanh)
                text = await art.evaluate("""el => {
                    const divs = el.querySelectorAll('div[dir="auto"]');
                    let t = '';
                    for (const d of divs) {
                        t += (d.innerText || '') + ' ';
                        if (t.length > 500) break;
                    }
                    return t.trim();
                }""")

                # MỚI: nếu text ngắn (< 600 chars) → có thể bị cắt bởi "Xem thêm"
                # → click để đọc đầy đủ. KHÔNG dùng step_pause (4–8s) — chỉ sleep ngắn cho DOM update.
                if text and len(text) < 600:
                    if await _try_expand_see_more(art):
                        await asyncio.sleep(random.uniform(0.5, 1.5))
                        text2 = await art.evaluate("""el => {
                            const divs = el.querySelectorAll('div[dir="auto"]');
                            let t = '';
                            for (const d of divs) {
                                t += (d.innerText || '') + ' ';
                                if (t.length > 3000) break;
                            }
                            return t.trim();
                        }""")
                        if text2 and len(text2) > len(text):
                            text = text2

                if not text:
                    continue

                results.append({
                    "post_id": post_id,
                    "post_url": href.split("?")[0],
                    "text": text,
                })
            except Exception:
                continue

        if len(results) >= max_posts or i >= scrolls:
            break
        await human_scroll(page, scrolls=1, step_pause=step_pause)

    return results

# ══════════════════════════════════════════════════════════════
# NEWSFEED — parse like / time, extract posts
# ══════════════════════════════════════════════════════════════
def parse_like_count(text: str) -> int:
    """'1.2K'→1200, '500'→500, '1,2K'→1200, '2M'→2000000, '1.234'→1234, '1,234'→1234.
    Không parse được → 0 (không raise)."""
    if not text:
        return 0
    m = re.search(r'(\d[\d.,]*)\s*([KkMm]?)', text)
    if not m:
        return 0
    num_str = m.group(1)
    unit = m.group(2).upper()
    try:
        if unit:
            num = float(num_str.replace(',', '.'))
            if unit == 'K':
                return int(num * 1000)
            if unit == 'M':
                return int(num * 1000000)
        digits = re.sub(r'[.,]', '', num_str)
        return int(digits) if digits.isdigit() else 0
    except (ValueError, TypeError):
        return 0

def parse_time_ago(text: str) -> int | None:
    """Trả số phút ước tính. None = không rõ / quá cũ (skip luôn)."""
    if not text:
        return None
    t = text.lower().strip()
    if 'vừa xong' in t or 'just now' in t:
        return 0
    if 'hôm qua' in t or 'yesterday' in t:
        return None
    if re.search(r'thứ\s+\w+|monday|tuesday|wednesday|thursday|friday|saturday|sunday', t):
        return None
    m = re.search(r'(\d+)\s*(giây|phút|giờ|ngày|tuần|tháng|năm|second|minute|hour|day|week|month|year)', t)
    if not m:
        return None
    num = int(m.group(1))
    unit = m.group(2)
    if unit in ('giây', 'second'):
        return max(0, num // 60)
    if unit in ('phút', 'minute'):
        return num
    if unit in ('giờ', 'hour'):
        return num * 60
    if unit in ('ngày', 'day'):
        return num * 1440
    return None  # tuần/tháng/năm → quá cũ


async def extract_posts_from_newfeed(page: Page, max_posts: int = 15) -> list[dict]:
    """Extract posts từ newfeed: post_id, post_url, text, like_count, time_ago_min.
    Best-effort — selector newfeed có thể khác group feed, cần test thực tế."""
    results = []
    seen_ids = set()

    articles = []
    for sel in GROUP_POST_CONTAINER_SELECTORS:
        try:
            loc = page.locator(sel)
            if await loc.count() > 0:
                articles = await loc.all()
                break
        except Exception:
            continue

    for art in articles:
        if len(results) >= max_posts:
            break
        try:
            href = await art.evaluate("""el => {
                const a = el.querySelector('a[href*="/posts/"], a[href*="permalink"], a[href*="/reel/"]');
                return a ? a.href : null;
            }""")
            if not href:
                continue
            m = re.search(r'/(?:posts|permalink|reel)/([0-9a-zA-Z_-]+)', href)
            if not m:
                continue
            post_id = m.group(1)
            if post_id in seen_ids:
                continue
            seen_ids.add(post_id)

            text = await art.evaluate("""el => {
                const divs = el.querySelectorAll('div[dir="auto"]');
                let t = '';
                for (const d of divs) {
                    t += (d.innerText || '') + ' ';
                    if (t.length > 1000) break;
                }
                return t.trim();
            }""")

            like_text = await art.evaluate("""el => {
                const spans = el.querySelectorAll('span[aria-label]');
                for (const s of spans) {
                    const label = s.getAttribute('aria-label') || '';
                    // Chỉ match aria-label CÓ SỐ (tránh nút "Thích" của FB)
                    if (/\\d/.test(label) && /like|thích|reaction/i.test(label)) return label;
                }
                return '';
            }""")

            time_text = await art.evaluate("""el => {
                const links = el.querySelectorAll('a[href*="/posts/"], a[href*="permalink"], a[href*="/reel/"]');
                for (const a of links) {
                    const text = (a.innerText || '').trim();
                    if (/phút|giờ|ngày|tuần|tháng|năm|vừa xong|hôm qua|thứ/i.test(text)) return text;
                }
                return '';
            }""")

            results.append({
                "post_id": post_id,
                "post_url": href.split("?")[0],
                "text": text,
                "like_count": parse_like_count(like_text),
                "time_ago_min": parse_time_ago(time_text),
            })
        except Exception:
            continue

    return results