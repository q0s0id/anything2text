"""Lossy WebP samples for tests/test_webp.py (VP8 decoder): Pillow (libwebp) for the plain / alpha / animated cases,
cwebp for the simple loop filter + sharpness + 4 segments and a raw (uncompressed) alpha plane, re-written here with
the vertical prediction filter (cwebp never picks it for raw alpha), and
ffmpeg's libvpx encoder for a key frame with 8 token partitions and loop-filter deltas (wrapped into RIFF WEBP here).

    python3 tools/gen_webp_lossy_samples.py [OUTDIR]   (default tests/samples/webp; needs Pillow, cwebp, ffmpeg+libvpx)
"""
import os
import struct
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFilter


def scene(w, h, alpha=False, seed=0):
    im = Image.new("RGBA", (w, h), (240, 235, 220, 0 if alpha else 255))
    d = ImageDraw.Draw(im)
    for x in range(0, w, 3):
        d.line([(x, 0), (x, h // 4)], fill=((x * 7 + seed) % 256, 255 - (x * 5) % 256, 60, 255))
    d.rectangle([w // 8, h // 3, w // 2, h - 4], fill=(200, 40, 30, 255))
    d.ellipse([w // 3, h // 4, w - 3, h - 2], fill=(30, 60, 190, 180))
    for i in range(0, w, 7):  # fine detail -> 4x4 prediction modes
        d.point([(i, (i * 13) % h), ((i * 5) % w, (i * 3) % h)], fill=(0, 0, 0, 255))
    im = Image.alpha_composite(im, im.filter(ImageFilter.GaussianBlur(1)))
    return im if alpha else im.convert("RGB")


def riff(chunks):
    body = b"".join(c + struct.pack("<I", len(b)) + b + (b"\0" if len(b) & 1 else b"") for c, b in chunks)
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + body


def anim_composite(dst):
    """5 lossy + alpha frames with sub-rectangles; ANMF flags then rewritten so that frame 1 is alpha-blended and
    disposed to background and frame 2 alpha-blended over that (the blend-range split around a disposed rectangle)."""
    W, H = 40, 30
    base = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(base).rectangle([2, 2, 20, 20], fill=(250, 200, 0, 255))
    f1 = base.copy()
    ImageDraw.Draw(f1).ellipse([18, 8, 34, 24], fill=(20, 90, 220, 140))
    f2 = f1.copy()
    ImageDraw.Draw(f2).rectangle([2, 2, 20, 20], fill=(0, 0, 0, 0))
    f3 = f2.copy()
    ImageDraw.Draw(f3).rectangle([25, 20, 39, 29], fill=(200, 30, 30, 255))
    f4 = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(f4).line([0, 0, 39, 29], fill=(0, 160, 60, 200), width=3)
    import io
    b = io.BytesIO()
    base.save(b, "WEBP", save_all=True, append_images=[f1, f2, f3, f4], duration=[60, 70, 80, 90, 100], loop=0,
              lossless=False, quality=70)
    data = bytearray(b.getvalue())
    q, k = 12, 0
    while q + 8 <= len(data):
        cid, ln = bytes(data[q:q + 4]), struct.unpack_from("<I", data, q + 4)[0]
        if cid == b"ANMF":
            if k == 1:
                data[q + 8 + 15] = 0x01  # alpha blend, dispose to background
            elif k == 2:
                data[q + 8 + 15] = 0x00  # alpha blend, no dispose
            k += 1
        q += 8 + ln + (ln & 1)
    with open(dst, "wb") as f:
        f.write(data)


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "webp")
    os.makedirs(out, exist_ok=True)
    p = lambda n: os.path.join(out, n)
    scene(77, 45).save(p("lossy_odd.webp"), quality=60, method=4)
    scene(64, 48, alpha=True).save(p("lossy_alpha.webp"), quality=75, alpha_quality=100)
    frames = [scene(40, 32, seed=s * 40) for s in range(3)]
    frames[0].save(p("lossy_anim.webp"), save_all=True, append_images=frames[1:], duration=80, loop=0, lossless=False,
                   quality=50)
    anim_composite(p("anim_composite.webp"))
    with tempfile.TemporaryDirectory() as td:
        scene(96, 64).save(os.path.join(td, "in.png"))
        subprocess.run(["cwebp", "-quiet", "-q", "40", "-nostrong", "-sharpness", "3", "-segments", "4", "-f", "50",
                        os.path.join(td, "in.png"), "-o", p("lossy_simple_filter.webp")], check=True)
        a = scene(48, 40, alpha=True)
        a.putalpha(Image.linear_gradient("L").resize((48, 40)))
        a.save(os.path.join(td, "a.png"))
        subprocess.run(["cwebp", "-quiet", "-q", "70", "-alpha_method", "0", "-alpha_filter", "fast",
                        os.path.join(td, "a.png"), "-o", p("lossy_alpha_raw.webp")], check=True)
        raw = open(p("lossy_alpha_raw.webp"), "rb").read()
        alpha = Image.open(p("lossy_alpha_raw.webp")).convert("RGBA").getchannel("A").tobytes()
        w = 48
        filt = bytes([2 << 2]) + bytes(((alpha[i] - (alpha[i - w] if i >= w else alpha[i - 1] if i % w else 0)) & 255)
                                       for i in range(len(alpha)))
        chunks, q = [], 12
        while q + 8 <= len(raw):
            cid, ln = raw[q:q + 4], struct.unpack_from("<I", raw, q + 4)[0]
            chunks.append((cid, filt if cid == b"ALPH" else raw[q + 8:q + 8 + ln]))
            q += 8 + ln + (ln & 1)
        with open(p("lossy_alpha_raw.webp"), "wb") as f:
            f.write(riff(chunks))
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", os.path.join(td, "in.png"), "-c:v", "libvpx",
                        "-slices", "8", "-frames:v", "1", "-qmin", "50", "-qmax", "60", "-crf", "55", "-b:v", "1M", "-sharpness", "2", "-pix_fmt", "yuv420p",
                        os.path.join(td, "v.ivf")], check=True)
        ivf = open(os.path.join(td, "v.ivf"), "rb").read()
        n = struct.unpack_from("<I", ivf, 32)[0]
        with open(p("lossy_partitions.webp"), "wb") as f:
            f.write(riff([(b"VP8 ", ivf[44:44 + n])]))
    for n in sorted(os.listdir(out)):
        if n.startswith(("lossy_", "anim_composite")):
            print(n, os.path.getsize(p(n)))


if __name__ == "__main__":
    sys.exit(main())
