"""Cross-check a2t.jpegdec against Pillow (libjpeg-turbo). Random synthetic images saved by Pillow as baseline /
progressive, 4:4:4 / 4:2:2 / 4:2:0, gray / RGB / CMYK, quality 5 – 100, optimized Huffman, restart markers; decoded
RGBA must be identical. With directories as extra arguments, every .jpg / .jpeg in them is compared too.
Usage: python tools/crosscheck_jpeg.py [seed] [cases] [dir ...]"""
import sys, io, random, time
sys.path.insert(0, __import__("os").path.join(__import__("os").path.dirname(__file__), "..", "src"))
from PIL import Image
from a2t import jpegdec
rnd = random.Random(int(sys.argv[1]) if len(sys.argv) > 1 else 1)
N = int(sys.argv[2]) if len(sys.argv) > 2 else 100
fails = 0; tdec = 0
def img(w, h, mode):
    im = Image.new("RGB", (w, h))
    px = []
    a, b, c = rnd.random() * 9, rnd.random() * 9, rnd.random() * 9
    for y in range(h):
        for x in range(w):
            px.append((int(x * a + y) & 255, int(y * b) & 255, int((x ^ y) * c + rnd.randint(0, 40)) & 255))
    im.putdata(px)
    return im.convert(mode)
for it in range(N):
    w, h = rnd.randint(1, 90), rnd.randint(1, 90)
    mode = rnd.choice(["RGB", "RGB", "L", "CMYK"])
    im = img(w, h, mode)
    kw = dict(quality=rnd.choice([5, 30, 75, 90, 100]), progressive=rnd.random() < .4,
              subsampling=rnd.choice([0, 1, 2]), optimize=rnd.random() < .5)
    if rnd.random() < .2: kw["restart_marker_blocks"] = rnd.randint(1, 5)
    b = io.BytesIO(); im.save(b, "JPEG", **kw); data = b.getvalue()
    ref = Image.open(io.BytesIO(data)).convert("RGBA").tobytes()
    t0 = time.time()
    try:
        d = jpegdec.Decoder(data); r = d.decode(); got = jpegdec.to_rgba(*r)
    except Exception as ex:
        import traceback; traceback.print_exc(); got = b""
    tdec += time.time() - t0
    if got != ref:
        fails += 1
        diff = sum(1 for i in range(0, min(len(got), len(ref)), 4) if got[i:i+3] != ref[i:i+3]) if got else -1
        print("FAIL", w, h, mode, kw, "pixels differing", diff, "of", w * h)

        if fails > 6: break
print(N, "cases", fails, "fails", round(tdec, 1), "s decode")
import glob, os
same = total = 0
for d in sys.argv[3:]:
    for p in sorted(glob.glob(os.path.join(d, "*.jp*g"))):
        data = open(p, "rb").read()
        try:
            ref = Image.open(p).convert("RGBA").tobytes()
        except Exception:
            continue
        total += 1
        try:
            ok = jpegdec.to_rgba(*jpegdec.Decoder(data, max_pixels=50_000_000).decode()) == ref
        except Exception as ex:
            ok = False
        same += ok
        if not ok:
            print("DIFF", p)
if total:
    print(total, "files from directories,", same, "identical")
