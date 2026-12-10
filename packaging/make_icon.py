"""Generate packaging/icon.ico (a simple tray-with-arrow icon). Run once; the result is committed."""
import pathlib

from PIL import Image, ImageDraw

SIZE = 256
img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((8, 8, SIZE - 8, SIZE - 8), radius=56, fill=(43, 45, 49, 255))
d.ellipse((48, 40, 208, 200), fill=(88, 101, 242, 255))
# arrow pointing down into a tray
d.polygon([(112, 70), (144, 70), (144, 118), (170, 118), (128, 160), (86, 118), (112, 118)], fill=(255, 255, 255, 255))
d.rounded_rectangle((64, 176, 192, 200), radius=8, fill=(255, 255, 255, 255))
img.save(pathlib.Path(__file__).with_name("icon.ico"), sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
