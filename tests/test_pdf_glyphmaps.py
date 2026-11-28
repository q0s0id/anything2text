"""PDF fonts: glyph maps from the embedded programs (TrueType (3,0)/(1,0) cmap + post names, CIDToGIDMap, CFF charset),
Unicode fallback without ToUnicode, /Widths and /W vs program advances (samples from tools/gen_pdf_cid_samples.py)."""
import os
import subprocess
import sys

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import fonts_cff as C
from a2t.formats import pdf as P
from a2t.markdown import render
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "pdf")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def conv(name):
    rep = convert_file(os.path.join(D, name), Options())
    return rep, {f["resource"]: f for f in rep.data["fonts"]}


def test_truetype_symbolic_cmap_30_10_and_post_names():
    rep, fonts = conv("fonts_truetype_symbolic.pdf")
    assert not rep.errors and not rep.warnings
    lines = rep.data["pages"][0]["text"].split("\n")
    # S1: (3,0) cmap U+F021.. -> Euro, A, uni0416, glyph7 (generic name, no Unicode -> code kept as before), space
    assert lines[0].rstrip() == "€AЖ$"
    s1 = fonts["S1"]["code_map"]
    assert s1["33"] == {"gid": 1, "via": "(3,0) cmap U+F021", "glyph": "Euro", "unicode": "€", "unicode_from": "glyph name",
                        "program_advance": 600.0, "pdf_width": 600.0}
    assert "unicode" not in s1["36"] and s1["36"]["glyph"] == "glyph7"
    assert fonts["S1"]["encoding"] == "StandardEncoding; 4 codes from the embedded TrueType cmap / glyph names"
    wc = fonts["S1"]["width_check"]
    assert (wc["compared"], wc["matching"], wc["mismatching"]) == (5, 4, 1)
    assert wc["mismatches"] == [{"code": 34, "pdf_width": 900.0, "program_advance": 600.0}]
    # S2: (1,0) Mac cmap only
    assert lines[1] == "€B"
    assert fonts["S2"]["code_map"]["65"]["via"] == "(1,0) cmap"
    # S3: nonsymbolic WinAnsi + Differences name unknown to the glyph list -> post name -> program (3,1) cmap
    assert lines[2] == "ЖB"
    s3 = fonts["S3"]["code_map"]
    assert s3["65"]["via"] == "Differences glyph name (post table)" and s3["65"]["unicode_from"] == "program Unicode cmap"
    assert s3["66"]["via"] == "encoding -> (3,1) cmap"
    md = render(rep, Options())
    assert "Glyph map of AAAAAA+SymTT from the embedded program" in md
    assert "Widths of AAAAAA+SymTT vs program advances (info): 5 compared, 4 matching, 1 mismatching" in md


def test_cid_fonts_cidtogidmap_charset_and_unicode_fallback():
    rep, fonts = conv("fonts_cid_programs.pdf")
    assert not rep.errors
    lines = rep.data["pages"][0]["text"].split("\n")
    assert lines[:3] == ["AЖ€", "€ЖA", "Ag"]  # C3: /W looked up by CID 3 (4000), not by code 0x41 -> no gap before g
    assert lines[3] == "\ufffd\ufffd"  # bare CID CFF without cmap (Ordering Identity): not guessed
    assert lines[4] == "A"  # C5: predefined UniJIS-UCS2-H -> the code is UCS-2 text
    c1 = fonts["C1"]
    assert c1["cid_to_gid"] == "Identity"
    assert c1["cid_glyphs"][3] == {"cid": 3, "gid": 3, "glyph": "Euro", "unicode": "€", "unicode_from": "glyph name",
                                   "pdf_width": 750.0, "program_advance": 600.0}
    assert c1["width_check"]["mismatches"] == [{"cid": 3, "pdf_width": 750.0, "program_advance": 600.0}]
    c2 = fonts["C2"]
    assert c2["cid_to_gid"] == "stream (103 CIDs, 4 mapped)"
    assert [(g["cid"], g["gid"], g.get("unicode")) for g in c2["cid_glyphs"]] == [(0, 0, None), (100, 3, "€"), (101, 2, "Ж"),
                                                                                  (102, 1, "A")]
    c3 = fonts["C3"]
    assert c3["cid_to_gid"] == "CFF charset (7 CIDs)"
    assert c3["encoding"] == "embedded CMap A2T-OneByte (no ToUnicode); Unicode from the embedded program for 5 CIDs"
    assert {g["cid"]: g.get("unicode") for g in c3["cid_glyphs"]}[537] == "g"
    c4 = fonts["C4"]
    assert [g["glyph"] for g in c4["cid_glyphs"]][:3] == [".notdef", "cid00003", "cid00537"]
    # FDArray FontMatrix (1/2048) applied to the CFF widths
    assert c4["width_check"]["matching"] == 1 and c4["width_check"]["mismatches"][0]["cid"] == 537
    assert "code -> CID unknown" in fonts["C5"]["encoding"] and "UCS2 code units" in fonts["C5"]["encoding"]
    assert fonts["C5"]["predefined_cmap"]["kind"] == "unicode"
    assert fonts["C5"]["cid_to_gid"] == "Identity (default, no CIDToGIDMap)"
    # the CIDToGIDMap stream was interpreted -> not dumped raw
    objs = {o["num"]: o for o in rep.data["objects"]}
    assert "raw" not in objs[24]
    md = render(rep, Options())
    assert "CID glyphs of BBBBBB+CidTTMap (CIDToGIDMap / charset: stream (103 CIDs, 4 mapped); 4 CIDs)" in md


def test_existing_samples_gain_width_checks_without_text_changes():
    rep, fonts = conv("fonts_embedded.pdf")
    assert rep.data["pages"][0]["text"].split("\n") == ["AO", "ABC", "AÁB", "DEF", "Ag", "ABÁBC", "OA", "AA"]
    assert not rep.warnings
    assert fonts["F1"]["width_check"]["matching"] == 5
    assert fonts["F6"]["code_map"]["131"] == {"gid": 3, "via": "Differences", "glyph": "B", "unicode": "B",
                                              "unicode_from": "glyph name", "program_advance": 640.0, "pdf_width": 600.0}
    assert fonts["F5"]["cid_to_gid"] == "CFF charset (7 CIDs)"
    # private glyph-info keys never leak into the output
    assert not any(k.startswith("_") for fp in rep.data["font_programs"] for k in fp)


def test_parse_cmap_cid_ranges_and_cff_dotsection():
    cm = P.parse_cmap(b"1 begincodespacerange <00> <FF> endcodespacerange 1 begincidchar <41> 3 endcidchar "
                      b"1 begincidrange <61> <63> 100 endcidrange")
    assert cm["cid"] == {b"A": 3, b"a": 100, b"b": 101, b"c": 102}
    # Type 2 'dotsection' (12 0) is a no-op, not a damaged charstring
    t = C.interpret(bytes([139, 139, 21, 12, 0, 14]), [], [], 0, 500)  # 0 0 rmoveto dotsection endchar
    assert t.width == 500


def test_crosscheck_glyph_maps_against_fonttools():
    pytest.importorskip("fontTools")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "crosscheck_pdf_glyphmaps.py")], capture_output=True,
                       text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "0 with differences" in r.stdout


def test_fonts_not_used_by_text_are_swept():
    rep, _ = conv("fonts_unused_resources.pdf")
    assert not rep.errors and not rep.warnings
    assert rep.data["pages"][0]["text"] == "a"
    got = {(f["resource"], f["base_font"]): f for f in rep.data["fonts"]}
    assert "used_in_text" not in got[("T1", None)]
    places = {k: (f.get("used_in_text"), f.get("found_in")) for k, f in got.items() if k[0] != "T1"}
    assert places == {("R1", "AAAAAA+Type3Inner"): (False, ["Type3 font T1 resources"]),
                      ("U1", "BBBBBB+UnusedSym"): (False, ["page 1 resources"]),
                      ("X1", "Courier"): (False, ["page 1 resources > Form Fm0"]),
                      ("D1", "Helvetica"): (False, ["AcroForm /DR"]),
                      (None, "Times-Roman"): (False, ["object only (not listed in any resource dictionary walked)"])}
    assert rep.summary["fonts_not_used_in_text"] == 5 and rep.summary["embedded_font_programs"] == 2
    # swept fonts get the same treatment: program children, glyph maps, width checks
    u1 = got[("U1", "BBBBBB+UnusedSym")]
    assert u1["code_map"]["33"]["glyph"] == "Euro" and u1["font_program"]["child"] == 1
    assert got[("R1", "AAAAAA+Type3Inner")]["width_check"]["matching"] == 1
    assert len(rep.children) == 2
    # fonts used by text are not listed twice (direct and referenced font dicts)
    rep2, fonts2 = conv("fonts_embedded.pdf")
    assert len(rep2.data["fonts"]) == 8 and rep2.summary["fonts_not_used_in_text"] == 0
