# FB Comment Tool v2

Dán comment viết sẵn lên Facebook qua nhiều tài khoản, mỗi tài khoản một profile Camoufox cố định.
Dashboard: http://127.0.0.1:8765

## Chạy dev

```bat
run_dev.bat
```
Mỗi lần chạy, `tools\check_env.bat latest` kiểm tra Python (≥ 3.11, thiếu thì cài qua winget), `.venv`, pip,
các gói trong `requirements.txt` (nâng lên bản mới nhất cho phép) và bản Camoufox tương ứng.

Lần đầu mọi acc ở trạng thái `no_profile` → bấm **[Fix]** → cửa sổ trình duyệt của profile mở ra,
đăng nhập Facebook bằng tay rồi **đóng tab đó** → tool chạy health check (gồm kiểm tra trùng tài khoản FB).
Điền `profile_url` của từng acc trong nút ⚙ để dùng check chéo.

## Build EXE

```bat
build.bat
```
Tự xin quyền Administrator, kiểm tra môi trường (chỉ cài / update gói thiếu hoặc thấp hơn yêu cầu),
tạo `build\seed.db`, build `dist\FBCommentTool.exe` + `dist\FBCommentTool.exe.sha256`, rồi chạy selftest.

- EXE **không** chứa binary Camoufox: lần đầu mở app sẽ tự tải về `%LOCALAPPDATA%\camoufox` (cần mạng),
  các lần sau chỉ kiểm tra. Nhờ vậy EXE nhỏ, khởi động nhanh và cập nhật Camoufox không cần build lại.
- EXE có nhúng `seed.db` (DB đã tạo sẵn schema), lần đầu chạy được chép ra `%APPDATA%\FBCommentTool\`.
  DB làm việc luôn nằm ở APPDATA vì file bên trong EXE `--onefile` chỉ là bản tạm, bị xóa khi thoát.

## Tự cập nhật

Khi mở app (và mỗi `UPDATE_CHECK_HOURS` giờ), EXE kiểm tra GitHub Release mới nhất của `UPDATE_REPO`.
Có bản mới hơn `APP_VERSION` → tải `FBCommentTool.exe`, so SHA-256 với `FBCommentTool.exe.sha256`, tự thoát,
thay file và mở lại. Đang có job chạy thì đợi tới khi rảnh (hoặc bấm **Cập nhật ngay** trên dashboard).

Phát hành bản mới:
1. Tăng `APP_VERSION` trong `version.py`, chạy `build.bat`.
2. Tạo GitHub Release tag `vX.Y.Z` (khớp `APP_VERSION`), đính kèm `dist\FBCommentTool.exe` và `dist\FBCommentTool.exe.sha256`.

Repo phải public (hoặc đổi `UPDATE_REPO` trong config.json). Tắt auto update: `"AUTO_UPDATE": false`.
Nếu EXE đặt trong thư mục cần quyền admin (vd `Program Files`), việc thay file có thể thất bại → xem `logs\update.log`.

## Dữ liệu

Tất cả ở `%APPDATA%\FBCommentTool\` (DB, profiles, screenshots, logs, config.json).
`config.json` chỉ lưu phần khác mặc định. Screenshot cũ hơn `SCREENSHOT_KEEP_DAYS`, event cũ hơn `EVENT_KEEP_DAYS` tự dọn.
Nút "Export data" zip ra Desktop (DB được sao lưu nhất quán bằng SQLite backup).

## Cấu trúc

| File | Nội dung |
|---|---|
| `main.py` | FastAPI + API + chống CSRF + single-instance (khóa file) + tray + graceful shutdown + selftest |
| `updater.py` | tự cập nhật EXE từ GitHub Releases (kiểm SHA-256) |
| `version.py` | `APP_VERSION` |
| `config.py` | mặc định + override `config.json`, cấu hình per-account |
| `database.py` | SQLite, seed DB, migration (`user_version`), recovery, dọn dữ liệu cũ |
| `browser_manager.py` | 1 persistent context / acc, đảm bảo / tải binary Camoufox |
| `worker.py` | comment_queue + bg_queue + page_lock / acc, comment job, retry, uncertain, scheduler |
| `health_checker.py` | health check, 2 lần liên tiếp mới chốt restricted, chống trùng tài khoản FB |
| `visibility_checker.py` | ghosting check + check chéo |
| `login_window.py` | nút [Fix] |
| `fb_actions.py` | selector + thao tác trang FB — **FB đổi giao diện thì sửa ở đây** |
| `static/index.html` | dashboard |
| `tools/check_env.bat` | kiểm tra / cài / update môi trường, dùng chung cho build.bat và run_dev.bat |

Các chuỗi nhận diện hạn chế (`RESTRICTION_PATTERNS`...) chỉnh được trong `config.json` không cần build lại.

## HOST

`HOST = 127.0.0.1` — chỉ máy này mở được dashboard. API không có đăng nhập; đổi sang `0.0.0.0` để dùng trong LAN
thì ai cùng mạng cũng gửi được job.
