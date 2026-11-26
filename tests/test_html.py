import os

from conftest import SAMPLES
from a2t.core import Options
from a2t.htmlmd import decode_html, html_to_markdown
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick

D = os.path.join(SAMPLES, "html")


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def doc_md(rep):
    return dict(rep.markdown_sections)["Document"]


def test_page_markdown_and_structure():
    rep = conv("page.html")
    assert rep.format_id == "html" and not rep.errors and not rep.warnings
    d = rep.data["document"]
    assert d["title"] == "q0idmation — toolkit" and d["lang"] == "en"
    assert {"name": "description", "content": "q0idmation toolkit overview"} in d["meta"]
    assert [(h["level"], h["text"]) for h in d["headings"]] == [(1, "q0idmation toolkit"), (2, "Formats"), (2, "Steps")]
    assert d["links"][2] == {"href": "https://github.com/q0s0id/q0idmation", "text": "the repo"}
    assert d["tables"][0]["rows"][2] == ["q0v", ".q0v", "lossless | PNG frames"] and d["tables"][0]["header_rows"] == 1
    assert d["scripts"][0]["src"] == "/app.js" and "beta.6" in d["scripts"][1]["text"]
    assert d["styles"][0]["href"] == "/site.css" and "sans-serif" in d["styles"][1]["text"]
    assert d["forms"][0]["action"] == "/register" and [f["name"] for f in d["forms"][0]["fields"]] == ["user", None]
    assert d["iframes"][0]["src"].startswith("https://q0id.com/player") and d["comments"] == 1
    im = d["images"][0]
    assert im["alt"] == "q0 logo" and im["data_uri"]["detected"] == "png" and rep.children[im["data_uri"]["child"]].format_id == "png"
    md = doc_md(rep)
    for frag in ("# q0idmation toolkit", "A **Rust** animation editor with a *stroke-drawing* system.",
                 "[the repo](https://github.com/q0s0id/q0idmation) & `q0lang`", "| Tool | Extension | Notes |",
                 "| q0v | .q0v | lossless \\| PNG frames |", "1. Install\n2. Draw\n   - strokes\n   - fills\n3. Export",
                 "> Grown by word of mouth.", "```\ngorun!\n  do! draw\ngostop!\n```", "---", "© 2026 Q0S0ID"):
        assert frag in md, frag
    assert "window.q0" not in md and "font-family" not in md
    assert rep.data["text"].encode("utf-8") == open(os.path.join(D, "page.html"), "rb").read()  # lossless
    assert rep.summary["title"] == "q0idmation — toolkit" and rep.summary["tables"] == 1
    render(rep, Options())


def test_legacy_meta_charset_xhtml_and_soup():
    rep = conv("legacy-cp1251.htm")
    assert rep.data["encoding"] == "windows-1251" and rep.data["document"]["title"] == "Привет"
    assert "### Заголовок" in doc_md(rep) and "text" in rep.data
    rep = conv("chapter.xhtml")
    assert rep.format_id == "html" and rep.data["document"]["lang"] is None
    assert "## Chapter 1" in doc_md(rep) and "**q0v**\n: video" in doc_md(rep)
    rep = conv("soup.html")
    md = doc_md(rep)
    assert rep.data["document"]["title"] == "soup" and "No closing head, no body tag." in md
    assert "- one\n- two" in md and "| a | b |" in md


def test_html_helper_edge_cases():
    r = html_to_markdown("<ul><li>one<li>two</ul><ol start=3><li>a<li>b</ol><a href='#x'></a><b> </b>")
    assert r["markdown"] == "- one\n- two\n\n3. a\n4. b"
    r = html_to_markdown("<div>" * 50000 + "deep" + "</div>" * 50000)
    assert r["markdown"] == "deep"
    r = html_to_markdown("<p>" + "x " * 1000 + "</p>", max_chars=100)
    assert r["truncated"] and len(r["markdown"]) <= 100
    r = html_to_markdown("<table><tr><td>outer<table><tr><td>inner</td></tr></table></td><td>2</td></tr><tr><td>3</td><td>4</td></tr></table>")
    assert r["markdown"].splitlines()[2] == "| outer inner | 2 |"
    assert decode_html(b"\xef\xbb\xbf<p>x</p>")[1] == "utf-8-sig"
    assert decode_html(b"<meta charset=bogus-cs><p>\xe9</p>")[1] == "cp1252"


def test_sniffing_and_invalid_bytes():
    assert pick(b"<!-- c --><!DOCTYPE html><p>x", "noext").id == "html"
    assert pick(b"<?xml version='1.0'?><svg xmlns='http://www.w3.org/2000/svg'/>", "a.svg").id == "xml"
    rep = convert_bytes(b"<html><body><p>bad \xff\xfe utf8 \xc3</p></body></html>", "b.html")
    assert rep.format_id == "html"
    assert "raw" in rep.data or "text" in rep.data
