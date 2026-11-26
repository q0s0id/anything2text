"""Type 1 fonts (a2t.formats.fonts_t1), bare .cff files and SWF DefineFont4 CFF font data."""
import json
import os
import struct
import subprocess
import sys

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import fonts_t1 as T
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick

F = os.path.join(SAMPLES, "fonts")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEVPY = "/workspace/a2t-devvenv/bin/python"
sys.path.insert(0, os.path.join(ROOT, "tools"))


def conv(name):
    return convert_file(os.path.join(F, name), Options())


def glyph(rep, name):
    return next(g for g in rep.data["glyphs"]["list"] if g.get("name") == name)


def test_t1_tiny_pfb_records():
    r = conv("t1_tiny.pfb")
    assert r.format_id == "font_type1" and not r.errors and not r.warnings
    st = r.data["glyphs"]["stats"]
    assert (st["glyphs"], st["simple"], st["composite"], st["empty"], st["damaged"]) == (11, 8, 1, 2, 0)
    assert st["flex"] == 1 and st["hint_replacements"] == 1
    t1 = r.data["type1"]
    assert t1["container"] == "PFB" and t1["eexec_encoding"] == "binary" and t1["font_name"] == "A2TType1Tiny"
    assert [s["type"] for s in t1["segments"]] == ["ASCII", "binary", "ASCII", "EOF"]
    assert t1["font_info"]["Notice"] == "a2t test font (synthetic)" and t1["font_info"]["ItalicAngle"] == -12.5
    assert t1["font_dict"]["FontMatrix"] == [0.001, 0, 0, 0.001, 0, 0] and t1["font_dict"]["FontBBox"] == [-100, -200, 1200, 900]
    pr = t1["private"]
    assert pr["BlueValues"] == [-10, 0, 700, 710] and pr["OtherBlues"] == [-200, -190] and pr["StdVW"] == [60]
    assert pr["StemSnapH"] == [40, 44] and pr["lenIV"] == 4 and pr["Subrs"] == 7 and pr["BlueScale"] == 0.039625
    assert pr["OtherSubrs"] == "<4 PostScript procedures>"
    assert t1["encoding"]["type"] == "custom" and t1["encoding"]["map"]["193"] == "Aacute"
    assert "<15 bytes>" in t1["private_text"] or "bytes>" in t1["private_text"]
    s = r.summary
    assert s["kind"] == "Type 1 font (PFB)" and s["full_name"] == "a2t Type1 Tiny" and s["encoding"] == "custom"
    assert s["glyph_outlines"]["outline_type"] == "cubic (Type 1)"
    a = glyph(r, "A")
    assert a["codes"] == [65, 200] and a["unicode"] == "A" and a["width"] == 700 and a["lsb"] == 50
    assert a["stems"] == 9                     # 2 hstem + vstem + hstem3 + vstem3
    assert a["outline"] == "50,0 550,0 850,700 650,650 650,670 550,700 | 700,750 800,750 800,800"
    b = glyph(r, "B")
    assert b["path"] == "M50 20 C60 40 90 80 140 140 C170 140 210 190 210 250 C210 260 230 290 270 290 L70 290 Z"
    c = glyph(r, "C")                          # flex (OtherSubrs 1/2/0) -> two curves; hint replacement subr 4
    assert c["outline"].startswith("50,300 ~100,300 ~150,320 200,320 ~250,320 ~300,300 350,300 350,200 50,200")
    assert c["flex"] == 1 and c["hint_replacements"] == 1 and c["stems"] == 2 and c["bbox"] == [50, 200, 350, 550]
    assert glyph(r, "D")["outline"] == "100,100 200,100 200,200 100,200"          # nested callsubr
    e = glyph(r, "E")                          # div + 32-bit numbers
    assert e["lsb"] == 70 and e["outline"] == "403.333333,0 70403.333333,0 70353.333333,12.5"
    f = glyph(r, "F")                          # sbw
    assert f["sbw"] == {"sbx": 20, "sby": 10, "wx": 600, "wy": 0} and f["outline"] == "50,50 150,50 150,150"
    assert glyph(r, "G")["contours"] == 2      # open path closed by the next rmoveto; trailing lone moveto dropped
    ac = glyph(r, "Aacute")
    assert ac["seac"] and [(k["glyph_name"], k["glyph"], k["dx"], k["dy"]) for k in ac["components"]] == \
        [("A", 2, 0, 0), ("acute", 9, 110, 50)] and ac["unicode"] == "Á"
    md = render(r, Options())
    assert "Type 1 cubic outlines" in md and "Font dictionary" in md and "Custom encoding" in md


def test_t1_tiny_pfa_same_glyphs():
    p = conv("t1_tiny.pfb")
    r = conv("t1_tiny.pfa")
    assert r.format_id == "font_type1" and not r.errors and not r.warnings
    t1 = r.data["type1"]
    assert t1["container"] == "PFA" and t1["eexec_encoding"] == "hex" and t1["private"]["lenIV"] == 0
    assert t1["encoding"] == {"type": "StandardEncoding"} and glyph(r, "A")["codes"] == [65]
    assert "-|" in t1["private"] and t1["header"].startswith("PS-AdobeFont-1.0")
    strip = lambda g: {k: v for k, v in g.items() if k != "codes"}
    assert [strip(g) for g in r.data["glyphs"]["list"]] == [strip(g) for g in p.data["glyphs"]["list"]]


def test_leniv_minus_one_unencrypted_charstrings():
    import gen_type1_samples as G
    clear, enc, tr = G.font_program("LenIVTest", G.GLYPHS, G.SUBRS, True, -1)
    info, res = T.decode_type1(G.pfb(clear, enc, tr))
    ref = T.decode_type1(open(os.path.join(F, "t1_tiny.pfb"), "rb").read())[1]
    assert info["private"]["lenIV"] == -1 and res["stats"]["damaged"] == 0
    assert [g.get("outline") for g in res["list"]] == [g.get("outline") for g in ref["list"]]


def test_real_p052_subset():
    r = conv("p052_roman_subset.pfb")
    assert not r.errors and not r.warnings
    st = r.data["glyphs"]["stats"]
    assert st["glyphs"] == 16 and st["damaged"] == 0 and st["hint_replacements"] > 0
    pr = r.data["type1"]["private"]
    assert len(pr["StemSnapH"]) == 12 and pr["StemSnapH_fallback"] == [34, 41] and "StemSnapLength" not in pr
    o = glyph(r, "O")
    assert o["contours"] == 2 and o["width"] == 786 and o["bbox"] == [22, -20, 764, 709]
    assert r.summary["notice"].startswith("(URW)++")


def test_sniff_and_tokens():
    pfb = open(os.path.join(F, "t1_tiny.pfb"), "rb").read()
    pfa = open(os.path.join(F, "t1_tiny.pfa"), "rb").read()
    assert pick(pfb, "x.bin").id == "font_type1" and pick(pfa, "noext").id == "font_type1"
    toks = T.tokens(b"/a (x\\(y\\)\\101\\n) <41 42> 16#FF -1.5e2 % comment\n[1 {2}] 3 RD abc")
    assert toks == [("lit", "a"), ("str", b"x(y)A\n"), ("hex", b"AB"), ("int", 255), ("real", -150.0),
                    ("punct", "["), ("int", 1), ("punct", "{"), ("int", 2), ("punct", "}"), ("punct", "]"),
                    ("int", 3), ("bin", b"abc")]
    data = bytes(range(256)) * 3
    assert T.decrypt(T.encrypt(data, 4330), 4330, 0) == data


def test_damaged_type1():
    data = open(os.path.join(F, "t1_tiny.pfb"), "rb").read()
    r = convert_bytes(data[:len(data) // 2], "x.pfb", Options())        # truncated binary segment
    assert r.format_id == "font_type1" and not r.errors and r.warnings
    assert any("truncated" in w for w in r.warnings)
    with pytest.raises(T.T1Error):                                       # endless subroutine recursion
        T._T1([b"\x8b\x0a"], -1).run(b"\x8b\x0a")
    with pytest.raises(T.T1Error):
        T._T1([], -1).run(b"\x8b\x90\x8b\x0c\x10")                    # callothersubr with too many args
    # a charstring with a reserved operator -> per-glyph problem, rest decoded
    import gen_type1_samples as G
    gl = dict(G.GLYPHS)
    clear, enc, tr = G.font_program("Bad", gl, G.SUBRS, True, -1)
    plain = T.decrypt(enc, 55665, 4)
    bad_cs = G.compile_cs([0, 500, "hsbw"]) + b"\x02"
    k = plain.index(b"/B ")
    end = plain.index(b" ND\n", k)
    plain = plain[:k] + b"/B %d RD " % len(bad_cs) + bad_cs + plain[end:]
    info, res = T.decode_type1(G.pfb(clear, G.encrypt(b"\0\0\0\0" + plain, 55665), tr))
    assert res["stats"]["damaged"] == 1 and "reserved operator 2" in next(g for g in res["list"] if g["name"] == "B")["problem"]
    assert res["stats"]["glyphs"] == 11


def test_bare_cff_file():
    r = conv("cff_tiny.cff")
    assert r.format_id == "font" and not r.errors and not r.warnings
    assert r.summary["kind"].startswith("bare CFF") and r.summary["cff_font_name"] == "A2TCffTiny"
    otf = conv("cff_tiny.otf")
    assert [g.get("outline") for g in r.data["glyphs"]["list"]] == [g.get("outline") for g in otf.data["glyphs"]["list"]]
    assert glyph(r, "A")["width"] == 700 and "CFF cubic outlines" in render(r, Options())
    c2 = convert_bytes(b"\x02\x00\x05\x00\x10" + b"\0" * 32, "x.cff", Options())
    assert c2.format_id == "font" and c2.warnings and "CFF2" in c2.warnings[0]


@pytest.mark.parametrize("name,cid", [("definefont4_cff.swf", False), ("avm2__textline_validity__test.swf", True)])
def test_swf_definefont4_font_child(name, cid):
    r = convert_file(os.path.join(SAMPLES, "swf", name), Options())
    fonts = [c for c in r.children if c.format_id == "font"]
    assert len(fonts) == 1 and not fonts[0].errors
    go = fonts[0].summary["glyph_outlines"]
    assert go["outline_type"] == "cubic (CFF)" and go["contours"] > 0 and fonts[0].data["glyphs"]["stats"]["damaged"] == 0
    assert bool(fonts[0].data["cff"]["cid_keyed"]) == cid
    s = json.dumps(r.data, default=str)
    assert '"font_child"' in s


@pytest.mark.skipif(not os.path.exists(DEVPY), reason="dev venv not present")
def test_crosscheck_tool_on_samples():
    r = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_type1.py"), F], capture_output=True, text=True, timeout=300)
    if "No module named" in r.stderr:
        pytest.skip("fontTools not installed in the dev venv")
    assert r.returncode == 0 and "OK 3 Type 1 fonts" in r.stdout, r.stdout + r.stderr
