"""Windows bitmaps / icons (a2t.formats.bmpico). Samples: Pillow-written (tools/gen_bmp_samples.py) plus hand-built
DIB variants below (CORE header, 4/16 bpp, bit fields, top-down, V5 alpha masks, RLE8/RLE4 with deltas and absolute
runs, palette icons with AND masks); every decoded pixel is compared with Pillow's own decoder."""
import glob
import io
import os
import struct

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import bmpico as B
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

Image = pytest.importorskip("PIL.Image")
D = os.path.join(SAMPLES, "bmp")


def pillow_rgba(b):
    return Image.open(io.BytesIO(b)).convert("RGBA").tobytes()


def ours(b):
    off = struct.unpack_from("<I", b, 10)[0]
    _h, w, h, rgba, _p, _s = B.decode_dib(b, 14, off)
    return w, h, rgba


def bmp(w, h, bpp, pixels, comp=0, pal=(), hdr=40, masks=None, top_down=False, size_image=None):
    """pixels: already-encoded pixel array bytes (rows padded, bottom-up unless top_down)."""
    if hdr == 12:
        dib = struct.pack("<IHHHH", 12, w, h, 1, bpp)
        paltab = b"".join(bytes((b_, g, r)) for r, g, b_ in pal)
    else:
        dib = struct.pack("<IiiHHIIiiII", hdr, w, -h if top_down else h, 1, bpp, comp,
                          size_image if size_image is not None else len(pixels), 2835, 2835, len(pal), 0)
        if hdr >= 52:
            m = list(masks or [0, 0, 0, 0]) + [0] * 4
            dib += struct.pack("<III", *m[:3]) + (struct.pack("<I", m[3]) if hdr >= 56 else b"")
            dib += b"\0" * (hdr - len(dib))
            if hdr >= 108:
                dib = dib[:56] + struct.pack("<I", 0x73524742) + dib[60:]
        elif masks:
            dib += b"".join(struct.pack("<I", m) for m in masks)
        paltab = b"".join(bytes((b_, g, r, 0)) for r, g, b_ in pal)
    off = 14 + len(dib) + len(paltab)
    body = dib + paltab + pixels
    return b"BM" + struct.pack("<IHHI", 14 + len(body), 0, 0, off) + body


def rows(w, h, bpp, val):
    stride = ((w * bpp + 31) // 32) * 4
    out = b""
    for y in range(h):
        bits = 0
        n = 0
        row = bytearray()
        for x in range(w):
            v = val(x, y)
            if bpp >= 8:
                row += v.to_bytes(bpp // 8, "little")
            else:
                bits = (bits << bpp) | v
                n += bpp
                if n == 8:
                    row.append(bits)
                    bits = n = 0
        if n:
            row.append(bits << (8 - n))
        out += bytes(row) + b"\0" * (stride - len(row))
    return out


PAL16 = [(i * 16, 255 - i * 16, (i * 77) & 255) for i in range(16)]


def test_pillow_samples_match():
    n = 0
    for f in sorted(glob.glob(os.path.join(D, "*.bmp"))):
        b = open(f, "rb").read()
        w, h, rgba = ours(b)
        assert rgba == pillow_rgba(b), f
        n += 1
    assert n >= 5


@pytest.mark.parametrize("case", ["core8", "pal4", "pal1", "565", "555", "topdown24", "v5alpha", "bf32_40"])
def test_handbuilt_variants_match_pillow(case):
    w, h = 13, 7
    if case == "core8":
        pal = [(i, 255 - i, i * 3 & 255) for i in range(256)]
        b = bmp(w, h, 8, rows(w, h, 8, lambda x, y: (x * 19 + y * 7) & 255), pal=pal, hdr=12)
    elif case == "pal4":
        b = bmp(w, h, 4, rows(w, h, 4, lambda x, y: (x + y) & 15), pal=PAL16)
    elif case == "pal1":
        b = bmp(w, h, 1, rows(w, h, 1, lambda x, y: (x ^ y) & 1), pal=[(10, 20, 30), (200, 100, 50)])
    elif case == "565":
        b = bmp(w, h, 16, rows(w, h, 16, lambda x, y: (x * 2 << 11) | (y * 9 << 5) | (x + y)), comp=3,
                masks=[0xF800, 0x07E0, 0x001F])
    elif case == "555":
        b = bmp(w, h, 16, rows(w, h, 16, lambda x, y: (x * 2 << 10) | (y * 4 << 5) | (x + y)))
    elif case == "topdown24":
        b = bmp(w, h, 24, rows(w, h, 24, lambda x, y: (x * 19) | (y * 30 << 8) | ((x * y) & 255) << 16), top_down=True)
    elif case == "v5alpha":
        b = bmp(w, h, 32, rows(w, h, 32, lambda x, y: (x * 19) | (y * 30 << 8) | (77 << 16) | (((x * 20) & 255) << 24)),
                comp=3, hdr=124, masks=[0xFF0000, 0xFF00, 0xFF, 0xFF000000])
    else:
        b = bmp(w, h, 32, rows(w, h, 32, lambda x, y: (x * 19 << 16) | (y * 30 << 8) | 5), comp=3,
                masks=[0xFF0000, 0xFF00, 0xFF])
    got = ours(b)
    assert got[:2] == (w, h)
    assert got[2] == pillow_rgba(b)
    r = convert_bytes(b, "x.bmp", Options())
    assert r.format_id == "bmp" and not r.errors and not r.warnings and not r.unparsed
    assert r.data["image"] and r.data["pixels"]


def test_rle8_and_rle4_match_pillow():
    w, h = 10, 4
    pal = [(i * 10, 255 - i * 10, i * 5) for i in range(20)]
    # RLE8: run, absolute run (odd length -> padded), end of line, delta, end of bitmap
    rle8 = bytes([3, 1, 0, 3, 4, 5, 6, 0, 4, 2, 0, 0,
                  10, 7, 0, 0,
                  2, 9, 0, 2, 3, 0, 5, 11, 0, 0,
                  0, 4, 1, 2, 3, 4, 6, 3, 0, 1])
    b8 = bmp(w, h, 8, rle8, comp=1, pal=pal)
    # RLE4: alternating-nibble run, absolute nibble run (padded), end of line, end of bitmap
    rle4 = bytes([5, 0x12, 0, 5, 0x34, 0x56, 0x70, 0, 0, 0,
                  10, 0x9A, 0, 0,
                  4, 0x33, 0, 0,
                  10, 0x01, 0, 1])
    b4 = bmp(w, h, 4, rle4, comp=2, pal=pal[:16])
    for b in (b8, b4):
        w_, h_, rgba = ours(b)
        ref = pillow_rgba(b)
        # Pillow fills pixels skipped by deltas / short lines with palette index 0; we leave them transparent
        for i in range(w * h):
            if rgba[4 * i + 3]:
                assert rgba[4 * i:4 * i + 4] == ref[4 * i:4 * i + 4], i
        r = convert_bytes(b, "x.bmp", Options())
        assert r.summary["compression"] in ("BI_RLE8", "BI_RLE4") and not r.errors


def _ico(images, bpp=32):
    """images: list of (w, h, dib_or_png_bytes)."""
    n = len(images)
    head = struct.pack("<HHH", 0, 1, n)
    off = 6 + 16 * n
    ents = b""
    body = b""
    for w, h, data in images:
        ents += struct.pack("<BBBBHHII", w & 255, h & 255, 0, 0, 1, bpp, len(data), off + len(body))
        body += data
    return head + ents + body


def test_palette_icon_with_and_mask_matches_pillow():
    w = h = 16
    xor = rows(w, h, 4, lambda x, y: (x + y) & 15)
    andm = rows(w, h, 1, lambda x, y: 1 if (x < 4 or y < 3) else 0)
    dib = struct.pack("<IiiHHIIiiII", 40, w, 2 * h, 1, 4, 0, 0, 0, 0, 16, 0)
    dib += b"".join(bytes((b_, g, r, 0)) for r, g, b_ in PAL16) + xor + andm
    ico = _ico([(w, h, dib)], bpp=4)
    r = convert_bytes(ico, "a.ico", Options())
    assert r.format_id == "ico" and not r.errors
    e = r.data["images"][0]
    assert e["format"] == "dib" and e["dib"]["bit_count"] == 4 and "problem" not in e
    assert r.children[0].format_id == "png"
    # our DIB + AND-mask decode == Pillow's own ICO decoder
    assert _child_rgba(ico, 0) == Image.open(io.BytesIO(ico)).convert("RGBA").tobytes()


def _child_rgba(ico, idx):
    e = B.IcoConverter._dir(ico)[idx]
    return B.icon_dib_rgba(ico[e["offset"]:e["offset"] + e["size"]])[3]


def test_pillow_icons():
    r = convert_file(os.path.join(D, "multi.ico"), Options())
    assert r.format_id == "ico" and r.summary["images"] == 3 and r.summary["formats"] == ["dib"]
    assert [c.format_id for c in r.children] == ["png"] * 3
    b = open(os.path.join(D, "multi.ico"), "rb").read()
    assert _child_rgba(b, 2) == Image.open(io.BytesIO(b)).convert("RGBA").tobytes()
    r = convert_file(os.path.join(D, "png256.ico"), Options())
    assert r.summary["formats"] == ["png"] and sorted(r.summary["sizes"]) == ["16x16", "256x256"]
    assert all(c.format_id == "png" for c in r.children)
    md = render(r, Options())
    assert "Images" in md


def test_sniffing_and_garbage():
    rgb = open(os.path.join(D, "rgb24.bmp"), "rb").read()
    assert convert_bytes(rgb, "noext", Options()).format_id == "bmp"
    ico = open(os.path.join(D, "multi.ico"), "rb").read()
    assert convert_bytes(ico, "noext", Options()).format_id == "ico"
    bad = rgb[:60]
    r = convert_bytes(bad, "t.bmp", Options())
    assert r.format_id == "bmp" and r.errors and r.unparsed
    r = convert_bytes(ico[:40], "t.ico", Options())
    assert r.errors or r.format_id != "ico"


def test_pe_icon_groups_cursor_groups_and_bitmaps_are_rebuilt():
    from a2t.core import Report
    from a2t.formats import executables as X
    from a2t.formats.containers import convert_child
    w = h = 16
    xor = rows(w, h, 4, lambda x, y: (x * 3 + y) & 15)
    andm = rows(w, h, 1, lambda x, y: 1 if x > 12 else 0)
    dib = struct.pack("<IiiHHIIiiII", 40, w, 2 * h, 1, 4, 0, 0, 0, 0, 16, 0)
    dib += b"".join(bytes((b_, g, r, 0)) for r, g, b_ in PAL16) + xor + andm
    png = open(os.path.join(D, "png256.ico"), "rb").read()
    e2 = B.IcoConverter._dir(png)
    png_img = next(png[e["offset"]:e["offset"] + e["size"]] for e in e2 if e["width"] == 16)
    grp = struct.pack("<HHH", 0, 1, 3)
    grp += struct.pack("<BBBBHHIH", 16, 16, 16, 0, 1, 4, len(dib), 1)
    grp += struct.pack("<BBBBHHIH", 16, 16, 0, 0, 1, 32, len(png_img), 2)
    grp += struct.pack("<BBBBHHIH", 32, 32, 0, 0, 1, 32, 100, 9)  # missing member
    cgrp = struct.pack("<HHH", 0, 2, 1) + struct.pack("<HHHHIH", 16, 32, 1, 4, len(dib) + 4, 5)
    leaves = [([3, 1, 1033], {}, dib, 0), ([3, 2, 1033], {}, png_img, 0), ([14, 7, 1033], {}, grp, 0),
              ([1, 5, 1033], {}, struct.pack("<HH", 3, 11) + dib, 0), ([12, 8, 1033], {}, cgrp, 0)]
    rep = Report("pe", "PE")
    used = X._icon_groups(leaves, rep, "t.exe", Options(), convert_child)
    assert used == {id(leaves[0][1]), id(leaves[1][1]), id(leaves[3][1])}
    assert any("[9] not found" in m for m in rep.warnings)
    ico, cur = rep.children
    assert ico.format_id == "ico" and ico.summary["formats"] == ["dib", "png"] and ico.summary["images"] == 2
    assert cur.format_id == "ico" and cur.data["type"] == "cursor"
    assert (cur.data["images"][0]["hotspot_x"], cur.data["images"][0]["hotspot_y"]) == (3, 11)
    assert leaves[2][1]["child_format"] == "ico" and "2 RT_ICON" in leaves[2][1]["rebuilt"]
    # RT_BITMAP: bare DIB -> BITMAPFILEHEADER prepended, pixels equal to Pillow
    for f in ("pal4.bmp", "rgb24.bmp", "mono1.bmp"):
        b = open(os.path.join(D, f), "rb").read()
        rebuilt = X._bmp_file(b[14:])
        assert rebuilt == b[:2] + struct.pack("<I", len(b)) + b"\0\0\0\0" + b[10:14] + b[14:]
        assert ours(rebuilt)[2] == pillow_rgba(b)


# ---------------------------------------------------------------- .ani (RIFF ACON); samples: tools/gen_ani_samples.py

def _ani_chunk(cid, body):
    return cid + struct.pack("<I", len(body)) + body + (b"\0" if len(body) & 1 else b"")


def test_ani_cursor_timeline_frames_and_pixels():
    b = open(os.path.join(D, "spin.ani"), "rb").read()
    r = convert_bytes(b, "spin.ani", Options())
    assert r.format_id == "ani" and not r.warnings and not r.errors and not r.unparsed
    assert r.summary == {"frames": 4, "steps": 6, "loop_ms": 1250.0, "cursor": True, "size": "32x32",
                         "title": "a2t spinner", "author": "anything2text"}
    h = r.data["header"]
    assert (h["frames"], h["steps"], h["width"], h["bit_count"], h["display_rate"]) == (4, 6, 32, 32, 10)
    assert h["flag_names"] == ["AF_ICON", "AF_SEQUENCE"]
    assert [s["frame"] for s in r.data["steps"]] == [0, 1, 2, 3, 2, 1]
    assert [s["jiffies"] for s in r.data["steps"]] == [5, 10, 15, 20, 15, 10]
    assert r.data["total_jiffies"] == 75
    for k, f in enumerate(r.data["frames"]):
        assert (f["hotspot_x"], f["hotspot_y"], f["width"], f["child_format"]) == (3 + k, 5 + k, 32, "ico")
        raw = b[f["offset"]:f["offset"] + f["size"]]
        assert raw[:4] == b"\0\0\2\0" and r.children[f["child"]].data["type"] == "cursor"
        assert _child_rgba(raw, 0) == Image.open(io.BytesIO(raw)).convert("RGBA").tobytes()
    md = render(r, Options())
    assert "Timeline" in md and "a2t spinner" in md


def test_ani_raw_dib_frames_become_bmp_children():
    b = open(os.path.join(D, "rawdib.ani"), "rb").read()
    r = convert_bytes(b, "rawdib.ani", Options())
    assert r.format_id == "ani" and not r.warnings and r.data["kind"] == "raw DIB frames"
    assert [c.format_id for c in r.children] == ["bmp", "bmp"]
    assert [c.summary["bit_count"] for c in r.children] == [24, 8]
    assert [s["ms"] for s in r.data["steps"]] == [500.0, 500.0]
    for f in r.data["frames"]:
        fb = B.dib_to_bmp_file(b[f["offset"]:f["offset"] + f["size"]])
        assert ours(fb)[2] == pillow_rgba(fb)


def test_ani_beats_generic_riff_and_handles_damage():
    from a2t.registry import pick
    b = open(os.path.join(D, "spin.ani"), "rb").read()
    assert pick(b, "x.bin").id == "ani" and pick(b[:64], "x.ani").id == "ani"
    # seq pointing past the frames, rate count mismatch, unknown chunk kept, no anih
    fr = b[b.rindex(b"fram") - 8:]  # the LIST fram chunk (last in the file)
    body = (_ani_chunk(b"anih", struct.pack("<9I", 36, 4, 3, 32, 32, 32, 1, 7, 3)) + _ani_chunk(b"rate", struct.pack("<2I", 1, 2))
            + _ani_chunk(b"seq ", struct.pack("<3I", 0, 9, 1)) + _ani_chunk(b"zzzz", b"abc") + fr)
    r = convert_bytes(b"RIFF" + struct.pack("<I", 4 + len(body)) + b"ACON" + body, "d.ani", Options())
    w = " | ".join(r.warnings)
    assert "rate chunk has 2 entries for 3 steps" in w and "point at frames that do not exist" in w
    assert [s["jiffies"] for s in r.data["steps"]] == [1, 2, 7]
    assert r.data["other_chunks"][0]["id"] == "zzzz" and len(r.children) == 4
    body = fr
    r = convert_bytes(b"RIFF" + struct.pack("<I", 4 + len(body)) + b"ACON" + body, "n.ani", Options())
    assert any("no (complete) anih" in m for m in r.warnings) and len(r.children) == 4 and len(r.data["steps"]) == 4
    for cut in range(0, len(b), 97):
        r = convert_bytes(b[:cut], "t.ani", Options())  # never raises
        if r.format_id == "ani" and cut > 12:
            assert r.warnings or r.errors or cut >= len(b)


def test_carving_finds_icons_and_cursors_and_rejects_lookalikes():
    import random
    from a2t.formats.binscan import carve
    rnd = random.Random(5)
    multi = open(os.path.join(D, "multi.ico"), "rb").read()
    png = open(os.path.join(D, "png256.ico"), "rb").read()
    ani = open(os.path.join(D, "spin.ani"), "rb").read()
    i = ani.index(b"icon") + 8
    cur = ani[i:i + struct.unpack_from("<I", ani, i - 4)[0]]
    fake = b"\0\0\1\0\2\0" + bytes(32) + rnd.randbytes(100)            # directory pointing at nothing valid
    lies = bytearray(multi)
    struct.pack_into("<B", lies, 6, 17)                                  # entry width disagrees with its DIB header
    parts = [rnd.randbytes(301), multi, bytes(77), png, b"\xff" * 9, cur, rnd.randbytes(50), fake, bytes(64), bytes(lies), b"\x11" * 40]
    blob = b"".join(parts)
    offs = [sum(map(len, parts[:k])) for k in range(len(parts))]
    hits, _ = carve(blob)
    got = [(h["offset"], h["length"], h["extension"]) for h in hits if h["extension"] in ("ico", "cur")]
    assert got == [(offs[1], len(multi), "ico"), (offs[3], len(png), "ico"), (offs[5], len(cur), "cur")]
    r = convert_bytes(blob, "dump.bin")
    c = [e for e in r.data["carved"] if e["kind"].startswith("Windows ")]
    assert [e["detected"] for e in c] == ["ico", "ico", "ico"]
    assert r.children[c[2]["child"]].data["type"] == "cursor"
