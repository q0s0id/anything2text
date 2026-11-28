"""Adobe font metrics: AFM / AMFM (a2t.formats.fonts_afm) and Windows PFM; cross-check tool."""
import os
import random
import subprocess
import sys

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import fonts_afm as A
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick

F = os.path.join(SAMPLES, "fonts")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEVPY = "/workspace/a2t-devvenv/bin/python"
URW = "/usr/share/fonts/type1/urw-base35"


def conv(name):
    return convert_file(os.path.join(F, name), Options())


def raw(name):
    return open(os.path.join(F, name), "rb").read()


def glyph(rep, name):
    return next(g for g in rep.data["glyphs"]["list"] if g.get("name") == name)


def test_afm_tiny_every_keyword():
    r = conv("afm_tiny.afm")
    assert r.format_id == "font_afm" and not r.errors and not r.warnings and not r.unparsed
    a = r.data["afm"]
    assert a["kind"] == "FontMetrics" and a["version"] == "4.1"
    h = a["header"]
    assert h["FontName"] == "A2TMetricsTiny" and h["FontBBox"] == [-50, -250, 1050, 900] and h["Version"] == "001.002"
    assert (h["MappingScheme"], h["EscChar"], h["Characters"], h["MetricsSets"]) == (2, 255, 9, 2)
    assert h["IsBaseFont"] is True and h["IsFixedV"] is False and h["IsCIDFont"] is False and h["VVector"] == [500, 880]
    assert (h["CapHeight"], h["XHeight"], h["Ascender"], h["Descender"], h["StdHW"], h["StdVW"]) == (700, 480, 750, -220, 40, 85.5)
    assert h["XA2TVendorKey"] == "kept verbatim" and a["unknown_keys"] == ["XA2TVendorKey"]
    assert a["comments"] == ["a2t synthetic AFM covering every TN #5004 keyword", "second comment line"]
    d0, d1 = a["directions"]
    assert d0["direction"] == 0 and d0["ItalicAngle"] == -12.5 and d0["CharWidth"] == [600, 0] and d0["IsFixedPitch"] is False
    assert d1["direction"] == 1 and d1["CharWidth"] == [0, -1000] and d1["IsFixedPitch"] is True
    g = r.data["glyphs"]["list"]
    assert [x["name"] for x in g] == ["space", "A", "f", "I", "V", "Z", "fi", "fl", "Adieresis"]
    A_ = glyph(r, "A")
    assert A_["code"] == 65 and A_["width"] == 700 and A_["bbox"] == [10, 0, 690, 700] and A_["unicode"] == "A"
    assert A_["ligatures"] == [{"successor": "A", "ligature": "Adieresis"}]
    f = glyph(r, "f")
    assert f["width"] == 520 and f["W0X"] == 520 and f["W1X"] == 0 and [x["ligature"] for x in f["ligatures"]] == ["fi", "fl"]
    assert glyph(r, "I")["W"] == [300, 0] and glyph(r, "I")["width"] == 300
    v = glyph(r, "V")
    assert v["VV"] == [320, 880] and v["W1Y"] == -1000
    z = glyph(r, "Z")
    assert z["code"] == 90 and z["code_hex"] and z["WY"] == 0
    fi = glyph(r, "fi")
    assert fi["code"] == -1 and fi["W0"] == [750, 0] and fi["W1"] == [0, -1000] and fi["W0Y"] == 0 and fi["width"] == 750
    assert glyph(r, "Adieresis")["unicode"] == "Ä"
    k = r.data["kerning"]
    assert k["tracks"][0] == {"degree": -1, "min_ptsize": 6, "min_kern": 0.1, "max_ptsize": 72, "max_kern": -2.5}
    assert len(k["tracks"]) == 2
    pairs = [(p["type"], p["left"], p["right"], p.get("x"), p.get("y"), p["set"]) for p in k["pairs"]]
    assert pairs == [("KPX", "A", "V", -80, None, 0), ("KP", "V", "A", -75, 0, 0), ("KPY", "A", "Z", None, 5, 0),
                     ("KPH", 0x41, 0x5A, -20, 0, 0), ("KPX", "f", "i", -15, None, 0), ("KPY", "V", "V", None, -30, 1)]
    assert k["declared"] == {"TrackKern": 2, "KernPairs": 4, "KernPairs0": 1, "KernPairs1": 1}
    c = r.data["composites"]
    assert c[0] == {"name": "Adieresis", "count": 2, "parts": [{"glyph": "A", "dx": 0, "dy": 0},
                                                                {"glyph": "dieresis", "dx": 160, "dy": 180}]}
    assert c[1]["parts"][2] == {"glyph": "dotaccent", "dx": 220, "dy": 300.5}
    s = r.summary
    assert (s["glyphs"], s["encoded"], s["unencoded"], s["kern_pairs"], s["track_kerns"], s["composites"]) == (9, 7, 2, 6, 2, 2)
    assert (s["width_min"], s["width_max"], s["ligature_entries"], s["glyph_bbox_union"]) == (250, 760, 3, [5, 0, 740, 880])
    md = render(r, Options())
    for t in ("Font metrics header", "Writing directions", "Glyph metrics (9)", "Track kerning", "Kern pairs (6)",
              "Composites", "| f | f | 520 |", "i→fi, l→fl", "dotaccent (220,300.5)"):
        assert t in md, t


def test_amfm_blocks():
    r = conv("afm_tiny.amfm")
    assert r.format_id == "font_afm" and not r.warnings and not r.errors
    assert r.summary["kind"] == "AMFM (multiple master) font metrics"
    a = r.data["afm"]
    assert a["header"]["Masters"] == 2 and a["header"]["Axes"] == 1 and a["header"]["WeightVector"] == "[0.5 0.5]"
    assert [b["block"] for b in a["blocks"]] == ["Axis", "Master", "Master", "PrimaryFonts", "ConversionPrograms"]
    assert a["blocks"][2]["entries"][0] == ["FontName", "A2TMM-Black"]
    assert a["blocks"][3]["args"] == "2" and a["blocks"][3]["entries"][0][0] == "PC"
    assert "Block Master" in render(r, Options())


def test_real_urw_afm():
    r = conv("StandardSymbolsPS.afm")
    assert r.format_id == "font_afm" and not r.warnings and not r.errors
    s = r.summary
    assert (s["font_name"], s["glyphs"], s["glyphs_declared"], s["encoded"], s["unencoded"]) == ("StandardSymbolsPS", 191, 191, 190, 1)
    assert s["font_bbox"] == [-180, -293, 1090, 1010] and s["glyph_bbox_union"] == [-180, -293, 1090, 1010]
    assert r.data["afm"]["header"]["UnderlinePosition"] == -229 and r.data["afm"]["header"]["IsFixedPitch"] is False
    u = glyph(r, "universal")
    assert (u["code"], u["width"], u["bbox"]) == (34, 713, [31, 0, 681, 673])
    assert glyph(r, "numbersign")["unicode"] == "#" and r.summary["unicode_guessed"] == 190


@pytest.mark.skipif(not os.path.exists(os.path.join(URW, "StandardSymbolsPS.t1")), reason="URW base35 not installed")
def test_real_afm_matches_type1_outlines():
    from a2t.formats import fonts_t1 as T
    a = A.parse_afm(raw("StandardSymbolsPS.afm").decode())
    _, gl = T.decode_type1(open(os.path.join(URW, "StandardSymbolsPS.t1"), "rb").read())
    t1 = {g["name"]: g for g in gl["list"]}
    assert all(r["width"] == t1[r["name"]]["width"] for r in a["glyphs"])
    same = sum(1 for r in a["glyphs"] if "bbox" in t1[r["name"]] and
               r["bbox"] == [int(x // 1) if i < 2 else -int(-x // 1) for i, x in enumerate(t1[r["name"]]["bbox"])])
    assert same == 181      # + space/.notdef empty = 183 identical; 8 glyphs carry the control-point box (crosscheck_afm.py)


def test_afm_malformed_never_crashes():
    txt = raw("afm_tiny.afm").decode()
    bad = (txt.replace("C 73 ; W 300 0 ;", "C 73 ; W 300 ; QQ 1 ;")
              .replace("KPY A Z 5", "KPY A Z five\nKPQ A B 1\nKPX A")
              .replace("TrackKern -2 8 -0.5 48 -4", "TrackKern -2 8")
              .replace("CC Aring 3 ; PCC A 0 0 ;", "CC Aring 3 ; PCC A x 0 ;")
              .replace("CapHeight 700", "CapHeight 700\nCapHeight 710\nIsBaseFont maybe")
              .replace("EndComposites\nEndFontMetrics\n", "EndComposites\nEndCharMetrics\n"))
    r = convert_bytes(bad.encode(), "x.afm")
    assert r.format_id == "font_afm" and not r.errors
    w = "\n".join(r.warnings)
    for t in ("W needs 2 numbers", "bad kern pair", "unknown kern pair keyword KPQ", "bad track kern", "bad composite",
              "duplicate key CapHeight", "IsBaseFont expects true/false", "EndCharMetrics without matching",
              "missing EndFontMetrics", "StartKernPairs declares 4 entries, 6 found"):
        assert t in w, t
    assert r.data["afm"]["header"]["CapHeight"] == [700, 710]
    assert glyph(r, "I")["unparsed"] == ["W 300", "QQ 1"] and len(r.data["glyphs"]["list"]) == 9
    assert r.unparsed and len(r.data["kerning"]["pairs"]) == 5
    # garbage + truncations at every 37 bytes: never an exception / fallback
    for cut in range(0, len(txt), 37):
        rr = convert_bytes(txt[:cut].encode(), "t.afm", forced="font_afm")
        assert not rr.errors
    rr = convert_bytes(b"StartFontMetrics 2.0\nC 1 ; WX \xff\xfe ;\n\x00\x01 junk\nEndFontMetrics\ntrailing\n", "j.afm")
    assert rr.format_id == "font_afm" and not rr.errors and any("after EndFontMetrics" in x for x in rr.warnings)


def test_afm_sniff_without_extension():
    assert pick(raw("afm_tiny.afm"), "noext").id == "font_afm"
    assert pick(raw("afm_tiny.amfm"), "x.txt").id == "font_afm"
    assert pick(b"StartCompFontMetrics 1.0\nDescendents 0\nEndCompFontMetrics\n", "x").id == "font_afm"


def test_pfm_tiny():
    r = conv("pfm_tiny.pfm")
    assert r.format_id == "font_pfm" and not r.errors and not r.warnings and not r.unparsed
    p = r.data["pfm"]
    h = p["header"]
    assert (h["dfVersion"], h["dfSize"], h["dfType"], h["dfWeight"], h["dfFirstChar"], h["dfLastChar"]) == (0x100, 400, 0x81, 500, 32, 90)
    assert h["dfCopyright"] == "a2t synthetic PFM (public domain)" and h["dfAscent"] == 750 and h["dfExternalLeading"] == 196
    assert p["decoded"]["charset"] == "ANSI" and p["decoded"]["family"] == "FF_SWISS" and p["decoded"]["pitch"] == "variable"
    assert p["extension"]["dfSizeFields"] == 30 and p["extension"]["dfExtMetricsOffset"] == 147
    assert (p["device_name"], p["face_name"], p["postscript_name"]) == ("PostScript", "a2t Metrics Tiny", "A2TMetricsTiny")
    e = p["exttextmetric"]
    assert (e["etmCapHeight"], e["etmXHeight"], e["etmLowerCaseDescent"], e["etmSlant"], e["etmKernPairs"], e["etmKernTracks"]) == (700, 480, -220, -125, 4, 2)
    afm = {g["code"]: g["width"] for g in conv("afm_tiny.afm").data["glyphs"]["list"] if 32 <= g["code"] <= 90}
    pw = {w["code"]: w["width"] for w in p["widths"]}
    assert len(pw) == 59 and all(pw[c] == w for c, w in afm.items()) and p["widths"][33]["char"] == "A"
    assert p["kern_pairs"][0] == {"left": 65, "right": 86, "x": -80} and len(p["kern_pairs"]) == 4 and p["pair_kern_count_word"]
    assert p["track_kerns"][1] == {"degree": -2, "min_size": 8, "min_amount": -1, "max_size": 48, "max_amount": -4}
    assert r.summary["bytes_explained"] == 400 and r.summary["postscript_name"] == "A2TMetricsTiny"
    md = render(r, Options())
    assert "PFM structures" in md and "Extent table (59 widths" in md and "Kern pairs (4)" in md and "Track kerning" in md


def test_pfm_v2_width_table_no_count():
    r = conv("pfm_tiny_v2.pfm")
    assert r.format_id == "font_pfm" and not r.errors and not r.warnings and not r.unparsed
    p = r.data["pfm"]
    assert p["header"]["dfVersion"] == 0x200 and p["decoded"]["charset"] == "SYMBOL"
    assert len(p["width_table"]) == 40 and p["width_table"][-1] == 0 and p["width_table"][33] == 700
    assert p["pair_kern_count_word"] is False and len(p["kern_pairs"]) == 4 and "track_kerns" not in p
    assert "char" not in p["widths"][1]


def test_pfm_sniff_and_damage():
    d = raw("pfm_tiny.pfm")
    assert pick(d, "noext").id == "font_pfm"
    assert pick(d[:300], "cut.pfm").id == "font_pfm"           # dfSize mismatch: .pfm extension still wins
    fake = bytearray(d)
    fake[117:119] = b"\x00\x00"                                 # no PFMEXTENSION: e.g. a .fnt raster font header
    assert pick(bytes(fake), "x.fnt").id != "font_pfm"
    fake = bytearray(d)
    fake[0:2] = b"\x00\x05"
    assert pick(bytes(fake), "x.bin").id != "font_pfm"
    r = convert_bytes(d[:300], "cut.pfm")
    assert not r.errors and any("dfSize 400" in w for w in r.warnings) and any("truncated" in w for w in r.warnings)
    rnd = random.Random(5)
    for cut in list(range(0, len(d), 23)) + [len(d)]:
        rr = convert_bytes(d[:cut], "c.pfm", forced="font_pfm")
        assert all(e.get("converter") == "font_pfm" for e in rr.errors)   # clean error, never a crash/fallback
    for _ in range(200):
        b = bytearray(d)
        for _ in range(6):
            b[rnd.randrange(len(b))] = rnd.randrange(256)
        rr = convert_bytes(bytes(b), "m.pfm", forced="font_pfm")
        assert all(e.get("converter") == "font_pfm" for e in rr.errors)
    junk = d + b"\x01\x02junk"
    rr = convert_bytes(junk, "j.pfm")
    assert rr.format_id == "font_pfm" and rr.unparsed and rr.unparsed[0].offset == 400


def test_generator_reproduces_samples(tmp_path):
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import gen_afm_pfm_samples as G
    assert G.pfm() == raw("pfm_tiny.pfm") and G.AFM.encode() == raw("afm_tiny.afm")


@pytest.mark.skipif(not os.path.exists(os.path.join(URW, "StandardSymbolsPS.t1")), reason="URW base35 not installed")
def test_crosscheck_tool():
    py = DEVPY if os.path.exists(DEVPY) else sys.executable
    out = subprocess.run([py, os.path.join(ROOT, "tools", "crosscheck_afm.py"), os.path.join(F, "StandardSymbolsPS.afm"),
                          os.path.join(URW, "D050000L.afm")], capture_output=True, text=True, timeout=120,
                         env={**os.environ, "PYTHONPATH": os.path.join(ROOT, "src")})
    assert out.returncode == 0, out.stdout + out.stderr
    assert "'glyphs': 394, 'width_same': 394" in out.stdout and "'identical_or_controlbox': 394" in out.stdout
    if "FONTTOOLS not installed" not in out.stdout:
        assert "FONTTOOLS 2 AFM files, 394 glyphs" in out.stdout


def test_nested_direction_blocks_keep_their_metrics():
    # fuzz find (afm_tiny.afm bit flip): a StartDirection inside another one; closing the inner block left the outer
    # block without a target dict -> TypeError -> generic fallback. Each block now keeps its own metrics.
    d = ("StartFontMetrics 4.1\nFontName X\nStartDirection 0\nUnderlinePosition -100\nStartDirection 1\n"
         "UnderlinePosition -50\nEndDirection\nItalicAngle 0\nEndDirection\nStartCharMetrics 1\nC 32 ; WX 250 ; N space ;\n"
         "EndCharMetrics\nEndFontMetrics\n")
    a = A.parse_afm(d)
    assert a["directions"] == [{"direction": 0, "line": 3, "UnderlinePosition": -100, "ItalicAngle": 0},
                               {"direction": 1, "line": 5, "UnderlinePosition": -50}]
    assert convert_bytes(d.encode(), "t.afm", Options()).format_id == "font_afm"
