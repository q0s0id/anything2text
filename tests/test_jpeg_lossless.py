import hashlib
import json
import os

import pytest

from conftest import SAMPLES
from a2t import jpegdec
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "jpeg_lossless")
EXPECTED = json.load(open(os.path.join(D, "expected.json")))


def sample_bytes(full, prec):
    return bytes(full) if prec <= 8 else b"".join(v.to_bytes(2, "big") for v in full)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_samples_match_libjpeg_turbo(name):
    """Full-precision samples identical to libjpeg-turbo 3.2's djpeg -pnm (hash recorded by
    tools/gen_jpeg_lossless_samples.py)."""
    dec = jpegdec.Decoder(open(os.path.join(D, name), "rb").read())
    w, h, mode, px = dec.decode()
    _mode, prec, full = dec.full
    assert hashlib.sha256(sample_bytes(full, prec)).hexdigest() == EXPECTED[name]
    assert mode == ("L" if name.startswith(("gray", "cut_gray")) else "RGB")
    assert len(px) == w * h * (1 if mode == "L" else 3)
    assert bool(dec.notes) == name.startswith("cut_")


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_report(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert not rep.errors and bool(rep.warnings) == name.startswith("cut_")
    assert rep.summary["process"] == "SOF3 lossless"
    img = rep.data["image"]
    assert img["ascii_preview"] and img["top_colors"]
    import re
    prec = int(re.search(r"_(\d+)bit", name).group(1))
    if prec != 8:
        assert img["precision"].startswith(f"{prec}-bit") and img["sample_range"]
    sos = [s for s in rep.data["segments"] if s["marker"] == "SOS"][0]["decoded"]
    assert 1 <= sos["predictor"] <= 7 and "point_transform" in sos
    assert "Preview" in render(rep, Options())
    json.dumps(rep.to_json(Options()))


def test_preview_scaling_and_ranges():
    dec = jpegdec.Decoder(open(os.path.join(D, "gray_16bit_psv7.jpg"), "rb").read())
    w, h, mode, px = dec.decode()
    full = dec.full[2]
    assert list(px) == [v >> 8 for v in full]
    dec = jpegdec.Decoder(open(os.path.join(D, "gray_4bit_psv4_pt1.jpg"), "rb").read())
    w, h, mode, px = dec.decode()
    assert max(dec.full[2]) <= 15 and list(px) == [(v * 255 + 7) // 15 for v in dec.full[2]]


def test_two_component_dng_style_tile():
    """DNG LJ92 tiles: two components interleaved column by column (built by patching a 2-component frame from
    two single-component files is not possible, so construct a minimal stream by hand: predictor 1, 8x2, 16-bit)."""
    import struct
    w, h = 4, 2
    # Huffman table: one code length-1 symbol 0 (difference 0) and one length-2 symbol 16 is not needed; use
    # categories 0 and 15 so every difference is 0 -> every sample is the initial predictor 2^(16-0-1)
    dht = b"\xff\xc4" + struct.pack(">H", 2 + 17 + 1) + b"\x00" + bytes([1] + [0] * 15) + b"\x00"
    sof = b"\xff\xc3" + struct.pack(">HBHHB", 8 + 3 * 2, 16, h, w, 2) + b"\x01\x11\x00\x02\x11\x00"
    sos = b"\xff\xda" + struct.pack(">HB", 6 + 2 * 2, 2) + b"\x01\x00\x02\x00" + b"\x01\x00\x00"
    data = b"\xff\xd8" + dht + sof + sos + b"\x00" * 2 + b"\xff\xd9"
    dec = jpegdec.Decoder(data)
    w2, h2, mode, px = dec.decode()
    assert (w2, h2, mode) == (8, 2, "L") and set(dec.full[2]) == {32768}
    assert any("interleaved" in n for n in dec.notes)


def test_bad_scan_parameters_and_budget():
    data = open(os.path.join(D, "gray_8bit_psv1.jpg"), "rb").read()
    i = data.index(b"\xff\xda")
    ln = int.from_bytes(data[i + 2:i + 4], "big")
    bad = bytearray(data)
    bad[i + 2 + ln - 3] = 9  # predictor 9
    with pytest.raises(jpegdec.JpegError, match="lossless scan parameters"):
        jpegdec.Decoder(bytes(bad)).decode()
    with pytest.raises(jpegdec.JpegError, match="budget"):
        jpegdec.Decoder(data, max_pixels=10).decode()
    rep = convert_bytes(bytes(bad), "x.jpg", Options())
    assert "pixels not decoded" in rep.data["image"]["note"]


def test_corrupt_data_is_contained():
    import random
    data = bytearray(open(os.path.join(D, "rgb_16bit_psv3_restart.jpg"), "rb").read())
    sos = data.index(b"\xff\xda")
    rnd = random.Random(3)
    for _ in range(60):
        d = bytearray(data)
        for _ in range(3):
            d[rnd.randrange(sos + 14, len(d) - 2)] = rnd.randrange(256)
        try:
            w, h, mode, px = jpegdec.Decoder(bytes(d)).decode()
        except jpegdec.JpegError:
            continue
        assert len(px) == w * h * 3
