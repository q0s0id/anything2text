"""TIFF high bit depths / predictors / planar / CMYK / sub-byte samples (tools/gen_tiff_samples.py, tifffile).
Raw samples must equal tifffile's; 8-bit previews must equal Pillow's where Pillow decodes the same layout."""
import json
import os

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import tiff
from a2t.markdown import render
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "tiff_deep")
FILES = sorted(os.listdir(D))


def ifd0(name):
    t = tiff.Tiff(open(os.path.join(D, name), "rb").read())
    _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
    return t, raw


@pytest.mark.parametrize("name", FILES)
def test_samples_match_tifffile(name):
    np = pytest.importorskip("numpy")
    tifffile = pytest.importorskip("tifffile")
    ref = tifffile.imread(os.path.join(D, name))
    w, h, spp, bits, fmt, phot, vals = tiff.decode_samples(*ifd0(name))
    if ref.ndim == 3 and ref.shape[0] == spp and ref.shape[-1] != spp:
        ref = np.moveaxis(ref, 0, -1)
    assert (w, h) == (ref.shape[1], ref.shape[0])
    assert np.array_equal(np.array(vals, dtype=ref.dtype), ref.reshape(-1))


@pytest.mark.parametrize("name", ["cmyk.tif", "rgb_planar_lzw.tif", "gray4.tif", "gray2_miniswhite.tif"])
def test_preview_matches_pillow(name):
    PIL = pytest.importorskip("PIL.Image")
    assert tiff.decode_image(*ifd0(name))[2] == PIL.open(os.path.join(D, name)).convert("RGBA").tobytes()


def test_display_mapping():
    _w, _h, rgba, notes = tiff.decode_image(*ifd0("gray16_lzw_pred.tif"))
    assert ">> 8" in notes["display_mapping"]
    _w, _h, rgba, notes = tiff.decode_image(*ifd0("float32_deflate_fpred.tif"))
    lo, hi = notes["sample_range"]
    assert lo < -900 and hi > 900 and min(rgba[0::4]) == 0 and max(rgba[0::4]) == 255
    assert "CMYK" in tiff.decode_image(*ifd0("cmyk.tif"))[3]["display_mapping"]


@pytest.mark.parametrize("name", FILES)
def test_report(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert rep.format_id == "tiff" and not rep.errors and not rep.warnings
    assert rep.summary["images_decoded"] == 1 and len(rep.children) == 1
    json.dumps(rep.to_json(Options()))
    render(rep, Options())
