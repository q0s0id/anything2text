import hashlib
import os
import subprocess

import pytest

from conftest import ROOT, SAMPLES
from a2t.core import Options
from a2t.formats import rtf as R
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick

D = os.path.join(SAMPLES, "rtf")
DEVPY = "/workspace/a2t-devvenv/bin/python"


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def test_rtf_text_formatting_unicode_codepages():
    rep = conv("doc.rtf")
    assert rep.format_id == "rtf" and not rep.errors and not rep.warnings
    md = dict(rep.markdown_sections)["Document"]
    for frag in ("# Introduction", "## Table", "Plain text with **bold**, *italic*, <u>underline</u>, ~~gone~~ and H<sub>2</sub>O.",
                 "café", "emoji 😀", "Привет", "nbsp\xa0here", "nb‑hyphen —dash", "| q0v | .q0v \\| lossless |",
                 "- First bullet\n  - Nested bullet\n1. Numbered one", "See [q0id.com](https://q0id.com/) for more[^1].",
                 "[^1]: A footnote about q0lang.", "Last line  \nsecond line.", "![picture 1](picture1.png)"):
        assert frag in md, frag
    assert "this text must not reach the body" not in md
    d = rep.data
    assert d["info"] == {"title": "q0editor notes", "author": "Артем", "company": "q0id.com", "keywords": "rtf, test",
                         "creatim": "2026-11-26T07:30:00", "revtim": "2026-11-26T07:45:10", "version": 3, "nofwords": 42, "doccomm": "made by hand"}
    assert [f["name"] for f in d["fonts"]] == ["Times New Roman", "Arial Cyr", "Symbol", "Courier New"] and d["fonts"][1]["charset"] == 204
    assert d["colors"][0] is None and d["colors"][2]["hex"] == "#0066cc"
    assert [s["name"] for s in d["styles"]][:3] == ["Normal", "heading 1", "heading 2"]
    assert d["headers_footers"] == [{"kind": "header", "text": "Page header text", "offset": d["headers_footers"][0]["offset"]},
                                    {"kind": "footer", "text": "Footer #", "offset": d["headers_footers"][1]["offset"]}]
    tbl = next(b for b in d["blocks"] if b["type"] == "table")
    assert tbl["rows"] == [["Tool", "Ext"], ["q0editor", ".q1s"], ["q0v", ".q0v | lossless"]]
    assert d["links"] == [{"url": "https://q0id.com/", "text": "q0id.com"}]
    assert {i["name"] for i in d["ignored_destinations"]} == {"falt", "generator", "unknowndest", "nonshppict"}
    assert "this text must not reach the body" in next(i["source"] for i in d["ignored_destinations"] if i["name"] == "unknowndest")
    assert d["source"].encode("latin-1") == open(os.path.join(D, "doc.rtf"), "rb").read()  # lossless
    assert rep.summary["headings"] == 2 and rep.summary["tables"] == 1
    render(rep, Options())


def test_rtf_pictures_objects_theme_children():
    rep = conv("doc.rtf")
    pics = rep.data["pictures"]
    assert [p["type"] for p in pics] == ["png", "wmf", "jpeg", "wmf"] and pics[1]["alternate_representation"]
    assert rep.children[pics[0]["child"]].format_id == "png" and pics[0]["width"] == 1 and pics[0]["width_twips"] == 15
    assert rep.children[pics[2]["child"]].data["segments"][0]["marker"] == "SOI"  # \bin picture
    o = rep.data["objects"][0]
    assert o["class"] == "Package" and o["kind"] == "objemb" and o["ole1"]["class_name"] == "Package"
    assert o["ole1"]["package"]["label"] == "hello.txt"
    ch = rep.children[o["child"]]
    assert ch.source["path"].endswith("object1/hello.txt") and ch.source["sha256"] == hashlib.sha256(b"hello from an OLE package\n").hexdigest()
    th = rep.data["embedded_blobs"][0]
    assert th["name"] == "themedata" and rep.children[th["child"]].format_id == "zip"


def test_outlook_html_deencapsulation_and_dbcs():
    rep = conv("outlook-html.rtf")
    assert rep.format_id == "rtf" and not rep.errors and not rep.warnings
    h = rep.data["html_encapsulated"]
    assert h["html"].startswith("<html><head><title>Outlook HTML</title>") and h["document"]["title"] == "Outlook HTML"
    md = dict(rep.markdown_sections)["Document (de-encapsulated HTML)"]
    assert "# Weekly update" in md and "Hello **team**, see [q0id.com](https://q0id.com/) été." in md and "- one\n- two" in md
    rep = conv("sjis.rtf")
    assert rep.data["blocks"][0]["text"] == "日本語のテキスト q0lang" and rep.data["codepage"] == "cp932"


def test_tokenizer_edge_cases_and_damage():
    toks = list(R.RtfDoc(b"{\\rtf1\\b0 x\\'e9\\u-3913?\\bin3 \x00{}\\~\\\n}").tokens())
    kinds = [t[0] for t in toks]
    assert kinds == ["{", "cw", "cw", "text", "hex", "cw", "text", "bin", "cs", "cs", "}"]
    assert toks[7][1] == b"\x00{}"
    assert pick(b"{\\rtf1\\ansi hi}", "x.txt").id == "rtf"
    rep = convert_bytes(b"{\\rtf1\\ansi {\\b unterminated", "t.rtf")
    assert rep.format_id == "rtf" and any("not closed" in w for w in rep.warnings) and rep.data["blocks"][0]["text"] == "unterminated"
    rep = convert_bytes(b"{\\rtf1 " + b"{" * 10000 + b"deep" + b"}" * 10000 + b"}", "d.rtf")
    assert rep.data["blocks"][0]["text"] == "deep" and rep.stats["budget_exceeded"][0]["what"] == "RTF group nesting"
    rep = convert_bytes(b"{\\rtf1\\uc2 a\\u233\\'41\\'42b\\uc0\\u233 c}", "u.rtf")
    assert rep.data["blocks"][0]["text"] == "aébéc"
    render(rep, Options())


@pytest.mark.skipif(not os.path.exists(DEVPY), reason="dev venv not present")
def test_crosscheck_against_striprtf_rtfobj_rtfde():
    tool = os.path.join(ROOT, "tools", "crosscheck_rtf.py")
    for args in ([], ["--generate", "60"]):
        r = subprocess.run([DEVPY, tool, *args], capture_output=True, text=True, timeout=120)
        if "No module named" in r.stderr:
            pytest.skip("striprtf/oletools/RTFDE not installed in the dev venv")
        assert r.returncode == 0 and " 0 mismatches" in r.stdout, r.stdout + r.stderr
