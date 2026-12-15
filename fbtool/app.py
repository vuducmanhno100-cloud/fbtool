"""Điểm vào ứng dụng: FBCommentTool.exe [--minimized] [--selftest]"""
import argparse
import os
import sys


def main():
    # EXE không console: stdout/stderr = None, vài thư viện ghi ra sẽ crash
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))

    parser = argparse.ArgumentParser(prog="FBCommentTool")
    parser.add_argument("--minimized", action="store_true", help="chạy ẩn ở khay hệ thống (khởi động cùng Windows)")
    parser.add_argument("--selftest", action="store_true", help="kiểm tra bản build rồi thoát")
    args, _ = parser.parse_known_args()
    if args.selftest:  # kẹt quá 150 giây ở BẤT KỲ bước nào → in vị trí kẹt ra terminal rồi tự thoát
        import faulthandler
        try:
            faulthandler.dump_traceback_later(150, exit=True, file=sys.stderr)
        except Exception:
            pass

    from . import config, winutil
    config.ensure_dirs()
    config.ensure_temp_dir()
    config.load()
    from .core import events as ev
    ev.setup_logging()

    if args.selftest:
        from . import selftest
        sys.exit(selftest.run())

    instance = winutil.SingleInstance()
    if not instance.acquire():  # đã có bản đang chạy → bảo nó hiện cửa sổ
        instance.signal_existing()
        return
    winutil.prepare_process()

    from .core.runtime import CoreRuntime
    from .ui.main_window import MainWindow
    runtime = CoreRuntime()
    try:
        runtime.start()
        window = MainWindow(runtime, start_hidden=args.minimized)
        instance.listen(lambda: window.call_in_ui(window.show))
        window.run()
    except Exception as e:
        ev.log.exception(f"app lỗi: {e}")
        try:
            from tkinter import messagebox
            messagebox.showerror("FB Comment Tool", f"Lỗi khởi động: {e}\nChi tiết trong {config.LOG_DIR}\\app.log")
        except Exception:
            pass
        runtime.stop()
    finally:
        instance.release()
