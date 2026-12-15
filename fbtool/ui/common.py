"""Tiện ích dùng chung cho UI: theme, gọi tác vụ core bất đồng bộ, cập nhật Treeview không nhấp nháy."""
import sys
import tkinter as tk
from datetime import datetime
from tkinter import font as tkfont
from tkinter import messagebox, ttk

from .. import config
from ..core import events as ev
from ..core.service import ServiceError

COLORS = {
    "ok": "#1e7e34", "warn": "#9a6700", "err": "#c0392b", "muted": "#6b7280", "info": "#1f2937",
    "uncertain_bg": "#fff4d6", "blocked_bg": "#fdecea", "link": "#1a5fb4",
}
STATUS_LABEL = {
    "healthy": "Hoạt động", "unknown": "Chưa rõ", "checking": "Đang kiểm tra", "restricted": "Bị hạn chế",
    "group_restricted": "Hạn chế nhóm", "checkpoint": "Checkpoint", "logged_out": "Đã đăng xuất",
    "no_profile": "Chưa đăng nhập", "duplicate": "Trùng tài khoản",
}
JOB_LABEL = {"queued": "Chờ", "running": "Đang chạy", "done": "Đã đăng", "failed": "Lỗi",
             "uncertain": "Chưa chắc", "cancelled": "Đã hủy"}
VIS_LABEL = {"visible": "Hiển thị", "hidden": "Bị ẩn ⚠", "unverified": "Chưa kiểm tra được", "pending": "Chờ kiểm tra",
             "checking": "Đang kiểm tra", "suspect": "Nghi bị ẩn (chờ acc khác xác nhận)"}


def apply_theme(root: tk.Tk):
    style = ttk.Style(root)
    if "vista" in style.theme_names():
        style.theme_use("vista")
    elif "clam" in style.theme_names():
        style.theme_use("clam")
    family = "Segoe UI" if sys.platform == "win32" else None
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        f = tkfont.nametofont(name)
        if family:
            f.configure(family=family)
        f.configure(size=10)
    base = tkfont.nametofont("TkDefaultFont")
    rowh = int(base.metrics("linespace") * 1.6)
    style.configure("Treeview", rowheight=rowh)
    style.configure("Treeview.Heading", font=(family or base.cget("family"), 10, "bold"))
    style.configure("Title.TLabel", font=(family or base.cget("family"), 11, "bold"))
    style.configure("Muted.TLabel", foreground=COLORS["muted"])
    style.configure("Error.TLabel", foreground=COLORS["err"])
    style.configure("Info.TLabel", foreground=COLORS["link"])


def set_icon(win):
    if sys.platform == "win32":
        try:
            win.iconbitmap(default=config.resource_path("assets/app.ico"))
        except tk.TclError:
            pass


def ago(ts: str | None) -> str:
    if not ts:
        return "—"
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            d = (datetime.now() - datetime.strptime(ts, fmt)).total_seconds() / 60
            break
        except ValueError:
            continue
    else:
        return ts
    if d < 0:
        m = -d
        return f"{round(m)} phút nữa" if m < 60 else f"{m / 60:.1f} giờ nữa"
    if d < 1:
        return "vừa xong"
    if d < 60:
        return f"{round(d)} phút trước"
    return f"{d / 60:.1f} giờ trước" if d < 1440 else f"{round(d / 1440)} ngày trước"


def one_line(text: str, limit=120) -> str:
    s = " ⏎ ".join(l.strip() for l in (text or "").splitlines() if l.strip())
    return s if len(s) <= limit else s[: limit - 1] + "…"


class AsyncRunner:
    """Gửi coroutine sang core, gọi callback ở luồng UI khi xong (không chặn giao diện)."""

    def __init__(self, root: tk.Misc, runtime):
        self.root = root
        self.runtime = runtime

    def run(self, coro, on_ok=None, on_err=None, parent=None):
        fut = self.runtime.submit(coro)

        def poll():
            if not fut.done():
                self.root.after(50, poll)
                return
            try:
                result = fut.result()
            except Exception as e:
                if on_err and on_err(e):
                    return
                self.show_error(e, parent)
                return
            if on_ok:
                on_ok(result)
        self.root.after(50, poll)

    def show_error(self, e: Exception, parent=None):
        if not isinstance(e, ServiceError):
            ev.log.exception(f"lỗi tác vụ: {e}")
        messagebox.showerror("FB Comment Tool", str(e), parent=parent or self.root)


def sync_tree(tree: ttk.Treeview, rows: list[tuple[str, tuple, tuple]]):
    """Cập nhật Treeview tại chỗ: giữ dòng đang chọn và vị trí cuộn, chỉ sửa dòng thay đổi."""
    wanted = [r[0] for r in rows]
    wanted_set = set(wanted)
    for iid in tree.get_children():
        if iid not in wanted_set:
            tree.delete(iid)
    for idx, (iid, values, tags) in enumerate(rows):
        values = tuple("" if v is None else str(v) for v in values)
        if tree.exists(iid):
            cur = tuple(str(v) for v in tree.item(iid, "values"))
            if cur != values or tuple(tree.item(iid, "tags")) != tuple(tags):
                tree.item(iid, values=values, tags=tags)
            if tree.index(iid) != idx:
                tree.move(iid, "", idx)
        else:
            tree.insert("", idx, iid=iid, values=values, tags=tags)


def scrolled_tree(parent, columns: list[tuple[str, str, int, str]], height=8) -> ttk.Treeview:
    """columns: (id, tiêu đề, độ rộng, 'w'|'center'|'e'). Cột cuối tự giãn."""
    frame = ttk.Frame(parent)
    tree = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings", height=height, selectmode="browse")
    for i, (cid, title, width, anchor) in enumerate(columns):
        tree.heading(cid, text=title, anchor=anchor)
        tree.column(cid, width=width, minwidth=40, anchor=anchor, stretch=(i == len(columns) - 1))
    sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    tree.grid(row=0, column=0, sticky="nsew")
    sb.grid(row=0, column=1, sticky="ns")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    tree.container = frame
    return tree
