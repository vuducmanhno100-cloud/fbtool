"""Hộp thoại: cấu hình acc, thêm acc, lịch sử, chi tiết job, xem ảnh."""
import os
import tkinter as tk
from tkinter import messagebox, ttk

from .. import config, winutil
from .common import JOB_LABEL, STATUS_LABEL, VIS_LABEL, scrolled_tree, set_icon


class _Dialog(tk.Toplevel):
    def __init__(self, parent, title, modal=True):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        set_icon(self)
        self.transient(parent)
        self.bind("<Escape>", lambda _e: self.destroy())
        self.body = ttk.Frame(self, padding=14)
        self.body.pack(fill="both", expand=True)
        self._modal = modal

    def present(self):
        self.update_idletasks()
        p = self.master.winfo_toplevel()
        x = p.winfo_rootx() + max(0, (p.winfo_width() - self.winfo_reqwidth()) // 2)
        y = p.winfo_rooty() + max(0, (p.winfo_height() - self.winfo_reqheight()) // 3)
        self.geometry(f"+{x}+{y}")
        self.deiconify()
        if self._modal:
            self.grab_set()
        self.focus_set()


class AddAccountDialog(_Dialog):
    def __init__(self, parent, on_submit):
        super().__init__(parent, "Thêm tài khoản")
        self.on_submit = on_submit
        b = self.body
        ttk.Label(b, text="Tên hiển thị (bỏ trống = tự lấy tên Facebook sau khi đăng nhập):").grid(
            row=0, column=0, sticky="w")
        self.name = ttk.Entry(b, width=50)
        self.name.grid(row=1, column=0, sticky="we", pady=(2, 10))
        ttk.Label(b, text="Link trang cá nhân (dùng để acc khác kiểm tra chéo, có thể bỏ trống):").grid(
            row=2, column=0, sticky="w")
        self.url = ttk.Entry(b, width=50)
        self.url.grid(row=3, column=0, sticky="we", pady=(2, 12))
        bar = ttk.Frame(b)
        bar.grid(row=4, column=0, sticky="e")
        ttk.Button(bar, text="Thêm", command=self._ok, default="active").pack(side="left", padx=4)
        ttk.Button(bar, text="Hủy", command=self.destroy).pack(side="left")
        self.bind("<Return>", lambda _e: self._ok())
        self.present()
        self.name.focus_set()

    def _ok(self):
        self.on_submit(self.name.get().strip(), self.url.get().strip(), self)


class SettingsDialog(_Dialog):
    def __init__(self, parent, acc_row: dict, on_save, on_delete):
        acc = acc_row["account"]
        super().__init__(parent, f"Cấu hình — {acc_row['label']}")
        self.acc, self.on_save, self.on_delete = acc, on_save, on_delete
        hc = acc_row["health_config"]
        b = self.body
        self.name = tk.StringVar(value=acc_row.get("display_name", ""))
        self.enabled = tk.BooleanVar(value=hc["enabled"])
        self.interval = tk.IntVar(value=hc["interval_minutes"])
        self.prejob = tk.IntVar(value=hc["check_before_job_if_older_than_minutes"])
        self.steps = {s: tk.BooleanVar(value=s in hc["steps"]) for s in config.HEALTH_STEPS}
        self.url = tk.StringVar(value=acc_row.get("profile_url", ""))

        ttk.Label(b, text="Tên hiển thị:").grid(row=0, column=0, sticky="w")
        ttk.Entry(b, textvariable=self.name, width=40).grid(row=0, column=1, sticky="we", pady=3)
        fb_name = acc_row.get("fb_name") or "chưa lấy được"
        ttk.Label(b, text=f"Bỏ trống = dùng tên Facebook ({fb_name}) · mã thư mục: {acc}",
                  style="Muted.TLabel").grid(row=1, column=1, sticky="w", pady=(0, 10))
        ttk.Checkbutton(b, text="Tự động kiểm tra định kỳ", variable=self.enabled).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(0, 8))
        ttk.Label(b, text="Chu kỳ (phút, ≥ 30):").grid(row=3, column=0, sticky="w")
        ttk.Spinbox(b, from_=30, to=100000, increment=30, textvariable=self.interval, width=10).grid(
            row=3, column=1, sticky="w", pady=3)
        ttk.Label(b, text="Check trước job nếu lần check cũ hơn (phút):").grid(row=4, column=0, sticky="w")
        ttk.Spinbox(b, from_=0, to=100000, increment=60, textvariable=self.prejob, width=10).grid(
            row=4, column=1, sticky="w", pady=3)
        ttk.Label(b, text="Bước check định kỳ:").grid(row=5, column=0, sticky="nw", pady=(6, 0))
        steps = ttk.Frame(b)
        steps.grid(row=5, column=1, sticky="w", pady=(6, 0))
        for s, v in self.steps.items():
            ttk.Checkbutton(steps, text=s, variable=v).pack(side="left", padx=(0, 10))
        ttk.Label(b, text="Link trang cá nhân:").grid(row=6, column=0, sticky="w", pady=(10, 0))
        ttk.Entry(b, textvariable=self.url, width=52).grid(row=6, column=1, sticky="we", pady=(10, 0))

        bar = ttk.Frame(b)
        bar.grid(row=7, column=0, columnspan=2, sticky="we", pady=(16, 0))
        ttk.Button(bar, text="Xóa acc khỏi tool…", command=self._delete).pack(side="left")
        ttk.Button(bar, text="Hủy", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="Lưu", command=self._save, default="active").pack(side="right", padx=6)
        self.present()

    def _save(self):
        try:
            interval, prejob = int(self.interval.get()), int(self.prejob.get())
        except (tk.TclError, ValueError):
            messagebox.showwarning("Cấu hình", "Chu kỳ và số phút phải là số nguyên.", parent=self)
            return
        steps = [s for s, v in self.steps.items() if v.get()]
        self.on_save(self.acc, dict(display_name=self.name.get(), enabled=self.enabled.get(), interval_minutes=interval,
                                    pre_job_minutes=prejob, steps=steps, profile_url=self.url.get()), self)

    def _delete(self):
        if not messagebox.askyesno("Xóa tài khoản", "Xóa tài khoản này khỏi tool? Job đang chờ sẽ bị hủy.", parent=self):
            return
        keep = messagebox.askyesno("Xóa tài khoản", "Giữ lại thư mục profile (phiên đăng nhập) để dùng lại sau?",
                                   parent=self)
        self.on_delete(self.acc, keep, self)


class ImageViewer(_Dialog):
    MAX_W, MAX_H = 1280, 820

    def __init__(self, parent, filename: str):
        super().__init__(parent, filename, modal=False)
        path = os.path.join(config.SCREENSHOTS_DIR, os.path.basename(filename))
        if not os.path.exists(path):
            self.destroy()
            messagebox.showinfo("Ảnh chụp", "Ảnh không còn (dữ liệu quá DATA_RETENTION_HOURS giờ đã được dọn).",
                                parent=parent)
            return
        from PIL import Image, ImageTk  # Tk tự đọc được PNG nhưng không đọc được JPEG
        with Image.open(path) as im:
            full = im.size
            # vừa màn hình (chừa chỗ cho thanh nút + taskbar)
            im.thumbnail((min(self.MAX_W, int(self.winfo_screenwidth() * 0.85)),
                          min(self.MAX_H, int(self.winfo_screenheight() * 0.75))))
            self.img = ImageTk.PhotoImage(im)
        factor = full[0] / self.img.width()
        ttk.Label(self.body, image=self.img).pack()
        bar = ttk.Frame(self.body)
        bar.pack(fill="x", pady=(8, 0))
        if factor > 1.01:
            ttk.Label(bar, text=f"thu nhỏ còn {100 / factor:.0f}%", style="Muted.TLabel").pack(side="left")
        ttk.Button(bar, text="Đóng", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="Mở bằng app xem ảnh", command=lambda: winutil.open_path(path)).pack(side="right", padx=6)
        self.present()


class HistoryDialog(_Dialog):
    def __init__(self, parent, name: str, health_rows: list, cross_rows: list, labels: dict):
        super().__init__(parent, f"Lịch sử — {name}", modal=False)
        self.geometry("980x520")
        nb = ttk.Notebook(self.body)
        nb.pack(fill="both", expand=True)
        h = scrolled_tree(nb, [("t", "Lúc", 150, "w"), ("trig", "Kích hoạt", 100, "w"), ("res", "Kết quả", 130, "w"),
                               ("step", "Bước", 100, "w"), ("ev", "Bằng chứng", 400, "w")], height=14)
        for r in health_rows:
            h.insert("", "end", iid=f"h{r['id']}", values=(
                r["started_at"], r["trigger"], STATUS_LABEL.get(r["result"], r["result"]), r["step_failed"] or "",
                (r["evidence_text"] or "")[:200] + ("  [ảnh]" if r["screenshot"] else "")))
        nb.add(h.container, text="Health check")
        c = scrolled_tree(nb, [("t", "Lúc", 150, "w"), ("pair", "Acc kiểm tra → acc", 260, "w"), ("p", "Profile", 160, "w"),
                               ("c", "Comment", 300, "w")], height=14)
        for r in cross_rows:
            c.insert("", "end", iid=f"c{r['id']}", values=(
                r["created_at"], f"{labels.get(r['checker'], r['checker'])} → {labels.get(r['target'], r['target'])}", r["profile_result"],
                (r["comment_result"] or "") + ("  [ảnh]" if r["screenshot"] else "")))
        nb.add(c.container, text="Check chéo")
        shots = {f"h{r['id']}": r["screenshot"] for r in health_rows} | {f"c{r['id']}": r["screenshot"] for r in cross_rows}

        def open_shot(tree):
            sel = tree.selection()
            if sel and shots.get(sel[0]):
                ImageViewer(self, shots[sel[0]])
        h.bind("<Double-1>", lambda _e: open_shot(h))
        c.bind("<Double-1>", lambda _e: open_shot(c))
        ttk.Label(self.body, text="Bấm đúp vào dòng có [ảnh] để xem ảnh chụp.", style="Muted.TLabel").pack(
            anchor="w", pady=(6, 0))
        self.present()


class JobDetailDialog(_Dialog):
    def __init__(self, parent, job: dict, labels: dict, checks: list[dict]):
        super().__init__(parent, f"Job #{job['id']}", modal=False)
        rows = [
            ("Tài khoản", labels.get(job["account"], job["account"])), ("Trạng thái", JOB_LABEL.get(job["status"], job["status"])),
            ("Hiển thị", VIS_LABEL.get(job["visibility"], job["visibility"])
             + (f" (bởi {labels.get(job['visibility_checked_by'], job['visibility_checked_by'])})"
                if job["visibility_checked_by"] else "")),
            ("Tạo lúc", job["created_at"]), ("Bắt đầu", job["started_at"] or "—"),
            ("Kết thúc", job["finished_at"] or "—"), ("Kiểm tra lại lúc", job.get("verify_at") or "—"),
            ("Lần thử lại", job["attempts"]), ("Comment ID", job.get("comment_id") or "chưa lấy được"),
            ("Các lần kiểm tra", "\n".join(
                f"{c['checked_at'][11:16]} · {labels.get(c['checker'], c['checker'])}: "
                f"{VIS_LABEL.get(c['result'], c['result'])}{'' if c['method'] == 'id' else ' (theo nội dung)'}"
                + (f" — {c['note']}" if c["note"] else "") for c in checks) or "chưa có"),
            ("Bước / lỗi", job["step"] or job["error"] or "—"),
        ]
        for i, (k, v) in enumerate(rows):
            ttk.Label(self.body, text=k + ":", style="Muted.TLabel").grid(row=i, column=0, sticky="nw", padx=(0, 10))
            ttk.Label(self.body, text=str(v), wraplength=560).grid(row=i, column=1, sticky="w")
        n = len(rows)
        ttk.Label(self.body, text="Bài / reel:", style="Muted.TLabel").grid(row=n, column=0, sticky="nw", padx=(0, 10))
        link = ttk.Label(self.body, text=job["post_url"], style="Info.TLabel", cursor="hand2", wraplength=560)
        link.grid(row=n, column=1, sticky="w")
        link.bind("<Button-1>", lambda _e: winutil.open_url(job["post_url"]))
        ttk.Label(self.body, text="Nội dung:", style="Muted.TLabel").grid(row=n + 1, column=0, sticky="nw",
                                                                          padx=(0, 10), pady=(6, 0))
        txt = tk.Text(self.body, width=70, height=8, wrap="word", relief="solid", borderwidth=1, font="TkTextFont")
        txt.insert("1.0", job["comment_text"])
        txt.configure(state="disabled")
        txt.grid(row=n + 1, column=1, sticky="we", pady=(6, 0))
        bar = ttk.Frame(self.body)
        bar.grid(row=n + 2, column=0, columnspan=2, sticky="e", pady=(10, 0))
        if job["comment_permalink"]:
            ttk.Button(bar, text="Mở comment", command=lambda: winutil.open_url(job["comment_permalink"])).pack(
                side="left", padx=4)
        if job["screenshot"]:
            ttk.Button(bar, text="Xem ảnh", command=lambda: ImageViewer(self, job["screenshot"])).pack(side="left", padx=4)
        ttk.Button(bar, text="Đóng", command=self.destroy).pack(side="left", padx=4)
        self.present()
