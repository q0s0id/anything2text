"""TIFF / BigTIFF / DNG converter (a2t.formats.tiff). Samples from tools/gen_tiff_samples.py (Pillow + libtiff);
decoded pixels must equal Pillow's RGBA for every page."""
import json
import os

import pytest

from conftest import SAMPLES
from a2t.core import Options, jsonable
from a2t.formats import tiff
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

PIL = pytest.importorskip("PIL.Image")
D = os.path.join(SAMPLES, "tiff")
FILES = sorted(os.listdir(D))


def pages(path):
    im = PIL.open(path)
    out = []
    for i in range(getattr(im, "n_frames", 1)):
        im.seek(i)
        out.append(im.convert("RGBA").tobytes())
    return out


@pytest.mark.parametrize("name", FILES)
def test_pixels_match_pillow(name):
    p = os.path.join(D, name)
    data = open(p, "rb").read()
    t = tiff.Tiff(data)
    off, got = t.first, []
    while off:
        _e, raw, off = t.read_ifd(off, tiff.TAGS)
        got.append(tiff.decode_image(t, raw)[2])
    assert got == pages(p)


@pytest.mark.parametrize("name", FILES)
def test_report(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert rep.format_id == "tiff", rep.format_id
    assert not rep.errors and not rep.warnings
    assert rep.summary["images_decoded"] == rep.summary["pages"] >= 1
    assert len(rep.children) == rep.summary["images_decoded"]
    json.dumps(rep.to_json(Options()))
    render(rep, Options())


def test_details():
    r = convert_file(os.path.join(D, "multipage.tif"), Options())
    assert r.summary["pages"] == 3 and r.summary["ImageDescription"] == "a2t multi-page sample"
    r = convert_file(os.path.join(D, "bigtiff.tif"), Options())
    assert r.data["variant"] == "BigTIFF"
    r = convert_file(os.path.join(D, "fake.dng"), Options())
    assert r.data["dng_version"].startswith("1") and r.summary["UniqueCameraModel"] == "a2t Test Camera"
    assert r.summary["variant"] == "DNG TIFF"
    r = convert_file(os.path.join(D, "big_lzw.tif"), Options())
    names = {e["name"] for e in r.data["ifds"][0]["entries"]}
    assert {"StripOffsets", "RowsPerStrip", "Compression"} <= names


def test_damaged_does_not_crash():
    data = open(os.path.join(D, "rgb_tiff_lzw.tif"), "rb").read()
    for cut in (8, 20, 100, len(data) // 2):
        convert_bytes(data[:cut], "x.tif", Options())
    r = convert_bytes(b"II*\0\xff\xff\xff\x7f", "x.tif", Options())
    assert r.summary["ifds"] == 0


def test_tiled():
    # hand-built tiles (16x16, partial edge tiles, Deflate + predictor 2 / uncompressed gray)
    for name, mode, size in (("tiled_rgb_deflate_pred.tif", "RGB", (37, 23)), ("tiled_gray_raw.tif", "L", (40, 33))):
        p = os.path.join(D, name)
        r = convert_file(p, Options())
        names = {e["name"] for e in r.data["ifds"][0]["entries"]}
        assert {"TileWidth", "TileLength", "TileOffsets", "TileByteCounts"} <= names
        assert r.summary["images_decoded"] == 1 and not r.errors and not r.warnings
        t = tiff.Tiff(open(p, "rb").read())
        _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
        im = PIL.open(p)
        assert im.mode == mode and im.size == size
        assert tiff.decode_image(t, raw)[2] == im.convert("RGBA").tobytes()


@pytest.mark.parametrize("orientation", range(1, 9))
def test_orientation_applied_to_preview(orientation):
    """Orientation (tag 274) turns the ASCII preview / stats upright like Pillow's exif_transpose; the PNG child keeps
    the stored pixel order."""
    import io
    from PIL import ImageOps
    from a2t.imaging import stats_and_preview
    im = PIL.new("RGB", (37, 21))
    im.putdata([((x * 7) % 256, (y * 11) % 256, (x * y) % 256) for y in range(21) for x in range(37)])
    b = io.BytesIO()
    im.save(b, "TIFF", tiffinfo={274: orientation})
    data = b.getvalue()
    ref = ImageOps.exif_transpose(PIL.open(io.BytesIO(data))).convert("RGBA")
    rep = convert_bytes(data, "o.tif", Options())
    px = rep.data["ifds"][0]["image"]["pixels"]
    assert px["ascii_preview"] == stats_and_preview(*ref.size, ref.tobytes())["ascii_preview"]
    assert px["top_colors"] == stats_and_preview(*ref.size, ref.tobytes())["top_colors"]
    assert ("orientation" in px) == (orientation != 1)
    assert rep.children[0].summary["size"] == "37×21"
