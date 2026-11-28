"""PDF embedded font programs (FontFile / FontFile2 / FontFile3) -> font converter children."""
import os

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import fonts_cff as C
from a2t.markdown import render
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "pdf")


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def test_embedded_font_programs_become_font_children():
    rep = conv("fonts_embedded.pdf")
    assert rep.format_id == "pdf" and not rep.errors
    fonts = {f["resource"]: f for f in rep.data["fonts"]}
    progs = rep.data["font_programs"]
    assert rep.summary["embedded_font_programs"] == len(progs) == 6
    kinds = {f: fonts[f]["font_program"]["kind"] for f in fonts}
    assert kinds == {"F1": "TrueType (FontFile2)", "F2": "Type1C (FontFile3)", "F3": "Type 1 (FontFile)",
                     "F4": "OpenType (FontFile3)", "F5": "CIDFontType0C (FontFile3)", "F6": "Type1C (FontFile3)",
                     "F7": "TrueType (FontFile2)", "F8": "TrueType (FontFile2)"}
    kids = rep.children
    assert len(kids) == 6
    by = {f: kids[fonts[f]["font_program"]["child"]] for f in fonts}
    assert by["F1"].format_id == "font" and by["F1"].summary["kind"] == "TrueType"
    assert by["F1"].summary["glyph_outlines"]["composite"] == 5
    assert by["F2"].summary["kind"].startswith("bare CFF") and by["F2"].summary["cff_font_name"] == "A2TCffTiny"
    assert by["F3"].format_id == "font_type1" and by["F3"].summary["font_name"] == "A2TType1Tiny"
    assert by["F3"].summary["eexec"] == "binary" and by["F3"].summary["glyph_outlines"]["composite"] == 1
    assert by["F4"].summary["kind"] == "OpenType/CFF"
    assert by["F5"].summary["cff_cid"] == "Adobe-Identity-0" and by["F5"].summary["glyphs"] == 7
    assert not any(k.errors for k in kids)
    # name / BaseFont / subtype / object / kind recorded on the child and the PDF entry
    meta = by["F3"].data["pdf_font_program"]
    assert meta == {"key": "FontFile", "kind": "Type 1 (FontFile)", "object": "32 0 R", "base_font": "A2TType1Tiny",
                    "font_subtype": "Type1", "resource": "F3"}
    p3 = fonts["F3"]["font_program"]
    assert (p3["object"], p3["length1"], p3["length2"], p3["length3"]) == ("32 0 R", 873, 1505, 533)
    assert fonts["F5"]["font_program"]["stream_subtype"] == "CIDFontType0C" and fonts["F5"]["descendant"] == "CIDFontType0"
    # dedupe: same object (F8 shares F1's descriptor) and same bytes in another object (F7)
    p1 = fonts["F1"]["font_program"]
    assert fonts["F7"]["font_program"]["child"] == fonts["F8"]["font_program"]["child"] == p1["child"]
    assert p1["objects"] == ["12 0 R", "72 0 R"] and len(p1["used_by"]) == 3
    # font streams were interpreted -> not dumped raw again in the object list
    objs = {o["num"]: o for o in rep.data["objects"]}
    assert all("raw" not in objs[n] for n in (12, 22, 32, 42, 53, 62, 72))
    assert not rep.warnings


def test_builtin_encodings_used_for_text_and_recorded():
    rep = conv("fonts_embedded.pdf")
    fonts = {f["resource"]: f for f in rep.data["fonts"]}
    lines = rep.data["pages"][0]["text"].split("\n")
    # F3: no /Encoding -> the Type 1 program's custom Encoding (200=A, 193=Aacute) instead of StandardEncoding
    assert lines[2] == "AÁB"
    assert fonts["F3"]["encoding"].startswith("built-in encoding of the embedded Type 1")
    assert fonts["F3"]["builtin_encoding"]["Aacute"] == 193 and fonts["F3"]["builtin_encoding"]["A"] == [65, 200]
    # F6: custom CFF Encoding (128 A, 129 B, 130 Aacute, 65 C) + Differences [131 /B] on top of it
    assert lines[5] == "ABÁBC"
    assert fonts["F6"]["builtin_encoding"] == {"space": 32, "C": 65, "A": 128, "B": 129, "Aacute": 130}
    assert fonts["F6"]["encoding"].endswith("+ 1 Differences")
    # explicit encodings keep priority; standard built-in encodings are not listed glyph by glyph
    assert fonts["F1"]["encoding"] == "WinAnsiEncoding" and "builtin_encoding" not in fonts["F2"]
    assert fonts["F2"]["font_program"]["builtin_encoding"] == "Standard"
    assert lines[:2] == ["AO", "ABC"] and lines[3:5] == ["DEF", "Ag"]
    md = render(rep, Options())
    assert "Embedded font programs" in md and "Built-in encoding of A2TType1Tiny" in md and "Aacute=193" in md


def test_broken_font_programs_only_warn():
    rep = conv("fonts_broken.pdf")
    assert rep.format_id == "pdf" and not rep.errors
    assert rep.data["pages"][0]["text"].split("\n") == [f"Hello {i}" for i in range(1, 6)]
    fonts = {f["resource"]: f["font_program"] for f in rep.data["fonts"]}
    assert fonts["B1"]["problem"].startswith("stream not decoded") and "child" not in fonts["B1"]
    assert fonts["B2"]["problem"] == "missing"
    assert "does not start like a Type 1" in fonts["B3"]["problem"]
    assert fonts["B4"]["problem"].startswith("CFF not decoded") and rep.children[fonts["B4"]["child"]].errors
    assert fonts["B5"]["problem"].startswith("not a stream")
    w = " | ".join(rep.warnings)
    for b in ("B1", "B2", "B3", "B4", "B5"):
        assert f"font {b} " in w
    # the undecodable stream stays raw in the object list
    objs = {o["num"]: o for o in rep.data["objects"]}
    assert "raw" in objs[12]


def test_cff_custom_encoding_formats():
    names = [".notdef", "A", "B", "C", "D"]
    # format 0: 4 codes (D unencoded = code 0) + supplement (bit 7): code 0x41 -> SID 34 ("A" in the standard strings)
    b = bytes([0x80, 4, 0x61, 0x62, 0x63, 0, 1, 0x41, 0, 34])
    assert C._encoding(b, 0, names, [], []) == {0x41: "A", 0x61: "A", 0x62: "B", 0x63: "C"}
    # format 1: ranges 0x30..0x31 -> A, B; 0x50 -> C
    b = bytes([1, 2, 0x30, 1, 0x50, 0])
    assert C._encoding(b, 0, names, [], []) == {0x30: "A", 0x31: "B", 0x50: "C"}
    probs = []
    assert C._encoding(bytes([1, 5, 0x30]), 0, names, [], probs) == {} and probs == ["Encoding runs past the table"]
