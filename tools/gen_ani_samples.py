"""Generate tests/samples/bmp/*.ani — animated cursors assembled from Pillow-written frames (Pillow is the independent
ICO/BMP writer; the RIFF ACON wrapper follows the documented layout: LIST INFO, anih, rate, seq, LIST fram / icon).

* spin.ani: 4 cursor frames (32x32, 32 bpp, hotspots 3,5 .. 6,8), 6 steps, rate + seq (ping-pong), INFO title/author.
* rawdib.ani: AF_ICON clear -> frames are bare DIBs (24 bpp, 8 bpp palette), no rate / seq (display rate only)."""
import io
import os
import struct
import sys

from PIL import Image

out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "bmp")


def picture(w, h, k):
    im = Image.new("RGBA", (w, h))
    im.putdata([((x * 8 + k * 60) & 255, (y * 8) & 255, (x ^ y ^ k) & 255,
                 255 if (x - w // 2) ** 2 + (y - h // 2) ** 2 < (w // 2 - k) ** 2 else (x * k) & 127)
                for y in range(h) for x in range(w)])
    return im


def chunk(cid, body):
    return cid + struct.pack("<I", len(body)) + body + (b"\0" if len(body) & 1 else b"")


def lst(kind, body):
    return chunk(b"LIST", kind + body)


def cur(im, hx, hy):
    b = io.BytesIO()
    im.save(b, "ICO", sizes=[im.size], bitmap_format="bmp")
    d = bytearray(b.getvalue())
    d[2:4] = struct.pack("<H", 2)
    d[10:14] = struct.pack("<HH", hx, hy)  # planes/bit count -> hotspot
    return bytes(d)


def anih(frames, steps, w, h, bpp, rate, flags):
    return chunk(b"anih", struct.pack("<9I", 36, frames, steps, w, h, bpp, 1, rate, flags))


def riff(body):
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"ACON" + body


def info(title, author):
    return lst(b"INFO", chunk(b"INAM", title.encode() + b"\0") + chunk(b"IART", author.encode() + b"\0"))


frames = [cur(picture(32, 32, k), 3 + k, 5 + k) for k in range(4)]
seq = [0, 1, 2, 3, 2, 1]
rate = [5, 10, 15, 20, 15, 10]
spin = riff(info("a2t spinner", "anything2text") + anih(4, 6, 32, 32, 32, 10, 3)
            + chunk(b"rate", struct.pack("<6I", *rate)) + chunk(b"seq ", struct.pack("<6I", *seq))
            + lst(b"fram", b"".join(chunk(b"icon", f) for f in frames)))
open(os.path.join(out, "spin.ani"), "wb").write(spin)


def dib(im):
    b = io.BytesIO()
    im.save(b, "BMP")
    return b.getvalue()[14:]


raw = [dib(picture(20, 12, 1).convert("RGB")), dib(picture(20, 12, 2).convert("RGB").quantize(50))]
rawani = riff(anih(2, 2, 20, 12, 24, 30, 0) + lst(b"fram", b"".join(chunk(b"icon", f) for f in raw)))
open(os.path.join(out, "rawdib.ani"), "wb").write(rawani)
print(len(spin), len(rawani))
