"""Legacy binary Office: .doc (MS-DOC), .xls (BIFF8), .ppt (MS-PPT) on the own CFB reader."""
import os
import shutil
import struct
import subprocess
import sys

import pytest

from conftest import ROOT, SAMPLES
from a2t.cfb import open_cfb
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick

D = os.path.join(SAMPLES, "legacy_office")
DEVPY = "/workspace/a2t-devvenv/bin/python"
sys.path.insert(0, os.path.join(ROOT, "tools"))
from cfbwrite import build_cfb  # noqa: E402
import gen_legacy_office_samples as gen  # noqa: E402


def conv(name):
    rep = convert_file(os.path.join(D, name), Options())
    render(rep, Options())
    return rep


def md(rep, section):
    return dict(rep.markdown_sections)[section]


def streams_of(path):
    cf = open_cfb(open(path, "rb").read())
    return {"/".join(e.path): cf.read(e) for e in cf.walk() if e.type == 2}


# ------------------------------------------------------------------ .doc
def test_doc_piece_table_mixed_ansi_unicode_out_of_order():
    rep = conv("synthetic_pieces.doc")
    assert rep.format_id == "doc" and not rep.errors and not rep.warnings
    doc = rep.data["document"]
    assert [(p["cp"], p["compressed"]) for p in doc["pieces"]] == [(0, True), (20, False), (50, True), (127, True)]
    assert [p["fc"] for p in doc["pieces"]][:3] == [1161, 1101, 1024]  # stored in another order than the text
    b = doc["blocks"]
    assert b[0]["text"] == "Legacy Word sample. Привет, мир! Юникод-фрагмент."
    assert {"text": "q0id site", "link": "https://q0id.com/"} in b[1]["runs"] and {"note": "footnote", "note_id": "1"} in b[1]["runs"]
    assert doc["footnotes"]["1"]["text"] == "A footnote with Ünïcødé text."
    assert doc["fields"][0]["type"] == "HYPERLINK" and doc["fields"][0]["result"] == "q0id site"
    m = md(rep, "Document")
    assert "See [q0id site](https://q0id.com/) for more.[^fn1]" in m and "[^fn1]: A footnote with Ünïcødé text." in m
    assert all(s["decoded"] for s in rep.data["streams"])


def test_doc_libreoffice_rich_document():
    rep = conv("lo_sample.doc")
    assert rep.format_id == "doc" and not rep.errors
    s = rep.summary
    assert s["title"] == "Sample DOCX" and s["last_author"] == "Артем" and s["tables"] == 1 and s["headings"] == 2
    assert s["footnotes"] == 1 and s["endnotes"] == 1 and s["comments"] == 1 and s["pictures"] == 1
    m = md(rep, "Document")
    for frag in ("# Introduction", "## Details", "Plain, **bold** and *italic*", "[q0id.com](https://q0id.com/)", "- First bullet",
                 "  - Nested bullet", "1. Step one", "| q0lang | .q0l |", "[^fn1]: A footnote about q0id.", "[^en1]: An endnote.",
                 "header (section 1 odd header): Header text", "footer (section 1 odd footer): Page footer"):
        assert frag in m, frag
    pic = rep.children[rep.data["document"]["pictures"][0]["child"]]
    assert pic.format_id == "png"


def test_doc_damaged_variants_degrade_without_tracebacks():
    st = streams_of(os.path.join(D, "synthetic_pieces.doc"))
    word, table = st["WordDocument"], st["1Table"]
    # CLX points past the table stream
    bad = bytearray(word)
    struct.pack_into("<I", bad, 0x9A + 8 * 33, 10_000)
    for blob in (build_cfb({"WordDocument": bytes(bad), "1Table": table}), build_cfb({"WordDocument": word[:200], "1Table": table}),
                 build_cfb({"WordDocument": word}), build_cfb({"WordDocument": b"\xec\xa5" + word[2:40]})):
        rep = convert_bytes(blob, "x.doc", Options())
        render(rep, Options())
        assert rep.format_id in ("doc", "cfb", "generic")
        assert not any("Traceback" in str(e) for e in rep.errors)
        assert any(s.get("path") == "WordDocument" for s in rep.data.get("streams", [])) or rep.format_id != "doc"


def test_doc_embedded_workbook_in_object_pool():
    st = streams_of(os.path.join(D, "synthetic_pieces.doc"))
    xls = streams_of(os.path.join(D, "lo_sample.xls"))
    blob = build_cfb({"WordDocument": st["WordDocument"], "1Table": st["1Table"],
                      "ObjectPool": {"_1234": {"Workbook": xls["Workbook"]}}})
    rep = convert_bytes(blob, "emb.doc", Options())
    kids = [c for c in rep.children if c.format_id == "xls"]
    assert kids and kids[0].summary["sheets"] == 2
    assert any(s.get("child") is not None for s in rep.data["streams"] if s["path"].startswith("ObjectPool/_1234"))


# ------------------------------------------------------------------ .xls
def test_xls_xlwt_features():
    rep = conv("xlwt_features.xls")
    assert rep.format_id == "xls" and not rep.errors
    wb = rep.data["workbook"]
    assert [(s["name"], s["state"]) for s in wb["sheets"]] == [("Data", "visible"), ("Hidden", "hidden"), ("Strings", "visible")]
    cells = {c["ref"]: c for c in wb["sheets"][0]["cells"]}
    assert cells["A2"]["value"] == "Кисть" and cells["A3"]["value"] == "Холст ✓"
    assert cells["B2"]["kind"] == "date" and cells["B2"]["display"] == "2026-11-01" and cells["C2"]["display"] == "12.50"
    assert cells["F2"]["value"] is True and cells["F3"]["value"] is False
    assert cells["E5"]["formula"] == "SUM(E2:E4)" and cells["E6"]["formula"] == 'IF(E5>50,"big","small")'
    assert cells["E7"]["formula"] == 'Hidden!A1&" + "&TEXT(B2,"yyyy")'
    assert wb["sheets"][0]["merged"] == ["A9:C10"]
    strings = {c["ref"]: c["value"] for c in wb["sheets"][2]["cells"]}
    assert len(strings) == 1200 and strings["A1200"] == "unique string number 1199 — ёжик " + str(1199 * 7919 % 10007)
    m = md(rep, "Workbook")
    assert "### Sheet: Hidden _(hidden)_" in m and "Merged: A9:C10" in m


def test_xls_libreoffice_sample_names_comments_errors():
    rep = conv("lo_sample.xls")
    assert rep.format_id == "xls" and not rep.errors
    wb = rep.data["workbook"]
    cells = {c["ref"]: c for c in wb["sheets"][0]["cells"]}
    assert cells["B5"]["formula"] == "SUM(B2:B3)" and cells["B5"]["value"] == 1234.75
    assert cells["C4"]["type"] == "e" and cells["C4"]["value"] == "#DIV/0!"
    assert cells["D3"]["kind"] == "datetime" or cells["D3"]["display"] == "2026-11-26 18:00:00"
    assert rep.summary["defined_names"] == 2 and "- comment B2 (Артем): price in RUB" in md(rep, "Workbook")


def test_xls_rk_and_number_rendering():
    from a2t.formats.legacy_xls import num, rk
    assert rk(0x3FF00000 << 0) == 1.0 and rk((100 << 2) | 2) == 100 and rk((12345 << 2) | 3) == 123.45
    assert num(1.001e-05) == "0.00001001" and num(6.02e+23) == "6.02E+23" and num(2.0) == "2"


def test_xls_damaged_and_encrypted():
    wbk = streams_of(os.path.join(D, "lo_sample.xls"))["Workbook"]
    # FILEPASS right after BOF: reported, records kept
    bof_len = struct.unpack_from("<H", wbk, 2)[0]
    enc = wbk[:4 + bof_len] + struct.pack("<HHH", 0x002F, 2, 0) + wbk[4 + bof_len:]
    for blob in (build_cfb({"Workbook": enc}), build_cfb({"Workbook": wbk[:700]}), build_cfb({"Workbook": wbk[:6]})):
        rep = convert_bytes(blob, "x.xls", Options())
        render(rep, Options())
        assert not any("Traceback" in str(e) for e in rep.errors)
    rep = convert_bytes(build_cfb({"Workbook": enc}), "x.xls", Options())
    assert rep.format_id == "xls" and any("encrypt" in w.lower() for w in rep.warnings)


# ------------------------------------------------------------------ .ppt
def test_ppt_persist_directory_newest_edit_wins():
    rep = conv("synthetic_edits.ppt")
    assert rep.format_id == "ppt" and not rep.errors and not rep.warnings
    p = rep.data["presentation"]
    assert len(p["edits"]) == 2 and p["current_user"]["user_name"] == "q0s"
    s1, s2 = p["slides"]
    assert s1["title"] == "Legacy PowerPoint sample" and "Old title (superseded)" not in str(p["slides"])
    assert [t["text"] for t in s1["texts"]] == ["Legacy PowerPoint sample", "Text box with Ünïcødé ✓", "Outline-only body text"]
    assert s1["notes"] == "Speaker notes for slide one." and s2.get("hidden") is True and "notes" not in s2 or s2["notes"] is None
    assert s2["texts"][1]["text"] == "Привет из второго слайда\nSecond paragraph" and s2["texts"][1]["placeholder"] == "body"
    assert p["hyperlinks"] == [{"id": 1, "friendly_name": "q0id", "target": "https://q0id.com/"}]
    m = md(rep, "Presentation")
    assert "### Slide 2: Second slide _(hidden)_" in m and "- Привет из второго слайда" in m and "> **Notes:** Speaker notes" in m
    assert p["records"][0]["name"] == "Document" and p["records"][0]["children"][0]["name"] == "DocumentAtom"


def test_ppt_libreoffice_deck():
    rep = conv("lo_deck.ppt")
    assert rep.format_id == "ppt" and not rep.errors
    sl = rep.data["presentation"]["slides"]
    assert [s["title"] for s in sl] == ["q0idmation deck", "Components", "Hidden slide"]
    assert sl[1]["notes"] == "Mention the Discord community." and sl[2].get("hidden") and not sl[0].get("hidden")
    assert "q0player" in [ln for t in sl[1]["texts"] for ln in t["text"].split("\n")]


def test_ppt_broken_current_user_and_chain_fall_back_to_scans():
    st = streams_of(os.path.join(D, "synthetic_edits.ppt"))
    cu = bytearray(st["Current User"])
    struct.pack_into("<I", cu, 16, 3)  # offsetToCurrentEdit -> nonsense
    rep = convert_bytes(build_cfb({"PowerPoint Document": st["PowerPoint Document"], "Current User": bytes(cu)}), "x.ppt", Options())
    assert rep.format_id == "ppt" and any("last UserEditAtom" in w for w in rep.warnings)
    assert rep.data["presentation"]["slides"][0]["title"] == "Legacy PowerPoint sample"
    rep = convert_bytes(build_cfb({"PowerPoint Document": st["PowerPoint Document"]}), "x.ppt", Options())
    assert rep.data["presentation"]["slides"][1]["title"] == "Second slide"
    for cut in (40, 300, 1500):
        rep = convert_bytes(build_cfb({"PowerPoint Document": st["PowerPoint Document"][:cut], "Current User": st["Current User"]}), "x.ppt", Options())
        render(rep, Options())
        assert not any("Traceback" in str(e) for e in rep.errors)


def test_ppt_encrypted_token_reported():
    st = streams_of(os.path.join(D, "synthetic_edits.ppt"))
    cu = bytearray(st["Current User"])
    struct.pack_into("<I", cu, 12, 0xF3D1C4DF)
    rep = convert_bytes(build_cfb({"PowerPoint Document": st["PowerPoint Document"], "Current User": bytes(cu)}), "x.ppt", Options())
    assert rep.data["presentation"]["encrypted"] is True and any("encrypted" in w for w in rep.warnings)
    assert "slides" not in rep.data["presentation"]


def test_ppt95_text_content_fallback():
    blob = build_cfb({"PowerPoint Document": b"\x03\x00\x00\x00\xff\xff\x00\x00" + b"\0" * 64, "Text_Content": b"Old deck\rSecond line\r"})
    rep = convert_bytes(blob, "old.ppt", Options())
    assert rep.format_id == "ppt" and rep.data["presentation"]["text_content"] == "Old deck\nSecond line\n" and not rep.errors


# ------------------------------------------------------------------ dispatch, generator, cross-check
def test_sniffing_and_cfb_view():
    for name, fid in (("synthetic_pieces.doc", "doc"), ("xlwt_features.xls", "xls"), ("synthetic_edits.ppt", "ppt")):
        data = open(os.path.join(D, name), "rb").read()
        assert pick(data, "blob.bin").id in (fid, "cfb")  # the directory may lie beyond the 64 KB sniff window
        assert convert_bytes(data, "blob.bin", Options()).format_id == fid
        assert convert_bytes(data, "blob.bin", forced="cfb").format_id in (fid, "cfb")
    assert pick(build_cfb({"Other": b"x"}), "y.doc").id in ("doc", "cfb")
    rep = convert_bytes(build_cfb({"Other": b"x"}), "y.doc", Options())
    assert rep.format_id == "cfb" and any("WordDocument" in w for w in rep.warnings)


def test_generator_is_deterministic():
    assert gen.synthetic_doc() == open(os.path.join(D, "synthetic_pieces.doc"), "rb").read()
    assert gen.synthetic_ppt() == open(os.path.join(D, "synthetic_edits.ppt"), "rb").read()


@pytest.mark.skipif(not (os.path.exists(DEVPY) and shutil.which("antiword") and shutil.which("catppt")), reason="dev venv / antiword / catppt missing")
def test_crosscheck_tool_agrees_on_samples():
    out = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_legacy_office.py"), D], capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr[-2000:]
    last = out.stdout.strip().splitlines()[-1]
    assert "mismatch 0" in last, out.stdout[-3000:]


MAIN_STREAMS = ("WordDocument", "1Table", "Workbook", "PowerPoint Document", "Current User")


@pytest.mark.parametrize("name", sorted(f for f in os.listdir(D) if f.endswith((".doc", ".xls", ".ppt"))))
def test_stream_level_fuzz_reaches_the_parsers(name):
    """The container-level fuzz group mostly breaks the CFB itself; this mutates the decoded streams and re-packs them."""
    import fuzz_samples as F
    st = streams_of(os.path.join(D, name))
    bad = []
    for target in [s for s in MAIN_STREAMS if s in st]:
        for seed in range(3):
            for label, m in F.mutations(st[target], seed):
                tree = {}
                for k, v in st.items():
                    parts = k.split("/")
                    d = tree
                    for p_ in parts[:-1]:
                        d = d.setdefault(p_, {})
                    d[parts[-1]] = m if k == target else v
                kind, detail = F.run_one(build_cfb(tree), name, 15.0)
                if kind != "ok":
                    bad.append(f"{name} {target} {label}: {kind} {detail}")
    assert not bad, "\n".join(bad[:15])
