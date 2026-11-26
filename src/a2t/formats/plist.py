"""Apple property lists: binary (bplist00), XML, and OpenStep text (.strings).

Binary: header, trailer (offset int size, object ref size, object count, top object, offset
table offset) validated, offset table checked (every offset inside the object area), every
object decoded (null, bool, fill, int incl. 128-bit, real 32/64, date, data, ASCII / UTF-16 /
UTF-8 strings, UID, array, set, ordered set, dict). Cycles, bad refs and overlapping or
truncated objects become warnings, never crashes; objects not reachable from the top object
are still decoded and listed; bytes no object explains are kept as raw blobs with offsets.
XML: own ElementTree walk (dict/array/string/integer/real/true/false/date/data), the source
text is kept verbatim. Text: OpenStep syntax ({ k = v; }, ( a, b ), <hex>, quoted/unquoted
strings with escapes, comments) incl. brace-less .strings files (UTF-8 / UTF-16).

Python value model (equal to what ``plistlib.loads`` returns for everything plistlib can
read): dict, list, str, int, float, bool, bytes, :class:`PDate` (a datetime with the raw
seconds kept), ``plistlib.UID``, plus :class:`PSet` (set / ordered set), None (bplist null)
and :data:`FILL`. ``to_json`` turns that into typed JSON (``{"$date": ...}``, ``{"$uid": n}``,
``{"$set": [...]}``, data as blobs).

NSKeyedArchiver archives ($archiver / $objects / $top) get an extra summary (class names).
"""
from __future__ import annotations

import base64
import datetime as _dt
import math
import plistlib
import re
import struct
import xml.etree.ElementTree as ET

from ..core import Blob, Coverage, Report
from ..registry import register

EPOCH_2001 = _dt.datetime(2001, 1, 1)
MAX_DEPTH = 200  # obj()/decode_at() recurse 2 frames per level: stay far below Python's recursion limit
# expanded JSON nodes before shared sub-objects (bplist object references used many times = alias bomb) are
# emitted as references instead of being expanded again
MAX_EXPANDED = 2_000_000


class PlistError(ValueError):
    pass


class PDate(_dt.datetime):
    """datetime that also remembers the stored value (seconds since 2001 or XML text)."""

    raw = None

    @classmethod
    def from_seconds(cls, secs: float):
        d = EPOCH_2001 + _dt.timedelta(seconds=secs)
        o = cls(d.year, d.month, d.day, d.hour, d.minute, d.second, d.microsecond)
        o.raw = secs
        return o


class BadDate:
    """A date value that does not fit a Python datetime (kept as stored)."""

    def __init__(self, raw):
        self.raw = raw

    def __repr__(self):
        return f"BadDate({self.raw!r})"


class PSet(list):
    """bplist set (0xC) or ordered set (0xB); a list subclass so order is kept."""

    def __init__(self, items=(), ordered=False):
        super().__init__(items)
        self.ordered = ordered


class _Fill:
    def __repr__(self):
        return "FILL"


FILL = _Fill()


def to_json(v, depth=0, _st=None):
    """Typed JSON for a plist value (lossless for every type). Shared containers (a bplist object referenced
    from several places) are expanded at every use until MAX_EXPANDED nodes were written; after that a repeated
    container becomes {"$shared": n, "note": ...} (n = order of first expansion) so a DAG of 40 objects that
    expands to 2^40 nodes stays linear. ``to_json.last_budget_hit`` tells whether that happened."""
    if _st is None:
        _st = {"n": 0, "seen": {}, "hit": False}
        out = to_json(v, depth, _st)
        to_json.last_budget_hit = _st["hit"]
        return out
    _st["n"] += 1
    if isinstance(v, (list, dict, PSet)):
        k = id(v)
        if k in _st["seen"] and _st["n"] > MAX_EXPANDED:
            _st["hit"] = True
            return {"$shared": _st["seen"][k], "note": "same object as an earlier occurrence; not expanded again (expansion budget)"}
        _st["seen"].setdefault(k, len(_st["seen"]))
    if depth > MAX_DEPTH:
        return {"$error": "too deep"}
    if isinstance(v, bool) or v is None or isinstance(v, (int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else {"$real": repr(v)}
    if isinstance(v, PDate):
        out = {"$date": v.isoformat() + "Z"}
        if v.raw is not None:
            out["raw"] = v.raw
        return out
    if isinstance(v, _dt.datetime):
        return {"$date": v.isoformat() + "Z"}
    if isinstance(v, BadDate):
        return {"$date": None, "raw": v.raw}
    if isinstance(v, plistlib.UID):
        return {"$uid": v.data}
    if isinstance(v, (bytes, bytearray)):
        return Blob(bytes(v))
    if isinstance(v, PSet):
        return {"$ordered_set" if v.ordered else "$set": [to_json(x, depth + 1, _st) for x in v]}
    if isinstance(v, list):
        return [to_json(x, depth + 1, _st) for x in v]
    if isinstance(v, dict):
        if all(isinstance(k, str) for k in v):
            return {k: to_json(x, depth + 1, _st) for k, x in v.items()}
        return {"$dict_pairs": [[to_json(k, depth + 1, _st), to_json(x, depth + 1, _st)] for k, x in v.items()]}
    if v is FILL:
        return {"$fill": True}
    if isinstance(v, _Ref):
        return {"$ref": v.ref, "note": v.note}
    return repr(v)


class _Ref:
    def __init__(self, ref, note):
        self.ref, self.note = ref, note

    def __repr__(self):
        return f"_Ref({self.ref}, {self.note!r})"


class _HKey:
    """Wrapper for unhashable dict keys (an array used as a key in a damaged file)."""

    def __init__(self, v):
        self.v = v

    def __repr__(self):
        return repr(self.v)


# ------------------------------------------------------------------------------- binary
MARKERS = {0x0: "simple", 0x1: "int", 0x2: "real", 0x3: "date", 0x4: "data", 0x5: "ascii", 0x6: "utf16", 0x7: "utf8",
           0x8: "uid", 0xA: "array", 0xB: "ordset", 0xC: "set", 0xD: "dict"}


def parse_bplist(data: bytes) -> dict:
    """Decode a bplist00 buffer. Returns {value, trailer, objects, warnings, coverage, ...}.

    Raises PlistError only when there is no usable trailer / top object."""
    if len(data) < 8 + 32 or not data.startswith(b"bplist"):
        raise PlistError("too short for a binary plist" if data.startswith(b"bplist") else "not a binary plist")
    version = data[6:8].decode("latin-1")
    if version != "00":
        raise PlistError(f"binary plist version {version!r} not supported (only bplist00)")
    warnings: list = []
    tr = data[-32:]
    _unused, sort_ver, osz, rsz, nobj, top, otoff = struct.unpack(">5sBBBQQQ", tr)
    trailer = {"offset": len(data) - 32, "sort_version": sort_ver, "offset_int_size": osz, "object_ref_size": rsz,
               "num_objects": nobj, "top_object": top, "offset_table_offset": otoff}
    if _unused.strip(b"\0"):
        warnings.append(f"trailer unused bytes not zero: {_unused.hex()}")
    if osz not in (1, 2, 4, 8) or rsz not in (1, 2, 4, 8):
        raise PlistError(f"bad trailer: offset_int_size={osz} object_ref_size={rsz}")
    trailer_off = len(data) - 32
    if nobj == 0 or top >= nobj:
        raise PlistError(f"bad trailer: top object {top} / {nobj} objects")
    if otoff < 8 or otoff + nobj * osz > trailer_off:
        raise PlistError(f"offset table ({nobj}x{osz} bytes @ {otoff}) does not fit before the trailer @ {trailer_off}")
    cov = Coverage(len(data))
    cov.mark(0, 8, "header")
    cov.mark(otoff, nobj * osz, "offset table")
    cov.mark(trailer_off, 32, "trailer")
    if otoff + nobj * osz < trailer_off:
        warnings.append(f"{trailer_off - otoff - nobj * osz} bytes between offset table and trailer")
    offsets = [int.from_bytes(data[otoff + i * osz:otoff + (i + 1) * osz], "big") for i in range(nobj)]
    bad = [i for i, o in enumerate(offsets) if not 8 <= o < otoff]
    if bad:
        warnings.append(f"{len(bad)} offset table entries point outside the object area (first: object {bad[0]} -> {offsets[bad[0]]})")
    if rsz < 8 and nobj > (1 << (8 * rsz)):
        warnings.append(f"{nobj} objects cannot all be addressed with {rsz}-byte refs")
    end_limit = otoff
    memo: dict = {}
    spans: dict = {}
    kinds: dict = {}
    stack: set = set()

    def read_int_obj(p):
        """Extended count: an int object following a 0xXF marker. Returns (value, new_pos)."""
        if p >= end_limit:
            raise PlistError(f"count int truncated at {p}")
        m = data[p]
        if m >> 4 != 1:
            raise PlistError(f"expected int object for count at {p}, got marker 0x{m:02x}")
        n = 1 << (m & 0xF)
        if p + 1 + n > end_limit:
            raise PlistError(f"count int truncated at {p}")
        return int.from_bytes(data[p + 1:p + 1 + n], "big"), p + 1 + n

    def count_at(p, low):
        if low != 0xF:
            return low, p + 1
        return read_int_obj(p + 1)

    def refs(p, n):
        if p + n * rsz > end_limit:
            raise PlistError(f"object refs ({n}x{rsz}) truncated at {p}")
        return [int.from_bytes(data[p + i * rsz:p + (i + 1) * rsz], "big") for i in range(n)], p + n * rsz

    def obj(ref, depth):
        if ref in memo:
            return memo[ref]
        if ref >= nobj:
            warnings.append(f"reference to object {ref} >= object count {nobj}")
            return _Ref(ref, "out of range")
        if ref in stack:
            warnings.append(f"cycle: object {ref} contains itself")
            return _Ref(ref, "cycle")
        if depth > MAX_DEPTH:
            warnings.append(f"nesting deeper than {MAX_DEPTH} at object {ref}")
            return _Ref(ref, "too deep")
        p = offsets[ref]
        if not 8 <= p < end_limit:
            return _Ref(ref, f"offset {p} outside object area")
        stack.add(ref)
        try:
            v, end, kind = decode_at(p, depth)
        except PlistError as e:
            warnings.append(f"object {ref} @ {p}: {e}")
            v, end, kind = _Ref(ref, str(e)), p + 1, "invalid"
        finally:
            stack.discard(ref)
        memo[ref] = v
        spans[ref] = (p, end)
        kinds[ref] = kind
        cov.mark(p, end - p, f"object {ref}")
        return v

    def decode_at(p, depth):
        m = data[p]
        hi, lo = m >> 4, m & 0xF
        if hi == 0:
            if m == 0x00:
                return None, p + 1, "null"
            if m == 0x08:
                return False, p + 1, "bool"
            if m == 0x09:
                return True, p + 1, "bool"
            if m == 0x0F:
                return FILL, p + 1, "fill"
            raise PlistError(f"unknown simple marker 0x{m:02x}")
        if hi == 1:
            n = 1 << lo
            if lo > 4 or p + 1 + n > end_limit:
                raise PlistError(f"bad/truncated int (marker 0x{m:02x})")
            return int.from_bytes(data[p + 1:p + 1 + n], "big", signed=lo >= 3), p + 1 + n, "int"
        if hi == 2:
            if lo == 2:
                if p + 5 > end_limit:
                    raise PlistError("truncated real")
                return struct.unpack(">f", data[p + 1:p + 5])[0], p + 5, "real32"
            if lo == 3:
                if p + 9 > end_limit:
                    raise PlistError("truncated real")
                return struct.unpack(">d", data[p + 1:p + 9])[0], p + 9, "real64"
            raise PlistError(f"unsupported real size (marker 0x{m:02x})")
        if hi == 3:
            if m != 0x33 or p + 9 > end_limit:
                raise PlistError(f"bad/truncated date (marker 0x{m:02x})")
            secs = struct.unpack(">d", data[p + 1:p + 9])[0]
            try:
                return PDate.from_seconds(secs), p + 9, "date"
            except (OverflowError, ValueError):
                warnings.append(f"date @ {p} out of range: {secs!r}")
                return BadDate(secs), p + 9, "date"
        if hi in (4, 5, 6, 7):
            n, q = count_at(p, lo)
            nbytes = n * 2 if hi == 6 else n
            if q + nbytes > end_limit:
                raise PlistError(f"{MARKERS[hi]} of {nbytes} bytes truncated")
            b = data[q:q + nbytes]
            if hi == 4:
                return bytes(b), q + nbytes, "data"
            if hi == 5:
                try:
                    return b.decode("ascii"), q + nbytes, "ascii"
                except UnicodeDecodeError:
                    warnings.append(f"non-ASCII bytes in ASCII string @ {p} (decoded as latin-1)")
                    return b.decode("latin-1"), q + nbytes, "ascii"
            if hi == 6:
                return b.decode("utf-16-be", "surrogatepass"), q + nbytes, "utf16"
            return b.decode("utf-8", "replace"), q + nbytes, "utf8"
        if hi == 8:
            n = lo + 1
            if p + 1 + n > end_limit:
                raise PlistError("truncated UID")
            u = int.from_bytes(data[p + 1:p + 1 + n], "big")
            if u >= 1 << 64:
                warnings.append(f"UID @ {p} does not fit 64 bits; kept as integer")
                return u, p + 1 + n, "uid"
            return plistlib.UID(u), p + 1 + n, "uid"
        if hi in (0xA, 0xB, 0xC):
            n, q = count_at(p, lo)
            rs, end = refs(q, n)
            items = [obj(r, depth + 1) for r in rs]
            if hi == 0xA:
                return items, end, "array"
            return PSet(items, ordered=hi == 0xB), end, "ordset" if hi == 0xB else "set"
        if hi == 0xD:
            n, q = count_at(p, lo)
            ks, q2 = refs(q, n)
            vs, end = refs(q2, n)
            d = {}
            for kr, vr in zip(ks, vs):
                k = obj(kr, depth + 1)
                if not isinstance(k, str):
                    warnings.append(f"dict @ {p}: key object {kr} is {type(k).__name__}, not a string")
                try:
                    hash(k)
                except TypeError:
                    k = _HKey(k)
                if k in d:
                    warnings.append(f"dict @ {p}: duplicate key {k!r}")
                d[k] = obj(vr, depth + 1)
            return d, end, "dict"
        raise PlistError(f"unknown object marker 0x{m:02x}")

    value = obj(top, 0)
    unreachable = {}
    for i in range(nobj):
        if i not in memo and 8 <= offsets[i] < end_limit:
            unreachable[i] = obj(i, 0)
    if unreachable:
        warnings.append(f"{len(unreachable)} objects not reachable from the top object (decoded separately)")
    # overlapping objects
    ss = sorted(spans.values())
    overlaps = sum(1 for (a1, b1), (a2, b2) in zip(ss, ss[1:]) if a2 < b1 and (a1, b1) != (a2, b2))
    if overlaps:
        warnings.append(f"{overlaps} objects overlap other objects")
    counts: dict = {}
    for k in kinds.values():
        counts[k] = counts.get(k, 0) + 1
    shared = len(offsets) - len(set(offsets))
    return {"value": value, "trailer": trailer, "warnings": warnings, "coverage": cov, "object_kinds": dict(sorted(counts.items())),
            "unreachable": unreachable, "offsets": offsets, "spans": spans, "duplicate_offsets": shared}


# ------------------------------------------------------------------------------- XML
def _xml_value(el, warnings, depth=0):
    tag = el.tag
    if depth > MAX_DEPTH:
        warnings.append("XML plist nested too deep")
        return None
    t = el.text or ""
    if tag == "string":
        return t
    if tag == "integer":
        s = t.strip()
        try:
            return int(s, 16) if s.lower().startswith(("0x", "-0x")) else int(s)
        except ValueError:
            warnings.append(f"bad <integer> {s!r}")
            return s
    if tag == "real":
        try:
            return float(t.strip())
        except ValueError:
            warnings.append(f"bad <real> {t.strip()!r}")
            return t
    if tag == "true":
        return True
    if tag == "false":
        return False
    if tag == "date":
        s = t.strip()
        m = re.match(r"(\d{4})(?:-(\d\d)(?:-(\d\d)(?:T(\d\d)(?::(\d\d)(?::(\d\d))?)?)?)?)?Z?$", s)
        if not m:
            warnings.append(f"bad <date> {s!r}")
            return s
        parts = [int(x) if x else (1 if i < 3 else 0) for i, x in enumerate(m.groups())]
        try:
            o = PDate(*parts)
        except ValueError:
            warnings.append(f"bad <date> {s!r}")
            return s
        o.raw = s
        return o
    if tag == "data":
        try:
            return base64.b64decode("".join(t.split()), validate=False)
        except (ValueError, base64.binascii.Error):
            warnings.append("bad base64 in <data>")
            return t
    if tag == "array":
        return [_xml_value(c, warnings, depth + 1) for c in el]
    if tag == "dict":
        d = {}
        kids = list(el)
        i = 0
        while i < len(kids):
            k = kids[i]
            if k.tag != "key":
                warnings.append(f"<dict>: expected <key>, got <{k.tag}>")
                i += 1
                continue
            key = k.text or ""
            if i + 1 >= len(kids):
                warnings.append(f"<dict>: key {key!r} has no value")
                break
            if key in d:
                warnings.append(f"<dict>: duplicate key {key!r}")
            d[key] = _xml_value(kids[i + 1], warnings, depth + 1)
            i += 2
        return d
    warnings.append(f"unknown plist element <{tag}>")
    return {"$unknown_element": tag, "text": t}


def parse_xml_plist(data: bytes) -> dict:
    warnings: list = []
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise PlistError(f"XML not well-formed: {e}")
    except (LookupError, ValueError) as e:  # unknown declared encoding etc.
        raise PlistError(f"XML not decodable: {e}")
    if root.tag != "plist":
        if root.tag in ("dict", "array"):
            warnings.append(f"root element is <{root.tag}>, not <plist>")
            return {"value": _xml_value(root, warnings), "version": None, "warnings": warnings}
        raise PlistError(f"root element is <{root.tag}>, not <plist>")
    kids = list(root)
    if len(kids) != 1:
        warnings.append(f"<plist> has {len(kids)} children (expected 1)")
    value = _xml_value(kids[0], warnings) if kids else None
    return {"value": value, "version": root.get("version"), "warnings": warnings}


# ------------------------------------------------------------------------------ OpenStep text
_UNQUOTED = re.compile(r"[A-Za-z0-9_$+/:.\-]+")
_ESC = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v", '"': '"', "\\": "\\", "'": "'"}


class _TextParser:
    def __init__(self, text: str):
        self.t, self.p, self.n = text, 0, len(text)

    def err(self, msg):
        line = self.t.count("\n", 0, self.p) + 1
        raise PlistError(f"text plist: {msg} at line {line} (char {self.p})")

    def ws(self):
        t = self.t
        while self.p < self.n:
            c = t[self.p]
            if c in " \t\r\n\ufeff":
                self.p += 1
            elif t.startswith("//", self.p):
                e = t.find("\n", self.p)
                self.p = self.n if e < 0 else e + 1
            elif t.startswith("/*", self.p):
                e = t.find("*/", self.p + 2)
                if e < 0:
                    self.err("unterminated comment")
                self.p = e + 2
            else:
                break

    def peek(self):
        self.ws()
        return self.t[self.p] if self.p < self.n else ""

    def expect(self, c):
        if self.peek() != c:
            self.err(f"expected {c!r}")
        self.p += 1

    def string(self):
        c = self.peek()
        if c in "\"'":
            q, self.p, out = c, self.p + 1, []
            t = self.t
            while True:
                if self.p >= self.n:
                    self.err("unterminated string")
                ch = t[self.p]
                if ch == q:
                    self.p += 1
                    return "".join(out)
                if ch == "\\":
                    nx = t[self.p + 1:self.p + 2]
                    if nx in ("U", "u"):
                        out.append(chr(int(t[self.p + 2:self.p + 6], 16))); self.p += 6
                    elif nx.isdigit():
                        m = re.match(r"[0-7]{1,3}", t[self.p + 1:])
                        out.append(chr(int(m.group(), 8))); self.p += 1 + len(m.group())
                    else:
                        out.append(_ESC.get(nx, nx)); self.p += 2
                else:
                    out.append(ch); self.p += 1
        m = _UNQUOTED.match(self.t, self.p)
        if not m:
            self.err("expected a string")
        self.p = m.end()
        return m.group()

    def value(self, depth=0):
        if depth > MAX_DEPTH:
            self.err("nested too deep")
        c = self.peek()
        if c == "{":
            self.p += 1
            return self.dict_body("}", depth)
        if c == "(":
            self.p += 1
            out = []
            while self.peek() != ")":
                out.append(self.value(depth + 1))
                if self.peek() == ",":
                    self.p += 1
                elif self.peek() != ")":
                    self.err("expected ',' or ')'")
            self.p += 1
            return out
        if c == "<":
            e = self.t.find(">", self.p)
            if e < 0:
                self.err("unterminated <data>")
            hx = re.sub(r"\s", "", self.t[self.p + 1:e])
            self.p = e + 1
            try:
                return bytes.fromhex(hx)
            except ValueError:
                self.err("bad hex in <data>")
        return self.string()

    def dict_body(self, close, depth=0):
        d = {}
        while True:
            c = self.peek()
            if c == close or (close == "" and c == ""):
                if close:
                    self.p += 1
                return d
            if c == "":
                self.err("unterminated dictionary")
            k = self.string()
            if self.peek() == ";":  # .strings shorthand: "key"; means key = key
                self.p += 1
                d[k] = k
                continue
            self.expect("=")
            d[k] = self.value(depth + 1)
            self.expect(";")


def decode_text_bytes(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8")
    if len(data) >= 2 and data[0] and not data[1] and data[::2].isascii():
        return data.decode("utf-16-le")
    return data.decode("utf-8")


def parse_text_plist(data: bytes) -> dict:
    """OpenStep / NeXT text plist and .strings files."""
    try:
        text = decode_text_bytes(data)
    except UnicodeDecodeError as e:
        raise PlistError(f"text plist: not UTF-8/UTF-16 text ({e})")
    tp = _TextParser(text)
    c = tp.peek()
    if c in "{(<":
        v = tp.value()
        if tp.peek() != "":
            raise PlistError(f"text plist: trailing characters at {tp.p}")
    elif c == "":
        v = {}
    else:
        v = tp.dict_body("")  # .strings: dictionary body without braces
    return {"value": v, "warnings": [], "text": text}


def looks_like_text_plist(head: bytes) -> bool:
    try:
        t = decode_text_bytes(head[:4096] if not head[:2] in (b"\xff\xfe", b"\xfe\xff") else head[:4096 - (len(head[:4096]) % 2)])
    except UnicodeDecodeError:
        return False
    t = re.sub(r"/\*.*?\*/|//[^\n]*", "", t, flags=re.S).lstrip("\ufeff \t\r\n")
    return bool(re.match(r'("([^"\\]|\\.)*"|[A-Za-z0-9_.$]+)\s*=\s*("|\(|\{|<|[A-Za-z0-9_.$])', t) or re.match(r"\{\s*(\"|[A-Za-z0-9_]+\s*=|\})", t))


def is_xml_plist(head: bytes) -> bool:
    h = head[:2048].lstrip(b"\xef\xbb\xbf \t\r\n")
    return h.startswith(b"<") and (b"<!DOCTYPE plist" in h or re.search(rb"<plist[\s>]", h) is not None)


def loads(data: bytes) -> dict:
    """Parse binary or XML; returns {format, value, warnings, ...}."""
    if data.startswith(b"bplist"):
        r = parse_bplist(data)
        r["format"] = "binary"
        return r
    stripped = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"<") and not re.match(rb"<[0-9a-fA-F\s]*>", stripped):
        r = parse_xml_plist(data)
        r["format"] = "xml"
        return r
    r = parse_text_plist(data)
    r["format"] = "text"
    return r


def keyed_archive_summary(v) -> dict | None:
    if not (isinstance(v, dict) and "$archiver" in v and isinstance(v.get("$objects"), list)):
        return None
    objs = v["$objects"]
    classes: dict = {}
    for o in objs:
        if isinstance(o, dict) and isinstance(o.get("$class"), plistlib.UID):
            ci = o["$class"].data
            c = objs[ci] if ci < len(objs) else None
            name = c.get("$classname") if isinstance(c, dict) else None
            classes[str(name)] = classes.get(str(name), 0) + 1
    top = v.get("$top") if isinstance(v.get("$top"), dict) else {}
    return {"archiver": v.get("$archiver"), "version": v.get("$version"), "objects": len(objs),
            "top_keys": list(top), "class_instances": dict(sorted(classes.items()))}


def describe(v) -> dict:
    s = {"root_type": "dict" if isinstance(v, dict) else "array" if isinstance(v, list) else type(v).__name__}
    if isinstance(v, dict):
        s["keys"] = len(v)
        s["top_keys"] = [str(k) for k in list(v)[:60]]
    elif isinstance(v, list):
        s["items"] = len(v)
    return s


def render_text(v, indent=0, limit=4000) -> str:
    """Compact, readable plist rendering for Markdown."""
    out: list = []

    def w(x, ind, prefix=""):
        if len(out) >= limit:
            return
        pad = "  " * ind
        if isinstance(x, dict):
            out.append(f"{pad}{prefix}{{" + ("}" if not x else ""))
            for k, y in x.items():
                w(y, ind + 1, f"{k!s}: " if isinstance(k, str) else f"{k!r}: ")
            if x:
                out.append(f"{pad}}}")
        elif isinstance(x, PSet):
            out.append(f"{pad}{prefix}{'ordset' if x.ordered else 'set'}(")
            for y in x:
                w(y, ind + 1)
            out.append(f"{pad})")
        elif isinstance(x, list) and x and len(x) <= 16 and all(isinstance(y, (int, float, str)) and len(str(y)) < 40 for y in x):
            out.append(f"{pad}{prefix}[" + ", ".join(f'"{y}"' if isinstance(y, str) else repr(y) for y in x) + "]")
        elif isinstance(x, list):
            out.append(f"{pad}{prefix}[" + ("]" if not x else ""))
            for y in x:
                w(y, ind + 1)
            if x:
                out.append(f"{pad}]")
        elif isinstance(x, (bytes, bytearray)):
            out.append(f"{pad}{prefix}<data {len(x)} bytes: {bytes(x[:24]).hex()}{'…' if len(x) > 24 else ''}>")
        elif isinstance(x, plistlib.UID):
            out.append(f"{pad}{prefix}UID({x.data})")
        elif isinstance(x, _dt.datetime):
            out.append(f"{pad}{prefix}date {x.isoformat()}Z")
        elif isinstance(x, str):
            out.append(f"{pad}{prefix}{x!r}" if "\n" in x or x != x.strip() or not x else f"{pad}{prefix}\"{x}\"")
        else:
            out.append(f"{pad}{prefix}{x!r}")

    w(v, indent)
    if len(out) >= limit:
        out.append(f"… (rendering capped at {limit} lines; see JSON)")
    return "\n".join(out)


def plist_report(rep: Report, data: bytes, opts, base: int = 0) -> dict | None:
    """Fill rep with a decoded plist; returns the parse result (or None on failure)."""
    try:
        r = loads(data)
    except PlistError as e:
        rep.errors.append({"converter": "plist", "error": str(e)})
        rep.data = {"raw": Blob(data, base, "plist bytes (not decodable)")}
        return None
    for w in r["warnings"]:
        rep.warn(w)
    v = r["value"]
    rep.summary = {"plist_format": r["format"], **describe(v)}
    ka = keyed_archive_summary(v)
    if ka:
        rep.summary["keyed_archive"] = ka
    rep.data = {"value": to_json(v)}
    if to_json.last_budget_hit:
        from .. import budget
        budget.note(rep, "expanded plist nodes (shared object references)", MAX_EXPANDED,
                    kept="every object once; repeats as {$shared: n}")
    if r["format"] == "binary":
        cov = r["coverage"]
        rep.summary["objects"] = r["trailer"]["num_objects"]
        rep.data["trailer"] = r["trailer"]
        rep.data["object_kinds"] = r["object_kinds"]
        if r["unreachable"]:
            rep.data["unreachable_objects"] = {str(k): to_json(x) for k, x in r["unreachable"].items()}
        for a, b in cov.gaps():
            rep.unparsed.append(Blob(data[a:b], base + a, "bytes not belonging to any object"))
        rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(data)}"
    elif r["format"] == "text":
        rep.data["text"] = r["text"]
    else:
        rep.data["version"] = r.get("version")
        rep.data["text"] = data.decode("utf-8", "replace") if not data.startswith((b"\xff\xfe", b"\xfe\xff")) else data.decode("utf-16")
    rep.markdown_sections.append(("Property list", "```text\n" + esc_block(render_text(v)) + "\n```"))
    rep._md_skip_full = r["format"] == "binary" and not r["unreachable"] and len(data) > 4096
    return r


def esc_block(s: str) -> str:
    return s.replace("```", "`\u200b``")


@register
class PlistConverter:
    id = "plist"
    name = "Apple property list (binary / XML / text)"
    extensions = (".plist", ".strings", ".nib", ".entitlements", ".bplist", ".savedstate", ".webloc")
    description = "bplist00 (trailer + offset table validated, every object type incl. UID/date/data/set, unreachable objects, raw gaps) and XML plists; NSKeyedArchiver class summary."

    def sniff(self, head, path):
        if head.startswith(b"bplist00"):
            return 0.97
        if head.startswith(b"bplist"):
            return 0.6
        if is_xml_plist(head):
            return 0.9
        ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
        if ext in ("strings", "plist", "stringsdict") and looks_like_text_plist(head):
            return 0.6
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        plist_report(rep, data, opts)
        return rep
