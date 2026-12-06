# PyInstaller spec — build bằng build.bat.
import os
from PyInstaller.utils.hooks import collect_submodules

datas = [("static", "static")]
if os.path.exists("app.ico"):
    datas.append(("app.ico", "."))

try:
    from camoufox.pkgman import camoufox_path
    cf_bin = camoufox_path()
    cf_dir = os.path.dirname(cf_bin)
    datas.append((cf_dir, "camoufox_bin"))
    print(f"[spec] bundle Camoufox từ {cf_dir}")
except Exception as e:
    raise SystemExit(
        f"Không tìm thấy Camoufox binary ({e}).\n"
        f"Chạy trước: python -m camoufox fetch"
    )

# FIX CRITICAL:
# collect_submodules cho Camoufox + Playwright để bundle tất cả internal modules
# (camoufox.utils, camoufox.addons, camoufox.fingerprints, playwright._impl, ...).
# Trước đây chỉ list "camoufox", "camoufox.async_api", "camoufox.pkgman" →
# EXE chạy selftest OK nhưng crash khi user bấm Fix lần đầu (Camoufox lazy import
# internal module không được bundle).
# PIL submodules: tray.py dùng `from PIL import Image, ImageDraw` trong function.
# Local modules: import trong function (`import health_checker` trong worker,
# `import tray` trong main) → thêm explicit cho chắc.
hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("camoufox")
    + collect_submodules("playwright")
    + collect_submodules("pystray")
    + [
        "PIL.Image", "PIL.ImageDraw",
        "config", "database", "event_logger", "browser_manager",
        "worker", "health_checker", "visibility_checker", "fb_actions",
        "login_window", "tray",
    ]
)

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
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