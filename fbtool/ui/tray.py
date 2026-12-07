"""Icon khay hệ thống: đóng cửa sổ thì app vẫn chạy nền, mở lại / thoát từ đây.
Callback chạy ở luồng của pystray → phải chuyển sang luồng UI qua app.call_in_ui."""
import threading

from .. import APP_TITLE, config


def load_icon_image():
    from PIL import Image, ImageDraw
    try:
        with Image.open(config.resource_path("assets/app.ico")) as im:  # đọc xong đóng file, không giữ khóa
            return im.copy()
    except Exception:
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(24, 119, 242, 255))
        d.text((22, 18), "C", fill="white")
        return img


class Tray:
    def __init__(self, on_show, on_open_dir, on_quit):
        self._cb = (on_show, on_open_dir, on_quit)
        self._icon = None

    @property
    def running(self) -> bool:
        return self._icon is not None

    def start(self):
        import pystray
        on_show, on_open_dir, on_quit = self._cb
        menu = pystray.Menu(
            pystray.MenuItem("Mở FB Comment Tool", lambda *_: on_show(), default=True),
            pystray.MenuItem("Mở thư mục dữ liệu", lambda *_: on_open_dir()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Thoát", lambda *_: on_quit()),
        )
        self._icon = pystray.Icon("FBCommentTool", load_icon_image(), APP_TITLE, menu)
        threading.Thread(target=self._icon.run, daemon=True, name="tray").start()

    def notify(self, message: str):
        if self._icon:
            try:
                self._icon.notify(message, APP_TITLE)
            except Exception:
                pass

    def stop(self):
        if self._icon:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None
