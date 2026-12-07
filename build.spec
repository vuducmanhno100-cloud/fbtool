# PyInstaller spec — chạy qua build.bat (build.bat tạo build/seed.db trước).
# Không đóng gói binary Camoufox: app tự tải / cập nhật vào cache khi mở → EXE nhỏ, khởi động nhanh.
import os
from PyInstaller.utils.hooks import collect_all

if not os.path.exists("build/seed.db"):
    raise SystemExit("Thiếu build/seed.db — chạy build.bat thay vì gọi pyinstaller trực tiếp")

datas = [("static", "static"), ("build/seed.db", ".")]
binaries = []
hiddenimports = [
    "PIL.Image", "PIL.ImageDraw", "tray",
    "config", "database", "event_logger", "browser_manager", "worker", "health_checker",
    "visibility_checker", "fb_actions", "login_window", "updater", "version",
]
if os.path.exists("app.ico"):
    datas.append(("app.ico", "."))

# Camoufox import lười nhiều module con + đọc file dữ liệu (fingerprint, locale) lúc chạy
for pkg in ("camoufox", "playwright", "fpgen", "language_tags", "ua_parser", "uvicorn", "pystray"):
    try:
        d, b, h = collect_all(pkg)
    except Exception as e:
        print(f"[spec] bỏ qua {pkg}: {e}")
        continue
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="FBCommentTool",
    console=False,
    icon="app.ico" if os.path.exists("app.ico") else None,
    upx=False,
)
