"""Structured text: JSON, JSON Lines, XML, CSV/TSV, INI/CFG, TOML, YAML.

Lossless: every report carries the full decoded source text (``data.text``) plus
the parsed values. Malformed input is reported with line/column/offset and the
raw text is still emitted. Detection is conservative so binary formats, XFL
documents and q0idmation files keep going to their own converters.
"""
from __future__ import annotations

import configparser
import csv
import datetime as _dt
import io
import json
import math
import os
import re
import statistics
import xml.etree.ElementTree as ET
from collections import Counter, OrderedDict

from .. import budget
from ..core import Report, decode_text
from ..markdown import esc, table
from ..registry import register

try:  # optional
    import yaml as _yaml  # type: ignore
except Exception:  # pragma: no cover - depends on environment
    _yaml = None

MD_TEXT_LIMIT = 200_000
MAX_PATHS = 2000
_BINARY_MAGIC = (b"Q0S\0", b"Q1S\0", b"Q0V\0", b"QVM\0", b"FWS", b"CWS", b"ZWS", b"PK\x03\x04", b"\x89PNG",
                 b"\xd0\xcf\x11\xe0", b"MThd", b"FLhd", b"OggS", b"fLaC", b"ID3", b"RIFF", b"\x1f\x8b", b"GIF8")


# ---------------------------------------------------------------- helpers
def _ext(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def _text(data: bytes):
    """Decode with BOM/UTF-16 awareness. Returns (text, encoding, bom) or None."""
    bom = None
    if data.startswith(b"\xef\xbb\xbf"):
        bom = "utf-8"
    elif data.startswith(b"\xff\xfe"):
        bom = "utf-16-le"
    elif data.startswith(b"\xfe\xff"):
        bom = "utf-16-be"
    t = decode_text(data)
    if t is None:
        return None
    text, enc = t
    if text.startswith("\ufeff"):
        text = text[1:]
    return text, enc, bom


def _head_text(head: bytes, path: str):
    if not head or head.startswith(_BINARY_MAGIC):
        return None
    t = _text(head)
    return t[0] if t else None


def _line_col(text: str, offset: int) -> tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    col = offset - (text.rfind("\n", 0, offset) + 1) + 1
    return line, col


def _offset(text: str, line: int, col: int) -> int:
    pos = 0
    for _ in range(line - 1):
        nxt = text.find("\n", pos)
        if nxt < 0:
            break
        pos = nxt + 1
    return pos + max(col - 1, 0)


def _context(text: str, line: int) -> str:
    lines = text.splitlines()
    return lines[line - 1][:200] if 0 < line <= len(lines) else ""


def _err(rep: Report, conv: str, msg: str, text: str, line=None, col=None, offset=None) -> dict:
    if offset is not None and line is None:
        line, col = _line_col(text, offset)
    if line is not None and offset is None:
        offset = _offset(text, line, col or 1)
    e = {"converter": conv, "error": msg}
    if line is not None:
        e.update({"line": line, "column": col, "offset": offset, "context": _context(text, line)})
        e["error"] = f"{msg} (line {line}, column {col})" if f"line {line}" not in msg else msg
    rep.errors.append(e)
    return e


def _base(rep: Report, text: str, enc: str, bom) -> None:
    rep.summary.update({
        "encoding": enc, "bom": bom, "characters": len(text), "lines": len(text.splitlines()),
        "line_endings": "CRLF" if "\r\n" in text else ("CR" if "\r" in text else "LF"),
    })
    rep.data = {"text": text}
    rep._md_skip_full = True


def _content_section(rep: Report, text: str, lang: str) -> None:
    shown = text if len(text) <= MD_TEXT_LIMIT else text[:MD_TEXT_LIMIT]
    fence = "````" if "```" in shown else "```"
    md = f"{fence}{lang}\n{shown}\n{fence}"
    if len(text) > MD_TEXT_LIMIT:
        md += f"\n\n_… {len(text) - MD_TEXT_LIMIT} more characters (full text in JSON `data.text`)_"
    rep.markdown_sections.append(("Content", md))


def _tname(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "string"
    if isinstance(v, dict):
        return "object"
    if isinstance(v, (list, tuple)):
        return "array"
    if isinstance(v, _dt.datetime):
        return "datetime"
    if isinstance(v, _dt.date):
        return "date"
    if isinstance(v, _dt.time):
        return "time"
    return type(v).__name__


def schema(value, root: str = "$") -> list[dict]:
    """Aggregate key paths ($.a.b[].c) with occurrence counts, types and an example."""
    acc: "OrderedDict[str, dict]" = OrderedDict()

    def walk(v, p, depth):
        e = acc.get(p)
        if e is None:
            if len(acc) >= MAX_PATHS:
                return
            e = acc[p] = {"path": p, "count": 0, "types": Counter(), "example": None}
        e["count"] += 1
        e["types"][_tname(v)] += 1
        if isinstance(v, dict):
            e.setdefault("keys", 0)
            e["keys"] = max(e["keys"], len(v))
            if depth < 64:
                for k, x in v.items():
                    ks = str(k)
                    walk(x, f"{p}.{ks}" if re.fullmatch(r"[A-Za-z_][\w-]*", ks) else f"{p}[{json.dumps(ks, ensure_ascii=False)}]", depth + 1)
        elif isinstance(v, (list, tuple)):
            e["max_len"] = max(e.get("max_len", 0), len(v))
            if depth < 64:
                for x in v:
                    walk(x, p + "[]", depth + 1)
        elif e["example"] is None and v is not None:
            s = v.isoformat() if hasattr(v, "isoformat") else (v if isinstance(v, str) else json.dumps(v))
            e["example"] = s if len(s) <= 60 else s[:57] + "…"

    walk(value, root, 0)
    out = []
    for e in acc.values():
        row = {"path": e["path"], "count": e["count"], "types": ", ".join(f"{t}" if n == e["count"] else f"{t}×{n}" for t, n in e["types"].items())}
        if "keys" in e:
            row["size"] = f"{e['keys']} keys"
        elif "max_len" in e:
            row["size"] = f"≤{e['max_len']} items"
        if e["example"] is not None:
            row["example"] = e["example"]
        out.append(row)
    return out


MAX_NESTING = 200  # deeper JSON/XML trees are kept as text only (recursive walkers + renderers stay bounded)


def _shape(v, text_len: int = 0, max_depth: int = MAX_NESTING):
    """(depth, expanded_nodes, problem) of a parsed value / ElementTree element, iterative and memoised by
    identity so YAML alias bombs (shared sub-trees) and alias cycles are measured without expanding them.
    problem: None, "cycle", "depth" or "expansion" (more expanded nodes than a plain tree of that text could have)."""
    max_nodes = max(2_000_000, 2 * text_len)

    def kids(x):
        if isinstance(x, dict):
            return list(x.values())
        if isinstance(x, (list, tuple)):
            return list(x)
        if isinstance(x, ET.Element):
            return list(x)
        return None
    memo: dict = {}
    onpath: set = set()
    alive = []
    stack = [(v, False)]
    while stack:
        x, done = stack.pop()
        ks = kids(x)
        if ks is None:
            continue
        i = id(x)
        if done:
            d, n = 1, 1
            for k in ks:
                kd, kn = memo.get(id(k), (1, 1)) if kids(k) is not None else (1, 1)
                d = max(d, kd + 1)
                n += kn
            memo[i] = (d, n)
            onpath.discard(i)
            if d > max_depth:
                return d, n, "depth"
            if n > max_nodes:
                return d, n, "expansion"
            continue
        if i in memo:
            continue
        if i in onpath:
            return len(onpath), len(memo), "cycle"
        onpath.add(i)
        alive.append(x)
        stack.append((x, True))
        if len(onpath) > max_depth:
            return len(onpath), len(memo), "depth"
        for k in ks:
            if kids(k) is not None and id(k) not in memo:
                stack.append((k, False))
    d, n = memo.get(id(v), (1, 1))
    return d, n, None


def _too_deep(rep, kind: str, text: str, lang: str, depth=None, problem: str = "depth") -> Report:
    what = {"depth": f"{kind} nesting depth", "cycle": f"{kind} alias cycle (self-referencing value)",
            "expansion": f"{kind} expanded size (alias/reference amplification)"}[problem]
    limit = MAX_NESTING if problem == "depth" else "acyclic" if problem == "cycle" else max(2_000_000, 2 * len(text))
    budget.note(rep, what, limit, **({"measured": depth} if depth else {}), kept="full text in data.text; tree not built")
    rep.summary["valid"] = rep.summary.get("valid", None)
    _content_section(rep, text, lang)
    return rep


def _tagged(v):
    """Make TOML/YAML values JSON-safe while keeping their type (datetimes tagged)."""
    if isinstance(v, dict):
        return {str(k): _tagged(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_tagged(x) for x in v]
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return {"$type": _tname(v), "value": v.isoformat()}
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return {"$type": "float", "value": repr(v)}
    if isinstance(v, (bytes, bytearray)):
        return bytes(v)
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return {"$type": type(v).__name__, "value": repr(v)}


def _schema_section(rep: Report, rows: list[dict], opts, title="Structure (key paths)") -> None:
    if rows:
        note = f"\n\n_schema truncated at {MAX_PATHS} paths_" if len(rows) >= MAX_PATHS else ""
        rep.markdown_sections.append((title, table(rows, opts) + note))


class _Base:
    extensions: tuple = ()

    def _start(self, data, path):
        rep = Report(self.id, self.name)
        t = _text(data)
        if t is None:
            rep.warn("not decodable as text; kept as raw bytes")
            rep.unparsed.append(data)
            return rep, None
        _base(rep, *t)
        return rep, t[0]


# ---------------------------------------------------------------- JSON
def _json_pairs(dups: list):
    def hook(pairs):
        d = {}
        for k, v in pairs:
            if k in d:
                dups.append(k)
            d[k] = v
        return d
    return hook


def _looks_json(txt: str) -> bool:
    s = txt.lstrip()
    return bool(s) and s[0] in "{[" and bool(re.match(r'[\[{]\s*(["{\[\]}\-0-9tfn]|$)', s))


@register
class JsonConverter(_Base):
    id = "json"
    name = "JSON"
    extensions = (".json", ".geojson", ".webmanifest", ".har", ".ipynb", ".jsonc", ".json5", ".babelrc")
    description = "JSON document: parsed values, schema of key paths, duplicate keys, error position; full text kept."

    def sniff(self, head, path):
        txt = _head_text(head, path)
        if txt is None:
            return 0.0
        if not _looks_json(txt):
            return 0.2 if _ext(path) in self.extensions else 0.0
        if len(head) < 65536:
            try:
                json.loads(txt)
                return 0.75
            except (ValueError, RecursionError):
                pass
        return 0.5

    def convert(self, data, path, opts):
        rep, text = self._start(data, path)
        if text is None:
            return rep
        dups: list = []
        try:
            value = json.loads(text, object_pairs_hook=_json_pairs(dups))
        except RecursionError:
            rep.summary["valid"] = None
            return _too_deep(rep, "JSON", text, "json")
        except json.JSONDecodeError as e:
            rep.summary["valid"] = False
            _err(rep, self.id, f"JSON syntax error: {e.msg}", text, e.lineno, e.colno, e.pos)
            _content_section(rep, text, "json")
            return rep
        rep.summary["valid"] = True
        dep, _, prob = _shape(value, len(text))
        if prob:
            return _too_deep(rep, "JSON", text, "json", dep, prob)
        rep.summary["root_type"] = _tname(value)
        if isinstance(value, dict):
            rep.summary["top_level_keys"] = list(value)[:200]
        elif isinstance(value, list):
            rep.summary["items"] = len(value)
        if dups:
            rep.warn(f"duplicate object keys (last value wins in data.value; all kept in data.text): {sorted(set(map(str, dups)))[:50]}")
        rep.data["value"] = _tagged(value)
        sch = schema(value)
        rep.summary["key_paths"] = len(sch)
        _schema_section(rep, sch, opts)
        _content_section(rep, text, "json")
        return rep


@register
class JsonLinesConverter(_Base):
    id = "jsonl"
    name = "JSON Lines / NDJSON"
    extensions = (".jsonl", ".ndjson", ".jsonlines", ".ldjson")
    description = "One JSON value per line: every record parsed (line numbers kept), merged schema, bad lines reported."

    def sniff(self, head, path):
        txt = _head_text(head, path)
        if txt is None:
            return 0.0
        lines = [l for l in txt.splitlines() if l.strip()]
        if len(head) >= 65536 and lines:
            lines = lines[:-1]  # last line may be cut
        if len(lines) < 2 or not all(l.lstrip()[:1] in "{[" for l in lines[:50]):
            return 0.3 if _ext(path) in self.extensions else 0.0
        ok = 0
        for l in lines[:50]:
            try:
                json.loads(l)
                ok += 1
            except (ValueError, RecursionError):
                pass
        if ok == min(len(lines), 50):
            try:  # a single multi-line JSON document is JSON, not JSONL
                json.loads(txt)
                return 0.0
            except (ValueError, RecursionError):
                return 0.8
        return 0.3 if _ext(path) in self.extensions else 0.0

    def convert(self, data, path, opts):
        rep, text = self._start(data, path)
        if text is None:
            return rep
        records, bad = [], 0
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                val = json.loads(line)
                if _shape(val, len(line))[2]:
                    raise RecursionError
                records.append({"line": n, "value": val})
            except RecursionError:
                bad += 1
                budget.note(rep, "JSON nesting depth", MAX_NESTING, line=n, kept="line text as raw")
                records.append({"line": n, "error": "nesting deeper than the budget", "raw": line})
            except json.JSONDecodeError as e:
                bad += 1
                _err(rep, self.id, f"JSON syntax error: {e.msg}", text, n, e.colno)
                records.append({"line": n, "error": e.msg, "raw": line})
        types = Counter(_tname(r["value"]) for r in records if "value" in r)
        rep.summary.update({"records": len(records), "valid_records": len(records) - bad, "invalid_records": bad,
                            "record_types": dict(types)})
        rep.data["records"] = [{**r, "value": _tagged(r["value"])} if "value" in r else r for r in records]
        sch = schema([r["value"] for r in records if "value" in r], "$records")
        rep.summary["key_paths"] = len(sch)
        _schema_section(rep, sch, opts, "Merged record schema")
        _content_section(rep, text, "json")
        return rep


# ---------------------------------------------------------------- XML
_XML_DECL = re.compile(rb'^\s*<\?xml[^>]*encoding\s*=\s*["\']([A-Za-z0-9._-]+)["\']')
_XFL_MARKERS = (b"<DOMDocument", b"<DOMSymbolItem", b"ns.adobe.com/xfl", b"<DOMTimeline", b"<publishProfiles", b"<flash_profiles")


def _el(e) -> dict:
    if e.tag is ET.Comment:
        d = {"comment": e.text}
    elif e.tag is ET.ProcessingInstruction:
        d = {"pi": e.text}
    else:
        d = {"tag": e.tag}
        if e.attrib:
            d["attrib"] = dict(e.attrib)
        if e.text is not None and (e.text.strip() or len(e)):
            d["text"] = e.text
        elif e.text:
            d["text"] = e.text
        kids = [_el(c) for c in e]
        if kids:
            d["children"] = kids
    if e.tail is not None:
        d["tail"] = e.tail
    return d


@register
class XmlConverter(_Base):
    id = "xml"
    name = "XML"
    extensions = (".xml", ".svg", ".xsd", ".xsl", ".xslt", ".rss", ".atom", ".plist", ".kml", ".gpx", ".xhtml",
                  ".csproj", ".vcxproj", ".resx", ".config", ".manifest", ".wsdl", ".dae", ".musicxml", ".xaml")
    description = "Generic XML: element tree (tags, attributes, text, tails, comments, PIs), namespaces, tag statistics, error position."

    def sniff(self, head, path):
        if _ext(path) in (".xfl", ".fla") or any(m in head[:4096] for m in _XFL_MARKERS):
            return 0.0  # XFL documents belong to the FLA converter
        txt = _head_text(head, path)
        if txt is None:
            return 0.0
        s = txt.lstrip()
        if s.startswith("<?xml"):
            return 0.7
        if re.match(r"<(!--|!DOCTYPE\s+(?!html)|[A-Za-z_][\w.:-]*[\s/>])", s):
            if re.match(r"<!DOCTYPE\s+html|<html", s, re.I) and _ext(path) not in (".xhtml", ".xml"):
                return 0.0
            return 0.45
        return 0.0

    def convert(self, data, path, opts):
        rep, text = self._start(data, path)
        if text is None:
            return rep
        m = _XML_DECL.match(data.lstrip(b"\xef\xbb\xbf")) if not rep.summary["encoding"].startswith("utf-16") else None
        if m:
            declared = m.group(1).decode("ascii")
            rep.summary["declared_encoding"] = declared
            if declared.lower().replace("_", "-") not in ("utf-8", "utf8", "us-ascii", "ascii") and rep.summary["encoding"] != "utf-8-sig":
                try:
                    text = data.decode(declared)
                    rep.data["text"] = text
                    rep.summary["encoding"] = declared
                    rep.summary["characters"] = len(text)
                except (LookupError, UnicodeDecodeError):
                    rep.warn(f"declared encoding {declared!r} could not decode the file")
        body = re.sub(r'^(\s*<\?xml[^>]*?)\s+encoding\s*=\s*["\'][^"\']*["\']', r"\1", text, count=1)
        nsmap: list = []
        try:
            parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
            for ev, obj in ET.iterparse(io.StringIO(body), events=("start-ns",)):
                nsmap.append({"prefix": obj[0], "uri": obj[1]})
            parser.feed(body)
            root = parser.close()
        except ET.ParseError as e:
            line, col = e.position
            rep.summary["well_formed"] = False
            _err(rep, self.id, f"XML not well-formed: {e}", text, line, col + 1)
            _content_section(rep, text, "xml")
            return rep
        rep.summary["well_formed"] = True
        dep, _, prob = _shape(root, len(text))
        if prob:
            return _too_deep(rep, "XML element", text, "xml", dep, prob)
        doctype = re.search(r"<!DOCTYPE[^>\[]*(\[.*?\])?\s*>", text, re.S)
        if doctype:
            rep.summary["doctype"] = doctype.group(0)[:500]
            if "<!ENTITY" in doctype.group(0):
                rep.warn("internal DTD entities present; expanded values in tree, declarations kept in data.text")
        tags, attrs, depth_max, n = Counter(), Counter(), 0, 0
        paths: "OrderedDict[str, int]" = OrderedDict()

        def walk(e, p, d):
            nonlocal depth_max, n
            if not isinstance(e.tag, str):
                return
            n += 1
            depth_max = max(depth_max, d)
            tags[e.tag] += 1
            for a in e.attrib:
                attrs[a] += 1
            q = f"{p}/{e.tag}"
            if q in paths or len(paths) < MAX_PATHS:
                paths[q] = paths.get(q, 0) + 1
            for c in e:
                walk(c, q, d + 1)

        walk(root, "", 1)
        rep.summary.update({"root": root.tag, "elements": n, "max_depth": depth_max, "distinct_tags": len(tags),
                            "attributes": sum(attrs.values())})
        if nsmap:
            rep.summary["namespaces"] = nsmap
        # prolog/epilog comments and PIs outside the root are kept in data.text
        rep.data["root"] = _el(root)
        rep.data["tag_counts"] = dict(tags.most_common())
        rep.markdown_sections.append(("Element paths", table([{"path": p, "count": c} for p, c in paths.items()], opts)))
        if attrs:
            rep.markdown_sections.append(("Attribute names", table([{"attribute": a, "count": c} for a, c in attrs.most_common()], opts)))
        _content_section(rep, text, "xml")
        return rep


# ---------------------------------------------------------------- CSV / TSV
_INT = re.compile(r"[+-]?\d+\Z")
_FLOAT = re.compile(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?\Z")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?\Z")
_BOOL = {"true", "false", "yes", "no"}


def _cell_type(v: str) -> str:
    s = v.strip()
    if not s:
        return "empty"
    if _INT.match(s):
        return "int"
    if _FLOAT.match(s):
        return "float"
    if s.lower() in _BOOL:
        return "bool"
    if _DATE.match(s):
        return "date"
    return "string"


def _column_stats(name: str, vals: list[str]) -> dict:
    types = Counter(_cell_type(v) for v in vals)
    ne = [t for t in types if t != "empty"]
    if not ne:
        t = "empty"
    elif set(ne) <= {"int"}:
        t = "int"
    elif set(ne) <= {"int", "float"}:
        t = "float"
    elif len(ne) == 1:
        t = ne[0]
    else:
        t = "mixed(" + ",".join(sorted(ne)) + ")"
    st = {"column": name, "type": t, "non_empty": len(vals) - types.get("empty", 0), "empty": types.get("empty", 0),
          "unique": len(set(vals))}
    if t in ("int", "float"):
        nums = [float(v) for v in vals if v.strip()]
        st.update({"min": min(nums), "max": max(nums), "mean": round(statistics.fmean(nums), 6)})
        if t == "int":
            st["min"], st["max"] = int(st["min"]), int(st["max"])
    else:
        ne_vals = [v for v in vals if v.strip()]
        if ne_vals:
            st["min_len"] = min(map(len, ne_vals))
            st["max_len"] = max(map(len, ne_vals))
            top = Counter(ne_vals).most_common(3)
            st["top"] = ", ".join(f"{v[:30]}×{c}" for v, c in top)
    return st


@register
class CsvConverter(_Base):
    id = "csv"
    name = "CSV / TSV"
    extensions = (".csv", ".tsv", ".tab", ".psv")
    description = "Delimited text: dialect sniffing, header detection, every row kept, per-column type and statistics."

    def sniff(self, head, path):
        if _ext(path) not in self.extensions:
            return 0.0  # content alone is too ambiguous (would steal plain text)
        return 0.6 if _head_text(head, path) is not None else 0.0

    def convert(self, data, path, opts):
        rep, text = self._start(data, path)
        if text is None:
            return rep
        sample = text[:65536]
        ext = _ext(path)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|:")
            sniffed = True
        except csv.Error:
            dialect, sniffed = (csv.excel_tab if ext in (".tsv", ".tab") else csv.excel), False
            if ext == ".psv":
                class _P(csv.excel):
                    delimiter = "|"
                dialect = _P
        if ext in (".tsv", ".tab") and dialect.delimiter != "\t" and "\t" in sample:
            dialect, sniffed = csv.excel_tab, False
        try:
            has_header = csv.Sniffer().has_header(sample) if sample.strip() else False
        except csv.Error:
            has_header = False
        rows: list = []
        try:
            rows = list(csv.reader(io.StringIO(text, newline=""), dialect, strict=True))
        except csv.Error as e:
            m = re.search(r"line (\d+)", str(e))
            r = csv.reader(io.StringIO(text, newline=""), dialect)
            try:
                rows = list(r)
            except csv.Error:
                rows = []
            ln = None
            # find the physical line of the failing record
            try:
                rr = csv.reader(io.StringIO(text, newline=""), dialect, strict=True)
                for _ in rr:
                    pass
            except csv.Error:
                ln = rr.line_num
            _err(rep, self.id, f"CSV error: {e}", text, ln or (int(m.group(1)) if m else 1), 1)
            if not rows:
                _content_section(rep, text, "csv")
                return rep
        rep.summary["dialect"] = {"delimiter": dialect.delimiter, "quotechar": dialect.quotechar,
                                  "doublequote": dialect.doublequote, "escapechar": dialect.escapechar,
                                  "skipinitialspace": dialect.skipinitialspace, "sniffed": sniffed}
        header = rows[0] if has_header and rows else None
        body = rows[1:] if header else rows
        widths = Counter(len(r) for r in rows)
        ncols = max(widths) if widths else 0
        names = list(header) + [f"col{i + 1}" for i in range(len(header), ncols)] if header else [f"col{i + 1}" for i in range(ncols)]
        rep.summary.update({"has_header": bool(header), "rows": len(body), "columns": ncols, "header": header})
        if len(widths) > 1:
            ragged = [i + 1 for i, r in enumerate(rows) if len(r) != widths.most_common(1)[0][0]][:50]
            rep.warn(f"ragged rows: row widths {dict(widths)}; first odd records (1-based): {ragged}")
        cols = [_column_stats(names[i], [r[i] if i < len(r) else "" for r in body]) for i in range(ncols)]
        rep.data.update({"header": header, "rows": body, "columns": cols})
        rep.markdown_sections.append(("Columns", table(cols, opts)))
        rep.markdown_sections.append(("Rows", table([dict(zip(names, r)) | ({"_extra": r[len(names):]} if len(r) > len(names) else {}) for r in body], opts)))
        return rep


# ---------------------------------------------------------------- INI / CFG
_INI_HDR = re.compile(r"^\s*\[[^\]\n]+\]\s*$", re.M)
_INI_KV = re.compile(r"^\s*[^#;=\s\[][^=\n]*\s*[=:]", re.M)


def _ini_parser():
    p = configparser.ConfigParser(interpolation=None, strict=True, allow_no_value=True, delimiters=("=", ":"),
                                  comment_prefixes=("#", ";"), inline_comment_prefixes=None, default_section="\0none")
    p.optionxform = str
    return p


@register
class IniConverter(_Base):
    id = "ini"
    name = "INI / CFG"
    extensions = (".ini", ".cfg", ".conf", ".inf", ".desktop", ".properties", ".url", ".reg", ".editorconfig", ".gitconfig")
    description = "INI-style config: sections and keys in order (case kept), duplicates and parse errors with line numbers."

    def sniff(self, head, path):
        txt = _head_text(head, path)
        if txt is None:
            return 0.0
        ext = _ext(path)
        if ext in self.extensions or os.path.basename(path) in (".editorconfig", ".gitconfig"):
            return 0.6
        s = txt.lstrip()
        if s.startswith("[") and _INI_HDR.match(s) and len(_INI_KV.findall(txt[:20000])) >= 2 and not _looks_json(s):
            if ext in (".toml",):
                return 0.0
            return 0.35
        return 0.0

    def convert(self, data, path, opts):
        rep, text = self._start(data, path)
        if text is None:
            return rep
        src = text
        root_prefix = False
        first = next((l for l in text.splitlines() if l.strip() and not l.lstrip().startswith(("#", ";"))), "")
        if first and not first.lstrip().startswith("["):
            src = "[\0root]\n" + text
            root_prefix = True
        p = _ini_parser()
        try:
            p.read_string(src)
        except configparser.Error as e:
            ln = getattr(e, "lineno", None)
            if ln is None and getattr(e, "errors", None):
                ln = e.errors[0][0]
            if ln and root_prefix:
                ln -= 1
            _err(rep, self.id, f"INI parse issue: {type(e).__name__}: {str(e).splitlines()[0]}", text, ln or 1, 1)
            p = _ini_parser()
            p._strict = False  # tolerant re-read: later duplicate wins, all text kept
            try:
                p.read_string(src)
            except configparser.Error:
                pass
        sections = []
        for s in p.sections():
            name = "(no section)" if s == "\0root" else s
            items = [{"key": k, "value": v} for k, v in p.items(s, raw=True)]
            sections.append({"section": name, "keys": items})
        comments = sum(1 for l in text.splitlines() if l.lstrip().startswith(("#", ";")))
        rep.summary.update({"sections": len(sections), "keys": sum(len(s["keys"]) for s in sections), "comment_lines": comments})
        rep.data["sections"] = sections
        rep.markdown_sections.append(("Sections", table([{"section": s["section"], "keys": len(s["keys"])} for s in sections], opts)))
        flat = [{"section": s["section"], "key": i["key"], "value": i["value"]} for s in sections for i in s["keys"]]
        if flat:
            rep.markdown_sections.append(("Keys", table(flat, opts)))
        _content_section(rep, text, "ini")
        return rep


# ---------------------------------------------------------------- TOML
@register
class TomlConverter(_Base):
    id = "toml"
    name = "TOML"
    extensions = (".toml",)
    description = "TOML via tomllib: typed values (datetimes tagged), tables/arrays schema, error position."

    def sniff(self, head, path):
        txt = _head_text(head, path)
        if txt is None:
            return 0.0
        if _ext(path) == ".toml" or os.path.basename(path) in ("Cargo.lock", "Pipfile", "poetry.lock"):
            return 0.6
        return 0.0

    def convert(self, data, path, opts):
        import tomllib
        rep, text = self._start(data, path)
        if text is None:
            return rep
        try:
            value = tomllib.loads(text)
            dep, _, prob = _shape(value, len(text))
            if prob:
                return _too_deep(rep, "TOML", text, "toml", dep, prob)
        except RecursionError:
            return _too_deep(rep, "TOML", text, "toml")
        except tomllib.TOMLDecodeError as e:
            rep.summary["valid"] = False
            ln, col = getattr(e, "lineno", None), getattr(e, "colno", None)
            m = re.search(r"at line (\d+), column (\d+)", str(e))
            if ln is None and m:
                ln, col = int(m.group(1)), int(m.group(2))
            _err(rep, self.id, f"TOML error: {getattr(e, 'msg', str(e))}", text, ln, col)
            _content_section(rep, text, "toml")
            return rep
        rep.summary["valid"] = True
        rep.summary["top_level_keys"] = list(value)[:200]
        rep.data["value"] = _tagged(value)
        sch = schema(value)
        rep.summary["key_paths"] = len(sch)
        _schema_section(rep, sch, opts)
        _content_section(rep, text, "toml")
        return rep


# ---------------------------------------------------------------- YAML
_YAML_KEY = re.compile(r"^(?P<indent> *)(?P<dash>- +)?(?P<key>[^\s#:'\"\-][^:#\n]*?|'[^']*'|\"[^\"]*\")\s*:(\s|$)", re.M)


def yaml_outline(text: str) -> dict:
    """Parser-free outline: documents and an indentation-based key tree (values kept as text in data.text)."""
    docs = 1 + len(re.findall(r"^---(\s|$)", text, re.M)) - (1 if text.lstrip().startswith("---") else 0)
    keys, stack = [], []
    for m in _YAML_KEY.finditer(text):
        ind = len(m.group("indent")) + (len(m.group("dash")) if m.group("dash") else 0)
        while stack and stack[-1][0] >= ind:
            stack.pop()
        k = m.group("key").strip().strip("'\"")
        path = ".".join([s[1] for s in stack] + [k])
        stack.append((ind, k))
        keys.append({"line": text.count("\n", 0, m.start()) + 1, "path": path})
    return {"documents": max(docs, 1), "keys": keys}


@register
class YamlConverter(_Base):
    id = "yaml"
    name = "YAML"
    extensions = (".yaml", ".yml")
    description = "YAML: parsed with PyYAML safe loader when installed, otherwise a key outline; full text always kept."

    def sniff(self, head, path):
        txt = _head_text(head, path)
        if txt is None:
            return 0.0
        if _ext(path) in self.extensions:
            return 0.6  # + ext bonus beats keyword-based text sniffers
        if txt.startswith("%YAML"):
            return 0.6
        return 0.0

    def convert(self, data, path, opts):
        rep, text = self._start(data, path)
        if text is None:
            return rep
        rep.summary["parser"] = "PyYAML safe_load_all" if _yaml else "outline only (PyYAML not installed)"
        if _yaml is not None:
            try:
                try:
                    docs = list(_yaml.safe_load_all(text))
                except RecursionError:
                    return _too_deep(rep, "YAML", text, "yaml")
                dep, _, prob = _shape(docs, len(text))
                if prob:
                    rep.summary.update({"valid": True, "documents": len(docs)})
                    return _too_deep(rep, "YAML", text, "yaml", dep, prob)
                rep.summary.update({"valid": True, "documents": len(docs)})
                rep.data["documents"] = [_tagged(d) for d in docs]
                sch = schema(docs[0] if len(docs) == 1 else docs, "$" if len(docs) == 1 else "$docs")
                rep.summary["key_paths"] = len(sch)
                _schema_section(rep, sch, opts)
                _content_section(rep, text, "yaml")
                return rep
            except _yaml.YAMLError as e:
                mark = getattr(e, "problem_mark", None)
                rep.summary["valid"] = False
                _err(rep, self.id, f"YAML error: {str(e).splitlines()[0]}", text,
                     mark.line + 1 if mark else None, mark.column + 1 if mark else None)
        o = yaml_outline(text)
        rep.summary.setdefault("documents", o["documents"])
        rep.summary["keys_found"] = len(o["keys"])
        rep.data["outline"] = o
        if o["keys"]:
            rep.markdown_sections.append(("Key outline", table(o["keys"][:MAX_PATHS], opts)))
        _content_section(rep, text, "yaml")
        return rep
