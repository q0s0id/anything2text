"""Cross-check a2t's uncompressed / LZW / Deflate YCbCr TIFF decoding (photometric 6, packed data units) against
the system libtiff's TIFFReadRGBAImageOriented through ctypes (TIFFYCbCrToRGBInit tables, chroma replicated; no
headers needed, just libtiff.so.6). Random 8-bit images packed with
YCbCrSubSampling 1x1 / 2x1 / 2x2 / 4x1 / 4x2 / 4x4, strips or tiles, random YCbCrCoefficients / ReferenceBlackWhite
(or none: the defaults), compression none / Deflate.
4x4 is left out unless --with-4x4: libtiff 4.x itself misreads it — TIFFScanlineSize truncates (blocks x 18 / 4)
for an odd number of blocks across, so gtStripContig reads each strip a few bytes short (the last data unit comes out
from zeros), and putcontig8bitYCbCr44tile skips (fromskew / 4) * (4 * 2 + 2) bytes instead of x 18 at a partial tile.
a2t decodes the data units as stored (found 2026-11-29: every 4x4 difference sits in those units).
Usage: python tools/crosscheck_tiff_ycbcr.py [seed] [cases] [--with-4x4]"""
import io, os, random, struct, sys, zlib
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import ctypes, ctypes.util, tempfile
from a2t.formats import tiff

args = sys.argv[1:]
WITH44 = "--with-4x4" in args
args = [a for a in args if a != "--with-4x4"]
rnd = random.Random(int(args[0]) if args else 1)
N = int(args[1]) if len(args) > 1 else 60


def rational(v):
    return (int(round(v * 100000)), 100000)


def build(w, h, sub, tiles, comp, coefs, rbw, pieces, geo):
    """Little-endian TIFF with the given (already packed / compressed) pieces."""
    ents = [(256, 4, [w]), (257, 4, [h]), (258, 3, [8, 8, 8]), (259, 3, [comp]), (262, 3, [6]), (277, 3, [3]),
            (284, 3, [1]), (530, 3, list(sub))]
    if tiles:
        ents += [(322, 4, [geo[0]]), (323, 4, [geo[1]]), (324, 4, None), (325, 4, [len(p) for p in pieces])]
    else:
        ents += [(273, 4, None), (278, 4, [geo]), (279, 4, [len(p) for p in pieces])]
    if coefs:
        ents.append((529, 5, [rational(c) for c in coefs]))
    if rbw:
        ents.append((532, 5, [rational(c) for c in rbw]))
    ents.sort(key=lambda e: e[0])
    n = len(ents)
    extra_at = 8 + 2 + 12 * n + 4
    blobs, sizes = [], {1: 1, 3: 2, 4: 4, 5: 8}
    extra_len = sum(len(e[2] or pieces) * sizes[e[1]] for e in ents if len(e[2] or pieces) * sizes[e[1]] > 4)
    data_at = extra_at + extra_len
    offs, pos = [], data_at
    for p in pieces:
        offs.append(pos)
        pos += len(p)
    ifd, extra = bytearray(struct.pack("<H", n)), bytearray()
    for tag, typ, vals in ents:
        vals = offs if vals is None else vals
        if typ == 5:
            raw = b"".join(struct.pack("<II", *v) for v in vals)
        else:
            raw = b"".join(struct.pack("<" + {3: "H", 4: "I"}[typ], v) for v in vals)
        if len(raw) <= 4:
            ifd += struct.pack("<HHI", tag, typ, len(vals)) + raw.ljust(4, b"\0")
        else:
            ifd += struct.pack("<HHII", tag, typ, len(vals), extra_at + len(extra))
            extra += raw
    return b"II*\0" + struct.pack("<I", 8) + bytes(ifd) + b"\0\0\0\0" + bytes(extra) + b"".join(pieces)


def pack(img, w, h, x0, y0, pw, ph, sh, sv):
    out = bytearray()
    for by in range(0, ph, sv):
        for bx in range(0, pw, sh):
            ys, cbs, crs = [], [], []
            for j in range(sv):
                for i in range(sh):
                    x, y = min(x0 + bx + i, w - 1), min(y0 + by + j, h - 1)
                    Y, cb, cr = img[y][x]
                    ys.append(Y)
                    cbs.append(cb)
                    crs.append(cr)
            out += bytes(ys) + bytes((sum(cbs) // len(cbs), sum(crs) // len(crs)))
    return bytes(out)


def make(rnd):
    w, h = rnd.randint(1, 70), rnd.randint(1, 50)
    sub = rnd.choice([(1, 1), (2, 1), (2, 2), (4, 1), (4, 2)] + ([(4, 4)] if WITH44 else []))
    a, b = rnd.random() * 9, rnd.random() * 9
    img = [[((int(x * a + y) + rnd.randint(0, 20)) % 256, (int(y * b) + rnd.randint(0, 40)) % 256,
             (x * y + rnd.randint(0, 255) * rnd.randint(0, 1)) % 256) for x in range(w)] for y in range(h)]
    coefs = rnd.choice([None, [0.299, 0.587, 0.114], [0.2126, 0.7152, 0.0722], [rnd.uniform(0.1, 0.5), rnd.uniform(0.3, 0.7), rnd.uniform(0.05, 0.3)]])
    rbw = rnd.choice([None, [0, 255, 128, 255, 128, 255], [16, 235, 128, 240, 128, 240],
                      [rnd.randint(0, 40), rnd.randint(200, 255), 128, rnd.randint(200, 255), 128, rnd.randint(200, 255)]])
    comp = rnd.choice([1, 8])
    tiles = rnd.random() < 0.4
    pieces = []
    if tiles:
        tw, th = rnd.choice([16, 32]), rnd.choice([16, 32])
        for ty in range(0, h, th):
            for tx in range(0, w, tw):
                pieces.append(pack(img, w, h, tx, ty, tw, th, *sub))
        geo = (tw, th)
    else:
        rps = sub[1] * rnd.randint(1, 8)
        for y0 in range(0, h, rps):
            pieces.append(pack(img, w, h, 0, y0, w, min(rps, h - y0), *sub))
        geo = rps
    if comp == 8:
        pieces = [zlib.compress(p) for p in pieces]
    return build(w, h, sub, tiles, comp, coefs, rbw, pieces, geo), (w, h, sub, tiles, comp, coefs, rbw)


LIB = ctypes.CDLL(ctypes.util.find_library("tiff") or "libtiff.so.6")
LIB.TIFFOpen.restype = ctypes.c_void_p
LIB.TIFFOpen.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
LIB.TIFFReadRGBAImageOriented.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                          ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
LIB.TIFFClose.argtypes = [ctypes.c_void_p]
LIB.TIFFSetErrorHandler(None)
LIB.TIFFSetWarningHandler(None)


def libtiff_rgb(data, w, h):
    with tempfile.NamedTemporaryFile(suffix=".tif") as f:
        f.write(data)
        f.flush()
        t = LIB.TIFFOpen(f.name.encode(), b"r")
        if not t:
            raise ValueError("TIFFOpen failed")
        buf = (ctypes.c_uint32 * (w * h))()
        ok = LIB.TIFFReadRGBAImageOriented(t, w, h, buf, 1, 1)
        LIB.TIFFClose(t)
        if not ok:
            raise ValueError("TIFFReadRGBAImageOriented failed")
    return b"".join(struct.pack("<I", v)[:3] for v in buf)


if __name__ == "__main__":
    bad = skipped = 0
    for case in range(N):
        data, info = make(rnd)
        try:
            ref = libtiff_rgb(data, info[0], info[1])
        except Exception as ex:  # noqa: BLE001
            skipped += 1
            print("libtiff fails", case, info, ex)
            continue
        t = tiff.Tiff(data)
        _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
        try:
            w, h, spp, bits, fmt, phot, vals = tiff.decode_samples(t, raw, {})
            got = bytes(vals)
        except Exception as ex:  # noqa: BLE001
            got = repr(ex).encode()
        if got != ref:
            bad += 1
            nd = sum(1 for p, q in zip(got, ref) if p != q) if len(got) == len(ref) else -1
            print("DIFF", case, info, nd, "of", len(ref), got[:40] if nd < 0 else "")
    print(f"{N} cases, {bad} differ, {skipped} libtiff could not read")
    sys.exit(1 if bad else 0)
