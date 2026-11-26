import io
import os
import zipfile

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import office as O
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "office")


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def md(rep):
    return dict(rep.markdown_sections)["Document"]


def test_docx_model_and_markdown():
    rep = conv("sample.docx")
    assert rep.format_id == "docx" and not rep.errors and not rep.warnings
    d = rep.data["document"]
    heads = [(p["heading"], p["text"]) for p in O.iter_paras(d["blocks"]) if p.get("heading")]
    assert heads == [(1, "Anything2text Report"), (1, "Introduction"), (2, "Details")]
    lst = [(p["list"]["level"], p["list"]["ordered"], p["text"]) for p in O.iter_paras(d["blocks"]) if p.get("list")]
    assert lst[:3] == [(0, False, "First bullet"), (1, False, "Nested bullet"), (0, False, "Second bullet")] and lst[3][1] is True
    assert d["footnotes"]["1"]["text"] == "A footnote about q0id." and d["endnotes"]["2"]["text"] == "An endnote."
    c = d["comments"][0]
    assert (c["author"], c["text"], c["anchor_text"].startswith("See q0id.com")) == ("Goji", "Check this link", True)
    ch = {x["type"]: x for x in d["tracked_changes"]}
    assert ch["ins"]["author"] == "Артем" and ch["ins"]["text"] == "added words" and ch["del"]["text"] == "removed words"
    assert d["hyperlinks"][0]["url"] == "https://q0id.com/" and d["images"][0]["target"] == "word/media/image1.png"
    assert [h["text"] for h in d["headers_footers"]] == ["Header text", "Page footer"]
    assert rep.data["properties"]["core"]["creator"] == "Q0S0ID" and rep.summary["title"] == "Sample DOCX"
    t = md(rep)
    for frag in ("# Introduction", "**bold**", "*italic*", "<u>under</u>", "H<sub>2</sub>O", "~~gone~~", "[q0id.com](https://q0id.com/)",
                 "- First bullet", "  - Nested bullet", "1. Step one", "2. Step two", "{++added words++}", "{--removed words--}",
                 "| q0lang | .q0l |", "![q0 logo](word/media/image1.png)", "[^fn1]: A footnote", "Inside content control", "footer (footer1.xml): Page footer"):
        assert frag in t, frag
    render(rep, Options())


def test_docx_parts_lossless_and_children():
    rep = conv("sample.docx")
    parts = {p["name"]: p for p in rep.data["parts"]}
    assert parts["word/document.xml"]["role"] == "document" and parts["word/document.xml"]["raw"].data.startswith(b"<?xml")
    assert rep.children[parts["word/media/image1.png"]["child"]].format_id == "png"
    assert "child" in parts["word/customXml/unknown.bin"]  # unknown part -> child, as the ZIP converter does
    assert all("raw" in p or "child" in p for p in rep.data["parts"])


def test_xlsx_cells_formats_formulas():
    rep = conv("sample.xlsx")
    assert rep.format_id == "xlsx" and not rep.errors
    d = rep.data["document"]
    data, secret = d["sheets"]
    assert secret["state"] == "hidden" and secret["cells"][0]["value"] == "hidden data"
    c = {x["ref"]: x for x in data["cells"]}
    assert c["A2"]["value"] == "Apple" and c["A3"]["value"] == "Banana"  # rich text joined, phonetic run skipped
    assert c["B2"]["display"] == "1,234.50" and c["D2"]["display"] == "2026-11-26" and c["D3"]["display"] == "2026-11-26 18:00:00"
    assert c["B4"]["display"] == "12.50%" and c["A4"]["value"] is True and c["C4"]["display"] == "#DIV/0!"
    assert c["B5"]["formula"] == "SUM(B2:B3)" and c["C5"]["formula"] == "SUM(C2:C3)" and c["C5"]["formula_shared_from"] == "B5"
    assert c["C5"]["value"] == 10 and data["hidden_rows"] == ["6"] and data["merged"] == ["A7:D7"]
    assert data["comments"][0] == {"ref": "B2", "author": "Артем", "text": "price in RUB"}
    assert [n["name"] for n in d["defined_names"]] == ["Total", "Local"]
    ch = d["charts"][0]
    assert ch["title"] == "Prices" and ch["types"] == ["barChart"] and ch["series"][0]["val_ref"] == "Data!$B$2:$B$3"
    t = md(rep)
    assert "| 2 | Apple | 1,234.50 | 3 | 2026-11-26 |" in t and "### Sheet: Secret _(hidden)_" in t and "`=SUM(C2:C3)`" in t


def test_number_format_helpers():
    assert O.fmt_kind("yyyy-mm-dd") == "date" and O.fmt_kind("h:mm:ss") == "time" and O.fmt_kind("0.00%") == "percent"
    assert O.fmt_kind('[Red]#,##0.00') == "number" and O.fmt_kind("General") == "general" and O.fmt_kind("[h]:mm:ss") == "time"
    assert O.render_number(1.0, "date", "yyyy-mm-dd", False) == "1900-01-01" and O.render_number(61, "date", "d", False) == "1900-03-01"
    assert O.render_number(0, "date", "d", True) == "1904-01-01" and O.render_number(1.5, "time", "[h]:mm:ss", False) == "36:00:00"
    assert O.shift_formula("A1+$B$1+B$2+\"C3\"", "C1", "D3") == 'B3+$B$1+C$2+"C3"'


def test_pptx_slides_in_order_notes_layouts():
    rep = conv("sample.pptx")
    assert rep.format_id == "pptx" and not rep.errors
    s = rep.data["document"]["slides"]
    assert [x["title"] for x in s] == ["q0idmation", "Components", "Hidden slide"]  # sldIdLst order, not file order
    assert s[2]["hidden"] and s[1]["layout"] == "Title and Content" and s[0]["master"] == "Office Theme"
    assert s[1]["notes"] == "Mention the Discord community."
    kinds = [sh["kind"] for sh in s[1]["shapes"]]
    assert kinds == ["text", "text", "table", "picture"]
    assert rep.children[0].format_id == "png"
    t = md(rep)
    assert "### Slide 2: Components" in t and "  - Rust stroke drawing" in t and "| q0editor | editor |" in t and "> **Notes:**" in t


def test_odf_text_sheet_presentation():
    rep = conv("sample.odt")
    assert rep.format_id == "odt" and not rep.errors
    d = rep.data["document"]
    t = md(rep)
    assert "# ODT Heading" in t and "1. one" in t and "  1. two-a" in t and "Hello  ODF [link](https://q0id.com/)" in t
    assert d["notes"][0]["text"] == "ODF footnote" and d["annotations"][0]["author"] == "Goji" and d["tracked_changes"][0]["author"] == "Артем"
    rep = conv("sample.ods")
    sh = rep.data["document"]["sheets"]
    c = {x["ref"]: x for x in sh[0]["cells"]}
    assert rep.format_id == "ods" and c["B1"]["value"] == "42" and c["C1"]["formula"] == "[.B1]*2" and c["B3"]["value"] == "2026-11-26"
    assert len(sh[0]["cells"]) == 7 and sh[1]["state"] == "hidden"  # the 1M-row blank repeat is not expanded
    rep = conv("sample.odp")
    s = rep.data["document"]["slides"][0]
    assert rep.format_id == "odp" and s["title"] == "ODP Title" and s["notes"] == "ODP notes"


def _zip(parts):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in parts.items():
            z.writestr(n, d)
    return b.getvalue()


def test_plain_zip_named_docx_falls_back_to_zip():
    rep = convert_bytes(_zip({"a.txt": "hi"}), "fake.docx")
    assert rep.format_id == "zip" and any("no Word" in w for w in rep.warnings)


def test_entity_bomb_and_damaged_xml_are_bounded():
    src = open(os.path.join(D, "sample.docx"), "rb").read()
    z = zipfile.ZipFile(io.BytesIO(src))
    parts = {n: z.read(n) for n in z.namelist()}
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
    parts["word/document.xml"] = bomb + parts["word/document.xml"].split(b"?>", 1)[1][:-40]
    rep = convert_bytes(_zip(parts), "bomb.docx")
    assert rep.format_id == "docx" and any("DOCTYPE" in w for w in rep.warnings) and rep.errors
    assert rep.summary["paragraphs"] > 5  # partial tree before the damage kept


def test_budget_on_cells(monkeypatch):
    monkeypatch.setattr(O, "MAX_CELLS", 5)
    rep = conv("sample.xlsx")
    assert rep.summary["cells"] == 5 and rep.stats["budget_exceeded"][0]["what"] == "cells decoded per workbook"
