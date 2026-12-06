"""System tray (pystray): đóng tab dashboard thì tool vẫn chạy nền."""
import threading
import webbrowser

import config

_icon = None


def _make_image():
    from PIL import Image, ImageDraw
    ico = config.resource_path("app.ico")
    try:
        return Image.open(ico)
    except Exception:
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(24, 119, 242, 255))
        d.text((22, 18), "C", fill="white")
        return img


def start(url, open_folder_cb, quit_cb):
    global _icon
    import pystray

    def on_quit(icon, _item):
        quit_cb()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Mở dashboard", lambda *_: webbrowser.open(url), default=True),
        pystray.MenuItem("Mở thư mục dữ liệu", lambda *_: open_folder_cb()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", on_quit),
    )
    _icon = pystray.Icon("FBCommentTool", _make_image(), "FB Comment Tool", menu)
    threading.Thread(target=_icon.run, daemon=True).start()


def stop():
    if _icon:
        try:
            _icon.stop()
        except Exception:
            pass
