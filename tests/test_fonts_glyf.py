"""TrueType glyf/loca/hmtx glyph decoding and WOFF2 glyf/loca + hmtx transform reversal (a2t.formats.fonts_glyf)."""
import json
import os
import subprocess

import pytest

from conftest import SAMPLES
from a2t.core import Options, jsonable
from a2t.formats import fonts_glyf as GL
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

F = os.path.join(SAMPLES, "fonts")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEVPY = "/workspace/a2t-devvenv/bin/python"


def conv(name):
    return convert_file(os.path.join(F, name), Options())


def norm(r):
    d = {k: v for k, v in r.data.items() if k not in ("woff2", "table_directory", "file", "raw_tables", "sfnt_version")}
    d = json.loads(json.dumps(jsonable(d, Options()), default=str))
    d["head"] = dict(d["head"], flags=d["head"]["flags"] & ~0x800, checkSumAdjustment=None)
    return d, {k: v for k, v in r.summary.items() if k not in ("kind", "tables")}


def glyph(rep, name):
    return next(g for g in rep.data["glyphs"]["list"] if g.get("name") == name)


def test_glyf_tiny_ttf_glyph_records():
    r = conv("glyf_tiny.ttf")
    assert r.format_id == "font" and not r.errors and not r.warnings
    st = r.data["glyphs"]["stats"]
    assert (st["glyphs"], st["simple"], st["composite"], st["empty"], st["damaged"]) == (12, 5, 5, 2, 0)
    assert r.summary["glyph_outlines"] == {"simple": 5, "composite": 5, "empty": 2, "contours": 8, "points": 42}
    a = glyph(r, "A")
    assert a["contours"] == 2 and a["points"] == 10 and a["instructions"] == 5 and a["advance"] == 600
    assert a["outline"] == "20,0 300,700 580,0 450,0 380,200 220,200 150,0 | 250,300 350,300 300,480"
    assert a["path"].startswith("M20 0 L300 700 L580 0") and a["path"].endswith("Z")
    o = glyph(r, "O")
    assert o["overlap"] is True and o["outline"].split(" | ")[0] == "300,0 ~550,0 ~550,700 300,700 ~50,700 ~50,0"
    # two off-curve points in a row -> implied on-curve midpoint; all-off-curve contour starts at a midpoint
    assert "Q550 0 550 350 Q550 700 300 700" in o["path"]
    assert glyph(r, "ring")["path"] == "M300 800 Q350 800 350 850 Q350 900 300 900 Q250 900 250 850 Q250 800 300 800 Z"
    big = glyph(r, "big")
    assert "5000,-3000" in big["outline"] and big["bbox"] == [-201, -3000, 5000, 900]
    ar = glyph(r, "Aring")
    assert ar["contours"] == -1 and ar["instructions"] == 3
    assert ar["components"][0] == {"glyph": 2, "dx": 0, "dy": 0, "flags": ["ROUND_XY_TO_GRID", "USE_MY_METRICS"], "glyph_name": "A"}
    assert ar["components"][1]["dx"] == 50 and ar["components"][1]["glyph_name"] == "ring"
    sc = glyph(r, "Ascaled")["components"]
    assert sc[0]["scale"] == 0.5 and sc[1]["scale_xy"] == [1.25, 0.75] and "SCALED_COMPONENT_OFFSET" in sc[1]["flags"]
    sk = glyph(r, "Askew")["components"][0]
    assert sk["matrix"] == [1.0, 0.25, -0.125, 1.0] and "OVERLAP_COMPOUND" in sk["flags"]
    assert glyph(r, "Aanchor")["components"][1]["anchor_points"] == [2, 1]
    assert glyph(r, "Anested")["components"][0]["glyph_name"] == "Aring"
    sp = glyph(r, "space")
    assert sp["empty"] and sp["advance"] == 600
    # monospaced tail: numberOfHMetrics < numGlyphs, advance repeated, lsb from the trailing array
    assert r.data["hhea"]["numberOfHMetrics"] < 12 and glyph(r, "uni00A0")["advance"] == 1700
    md = render(r, Options())
    assert "## Glyphs" in md and "12 glyphs: 5 simple, 5 composite, 2 empty" in md


@pytest.mark.parametrize("name", ["glyf_tiny", "dejavu_subset"])
def test_woff2_glyf_and_hmtx_transform_reversed_same_as_ttf(name):
    t = conv(name + ".ttf")
    nt = norm(t)
    for suffix, hmtx in ((".woff2", False), ("_hmtx.woff2", True)):
        w = conv(name + suffix)
        assert not w.errors and not w.warnings, (w.errors, w.warnings)
        gt = w.data["woff2"]["glyf_transform"]
        assert gt["reversed"] and gt["numGlyphs"] == t.data["maxp"]["numGlyphs"] and "unused_stream_bytes" not in gt
        assert gt["indexFormat"] == t.data["head"]["indexToLocFormat"]
        assert ("hmtx_transform" in w.data["woff2"]) == hmtx
        if hmtx:
            assert w.data["woff2"]["hmtx_transform"]["reversed"]
        assert norm(w) == nt
        assert w.summary["outlines"] == "TrueType (glyf)" and w.summary["kind"] == "WOFF2 (TrueType)"
        # reconstructed tables are kept raw like the TTF's; glyph table length matches the directory
        lens = {e["tag"]: e["length"] for e in w.data["table_directory"]}
        assert len(w.data["raw_tables"]["loca"]) == lens["loca"] and len(w.data["raw_tables"]["glyf"]) == lens["glyf"]
        if hmtx:
            assert w.data["raw_tables"]["hmtx"].data == t.data["raw_tables"]["hmtx"].data
        render(w, Options())


def test_overlap_bitmap_and_hmtx_flags():
    w = conv("glyf_tiny_hmtx.woff2")
    assert w.data["woff2"]["glyf_transform"]["optionFlags"] & 1 and w.data["woff2"]["glyf_transform"]["overlapSimpleBitmap"]
    assert w.data["woff2"]["hmtx_transform"]["flags"] == 3
    assert glyph(w, "O")["overlap"] is True


def test_dejavu_subset_real_glyphs():
    r = conv("dejavu_subset.woff2")
    assert r.data["glyphs"]["stats"]["instruction_bytes"] > 1000 and r.data["glyphs"]["stats"]["damaged"] == 0
    names = {g.get("name") for g in r.data["glyphs"]["list"]}
    assert {"A", "Aring", "g", "eacute", "uni0416"} <= names
    assert glyph(r, "Aring")["contours"] in (-1, 3)


def _capture_transformed(monkeypatch, name):
    seen = {}
    orig = GL.woff2_reconstruct_glyf

    def spy(t, ng=None):
        seen["t"] = t
        return orig(t, ng)
    monkeypatch.setattr(GL, "woff2_reconstruct_glyf", spy)
    conv(name)
    monkeypatch.setattr(GL, "woff2_reconstruct_glyf", orig)
    return seen["t"]


def test_damaged_transformed_streams_raise_or_report(monkeypatch):
    t = _capture_transformed(monkeypatch, "glyf_tiny.woff2")
    glyf, loca, info = GL.woff2_reconstruct_glyf(t)
    assert info["numGlyphs"] == 12 and len(loca) == 26
    # long loca (indexFormat 1) gives the same glyphs
    glyf1, loca1, info1 = GL.woff2_reconstruct_glyf(t[:6] + b"\0\1" + t[8:])
    assert glyf1 == glyf and len(loca1) == 52 and info1["indexFormat"] == 1
    assert GL.decode_glyphs(glyf1, loca1, 12, 1)["list"] == GL.decode_glyphs(glyf, loca, 12, 0)["list"]
    for cut in (10, 36, 60, len(t) - 3):
        with pytest.raises(GL.GlyfError):
            GL.woff2_reconstruct_glyf(t[:cut])
    with pytest.raises(GL.GlyfError):
        GL.woff2_reconstruct_hmtx(b"\x04" + b"\0" * 40, 12, 3, glyf, loca, 0)
    with pytest.raises(GL.GlyfError):
        GL.woff2_reconstruct_hmtx(b"\x00\x02", 12, 3, glyf, loca, 0)
    # a reversal failure keeps the transformed glyf/loca (+ dependent hmtx) raw with a warning
    monkeypatch.setattr(GL, "woff2_reconstruct_glyf", lambda *a: (_ for _ in ()).throw(GL.GlyfError("boom")))
    w = conv("glyf_tiny_hmtx.woff2")
    assert any("could not be reversed (boom)" in x for x in w.warnings) and "glyphs" not in w.data
    assert w.summary["outlines"].startswith("TrueType (glyf; WOFF2-transformed")
    assert {"glyf", "loca", "hmtx"} <= set(w.data["raw_tables"]) and w.data["woff2"]["glyf_transform"]["reversed"] is False


def test_damaged_glyph_data_reported_per_glyph():
    data = bytearray(open(os.path.join(F, "glyf_tiny.ttf"), "rb").read())
    r = convert_bytes(bytes(data), "x.ttf")
    off = next(e["offset"] for e in r.data["table_directory"] if e["tag"] == "glyf")
    loca = r.data["raw_tables"]["loca"].data
    a_off = int.from_bytes(loca[4:6], "big") * 2   # glyph 2 ("A")
    data[off + a_off + 10:off + a_off + 12] = b"\xff\xff"   # endPts[0] = 65535 -> runs past the glyph
    r = convert_bytes(bytes(data), "x.ttf")
    a = glyph(r, "A")
    assert "problem" in a and r.data["glyphs"]["stats"]["damaged"] == 1 and r.data["glyphs"]["stats"]["simple"] == 4
    for cut in range(0, len(data), 37):
        render(convert_bytes(bytes(data[:cut]), "c.ttf"), Options())


def test_real_dejavu_glyphs_if_present():
    p = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    if not os.path.exists(p):
        pytest.skip("DejaVuSans not installed")
    r = convert_file(p)
    st = r.data["glyphs"]["stats"]
    assert st["glyphs"] == r.summary["glyphs"] and st["damaged"] == 0 and st["simple"] > 3000 and st["composite"] > 2000
    assert glyph(r, "A")["advance"] > 0 and glyph(r, "A")["outline"]


def test_post_format2_standard_mac_names():
    r = convert_file("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf") if os.path.exists(
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf") else conv("dejavu_subset.ttf")
    names = [g.get("name") for g in r.data["glyphs"]["list"]]
    assert "A" in names and "Aring" in names and not any(n and n.startswith("mac#") for n in names)


@pytest.mark.skipif(not os.path.exists(DEVPY), reason="dev venv not present")
def test_crosscheck_tool_on_samples():
    r = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_woff2.py"), os.path.join(F, "glyf_tiny.ttf"),
                        os.path.join(F, "dejavu_subset.ttf"), os.path.join(F, "glyf_tiny.woff2"), os.path.join(F, "dejavu_subset_hmtx.woff2")],
                       capture_output=True, text=True, timeout=300)
    if "No module named" in r.stderr:
        pytest.skip("fontTools/brotli not installed in the dev venv")
    assert r.returncode == 0 and "OK 4 fonts" in r.stdout, r.stdout + r.stderr
