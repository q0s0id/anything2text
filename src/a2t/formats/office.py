"""Office documents (stdlib only): Word DOCX, Excel XLSX, PowerPoint PPTX (OOXML, transitional + strict)
and OpenDocument ODT/ODS/ODP, decoded into one shared model.

* DOCX: paragraphs with style / heading level / list level+kind, runs with bold/italic/underline/strike/
  super/subscript, hyperlinks, tables (spans, vertical merges), headers/footers, footnotes/endnotes,
  comments (anchored to paragraphs), tracked changes (insertions/deletions with author/date), images
  (media parts become child reports), core/app properties. Markdown reads like the document
  (CriticMarkup ``{++ins++}`` / ``{--del--}`` for tracked changes, ``[^n]`` for notes).
* XLSX: sheets (state hidden/veryHidden), cells (shared/inline strings, booleans, errors, number formats with
  date/time/percent rendering, 1900/1904 date systems, formulas incl. shared/array + cached values), merged
  cells, defined names, comments, charts summary (type, title, series refs). Markdown table per sheet.
* PPTX: slides in presentation order (hidden flag), layout + master names, title, text frames (levels,
  bullets), tables, pictures/media (children), charts, speaker notes.
* ODF: text (headings/paragraphs/lists/tables/notes/annotations/changes), spreadsheets (repeat-aware cells,
  value types, formulas, spans), presentations (pages, frames, notes), meta.xml.

Lossless: every zip part is still listed; parts that were semantically decoded keep their decompressed bytes
as a raw blob, every other part (media, embeddings, unknown XML) is a converted child report exactly as the
ZIP converter would make it. Budgets cap paragraphs/cells/slides/markdown; hits are recorded, never silent.
"""
from __future__ import annotations

import datetime as _dt
import math
import posixpath
import re
import xml.etree.ElementTree as ET
from fractions import Fraction

from .. import budget
from ..core import Blob, Report
from ..markdown import esc, table
from ..registry import register

MAX_PART_XML = 64 << 20  # bigger XML parts are not parsed (kept as child/raw)
MAX_PARAGRAPHS = 200_000
MAX_CELLS = 1_000_000
MAX_SLIDES = 10_000
MAX_MD_CHARS = 4 << 20
MAX_MD_SHEET_ROWS = 500
MAX_MD_SHEET_COLS = 40
MAX_ODF_REPEAT = 10_000  # number-rows/columns-repeated expanded at most this far (rest summarised)
MAX_DEPTH = budget.MAX_TREE_DEPTH

OOXML_EXT = (".docx", ".docm", ".dotx", ".dotm", ".xlsx", ".xlsm", ".xltx", ".xltm", ".xlsb", ".pptx", ".pptm", ".potx", ".ppsx", ".ppsm")
ODF_EXT = (".odt", ".ott", ".ods", ".ots", ".odp", ".otp", ".fodt")


# ------------------------------------------------------------------ xml helpers

_DOCTYPE = re.compile(rb"<!DOCTYPE[^\[>]*(\[.*?\])?\s*>", re.S)


class _Partial:
    def __init__(self):
        self.root, self.stack, self.last, self.n = None, [], None, 0

    def start(self, tag, attrib):
        el = ET.Element(tag, attrib)
        self.n += 1
        if self.stack:
            self.stack[-1].append(el)
        elif self.root is None:
            self.root = el
        self.stack.append(el)
        self.last = None
        return el

    def end(self, tag):
        self.last = self.stack.pop() if self.stack else None
        return self.last

    def data(self, d):
        if self.last is not None:
            self.last.tail = (self.last.tail or "") + d
        elif self.stack:
            self.stack[-1].text = (self.stack[-1].text or "") + d

    def close(self):
        return self.root


def parse_xml(raw: bytes, rep: Report, what: str) -> ET.Element | None:
    """Parse one part; DOCTYPEs (entity bombs, external entities) are dropped first, a damaged part yields the
    partial tree before the error (recorded on the report)."""
    if not raw:
        return None
    if b"<!DOCTYPE" in raw[:4096] or b"<!ENTITY" in raw[:65536]:
        raw = _DOCTYPE.sub(b"", raw, count=1)
        rep.warn(f"{what}: DOCTYPE/entity declarations ignored")
    tgt = _Partial()
    p = ET.XMLParser(target=tgt)
    try:
        p.feed(raw)
        p.close()
    except ET.ParseError as e:
        msg = f"{what}: not well-formed ({e}); " + ("partial tree kept" if tgt.root is not None else "nothing recovered")
        rep.errors.append({"converter": "office", "error": msg})
        rep.warn(msg)
    except Exception as e:  # noqa: BLE001
        rep.errors.append({"converter": "office", "error": f"{what}: {type(e).__name__}: {e}"})
    return tgt.root


def ln(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def at(el, name, default=None):
    """Attribute by local name (any namespace)."""
    if el is None:
        return default
    v = el.attrib.get(name)
    if v is not None:
        return v
    for k, v in el.attrib.items():
        if k.endswith("}" + name):
            return v
    return default


def rid(el, name="id"):
    """Relationship-id attribute (r:id / r:embed): the namespaced one wins over a plain attribute of the same name."""
    if el is None:
        return None
    for k, v in el.attrib.items():
        if k.endswith("}" + name):
            return v
    return el.attrib.get(name)


def first(*els):
    """First element that is not None (Elements without children are falsy, so `a or b` is wrong)."""
    return next((e for e in els if e is not None), None)


def kids(el, name=None):
    if el is None:
        return []
    return [c for c in el if name is None or ln(c.tag) == name]


def kid(el, name):
    if el is None:
        return None
    for c in el:
        if ln(c.tag) == name:
            return c
    return None


def find_all(el, name, depth=0):
    if el is None or depth > MAX_DEPTH * 4:
        return
    for c in el:
        if ln(c.tag) == name:
            yield c
        yield from find_all(c, name, depth + 1)


def all_text(el, tname="t") -> str:
    return "".join(x.text or "" for x in find_all(el, tname)) if el is not None else ""


def onoff(el, default=True):
    """w:b / w:i style toggles: present = on unless val is false/0/off/none."""
    if el is None:
        return False
    v = at(el, "val")
    if v is None:
        return default
    return v.lower() not in ("0", "false", "off", "none")


def simple_props(root) -> dict:
    out = {}
    for c in kids(root):
        if len(c) == 0 and (c.text or "").strip():
            k = ln(c.tag)
            out[k if k not in out else f"{k}_{len(out)}"] = c.text.strip()
    return out


# ------------------------------------------------------------------ package

class Package:
    def __init__(self, data: bytes, path: str, rep: Report):
        from ..zipread import ZipArchive
        self.z = ZipArchive(data)
        self.rep = rep
        self.path = path
        for w in self.z.warnings:
            rep.warn(w)
        self.entries = {}
        for e in self.z.entries:
            if not e.is_dir:
                self.entries.setdefault(e.name.lstrip("/"), e)
        self.cache: dict = {}
        self.decoded: dict = {}  # part name -> role
        self._xml: dict = {}

    def names(self):
        return list(self.entries)

    def read(self, name):
        name = name.lstrip("/")
        if name in self.cache:
            return self.cache[name]
        e = self.entries.get(name)
        if e is None:  # OPC part names are case-insensitive (writers disagree on rels vs zip case)
            if not hasattr(self, "_lower"):
                self._lower = {}
                for k in self.entries:
                    self._lower.setdefault(k.lower(), k)
            real = self._lower.get(name.lower())
            if real is not None:
                e = self.entries[real]
                if real in self.cache:
                    self.cache[name] = self.cache[real]
                    return self.cache[name]
        b = self.z.read(e) if e is not None else None
        if e is not None and e.budget_hit:
            bh = dict(e.budget_hit)
            budget.note(self.rep, bh.pop("what"), bh.pop("limit"), **bh)
        self.cache[name] = b
        return b

    def xml(self, name, role):
        name = name.lstrip("/")
        if name in self._xml:
            return self._xml[name]
        b = self.read(name)
        root = None
        if b is not None and len(b) <= MAX_PART_XML:
            root = parse_xml(b, self.rep, name)
            if root is not None:
                self.decoded.setdefault(name, role)
        elif b is not None:
            budget.note(self.rep, "XML part size parsed semantically", MAX_PART_XML, part=name, kept="child report")
        self._xml[name] = root
        return root

    def rels(self, part) -> dict:
        d, b = posixpath.split(part.lstrip("/"))
        rp = posixpath.join(d, "_rels", b + ".rels")
        root = self.xml(rp, "relationships")
        out = {}
        for r in kids(root, "Relationship"):
            rid, typ, tgt = at(r, "Id"), at(r, "Type", ""), at(r, "Target", "")
            ext = at(r, "TargetMode") == "External"
            if not ext:
                tgt = posixpath.normpath(tgt.lstrip("/") if tgt.startswith("/") else posixpath.join(d, tgt))
            out[rid] = {"type": typ.rsplit("/", 1)[-1], "target": tgt, "external": ext}
        return out


def core_props(pkg: Package) -> dict:
    out = {}
    for name, key in (("docProps/core.xml", "core"), ("docProps/app.xml", "app"), ("docProps/custom.xml", "custom")):
        root = pkg.xml(name, "properties") if name in pkg.entries else None
        if root is None:
            continue
        if key == "custom":
            out[key] = {at(p, "name"): (p[0].text if len(p) else None) for p in kids(root, "property")}
        else:
            out[key] = simple_props(root)
    return out


# ------------------------------------------------------------------ number formats (XLSX)

BUILTIN_FMT = {0: "General", 1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%", 11: "0.00E+00", 12: "# ?/?",
               13: "# ??/??", 14: "yyyy-mm-dd", 15: "d-mmm-yy", 16: "d-mmm", 17: "mmm-yy", 18: "h:mm AM/PM", 19: "h:mm:ss AM/PM",
               20: "h:mm", 21: "h:mm:ss", 22: "yyyy-mm-dd h:mm", 37: "#,##0 ;(#,##0)", 38: "#,##0 ;[Red](#,##0)",
               39: "#,##0.00;(#,##0.00)", 40: "#,##0.00;[Red](#,##0.00)", 45: "mm:ss", 46: "[h]:mm:ss", 47: "mmss.0", 48: "##0.0E+0",
               49: "@"}
DATE_IDS = set(range(14, 23)) | {27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 45, 46, 47, 50, 51, 52, 53, 54, 55, 56, 57, 58}


def fmt_kind(code: str) -> str:
    if not code or code == "General":
        return "general"
    c = re.sub(r'"[^"]*"|\\.|\[(?!h\]|m\]|s\])[^\]]*\]', "", code.split(";")[0])
    if "@" in c and not re.search(r"[0#?]", c):
        return "text"
    lc = c.lower()
    if re.search(r"[dy]", lc) or (re.search(r"[hms]", lc) and not re.search(r"[0#?]", lc.replace("0", "", 0)) and "e+" not in lc):
        has_date = bool(re.search(r"[dy]", lc)) or bool(re.search(r"(^|[^h:])m{3,}", lc))
        has_time = bool(re.search(r"[hs]", lc))
        return "datetime" if has_date and has_time else "date" if has_date else "time"
    if "%" in c:
        return "percent"
    return "number"


def serial_to_dt(v: float, date1904: bool):
    if date1904:
        base = _dt.datetime(1904, 1, 1)
    else:
        if v < 1:
            base = _dt.datetime(1899, 12, 31)
        elif v < 61:
            base = _dt.datetime(1899, 12, 31)
        else:
            base = _dt.datetime(1899, 12, 30)  # Lotus 1900-02-29 bug
    try:
        return base + _dt.timedelta(days=v)
    except (OverflowError, ValueError):
        return None


def render_number(v: float, kind: str, code: str, date1904: bool) -> str:
    if kind in ("date", "datetime", "time"):
        d = serial_to_dt(v, date1904)
        if d is None:
            return repr(v)
        d = d.replace(microsecond=0) if d.microsecond < 500000 else (d + _dt.timedelta(microseconds=1_000_000 - d.microsecond))
        if kind == "date":
            return d.strftime("%Y-%m-%d")
        if kind == "time":
            if "[h]" in code.lower():
                secs = round(v * 86400)
                return f"{secs // 3600}:{secs % 3600 // 60:02d}:{secs % 60:02d}"
            return d.strftime("%H:%M:%S")
        return d.strftime("%Y-%m-%d %H:%M:%S")
    if kind == "percent":
        dec = len(code.split(".")[1].split("%")[0]) if "." in code.split(";")[0] else 0
        return f"{v * 100:.{dec}f}%"
    if kind == "number" and "/" in code.split(";")[0]:
        fm = re.search(r"([#0?]*)\s*[#0?]+/([#0?]+|\d+)", code.split(";")[0])
        if fm and math.isfinite(v):
            den = fm.group(2)
            fr = Fraction(v).limit_denominator(10 ** len(den) - 1) if not den.isdigit() else Fraction(round(v * int(den)), int(den))
            whole = bool(fm.group(1))
            sign = "-" if fr < 0 else ""
            fr = abs(fr)
            if whole:
                w, rem = divmod(fr.numerator, fr.denominator)
                if rem == 0:
                    return f"{sign}{w}"
                return f"{sign}{w} {rem}/{fr.denominator}" if w else f"{sign}{rem}/{fr.denominator}"
            return f"{sign}{fr.numerator}/{fr.denominator}"
    if kind == "number" and code not in ("General",):
        m = re.search(r"0\.(0+)", code)
        dec = len(m.group(1)) if m else 0
        if "E+" in code.upper():
            return f"{v:.{dec}E}"
        s = f"{v:,.{dec}f}" if "," in code.split(".")[0] else f"{v:.{dec}f}"
        return s
    return num_str(v)


def num_str(v: float) -> str:
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return repr(v)


def col_letters(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def parse_ref(ref: str):
    m = re.match(r"^\$?([A-Za-z]{1,3})\$?(\d+)$", ref or "")
    if not m:
        return None
    c = 0
    for ch in m.group(1).upper():
        c = c * 26 + ord(ch) - 64
    return int(m.group(2)) - 1, c - 1


# ------------------------------------------------------------------ charts (shared OOXML)

def chart_summary(pkg: Package, name: str) -> dict:
    root = pkg.xml(name, "chart")
    out = {"part": name}
    if root is None:
        return out
    ch = kid(root, "chart")
    t = kid(ch, "title")
    if t is not None:
        out["title"] = all_text(t) or None
    pa = kid(ch, "plotArea")
    types, series = [], []
    for c in kids(pa):
        if ln(c.tag).endswith("Chart"):
            types.append(ln(c.tag))
            for s in kids(c, "ser"):
                sd = {"type": ln(c.tag)}
                tx = kid(s, "tx")
                if tx is not None:
                    f = next(find_all(tx, "f"), None)
                    v = next(find_all(tx, "v"), None)
                    sd["name_ref"] = f.text if f is not None else None
                    sd["name"] = v.text if v is not None else None
                for k in ("cat", "val", "xVal", "yVal"):
                    e = kid(s, k)
                    if e is not None:
                        f = next(find_all(e, "f"), None)
                        sd[k + "_ref"] = f.text if f is not None else None
                        pts = [p.text for p in find_all(e, "v")][:1000]
                        if pts:
                            sd[k + "_cache"] = pts
                series.append(sd)
    out["types"] = types
    out["series"] = series
    return out


# ------------------------------------------------------------------ DOCX

class Docx:
    def __init__(self, pkg: Package, rep: Report, main: str):
        self.pkg, self.rep, self.main = pkg, rep, main
        self.styles, self.numbering = {}, {}
        self.changes, self.images, self.links = [], [], []
        self.comment_anchors: dict = {}
        self.n_paras = 0
        self.budget_hit = False
        self.notes_used: list = []

    def load_styles(self, rels):
        for r in rels.values():
            if r["type"] == "styles" and not r["external"]:
                root = self.pkg.xml(r["target"], "styles")
                for s in kids(root, "style"):
                    sid = at(s, "styleId")
                    nm = at(kid(s, "name"), "val", sid) or ""
                    ppr = kid(s, "pPr")
                    ol = at(kid(ppr, "outlineLvl"), "val")
                    self.styles[sid] = {"name": nm, "type": at(s, "type"), "based_on": at(kid(s, "basedOn"), "val"),
                                        "outline": int(ol) if ol and ol.isdigit() else None,
                                        "num": self._numpr(kid(ppr, "numPr"))}
            elif r["type"] == "numbering" and not r["external"]:
                root = self.pkg.xml(r["target"], "numbering")
                abstract = {}
                for a in kids(root, "abstractNum"):
                    lv = {}
                    for l in kids(a, "lvl"):
                        lv[at(l, "ilvl", "0")] = {"format": at(kid(l, "numFmt"), "val", "decimal"), "text": at(kid(l, "lvlText"), "val")}
                    abstract[at(a, "abstractNumId")] = lv
                for n in kids(root, "num"):
                    self.numbering[at(n, "numId")] = abstract.get(at(kid(n, "abstractNumId"), "val"), {})

    @staticmethod
    def _numpr(np):
        if np is None:
            return None
        nid = at(kid(np, "numId"), "val")
        return {"num_id": nid, "level": int(at(kid(np, "ilvl"), "val", "0") or 0)} if nid else None

    def heading_of(self, sid, ppr):
        ol = at(kid(ppr, "outlineLvl"), "val")
        seen = 0
        while sid and seen < 20:
            st = self.styles.get(sid)
            if st is None:
                m = re.match(r"(?i)heading\s*(\d)$", sid)
                return int(m.group(1)) if m else None
            nm = st["name"].lower()
            m = re.match(r"heading\s*(\d)$", nm)
            if m:
                return int(m.group(1))
            if nm == "title":
                return 1 if ol is None else int(ol) + 1
            if st["outline"] is not None and st["outline"] < 9:
                return st["outline"] + 1
            sid = st["based_on"]
            seen += 1
        if ol and ol.isdigit() and int(ol) < 9:
            return int(ol) + 1
        return None

    def list_of(self, sid, ppr):
        np = self._numpr(kid(ppr, "numPr"))
        seen = 0
        while np is None and sid and seen < 20:
            st = self.styles.get(sid) or {}
            np = st.get("num")
            sid = st.get("based_on")
            seen += 1
        if np is None or np["num_id"] in ("0", None):
            return None
        lv = self.numbering.get(np["num_id"], {}).get(str(np["level"]), {})
        fmt = lv.get("format", "decimal")
        return {"level": np["level"], "num_id": np["num_id"], "format": fmt, "ordered": fmt not in ("bullet", "none")}

    # -- blocks
    def blocks(self, container, rels, part, depth=0) -> list:
        out = []
        if container is None or depth > MAX_DEPTH:
            return out
        for c in container:
            t = ln(c.tag)
            if t == "p":
                if self.n_paras >= MAX_PARAGRAPHS:
                    if not self.budget_hit:
                        self.budget_hit = True
                        budget.note(self.rep, "paragraphs decoded per document", MAX_PARAGRAPHS, kept="raw part bytes")
                    continue
                self.n_paras += 1
                out.append(self.para(c, rels, part))
            elif t == "tbl":
                out.append(self.table(c, rels, part, depth + 1))
            elif t in ("sdt", "customXml", "ins", "smartTag", "altChunk"):
                body = kid(c, "sdtContent") if t == "sdt" else c
                out.extend(self.blocks(body, rels, part, depth + 1))
        return out

    def table(self, tbl, rels, part, depth):
        rows = []
        for tr in kids(tbl, "tr"):
            cells = []
            for tc in kids(tr, "tc"):
                pr = kid(tc, "tcPr")
                blocks = self.blocks(tc, rels, part, depth + 1)
                cell = {"text": "\n".join(b_text(b) for b in blocks), "blocks": blocks}
                span = at(kid(pr, "gridSpan"), "val")
                if span and span.isdigit() and int(span) > 1:
                    cell["span"] = int(span)
                vm = kid(pr, "vMerge")
                if vm is not None:
                    cell["vmerge"] = at(vm, "val", "continue")
                cells.append(cell)
            rows.append({"cells": cells, "header": kid(kid(tr, "trPr"), "tblHeader") is not None})
        return {"type": "table", "rows": rows}

    def para(self, p, rels, part) -> dict:
        ppr = kid(p, "pPr")
        sid = at(kid(ppr, "pStyle"), "val")
        d = {"type": "paragraph"}
        if sid:
            d["style"] = (self.styles.get(sid) or {}).get("name", sid)
        h = self.heading_of(sid, ppr)
        if h:
            d["heading"] = h
        lst = self.list_of(sid, ppr)
        if lst:
            d["list"] = lst
        jc = at(kid(ppr, "jc"), "val")
        if jc and jc not in ("left", "start", "both"):
            d["align"] = jc
        runs: list = []
        self.inline(p, rels, part, runs, {}, 0)
        d["runs"] = merge_runs(runs)
        d["text"] = "".join(r.get("text", "") for r in d["runs"] if r.get("change") != "del")
        for r in runs:
            if "comment" in r:
                self.comment_anchors.setdefault(r["comment"], d["text"][:80])
        return d

    def inline(self, el, rels, part, runs, ctx, depth):
        if depth > MAX_DEPTH:
            return
        for c in el:
            t = ln(c.tag)
            if t == "r":
                self.run(c, rels, part, runs, ctx)
            elif t == "hyperlink":
                rid = at(c, "id")
                url = rels.get(rid, {}).get("target") if rid else None
                if url is None and at(c, "anchor"):
                    url = "#" + at(c, "anchor")
                if url:
                    self.links.append({"url": url, "text": all_text(c), "part": part})
                self.inline(c, rels, part, runs, {**ctx, "link": url}, depth + 1)
            elif t in ("ins", "del", "moveTo", "moveFrom"):
                kind = "ins" if t in ("ins", "moveTo") else "del"
                txt = all_text(c, "t") + all_text(c, "delText")
                self.changes.append({"type": kind if t in ("ins", "del") else t, "author": at(c, "author"), "date": at(c, "date"),
                                     "text": txt, "part": part, "paragraph": self.n_paras - 1})
                self.inline(c, rels, part, runs, {**ctx, "change": kind, "author": at(c, "author")}, depth + 1)
            elif t in ("smartTag", "customXml", "fldSimple", "bdo", "dir"):
                self.inline(c, rels, part, runs, ctx, depth + 1)
            elif t == "sdt":
                self.inline(first(kid(c, "sdtContent"), c), rels, part, runs, ctx, depth + 1)
            elif t == "commentRangeStart":
                runs.append({"text": "", "comment": at(c, "id")})
            elif t == "oMath" or t == "oMathPara":
                runs.append({"text": all_text(c), "math": True})

    def run(self, r, rels, part, runs, ctx):
        rpr = kid(r, "rPr")
        fmt = {}
        for k, key in (("b", "bold"), ("i", "italic"), ("strike", "strike"), ("dstrike", "strike"), ("caps", "caps")):
            if onoff(kid(rpr, k)):
                fmt[key] = True
        u = kid(rpr, "u")
        if u is not None and at(u, "val", "single") != "none":
            fmt["underline"] = True
        va = at(kid(rpr, "vertAlign"), "val")
        if va in ("superscript", "subscript"):
            fmt[va] = True
        rs = at(kid(rpr, "rStyle"), "val")
        if rs:
            fmt["style"] = (self.styles.get(rs) or {}).get("name", rs)
        for k in ("link", "change", "author"):
            if ctx.get(k):
                fmt[k] = ctx[k]
        buf = []

        def flush():
            if buf:
                runs.append({"text": "".join(buf), **fmt})
                buf.clear()
        for c in r:
            t = ln(c.tag)
            if t in ("t", "delText", "instrText") and t != "instrText":
                buf.append(c.text or "")
            elif t == "tab" or t == "ptab":
                buf.append("\t")
            elif t in ("br", "cr"):
                buf.append("\n")
            elif t == "noBreakHyphen":
                buf.append("\u2011")
            elif t == "softHyphen":
                buf.append("\u00ad")
            elif t == "sym":
                ch = at(c, "char")
                try:
                    buf.append(chr(int(ch, 16)) if ch else "")
                except ValueError:
                    pass
            elif t in ("footnoteReference", "endnoteReference"):
                flush()
                kind = "footnote" if t.startswith("foot") else "endnote"
                runs.append({"text": "", "note": kind, "note_id": at(c, "id")})
                self.notes_used.append((kind, at(c, "id")))
            elif t == "commentReference":
                flush()
                runs.append({"text": "", "comment_ref": at(c, "id")})
            elif t in ("drawing", "pict", "object"):
                flush()
                for img in self.images_in(c, rels, part):
                    runs.append({"text": "", "image": len(self.images)})
                    self.images.append(img)
        flush()

    def images_in(self, el, rels, part):
        doc_pr = next(find_all(el, "docPr"), None)
        name = at(doc_pr, "name")
        descr = at(doc_pr, "descr") or at(doc_pr, "title")
        found = []
        for b in list(find_all(el, "blip")) + list(find_all(el, "imagedata")):
            rid = at(b, "embed") or at(b, "id") or at(b, "link")
            rel = rels.get(rid)
            if rel:
                found.append({"name": name, "description": descr, "target": rel["target"], "external": rel["external"], "part": part})
        ext = next(find_all(el, "extent"), None)
        if ext is not None and found:
            try:
                found[0]["size_emu"] = [int(at(ext, "cx")), int(at(ext, "cy"))]
            except (TypeError, ValueError):
                pass
        for ch in find_all(el, "chart"):
            rel = rels.get(at(ch, "id"))
            if rel:
                found.append({"name": name, "chart": rel["target"], "part": part})
        return found

    def notes(self, rels, kind):
        out = {}
        for r in rels.values():
            if r["type"] == kind + "s" and not r["external"]:
                root = self.pkg.xml(r["target"], kind + "s")
                nrels = self.pkg.rels(r["target"])
                for n in kids(root, kind):
                    if at(n, "type") in ("separator", "continuationSeparator", "continuationNotice"):
                        continue
                    blocks = self.blocks(n, nrels, r["target"])
                    out[at(n, "id")] = {"text": "\n".join(b_text(b) for b in blocks), "blocks": blocks}
        return out

    def comments(self, rels):
        out = []
        for r in rels.values():
            if r["type"] == "comments" and not r["external"]:
                root = self.pkg.xml(r["target"], "comments")
                crels = self.pkg.rels(r["target"])
                for c in kids(root, "comment"):
                    blocks = self.blocks(c, crels, r["target"])
                    out.append({"id": at(c, "id"), "author": at(c, "author"), "initials": at(c, "initials"), "date": at(c, "date"),
                                "text": "\n".join(b_text(b) for b in blocks)})
        return out

    def run_all(self) -> dict:
        pkg = self.pkg
        rels = pkg.rels(self.main)
        self.load_styles(rels)
        root = pkg.xml(self.main, "document")
        body = kid(root, "body")
        blocks = self.blocks(body, rels, self.main)
        hf = []
        for _rid, r in sorted(rels.items(), key=lambda kv: (kv[1]["type"] != "header", kv[1]["target"])):
            if r["type"] in ("header", "footer") and not r["external"]:
                hroot = pkg.xml(r["target"], r["type"])
                hb = self.blocks(hroot, pkg.rels(r["target"]), r["target"])
                hf.append({"kind": r["type"], "part": r["target"], "text": "\n".join(b_text(b) for b in hb), "blocks": hb})
        sect = kid(body, "sectPr")
        page = {}
        pgsz = kid(sect, "pgSz")
        if pgsz is not None:
            page = {"width_twips": at(pgsz, "w"), "height_twips": at(pgsz, "h"), "orient": at(pgsz, "orient", "portrait")}
        comments = self.comments(rels)
        for c in comments:
            if c["id"] in self.comment_anchors:
                c["anchor_text"] = self.comment_anchors[c["id"]]
        charts = [chart_summary(pkg, i["chart"]) for i in self.images if "chart" in i]
        return {"blocks": blocks, "headers_footers": hf, "footnotes": self.notes(rels, "footnote"), "endnotes": self.notes(rels, "endnote"),
                "comments": comments, "tracked_changes": self.changes, "images": self.images, "hyperlinks": self.links,
                "charts": charts, "styles_used": sorted({b.get("style") for b in iter_paras(blocks) if b.get("style")}), "page": page}


def iter_paras(blocks, depth=0):
    for b in blocks:
        if b.get("type") == "paragraph":
            yield b
        elif b.get("type") == "table" and depth < MAX_DEPTH:
            for r in b["rows"]:
                for c in r["cells"]:
                    yield from iter_paras(c.get("blocks", []), depth + 1)


def b_text(b) -> str:
    if b.get("type") == "paragraph":
        return b.get("text", "")
    if b.get("type") == "table":
        return "\n".join(" | ".join(c.get("text", "") for c in r["cells"]) for r in b["rows"])
    return b.get("text", "")


def merge_runs(runs):
    out = []
    for r in runs:
        if out and set(r) == set(out[-1]) and all(r[k] == out[-1][k] for k in r if k != "text") and len(r) > 0 \
                and not any(k in r for k in ("note", "image", "comment", "comment_ref")):
            out[-1] = {**out[-1], "text": out[-1]["text"] + r["text"]}
        else:
            out.append(dict(r))
    return [r for r in out if r.get("text") or len(r) > 1]


def md_inline(runs, images=None, notes_md=None) -> str:
    out = []
    for r in runs:
        t = r.get("text", "")
        if "note" in r:
            out.append(f"[^{'fn' if r['note'] == 'footnote' else 'en'}{r['note_id']}]")
            continue
        if "image" in r and images is not None and r["image"] < len(images):
            im = images[r["image"]]
            if "chart" in im:
                out.append(f"[chart: {esc(im.get('name') or im['chart'])}]")
            else:
                out.append(f"![{esc(im.get('description') or im.get('name') or '')}]({im.get('target')})")
            continue
        if "comment_ref" in r:
            out.append(f"[^c{r['comment_ref']}]")
            continue
        if not t:
            continue
        s = esc(t).replace("\t", " ").replace("\n", "  \n")
        core = s.strip()
        if core:
            lead, trail = s[:len(s) - len(s.lstrip())], s[len(s.rstrip()):]
            if r.get("bold") and r.get("italic"):
                core = f"***{core}***"
            elif r.get("bold"):
                core = f"**{core}**"
            elif r.get("italic"):
                core = f"*{core}*"
            if r.get("strike"):
                core = f"~~{core}~~"
            if r.get("underline"):
                core = f"<u>{core}</u>"
            if r.get("superscript"):
                core = f"<sup>{core}</sup>"
            if r.get("subscript"):
                core = f"<sub>{core}</sub>"
            if r.get("math"):
                core = f"${core}$"
            if r.get("link"):
                core = f"[{core}]({r['link']})"
            if r.get("change") == "ins":
                core = "{++" + core + "++}"
            elif r.get("change") == "del":
                core = "{--" + core + "--}"
            s = lead + core + trail
        out.append(s)
    return "".join(out)


def md_blocks(blocks, images, depth=0) -> list:
    lines = []
    counters: dict = {}
    for b in blocks:
        if b.get("type") == "table":
            if lines and lines[-1]:
                lines.append("")
            lines.append(md_table(b, images, depth))
            lines.append("")
            counters.clear()
            continue
        txt = md_inline(b.get("runs", []), images).strip() if "runs" in b else esc(b.get("text", ""))
        if b.get("heading"):
            lines.append("#" * min(6, b["heading"]) + " " + txt.replace("  \n", " "))
            lines.append("")
            counters.clear()
        elif b.get("list"):
            lv = b["list"]["level"]
            key = (b["list"].get("num_id"), lv)
            for k in [k for k in counters if k[0] == key[0] and k[1] > lv]:
                counters.pop(k)
            if lines and lines[-1] and counters and key[0] not in {k[0] for k in counters}:
                lines.append("")
                counters.clear()
            counters[key] = counters.get(key, 0) + 1
            mark = f"{counters[key]}." if b["list"].get("ordered") else "-"
            lines.append("  " * min(lv, 8) + f"{mark} {txt}")
        else:
            if lines and lines[-1] and (lines[-1].lstrip().startswith(("-", "1", "2", "3", "4", "5", "6", "7", "8", "9"))):
                lines.append("")
            counters.clear()
            if txt:
                lines.append(txt)
                lines.append("")
    return lines


def md_table(t, images, depth=0) -> str:
    rows = t.get("rows", [])
    if not rows:
        return ""
    grid = []
    for r in rows:
        line = []
        for c in r["cells"]:
            if "blocks" in c:
                txt = " <br> ".join(md_inline(b.get("runs", []), images).strip() if b.get("type") == "paragraph" else esc(b_text(b))
                                    for b in c["blocks"] if b_text(b) or b.get("runs"))
            else:
                txt = esc(c.get("text", ""))
            if c.get("vmerge") == "continue":
                txt = "〃" if not txt else txt
            line.append(txt.replace("|", "\\|").replace("\n", " "))
            line.extend([""] * (c.get("span", 1) - 1))
        grid.append(line)
    w = max(len(x) for x in grid) or 1
    grid = [x + [""] * (w - len(x)) for x in grid]
    out = ["| " + " | ".join(grid[0]) + " |", "|" + "---|" * w]
    out += ["| " + " | ".join(x) + " |" for x in grid[1:]]
    return "\n".join(out)


def docx_markdown(d: dict) -> str:
    images = d["images"]
    lines = []
    for h in d["headers_footers"]:
        if h["kind"] == "header" and h["text"].strip():
            lines.append(f"> header ({h['part'].rsplit('/', 1)[-1]}): " + esc(h["text"]).replace("\n", " / "))
    if lines:
        lines.append("")
    lines += md_blocks(d["blocks"], images)
    notes = [(f"fn{k}", v) for k, v in d["footnotes"].items()] + [(f"en{k}", v) for k, v in d["endnotes"].items()]
    if notes:
        lines.append("")
        for k, v in notes:
            lines.append(f"[^{k}]: " + esc(v["text"]).replace("\n", " "))
    if d["comments"]:
        lines.append("")
        for c in d["comments"]:
            lines.append(f"[^c{c['id']}]: **{esc(c.get('author') or '?')}** ({esc(c.get('date') or '')}): " + esc(c["text"]).replace("\n", " "))
    for h in d["headers_footers"]:
        if h["kind"] == "footer" and h["text"].strip():
            lines.append("")
            lines.append(f"> footer ({h['part'].rsplit('/', 1)[-1]}): " + esc(h["text"]).replace("\n", " / "))
    return "\n".join(lines).strip() + "\n"


# ------------------------------------------------------------------ XLSX

class Xlsx:
    def __init__(self, pkg, rep, main):
        self.pkg, self.rep, self.main = pkg, rep, main
        self.ncells = 0
        self.cut = False

    def run_all(self):
        pkg = self.pkg
        root = pkg.xml(self.main, "workbook")
        rels = pkg.rels(self.main)
        wbpr = kid(root, "workbookPr")
        date1904 = (at(wbpr, "date1904", "0") or "0").lower() in ("1", "true")
        sst, numfmts, xfs = [], dict(BUILTIN_FMT), []
        for r in rels.values():
            if r["type"] == "sharedStrings":
                sroot = pkg.xml(r["target"], "shared strings")
                for si in kids(sroot, "si"):
                    sst.append("".join((t.text or "") for t in find_all(si, "t") if not _in_phonetic(si, t)))
            elif r["type"] == "styles":
                st = pkg.xml(r["target"], "styles")
                for nf in kids(kid(st, "numFmts"), "numFmt"):
                    try:
                        numfmts[int(at(nf, "numFmtId"))] = at(nf, "formatCode", "")
                    except (TypeError, ValueError):
                        pass
                for xf in kids(kid(st, "cellXfs"), "xf"):
                    try:
                        xfs.append(int(at(xf, "numFmtId", "0")))
                    except ValueError:
                        xfs.append(0)
        self.sst, self.numfmts, self.xfs, self.date1904 = sst, numfmts, xfs, date1904
        names = []
        for dn in kids(kid(root, "definedNames"), "definedName"):
            names.append({"name": at(dn, "name"), "value": dn.text, "local_sheet": at(dn, "localSheetId"), "hidden": at(dn, "hidden") in ("1", "true")})
        sheets = []
        for i, s in enumerate(kids(kid(root, "sheets"), "sheet")):
            r = rels.get(rid(s), {})
            sh = {"index": i, "name": at(s, "name"), "sheet_id": at(s, "sheetId"), "state": at(s, "state", "visible"), "part": r.get("target"),
                  "kind": r.get("type")}
            if r.get("target") and not r.get("external"):
                if r.get("type") == "worksheet":
                    sh.update(self.sheet(r["target"]))
                elif r.get("type") == "chartsheet":
                    sh["charts"] = self.drawing_charts(r["target"])
            sheets.append(sh)
        charts = [chart_summary(pkg, n) for n in sorted(pkg.names()) if re.match(r"xl/charts/chart\d*\.xml$", n)]
        return {"date1904": date1904, "sheets": sheets, "defined_names": names, "shared_strings": len(sst), "charts": charts,
                "calc": simple_attrs(kid(root, "calcPr"))}

    def drawing_charts(self, part):
        out = []
        for r in self.pkg.rels(part).values():
            if r["type"] == "drawing" and not r["external"]:
                self.pkg.xml(r["target"], "drawing")
                for r2 in self.pkg.rels(r["target"]).values():
                    if r2["type"] == "chart":
                        out.append(r2["target"])
        return out

    def sheet(self, part):
        pkg = self.pkg
        root = pkg.xml(part, "worksheet")
        out = {"dimension": at(kid(root, "dimension"), "ref")}
        cells, rows_hidden, shared = [], [], {}
        for row in kids(kid(root, "sheetData"), "row"):
            if at(row, "hidden") in ("1", "true"):
                rows_hidden.append(at(row, "r"))
            for c in kids(row, "c"):
                if self.ncells >= MAX_CELLS:
                    if not self.cut:
                        self.cut = True
                        budget.note(self.rep, "cells decoded per workbook", MAX_CELLS, kept="raw part bytes")
                    break
                self.ncells += 1
                cells.append(self.cell(c, shared))
        out["cells"] = cells
        if rows_hidden:
            out["hidden_rows"] = rows_hidden
        hc = [f"{at(c, 'min')}-{at(c, 'max')}" for c in kids(kid(root, "cols"), "col") if at(c, "hidden") in ("1", "true")]
        if hc:
            out["hidden_cols"] = hc
        out["merged"] = [at(m, "ref") for m in kids(kid(root, "mergeCells"), "mergeCell")]
        hl = []
        rels = pkg.rels(part)
        for h in kids(kid(root, "hyperlinks"), "hyperlink"):
            r = rels.get(at(h, "id"), {})
            hl.append({"ref": at(h, "ref"), "url": r.get("target") or ("#" + at(h, "location", "") if at(h, "location") else None),
                       "display": at(h, "display")})
        if hl:
            out["hyperlinks"] = hl
        comments = []
        for r in rels.values():
            if r["type"] == "comments" and not r["external"]:
                croot = pkg.xml(r["target"], "comments")
                authors = [a.text for a in kids(kid(croot, "authors"), "author")]
                for c in kids(kid(croot, "commentList"), "comment"):
                    try:
                        au = authors[int(at(c, "authorId", "0"))]
                    except (ValueError, IndexError):
                        au = None
                    comments.append({"ref": at(c, "ref"), "author": au, "text": all_text(kid(c, "text"))})
            elif r["type"] == "threadedComment" and not r["external"]:
                troot = pkg.xml(r["target"], "threaded comments")
                for c in kids(troot, "threadedComment"):
                    comments.append({"ref": at(c, "ref"), "threaded": True, "date": at(c, "dT"), "text": all_text(c, "text")})
        if comments:
            out["comments"] = comments
        ch = self.drawing_charts(part)
        if ch:
            out["charts"] = ch
        if kid(root, "sheetProtection") is not None:
            out["protected"] = True
        return out

    def cell(self, c, shared):
        ref, t, s = at(c, "r"), at(c, "t", "n"), at(c, "s", "0")
        v = kid(c, "v")
        raw = v.text if v is not None else None
        d = {"ref": ref, "type": t}
        f = kid(c, "f")
        if f is not None:
            ft = at(f, "t")
            si = at(f, "si")
            if f.text:
                d["formula"] = f.text
                if ft == "shared" and si is not None:
                    shared[si] = (ref, f.text)
            elif ft == "shared" and si in shared:
                d["formula_shared_from"] = shared[si][0]
                d["formula"] = shift_formula(shared[si][1], shared[si][0], ref)
            if ft in ("array", "dataTable"):
                d["formula_kind"] = ft
                d["formula_range"] = at(f, "ref")
        try:
            fid = self.xfs[int(s)] if self.xfs else 0
        except (ValueError, IndexError):
            fid = 0
        code = self.numfmts.get(fid, "General")
        if t == "s":
            try:
                d["value"] = self.sst[int(raw)]
            except (TypeError, ValueError, IndexError):
                d["value"] = None
                d["bad_shared_index"] = raw
            d["display"] = d["value"] or ""
        elif t == "inlineStr":
            d["value"] = all_text(kid(c, "is"))
            d["display"] = d["value"]
        elif t == "str":
            d["value"] = raw
            d["display"] = raw or ""
        elif t == "b":
            d["value"] = raw in ("1", "true")
            d["display"] = "TRUE" if d["value"] else "FALSE"
        elif t == "e":
            d["value"] = raw
            d["display"] = raw or ""
        elif t == "d":
            d["value"] = raw
            d["display"] = (raw or "").replace("T", " ")
        else:
            try:
                fv = float(raw) if raw is not None else None
            except ValueError:
                fv = None
            d["value"] = fv if fv is None or fv != int(fv) or abs(fv) > 1e15 else int(fv)
            if fv is None:
                d["display"] = raw or ""
            else:
                k = fmt_kind(code)
                d["display"] = render_number(fv, k, code, self.date1904)
                if k != "general":
                    d["format"] = code
        return d


def _in_phonetic(si, t):
    for rph in find_all(si, "rPh"):
        if any(x is t for x in rph.iter()):
            return True
    return False


def simple_attrs(el):
    return {ln(k): v for k, v in el.attrib.items()} if el is not None else {}


def shift_formula(f: str, origin: str, target: str) -> str:
    """Translate a shared formula from its master cell to a dependent cell (relative refs only)."""
    o, t = parse_ref(origin), parse_ref(target)
    if not o or not t:
        return f
    dr, dc = t[0] - o[0], t[1] - o[1]

    def sub(m):
        if m.group(0).startswith('"'):
            return m.group(0)
        cabs, col, rabs, row = m.group(2), m.group(3), m.group(4), m.group(5)
        c = 0
        for ch in col.upper():
            c = c * 26 + ord(ch) - 64
        c -= 1
        r = int(row) - 1
        if not cabs:
            c += dc
        if not rabs:
            r += dr
        if c < 0 or r < 0:
            return "#REF!"
        return f"{cabs}{col_letters(c)}{rabs}{r + 1}"
    return re.sub(r'"[^"]*"|(?<![A-Za-z_!])((\$?)([A-Z]{1,3})(\$?)(\d+))(?![\w(])', sub, f)


def sheet_markdown(sh, opts) -> str:
    cells = sh.get("cells", [])
    if not cells:
        return "_(empty sheet)_"
    grid: dict = {}
    maxr = maxc = 0
    for c in cells:
        p = parse_ref(c.get("ref") or "")
        if not p:
            continue
        grid[p] = c
        maxr, maxc = max(maxr, p[0]), max(maxc, p[1])
    minr = min((p[0] for p in grid), default=0)
    minc = min((p[1] for p in grid), default=0)
    lim_r = min(maxr, minr + min(opts.md_max_rows, MAX_MD_SHEET_ROWS) - 1)
    lim_c = min(maxc, minc + MAX_MD_SHEET_COLS - 1)
    hdr = "| # | " + " | ".join(col_letters(c) for c in range(minc, lim_c + 1)) + " |"
    out = [hdr, "|---|" + "---|" * (lim_c - minc + 1)]
    for r in range(minr, lim_r + 1):
        row = []
        for c in range(minc, lim_c + 1):
            cell = grid.get((r, c))
            if cell is None:
                row.append("")
                continue
            s = esc(cell.get("display", "")).replace("|", "\\|").replace("\n", " ")
            if cell.get("formula"):
                s += f" `={esc(cell['formula'])}`" if s else f"`={esc(cell['formula'])}`"
            row.append(s)
        if any(row):
            out.append(f"| {r + 1} | " + " | ".join(row) + " |")
    if lim_r < maxr or lim_c < maxc:
        out.append(f"\n_(showing rows {minr + 1}-{lim_r + 1} of {maxr + 1}, columns {col_letters(minc)}-{col_letters(lim_c)} of "
                   f"{col_letters(maxc)}; every cell is in the JSON)_")
    return "\n".join(out)


def xlsx_markdown(d, opts) -> str:
    out = []
    for sh in d["sheets"]:
        tag = "" if sh["state"] == "visible" else f" _({sh['state']})_"
        out.append(f"### Sheet: {esc(sh['name'])}{tag}\n")
        if sh.get("kind") == "chartsheet":
            out.append(f"_(chart sheet: {', '.join(sh.get('charts', []))})_\n")
            continue
        out.append(sheet_markdown(sh, opts))
        if sh.get("merged"):
            out.append("\nMerged: " + ", ".join(sh["merged"][:200]))
        for c in sh.get("comments", []):
            out.append(f"\n- comment {c['ref']} ({esc(c.get('author') or '')}): {esc(c['text'])}")
        out.append("")
    if d["defined_names"]:
        out.append("### Defined names\n")
        out.append(table([{"name": n["name"], "value": n["value"], "scope": n.get("local_sheet") or "workbook", "hidden": n.get("hidden", False)}
                          for n in d["defined_names"]], _Opt()))
    if d["charts"]:
        out.append("\n### Charts\n")
        for c in d["charts"]:
            out.append(f"- {esc(c.get('title') or c['part'])}: {', '.join(c.get('types', []))}; series: " +
                       "; ".join(f"{esc(s.get('name') or s.get('name_ref') or '?')} = {s.get('val_ref') or s.get('yVal_ref') or '?'}"
                                 for s in c.get("series", [])))
    return "\n".join(out) + "\n"


class _Opt:
    md_max_rows = 2000
    md_preview_bytes = 64


# ------------------------------------------------------------------ PPTX

def text_frame(tx) -> list:
    paras = []
    for p in kids(tx, "p"):
        ppr = kid(p, "pPr")
        parts = []
        for c in p:
            t = ln(c.tag)
            if t in ("r", "fld"):
                txt = "".join(x.text or "" for x in kids(c, "t"))
                rpr = kid(c, "rPr")
                link = kid(rpr, "hlinkClick")
                parts.append({"text": txt, **({"bold": True} if at(rpr, "b") in ("1", "true") else {}),
                              **({"italic": True} if at(rpr, "i") in ("1", "true") else {}),
                              **({"link_rid": at(link, "id")} if link is not None and at(link, "id") else {})})
            elif t == "br":
                parts.append({"text": "\n"})
        txt = "".join(x["text"] for x in parts)
        d = {"level": int(at(ppr, "lvl", "0") or 0), "text": txt}
        if kid(ppr, "buNone") is not None:
            d["bullet"] = False
        elif kid(ppr, "buChar") is not None or kid(ppr, "buAutoNum") is not None:
            d["bullet"] = True
        if any(len(x) > 1 for x in parts):
            d["runs"] = parts
        paras.append(d)
    return paras


class Pptx:
    def __init__(self, pkg, rep, main):
        self.pkg, self.rep, self.main = pkg, rep, main

    def shapes(self, tree, rels, out, depth=0):
        if tree is None or depth > MAX_DEPTH:
            return
        for c in tree:
            t = ln(c.tag)
            nv = next((x for x in c if ln(x.tag).startswith("nv")), None)
            cnv = kid(nv, "cNvPr")
            ph = next(find_all(nv, "ph"), None) if nv is not None else None
            base = {"id": at(cnv, "id"), "name": at(cnv, "name")}
            if ph is not None:
                base["placeholder"] = at(ph, "type", "body")
                if at(ph, "idx"):
                    base["placeholder_idx"] = at(ph, "idx")
            if at(cnv, "descr"):
                base["description"] = at(cnv, "descr")
            if t == "sp":
                tx = kid(c, "txBody")
                out.append({"kind": "text", **base, "paragraphs": text_frame(tx)} if tx is not None else {"kind": "shape", **base})
            elif t == "grpSp":
                self.shapes(c, rels, out, depth + 1)
            elif t == "pic":
                blip = next(find_all(c, "blip"), None)
                rel = rels.get(at(blip, "embed") or at(blip, "link"), {})
                media = [rels.get(at(x, "link") or at(x, "embed"), {}).get("target") for x in find_all(c, "videoFile")] + \
                        [rels.get(at(x, "link") or at(x, "embed"), {}).get("target") for x in find_all(c, "audioFile")] + \
                        [rels.get(at(x, "embed") or at(x, "link"), {}).get("target") for x in find_all(c, "media")]
                d = {"kind": "picture", **base, "target": rel.get("target"), "external": rel.get("external", False)}
                if any(media):
                    d["kind"] = "media"
                    d["media"] = [m for m in media if m]
                out.append(d)
            elif t == "graphicFrame":
                tbl = next(find_all(c, "tbl"), None)
                ch = next(find_all(c, "chart"), None)
                if tbl is not None:
                    rows = []
                    for tr in kids(tbl, "tr"):
                        cells = []
                        for tc in kids(tr, "tc"):
                            cell = {"text": "\n".join(p["text"] for p in text_frame(kid(tc, "txBody")))}
                            if at(tc, "gridSpan"):
                                cell["span"] = int(at(tc, "gridSpan")) if at(tc, "gridSpan").isdigit() else 1
                            if at(tc, "hMerge") or at(tc, "vMerge"):
                                cell["merged"] = True
                            cells.append(cell)
                        rows.append({"cells": cells})
                    out.append({"kind": "table", **base, "rows": rows})
                elif ch is not None:
                    tgt = rels.get(at(ch, "id"), {}).get("target")
                    out.append({"kind": "chart", **base, "chart": chart_summary(self.pkg, tgt) if tgt else None})
                else:
                    gd = next(find_all(c, "graphicData"), None)
                    out.append({"kind": "graphic", **base, "uri": at(gd, "uri"), "text": all_text(c)})
            elif t == "cxnSp":
                out.append({"kind": "connector", **base})
            elif t == "AlternateContent":
                ch = first(kid(c, "Choice"), kid(c, "Fallback"))
                self.shapes(ch, rels, out, depth + 1)

    def run_all(self):
        pkg = self.pkg
        root = pkg.xml(self.main, "presentation")
        rels = pkg.rels(self.main)
        sz = kid(root, "sldSz")
        slides = []
        ids = kids(kid(root, "sldIdLst"), "sldId")
        if len(ids) > MAX_SLIDES:
            budget.note(self.rep, "slides decoded", MAX_SLIDES, slides=len(ids), kept="raw part bytes")
        for n, sid in enumerate(ids[:MAX_SLIDES], 1):
            r = rels.get(rid(sid), {})
            part = r.get("target")
            if not part or r.get("external"):
                continue
            sroot = pkg.xml(part, "slide")
            srels = pkg.rels(part)
            shapes: list = []
            self.shapes(kid(kid(sroot, "cSld"), "spTree"), srels, shapes)
            title = next(("\n".join(p["text"] for p in s.get("paragraphs", [])) for s in shapes
                          if s.get("placeholder") in ("title", "ctrTitle")), None)
            sl = {"number": n, "part": part, "name": at(kid(sroot, "cSld"), "name"), "hidden": at(sroot, "show") in ("0", "false"),
                  "title": title, "shapes": shapes}
            for rr in srels.values():
                if rr["type"] == "slideLayout" and not rr["external"]:
                    lroot = pkg.xml(rr["target"], "slide layout")
                    sl["layout"] = at(kid(lroot, "cSld"), "name") or at(lroot, "type")
                    for r3 in pkg.rels(rr["target"]).values():
                        if r3["type"] == "slideMaster":
                            mroot = pkg.xml(r3["target"], "slide master")
                            sl["master"] = at(kid(mroot, "cSld"), "name") or r3["target"]
                elif rr["type"] == "notesSlide" and not rr["external"]:
                    nroot = pkg.xml(rr["target"], "notes")
                    ns: list = []
                    self.shapes(kid(kid(nroot, "cSld"), "spTree"), pkg.rels(rr["target"]), ns)
                    sl["notes"] = "\n".join(p["text"] for s in ns if s.get("placeholder") == "body" for p in s.get("paragraphs", [])).strip()
                elif rr["type"] == "comments" and not rr["external"]:
                    croot = pkg.xml(rr["target"], "comments")
                    sl["comments"] = [{"author_id": at(c, "authorId"), "date": at(c, "dt"), "text": all_text(c, "text")} for c in kids(croot, "cm")]
                elif rr["type"] == "hyperlink":
                    sl.setdefault("hyperlinks", []).append(rr["target"])
            slides.append(sl)
        return {"slide_size_emu": [at(sz, "cx"), at(sz, "cy")] if sz is not None else None, "slides": slides}


def pptx_markdown(d) -> str:
    out = []
    for s in d["slides"]:
        h = f"### Slide {s['number']}" + (f": {esc(s['title'])}" if s.get("title") else "") + (" _(hidden)_" if s.get("hidden") else "")
        out.append(h + "\n")
        if s.get("layout"):
            out.append(f"_layout: {esc(s['layout'])}_\n")
        for sh in s["shapes"]:
            k = sh["kind"]
            if k == "text":
                if sh.get("placeholder") in ("title", "ctrTitle"):
                    continue
                for p in sh["paragraphs"]:
                    if not p["text"].strip():
                        continue
                    bul = p.get("bullet", sh.get("placeholder") in ("body", "obj"))
                    pre = "  " * min(p["level"], 8) + ("- " if bul else "")
                    out.append(pre + esc(p["text"]).replace("\n", "  \n"))
                out.append("")
            elif k == "table":
                out.append(md_table({"rows": sh["rows"]}, None))
                out.append("")
            elif k == "picture":
                out.append(f"![{esc(sh.get('description') or sh.get('name') or '')}]({sh.get('target')})\n")
            elif k == "media":
                out.append(f"[media: {', '.join(sh['media'])}]\n")
            elif k == "chart" and sh.get("chart"):
                c = sh["chart"]
                out.append(f"[chart: {esc(c.get('title') or c['part'])} ({', '.join(c.get('types', []))})]\n")
        if s.get("notes"):
            out.append("> **Notes:** " + esc(s["notes"]).replace("\n", "\n> ") + "\n")
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ ODF

class Odf:
    def __init__(self, pkg, rep):
        self.pkg, self.rep = pkg, rep
        self.n = 0
        self.notes, self.annotations, self.changes, self.images = [], [], [], []
        self.list_styles: dict = {}

    def inline(self, el, runs, fmt, depth=0):
        if el.text:
            runs.append({"text": el.text, **fmt})
        for c in el:
            t = ln(c.tag)
            if depth > MAX_DEPTH:
                break
            if t == "span":
                self.inline(c, runs, fmt, depth + 1)
            elif t == "a":
                self.inline(c, runs, {**fmt, "link": at(c, "href")}, depth + 1)
            elif t == "s":
                runs.append({"text": " " * min(int(at(c, "c", "1") or 1), 1000), **fmt})
            elif t == "tab":
                runs.append({"text": "\t", **fmt})
            elif t == "line-break":
                runs.append({"text": "\n", **fmt})
            elif t == "note":
                body = kid(c, "note-body")
                nid = at(c, "id") or str(len(self.notes))
                self.notes.append({"id": nid, "class": at(c, "note-class"), "citation": all_text(kid(c, "note-citation"), "note-citation") or
                                   (kid(c, "note-citation").text if kid(c, "note-citation") is not None else None),
                                   "text": "\n".join(self.ptext(p) for p in find_all(body, "p"))})
                runs.append({"text": "", "note": "footnote" if at(c, "note-class") != "endnote" else "endnote", "note_id": nid})
            elif t == "annotation":
                self.annotations.append({"author": all_text(c, "creator"), "date": all_text(c, "date"),
                                         "text": "\n".join(self.ptext(p) for p in kids(c, "p"))})
            elif t == "frame":
                img = kid(c, "image")
                if img is not None:
                    runs.append({"text": "", "image": len(self.images)})
                    self.images.append({"name": at(c, "name"), "target": at(img, "href"), "description": all_text(c, "desc") or None})
                tb = kid(c, "text-box")
                if tb is not None:
                    for p in find_all(tb, "p"):
                        runs.append({"text": " " + self.ptext(p), **fmt})
            elif t in ("change-start", "change"):
                runs.append({"text": "", "change_ref": at(c, "change-id")})
            elif t not in ("bookmark", "bookmark-start", "bookmark-end", "soft-page-break", "annotation-end"):
                self.inline(c, runs, fmt, depth + 1)
            if c.tail:
                runs.append({"text": c.tail, **fmt})

    def ptext(self, p):
        return "".join(_itertext_skip(p)) if p is not None else ""

    def blocks(self, el, out, list_level=None, depth=0):
        if el is None or depth > MAX_DEPTH:
            return out
        for c in el:
            t = ln(c.tag)
            if t in ("p", "h"):
                if self.n >= MAX_PARAGRAPHS:
                    continue
                self.n += 1
                runs: list = []
                self.inline(c, runs, {})
                d = {"type": "paragraph", "style": at(c, "style-name"), "runs": merge_runs(runs)}
                d["text"] = "".join(r.get("text", "") for r in d["runs"])
                if t == "h":
                    d["heading"] = int(at(c, "outline-level", "1") or 1)
                if list_level is not None:
                    d["list"] = {"level": list_level[0], "ordered": list_level[1], "num_id": list_level[2]}
                out.append(d)
            elif t == "list":
                lvl = 0 if list_level is None else list_level[0] + 1
                sname = at(c, "style-name") or (list_level[2] if list_level else None)
                ordered = self.list_styles.get(sname, False)
                for item in kids(c):
                    if ln(item.tag) in ("list-item", "list-header"):
                        self.blocks(item, out, (lvl, ordered, sname), depth + 1)
            elif t == "table":
                rows = []
                for tr in find_rows(c):
                    rows.append({"cells": [{"text": "\n".join(self.ptext(p) for p in kids(tc, "p")),
                                            **({"span": int(at(tc, "number-columns-spanned"))} if (at(tc, "number-columns-spanned") or "1").isdigit()
                                               and int(at(tc, "number-columns-spanned") or 1) > 1 else {})}
                                           for tc in kids(tr) if ln(tc.tag) in ("table-cell", "covered-table-cell")]})
                out.append({"type": "table", "name": at(c, "name"), "rows": rows})
            elif t in ("section", "index-body", "table-of-content", "deletion", "tracked-changes") and t != "tracked-changes":
                self.blocks(c, out, list_level, depth + 1)
            elif t == "tracked-changes":
                for ch in kids(c, "changed-region"):
                    for kind in kids(ch):
                        info = kid(kind, "change-info")
                        self.changes.append({"id": at(ch, "id"), "type": ln(kind.tag), "author": all_text(info, "creator"),
                                             "date": all_text(info, "date"), "text": "\n".join(self.ptext(p) for p in find_all(kind, "p"))})
        return out

    def load_list_styles(self, *roots):
        for r in roots:
            for ls in find_all(r, "list-style"):
                first = next(iter(ls), None)
                self.list_styles[at(ls, "name")] = first is not None and ln(first.tag) == "list-level-style-number"

    def run_all(self, mimetype):
        pkg = self.pkg
        root = pkg.xml("content.xml", "content")
        sroot = pkg.xml("styles.xml", "styles") if "styles.xml" in pkg.entries else None
        meta = pkg.xml("meta.xml", "meta") if "meta.xml" in pkg.entries else None
        self.load_list_styles(root, sroot)
        props = {}
        m = kid(meta, "meta")
        for c in kids(m):
            if len(c) == 0 and (c.text or "").strip():
                props[ln(c.tag)] = c.text.strip()
            elif ln(c.tag) == "document-statistic":
                props["statistics"] = simple_attrs(c)
        ob = kid(root, "body")
        body = first(kid(ob, "text"), kid(ob, "spreadsheet"), kid(ob, "presentation"), kid(ob, "drawing"))
        kind = ln(body.tag) if body is not None else "unknown"
        out = {"kind": kind, "properties": props}
        if kind == "text":
            out["blocks"] = self.blocks(body, [])
        elif kind == "spreadsheet":
            out["sheets"] = [self.ods_sheet(t) for t in kids(body, "table")]
            out["defined_names"] = [{"name": at(n, "name"), "value": at(n, "cell-range-address") or at(n, "expression")}
                                    for n in find_all(kid(body, "named-expressions"), "named-range")] + \
                                   [{"name": at(n, "name"), "value": at(n, "expression")} for n in find_all(kid(body, "named-expressions"), "named-expression")]
        elif kind in ("presentation", "drawing"):
            slides = []
            for i, pg in enumerate(kids(body, "page")[:MAX_SLIDES], 1):
                shapes = []
                for fr in kids(pg):
                    if ln(fr.tag) == "notes":
                        continue
                    cls = at(fr, "class")
                    paras = [{"level": 0, "text": self.ptext(p)} for p in find_all(fr, "p")]
                    img = next(find_all(fr, "image"), None)
                    tbl = next(find_all(fr, "table"), None)
                    if tbl is not None:
                        shapes.append({"kind": "table", "name": at(fr, "name"), "rows": [{"cells": [{"text": "\n".join(self.ptext(p) for p in kids(tc, "p"))}
                                       for tc in kids(tr) if ln(tc.tag) == "table-cell"]} for tr in find_rows(tbl)]})
                    elif img is not None and not paras:
                        shapes.append({"kind": "picture", "name": at(fr, "name"), "target": at(img, "href")})
                    else:
                        shapes.append({"kind": "text", "name": at(fr, "name"), "placeholder": {"title": "title", "outline": "body", "subtitle": "subTitle"}.get(cls, cls),
                                       "paragraphs": paras})
                notes = kid(pg, "notes")
                title = next(("\n".join(p["text"] for p in s.get("paragraphs", [])) for s in shapes if s.get("placeholder") == "title"), None)
                slides.append({"number": i, "name": at(pg, "name"), "title": title, "layout": at(pg, "presentation-page-layout-name"),
                               "master": at(pg, "master-page-name"), "shapes": shapes,
                               "notes": self.odp_notes(notes)})
            out["slides"] = slides
        out.update({"notes": self.notes, "annotations": self.annotations, "tracked_changes": self.changes, "images": self.images})
        return out

    def odp_notes(self, notes):
        if notes is None:
            return None
        frames = [f for f in kids(notes, "frame") if at(f, "class") == "notes"] or [notes]  # skip page-number/thumbnail frames
        return "\n".join(self.ptext(p) for f in frames for p in find_all(f, "p")).strip()

    def ods_sheet(self, t):
        cells = []
        r = 0
        hidden = at(t, "display") == "false"
        for tr in find_rows(t):
            rrep = min(int(at(tr, "number-rows-repeated", "1") or 1), MAX_ODF_REPEAT)
            row_cells = []
            col = 0
            for tc in kids(tr):
                if ln(tc.tag) not in ("table-cell", "covered-table-cell"):
                    continue
                crep = min(int(at(tc, "number-columns-repeated", "1") or 1), MAX_ODF_REPEAT)
                vt = at(tc, "value-type")
                txt = "\n".join(self.ptext(p) for p in kids(tc, "p"))
                if vt or txt or at(tc, "formula"):
                    val = {"float": at(tc, "value"), "percentage": at(tc, "value"), "currency": at(tc, "value"), "date": at(tc, "date-value"),
                           "time": at(tc, "time-value"), "boolean": at(tc, "boolean-value"), "string": at(tc, "string-value") or txt}.get(vt, txt)
                    for k in range(crep):
                        d = {"ref": None, "col": col + k, "type": vt or "string", "value": val, "display": txt}
                        if at(tc, "formula"):
                            d["formula_raw"] = at(tc, "formula")
                            d["formula"] = re.sub(r"^(?:[a-z]+:)?=", "", at(tc, "formula"))
                        sp = at(tc, "number-columns-spanned")
                        if sp and sp != "1":
                            d["span"] = [int(at(tc, "number-rows-spanned", "1") or 1), int(sp) if sp.isdigit() else 1]
                        if len(cells) + len(row_cells) < MAX_CELLS:
                            row_cells.append(d)
                col += crep
            for k in range(rrep if row_cells else 1):
                for d in row_cells:
                    if len(cells) >= MAX_CELLS:
                        break
                    cells.append({**d, "ref": f"{col_letters(d['col'])}{r + k + 1}"})
            r += rrep
        for c in cells:
            c.pop("col", None)
        merged = [f"{c['ref']}+{c['span'][0]}x{c['span'][1]}" for c in cells if "span" in c]
        return {"name": at(t, "name"), "state": "hidden" if hidden else "visible", "cells": cells, "merged": merged}


def _itertext_skip(el, depth=0):
    if el.text:
        yield el.text
    for c in el:
        t = ln(c.tag)
        if depth < MAX_DEPTH and t not in ("note", "annotation", "tracked-changes"):
            if t == "s":
                yield " " * min(int(at(c, "c", "1") or 1), 1000)
            elif t == "tab":
                yield "\t"
            elif t == "line-break":
                yield "\n"
            else:
                yield from _itertext_skip(c, depth + 1)
        if c.tail:
            yield c.tail


def find_rows(t, depth=0):
    for c in t:
        n = ln(c.tag)
        if n == "table-row":
            yield c
        elif n in ("table-rows", "table-header-rows", "table-row-group") and depth < MAX_DEPTH:
            yield from find_rows(c, depth + 1)


# ------------------------------------------------------------------ converter

@register
class OfficeConverter:
    id = "office"
    name = "Office document"
    extensions = OOXML_EXT + ODF_EXT
    description = ("Word/Excel/PowerPoint (OOXML) and OpenDocument text/spreadsheet/presentation: document model "
                   "(paragraphs, runs, tables, notes, comments, changes; cells with formats/formulas; slides with notes) + every part kept.")

    def sniff(self, head, path):
        if head[:4] != b"PK\x03\x04":
            return 0.0
        h = head[:65536]
        if b"[Content_Types].xml" in h and (b"word/" in h or b"xl/" in h or b"ppt/" in h):
            return 0.95
        if h[30:38] == b"mimetype" and b"application/vnd.oasis.opendocument." in h[:200]:
            return 0.95
        low = path.lower()
        if low.endswith(OOXML_EXT + ODF_EXT):
            return 0.9  # + extension hint beats plain ZIP; convert() falls back to the ZIP view when it is not one
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        pkg = Package(data, path, rep)
        names = set(pkg.entries)
        kind, main = None, None
        if "[Content_Types].xml" in names:
            pkg.xml("[Content_Types].xml", "content types")
            root_rels = pkg.rels("")
            for r in root_rels.values():
                if r["type"] == "officeDocument" and not r["external"] and r["target"] in names:
                    main = r["target"]
            if main is None:
                for cand in ("word/document.xml", "xl/workbook.xml", "xl/workbook.bin", "ppt/presentation.xml"):
                    if cand in names:
                        main = cand
            if main:
                kind = {"word": "docx", "xl": "xlsx", "ppt": "pptx"}.get(main.split("/", 1)[0])
                if kind == "xlsx" and main.lower().endswith(".bin"):
                    kind = "xlsb"
        elif "mimetype" in names:
            mt = (pkg.read("mimetype") or b"").decode("ascii", "replace").strip()
            if mt.startswith("application/vnd.oasis.opendocument.") and "content.xml" in names:
                kind = {"text": "odt", "spreadsheet": "ods", "presentation": "odp", "graphics": "odg"}.get(mt.rsplit(".", 1)[-1].split("-")[0], "odf")
                rep.source["mimetype"] = mt
        if kind is None:
            from ..registry import get
            zrep = get("zip").convert(data, path, opts)
            zrep.warn("extension suggests an Office document but no Word/Excel/PowerPoint/OpenDocument main part was found; shown as ZIP")
            return zrep
        rep.format_id = kind
        rep.format_name = {"docx": "Word document (DOCX)", "xlsx": "Excel workbook (XLSX)", "pptx": "PowerPoint presentation (PPTX)", "xlsb": "Excel binary workbook (XLSB)",
                           "odt": "OpenDocument text (ODT)", "ods": "OpenDocument spreadsheet (ODS)", "odp": "OpenDocument presentation (ODP)"}.get(kind, f"OpenDocument ({kind})")
        if kind in ("docx", "xlsx", "pptx", "xlsb"):
            props = core_props(pkg)
            if kind == "xlsb":
                from .xlsb import Xlsb
                model = Xlsb(pkg, rep, main).run_all()
            else:
                model = {"docx": Docx, "xlsx": Xlsx, "pptx": Pptx}[kind](pkg, rep, main).run_all()
            mi = pkg.entries[main]
            if pkg.read(main) is None and mi.encrypted:
                rep.warn("main part is encrypted")
        else:
            model = Odf(pkg, rep).run_all(rep.source.get("mimetype"))
            props = {"meta": model.pop("properties")}
            kind = {"text": "odt", "spreadsheet": "ods", "presentation": "odp", "drawing": "odp"}.get(model["kind"], kind)
        if "EncryptedPackage" in names or "encryption" in str(pkg.read("META-INF/manifest.xml") or b"")[:20000]:
            rep.warn("package declares encryption; encrypted parts are kept raw")
        rep.data = {"properties": props, "document": model, "parts": self.parts(pkg, path, opts, rep)}
        rep.summary = self.summary(kind, model, props)
        try:
            md = {"docx": docx_markdown, "odt": docx_markdown}.get(kind)
            model.setdefault("blocks", []) if md else None
            if md:
                model.setdefault("headers_footers", [])
                model.setdefault("footnotes", {})
                model.setdefault("endnotes", {})
                model.setdefault("comments", [])
                if kind == "odt":
                    model["comments"] = [{"id": f"a{i}", **a} for i, a in enumerate(model.get("annotations", []))]
                    for n in model["notes"]:
                        (model["endnotes"] if n.get("class") == "endnote" else model["footnotes"])[n["id"]] = n
                text = md(model)
            elif kind in ("xlsx", "ods", "xlsb"):
                model.setdefault("defined_names", [])
                model.setdefault("charts", [])
                text = xlsx_markdown(model, opts)
            else:
                text = pptx_markdown(model)
        except RecursionError:
            text = "_(document too deeply nested to render)_"
        if len(text) > MAX_MD_CHARS:
            budget.note(rep, "markdown characters per document", MAX_MD_CHARS, kept="full model in JSON")
            text = text[:MAX_MD_CHARS] + "\n\n_(markdown truncated by budget; the JSON has everything)_\n"
        rep.markdown_sections.append(("Document", text))
        pr = props.get("core") or props.get("meta") or {}
        if pr:
            rep.markdown_sections.append(("Properties", table([{"property": k, "value": v} for k, v in pr.items() if not isinstance(v, dict)], opts)))
        rows = [{k: p.get(k) for k in ("name", "size", "role", "detected") if k in p} for p in rep.data["parts"]]
        rep.markdown_sections.append(("Parts", table(rows, opts)))
        rep._md_skip_full = True
        rep.stats["parts_decoded"] = len(pkg.decoded)
        return rep

    def parts(self, pkg, path, opts, rep):
        from .containers import MAX_MEMBERS, convert_child
        out = []
        for i, e in enumerate(pkg.z.entries):
            if i >= MAX_MEMBERS:
                rep.warn(f"only the first {MAX_MEMBERS} of {len(pkg.z.entries)} parts were expanded")
                break
            info = e.info()
            if e.is_dir:
                out.append(info)
                continue
            name = e.name.lstrip("/")
            b = pkg.read(name) if pkg.entries.get(name) is e else pkg.z.read(e)
            if b is None:
                info["raw"] = Blob(pkg.z.raw(e), e.data_offset, e.name, "could not decompress")
            elif name in pkg.decoded:
                info["role"] = pkg.decoded[name]
                info["raw"] = Blob(b, None, name, "decompressed part (decoded into data.document)")
            else:
                child = convert_child(b, f"{path}!/{e.name}", opts)
                info["child"] = len(rep.children)
                info["detected"] = child.format_id
                rep.children.append(child)
            if e.warnings:
                info["warnings"] = list(e.warnings)
                for w in e.warnings:
                    rep.warn(f"{e.name}: {w}")
            out.append(info)
        return out

    def summary(self, kind, m, props):
        core = props.get("core") or props.get("meta") or {}
        s = {"kind": kind}
        for k in ("title", "creator", "lastModifiedBy", "created", "modified", "initial-creator", "creation-date"):
            if core.get(k):
                s[k] = core[k]
        if kind in ("docx", "odt"):
            paras = list(iter_paras(m.get("blocks", [])))
            s.update({"paragraphs": len(paras), "headings": sum(1 for p in paras if p.get("heading")),
                      "tables": sum(1 for b in m.get("blocks", []) if b.get("type") == "table"), "words": sum(len(p["text"].split()) for p in paras),
                      "images": len(m.get("images", [])), "tracked_changes": len(m.get("tracked_changes", [])),
                      "comments": len(m.get("comments", []) or m.get("annotations", [])),
                      "notes": len(m.get("footnotes", {})) + len(m.get("endnotes", {})) + len(m.get("notes", []))})
        elif kind in ("xlsx", "ods", "xlsb"):
            m.setdefault("sheets", [])
            s.update({"sheets": len(m["sheets"]), "hidden_sheets": sum(1 for x in m["sheets"] if x.get("state") != "visible"),
                      "cells": sum(len(x.get("cells", [])) for x in m["sheets"]),
                      "formulas": sum(1 for x in m["sheets"] for c in x.get("cells", []) if c.get("formula")),
                      "defined_names": len(m.get("defined_names", [])), "charts": len(m.get("charts", []))})
        else:
            m.setdefault("slides", [])
            s.update({"slides": len(m["slides"]), "hidden_slides": sum(1 for x in m["slides"] if x.get("hidden")),
                      "with_notes": sum(1 for x in m["slides"] if x.get("notes"))})
        return s
