"""Pure-Python JPEG pixel decoder (a2t.jpegdec) and its use in the jpeg converter and TIFF compression 7. Samples from
tools/gen_jpeg_samples.py (Pillow / libjpeg-turbo); decoded pixels must equal Pillow's RGBA exactly."""
import json
import os

import pytest

from conftest import SAMPLES
from a2t import jpegdec
from a2t.core import Options
from a2t.formats import tiff
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

PIL = pytest.importorskip("PIL.Image")
D = os.path.join(SAMPLES, "jpeg")
JPGS = sorted(n for n in os.listdir(D) if n.endswith(".jpg"))
TIFS = sorted(n for n in os.listdir(D) if n.endswith(".tif"))


def pillow_rgba(path):
    from PIL import ImageFile
    old = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    try:
        return PIL.open(path).convert("RGBA").tobytes()
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = old


@pytest.mark.parametrize("name", JPGS)
def test_pixels_match_libjpeg(name):
    p = os.path.join(D, name)
    dec = jpegdec.Decoder(open(p, "rb").read())
    assert jpegdec.to_rgba(*dec.decode()) == pillow_rgba(p)
    assert bool(dec.notes) == (name == "truncated.jpg")


@pytest.mark.parametrize("name", TIFS)
def test_tiff_jpeg_matches_libtiff(name):
    p = os.path.join(D, name)
    t = tiff.Tiff(open(p, "rb").read())
    _e, raw, _n = t.read_ifd(t.first, tiff.TAGS)
    assert raw[259][2] == 7 and tiff.decode_image(t, raw)[2] == pillow_rgba(p)


@pytest.mark.parametrize("name", JPGS + TIFS)
def test_report(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert not rep.errors and (bool(rep.warnings) == (name == "truncated.jpg"))
    if name.endswith(".jpg"):
        img = rep.data["image"]
        assert img["ascii_preview"] and img["top_colors"]
        assert img["decoded_as"] == {"g": "grayscale", "c": "CMYK (shown as RGB without ICC)"}.get(name[0], "RGB")
        md = render(rep, Options())
        assert "## Preview" in md or "Preview" in md
    else:
        assert rep.summary["images_decoded"] == 1
    json.dumps(rep.to_json(Options()))


def test_budget_and_unsupported_notes():
    data = open(os.path.join(D, "baseline_420.jpg"), "rb").read()
    with pytest.raises(jpegdec.JpegError, match="budget"):
        jpegdec.Decoder(data, max_pixels=100).decode()
    i = data.index(b"\xff\xc0")
    arith = data[:i] + b"\xff\xc9" + data[i + 2:]  # SOF9: arithmetic coding
    with pytest.raises(jpegdec.JpegError, match="arithmetic"):
        jpegdec.Decoder(arith).decode()
    rep = convert_bytes(arith, "x.jpg", Options())
    assert "arithmetic" in rep.data["image"]["note"] and not rep.warnings


@pytest.mark.parametrize("name", ["baseline_444_q100.jpg", "progressive_optimized_444.jpg", "gray.jpg", "gray_progressive.jpg"])
def test_dc_only_matches_libjpeg_eighth_scale(name):
    p = os.path.join(D, name)
    w, h, mode, px = jpegdec.Decoder(open(p, "rb").read(), dc_only=True).decode()
    ref = PIL.open(p)
    ref.draft(ref.mode, (ref.width // 8, ref.height // 8))  # libjpeg scale 1/8 (1x1 IDCT); exact without subsampling
    assert (w, h) == ref.size and px == ref.tobytes()


def test_big_jpeg_gets_dc_preview():
    import io
    im = PIL.open(os.path.join(D, "baseline_420.jpg")).convert("RGB").resize((1600, 1400))
    for prog in (False, True):
        b = io.BytesIO()
        im.save(b, "JPEG", quality=80, progressive=prog)
        rep = convert_bytes(b.getvalue(), "big.jpg", Options())
        img = rep.data["image"]
        assert img["scale"].startswith("1/8 (200x175)") and img["ascii_preview"] and not rep.warnings
        assert "scale 1/8" in render(rep, Options())


@pytest.mark.parametrize("orientation", range(1, 9))
def test_exif_orientation_applied_to_preview(orientation):
    import io
    from PIL import ImageOps
    from a2t.imaging import apply_orientation
    im = PIL.open(os.path.join(D, "baseline_444_q100.jpg"))
    exif = PIL.Exif()
    exif[0x0112] = orientation
    b = io.BytesIO()
    im.save(b, "JPEG", quality=100, subsampling=0, exif=exif.tobytes())
    data = b.getvalue()
    ref = ImageOps.exif_transpose(PIL.open(io.BytesIO(data))).convert("RGBA")
    w, h, rgba = apply_orientation(*jpegdec.Decoder(data).decode()[:2], jpegdec.to_rgba(*jpegdec.Decoder(data).decode()),
                                   orientation)
    assert (w, h) == ref.size and rgba == ref.tobytes()
    rep = convert_bytes(data, "o.jpg", Options())
    assert rep.data["exif"].get("Orientation") == orientation
    assert ("orientation" in rep.data["image"]) == (orientation != 1)
