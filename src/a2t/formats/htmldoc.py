"""HTML documents (.html/.htm/.xhtml/.shtml) as readable Markdown (stdlib ``html.parser`` via
:mod:`a2t.htmlmd`): title, language, meta tags, heading outline, links, images (``data:`` URIs decoded
into child reports), tables, forms, iframes, scripts/styles (src + inline contents kept in JSON).

Lossless: the decoded source text is kept in ``data.text`` (exact: re-encoding gives the input bytes);
when decoding was lossy the raw bytes are kept as a blob instead.
"""
from __future__ import annotations

import base64
import binascii
import re
import urllib.parse

from .. import budget
from ..core import Blob, Report
from ..htmlmd import decode_html, html_to_markdown
from ..markdown import esc, table
from ..registry import register

MAX_DATA_URI_CHILDREN = 500
_LEAD = re.compile(r"^(?:\s|<!--.*?-->|<\?xml[^>]*>)*", re.S)


def _head_text(head: bytes) -> str | None:
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return head[:8192].decode("utf-16", "ignore")
        except UnicodeDecodeError:
            return None
    if b"\0" in head[:1024]:
        return None
    return head[:8192].decode("latin-1")


def looks_like_html(head: bytes) -> float:
    t = _head_text(head)
    if t is None:
        return 0.0
    t = t.lstrip("\ufeff\xef\xbb\xbf")
    s = _LEAD.sub("", t, count=1)
    if re.match(r"<!DOCTYPE\s+html", s, re.I) or re.match(r"<html[\s>]", s, re.I):
        return 0.8
    if re.match(r"<(head|body|meta|title)[\s>]", s, re.I):
        return 0.6
    return 0.0


def data_uri(src: str):
    """``data:[<mediatype>][;base64],<data>`` -> (mediatype, bytes) or None."""
    if not src.startswith("data:") or "," not in src:
        return None
    meta, payload = src[5:].split(",", 1)
    mt = meta.split(";")[0] or "text/plain"
    try:
        if ";base64" in meta.lower():
            return mt, base64.b64decode(re.sub(r"\s+", "", payload) + "===", validate=False)
        return mt, urllib.parse.unquote_to_bytes(payload)
    except (binascii.Error, ValueError):
        return None


def html_report_parts(rep: Report, doc: dict, opts, path: str, children_from_data_uris: bool = True) -> None:
    """Shared Markdown sections + data: URI children for a converted HTML document dict."""
    from .containers import convert_child
    n = 0
    for i, im in enumerate(doc.get("images", [])):
        d = data_uri(im.get("src") or "")
        if d and children_from_data_uris:
            if n >= MAX_DATA_URI_CHILDREN:
                budget.note(rep, "data: URI images converted", MAX_DATA_URI_CHILDREN, kept="URI text in data.text")
                break
            n += 1
            ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/svg+xml": ".svg", "image/webp": ".webp"}.get(d[0], ".bin")
            ch = convert_child(d[1], f"{path}!/data-uri-{i}{ext}", opts)
            im["src"] = im["src"][:60] + "…"
            im["data_uri"] = {"mediatype": d[0], "bytes": len(d[1]), "child": len(rep.children), "detected": ch.format_id}
            rep.children.append(ch)
    if doc.get("headings"):
        rep.markdown_sections.append(("Outline", "\n".join(f"{'  ' * (h['level'] - 1)}- H{h['level']}: {esc(h['text'])}" for h in doc["headings"][:2000])))
    if doc.get("links"):
        rep.markdown_sections.append(("Links", table([{"text": l["text"][:120], "href": l["href"][:300]} for l in doc["links"]], opts)))
    if doc.get("images"):
        rep.markdown_sections.append(("Images", table([{k: v for k, v in im.items() if v not in (None, "")} for im in doc["images"]], opts)))
    res = [{"kind": "script", "src": s.get("src"), "type": s.get("type"), "inline_chars": s.get("length")} for s in doc.get("scripts", [])]
    res += [{"kind": "style", "src": s.get("href"), "type": s.get("media"), "inline_chars": s.get("length")} for s in doc.get("styles", [])]
    if res:
        rep.markdown_sections.append(("Scripts & styles", table(res, opts) + "\n\n_(inline contents in JSON `data.document.scripts/styles[].text`; not rendered)_"))
    if doc.get("meta"):
        rep.markdown_sections.append(("Meta", table(doc["meta"], opts)))
    if doc.get("forms"):
        rep.markdown_sections.append(("Forms", table([{"action": f.get("action"), "method": f.get("method"),
                                                       "fields": ", ".join(f"{x['tag']}:{x.get('name') or ''}" for x in f["fields"])} for f in doc["forms"]], opts)))
    if doc.get("iframes"):
        rep.markdown_sections.append(("Frames", table(doc["iframes"], opts)))


def html_summary(doc: dict) -> dict:
    s = {"title": doc.get("title"), "lang": doc.get("lang"), "headings": len(doc.get("headings", [])), "links": len(doc.get("links", [])),
         "images": len(doc.get("images", [])), "tables": len(doc.get("tables", [])), "scripts": len(doc.get("scripts", [])),
         "styles": len(doc.get("styles", [])), "words": len(doc.get("markdown", "").split())}
    return {k: v for k, v in s.items() if v not in (None, "")}


@register
class HtmlConverter:
    id = "html"
    name = "HTML document"
    extensions = (".html", ".htm", ".xhtml", ".shtml", ".xht")
    description = "HTML as readable Markdown: title/meta, heading outline, lists, links, tables, images (data: URIs as children), forms, scripts/styles noted."

    def sniff(self, head, path):
        return looks_like_html(head)

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        text, enc = decode_html(data)
        exact = False
        try:
            exact = text.encode(enc) == data or (enc == "utf-8-sig" and text.encode("utf-8") == data[3:])
        except (UnicodeError, LookupError):
            pass
        doc = html_to_markdown(text)
        if doc.pop("truncated"):
            budget.note(rep, "markdown characters per HTML document", len(doc["markdown"]), kept="source in data.text")
        if doc.get("parse_error"):
            rep.errors.append({"converter": self.id, "error": doc["parse_error"]})
        md = doc.pop("markdown")
        rep.data = {"encoding": enc, "document": doc, "markdown": md}
        if exact:
            rep.data["text"] = text
        else:
            rep.data["raw"] = Blob(data, 0, "source", f"decoded as {enc} with replacements; original bytes")
            rep.warn(f"text is not valid {enc}; undecodable bytes replaced in the Markdown (raw bytes kept)")
        rep.summary = {"encoding": enc, **html_summary({**doc, "markdown": md})}
        rep.markdown_sections.append(("Document", md or "_(no body text)_"))
        html_report_parts(rep, doc, opts, path)
        rep._md_skip_full = True
        return rep
