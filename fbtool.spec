# PyInstaller spec — chạy qua `make exe` (Makefile tạo build/seed.db trước).
# Build dạng thư mục (onedir): mở app không phải giải nén mỗi lần như --onefile → khởi động nhanh;
# bộ cài Inno Setup nén cả thư mục thành 1 file Setup.
# Không đóng gói binary Camoufox: app tự tải / cập nhật vào cache khi mở → bộ cài nhỏ.
import os
import re
import sys

from PyInstaller.utils.hooks import collect_all

for need in ("build/seed.db", "assets/app.ico"):
    if not os.path.exists(need):
        raise SystemExit(f"Thiếu {need} — chạy `make exe` thay vì gọi pyinstaller trực tiếp")

VERSION = re.search(r'__version__ = "([^"]+)"', open("fbtool/__init__.py", encoding="utf-8").read()).group(1)
vtuple = tuple((list(map(int, re.findall(r"\d+", VERSION))) + [0, 0, 0, 0])[:4])

datas = [("build/seed.db", "."), ("assets/app.ico", "assets")]
binaries, hiddenimports = [], ["PIL.ImageTk"]  # xem ảnh JPEG trong cửa sổ
# Camoufox import lười nhiều module con + đọc file dữ liệu (fingerprint, locale) lúc chạy;
# pystray chọn backend (_win32) lúc chạy nên PyInstaller không tự thấy.
for pkg in ("camoufox", "playwright", "fpgen", "language_tags", "ua_parser", "pystray"):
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
    datas=datas,
    binaries=binaries,
    hiddenimports=hiddenimports,
    # module chuẩn không dùng tới → bản cài nhẹ hơn
    excludes=["unittest", "doctest", "pydoc_data", "lib2to3", "test", "tkinter.test", "idlelib", "turtledemo",
              "fastapi", "uvicorn", "starlette", "pydantic", "IPython", "matplotlib", "pandas", "scipy"],
)
pyz = PYZ(a.pure)

version_info = None
if sys.platform == "win32":  # thông tin phiên bản trong Properties của EXE (module chỉ có trên Windows)
    from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                     VarFileInfo, VarStruct, VSVersionInfo)
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=vtuple, prodvers=vtuple),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("ProductName", "FB Comment Tool"),
                StringStruct("FileDescription", "FB Comment Tool"),
                StringStruct("FileVersion", VERSION),
                StringStruct("ProductVersion", VERSION),
                StringStruct("OriginalFilename", "FBCommentTool.exe"),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
        ],
    )

exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="FBCommentTool",
    console=False,
    icon="assets/app.ico",
    version=version_info,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="FBCommentTool", upx=False)
