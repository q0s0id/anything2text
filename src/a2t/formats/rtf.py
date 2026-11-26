"""Rich Text Format (stdlib only): own tokenizer (groups, control words/symbols, ``\\'hh``, ``\\uN`` with
``\\ucN`` fallback skipping, ``\\binN``), an interpreter that keeps a per-group state stack, and a document
model: paragraphs (styles -> headings via the stylesheet / ``\\outlinelevel``, list items from
``\\listtext``/``\\pntext``/``\\ls``), bold/italic/underline/strike runs, tables (``\\trowd``/``\\cell``/``\\row``,
nested cells flattened), hyperlinks (``HYPERLINK`` fields), footnotes, headers/footers, font table (charset ->
codepage per font, DBCS aware), colour table, stylesheet, ``\\info`` metadata (incl. creation/revision times),
pictures (``\\pict``: PNG/JPEG/EMF/WMF/DIB/PICT bytes as children), OLE objects (``\\objdata`` OLE1 header +
native data / Package payload as children), theme/datastore blobs as children, and ignorable destinations
(``\\*\\dest``) listed with their offsets. Outlook HTML-in-RTF (``\\fromhtml1``) is de-encapsulated back to
HTML and rendered as Markdown (:mod:`a2t.htmlmd`).

Lossless: the RTF source is plain text and is kept in ``data.source`` (or as a raw blob when it is not
7-bit/latin-1 clean); everything decoded is derived from it.
"""
from __future__ import annotations

import re
import struct

from .. import budget
from ..core import Blob, Report
from ..markdown import esc, table
from ..registry import register

MAX_GROUP_DEPTH = 4000
MAX_BLOCKS = 500_000
MAX_CHILDREN = 2000
MAX_MD_CHARS = 4 << 20
MAX_IGNORED_KEEP = 4096  # characters of an ignorable destination kept verbatim in the listing

_TOK = re.compile(rb"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{0,2})|\\(.)|([{}])|([^\\{}\r\n]+)|([\r\n]+)", re.S)

CHARSET_CP = {0: None, 1: None, 2: "symbol", 3: None, 77: "mac_roman", 78: "shift_jis", 79: "cp949", 80: "gb2312", 81: "big5",
              128: "cp932", 129: "cp949", 130: "cp1361", 134: "cp936", 136: "cp950", 161: "cp1253", 162: "cp1254",
              163: "cp1258", 177: "cp1255", 178: "cp1256", 186: "cp1257", 204: "cp1251", 222: "cp874", 238: "cp1250",
              254: "cp437", 255: "cp437"}
SYMBOLS = {"emdash": "—", "endash": "–", "bullet": "•", "lquote": "‘", "rquote": "’", "ldblquote": "“", "rdblquote": "”",
           "emspace": "\u2003", "enspace": "\u2002", "qmspace": "\u2005", "zwj": "\u200d", "zwnj": "\u200c",
           "ltrmark": "\u200e", "rtlmark": "\u200f", "zwbo": "\u200b", "zwnbo": "\ufeff", "tab": "\t", "line": "\n",
           "lbr": "\n", "chpgn": "#", "sectnum": "#"}
CSYM = {"~": "\xa0", "_": "\u2011", "-": "", ":": "", "|": "", "\\": "\\", "{": "{", "}": "}", "\n": None, "\r": None}
INFO_TEXT = {"title", "subject", "author", "manager", "company", "operator", "category", "keywords", "comment", "doccomm",
             "hlinkbase", "*company"}
INFO_TIME = {"creatim", "revtim", "printim", "buptim"}
INFO_NUM = {"version", "vern", "edmins", "nofpages", "nofwords", "nofchars", "nofcharsws", "id"}
# destinations whose text is not body text (skipped, but may be recorded)
SKIP_DEST = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "objdata", "fldinst", "listtable", "listoverridetable",
             "rsidtbl", "revtbl", "generator", "xmlnstbl", "latentstyles", "themedata", "colorschememapping", "datastore",
             "filetbl", "pgdsctbl", "mmathPr", "defchp", "defpap", "pnseclvl", "bkmkstart", "bkmkend", "objclass", "objname",
             "nonshppict", "pntxta", "pntxtb", "protusertbl", "wgrffmtfilter", "passwordhash", "template", "falt",
             "panose", "fontemb", "fontfile", "keycode", "xe", "tc", "tcn", "atnid", "atnauthor", "annotation", "atrfstart",
             "atrfend", "atntime", "atnicn", "atnref", "atndate", "sp", "sn", "sv", "shpinst", "shptxt", "shprslt", "do",
             "userprops", "docvar", "background", "ftnsep", "ftnsepc", "aftnsep", "aftnsepc", "listpicture", "fchars", "lchars",
             "mmath", "oleclsid", "blipuid", "picprop", "hsv", "factoidname", "htmlbase", "mhtmltag", "pgptbl", "ud", "upr",
             "datafield", "formfield", "ffname", "ffdeftext", "ffformat", "ffhelptext", "ffstattext", "ffentrymcr",
             "ffexitmcr", "ffl", "ebcstart", "ebcend", "styrsid", "listname", "leveltext", "levelnumbers", "lfolevel",
             "gridtbl", "tblind"}
TEXT_DEST = {"footnote", "header", "headerl", "headerr", "headerf", "footer", "footerl", "footerr", "footerf", "fldrslt",
             "listtext", "pntext", "result", "shppict", "field", "object", "nesttableprops", "htmltag"}
PICT_TYPES = {"pngblip": ("png", ".png"), "jpegblip": ("jpeg", ".jpg"), "emfblip": ("emf", ".emf"), "wmetafile": ("wmf", ".wmf"),
              "macpict": ("macpict", ".pct"), "dibitmap": ("dib", ".dib"), "wbitmap": ("bmp", ".bmp"), "pmmetafile": ("os2", ".met"),
              "wbmbitspixel": None}


def _cp_for(charset: int | None, ansicpg: str) -> str:
    cp = CHARSET_CP.get(charset) if charset is not None else None
    return cp or ansicpg


def _decode(b: bytes, cp: str) -> str:
    if cp == "symbol":
        return "".join(chr(0xF000 + x) if x >= 0x20 else chr(x) for x in b)
    try:
        return b.decode(cp, "replace")
    except LookupError:
        return b.decode("cp1252", "replace")


def ole1_object(data: bytes) -> dict:
    """[MS-OLEDS] 2.2 ObjectHeader + EmbeddedObject/LinkedObject; Package payload decoded ([MS-OLEDS] OLE1 package)."""
    out: dict = {}
    p = 0

    def u32():
        nonlocal p
        v = struct.unpack_from("<I", data, p)[0]
        p += 4
        return v

    def lpstr():
        nonlocal p
        n = u32()
        if n > len(data) - p or n > 1 << 16:
            raise ValueError("bad string length")
        s = data[p:p + n].split(b"\0")[0].decode("cp1252", "replace")
        p += n
        return s

    try:
        out["ole_version"] = f"{u32():#010x}"
        fmt = u32()
        out["format_id"] = {1: "linked", 2: "embedded", 5: "presentation"}.get(fmt, fmt)
        out["class_name"] = lpstr()
        out["topic_name"] = lpstr()
        out["item_name"] = lpstr()
        if fmt == 2:
            n = u32()
            out["native_offset"] = p
            out["native_size"] = n
            native = data[p:p + n]
            out["native_truncated"] = len(native) < n
            p += len(native)
            out["_native"] = native
            if out["class_name"].lower() == "package" and native[:2] == b"\x02\x00":
                out["package"] = ole1_package(native)
        out["trailer_offset"] = p
    except (struct.error, ValueError) as e:
        out["error"] = str(e)
    return out


def ole1_package(b: bytes) -> dict:
    out: dict = {}
    try:
        p = 2
        def cstr():
            nonlocal p
            i = b.index(b"\0", p)
            s = b[p:i].decode("cp1252", "replace")
            p = i + 1
            return s
        out["label"] = cstr()
        out["original_path"] = cstr()
        p += 2  # reserved / type (u16 0x0003)
        n = struct.unpack_from("<I", b, p)[0]
        p += 4
        out["temp_path"] = b[p:p + n].split(b"\0")[0].decode("cp1252", "replace")
        p += n
        n = struct.unpack_from("<I", b, p)[0]
        p += 4
        out["_data"] = b[p:p + n]
        out["data_size"] = n
    except (ValueError, struct.error) as e:
        out["error"] = str(e)
    return out


class _St:
    __slots__ = ("dest", "uc", "font", "b", "i", "ul", "strike", "sup", "sub", "hidden", "intbl", "itap", "style", "outline",
                 "list", "ilvl", "htmlrtf")

    def __init__(self):
        self.dest = None
        self.uc = 1
        self.font = None
        self.b = self.i = self.ul = self.strike = self.sup = self.sub = self.hidden = False
        self.intbl = False
        self.itap = 0
        self.style = 0
        self.outline = None
        self.list = False
        self.ilvl = 0
        self.htmlrtf = False

    def copy(self):
        n = _St.__new__(_St)
        for k in _St.__slots__:
            setattr(n, k, getattr(self, k))
        return n

    def fmt(self):
        return (self.b, self.i, self.ul, self.strike, self.sup, self.sub)


SINKS = {"footnote", "header", "headerl", "headerr", "headerf", "footer", "footerl", "footerr", "footerf"}
CAPTURE = {"fonttbl", "stylesheet", "info_text", "listtext", "pntext", "fldinst", "objclass", "objname"}
HEXDEST = {"pict", "objdata", "themedata", "datastore", "colorschememapping"}
BODY_DEST = {None, "fldrslt", "result", "shppict", "field", "object", "nesttableprops", "ud"} | SINKS


class RtfDoc:
    def __init__(self, data: bytes, rep: Report | None = None):
        self.data = data
        self.rep = rep
        self.ansicpg = "cp1252"
        self.deff = None
        self.fonts: dict = {}
        self.colors: list = []
        self.styles: dict = {}
        self.info: dict = {}
        self.blocks: list = []
        self.footnotes: list = []
        self.headers: list = []
        self.links: list = []
        self.fields: list = []
        self.pictures: list = []
        self.objects: list = []
        self.blobs: list = []
        self.ignored: list = []
        self.unknown_words: dict = {}
        self.header_words: dict = {}
        self.word_counts = 0
        self.groups = 0
        self.max_depth = 0
        self.errors: list = []
        self.html: list | None = None
        self.fromtext = False

    def note(self, what, limit, **kw):
        if self.rep is not None:
            budget.note(self.rep, what, limit, **kw)

    # ---------------------------------------------------------------- tokens
    def tokens(self):
        data, n, pos = self.data, len(self.data), 0
        m_ = _TOK.match
        while pos < n:
            m = m_(data, pos)
            if m is None:  # lone backslash at the very end
                return
            start = pos
            pos = m.end()
            if m.group(1) is not None:
                w = m.group(1).decode("ascii")
                prm = int(m.group(2)) if m.group(2) is not None else None
                if w == "bin" and prm and prm > 0:
                    k = min(prm, n - pos)
                    yield ("bin", data[pos:pos + k], prm, start)
                    pos += k
                    continue
                yield ("cw", w, prm, start)
            elif m.group(3) is not None:
                h = m.group(3)
                yield ("hex", int(h, 16) if len(h) == 2 else None, None, start)
            elif m.group(4) is not None:
                yield ("cs", m.group(4).decode("latin-1"), None, start)
            elif m.group(5) is not None:
                yield (m.group(5).decode(), None, None, start)
            elif m.group(6) is not None:
                yield ("text", m.group(6), None, start)
            # group 7: raw CR/LF carry no meaning in RTF

    # ---------------------------------------------------------------- state helpers
    def _cp(self, st):
        f = self.fonts.get(st.font if st.font is not None else self.deff)
        if f and f.get("cpg"):
            return f"cp{f['cpg']}"
        return _cp_for(f.get("charset") if f else None, self.ansicpg)

    def run(self):
        st = _St()
        self.st = st
        stack: list = []
        dests: list = []       # open destinations: [level, name, offset, ignorable, extra]
        self.para: list = []
        self.cell_runs: list = []
        self.cells: list = []
        self.rows: list = []
        self.sinks: list = []  # [name, runs]
        self.fields_open: list = []
        self.cap: dict = {}    # capture buffers by destination name
        self.pending_inline: list = []
        self.cur_font = None
        self.cur_style = None
        self.info_key = None
        pbytes = bytearray()
        pcp = ["cp1252"]
        skip_uc = 0
        star = False
        first_in_group = False
        last_hi = None
        hexbuf = None
        binbuf = b""
        pict = obj = None
        self._pstate = None

        def flush():
            if pbytes:
                b = bytes(pbytes)
                pbytes.clear()
                self._emit(_decode(b, pcp[0]))

        for kind, val, prm, off in self.tokens():
            if skip_uc > 0:
                if kind == "text":
                    if len(val) <= skip_uc:
                        skip_uc -= len(val)
                        continue
                    val = val[skip_uc:]
                    skip_uc = 0
                elif kind in ("{", "}"):
                    skip_uc = 0
                elif not (kind == "cw" and val == "u"):
                    skip_uc -= 1
                    continue
            st = self.st
            if kind == "{":
                flush()
                self.groups += 1
                if len(stack) + 1 > self.max_depth:
                    self.max_depth = len(stack) + 1
                if len(stack) >= MAX_GROUP_DEPTH:
                    if len(stack) == MAX_GROUP_DEPTH:
                        self.note("RTF group nesting", MAX_GROUP_DEPTH, kept="source text")
                    stack.append(None)
                    continue
                stack.append(st)
                self.st = st.copy()
                star = False
                first_in_group = True
                continue
            if kind == "}":
                flush()
                if not stack:
                    self.errors.append({"offset": off, "error": "unbalanced '}'"})
                    continue
                prev = stack.pop()
                if prev is None:
                    continue
                while dests and dests[-1][0] > len(stack):
                    lvl, name, doff, ign, extra = dests.pop()
                    if name in HEXDEST:
                        extra = (hexbuf, binbuf) if name != "objdata" else (hexbuf, binbuf)
                    self._close(name, doff, off + 1, ign, extra, prev, pict, obj)
                    if name == "pict":
                        pict = None
                    elif name == "object":
                        obj = None
                    if name in HEXDEST:
                        hexbuf, binbuf = None, b""
                self.st = prev
                continue
            if kind == "cw":
                self.word_counts += 1
                w = val
                was_first = first_in_group
                first_in_group = False
                if was_first and stack and stack[-1] is not None:
                    ign = star
                    d = self._open_dest(w, star, st)
                    star = False
                    if d:
                        flush()
                        st.dest = d
                        dests.append([len(stack), d, off, ign, None])
                        if d in HEXDEST:
                            hexbuf, binbuf = bytearray(), b""
                        if d == "pict":
                            pict = {"props": {}, "offset": off, "parent": stack[-1].dest}
                        elif d == "object":
                            obj = {"props": {}, "offset": off, "class": None, "data": None}
                        continue
                elif star:
                    star = False
                if st.dest == "pict" and pict is not None:
                    pict["props"][w] = prm if prm is not None else True
                    if w in PICT_TYPES:
                        pict["type"] = w
                    continue
                if st.dest == "object" and obj is not None and w.startswith(("obj", "rsltp", "rslt")):
                    obj["props"][w] = prm if prm is not None else True
                    continue
                if st.dest == "fonttbl":
                    flush()
                    if w == "f":
                        self._end_font()
                        self.cur_font = {"id": prm}
                        self.fonts[prm] = self.cur_font
                    elif self.cur_font is not None:
                        if w == "fcharset":
                            self.cur_font["charset"] = prm
                        elif w == "cpg":
                            self.cur_font["cpg"] = prm
                        elif w in ("froman", "fswiss", "fmodern", "fscript", "fdecor", "ftech", "fbidi", "fnil"):
                            self.cur_font["family"] = w[1:]
                        elif w == "fprq":
                            self.cur_font["pitch"] = prm
                    continue
                if st.dest == "colortbl":
                    if w in ("red", "green", "blue"):
                        self.cap.setdefault("color", {})[w] = prm or 0
                    continue
                if st.dest == "stylesheet":
                    flush()
                    if w in ("s", "cs", "ds", "ts"):
                        self._end_style()
                        self.cur_style = {"id": prm or 0, "kind": {"s": "paragraph", "cs": "character", "ds": "section", "ts": "table"}[w]}
                    elif self.cur_style is not None:
                        if w == "outlinelevel":
                            self.cur_style["outline"] = prm
                        elif w == "sbasedon":
                            self.cur_style["based_on"] = prm
                        elif w == "snext":
                            self.cur_style["next"] = prm
                        elif w in ("b", "i"):
                            self.cur_style[w] = prm != 0
                    continue
                if st.dest == "info":
                    if w in INFO_NUM:
                        self.info[w] = prm
                    continue
                if st.dest == "info_time":
                    if w in ("yr", "mo", "dy", "hr", "min", "sec"):
                        self.info.setdefault(self.info_key, {})[w] = prm
                    continue
                if st.dest in HEXDEST or st.dest == "ignored":
                    continue
                if w == "u" and prm is not None:
                    flush()
                    v = prm + 65536 if prm < 0 else prm
                    if 0xD800 <= v < 0xDC00:
                        last_hi = v
                    elif 0xDC00 <= v < 0xE000 and last_hi is not None:
                        self._emit(chr(0x10000 + ((last_hi - 0xD800) << 10) + (v - 0xDC00)))
                        last_hi = None
                    else:
                        self._emit(chr(v) if not 0xD800 <= v < 0xE000 else "\ufffd")
                    skip_uc = st.uc
                    continue
                last_hi = None
                flush()  # any state change applies after the pending text
                self._control(w, prm, st)
                if w in ("f", "plain"):
                    pcp[0] = self._cp(self.st)
                continue
            if kind == "cs":
                if val == "*":
                    star = True
                    continue
                first_in_group = False
                if val in ("\n", "\r"):
                    flush()
                    self._control("par", None, st)
                    continue
                if st.dest in HEXDEST or st.dest == "ignored" or st.dest in ("colortbl", "info", "info_time"):
                    continue
                r = CSYM.get(val, val if val.isprintable() else "")
                if r:
                    if pbytes:
                        flush()
                    self._emit(r)
                continue
            first_in_group = False
            if kind == "hex":
                if val is None or st.dest in HEXDEST or st.dest == "ignored":
                    if st.dest in HEXDEST and val is not None and hexbuf is not None:
                        hexbuf += b"%02x" % val
                    continue
                if not pbytes:
                    pcp[0] = self._cp(st)
                pbytes.append(val)
                continue
            if kind == "bin":
                if st.dest in HEXDEST:
                    binbuf += val
                continue
            if kind == "text":
                if st.dest in HEXDEST:
                    if hexbuf is not None:
                        hexbuf += val
                    continue
                if st.dest in ("ignored", "info", "info_time"):
                    continue
                if st.dest == "colortbl":
                    if b";" in val:
                        for _ in range(val.count(b";")):
                            self.colors.append(self.cap.pop("color", None))
                    continue
                if not pbytes:
                    pcp[0] = self._cp(st)
                pbytes += val
        flush()
        if [s for s in stack if s is not None]:
            self.errors.append({"offset": len(self.data), "error": f"{len(stack)} group(s) not closed (truncated?)"})
            while dests:
                lvl, name, doff, ign, extra = dests.pop()
                if name in HEXDEST:
                    extra = (hexbuf, binbuf)
                self._close(name, doff, len(self.data), ign, extra, self.st, pict, obj)
                if name in HEXDEST:
                    hexbuf, binbuf = None, b""
        self._end_row(final=True)
        self._finish_para()
        self._flush_table()
        for k, v in list(self.info.items()):
            if isinstance(v, list):
                self.info[k] = "".join(v).strip()
            elif isinstance(v, dict):
                self.info[k] = "%04d-%02d-%02dT%02d:%02d:%02d" % tuple(v.get(x) or 0 for x in ("yr", "mo", "dy", "hr", "min", "sec"))
        self.colors = [c if c is None else {"red": c.get("red", 0), "green": c.get("green", 0), "blue": c.get("blue", 0),
                                            "hex": "#%02x%02x%02x" % (c.get("red", 0) & 255, c.get("green", 0) & 255, c.get("blue", 0) & 255)}
                       for c in self.colors]
        return self

    # ---------------------------------------------------------------- destinations
    def _open_dest(self, w, star, st):
        if w == "rtf" or w == "urtf":
            return None
        if st.dest == "info":
            if w in INFO_TEXT:
                self.info_key = w
                self.info[w] = []
                return "info_text"
            if w in INFO_TIME:
                self.info_key = w
                return "info_time"
        if st.dest in ("fonttbl", "stylesheet") and w not in ("panose", "falt", "fontemb", "fontfile", "keycode", "styrsid", "pnseclvl"):
            return None
        if st.dest == "colortbl":
            return None
        if w in ("fonttbl", "colortbl", "stylesheet", "info", "pict", "objdata", "fldinst", "objclass", "objname",
                 "themedata", "datastore", "colorschememapping") or w in TEXT_DEST:
            if w in ("listtext", "pntext"):
                self.cap["list"] = []
            if w == "fldinst" and self.fields_open:
                self.fields_open[-1]["inst"] = []
            if w == "field":
                self.fields_open.append({"inst": [], "target": None, "start": None})
            if w == "fldrslt" and self.fields_open:
                t = self._target()
                self.fields_open[-1]["target"], self.fields_open[-1]["start"] = t, len(t)
            if w in SINKS:
                self.sinks.append([w, []])
            if w == "htmltag":
                return "htmltag"
            return w
        if w == "ud":
            return "ud"
        if w == "upr":
            return "upr"
        if w in SKIP_DEST or star:
            return "ignored"
        return None

    def _close(self, name, start, end, ign, extra, parent, pict, obj):
        if name == "fonttbl":
            self._end_font()
        elif name == "stylesheet":
            self._end_style()
        elif name in ("listtext", "pntext"):
            self.list_bullet = "".join(self.cap.pop("list", [])).strip()
        elif name in SINKS and self.sinks:
            sd, runs = self.sinks.pop()
            txt = _runs_text(runs).strip()
            if sd == "footnote":
                self.footnotes.append({"n": len(self.footnotes) + 1, "text": txt, "offset": start})
                self._target().append((f"[^{len(self.footnotes)}]", None))
            else:
                self.headers.append({"kind": sd, "text": txt, "offset": start})
        elif name == "field" and self.fields_open:
            self._end_field(self.fields_open.pop())
        elif name == "pict" and pict is not None:
            hexbuf, binbuf = extra or (None, b"")
            data = _unhex(hexbuf) + (binbuf or b"")
            t = pict.get("type")
            rec = {"offset": start, "length": end - start, "type": PICT_TYPES.get(t, (t, ""))[0] if t and PICT_TYPES.get(t) else (t or "unknown"),
                   "bytes": len(data), "props": pict["props"], "_data": data}
            if pict.get("parent") in ("ignored", "nonshppict") or parent.dest in ("ignored",):
                rec["alternate_representation"] = True
            self.pictures.append(rec)
            if not rec.get("alternate_representation"):
                self._target().append((f"![picture {len(self.pictures)}](picture{len(self.pictures)}{_pict_ext(rec)})", None))
        elif name == "objdata" and obj is not None:
            hexbuf, binbuf = extra or (None, b"")
            obj["data"] = _unhex(hexbuf) + (binbuf or b"")
        elif name == "objclass" and obj is not None:
            obj["class"] = "".join(self.cap.pop("objclass", [])).strip() or None
        elif name == "objname" and obj is not None:
            obj["name"] = "".join(self.cap.pop("objname", [])).strip() or None
        elif name == "object" and obj is not None:
            data = obj.get("data") or b""
            rec = {"offset": start, "length": end - start, "class": obj.get("class"), "name": obj.get("name"),
                   "kind": next((k for k in ("objemb", "objlink", "objautlink", "objsub", "objpub", "objicemb", "objhtml", "objocx") if k in obj["props"]), None),
                   "props": obj["props"], "bytes": len(data), "_data": data}
            if data:
                rec["ole1"] = ole1_object(data)
            self.objects.append(rec)
            self._target().append((f"[object {len(self.objects)}: {rec['class'] or 'OLE'}]", None))
        elif name in ("themedata", "datastore", "colorschememapping"):
            hexbuf, binbuf = extra or (None, b"")
            self.blobs.append({"name": name, "offset": start, "length": end - start, "_data": _unhex(hexbuf) + (binbuf or b"")})
        elif name == "ignored" and len(self.ignored) < 5000:
            src = self.data[start:end]
            m = re.match(rb"\\\*?\\?([a-zA-Z]+)", src.lstrip(b"\\*")) or re.match(rb"\\([a-zA-Z]+)", src)
            rec = {"name": m.group(1).decode() if m else "?", "offset": start, "length": end - start, "ignorable": ign}
            rec["source"] = src[:MAX_IGNORED_KEEP].decode("latin-1")
            if len(src) > MAX_IGNORED_KEEP:
                rec["source_truncated"] = True
            self.ignored.append(rec)

    def _end_font(self):
        if self.cur_font is not None:
            name = "".join(self.cap.pop("font", [])).strip()
            self.cur_font["name"] = name.split(";")[0].strip()
            self.cur_font = None
        else:
            self.cap.pop("font", None)

    def _end_style(self):
        if self.cur_style is not None:
            name = "".join(self.cap.pop("style", [])).split(";")[0].strip()
            self.cur_style["name"] = name
            key = self.cur_style["id"] if self.cur_style["kind"] == "paragraph" else f"{self.cur_style['kind']}{self.cur_style['id']}"
            self.styles[key] = self.cur_style
            self.cur_style = None
        else:
            self.cap.pop("style", None)

    def _end_field(self, fld):
        inst = " ".join("".join(fld["inst"]).split())
        rec = {"instruction": inst}
        tgt, s = fld.get("target"), fld.get("start")
        text = _runs_text(tgt[s:]).strip() if tgt is not None else ""
        rec["result"] = text
        m = re.match(r'HYPERLINK\s+(?:\\l\s+)?"([^"]*)"', inst) or re.match(r"HYPERLINK\s+(\S+)", inst)
        if m:
            rec["url"] = m.group(1)
            self.links.append({"url": m.group(1), "text": text})
            if text and tgt is not None:
                tgt[s:] = [(f"[{text}]({m.group(1)})", None)]
        if len(self.fields) < 20000:
            self.fields.append(rec)

    # ---------------------------------------------------------------- text
    def _target(self):
        if self.sinks:
            return self.sinks[-1][1]
        st = self.st
        if st.intbl or st.itap > 0:
            return self.cell_runs
        return self.para

    def _emit(self, t: str):
        st = self.st
        d = st.dest
        if self.html is not None and not st.htmlrtf and d in BODY_DEST | {"htmltag"}:
            self.html.append(t)
        if d == "htmltag" or st.htmlrtf:
            return
        if d == "fonttbl":
            self.cap.setdefault("font", []).append(t)
            return
        if d == "stylesheet":
            self.cap.setdefault("style", []).append(t)
            return
        if d == "info_text":
            if isinstance(self.info.get(self.info_key), list):
                self.info[self.info_key].append(t)
            return
        if d in ("listtext", "pntext"):
            self.cap.setdefault("list", []).append(t)
            return
        if d == "fldinst":
            if self.fields_open:
                self.fields_open[-1]["inst"].append(t)
            return
        if d in ("objclass", "objname"):
            self.cap.setdefault(d, []).append(t)
            return
        if d not in BODY_DEST or st.hidden:
            return
        self._target().append((t, st.fmt()))

    def _control(self, w, prm, st):
        if w in ("par", "sect", "page"):
            if self.sinks:
                self.sinks[-1][1].append(("\n", None))
                return
            if self.html is not None and not st.htmlrtf and st.dest in BODY_DEST:
                self.html.append("\r\n")
            if st.intbl or st.itap > 0:
                self.cell_runs.append(("\n", None))
                return
            self._finish_para()
            return
        if w in SYMBOLS:
            if self.html is not None and w == "line":
                pass
            self._emit(SYMBOLS[w])
            return
        if w == "uc":
            st.uc = max(0, min(prm if prm is not None else 1, 16))
        elif w == "f":
            st.font = prm
        elif w == "ansicpg" and prm:
            self.ansicpg = "utf-8" if prm == 65001 else f"cp{prm}"
        elif w in ("ansi", "mac", "pc", "pca"):
            self.header_words["charset"] = w
            self.ansicpg = {"ansi": self.ansicpg, "mac": "mac_roman", "pc": "cp437", "pca": "cp850"}[w]
        elif w == "deff":
            self.deff = prm
        elif w == "b":
            st.b = prm != 0
        elif w == "i":
            st.i = prm != 0
        elif w in ("ul", "uld", "uldb", "ulw", "uldash", "ulwave", "ulth"):
            st.ul = prm != 0
        elif w == "ulnone":
            st.ul = False
        elif w in ("strike", "striked"):
            st.strike = prm != 0
        elif w == "super":
            st.sup = prm != 0
        elif w == "sub":
            st.sub = prm != 0
        elif w == "nosupersub":
            st.sup = st.sub = False
        elif w == "v":
            st.hidden = prm != 0
        elif w == "plain":
            st.b = st.i = st.ul = st.strike = st.sup = st.sub = st.hidden = False
            st.font = None
        elif w == "pard":
            st.intbl = False
            st.itap = 0
            st.style = 0
            st.outline = None
            st.list = False
            st.ilvl = 0
        elif w == "intbl":
            st.intbl = True
        elif w == "itap":
            st.itap = prm or 0
        elif w == "s":
            st.style = prm or 0
        elif w == "outlinelevel":
            st.outline = prm
        elif w in ("ls", "pnlvlblt", "pnlvlbody"):
            st.list = True
        elif w in ("ilvl",):
            st.ilvl = prm or 0
        elif w in ("cell", "nestcell"):
            self.cells.append(_runs_text(self.cell_runs).strip())
            self.cell_runs = []
        elif w == "nestrow":
            pass  # nested rows stay inside the enclosing cell text
        elif w == "row":
            self._end_row()
        elif w == "fromhtml":
            self.html = []
        elif w == "fromtext":
            self.fromtext = True
        elif w == "htmlrtf":
            st.htmlrtf = prm != 0
        elif w in ("deftab", "paperw", "paperh", "margl", "margr", "margt", "margb", "viewkind", "deflang", "deflangfe",
                   "stshfdbch", "stshfloch", "stshfhich", "stshfbi", "themelang", "themelangfe", "themelangcs", "adeflang", "adeff",
                   "rtf", "urtf", "uc1"):
            self.header_words[w] = prm
        elif w not in ("trowd", "cellx", "clvertalt", "clbrdrt", "clbrdrl", "clbrdrb", "clbrdrr", "brdrs", "brdrw", "trgaph",
                       "trleft", "ql", "qr", "qc", "qj", "fs", "cf", "cb", "lang", "langfe", "langnp", "langfenp", "sa", "sb", "li",
                       "ri", "fi", "sl", "slmult", "widctlpar", "nowidctlpar", "hich", "loch", "dbch", "af", "afs", "rtlch", "ltrch",
                       "insrsid", "charrsid", "rsid", "pararsid", "sectd", "aspalpha", "aspnum", "faauto", "adjustright", "wrapdefault",
                       "rin", "lin", "itap0", "noproof", "kerning", "expnd", "expndtw", "highlight", "chcbpat", "lastrow", "irow", "irowband",
                       "ts", "tblind", "tblindtype", "trftsWidth", "clftsWidth", "clwWidth", "trautofit", "trpaddl", "trpaddr",
                       "trpaddfl", "trpaddfr", "tx", "jclisttab", "nowrap", "keepn", "keep", "pagebb"):
            if w in self.unknown_words or len(self.unknown_words) < 5000:
                self.unknown_words[w] = self.unknown_words.get(w, 0) + 1

    def _end_row(self, final=False):
        if _runs_text(self.cell_runs).strip():
            self.cells.append(_runs_text(self.cell_runs).strip())
        self.cell_runs = []
        if self.cells:
            self.rows.append(self.cells)
        elif not final:
            pass
        self.cells = []

    def _finish_para(self):
        runs = self.para
        if self.pending_inline:
            runs.extend(self.pending_inline)
            self.pending_inline = []
        bullet = getattr(self, "list_bullet", None)
        self.list_bullet = None
        st = self.st
        plain = _runs_text(runs).strip()
        if not plain:
            self.para = []
            return
        self._flush_table()
        md = _runs_md(runs).strip()
        self.para = []
        if len(self.blocks) >= MAX_BLOCKS:
            if len(self.blocks) == MAX_BLOCKS:
                self.note("RTF paragraphs", MAX_BLOCKS, kept="source text")
                self.blocks.append({"type": "note", "text": "(paragraph budget reached)"})
            return
        b = {"type": "paragraph", "text": plain}
        if md != plain:
            b["markdown"] = md
        if st.style:
            b["style"] = st.style
        level = None
        sty = self.styles.get(st.style)
        if st.outline is not None and 0 <= st.outline < 9:
            level = st.outline + 1
        elif sty:
            m = re.match(r"(?i)^(heading|заголовок|titre|überschrift|titolo|título)\s*(\d)$", sty.get("name", ""))
            if m:
                level = int(m.group(2))
            elif sty.get("outline") is not None and 0 <= sty["outline"] < 9:
                level = sty["outline"] + 1
            elif sty.get("name", "").lower() == "title":
                level = 1
        if level:
            b["heading"] = min(level, 6)
        if bullet is not None or st.list:
            bl = (bullet or "").replace("\t", "").strip()
            b["list"] = {"level": st.ilvl, "bullet": bl, "ordered": bool(re.match(r"^\(?[0-9a-zA-Z]{1,4}[.)]$", bl))}
        self.blocks.append(b)

    def _flush_table(self):
        if self.rows:
            self.blocks.append({"type": "table", "rows": self.rows})
            self.rows = []


def _unhex(h) -> bytes:
    if not h:
        return b""
    hx = re.sub(rb"[^0-9a-fA-F]", b"", bytes(h))
    if len(hx) % 2:
        hx = hx[:-1]
    return bytes.fromhex(hx.decode("ascii"))


def _runs_text(runs) -> str:
    return "".join(t for t, _ in runs)


def _runs_md(runs) -> str:
    out, cur = [], None
    marks = (("**", 0), ("*", 1), ("<u>", 2), ("~~", 3), ("<sup>", 4), ("<sub>", 5))
    closes = {"**": "**", "*": "*", "<u>": "</u>", "~~": "~~", "<sup>": "</sup>", "<sub>": "</sub>"}
    open_: list = []
    for t, fmt in runs:
        if fmt is None:
            fmt = cur or (False,) * 6
        if fmt != cur:
            if t.strip() or not open_:
                for m in reversed(open_):
                    out.append(closes[m])
                open_ = [m for m, i in marks if fmt[i]] if t.strip() else []
                out.extend(open_)
                cur = fmt
        out.append(t)
    for m in reversed(open_):
        out.append(closes[m])
    return "".join(out)


def doc_markdown(doc: RtfDoc) -> str:
    lines = []
    for b in doc.blocks:
        if b["type"] == "table":
            rows = b["rows"]
            if not rows:
                continue
            n = max(len(r) for r in rows) or 1
            rr = [[c.replace("|", "\\|").replace("\n", "<br>") for c in r] + [""] * (n - len(r)) for r in rows]
            lines.append("\n".join(["| " + " | ".join(rr[0]) + " |", "|" + "---|" * n] + ["| " + " | ".join(r) + " |" for r in rr[1:]]))
            continue
        t = b.get("markdown", b["text"])
        if b.get("heading"):
            lines.append("#" * b["heading"] + " " + b["text"])
        elif b.get("list"):
            lines.append("  " * min(b["list"].get("level", 0), 8) + ("1. " if b["list"]["ordered"] else "- ") + t)
        else:
            lines.append(t.replace("\n", "  \n"))
    out = []
    for i, l in enumerate(lines):
        if out:
            both_list = doc.blocks[i - 1].get("list") and doc.blocks[i].get("list") if i < len(doc.blocks) else False
            out.append("\n" if both_list else "\n\n")
        out.append(l)
    md = "".join(out)
    if doc.footnotes:
        md += "\n\n" + "\n".join(f"[^{f['n']}]: {f['text']}" for f in doc.footnotes)
    return md


@register
class RtfConverter:
    id = "rtf"
    name = "Rich Text Format (RTF)"
    extensions = (".rtf", ".rtx")
    description = ("RTF: text with unicode/codepages, paragraphs, headings, lists, tables, links, footnotes, headers/footers, "
                   "font/colour tables, stylesheet, info metadata, pictures and OLE objects as children, ignorable destinations listed; "
                   "Outlook HTML-in-RTF de-encapsulated.")

    def sniff(self, head, path):
        h = head.lstrip(b"\xef\xbb\xbf \r\n\t")
        if h.startswith(b"{\\rtf"):
            return 0.9
        if h.startswith(b"{\\urtf"):
            return 0.8
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        return convert_rtf(data, path, opts, rep)


def convert_rtf(data, path, opts, rep: Report) -> Report:
    from .containers import convert_child
    doc = RtfDoc(data, rep)
    doc.run()
    for e in doc.errors:
        rep.warn(f"@{e['offset']}: {e['error']}")
    children_n = 0

    def child(b: bytes, name: str):
        nonlocal children_n
        if children_n >= MAX_CHILDREN:
            budget.note(rep, "RTF embedded pictures/objects converted", MAX_CHILDREN, kept="source hex")
            return None
        children_n += 1
        ch = convert_child(b, f"{path}!/{name}", opts)
        rep.children.append(ch)
        return len(rep.children) - 1, ch.format_id

    for i, p in enumerate(doc.pictures):
        b = p.pop("_data")
        if b:
            r = child(b, f"picture{i + 1}{_pict_ext(p)}")
            if r:
                p["child"], p["detected"] = r
        for k, n in (("picw", "width"), ("pich", "height"), ("picwgoal", "width_twips"), ("pichgoal", "height_twips")):
            if k in p["props"]:
                p[n] = p["props"][k]
    for i, o in enumerate(doc.objects):
        b = o.pop("_data")
        ole = o.get("ole1") or {}
        native = ole.pop("_native", None)
        pkg = ole.get("package") or {}
        payload = pkg.pop("_data", None) if pkg else None
        if payload:
            nm = re.sub(r"[\\/:]", "_", (pkg.get("label") or "package.bin"))[-120:]
            r = child(payload, f"object{i + 1}/{nm}")
            if r:
                o["child"], o["detected"] = r
        elif native:
            r = child(native, f"object{i + 1}-{(ole.get('class_name') or 'native').replace('/', '_')}.bin")
            if r:
                o["child"], o["detected"] = r
        elif b:
            r = child(b, f"object{i + 1}.bin")
            if r:
                o["child"], o["detected"] = r
    for bl in doc.blobs:
        b = bl.pop("_data")
        if b:
            r = child(b, f"{bl['name']}.bin")
            if r:
                bl["child"], bl["detected"] = r
            bl["bytes"] = len(b)
    md = doc_markdown(doc)
    html_md = None
    if doc.html is not None:
        from ..htmlmd import html_to_markdown
        h = "".join(doc.html)
        hd = html_to_markdown(h)
        html_md = hd.pop("markdown")
        hd.pop("truncated", None)
        rep.data_html = {"html": h, "document": hd}
    if len(md) > MAX_MD_CHARS:
        budget.note(rep, "markdown characters per RTF document", MAX_MD_CHARS, kept="model in JSON")
        md = md[:MAX_MD_CHARS] + "\n\n_(truncated)_"
    exact = False
    try:
        exact = data.decode("latin-1").encode("latin-1") == data and not re.search(rb"[\x00-\x08\x0e-\x1f]", data[:1 << 20])
    except UnicodeError:
        pass
    words = sorted(doc.unknown_words.items(), key=lambda x: -x[1])
    rep.data = {"header": {k: v for k, v in doc.header_words.items()}, "codepage": doc.ansicpg, "info": doc.info,
                "fonts": list(doc.fonts.values()), "colors": doc.colors, "styles": [v for v in doc.styles.values()],
                "blocks": doc.blocks, "footnotes": doc.footnotes, "headers_footers": doc.headers, "links": doc.links,
                "fields": getattr(doc, "fields", []), "pictures": doc.pictures, "objects": doc.objects, "embedded_blobs": doc.blobs,
                "ignored_destinations": doc.ignored, "other_control_words": dict(words[:500]), "markdown": md}
    if doc.html is not None:
        rep.data["html_encapsulated"] = {"html": rep.data_html["html"], "document": rep.data_html["document"], "markdown": html_md}
        del rep.data_html
    if doc.fromtext:
        rep.data["text_encapsulated"] = True
    if exact:
        rep.data["source"] = data.decode("latin-1")
    else:
        rep.data["raw"] = Blob(data, 0, "RTF source")
    paras = [b for b in doc.blocks if b["type"] == "paragraph"]
    rep.summary = {k: v for k, v in {
        "title": doc.info.get("title"), "author": doc.info.get("author"), "created": doc.info.get("creatim"),
        "codepage": doc.ansicpg, "paragraphs": len(paras), "headings": sum(1 for b in paras if b.get("heading")),
        "tables": sum(1 for b in doc.blocks if b["type"] == "table"), "words": sum(len(b["text"].split()) for b in paras),
        "fonts": len(doc.fonts), "pictures": len(doc.pictures), "objects": len(doc.objects), "footnotes": len(doc.footnotes),
        "links": len(doc.links), "html_encapsulated": doc.html is not None or None,
        "ignored_destinations": len(doc.ignored), "groups": doc.groups, "max_depth": doc.max_depth}.items() if v not in (None, "")}
    rep.stats["control_words"] = doc.word_counts
    if html_md is not None:
        rep.markdown_sections.append(("Document (de-encapsulated HTML)", html_md or "_(empty)_"))
        rep.markdown_sections.append(("RTF text layer", "_(plain RTF rendering of the same message in JSON `data.markdown`)_"))
    else:
        rep.markdown_sections.append(("Document", md or "_(no text)_"))
    if doc.headers:
        rep.markdown_sections.append(("Headers & footers", "\n".join(f"- {h['kind']}: {esc(h['text'])}" for h in doc.headers)))
    if doc.info:
        rep.markdown_sections.append(("Info", table([{"field": k, "value": v} for k, v in doc.info.items()], opts)))
    if doc.fonts:
        rep.markdown_sections.append(("Fonts", table(list(doc.fonts.values()), opts)))
    if doc.styles:
        rep.markdown_sections.append(("Styles", table(list(doc.styles.values()), opts)))
    if doc.pictures or doc.objects:
        rows = [{"kind": "picture", "type": p.get("type"), "bytes": p["bytes"], "offset": p["offset"], "child": p.get("child"), "detected": p.get("detected")} for p in doc.pictures]
        rows += [{"kind": "object", "type": o.get("class"), "bytes": o["bytes"], "offset": o["offset"], "child": o.get("child"), "detected": o.get("detected")} for o in doc.objects]
        rep.markdown_sections.append(("Embedded pictures & objects", table(rows, opts)))
    if doc.ignored:
        rep.markdown_sections.append(("Ignored destinations", table([{"name": i["name"], "offset": i["offset"], "length": i["length"], "ignorable": i["ignorable"]} for i in doc.ignored], opts)))
    rep._md_skip_full = True
    return rep


def _pict_ext(p):
    return {"png": ".png", "jpeg": ".jpg", "emf": ".emf", "wmf": ".wmf", "macpict": ".pct", "dib": ".dib", "bmp": ".bmp"}.get(p.get("type"), ".bin")

