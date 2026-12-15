"""Chạy toàn bộ test phần lõi: python tests/run_all.py (từ thư mục gốc repo).
Mỗi file chạy trong 1 tiến trình riêng, dữ liệu ghi vào thư mục tạm (không đụng %APPDATA% thật)."""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = ["test_core.py", "test_check.py", "test_service.py", "test_browser_reels.py",
         "test_browser_window.py", "test_autoscroll_keywords.py"]


def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # console Windows mặc định cp1252 → in tiếng Việt bị lỗi
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    failed = []
    for name in TESTS:
        print(f"\n===== {name}", flush=True)
        t0 = time.time()
        r = subprocess.run([sys.executable, os.path.join(HERE, name)], env=env)
        status = "PASS" if r.returncode == 0 else f"FAIL (exit {r.returncode})"
        print(f"----- {name}: {status} ({time.time() - t0:.1f}s)", flush=True)
        if r.returncode:
            failed.append(name)
    print("\n" + ("TẤT CẢ ĐỀU PASS" if not failed else "LỖI: " + ", ".join(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
