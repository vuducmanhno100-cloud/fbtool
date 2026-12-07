"""Vẽ assets/app.ico (nhiều kích thước) — dùng cho EXE, bộ cài, khay hệ thống.
Thay bằng icon riêng: chỉ cần đè file assets/app.ico."""
import sys

from PIL import Image, ImageDraw


def draw(size: int) -> Image.Image:
    s = size * 4  # vẽ to rồi thu nhỏ cho mịn
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, s - 1, s - 1), radius=s // 5, fill=(24, 119, 242, 255))
    # bong bóng chat trắng
    m = s // 5
    d.rounded_rectangle((m, m, s - m, s - m * 1.6), radius=s // 8, fill="white")
    d.polygon([(m * 1.6, s - m * 1.7), (m * 1.4, s - m * 0.9), (m * 2.6, s - m * 1.7)], fill="white")
    # 3 chấm
    r, cy = s // 16, (m + s - m * 1.6) / 2
    for cx in (s * 0.36, s * 0.5, s * 0.64):
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(24, 119, 242, 255))
    return img.resize((size, size), Image.LANCZOS)


def main(out: str):
    sizes = [16, 24, 32, 48, 64, 128, 256]
    big = draw(256)
    big.save(out, format="ICO", sizes=[(n, n) for n in sizes])
    print("đã tạo", out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "assets/app.ico")
