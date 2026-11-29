"""Uncompressed DNG / camera-raw CFA strips: photometric CFA (32803) / LinearRaw without JPEG, 10 / 12 / 14-bit
samples packed MSB first, and the DNG LinearizationTable. Checked on real camera DNGs (Leica M8 8-bit + table, Pentax
K10D 12-bit packed, DJI FC220 16-bit, iPhone 8 / Ricoh GR lossless JPEG): raw samples identical to LibRaw 0.22's
raw_image (2026-11-29)."""
import random
import struct

import pytest

from a2t.core import Options
from a2t.formats import tiff
from a2t.registry import convert_bytes


def pack_msb(vals, bits):
    acc, nb, out = 0, 0, bytearray()
    for v in vals:
        acc, nb = (acc << bits) | v, nb + bits
        while nb >= 8:
            nb -= 8
            out.append((acc >> nb) & 255)
    if nb:
        out.append((acc << (8 - nb)) & 255)
    return bytes(out)


def cfa_tiff(w, h, bits, rows, lut=None, phot=32803, spp=1, bo="<"):
    data = b"".join(pack_msb(r, bits) if bits not in (8, 16) else
                    (bytes(r) if bits == 8 else struct.pack(f"{bo}{len(r)}H", *r)) for r in rows)
    ents = [(256, 4, [w]), (257, 4, [h]), (258, 3, [bits] * spp), (259, 3, [1]), (262, 3, [phot]), (273, 4, [0]),
            (277, 3, [spp]), (278, 4, [h]), (279, 4, [len(data)])]
    if phot == 32803:
        ents += [(33421, 3, [2, 2]), (33422, 1, [0, 1, 1, 2])]
    if lut:
        ents.append((50712, 3, lut))
    n = len(ents)
    extra_at = 8 + 2 + 12 * n + 4
    sizes = {1: 1, 3: 2, 4: 4}
    extra_len = sum(len(v) * sizes[t] for _g, t, v in ents if len(v) * sizes[t] > 4)
    data_at = extra_at + extra_len
    ifd, extra = bytearray(struct.pack(bo + "H", n)), bytearray()
    for tag, typ, vals in ents:
        if tag == 273:
            vals = [data_at]
        raw = b"".join(struct.pack(bo + {1: "B", 3: "H", 4: "I"}[typ], v) for v in vals)
        if len(raw) <= 4:
            ifd += struct.pack(bo + "HHI", tag, typ, len(vals)) + raw.ljust(4, b"\0")
        else:
            ifd += struct.pack(bo + "HHII", tag, typ, len(vals), extra_at + len(extra))
            extra += raw
    head = (b"II*\0" if bo == "<" else b"MM\0*") + struct.pack(bo + "I", 8)
    return head + bytes(ifd) + b"\0\0\0\0" + bytes(extra) + data


def _decode(data):
    t = tiff.Tiff(data)
    _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
    notes = {}
    return tiff.decode_samples(t, raw, notes), notes, t, raw


@pytest.mark.parametrize("bits", [8, 10, 12, 14, 16])
@pytest.mark.parametrize("bo", ["<", ">"])
def test_packed_cfa_samples(bits, bo):
    rnd = random.Random(bits)
    w, h = 13, 6  # odd width: rows end mid-byte for 10 / 12 / 14 bits (each row starts on a byte boundary)
    rows = [[rnd.randint(0, (1 << bits) - 1) for _ in range(w)] for _ in range(h)]
    (ww, hh, spp, b, fmt, phot, vals), notes, t, raw = _decode(cfa_tiff(w, h, bits, rows, bo=bo))
    assert (ww, hh, spp, b, phot) == (w, h, 1, bits, 32803) and not notes
    assert list(vals) == [v for r in rows for v in r]
    w2, h2, rgba, inotes = tiff.decode_image(t, raw)
    assert "not demosaiced" in inotes["cfa"] and len(rgba) == 4 * w * h


def test_linearization_table_applied():
    lut = [min(16383, (i * i) // 4) for i in range(200)]  # shorter than the code range: beyond the end -> last entry
    rows = [[0, 1, 50, 199, 200, 255]]
    (w, h, spp, bits, fmt, phot, vals), notes, t, raw = _decode(cfa_tiff(6, 1, 8, rows, lut=lut))
    assert list(vals) == [lut[0], lut[1], lut[50], lut[199], lut[199], lut[199]]
    assert bits == 14 and "LinearizationTable" in notes["linearization"]
    rep = convert_bytes(cfa_tiff(6, 1, 8, rows, lut=lut), "x.dng", Options())
    assert not rep.errors and "LinearizationTable" in repr(rep.data)


def test_linear_raw_uncompressed_rgb_12bit():
    rnd = random.Random(3)
    rows = [[rnd.randint(0, 4095) for _ in range(5 * 3)] for _ in range(4)]
    (w, h, spp, bits, fmt, phot, vals), notes, t, raw = _decode(cfa_tiff(5, 4, 12, rows, phot=34892, spp=3))
    assert (w, h, spp, bits, phot) == (5, 4, 3, 12, 34892) and list(vals) == [v for r in rows for v in r]
    w2, h2, rgba, _n = tiff.decode_image(t, raw)
    assert rgba[:3] == bytes(v >> 4 for v in rows[0][:3])
