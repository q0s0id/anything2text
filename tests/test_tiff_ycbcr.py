"""Packed YCbCr TIFFs (photometric 6 with none / Deflate, YCbCrSubSampling 1x1 – 4x2, strips and tiles, custom
YCbCrCoefficients / ReferenceBlackWhite): RGB identical to libtiff's TIFFReadRGBAImage (tools/gen_tiff_ycbcr_samples.py,
tools/crosscheck_tiff_ycbcr.py)."""
import hashlib
import json
import os

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import tiff
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "tiff_ycbcr")
EXPECTED = json.load(open(os.path.join(D, "expected.json")))


def _open(data):
    t = tiff.Tiff(data)
    _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
    return t, raw


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_rgb_matches_libtiff(name):
    w, h, sha = EXPECTED[name]
    t, raw = _open(open(os.path.join(D, name), "rb").read())
    notes = {}
    ww, hh, spp, bits, fmt, phot, vals = tiff.decode_samples(t, raw, notes)
    assert (ww, hh, spp, bits, phot) == (w, h, 3, 8, 2) and not notes.get("problems")
    assert hashlib.sha256(bytes(vals)).hexdigest() == sha
    w2, h2, rgba, _n = tiff.decode_image(t, raw)
    assert rgba[:3] == bytes(vals[:3]) and len(rgba) == 4 * w * h


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_report(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert not rep.errors
    assert "not decoded" not in json.dumps(rep.data["ifds"][0].get("image", {}))


def test_default_tables_are_libtiffs():
    """No YCbCrCoefficients / ReferenceBlackWhite: Y passes through, neutral chroma gives grey."""
    ytab, crr, cbb, crg, cbg = tiff._ycbcr_tables({})
    assert ytab == list(range(256)) and crr[128] == cbb[128] == 0 and (cbg[128] + crg[128]) >> 16 == 0
    assert (crr[255], cbb[255], crr[0], cbb[0]) == (178, 225, -179, -227)


def test_short_data_and_rejected_layouts():
    data = bytearray(open(os.path.join(D, "sub11_strips.tif"), "rb").read())
    t, raw = _open(bytes(data[:len(data) - 500]))  # strip data cut short: the rest comes out from zero bytes
    w, h, spp, bits, fmt, phot, vals = tiff.decode_samples(t, raw, {})
    assert len(vals) == w * h * 3
    t, raw = _open(bytes(data))
    raw[530] = (raw[530][0], raw[530][1], [1, 2], raw[530][3]) if len(raw[530]) > 3 else (raw[530][0], raw[530][1], [1, 2])
    with pytest.raises(ValueError, match="YCbCrSubSampling"):
        tiff.decode_samples(t, raw, {})


@pytest.mark.parametrize("name", ["tiff/tiled_gray_raw.tif", "tiff/tiled_rgb_deflate_pred.tif", "tiff_ycbcr/sub21_tiles.tif"])
def test_huge_tile_size_rejected_without_allocating(name):
    """Fuzz find (2026-11-29): a bit flip in TileLength (32 -> 134217760) made the strip / tile buffer tile-sized
    (gigabytes, the box ran out of memory) although the image is 30x29. Tiles over the pixel budget are refused, and
    a piece's buffer only covers the rows inside the image."""
    t, raw = _open(open(os.path.join(SAMPLES, name), "rb").read())
    ent = raw[323]
    raw[323] = ent[:2] + (134217760,) + ent[3:]
    with pytest.raises(ValueError, match="tile size"):
        tiff.decode_samples(t, raw, {})
    rep = convert_file(os.path.join(SAMPLES, name), Options())
    assert not rep.errors
