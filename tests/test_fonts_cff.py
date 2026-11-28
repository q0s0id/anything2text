"""CFF Type 2 charstring outlines (a2t.formats.fonts_cff) via the font converter."""
import os
import struct
import subprocess

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import fonts_cff as C
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

F = os.path.join(SAMPLES, "fonts")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEVPY = "/workspace/a2t-devvenv/bin/python"


def conv(name):
    return convert_file(os.path.join(F, name), Options())


def glyph(rep, name):
    return next(g for g in rep.data["glyphs"]["list"] if g.get("name") == name)


def test_cff_tiny_records():
    r = conv("cff_tiny.otf")
    assert r.format_id == "font" and not r.errors and not r.warnings
    st = r.data["glyphs"]["stats"]
    assert (st["glyphs"], st["simple"], st["composite"], st["empty"], st["damaged"]) == (10, 7, 1, 2, 0)
    assert r.summary["glyph_outlines"]["outline_type"] == "cubic (CFF)"
    cff = r.data["cff"]
    assert cff["font_name"] == "A2TCffTiny" and cff["global_subrs"] == 2 and not cff["cid_keyed"]
    assert cff["top_dict"]["FullName"] == "a2t CFF tiny" and cff["top_dict"]["Notice"] == "test font"
    assert cff["private"]["BlueValues"] == [-10, 0, 700, 710] and cff["private"]["Subrs"] == 1
    # widths: defaultWidthX 500, nominalWidthX 600 + operand
    assert glyph(r, ".notdef")["width"] == 500 and glyph(r, "space")["width"] == 250
    a = glyph(r, "A")
    assert a["width"] == 700 and a["stems"] == 3 and a["hintmask_bytes"] == 2
    assert a["outline"] == "50,0 550,0 850,700 650,650 650,670 550,670 550,700"
    assert a["path"].startswith("M50 0 L550 0 L850 700") and a["bbox"] == [50, 0, 850, 700]
    b = glyph(r, "B")
    assert b["width"] == 640 and b["stems"] == 2 and b["points"] == 34
    assert b["path"].count("C") == 10 and b["path"].count("L") == 3
    assert glyph(r, "C")["path"].count("C") == 10          # flex, hflex, hflex1, 2x flex1 -> 2 curves each
    assert glyph(r, "D")["outline"] == "100,100 150,150 100,200 0,200 0,100"   # local + global subrs
    assert glyph(r, "E")["outline"] == "200,0 205,17 206.5,14.75 206.5,44.75"  # arithmetic/storage + 16.16 fixed
    ac = glyph(r, "Aacute")
    assert ac["seac"] and [(c["glyph_name"], c["glyph"], c["dx"], c["dy"]) for c in ac["components"]] == \
        [("A", 2, 0, 0), ("acute", 7, 100, 50)]
    assert glyph(r, "F")["outline"] == "50,500 80,500 80,530"     # lone moveto contour dropped, cntrmask skipped
    assert "CFF cubic outlines" in render(r, Options())


def test_real_subsets():
    r = conv("p052_subset.otf")
    assert not r.errors and not r.warnings
    st = r.data["glyphs"]["stats"]
    assert st["damaged"] == 0 and st["simple"] > 10 and r.data["cff"]["private"].get("Subrs", 0) > 0
    a = glyph(r, "A")
    assert a["contours"] == 2 and a["path"].startswith("M")
    c = conv("pretendard_cid_subset.otf")
    assert not c.errors and c.data["cff"]["cid_keyed"] and c.data["cff"]["top_dict"]["ROS"] == "Adobe-Identity-0"
    assert c.data["cff"]["fd_array"] and c.data["glyphs"]["stats"]["damaged"] == 0
    assert c.summary["cff_cid"] == "Adobe-Identity-0"
    assert any(g["name"].startswith("cid") for g in c.data["glyphs"]["list"][1:])


def test_arith_roll_index():
    t = C._T2([], [], 0, 0)
    st = [1, 2, 3, 3, 1]
    t._arith(30, st)
    assert st == [3, 1, 2]
    st = [1, 2, 3, 3, -1]
    t._arith(30, st)
    assert st == [2, 3, 1]
    st = [7, 8, 9, 1]
    t._arith(29, st)
    assert st == [7, 8, 9, 8]
    with pytest.raises(C.CFFError):
        t._arith(10, [1])


def test_dict_and_index_parsing():
    d = C.read_dict(bytes([0x1e, 0xe2, 0xa2, 0x5f, 0x05]) + bytes([28, 0x01, 0x00, 12, 6]))
    assert d == {5: [-2.25], 1206: [256]}
    items, end = C.read_index(b"\x00\x02\x01\x01\x02\x04ABC", 0)
    assert items == [b"A", b"BC"] and end == 9
    with pytest.raises(C.CFFError):
        C.read_index(b"\x00\x02\x01\x01\x09\x04ABC", 0)


def test_damaged_charstrings_and_tables():
    data = open(os.path.join(F, "cff_tiny.otf"), "rb").read()
    # hostile: endless subroutine recursion
    t = C._T2([b"\x8b\x1d"], [], 0, 0)
    with pytest.raises(C.CFFError):
        t.run(b"\x8b\x1d")
    # truncate inside the CFF table: converter warns, keeps going
    n = struct.unpack(">H", data[4:6])[0]
    for i in range(n):
        tag, _cs, off, ln = struct.unpack(">4sIII", data[12 + 16 * i:28 + 16 * i])
        if tag == b"CFF ":
            bad = data[:off + ln // 2] + b"\xff" * (ln - ln // 2) + data[off + ln:]
            r = convert_bytes(bad, "x.otf", Options())
            assert r.format_id == "font" and not r.errors
            assert r.warnings or r.data["glyphs"]["stats"]["damaged"]


@pytest.mark.skipif(not os.path.exists(DEVPY), reason="dev venv not present")
def test_crosscheck_tool_on_samples():
    r = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_cff.py"), F], capture_output=True, text=True, timeout=300)
    if "No module named" in r.stderr:
        pytest.skip("fontTools not installed in the dev venv")
    assert r.returncode == 0 and "OK 4 CFF fonts" in r.stdout, r.stdout + r.stderr


def test_short_rlinecurve_rcurveline_are_charstring_errors():
    # fuzz find (p052_subset.otf, inflated length): rlinecurve with < 6 trailing arguments called _curve with too few
    # arguments -> TypeError escaped the per-glyph error handling and the whole font fell back to generic
    from a2t.formats import fonts_cff as C
    for cs, op in ((bytes([139, 139, 21, 140, 141, 142, 25, 14]), "rlinecurve"), (bytes([139, 139, 21, 140, 24, 14]), "rcurveline")):
        with pytest.raises(C.CFFError, match=op):
            C.interpret(cs, [], [], 0, 500)
