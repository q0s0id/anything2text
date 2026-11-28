import hashlib
import json
import os

import pytest

from conftest import SAMPLES
from a2t import jpegdec
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "jpeg12")
EXPECTED = json.load(open(os.path.join(D, "expected.json")))


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_samples_match_libjpeg_turbo(name):
    """12-bit samples identical to libjpeg-turbo 3.2's djpeg -pnm with SIMD off (tools/gen_jpeg12_samples.py)."""
    dec = jpegdec.Decoder(open(os.path.join(D, name), "rb").read())
    w, h, mode, px = dec.decode()
    _m, prec, full = dec.full
    assert prec == 12 and max(full) <= 4095
    assert hashlib.sha256(b"".join(v.to_bytes(2, "big") for v in full)).hexdigest() == EXPECTED[name]
    assert list(px) == [v >> 4 for v in full]
    assert mode == ("L" if name.startswith("gray") else "RGB")
    assert bool(dec.notes) == name.startswith("cut_")


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_report(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert not rep.errors and bool(rep.warnings) == name.startswith("cut_")
    img = rep.data["image"]
    assert img["precision"].startswith("12-bit samples (DCT)") and img["sample_range"] and img["ascii_preview"]
    assert "Preview" in render(rep, Options())
    json.dumps(rep.to_json(Options()))


def test_dc_preview_12bit():
    """1/8-scale DC preview (jpeg_idct_1x1 with the 12-bit range limit) for 4:4:4 / grey."""
    data = open(os.path.join(D, "rgb_444_optimized.jpg"), "rb").read()
    dec = jpegdec.Decoder(data, dc_only=True)
    w, h, mode, px = dec.decode()
    assert (w, h) == (4, 3) and len(dec.full[2]) == 4 * 3 * 3 and max(dec.full[2]) <= 4095
    full = jpegdec.Decoder(data)
    full.decode()
    # each DC sample is close to the mean of its 8x8 block
    fw = 30
    blk = [full.full[2][3 * (y * fw + x)] for y in range(8) for x in range(8)]
    assert abs(dec.full[2][0] - sum(blk) / 64) < 64
