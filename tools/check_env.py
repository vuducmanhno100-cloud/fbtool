"""Kiểm tra / cài / cập nhật môi trường build & dev. Chạy bằng Python hệ thống:

    python tools/check_env.py min     chỉ cài / nâng gói thiếu hoặc thấp hơn requirements.txt (make env, make installer)
    python tools/check_env.py latest  nâng mọi gói lên bản mới nhất cho phép (make dev)
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENV = os.path.join(ROOT, ".venv")
VPY = os.path.join(VENV, "Scripts", "python.exe") if os.name == "nt" else os.path.join(VENV, "bin", "python")
REQ = os.path.join(ROOT, "requirements.txt")
PY_MIN = (3, 11)
PIP_MIN = "24.0"
PIP_NET = ("--timeout", "20", "--retries", "2")  # mạng lỗi thì báo lỗi sau ~1 phút thay vì treo lâu

# Chạy trong venv: in ra các dòng requirements chưa thỏa (thiếu hoặc version không khớp)
UNSATISFIED = r"""
import sys
from importlib.metadata import version, PackageNotFoundError
from pip._vendor.packaging.requirements import Requirement
for line in open(sys.argv[1], encoding="utf-8"):
    line = line.split("#")[0].strip()
    if not line:
        continue
    req = Requirement(line)
    try:
        cur = version(req.name)
    except PackageNotFoundError:
        print(f"{req.name}: chưa cài"); continue
    if req.specifier and not req.specifier.contains(cur, prereleases=True):
        print(f"{req.name}: {cur} không thỏa {req.specifier}")
    else:
        print(f"OK {req.name} {cur}", file=sys.stderr)
"""


def step(n, text):
    print(f"\n===== [{n}/5] {text} =====", flush=True)


def run(*args, **kw):
    print("  $", " ".join(str(a) for a in args), flush=True)
    subprocess.run(args, check=True, cwd=ROOT, **kw)


def venv_ok() -> bool:
    if not os.path.exists(VPY):
        return False
    code = f"import sys; sys.exit(0 if sys.version_info >= {PY_MIN} else 1)"
    return subprocess.run([VPY, "-c", code], capture_output=True).returncode == 0


def main():
    for stream in (sys.stdout, sys.stderr):  # chạy riêng lẻ trên console cp1252 vẫn in được tiếng Việt
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")  # các lệnh python con (pip, venv) cũng in UTF-8
    mode = (sys.argv[1] if len(sys.argv) > 1 else "min").lower()
    if mode not in ("min", "latest"):
        sys.exit("dùng: check_env.py [min|latest]")

    step(1, f"Python (yêu cầu >= {PY_MIN[0]}.{PY_MIN[1]})")
    if sys.version_info < PY_MIN:
        sys.exit(f"[LỖI] Python {sys.version.split()[0]} quá cũ. Cài bản mới:  winget install -e --id Python.Python.3.12")
    print(f"[OK] Python {sys.version.split()[0]} ({sys.executable})")

    step(2, "virtualenv .venv")
    if venv_ok():
        print("[OK] .venv đã có")
    else:
        if os.path.exists(VENV):
            print("[*] .venv hỏng hoặc dùng Python quá cũ -> tạo lại")
            import shutil
            shutil.rmtree(VENV)
        print("[*] Tạo .venv (thường 10-30 giây)...")
        run(sys.executable, "-m", "venv", VENV)

    step(3, f"pip (yêu cầu >= {PIP_MIN})")
    # Kiểm tra tại chỗ trước: pip đủ mới thì không gọi mạng (trước đây bước này luôn hỏi PyPI → treo khi mạng chập chờn)
    probe = ("import sys, pip; v = tuple(int(x) for x in pip.__version__.split('.')[:2]); "
             f"sys.exit(0 if v >= {tuple(int(x) for x in PIP_MIN.split('.')[:2])} else 1)")
    if subprocess.run([VPY, "-c", probe]).returncode == 0:
        print("[OK] pip đủ mới")
    else:
        run(VPY, "-m", "pip", "install", *PIP_NET, "--disable-pip-version-check", "-q", "--upgrade", f"pip>={PIP_MIN}")

    step(4, "Gói trong requirements.txt")
    res = subprocess.run([VPY, "-c", UNSATISFIED, REQ], capture_output=True, text=True, encoding="utf-8")
    missing = [l for l in res.stdout.splitlines() if l.strip()]
    sys.stdout.write(res.stderr)
    for m in missing:
        print("[*]", m)
    pip = [VPY, "-m", "pip", "install", *PIP_NET, "--disable-pip-version-check"]
    if mode == "latest":
        print("[*] Chế độ latest: nâng mọi gói lên bản mới nhất cho phép")
        run(*pip, "--upgrade", "--upgrade-strategy", "eager", "-r", REQ)
    elif missing:
        print("[*] Cài / nâng gói còn thiếu (lần đầu tải khoảng 70 MB)...")
        run(*pip, "-r", REQ)  # qua -r để pip tôn trọng cả giới hạn trên (vd camoufox<0.6)
    else:
        print("[OK] Đủ gói")

    step(5, "Camoufox browser")
    probe = "from camoufox.pkgman import camoufox_path; print(camoufox_path(download_if_missing=False))"
    r = subprocess.run([VPY, "-c", probe], capture_output=True, text=True)
    if r.returncode == 0:
        print(f"[OK] {r.stdout.strip()}")
    else:
        print("[*] Chưa có hoặc không khớp bản thư viện camoufox -> tải")
        run(VPY, "-m", "camoufox", "fetch")
    print("\n[OK] Môi trường sẵn sàng")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        sys.exit(f"[LỖI] lệnh thất bại (mã {e.returncode})")
