# FB Comment Tool v3

Ứng dụng Windows dán comment viết sẵn lên Facebook qua nhiều tài khoản, mỗi tài khoản một profile Camoufox cố định.
Giao diện cửa sổ Windows thuần (Tkinter/ttk), chạy nền ở khay hệ thống, cài bằng bộ cài.

## Cài đặt (người dùng)

Chạy `FBCommentTool-Setup.exe`. Bộ cài hỏi:
- **Cài cho mọi người dùng** — vào `Program Files`, cần quyền Administrator.
- **Chỉ cài cho tôi** — vào `%LOCALAPPDATA%\Programs`, không cần quyền Administrator.

Tùy chọn: biểu tượng Desktop, khởi động cùng Windows (chạy ẩn ở khay). Lần đầu mở app cần mạng để tải Camoufox.
Bấm X chỉ thu app xuống khay hệ thống (job vẫn chạy); thoát hẳn bằng chuột phải icon khay → Thoát.
Gỡ cài đặt trong Settings → Apps; bộ gỡ hỏi có xóa luôn dữ liệu (`%APPDATA%\FBCommentTool`) không.

Lần đầu mọi acc ở trạng thái "Chưa đăng nhập" → chọn acc → **Fix (đăng nhập)** → đăng nhập Facebook trong cửa sổ
trình duyệt vừa mở rồi **đóng tab (hoặc cửa sổ) đó** → tool tự kiểm tra (gồm kiểm tra trùng tài khoản FB)
và lấy tên Facebook làm tên hiển thị. Đổi tên tự đặt hoặc điền link trang cá nhân (cho kiểm tra chéo) trong **Cấu hình**.

Gửi comment: tick 1 hoặc nhiều tài khoản ("Tất cả"), dán link + nội dung → mỗi tài khoản 1 job.
Link nhận cả bài viết (nhóm / trang / cá nhân) và reel (`facebook.com/reel/...`, `fb.watch/...`); với reel tool tự bấm
nút Bình luận ở thanh bên video để mở khung comment.
Trước khi bấm gửi, tool kiểm tra ô nhập phải khớp đúng nội dung (không thiếu, không bị nhân đôi); không khớp thì xóa ô và báo lỗi.
Mở thư mục dữ liệu: chuột phải icon khay hệ thống.

Kiểm tra comment: sau khi đăng, tool lấy **comment_id** (từ phản hồi của Facebook, dự phòng từ link trên trang) và
link `...?comment_id=...`. Từ phút thứ `VERIFY_AFTER_MINUTES` (10), các acc **khác** bốc ngẫu nhiên comment để kiểm tra
(mỗi acc ~`CHECKS_PER_HOUR_PER_ACC`/giờ, comment chờ càng lâu càng dễ được bốc, 1 acc không kiểm tra 1 comment 2 lần,
chủ comment không tự kiểm tra). Mở đúng comment theo ID nên không nhầm với comment cùng nội dung của acc khác.
1 acc khác thấy → Hiển thị; `HIDDEN_CONFIRMATIONS` (2) acc khác không thấy → Bị ẩn; mới 1 acc → Nghi bị ẩn.
Quá `VERIFY_DEADLINE_MINUTES` (120) chưa ai bốc thì giao ngay; không còn acc khác thì chủ tự kiểm tra (chỉ biết còn / bị xóa).
Mỗi comment tối đa 2 ảnh (ảnh đầu + ảnh bằng chứng khi phát hiện bị ẩn), lưu JPEG.

Dữ liệu chỉ giữ `DATA_RETENTION_HOURS` (24) giờ: mỗi giờ tool xóa job đã xong, lịch sử kiểm tra, nhật ký và ảnh quá hạn
(giữ job còn chờ / đang chạy và ảnh bằng chứng của acc đang bị chặn), rồi thu gọn file DB.

Tiết kiệm RAM: trình duyệt của mỗi tài khoản chỉ mở khi có việc (job, kiểm tra, Fix) và tự đóng sau
`BROWSER_IDLE_CLOSE_MINUTES` phút rảnh (mặc định 3; đặt 0 trong config.json để luôn mở).

## Build (Git Bash)

Cần: Python ≥ 3.11, GNU make (`winget install ezwinports.make`), Git Bash. Inno Setup 6 tự cài qua winget nếu thiếu.

```bash
make            # = make installer → dist/installer/FBCommentTool-Setup.exe + .sha256
make dev        # chạy bản dev, tự nâng thư viện + Camoufox lên bản mới nhất
make exe        # chỉ build thư mục app dist/FBCommentTool/
make selftest   # kiểm tra bản build mở được Camoufox (log: %APPDATA%\FBCommentTool\logs\selftest.txt)
make clean      # xóa build/ dist/   ·   make distclean: xóa cả .venv/
```

`make` tự kiểm tra môi trường bằng `tools/check_env.py`: Python, `.venv`, pip, các gói trong `requirements.txt`
(chỉ cài / nâng gói thiếu hoặc thấp hơn yêu cầu) và bản Camoufox tương ứng.

- App build dạng thư mục (PyInstaller onedir): mở nhanh, không giải nén ra thư mục tạm mỗi lần chạy.
- Không đóng gói binary Camoufox: app tự tải / cập nhật vào `%LOCALAPPDATA%\camoufox` khi mở → bộ cài nhỏ hơn.
- Bản build kèm `seed.db` (DB đã tạo sẵn schema), lần đầu chạy được chép ra `%APPDATA%\FBCommentTool\`.

## Tự cập nhật

Khi mở app (và mỗi `UPDATE_CHECK_HOURS` giờ), app kiểm tra GitHub Release mới nhất của `UPDATE_REPO`.
Có bản mới hơn → tải `FBCommentTool-Setup.exe`, so SHA-256 với file `.sha256`, tự thoát, chạy bộ cài im lặng
đúng chế độ đã cài (cho mọi user thì Windows hỏi quyền Administrator) rồi mở lại app.
Đang có job chạy thì đợi tới khi rảnh, hoặc bấm **Cập nhật lên …** trên thanh công cụ.

Phát hành bản mới:
1. Tăng `__version__` trong `fbtool/__init__.py`, commit.
2. `make release` (cần `gh` CLI đã đăng nhập) — build, tạo Release `vX.Y.Z` kèm bộ cài và file `.sha256`.

Repo phải public (hoặc đổi `UPDATE_REPO` trong config.json). Tắt tự cập nhật: `"AUTO_UPDATE": false`.

## Cấu trúc

```
main.py                   điểm vào (dev + PyInstaller)
fbtool/
  __init__.py             __version__
  app.py                  khởi động: tham số dòng lệnh, 1 bản duy nhất, core + cửa sổ
  config.py               đường dẫn, mặc định + config.json, cấu hình từng acc
  winutil.py              Windows: mutex 1 bản, DPI, mở thư mục / link, chế độ cài
  selftest.py             --selftest
  core/                   chạy trên 1 event loop asyncio ở luồng nền
    runtime.py            vòng đời core: khởi động, cập nhật, tải Camoufox, tắt êm
    service.py            thao tác nghiệp vụ UI gọi (tạo job, fix, cấu hình acc...)
    manager.py            queue + worker + scheduler từng acc, comment job, retry, uncertain
    browser.py            1 persistent context Camoufox / acc, đảm bảo binary
    health.py             health check, 2 lần liên tiếp mới chốt hạn chế, chống trùng tài khoản FB
    visibility.py         phát hiện ghosting + check chéo
    login.py              nút Fix
    fb.py                 selector + thao tác trang FB — FB đổi giao diện thì sửa ở đây
    db.py                 SQLite, seed, migration (user_version), recovery, dọn dữ liệu cũ
    events.py             nhật ký (DB + file log)
    updater.py            tự cập nhật qua bộ cài
  ui/                     Tkinter/ttk, luồng chính; chỉ đọc DB + gửi tác vụ sang core
    main_window.py        cửa sổ chính, vòng làm mới, thoát
    accounts.py jobs.py compose.py log.py   các khu vực
    dialogs.py            cấu hình, thêm acc, lịch sử, chi tiết job, xem ảnh
    tray.py common.py     khay hệ thống, theme + tiện ích
installer/fbtool.iss      bộ cài Inno Setup
fbtool.spec               PyInstaller
tools/                    check_env.py, make_icon.py, iscc.sh
assets/app.ico
```

Các chuỗi nhận diện hạn chế (`RESTRICTION_PATTERNS`...) chỉnh được trong `config.json` không cần build lại.
`config.json` chỉ lưu phần khác mặc định.
