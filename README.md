# FB Comment Tool v2

Code theo `fbtool.md`, với hai thay đổi:
- **Không dùng Camoufox, không giả fingerprint.** Trình duyệt là Playwright Firefox thường (`BROWSER_ENGINE = "firefox"`).
  Muốn dùng Edge/Chrome đã cài sẵn trên máy: `"BROWSER_ENGINE": "chromium", "BROWSER_CHANNEL": "msedge"` trong config.json.
- Fallback mbasic ở mục 2 không làm (tùy chọn trong md, và mbasic không còn ổn định).

## Chạy thử (dev)

```bat
run_dev.bat
```
Lần đầu sẽ tạo `.venv`, cài thư viện và tải Firefox của Playwright. Dashboard mở ở http://127.0.0.1:8765.

Lần đầu mọi acc ở trạng thái `no_profile` → bấm **[Fix]** từng acc → cửa sổ trình duyệt của profile đó mở ra,
đăng nhập Facebook bằng tay, xong thì **đóng tab đó** → tool tự kiểm tra trùng acc + chạy health check.
Điền `profile_url` của từng acc trong nút ⚙ để dùng check chéo (16.3).

## Build EXE

```bat
build.bat
```
→ `dist\FBCommentTool.exe`. Script set `PLAYWRIGHT_BROWSERS_PATH=0` để Firefox được bundle vào EXE (dung lượng ~150–250MB).
Nhớ test EXE trên một máy sạch trước khi dùng thật (mục 10.4). Đặt `app.ico` vào thư mục dự án nếu muốn icon riêng.

## Dữ liệu

Tất cả nằm ở `%APPDATA%\FBCommentTool\` (DB, profiles, screenshots, logs, config.json). Nút "Export data" zip ra Desktop.

## Cấu trúc

| File | Nội dung |
|---|---|
| `main.py` | FastAPI + API + single-instance + tray + graceful shutdown (15.3) |
| `config.py` | Mặc định + override `config.json`, cấu hình per-account (13) |
| `database.py` | SQLite: jobs, accounts_status, events, health_checks, cross_checks; recovery (15.1) |
| `browser_manager.py` | 1 persistent context / acc, profile cố định, không tự tạo profile (16.4) |
| `worker.py` | comment_queue + bg_queue + page_lock / acc, comment job, retry, uncertain, tắt acc (12, 15, 16.1), scheduler |
| `health_checker.py` | health check, 2 lần liên tiếp mới chốt restricted (3, 13, 16.2) |
| `visibility_checker.py` | ghosting check + check chéo (2, 16.3) |
| `login_window.py` | nút [Fix] |
| `fb_actions.py` | selector + thao tác trang FB — **FB đổi giao diện thì sửa ở đây** |
| `static/index.html` | dashboard |

Các chuỗi nhận diện hạn chế (`RESTRICTION_PATTERNS`...) chỉnh được trong `config.json` mà không cần build lại.

## Mặc định HOST

`HOST = 127.0.0.1` — chỉ máy này mở được dashboard. API **không có đăng nhập**, nên nếu đổi sang `0.0.0.0`
để dùng trong mạng LAN thì ai cùng mạng cũng gửi được job.
