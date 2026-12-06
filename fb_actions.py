"""Thao tác trên trang Facebook dùng chung cho comment job / health / visibility.
Selector FB thay đổi thường xuyên → gom hết ở đây để sửa một chỗ."""
import asyncio
import os
import re
import time

from playwright.async_api import Page

import config

COMMENT_BOX_SELECTORS = [
    'div[role="textbox"][contenteditable="true"][aria-label*="comment" i]',
    'div[role="textbox"][contenteditable="true"][aria-label*="bình luận" i]',
    'div[role="textbox"][contenteditable="true"][aria-placeholder*="comment" i]',
    'div[role="textbox"][contenteditable="true"][aria-placeholder*="bình luận" i]',
    'form div[role="textbox"][contenteditable="true"]',
]

SORT_MENU_TEXTS = ["Most relevant", "Phù hợp nhất", "Top comments", "Bình luận hàng đầu"]
SORT_ALL_TEXTS = ["All comments", "Tất cả bình luận", "Newest", "Mới nhất"]


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def url_kind(url: str) -> str | None:
    u = url.lower()
    if "/checkpoint" in u:
        return "checkpoint"
    if "/login" in u or "login.php" in u:
        return "logged_out"
    return None


async def goto(page: Page, url: str):
    await page.goto(url, wait_until="domcontentloaded")
    try:
        await page.wait_for_load_state("networkidle", timeout=10_000)
    except Exception:
        pass  # FB hiếm khi idle hẳn; domcontentloaded là đủ


async def screenshot(page: Page, name: str) -> str | None:
    fn = f"{name}_{int(time.time())}.png"
    try:
        await page.screenshot(path=os.path.join(config.SCREENSHOTS_DIR, fn))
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
        if p.lower() in text:
            idx = text.find(p.lower())
            return text[max(0, idx - 40): idx + len(p) + 80]
    return None


async def find_comment_box(page: Page):
    timeout = config.get("ELEMENT_TIMEOUT_SECONDS") * 1000
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        for sel in COMMENT_BOX_SELECTORS:
            loc = page.locator(sel)
            if await loc.count() > 0:
                first = loc.first
                try:
                    await first.scroll_into_view_if_needed(timeout=3000)
                    if await first.is_visible():
                        return first
                except Exception:
                    continue
        await asyncio.sleep(1)
    return None


async def type_comment(page: Page, box, text: str):
    """Dán nội dung (insert_text ~ Ctrl+V). Xuống dòng dùng Shift+Enter để không submit."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line:
            await page.keyboard.insert_text(line)
        if i < len(lines) - 1:
            await page.keyboard.press("Shift+Enter")


async def box_contains(box, text: str) -> bool:
    try:
        return normalize(text) in normalize(await box.inner_text())
    except Exception:
        return False


async def switch_sort_all(page: Page) -> bool:
    """Đổi sort comment sang 'Tất cả bình luận' / 'Mới nhất' nếu có."""
    for t in SORT_MENU_TEXTS:
        btn = page.get_by_text(t, exact=True)
        try:
            if await btn.count() > 0 and await btn.first.is_visible():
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


# QUAN TRỌNG: bỏ qua mọi element nằm trong [contenteditable] (ô nhập comment/status)
# để không match nhầm text còn trong ô nhập khi Enter không gửi được (bug: báo done sai).
_FIND_JS = """
(needle) => {
  const norm = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
  const n = norm(needle);
  if (!n) return {found: false};
  const isEditable = (el) => !!(el && el.closest && el.closest('[contenteditable="true"]'));
  let best = null;
  for (const el of document.querySelectorAll('div[dir="auto"], span[dir="auto"]')) {
    if (isEditable(el)) continue;
    if (norm(el.innerText).includes(n)) {
      if (!best || el.innerText.length < best.innerText.length) best = el;
    }
  }
  if (!best) return {found: false};
  let link = null;
  let node = best;
  for (let i = 0; node && i < 15; i++, node = node.parentElement) {
    const a = node.querySelector && node.querySelector('a[href*="comment_id"]');
    if (a) { link = a.href; break; }
  }
  return {found: true, permalink: link};
}
"""


async def find_comment_text(page: Page, text: str, scrolls: int = 6) -> dict:
    """Scroll + tìm comment_text (đã chuẩn hóa). Trả về {found, permalink}.
    Bỏ qua contenteditable → không đếm nhầm text còn trong ô nhập."""
    needle = normalize(text)[:120]
    for i in range(scrolls + 1):
        try:
            r = await page.evaluate(_FIND_JS, needle)
            if r.get("found"):
                return r
        except Exception:
            pass
        if i < scrolls:
            await page.mouse.wheel(0, 1500)
            await asyncio.sleep(1.5)
    return {"found": False, "permalink": None}


async def content_unavailable(page: Page) -> str | None:
    return find_pattern(await body_text(page), config.get("CONTENT_UNAVAILABLE_PATTERNS"))


async def needs_join_group(page: Page) -> bool:
    text = await body_text(page)
    has_join = find_pattern(text, config.get("JOIN_GROUP_PATTERNS")) is not None
    has_box = await page.locator('div[role="textbox"][contenteditable="true"]').count() > 0
    return has_join and not has_box