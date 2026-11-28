"""Generate tests/samples/bmp/* with Pillow (independent BMP/ICO writer) — deterministic synthetic pictures."""
import os
import sys

from PIL import Image

out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "bmp")
os.makedirs(out, exist_ok=True)


def picture(w, h, alpha=False):
    im = Image.new("RGBA", (w, h))
    im.putdata([((x * 255) // max(1, w - 1), (y * 255) // max(1, h - 1), (x ^ y) & 255,
                 (255 if not alpha else (x * 37 + y * 11) % 256)) for y in range(h) for x in range(w)])
    return im


pic = picture(37, 21)
pic.convert("RGB").save(os.path.join(out, "rgb24.bmp"))
pic.save(os.path.join(out, "rgba32.bmp"))
pic.convert("RGB").quantize(16).save(os.path.join(out, "pal4.bmp"))
pic.convert("RGB").quantize(200).save(os.path.join(out, "pal8.bmp"))
pic.convert("1").save(os.path.join(out, "mono1.bmp"))
pic.convert("RGB").quantize(64).save(os.path.join(out, "pal64.bmp"))  # Pillow cannot write RLE; RLE is hand-built in the tests
picture(48, 48, alpha=True).save(os.path.join(out, "multi.ico"), sizes=[(16, 16), (32, 32), (48, 48)],
                                 bitmap_format="bmp")
picture(256, 256, alpha=True).save(os.path.join(out, "png256.ico"), sizes=[(256, 256), (16, 16)])
