"""Tiện ích riêng Windows, có phương án dự phòng để chạy dev trên Linux/macOS."""
import os
import subprocess
import sys
import threading
import time
import webbrowser

from . import APP_NAME, config

IS_WIN = sys.platform == "win32"
# installer/fbtool.iss dùng cùng tên mutex (AppMutex) để biết app đang chạy khi cài / gỡ
MUTEX_NAME = f"{APP_NAME}.SingleInstance"
SHOW_EVENT_NAME = f"{APP_NAME}.ShowWindow"

if IS_WIN:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateMutexW.restype = wintypes.HANDLE
    _k32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    _k32.CreateEventW.restype = wintypes.HANDLE
    _k32.CreateEventW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    _k32.OpenEventW.restype = wintypes.HANDLE
    _k32.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    _k32.SetEvent.argtypes = (wintypes.HANDLE,)
    _k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)


class SingleInstance:
    """Chỉ cho 1 bản chạy. Bản sau báo bản đang chạy hiện cửa sổ rồi thoát."""

    def __init__(self):
        self._mutex = None
        self._lockfile = None
        self._stop = threading.Event()

    def acquire(self) -> bool:
        if IS_WIN:
            h = _k32.CreateMutexW(None, False, MUTEX_NAME)
            if not h:
                return True  # không tạo được mutex thì không chặn người dùng
            if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
                _k32.CloseHandle(h)
                return False
            self._mutex = h
            return True
        import fcntl
        self._lockfile = open(os.path.join(config.DATA_DIR, "app.lock"), "a+")
        try:
            fcntl.flock(self._lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self._lockfile.close()
            self._lockfile = None
            return False

    @staticmethod
    def signal_existing():
        if IS_WIN:
            h = _k32.OpenEventW(0x0002, False, SHOW_EVENT_NAME)  # EVENT_MODIFY_STATE
            if h:
                _k32.SetEvent(h)
                _k32.CloseHandle(h)
        else:
            open(os.path.join(config.DATA_DIR, "show.request"), "w").close()

    def listen(self, on_show):
        """Luồng nền chờ tín hiệu 'hiện cửa sổ' từ bản chạy sau."""
        def run_win():
            h = _k32.CreateEventW(None, False, False, SHOW_EVENT_NAME)
            try:
                while not self._stop.is_set():
                    if _k32.WaitForSingleObject(h, 500) == 0:  # WAIT_OBJECT_0
                        on_show()
            finally:
                _k32.CloseHandle(h)

        def run_posix():
            flag = os.path.join(config.DATA_DIR, "show.request")
            while not self._stop.is_set():
                if os.path.exists(flag):
                    os.remove(flag)
                    on_show()
                time.sleep(0.5)

        threading.Thread(target=run_win if IS_WIN else run_posix, daemon=True, name="show-listener").start()

    def release(self):
        self._stop.set()
        if self._mutex:
            _k32.CloseHandle(self._mutex)
            self._mutex = None
        if self._lockfile:
            self._lockfile.close()
            self._lockfile = None


def prepare_process():
    """Gọi trước khi tạo cửa sổ: chữ nét trên màn hình scale cao + icon taskbar riêng."""
    if not IS_WIN:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_NAME)
    except Exception:
        pass


def open_path(path: str):
    if IS_WIN:
        os.startfile(path)  # noqa
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])


def open_url(url: str):
    webbrowser.open(url)


def desktop_dir() -> str:
    if IS_WIN:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and buf.value:  # CSIDL_DESKTOPDIRECTORY
            return buf.value
    path = os.path.join(os.path.expanduser("~"), "Desktop")
    os.makedirs(path, exist_ok=True)
    return path


def install_mode() -> str | None:
    """'allusers' / 'currentuser' nếu đang chạy bản đã cài bằng bộ cài, None nếu chạy dev / bản portable."""
    if not config.FROZEN:
        return None
    app_dir = os.path.dirname(sys.executable)
    if not os.path.exists(os.path.join(app_dir, "unins000.exe")):
        return None
    pf = [os.environ.get(k, "") for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")]
    norm = os.path.normcase(app_dir)
    return "allusers" if any(p and norm.startswith(os.path.normcase(p)) for p in pf) else "currentuser"
