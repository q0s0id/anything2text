"""DNG-style TIFFs with lossless-JPEG (SOF3) tiles: two- and one-component LJ92 tiles, 12 / 14 / 16-bit CFA mosaics
and a LinearRaw RGB image, built here with a tiny reference LJ92 encoder (predictor 1, flat 5-bit Huffman code)."""
import random
import struct

import pytest

from a2t import jpegdec
from a2t.core import Options
from a2t.formats import tiff
from a2t.registry import convert_bytes


def lj92(rows, w, h, nc, prec, psv=1):
    """rows: h lists of w * nc interleaved samples -> lossless JPEG (one interleaved scan, 1x1 sampling)."""
    out, acc, nb = bytearray(), 0, 0

    def put(v, n):
        nonlocal acc, nb
        acc, nb = (acc << n) | (v & ((1 << n) - 1)), nb + n
        while nb >= 8:
            nb -= 8
            byte = (acc >> nb) & 255
            out.append(byte)
            if byte == 255:
                out.append(0)
    init = 1 << (prec - 1)
    for y in range(h):
        for x in range(w):
            for c in range(nc):
                s = rows[y][x * nc + c]
                if y == 0:
                    p = init if x == 0 else rows[y][(x - 1) * nc + c]
                elif x == 0:
                    p = rows[y - 1][c]
                else:
                    a, b, cc = rows[y][(x - 1) * nc + c], rows[y - 1][x * nc + c], rows[y - 1][(x - 1) * nc + c]
                    p = {1: a, 2: b, 3: cc, 4: a + b - cc, 5: a + ((b - cc) >> 1), 6: b + ((a - cc) >> 1),
                         7: (a + b) >> 1}[psv]
                d = (s - p) & 0xFFFF
                if d >= 32768:
                    d -= 65536
                cat = 16 if d == -32768 else abs(d).bit_length()
                put(cat, 5)
                if 0 < cat < 16:
                    put(d if d >= 0 else d - 1, cat)
    if nb:
        put((1 << (8 - nb)) - 1, 8 - nb)
    dht = b"\xff\xc4" + struct.pack(">H", 2 + 17 + 17) + b"\x00" + bytes([0, 0, 0, 0, 17] + [0] * 11) + bytes(range(17))
    sof = b"\xff\xc3" + struct.pack(">HBHHB", 8 + 3 * nc, prec, h, w, nc) + b"".join(bytes((c, 0x11, 0)) for c in range(nc))
    sos = b"\xff\xda" + struct.pack(">HB", 6 + 2 * nc, nc) + b"".join(bytes((c, 0)) for c in range(nc)) + bytes((psv, 0, 0))
    return b"\xff\xd8" + dht + sof + sos + bytes(out) + b"\xff\xd9"


def dng(w, h, tw, th, bits, phot, spp, tiles):
    """Little-endian TIFF, one IFD, tiled, compression 7."""
    entries = [(256, 4, [w]), (257, 4, [h]), (258, 3, [bits] * spp), (259, 3, [7]), (262, 3, [phot]),
               (277, 3, [spp]), (284, 3, [1]), (322, 4, [tw]), (323, 4, [th]), (324, 4, None), (325, 4, [len(t) for t in tiles])]
    if phot == 32803:
        entries += [(33421, 3, [2, 2]), (33422, 1, [0, 1, 1, 2])]
    entries.sort()
    n = len(entries)
    ifd_size = 2 + 12 * n + 4
    extra = bytearray()
    base_extra = 8 + ifd_size
    data_start = base_extra + 512
    offs, pos = [], data_start
    for t in tiles:
        offs.append(pos)
        pos += len(t)
    ifd = bytearray(struct.pack("<H", n))
    for tag, typ, vals in entries:
        if vals is None:
            vals = offs
        size = {1: 1, 3: 2, 4: 4}[typ]
        raw = b"".join(struct.pack("<" + {1: "B", 3: "H", 4: "I"}[typ], v) for v in vals)
        if len(raw) <= 4:
            ifd += struct.pack("<HHI", tag, typ, len(vals)) + raw.ljust(4, b"\0")
        else:
            ifd += struct.pack("<HHII", tag, typ, len(vals), base_extra + len(extra))
            extra += raw
    ifd += b"\0\0\0\0"
    assert len(extra) <= 512
    return b"II*\0" + struct.pack("<I", 8) + bytes(ifd) + bytes(extra).ljust(512, b"\0") + b"".join(tiles)


def mosaic(w, h, bits, seed):
    rnd = random.Random(seed)
    m = (1 << bits) - 1
    return [[min(m, (x * 37 + y * 11 + ((x ^ y) & 1) * m // 3 + rnd.randint(0, m // 20)) % (m + 1)) for x in range(w)]
            for y in range(h)]


@pytest.mark.parametrize("bits,nc,psv", [(16, 2, 1), (12, 2, 1), (14, 1, 6), (16, 4, 7)])
def test_cfa_lossless_tiles(bits, nc, psv):
    w, h, tw, th = 40, 20, 16, 16
    img = mosaic(w, h, bits, bits)
    tiles = []
    for ty in range(0, h, th):
        for tx in range(0, w, tw):
            rows = [[img[y][x] if y < h and x < w else 0 for x in range(tx, tx + tw)] for y in range(ty, ty + th)]
            tiles.append(lj92(rows, tw // nc, th, nc, bits, psv))
    data = dng(w, h, tw, th, bits, 32803, 1, tiles)
    t = tiff.Tiff(data)
    _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
    notes = {}
    ww, hh, spp, b, fmt, phot, vals = tiff.decode_samples(t, raw, notes)
    assert (ww, hh, spp, b, phot) == (w, h, 1, bits, 32803) and not notes.get("problems")
    assert list(vals) == [v for row in img for v in row]
    rep = convert_bytes(data, "x.dng", Options())
    assert not rep.errors
    txt = repr(rep.data)
    assert "not demosaiced" in txt and "sample_range" in txt


def test_linear_raw_rgb_and_damaged_tile():
    w = h = 16
    rnd = random.Random(5)
    rows = [[rnd.randint(0, 4095) for _ in range(w * 3)] for _ in range(h)]
    good = lj92(rows, w, h, 3, 12, 4)
    data = dng(w, h, 16, 16, 12, 34892, 3, [good])
    t = tiff.Tiff(data)
    _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
    vals = tiff.decode_samples(t, raw, {})[6]
    assert list(vals) == [v for r in rows for v in r]  # no YCbCr conversion of DNG samples
    w2, h2, rgba, notes = tiff.decode_image(t, raw)
    assert (w2, h2) == (16, 16) and rgba[0] == rows[0][0] >> 4
    cut = dng(w, h, 16, 16, 12, 34892, 3, [good[:len(good) // 2]])
    t = tiff.Tiff(cut)
    _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
    notes = {}
    tiff.decode_samples(t, raw, notes)
    assert notes["problems"]


def test_reference_encoder_round_trips_all_predictors():
    rnd = random.Random(9)
    for psv in range(1, 8):
        for prec in (2, 8, 12, 16):
            w, h, nc = rnd.randint(1, 9), rnd.randint(1, 6), rnd.choice([1, 2, 3, 4])
            rows = [[rnd.randint(0, (1 << prec) - 1) for _ in range(w * nc)] for _ in range(h)]
            dec = jpegdec.Decoder(lj92(rows, w, h, nc, prec, psv))
            dec.decode("RGB")
            assert dec.full[2] == [v for r in rows for v in r], (psv, prec, nc)
