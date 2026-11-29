"""12-bit JPEG-in-TIFF (compression 7, BitsPerSample 12): samples identical to tifffile + imagecodecs (libjpeg-turbo
3.2.1, tools/gen_tiff_jpeg12_samples.py / crosscheck_tiff_jpeg12.py), and the djpeg-verified 12-bit JPEG samples
wrapped as abbreviated strips + a JPEGTables stream."""
import hashlib
import json
import os
import struct

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import tiff
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "tiff_jpeg12")
EXPECTED = json.load(open(os.path.join(D, "expected.json")))
J12 = os.path.join(SAMPLES, "jpeg12")
J12_EXPECTED = json.load(open(os.path.join(J12, "expected.json")))


def _samples(data):
    t = tiff.Tiff(data)
    _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
    notes = {}
    return tiff.decode_samples(t, raw, notes), notes, t, raw


def _sha(vals):
    return hashlib.sha256(b"".join(v.to_bytes(2, "big") for v in vals)).hexdigest()


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_samples_match_tifffile(name):
    data = open(os.path.join(D, name), "rb").read()
    (w, h, spp, bits, fmt, phot, vals), notes, t, raw = _samples(data)
    assert (w, h, bits, fmt) == (53, 37, 12, 1) and not notes.get("problems")
    assert spp == {"gray": 1, "cmyk": 4}.get(name.split("_")[0], 3)
    assert phot == {"gray": 1, "cmyk": 5}.get(name.split("_")[0], 2)  # YCbCr-JPEG comes out as RGB
    assert vals.typecode == "H" and max(vals) <= 4095
    assert _sha(vals) == EXPECTED[name]
    w2, h2, rgba, inotes = tiff.decode_image(t, raw)
    assert (w2, h2) == (53, 37) and len(rgba) == 53 * 37 * 4
    assert "12-bit" in inotes.get("display_mapping", "") or name.startswith("cmyk")
    if spp == 3:
        assert rgba[:3] == bytes(v >> 4 for v in vals[:3])


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_report(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert not rep.errors
    img = rep.data["ifds"][0]["image"]
    assert "not decoded" not in json.dumps(img)
    assert "sample_range" in json.dumps(img)
    assert "Preview" in render(rep, Options()) or "preview" in render(rep, Options())


def _split(jpg):
    """Full JPEG -> (JPEGTables stream: SOI + DQT / DHT + EOI, abbreviated stream without them), as libtiff writes."""
    tables, rest, i = bytearray(b"\xff\xd8"), bytearray(b"\xff\xd8"), 2
    while True:
        marker = jpg[i + 1]
        ln = struct.unpack(">H", jpg[i + 2:i + 4])[0]
        seg = jpg[i:i + 2 + ln]
        if marker == 0xDA:
            rest += jpg[i:]
            break
        (tables if marker in (0xDB, 0xC4) else rest).extend(seg)
        i += 2 + ln
    return bytes(tables + b"\xff\xd9"), bytes(rest)


def _tiff_strip(w, h, spp, phot, strip, tables):
    entries = [(256, 4, [w]), (257, 4, [h]), (258, 3, [12] * spp), (259, 3, [7]), (262, 3, [phot]),
               (273, 4, None), (277, 3, [spp]), (278, 4, [h]), (279, 4, [len(strip)]), (284, 3, [1]),
               (347, 7, tables)]
    n = len(entries)
    extra_at = 8 + 2 + 12 * n + 4
    extra = bytearray()
    ifd = bytearray(struct.pack("<H", n))
    big = []
    for tag, typ, vals in entries:
        if typ == 7:
            raw = vals
        else:
            raw = b"".join(struct.pack("<" + {3: "H", 4: "I"}[typ], v) for v in (vals or [0]))
        cnt = len(vals) if vals is not None else 1
        if len(raw) <= 4:
            ifd += struct.pack("<HHI", tag, typ, cnt) + raw.ljust(4, b"\0")
        else:
            ifd += struct.pack("<HHII", tag, typ, cnt, extra_at + len(extra))
            extra += raw
        if vals is None:
            big.append(len(ifd) - 4)
    strip_at = extra_at + len(extra)
    for p in big:
        ifd[p:p + 4] = struct.pack("<I", strip_at)
    return b"II*\0" + struct.pack("<I", 8) + bytes(ifd) + b"\0\0\0\0" + bytes(extra) + strip


@pytest.mark.parametrize("name", sorted(J12_EXPECTED))
def test_abbreviated_strips_with_jpegtables(name):
    """The djpeg-3.2-verified 12-bit JPEGs (tests/samples/jpeg12) as one abbreviated strip + JPEGTables: same samples."""
    from a2t import jpegdec
    jpg = open(os.path.join(J12, name), "rb").read()
    dec = jpegdec.Decoder(jpg)
    w, h, mode, _px = dec.decode()
    spp = 1 if mode == "L" else 3
    tables, strip = _split(jpg)
    assert b"\xff\xdb" not in strip[:strip.find(b"\xff\xda")]
    data = _tiff_strip(w, h, spp, 1 if spp == 1 else 6, strip, tables)
    (ww, hh, s, bits, fmt, phot, vals), notes, _t, _raw = _samples(data)
    assert (ww, hh, s, bits) == (w, h, spp, 12)
    assert _sha(vals) == J12_EXPECTED[name]
    assert bool(notes.get("problems")) == name.startswith("cut_")


def test_mismatched_precision_and_broken_strip_reported():
    from a2t import jpegdec
    jpg = open(os.path.join(SAMPLES, "jpeg12", "rgb_420.jpg"), "rb").read()
    w, h, _m, _p = jpegdec.Decoder(jpg).decode()
    tables, strip = _split(jpg)
    # an 8-bit stream inside a BitsPerSample-12 IFD
    eight = [f for f in sorted(os.listdir(os.path.join(SAMPLES, "jpeg"))) if f.endswith(".jpg")]
    j8 = None
    for f in eight:
        b = open(os.path.join(SAMPLES, "jpeg", f), "rb").read()
        d8 = jpegdec.Decoder(b)
        try:
            w8, h8, m8, _ = d8.decode()
        except jpegdec.JpegError:
            continue
        if m8 == "RGB" and d8.precision == 8 and w8 * h8 < 20000:
            j8 = b
            break
    assert j8 is not None
    data = _tiff_strip(w8, h8, 3, 6, j8, b"")
    (_w, _h, _s, _b, _f, _p, vals), notes, _t, _r = _samples(data)
    assert any("8-bit precision" in p for p in notes["problems"]) and max(vals) == 0
    # garbage strip: reason listed, the image still comes out (blank)
    data = _tiff_strip(w, h, 3, 6, b"\xff\xd8\x00garbage", tables)
    (_w, _h, _s, _b, _f, _p, vals), notes, _t, _r = _samples(data)
    assert notes["problems"] and notes["problems"][0].startswith("strip 0: JPEG:")
    rep = convert_bytes(data, "x.tif", Options())
    assert not rep.errors
