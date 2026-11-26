import io
import os
import subprocess
import zipfile

import pytest

from conftest import ROOT, SAMPLES
from a2t.core import Options
from a2t.formats import epub as E
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick

D = os.path.join(SAMPLES, "epub")
DEVPY = "/workspace/a2t-devvenv/bin/python"


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def book_md(rep):
    return dict(rep.markdown_sections)["Book"]


def test_epub3_metadata_spine_toc_chapters():
    rep = conv("book3.epub")
    assert rep.format_id == "epub" and not rep.errors and not rep.warnings
    b = rep.data["book"]
    md = b["metadata"]
    assert md["title"] == "The q0idmation Handbook" and md["other_titles"] == ["Drawing with strokes"]
    assert md["creators"] == [{"name": "Артем", "role": "aut", "file_as": "Q0S0ID"}] and md["contributors"][0]["role"] == "edt"
    assert md["identifiers"][1] == {"value": "9780000000002", "scheme": "15"} and md["unique_identifier"].startswith("urn:uuid:")
    assert md["description"] == "A short **guide** to q0editor." and md["modified"] == "2026-11-26T04:00:00Z"
    assert md["series"] == "q0 docs" and md["cover_id"] == "cover-img" and md["subjects"] == ["Animation", "Rust"]
    assert [(c["idref"], c["linear"]) for c in b["chapters"]] == [("ch1", True), ("ch2", True), ("notes", False)]
    assert b["chapters"][1]["path"] == "OEBPS/text/ch 2.xhtml"  # %20 in the manifest href
    nav = b["toc"]["nav"]
    assert [e["label"] for e in E.flat_toc(nav["toc"]["entries"])] == ["1. Getting started", "Install", "2. Strokes & fills", "Back matter", "Notes"]
    assert nav["toc"]["entries"][0]["children"][0]["fragment"] == "install" and "href" not in nav["toc"]["entries"][2]
    assert nav["landmarks"]["entries"][0]["label"] == "Start" and len(nav["page-list"]["entries"]) == 2
    assert b["toc"]["ncx"]["doc_title"] == "The q0idmation Handbook" and b["toc"]["ncx"]["nav_map"][0]["play_order"] == "1"
    ch1 = b["chapters"][0]
    assert ch1["title"] == "1. Getting started" and ch1["document"]["images"][0]["path"] == "OEBPS/images/cover.png"
    assert ch1["document"]["links"][0]["path"] == "OEBPS/text/notes.xhtml"
    t = book_md(rep)
    for frag in ("# The q0idmation Handbook", "**By:** Артем (aut)", "## Contents", "  - Install (`OEBPS/text/ch1.xhtml`)",
                 "_Chapter 1 · `OEBPS/text/ch1.xhtml`_", "q0editor is a **Rust** animation editor.", "1. Download beta.6",
                 "| Brush | B |", "> Every stroke is a vector.", "· non-linear_"):
        assert frag in t, frag
    assert t.index("Getting started") < t.index("Strokes & fills") < t.index("Linux port")
    assert rep.summary["chapters"] == 3 and rep.summary["toc_entries"] == 5 and rep.summary["obfuscated_fonts"] == 1
    render(rep, Options())


def test_epub_parts_children_and_font_deobfuscation():
    rep = conv("book3.epub")
    parts = {p["name"]: p for p in rep.data["parts"]}
    assert parts["OEBPS/content.opf"]["role"] == "OPF package document" and parts["OEBPS/text/ch1.xhtml"]["role"] == "chapter"
    assert rep.children[parts["OEBPS/images/cover.png"]["child"]].format_id == "png"
    font = rep.children[parts["OEBPS/fonts/tiny.ttf"]["child"]]
    assert font.format_id == "font" and font.summary["family"] == "Tiny A2T"
    assert parts["OEBPS/fonts/tiny.ttf"]["encryption"]["deobfuscated"] is True
    assert font.source["sha256"] == __import__("hashlib").sha256(open(os.path.join(SAMPLES, "fonts", "tiny.ttf"), "rb").read()).hexdigest()
    rep2 = conv("book2.epub")
    p2 = {p["name"]: p for p in rep2.data["parts"]}
    assert rep2.children[p2["content/tiny.ttf"]["child"]].format_id == "font"  # Adobe algorithm


def test_epub2_ncx_guide_fallback_entities():
    rep = conv("book2.epub")
    assert rep.format_id == "epub" and not rep.errors and not rep.warnings
    b = rep.data["book"]
    assert b["version"] == "2.0" and b["opf_path"] == "content/book.opf"
    assert b["metadata"]["creators"] == [{"name": "Q0S0ID", "role": "aut", "file_as": "Q0S0ID"}]
    assert b["metadata"]["identifiers"][0]["scheme"] == "UUID" and b["metadata"]["series"] == "q0 docs"
    assert b["guide"][0]["path"] == "content/intro.html"
    assert b["toc"]["ncx"]["page_list"][0]["path"] == "content/intro.html"
    assert b["chapters"][1]["fallback_used"] == "content/cmds.html" and "`gorun!`" in b["chapters"][1]["markdown"]
    assert "q0lang runs on a VM—commands end in `!`." in b["chapters"][0]["markdown"]
    assert b["chapters"][0]["title"] == "Введение"


def test_epub_sniff_beats_zip_and_damage_falls_back():
    data = open(os.path.join(D, "book3.epub"), "rb").read()
    assert pick(data, "x.zip").id == "epub" and pick(data, "book.epub").id == "epub"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("readme.txt", "no container")
    rep = convert_bytes(buf.getvalue(), "broken.epub")
    assert rep.format_id == "zip" and any("no OPF" in w for w in rep.warnings)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="a.opf"/></rootfiles></container>')
        z.writestr("a.opf", '<package version="3.0"><metadata/><manifest><item id="c" href="c.xhtml" media-type="application/xhtml+xml"/>'
                            '</manifest><spine><itemref idref="c"/><itemref idref="missing"/></spine>')
        z.writestr("c.xhtml", "<html><body><p>partial &nbsp; ok</p>")
    rep = convert_bytes(buf.getvalue(), "trunc.epub")
    assert rep.format_id == "epub" and rep.errors and rep.errors[0]["converter"] == "epub"
    assert rep.data["book"]["chapters"][0]["markdown"] == "partial ok" and rep.data["book"]["chapters"][1]["error"]
    render(rep, Options())


@pytest.mark.skipif(not os.path.exists(DEVPY), reason="dev venv with EbookLib not present")
def test_crosscheck_against_ebooklib():
    tool = os.path.join(ROOT, "tools", "crosscheck_epub.py")
    for args in ([], ["--generate", "4"]):
        r = subprocess.run([DEVPY, tool, *args], capture_output=True, text=True, timeout=120)
        if "No module named 'ebooklib'" in r.stderr:
            pytest.skip("EbookLib not installed in the dev venv")
        assert r.returncode == 0 and " 0 mismatches" in r.stdout, r.stdout + r.stderr
