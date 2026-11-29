"""Cross-check a2t's 12-bit JPEG-in-TIFF decoding (compression 7, BitsPerSample 12) against tifffile + imagecodecs
(libjpeg-turbo 3.2.x, 12-bit build) at full precision. Random 12-bit images written by tifffile as JPEG strips or
tiles: grey, YCbCr (subsampling 1x1 / 2x1 / 2x2), RGB-JPEG (photometric 2), CMYK (separated); quality 5 – 100.
Needs tifffile, imagecodecs and numpy (e.g. a venv: python -m venv v && v/bin/pip install tifffile imagecodecs numpy;
run this script with that venv's python).
Usage: python tools/crosscheck_tiff_jpeg12.py [seed] [cases]"""
import io, os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import numpy as np
import tifffile
from a2t.formats import tiff

args = sys.argv[1:]
rnd = random.Random(int(args[0]) if args else 1)
N = int(args[1]) if len(args) > 1 else 60


def image(h, w, nc):
    y, x = np.mgrid[0:h, 0:w]
    a, b, c = (rnd.random() * 90 for _ in range(3))
    noise = rnd.choice([0, 30, 600, 4095])
    rng = np.random.default_rng(rnd.randrange(1 << 30))
    planes = [x * a + y * 3, y * b, (x ^ y) * c, (x + y) * a][:nc]
    img = np.stack([p.astype(np.int64) + rng.integers(0, noise + 1, (h, w)) for p in planes], -1) % 4096
    return img.astype(np.uint16)


bad, STATS = 0, {}
for case in range(N):
    kind = rnd.choice(["gray", "ycbcr", "ycbcr", "rgb", "cmyk"])
    nc = {"gray": 1, "cmyk": 4}.get(kind, 3)
    h, w = rnd.randint(1, 90), rnd.randint(1, 90)
    img = image(h, w, nc)
    kw = dict(compression="jpeg", bitspersample=12)
    ca = {"level": rnd.choice([5, 30, 75, 90, 100])}
    if kind == "gray":
        kw["photometric"] = "minisblack"
    elif kind == "cmyk":
        kw["photometric"] = "separated"
    else:
        kw["photometric"] = "rgb"
        if kind == "rgb":
            ca["outcolorspace"] = "RGB"
        else:
            kw["subsampling"] = rnd.choice([(1, 1), (2, 1), (2, 2)])
    kw["compressionargs"] = ca
    if rnd.random() < 0.5:
        kw["tile"] = (rnd.choice([16, 32, 48]), rnd.choice([16, 32, 64]))
    else:
        kw["rowsperstrip"] = rnd.choice([8, 16, 24, 40, h])
    buf = io.BytesIO()
    if nc == 1:
        img = img[..., 0]
    tifffile.imwrite(buf, img, **kw)
    data = buf.getvalue()
    with tifffile.TiffFile(io.BytesIO(data)) as tf:
        ref = tf.pages[0].asarray().astype(np.int64).reshape(h, w, -1)
    t = tiff.Tiff(data)
    _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
    notes = {}
    try:
        ww, hh, spp, bits, fmt, phot, vals = tiff.decode_samples(t, raw, notes)
        got = np.array(vals, dtype=np.int64).reshape(hh, ww, spp)
        ok = got.shape == ref.shape and not (got != ref).any() and not notes.get("problems")
        why = "" if ok else f"{int((got != ref).sum()) if got.shape == ref.shape else got.shape} differ {notes}"
        tiff.decode_image(t, raw)
    except Exception as ex:  # noqa: BLE001
        ok, why = False, f"{type(ex).__name__}: {ex}"
    STATS[(kind, phot if ok else None, "tile" if "tile" in kw else "strip")] = STATS.get((kind, phot if ok else None, "tile" if "tile" in kw else "strip"), 0) + 1
    if not ok:
        bad += 1
        print("DIFF", case, kind, w, h, kw, why)
print(f"{N} cases, {bad} differ", dict(sorted(STATS.items(), key=str)))
sys.exit(1 if bad else 0)
