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
    lossless = data[:i] + b"\xff\xc3" + data[i + 2:]  # SOF3: lossless
    with pytest.raises(jpegdec.JpegError, match="lossless"):
        jpegdec.Decoder(lossless).decode()
    rep = convert_bytes(lossless, "x.jpg", Options())
    assert "lossless" in rep.data["image"]["note"] and not rep.warnings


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


def _exif_with_thumbnail(thumb: bytes, orientation: int = 1) -> bytes:
    """A hand-built little-endian Exif block: IFD0 (Make, Orientation, ExifIFD, GPSIFD) -> Exif IFD (ExifVersion as
    UNDEFINED, LensModel) + GPS IFD (GPSTimeStamp, GPSDateStamp) + IFD1 (old-JPEG thumbnail pointer)."""
    import struct

    def ifd(entries, nxt, base):  # entries: (tag, type, count, value bytes); data area after the IFD
        n = len(entries)
        data_off = base + 2 + n * 12 + 4
        head, data = struct.pack("<H", n), b""
        for tag, typ, cnt, val in entries:
            if len(val) <= 4:
                head += struct.pack("<HHI", tag, typ, cnt) + val.ljust(4, b"\0")
            else:
                head += struct.pack("<HHII", tag, typ, cnt, data_off + len(data))
                data += val + b"\0" * (len(val) & 1)
        return head + struct.pack("<I", nxt) + data

    make = b"a2t thumb cam\0"
    # fixed layout: IFD0 at 8, Exif IFD at 200, GPS IFD at 300, IFD1 at 400, thumbnail at 500
    ifd0 = ifd([(0x010F, 2, len(make), make), (0x0112, 3, 1, struct.pack("<H", orientation)),
                (0x8769, 4, 1, struct.pack("<I", 200)), (0x8825, 4, 1, struct.pack("<I", 300))], 400, 8)
    lens = b"a2t lens\0"
    exif_ifd = ifd([(0x9000, 7, 4, b"0232"), (0xA300, 7, 1, b"\x03"), (0xA434, 2, len(lens), lens)], 0, 200)
    gps = ifd([(7, 5, 3, struct.pack("<6I", 12, 1, 34, 1, 56, 1)), (16, 2, 2, b"T\0"),
                (29, 2, 11, b"2026:11:29\0")], 0, 300)
    ifd1 = ifd([(0x0103, 3, 1, struct.pack("<H", 6)), (0x0201, 4, 1, struct.pack("<I", 500)),
                (0x0202, 4, 1, struct.pack("<I", len(thumb)))], 0, 400)
    t = bytearray(b"II*\0" + struct.pack("<I", 8))
    for off, part in ((8, ifd0), (200, exif_ifd), (300, gps), (400, ifd1), (500, thumb)):
        assert len(t) <= off
        t += b"\0" * (off - len(t)) + part
    return bytes(t)


def _jpeg_with_thumbnail(orientation=1, size=(64, 40)):
    import io
    big = PIL.new("RGB", size)
    big.putdata([((x * 4) % 256, (y * 6) % 256, 128) for y in range(size[1]) for x in range(size[0])])
    small = big.resize((16, 10))
    tb = io.BytesIO()
    small.save(tb, "JPEG", quality=90)
    b = io.BytesIO()
    big.save(b, "JPEG", quality=90, exif=b"Exif\0\0" + _exif_with_thumbnail(tb.getvalue(), orientation))
    return b.getvalue(), tb.getvalue()


def test_exif_ifds_named_and_thumbnail_child():
    data, tb = _jpeg_with_thumbnail()
    rep = convert_bytes(data, "t.jpg", Options())
    ex = rep.data["exif"]
    assert ex["Make"] == "a2t thumb cam" and ex["ExifVersion"] == "0232" and ex["LensModel"] == "a2t lens"
    assert ex["GPSTimeStamp"] == [12.0, 34.0, 56.0] and ex["GPSDateStamp"] == "2026:11:29"
    assert ex["GPSImgDirectionRef"] == "T" and ex["FileSource"] == "03" and not [k for k in ex if "0x" in k]
    assert "Compression" not in ex  # IFD1 tags do not overwrite IFD0
    app1 = next(s for s in rep.data["segments"] if s["marker"] == "APP1")
    assert app1["decoded"]["ifd1"]["JPEGInterchangeFormatLength"] == len(tb)
    th = rep.data["exif_thumbnail"]
    assert data[th["offset"]:th["offset"] + th["length"]] == tb and "used_for_preview" not in th
    child = rep.children[0]
    assert child.source["path"].endswith("!/exif_thumbnail.jpg") and child.data["frame"]["width"] == 16
    assert rep.data["image"]["ascii_preview"] and "preview_source" not in rep.data["image"]


@pytest.mark.parametrize("orientation", [1, 6])
def test_exif_thumbnail_is_fallback_preview(monkeypatch, orientation):
    from PIL import ImageOps
    from a2t.imaging import stats_and_preview
    import io
    data, tb = _jpeg_with_thumbnail(orientation)
    monkeypatch.setattr(jpegdec, "MAX_PIXELS", 100)
    monkeypatch.setattr(jpegdec, "MAX_DC_PIXELS", 200)
    rep = convert_bytes(data, "t.jpg", Options())
    img = rep.data["image"]
    assert "over the pure-Python JPEG decode budget" in img["note"]
    assert img["preview_source"].startswith("Preview from the Exif thumbnail")
    ref = PIL.open(io.BytesIO(tb)).convert("RGBA")
    if orientation == 6:
        ref = ref.transpose(PIL.Transpose.ROTATE_270)
    assert img["ascii_preview"] == stats_and_preview(*ref.size, ref.tobytes())["ascii_preview"]
    assert ("orientation" in img) == (orientation == 6) and rep.data["exif_thumbnail"]["used_for_preview"]
    assert "Preview from the Exif thumbnail" in render(rep, Options())


def test_tiff_interchange_jpeg_thumbnail():
    """A TIFF / Exif IFD1 that only points at a JPEG stream (JPEGInterchangeFormat, compression 6) is decoded."""
    import io
    big = PIL.new("RGB", (24, 16), (200, 30, 60))
    tb = io.BytesIO()
    big.save(tb, "JPEG", quality=95)
    data = _exif_with_thumbnail(tb.getvalue())
    rep = convert_bytes(data, "thumb.tif", Options())
    ifd1 = next(i for i in rep.data["ifds"] if i["label"] == "IFD1")
    img = ifd1["image"]
    assert (img["width"], img["height"]) == (24, 16) and img["decode_notes"]["source"].startswith("JPEGInterchangeFormat")
    ref = PIL.open(io.BytesIO(tb.getvalue())).convert("RGBA")
    from a2t.imaging import stats_and_preview
    assert img["pixels"]["top_colors"] == stats_and_preview(24, 16, ref.tobytes())["top_colors"]
    assert rep.summary["images_decoded"] == 1


def test_mpo_entries_become_children():
    """Multi-Picture Format (Pillow writes MPO): the MP index is decoded and the second image is a child JPEG."""
    import io
    a = PIL.new("RGB", (32, 24), (250, 10, 10))
    b = PIL.new("RGB", (16, 12), (10, 10, 250))
    buf = io.BytesIO()
    a.save(buf, "MPO", save_all=True, append_images=[b], quality=95)
    data = buf.getvalue()
    rep = convert_bytes(data, "pair.mpo.jpg", Options())
    mpf = rep.data["mpf"]
    assert mpf["number_of_images"] == 2 and len(mpf["entries"]) == 2 and mpf["entries"][0]["file_offset"] == 0
    e2 = mpf["entries"][1]
    ref = PIL.open(io.BytesIO(data))
    ref.seek(1)
    after = rep.data["after_eoi"]
    assert [x["offset"] for x in after] == [e2["file_offset"]] and after[0]["what"].startswith("MPF entry 2")
    child = next(c for c in rep.children if c.source["path"].endswith("!/mpf_image2.jpg"))
    assert child.data["frame"]["width"] == 16 and child.data["image"]["top_colors"][0]["rgba"].startswith("#0")
    assert not [u for u in rep.unparsed if u.label == "bytes after EOI"]
    assert "Images after the primary image" in render(rep, Options())


def test_appended_jpegs_become_children():
    import io
    parts = []
    for c in ((255, 0, 0), (0, 255, 0), (0, 0, 255)):
        b = io.BytesIO()
        PIL.new("RGB", (8, 8), c).save(b, "JPEG")
        parts.append(b.getvalue())
    data = parts[0] + b"\0\0" + parts[1] + parts[2] + b"tail"
    rep = convert_bytes(data, "cat.jpg", Options())
    after = rep.data["after_eoi"]
    assert [(x["offset"], x["length"]) for x in after] == [(len(parts[0]) + 2, len(parts[1])),
                                                           (len(parts[0]) + 2 + len(parts[1]), len(parts[2]) + 4)]
    assert [u.label for u in rep.unparsed] == ["padding after EOI"]
    last = next(c for c in rep.children if c.source["path"].endswith("!/appended2.jpg"))
    assert [u.label for u in last.unparsed] == ["bytes after EOI"]


_REF_SCRIPT = """
import hashlib, sys
from PIL import Image, ImageFile
ImageFile.LOAD_TRUNCATED_IMAGES = True
for p in sys.argv[1:]:
    print(hashlib.sha256(Image.open(p).convert("RGBA").tobytes()).hexdigest())
"""


def _progressive_sample(w, h, sub, restart=0, gray=False):
    import io
    import random
    from PIL import Image
    r = random.Random(w * 7 + h)
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = ((x * 5 + r.randrange(30)) & 255, (y * 4 + x) & 255,
                        (r.randrange(80) + 90) if (x // 12 + y // 9) % 2 else 30)
    if gray:
        im = im.convert("L")
    kw = {"quality": 85, "progressive": True}
    if not gray:
        kw["subsampling"] = sub
    if restart:
        kw["restart_marker_blocks"] = restart
    b = io.BytesIO()
    im.save(b, "JPEG", **kw)
    return b.getvalue()


def test_incomplete_progressive_block_smoothing(tmp_path):
    """Progressive JPEGs cut at scan boundaries and inside scans (with and without restart intervals): libjpeg-turbo
    estimates the missing low AC coefficients (and, with no AC data yet, the DC) from the neighbouring blocks' DC
    values. Reference: Pillow in a subprocess with JSIMD_FORCENONE=1 (the SIMD IDCT saturates differently on the
    garbage block decoded from zero bits where the data ends)."""
    import hashlib
    import subprocess
    import sys
    cases = []
    for k, (w, h, sub, rst, gray) in enumerate([(37, 29, 0, 0, True), (61, 45, 2, 0, False), (50, 33, 1, 0, False),
                                                (64, 48, 2, 4, False), (120, 17, 2, 0, False)]):
        d = _progressive_sample(w, h, sub, rst, gray)
        sos = [i for i in range(len(d) - 1) if d[i] == 0xFF and d[i + 1] == 0xDA]
        cuts = list(sos[1:])
        for i in sos:  # inside each scan's entropy-coded data (a cut inside a marker segment is Pillow-specific)
            a = i + 2 + int.from_bytes(d[i + 2:i + 4], "big")
            b = a
            while not (d[b] == 0xFF and d[b + 1] != 0 and not 0xD0 <= d[b + 1] <= 0xD7):
                b += 1
            cuts += [a + (b - a) // 3, a + 2 * (b - a) // 3, b - 1]
        for j, cut in enumerate(cuts):
            p = tmp_path / f"c{k}_{j}.jpg"
            p.write_bytes(d[:cut])
            cases.append(p)
    env = dict(os.environ, JSIMD_FORCENONE="1")
    ref = subprocess.run([sys.executable, "-c", _REF_SCRIPT, *map(str, cases)], env=env, capture_output=True,
                         text=True, check=True).stdout.split()
    assert len(ref) == len(cases)
    smoothed = 0
    for p, want in zip(cases, ref):
        dec = jpegdec.Decoder(p.read_bytes())
        got = hashlib.sha256(jpegdec.to_rgba(*dec.decode())).hexdigest()
        assert got == want, p.name
        smoothed += dec._smoothing_ok()
    assert smoothed > len(cases) // 2


def test_lone_ff_at_end_is_not_entropy_data():
    segs, end = jpegdec._segments(b"\x12\x34\xff", 0)
    assert segs == [b"\x12\x34"] and end == 3


ARITH = [n for n in JPGS if "arith" in n]


def test_arithmetic_samples_present():
    assert len(ARITH) == 5


@pytest.mark.parametrize("name", ARITH)
def test_arithmetic_report(name):
    rep = convert_file(os.path.join(D, name), Options())
    frame = next(s["decoded"] for s in rep.data["segments"] if s["marker"].startswith("SOF"))
    assert frame["process"] == ("SOF10 progressive, arithmetic" if "progressive" in name or "dac" in name
                                else "SOF9 extended, arithmetic")
    dac = [s for s in rep.data["segments"] if s["marker"] == "DAC"]
    assert dac
    want = {"L": 2, "U": 4} if "dac" in name else {"L": 0, "U": 1}
    assert {k: dac[0]["decoded"][0][k] for k in "LU"} == want and dac[0]["decoded"][0]["table"] == "DC0"
    assert "pixels not decoded" not in json.dumps(rep.data["image"])


# libjpeg-turbo 3.2 djpeg (SIMD off) on the cut files; Pillow cannot be the reference here: its suspending source
# cannot feed libjpeg's arithmetic decoder (it fails on any arithmetic JPEG longer than its read buffer, too)
ARITH_CUTS = [("arith_progressive_422_restart.jpg", .6, "2ec4ab26be9cea6480b900a0f16172fe5bce2038fad06537e3f387f7f28ff03b"),
              ("arith_baseline_420.jpg", .67, "0d5038d34352697d4a877f3f0632683ff61f9e0959a1094e3b096513ebfaaec4"),
              ("arith_progressive_444.jpg", .3, "94c14dcdfb15ec8950b443381370ff11338d9d8bede7c3d2d81e1232715f6fa9")]


@pytest.mark.parametrize("name,frac,sha", ARITH_CUTS)
def test_arithmetic_cut_files_match_libjpeg(name, frac, sha):
    import hashlib
    data = open(os.path.join(D, name), "rb").read()
    dec = jpegdec.Decoder(data[:int(len(data) * frac)])
    assert hashlib.sha256(jpegdec.to_rgba(*dec.decode())).hexdigest() == sha
    assert dec.notes


def test_arithmetic_corrupt_data_is_contained():
    import random
    data = bytearray(open(os.path.join(D, "arith_progressive_422_restart.jpg"), "rb").read())
    sos = data.index(b"\xff\xda")
    rnd = random.Random(7)
    for _ in range(40):
        d = bytearray(data)
        for _ in range(3):
            d[rnd.randrange(sos + 12, len(d) - 2)] = rnd.randrange(256)
        try:
            w, h, mode, px = jpegdec.Decoder(bytes(d)).decode()
        except jpegdec.JpegError:
            continue
        assert (w, h, mode) == (77, 53, "RGB") and len(px) == 77 * 53 * 3


def test_cut_refinement_scan_new_coefficient_past_se(tmp_path):
    """A quality-100 progressive 4:2:0 file cut inside an AC refinement scan: the zero bits after the cut can decode
    a newly non-zero coefficient whose run passes Se; libjpeg still stores it at jpeg_natural_order[k] (k = Se + 1,
    64 -> 63 through the padded table). a2t used to drop it (found with libjpeg-turbo 3.2 cut-point sweeps)."""
    import hashlib
    import io
    import random
    import subprocess
    import sys
    from PIL import Image
    rnd = random.Random(0)
    w, h = rnd.randint(30, 70), rnd.randint(30, 70)
    im = Image.new("RGB", (w, h))
    im.putdata([((x * 7 + y * 3 + rnd.randint(0, 60)) % 256, (y * 5 + rnd.randint(0, 90)) % 256,
                 (x * y + rnd.randint(0, 40)) % 256) for y in range(h) for x in range(w)])
    b = io.BytesIO()
    im.save(b, "JPEG", quality=100, progressive=True, subsampling=2)
    d = b.getvalue()
    sos = [i for i in range(len(d) - 1) if d[i] == 0xFF and d[i + 1] == 0xDA]
    cases = []
    for i in sos:  # 8 cut points inside each scan's entropy-coded data
        a = i + 2 + int.from_bytes(d[i + 2:i + 4], "big")
        e = a
        while not (d[e] == 0xFF and d[e + 1] != 0 and not 0xD0 <= d[e + 1] <= 0xD7):
            e += 1
        for cut in range(a + 1, e, max(1, (e - a) // 8)):
            p = tmp_path / f"r{len(cases)}.jpg"
            p.write_bytes(d[:cut])
            cases.append(p)
    env = dict(os.environ, JSIMD_FORCENONE="1")
    ref = subprocess.run([sys.executable, "-c", _REF_SCRIPT, *map(str, cases)], env=env, capture_output=True,
                         text=True, check=True).stdout.split()
    for p, want in zip(cases, ref):
        assert hashlib.sha256(jpegdec.to_rgba(*jpegdec.Decoder(p.read_bytes()).decode())).hexdigest() == want, p.name
