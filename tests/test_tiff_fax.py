"""CCITT bilevel TIFFs (a2t.ccitt: compression 2 / 3 / 4) and zstd TIFF strips. Samples from
tools/gen_tiff_fax_samples.py: the same 1-bit page in every CCITT flavour must decode to the same pixels (and to
Pillow's for T.4 / T.6); a damaged T.6 strip decodes up to the damage with one warning."""
import json
import os

import pytest

from conftest import SAMPLES
from a2t import ccitt
from a2t.core import Options
from a2t.formats import tiff
from a2t.markdown import render
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "tiff_fax")
FAX = sorted(n for n in os.listdir(D) if n.startswith("fax_"))


def decoded(name):
    t = tiff.Tiff(open(os.path.join(D, name), "rb").read())
    _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
    return tiff.decode_image(t, raw)


def test_all_flavours_identical():
    assert len(FAX) == 6
    ref = decoded("fax_g4.tif")[2]
    for name in FAX:
        assert decoded(name)[2] == ref, name
    assert 0 < ref[0::4].count(0) < len(ref) // 8  # some black, mostly white


@pytest.mark.parametrize("name", [n for n in FAX if n != "fax_rle.tif"])
def test_matches_pillow(name):
    PIL = pytest.importorskip("PIL.Image")
    assert decoded(name)[2] == PIL.open(os.path.join(D, name)).convert("RGBA").tobytes()


@pytest.mark.parametrize("name", FAX + ["rgb_zstd.tif"])
def test_report(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert rep.format_id == "tiff" and not rep.errors and not rep.warnings
    assert rep.summary["images_decoded"] == 1 and len(rep.children) == 1
    json.dumps(rep.to_json(Options()))
    render(rep, Options())


def test_damaged_partial():
    rep = convert_file(os.path.join(D, "damaged_g4.tif"), Options())
    assert rep.summary["images_decoded"] == 1 and len(rep.warnings) == 1 and "row" in str(rep.warnings[0])
    good, part = decoded("fax_g4.tif")[2], decoded("damaged_g4.tif")[2]
    rb = 301 * 4
    same = next(y for y in range(97) if good[y * rb:(y + 1) * rb] != part[y * rb:(y + 1) * rb])
    # rows after the damage are code-white (0 bits, like libtiff's fill), shown per the photometric
    assert 20 < same < 90 and len(set(part[95 * rb:96 * rb:4])) == 1 and len(set(good[95 * rb:96 * rb:4])) == 2


def test_zstd_pixels():
    w, h, rgba, _n = decoded("rgb_zstd.tif")
    assert (w, h) == (37, 23) and rgba[4 * (5 * 37 + 3):4 * (5 * 37 + 3) + 3] == bytes((21, 55, 15))


def test_ccitt_rle_rows_byte_aligned():
    # white 2, black 1 | align | white 1, black 2 (byte-aligned rows; Pillow 13.0 decoded a few such random streams differently from their source image)
    rows, problem = ccitt.decode(bytes((0b01110100, 0b00011111)), 2, 3, 2)
    assert problem is None and rows == bytes((0b00100000, 0b01100000))


def test_ccitt_garbage_is_reported_not_raised():
    rows, problem = ccitt.decode(b"\x00\x00\x00\xff" * 4, 4, 64, 8)
    assert problem and len(rows) == 8 * 8
