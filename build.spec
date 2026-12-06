# PyInstaller spec — build bằng build.bat (đã chạy 'python -m camoufox fetch'
# để binary Camoufox có trong cache và được bundle vào camoufox_bin/).
import os

datas = [("static", "static")]
if os.path.exists("app.ico"):
    datas.append(("app.ico", "."))

# Bundle Camoufox binary từ cache vào EXE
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

from PyInstaller.utils.hooks import collect_submodules

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=collect_submodules("uvicorn") + [
        "pystray._win32",
        "camoufox", "camoufox.async_api", "camoufox.pkgman",
    ],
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