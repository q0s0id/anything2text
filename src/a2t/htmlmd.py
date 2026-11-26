"""Shared stdlib HTML -> readable Markdown helper (``html.parser``), used by the HTML, EML/MHT/MBOX,
MSG and EPUB converters.

``html_to_markdown(text)`` returns a dict:
  markdown   readable body text (headings ``#``, lists, links ``[t](u)``, images ``![alt](src)``,
             tables as Markdown tables, ``pre`` as fenced code, blockquotes ``>``, emphasis)
  title, lang, base, meta[], headings[], links[], images[], tables[] (rows of cell text),
  scripts[] / styles[] (src/type + inline length, contents kept), forms[], iframes[], comments,
  stats (tags, elements), truncated (markdown budget hit)
The parser is event-based (no recursion), so arbitrarily deep markup is safe; output is capped by
``max_chars``. Nothing here decides losslessness: callers keep the source bytes.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

MAX_MD_CHARS = 4 << 20
MAX_ITEMS = 20000  # links/images/headings/... kept per document
MAX_SCRIPT_KEEP = 1 << 20

BLOCK = {"p", "div", "section", "article", "header", "footer", "main", "nav", "aside", "address", "figure", "figcaption",
         "form", "fieldset", "details", "summary", "center", "body", "html", "dl", "dt", "dd", "caption", "legend",
         "noscript", "hgroup", "search", "menu", "output", "body"}
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
INLINE_MARK = {"b": "**", "strong": "**", "i": "*", "em": "*", "cite": "*", "dfn": "*", "var": "*", "s": "~~", "strike": "~~",
               "del": "~~", "code": "`", "kbd": "`", "samp": "`", "tt": "`", "mark": "==", "ins": "++"}
SKIP = {"script", "style", "template", "head", "title", "svg", "math", "object", "noembed", "noframes"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr", "keygen"}
_WS = re.compile(r"\s+")
_HEAD_OK = {"title", "meta", "link", "style", "script", "base", "noscript", "template", "head", "object", "param"}


def sniff_charset(data: bytes) -> str | None:
    """BOM, then <meta charset> / http-equiv content-type, then XML declaration (first 4 KiB)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    h = data[:4096]
    m = (re.search(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]+)", h, re.I)
         or re.search(rb"<\?xml[^>]*encoding\s*=\s*[\"']([A-Za-z0-9_.:-]+)", h, re.I))
    return m.group(1).decode("ascii", "replace").lower() if m else None


def decode_html(data: bytes, declared: str | None = None) -> tuple[str, str]:
    """Bytes -> (text, encoding used). ``declared`` (e.g. a MIME charset) wins over the meta sniff."""
    import codecs
    for enc in (declared, sniff_charset(data)):
        if not enc:
            continue
        enc = {"gb2312": "gb18030", "gbk": "gb18030", "ks_c_5601-1987": "cp949", "x-sjis": "shift_jis",
               "iso-8859-8-i": "iso-8859-8", "windows-874": "cp874", "unicode": "utf-16"}.get(enc.lower(), enc)
        try:
            codecs.lookup(enc)
        except LookupError:
            continue
        if enc.lower() in ("utf-16", "utf-16le", "utf-16be") and not data.startswith((b"\xff\xfe", b"\xfe\xff")) and enc.lower() == "utf-16":
            continue
        return data.decode(enc, "replace"), enc
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace"), "cp1252"


def _clean(t: str) -> str:
    return _WS.sub(" ", t)


class _Conv(HTMLParser):
    def __init__(self, max_chars: int):
        super().__init__(convert_charrefs=True)
        self.max_chars = max_chars
        self.blocks: list[str] = []
        self.size = 0
        self.truncated = False
        self.pieces: list[str] = []      # current inline buffer
        self.inline: list[list] = []     # open inline marks: [tag, marker, extra]
        self.prefix_stack: list[str] = []  # blockquote '> ' prefixes
        self.lists: list[list] = []      # [ordered, counter]
        self.item_prefix: str | None = None
        self.skip: list[str] = []
        self.pre = 0
        self.pre_buf: list[str] = []
        self.tables: list[dict] = []     # open tables: rows / current row / current cell pieces
        self.info = {"title": None, "lang": None, "base": None, "meta": [], "headings": [], "links": [], "images": [],
                     "tables": [], "scripts": [], "styles": [], "forms": [], "iframes": [], "comments": 0}
        self.heading: list = []
        self.title_buf: list[str] | None = None
        self.raw_buf: list[str] | None = None
        self.tag_counts: dict = {}
        self.dropped = 0
        self.dl = 0

    # ---------------------------------------------------------------- output
    def _add_block(self, text: str, kind: str = "p") -> None:
        if self.truncated:
            return
        if self.size + len(text) > self.max_chars:
            self.truncated = True
            text = text[: max(0, self.max_chars - self.size)]
        self.blocks.append((text, kind))
        self.size += len(text) + 2

    def _flush(self) -> None:
        if self.tables:
            return
        text = "".join(self.pieces).strip()
        self.pieces = []
        for m in self.inline:
            m[1] = 0
        if not text:
            return
        text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
        quote = "".join(self.prefix_stack)
        kind = "list" if self.lists else "dl" if self.dl else "p"
        if self.item_prefix is not None:
            ind = " " * len(self.item_prefix)
            lines = text.split("\n")
            text = self.item_prefix + lines[0] + "".join("\n" + ind + l for l in lines[1:])
            self.item_prefix = None
        elif self.lists:
            ind = "".join("   " if o[0] else "  " for o in self.lists)
            text = "\n".join(ind + l for l in text.split("\n"))
        if quote:
            text = "\n".join(quote + l for l in text.split("\n"))
        self._add_block(text, kind)

    def _emit(self, s: str) -> None:
        if self.tables:
            t = self.tables[-1]
            if t["cell"] is None:  # text between cells: start an implicit cell
                if s.strip():
                    t["cell"] = []
                else:
                    return
            t["cell"].append(s)
        else:
            self.pieces.append(s)

    def _buf(self) -> list:
        if self.tables and self.tables[-1]["cell"] is not None:
            return self.tables[-1]["cell"]
        return self.pieces

    def _item(self, key: str, val) -> None:
        lst = self.info[key]
        if len(lst) < MAX_ITEMS:
            lst.append(val)
        else:
            self.dropped += 1

    # ---------------------------------------------------------------- events
    def handle_starttag(self, tag, attrs):
        self.tag_counts[tag] = self.tag_counts.get(tag, 0) + 1
        a = {k: (v if v is not None else "") for k, v in attrs}
        if tag == "html" and a.get("lang"):
            self.info["lang"] = a["lang"]
        if tag == "meta":
            self._item("meta", {k: v for k, v in a.items() if k in ("name", "property", "content", "charset", "http-equiv", "itemprop")})
            return
        if tag == "base" and a.get("href"):
            self.info["base"] = a["href"]
        if tag == "link":
            if a.get("rel", "").lower() == "stylesheet":
                self._item("styles", {"href": a.get("href"), "media": a.get("media")})
            return
        while self.skip and self.skip[-1] in ("head", "title") and tag not in _HEAD_OK:
            if self.skip.pop() == "title" and self.title_buf is not None:  # unclosed <title>
                self.info["title"] = _clean("".join(self.title_buf)).strip()
                self.title_buf = None
            # body content without </head> (or <body>)
        if tag == "title" and self.info["title"] is None and not any(t in ("svg", "math") for t in self.skip):
            self.title_buf = []
        if tag in SKIP:
            if tag == "script":
                self._item("scripts", {"src": a.get("src"), "type": a.get("type"), "length": 0})
                self.raw_buf = []
            elif tag == "style":
                self._item("styles", {"inline": True, "length": 0})
                self.raw_buf = []
            if tag not in VOID:
                self.skip.append(tag)
            return
        if self.skip:
            return
        if tag == "iframe" or tag == "frame":
            self._item("iframes", {"src": a.get("src"), "title": a.get("title")})
            return
        if tag in ("input", "select", "textarea", "button"):
            if tag == "input" and a.get("type", "").lower() == "hidden":
                return
            if self.info["forms"]:
                self.info["forms"][-1]["fields"].append({"tag": tag, "type": a.get("type"), "name": a.get("name"), "value": a.get("value")})
            label = a.get("value") or a.get("placeholder") or a.get("name") or tag
            if tag in ("input",):
                self._emit(f" [{label}] ")
            return
        if tag == "form":
            self._item("forms", {"action": a.get("action"), "method": a.get("method"), "fields": []})
        if tag in ("pre", "listing", "xmp", "plaintext"):
            self._flush()
            self.pre += 1
            if self.pre == 1:
                self.pre_buf = []
            return
        if self.pre:
            if tag == "br":
                self.pre_buf.append("\n")
            return
        if tag == "table":
            if self.tables:  # nested table: flatten into the outer cell
                self.tables[-1]["nested"] += 1
                return
            self._flush()
            self.tables.append({"rows": [], "row": None, "cell": None, "nested": 0, "header_rows": 0, "caption": None})
            return
        if self.tables and self.tables[-1]["nested"] == 0:
            t = self.tables[-1]
            if tag == "tr":
                self._end_row(t)
                t["row"] = []
                return
            if tag in ("td", "th"):
                self._end_cell(t)
                if t["row"] is None:
                    t["row"] = []
                t["cell"] = []
                t["th"] = tag == "th"
                try:
                    t["span"] = max(1, min(int(a.get("colspan", "1") or 1), 100))
                except ValueError:
                    t["span"] = 1
                return
        if tag in HEADINGS:
            self._flush()
            self.heading.append((HEADINGS[tag], len(self._buf())))
            return
        if tag == "br":
            self._emit("<br>" if self.tables else "\n")
            return
        if tag == "hr":
            self._flush()
            if not self.tables:
                self._add_block("---")
            return
        if tag in ("ul", "ol", "menu", "dir"):
            self._flush()
            start = 1
            try:
                start = int(a.get("start", "1"))
            except ValueError:
                pass
            self.lists.append([tag == "ol", start])
            return
        if tag == "li":
            self._flush()
            if self.tables:
                self._emit(" • ")
                return
            if not self.lists:
                self.lists.append([False, 1])
            lv = self.lists[-1]
            ind = "".join("   " if o[0] else "  " for o in self.lists[:-1])
            if lv[0]:
                self.item_prefix = f"{ind}{lv[1]}. "
                lv[1] += 1
            else:
                self.item_prefix = f"{ind}- "
            return
        if tag == "blockquote":
            self._flush()
            self.prefix_stack.append("> ")
            return
        if tag == "img":
            src, alt = a.get("src", ""), _clean(a.get("alt", "")).strip()
            self._item("images", {"src": src, "alt": alt, "title": a.get("title"), "width": a.get("width"), "height": a.get("height")})
            shown = src if not src.startswith("data:") else src[:40] + "…"
            self._emit(f"![{alt}]({shown})")
            return
        if tag == "a":
            self.inline.append(["a", len(self._buf()), a.get("href")])
            return
        if tag in INLINE_MARK:
            self.inline.append([tag, len(self._buf()), None])
            return
        if tag == "dl":
            self._flush()
            self.dl += 1
            return
        if tag in ("dt",):
            self._flush()
            self.inline.append(["b", len(self._buf()), None])
            return
        if tag in ("dd",):
            self._flush()
            self._emit(": ")
            return
        if tag in BLOCK or tag in ("tr", "td", "th", "caption"):
            if self.tables:
                self._emit(" ")
            else:
                self._flush()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def _close_inline(self, tag):
        for i in range(len(self.inline) - 1, -1, -1):
            if self.inline[i][0] == tag or (tag == "dt" and self.inline[i][0] == "b"):
                t, marker, extra = self.inline.pop(i)
                buf = self._buf()
                if marker > len(buf):
                    marker = len(buf)
                text = "".join(buf[marker:])
                core = text.strip()
                if t == "a":
                    if extra and core:
                        self._item("links", {"href": extra, "text": core[:500]})
                        rep = f"[{core}]({extra})" if not extra.startswith(("#", "javascript:")) or extra.startswith("#") else core
                    elif extra:
                        self._item("links", {"href": extra, "text": ""})
                        rep = core
                    else:
                        rep = core
                else:
                    mark = INLINE_MARK.get(t, "**")
                    rep = f"{mark}{core}{mark}" if core and "\n" not in core else core
                if core:
                    lead = text[: len(text) - len(text.lstrip())]
                    trail = text[len(text.rstrip()):]
                    buf[marker:] = [lead + rep + trail]
                return

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
                if tag in ("script", "style") and self.raw_buf is not None:
                    body = "".join(self.raw_buf)
                    key = "scripts" if tag == "script" else "styles"
                    if self.info[key]:
                        rec = self.info[key][-1]
                        rec["length"] = len(body)
                        if body.strip():
                            rec["text"] = body[:MAX_SCRIPT_KEEP]
                    self.raw_buf = None
            elif tag in self.skip:
                while self.skip and self.skip.pop() != tag:
                    pass
            if tag == "title" and self.title_buf is not None:
                self.info["title"] = _clean("".join(self.title_buf)).strip()
                self.title_buf = None
            return
        if tag in ("pre", "listing", "xmp", "plaintext"):
            if self.pre:
                self.pre -= 1
                if self.pre == 0:
                    body = "".join(self.pre_buf).strip("\n")
                    if self.tables:
                        self._emit(body.replace("\n", "<br>"))
                    elif body:
                        fence = "````" if "```" in body else "```"
                        q = "".join(self.prefix_stack)
                        txt = f"{fence}\n{body}\n{fence}"
                        self._add_block("\n".join(q + l for l in txt.split("\n")) if q else txt)
            return
        if self.pre:
            return
        if tag == "table":
            if self.tables and self.tables[-1]["nested"]:
                self.tables[-1]["nested"] -= 1
                return
            if self.tables:
                t = self.tables.pop()
                self._end_row(t)
                self._render_table(t)
            return
        if self.tables and self.tables[-1]["nested"] == 0:
            t = self.tables[-1]
            if tag == "tr":
                self._end_row(t)
                return
            if tag in ("td", "th"):
                self._end_cell(t)
                return
        if tag in HEADINGS:
            if self.heading:
                level, marker = self.heading.pop()
                buf = self._buf()
                text = _clean("".join(buf[marker:])).strip()
                if text:
                    self._item("headings", {"level": level, "text": text[:1000]})
                if self.tables:
                    if text:
                        buf[marker:] = [f" **{text}** "]
                else:
                    del buf[marker:]
                    self._flush()
                    if text:
                        self._add_block("#" * level + " " + text)
            return
        if tag == "dl":
            self._flush()
            if self.dl:
                self.dl -= 1
                if not self.dl:
                    self.blocks.append(("", "end"))
            return
        if tag in ("ul", "ol", "menu", "dir"):
            self._flush()
            if self.lists:
                self.lists.pop()
                if not self.lists:
                    self.blocks.append(("", "end"))
            return
        if tag == "li":
            self._flush()
            return
        if tag == "blockquote":
            self._flush()
            if self.prefix_stack:
                self.prefix_stack.pop()
            return
        if tag == "a" or tag in INLINE_MARK or tag == "dt":
            self._close_inline(tag)
            if tag == "dt":
                self._flush()
            return
        if tag in BLOCK:
            if self.tables:
                self._emit(" ")
            else:
                self._flush()

    def handle_data(self, data):
        if self.title_buf is not None:
            self.title_buf.append(data)
        if self.skip:
            if self.raw_buf is not None:
                self.raw_buf.append(data)
            return
        if self.pre:
            self.pre_buf.append(data)
            return
        txt = _clean(data)
        if txt:
            self._emit(txt)

    def handle_comment(self, data):
        self.info["comments"] += 1

    # ---------------------------------------------------------------- tables
    def _end_cell(self, t):
        if t["cell"] is None:
            return
        txt = _clean("".join(t["cell"])).strip()
        txt = re.sub(r"\s*<br>\s*", "<br>", txt)
        if t["row"] is None:
            t["row"] = []
        t["row"].append(txt)
        for _ in range(t.get("span", 1) - 1):
            t["row"].append("")
        if t.get("th") and len(t["rows"]) == t["header_rows"]:
            t["th_row"] = True
        t["cell"] = None
        t["span"] = 1

    def _end_row(self, t):
        self._end_cell(t)
        if t["row"]:
            if t.pop("th_row", False) and len(t["rows"]) == t["header_rows"]:
                t["header_rows"] += 1
            t["rows"].append(t["row"])
        t["row"] = None

    def _render_table(self, t):
        rows = t["rows"]
        if not rows:
            return
        self._item("tables", {"rows": rows, "header_rows": t["header_rows"]})
        ncol = max(len(r) for r in rows)
        if ncol == 1 and len(rows) <= 2:  # layout table holding one block of text
            for r in rows:
                if r[0]:
                    self._add_block(r[0].replace("<br>", "\n"))
            return
        rows = [[c.replace("|", "\\|") for c in r] + [""] * (ncol - len(r)) for r in rows]
        head = rows[0] if t["header_rows"] else [""] * ncol
        body = rows[1:] if t["header_rows"] else rows
        lines = ["| " + " | ".join(head) + " |", "|" + "---|" * ncol] + ["| " + " | ".join(r) + " |" for r in body]
        self._add_block("\n".join(lines))

    def finish(self) -> dict:
        while self.tables:
            t = self.tables.pop()
            self._end_row(t)
            self._render_table(t)
        if self.pre:
            self.pre = 1
            self.handle_endtag("pre")
        while self.inline:
            self._close_inline(self.inline[-1][0])
        self._flush()
        out, prev = [], None
        for text, kind in self.blocks:
            if not text:
                prev = kind
                continue
            if out:
                out.append("\n" if kind == prev and kind in ("list", "dl") else "\n\n")
            out.append(text)
            prev = kind
        md = "".join(out)
        info = self.info
        info["markdown"] = md
        info["truncated"] = self.truncated
        info["stats"] = {"elements": sum(self.tag_counts.values()), "tags": dict(sorted(self.tag_counts.items(), key=lambda x: -x[1])[:60])}
        if self.dropped:
            info["stats"]["items_not_listed"] = self.dropped
        return info


def html_to_markdown(text: str, max_chars: int = MAX_MD_CHARS) -> dict:
    p = _Conv(max_chars)
    try:
        # feed in slices so a pathological unterminated construct cannot make one huge goahead pass
        for i in range(0, len(text), 1 << 16):
            p.feed(text[i:i + (1 << 16)])
            if p.truncated:
                break
        p.close()
    except (AssertionError, ValueError, RecursionError) as e:  # html.parser is tolerant; keep what we have
        p.info.setdefault("parse_error", f"{type(e).__name__}: {e}")
    return p.finish()


def html_bytes_to_markdown(data: bytes, declared: str | None = None, max_chars: int = MAX_MD_CHARS) -> dict:
    text, enc = decode_html(data, declared)
    d = html_to_markdown(text, max_chars)
    d["encoding"] = enc
    return d
