"""Cross-check a2t.ccitt (TIFF compression 2 / 3 / 4) against the source pixels: random 1-bit images (random runs,
vertically correlated rows, widths up to 3000) saved by Pillow / libtiff as CCITT RLE, Group 3 (random T4Options 0 / 1 /
4 / 5) and Group 4, random FillOrder 2 and RowsPerStrip; a2t's decode must equal the source image. Also counts how
often Pillow's own read differs from the source.  Usage: python tools/crosscheck_ccitt.py [seed] [cases]"""
import sys, io, random
sys.path.insert(0, __import__("os").path.join(__import__("os").path.dirname(__file__), "..", "src"))
from PIL import Image
from a2t.formats import tiff
rnd = random.Random(int(sys.argv[1]) if len(sys.argv) > 1 else 1)
fails = n = pild = 0
for it in range(int(sys.argv[2]) if len(sys.argv) > 2 else 200):
    w, h = rnd.randint(1, 3000 if rnd.random() < .2 else 300), rnd.randint(1, 60)
    im = Image.new("1", (w, h), 1)
    px = im.load()
    style = rnd.random()
    for y in range(h):
        x = 0; c = rnd.randint(0, 1)
        while x < w:
            L = rnd.choice([1, 2, 3, rnd.randint(1, 70), rnd.randint(1, 3000)]) if style < .5 else rnd.randint(1, 8)
            if y and rnd.random() < .5:  # copy previous row segment (vertical correlation)
                for xx in range(x, min(w, x + L)): px[xx, y] = px[xx, y - 1]
            else:
                for xx in range(x, min(w, x + L)): px[xx, y] = c
            x += L; c ^= 1
    comp = rnd.choice(["group3", "group4", "tiff_ccitt"])
    info = {}
    if comp == "group3": info[292] = rnd.choice([0, 1, 4, 5])
    if rnd.random() < .3: info[266] = 2
    if rnd.random() < .3: info[278] = rnd.randint(1, 20)
    kw = {"compression": comp, "tiffinfo": info}
    b = io.BytesIO()
    try:
        im.save(b, "TIFF", **kw)
    except Exception as ex:
        print("save", ex); continue
    data = b.getvalue()
    n += 1
    t = tiff.Tiff(data); _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
    ref = im.convert("RGBA").tobytes(); pild += Image.open(io.BytesIO(data)).convert("RGBA").tobytes() != ref
    try:
        got = tiff.decode_image(t, raw)[2]
    except Exception as ex:
        got = repr(ex)
    if got != ref:
        fails += 1
        print("FAIL", comp, w, h, raw.get(262), raw.get(292), raw.get(266), got if isinstance(got, str) else "")
        if fails > 5: break
print(n, "cases", fails, "fails; Pillow read != source:", pild)
