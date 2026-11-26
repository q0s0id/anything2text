"""Adobe Type 1 fonts (.pfb / .pfa / .t1; Adobe Type 1 Font Format 1.1) -> font info + per-glyph outlines (stdlib only).

Container: PFB segments (0x80 type length: ASCII / binary / EOF) or PFA text with the eexec section in hex or
binary. The cleartext part is tokenised as PostScript (FontInfo strings, FontName, FontMatrix, FontBBox, PaintType,
UniqueID, Encoding = StandardEncoding / ISOLatin1Encoding or a custom ``dup code /name put`` array); the eexec
section is decrypted (r=55665, 4 lead bytes) and its Private dict read (BlueValues, OtherBlues, Family*, BlueScale /
Shift / Fuzz, StdHW / StdVW, StemSnapH / V, ForceBold, lenIV, Subrs, OtherSubrs, ...) together with the CharStrings
dict. Every charstring (and subr) is decrypted (r=4330, lenIV lead bytes; lenIV -1 = plain) and interpreted:
hsbw / sbw, rmoveto / hmoveto / vmoveto, rlineto / hlineto / vlineto, rrcurveto / hvcurveto / vhcurveto, closepath,
callsubr / return, callothersubr + pop (flex = OtherSubrs 0-2, hint replacement = 3, others pass their arguments
back), setcurrentpoint, div, dotsection, hstem / vstem / hstem3 / vstem3, seac (base + accent as components, like
fontTools), endchar. Records have the same shape as TrueType glyf / CFF glyphs (contours, points, exact bbox,
lossless point list + cubic SVG path), plus the side bearing, advance width, encoding codes and a Unicode guess
from the glyph name.
"""
import re
import struct

from .cff_data import STANDARD_ENCODING
from .fonts_cff import _bounds, _num, _strings

MAX_GLYPHS = 65536
MAX_SUBRS = 65536
MAX_POINTS_TOTAL = 20_000_000
MAX_OPS = 200_000
MAX_DEPTH = 32
MAX_STACK = 256
MAX_TOKENS = 5_000_000


class T1Error(Exception):
    pass


def decrypt(data: bytes, r: int, skip: int) -> bytes:
    """Type 1 decryption (eexec r=55665 / charstrings r=4330), dropping the first ``skip`` plaintext bytes."""
    out = bytearray(len(data))
    for i, c in enumerate(data):
        out[i] = c ^ (r >> 8)
        r = ((c + r) * 52845 + 22719) & 0xFFFF
    return bytes(out[max(skip, 0):])


def encrypt(data: bytes, r: int) -> bytes:
    out = bytearray(len(data))
    for i, p in enumerate(data):
        c = p ^ (r >> 8)
        out[i] = c
        r = ((c + r) * 52845 + 22719) & 0xFFFF
    return bytes(out)


# ---------------------------------------------------------------- container

HEXDIGITS = frozenset(b"0123456789abcdefABCDEF")
WS = frozenset(b" \t\r\n\f\0")


def _unhex(b: bytes):
    """ASCII hex (whitespace ignored, stops at the first other byte) -> bytes, end offset."""
    out, nib, i = bytearray(), -1, 0
    n = len(b)
    while i < n:
        c = b[i]
        if c in WS:
            i += 1
            continue
        if c not in HEXDIGITS:
            break
        v = int(chr(c), 16)
        if nib < 0:
            nib = v
        else:
            out.append(nib * 16 + v)
            nib = -1
        i += 1
    return bytes(out), i


def _strip_trailer(b: bytes):
    """Split the eexec part from its '0' x 512 + cleartomark trailer."""
    k = b.rfind(b"cleartomark")
    if k < 0:
        return b, b""
    j = k
    while j > 0 and (b[j - 1] in WS or b[j - 1] == 0x30):
        j -= 1
    return b[:j], b[j:]


def split_font(data: bytes):
    """-> dict(container, cleartext, encrypted, eexec_encoding, trailer, segments, problems)."""
    res = {"problems": [], "segments": []}
    if data[:2] == b"\x80\x01":
        res["container"] = "PFB"
        p, ascii_parts, bin_parts, after_bin = 0, [], [], []
        while p < len(data):
            if data[p] != 0x80 or p + 2 > len(data):
                res["problems"].append(f"PFB segment marker missing at offset {p} ({len(data) - p} bytes left)")
                break
            t = data[p + 1]
            if t == 3:
                res["segments"].append({"offset": p, "type": "EOF"})
                p += 2
                break
            if p + 6 > len(data):
                res["problems"].append(f"PFB segment header truncated at offset {p}")
                break
            ln = struct.unpack_from("<I", data, p + 2)[0]
            body = data[p + 6:p + 6 + ln]
            seg = {"offset": p, "type": {1: "ASCII", 2: "binary"}.get(t, f"type {t}"), "length": ln}
            if len(body) < ln:
                seg["problem"] = f"truncated ({len(body)} of {ln} bytes)"
                res["problems"].append(f"PFB segment at {p} truncated ({len(body)} of {ln} bytes)")
            res["segments"].append(seg)
            if t == 1:
                (after_bin if bin_parts else ascii_parts).append(body)
            elif t == 2:
                bin_parts.append(body)
            else:
                res["problems"].append(f"PFB segment type {t} at {p} skipped")
            p += 6 + ln
        if p < len(data):
            res["trailing_bytes"] = len(data) - p
        if bin_parts:
            res["cleartext"] = b"".join(ascii_parts)
            res["encrypted"] = b"".join(bin_parts)
            res["eexec_encoding"] = "binary"
            res["trailer"] = b"".join(after_bin)
            return res
        data = b"".join(ascii_parts)       # all-ASCII PFB: handle like a PFA
    else:
        res["container"] = "PFA"
    k = data.find(b"eexec")
    if k < 0:
        res["cleartext"], res["encrypted"], res["trailer"] = data, b"", b""
        res["problems"].append("no eexec section (cleartext-only font?)")
        return res
    res["cleartext"] = data[:k + 5]
    p = k + 5
    while p < len(data) and data[p] in WS:
        p += 1
    rest, res["trailer"] = _strip_trailer(data[p:])
    if len(rest) >= 4 and all(c in HEXDIGITS for c in rest[:4]):
        res["eexec_encoding"] = "hex"
        res["encrypted"], _ = _unhex(rest)
    else:
        res["eexec_encoding"] = "binary"
        res["encrypted"] = rest
    return res


# ---------------------------------------------------------------- PostScript tokens

_DELIM = frozenset(b"()<>[]{}/%")
_INT = re.compile(rb"[+-]?\d+\Z")
_REAL = re.compile(rb"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?\Z")
_RADIX = re.compile(rb"(\d+)#([0-9A-Za-z]+)\Z")


def tokens(b: bytes, rd_names=frozenset((b"RD", b"-|")), problems=None):
    """PostScript tokens: (kind, value) with kinds int/real/name/lit/str/hex/punct/bin. A number followed by one of
    ``rd_names`` (the readstring procedures) reads that many raw bytes after one space -> ('bin', bytes)."""
    out, i, n = [], 0, len(b)
    while i < n:
        if len(out) > MAX_TOKENS:
            raise T1Error("too many PostScript tokens")
        c = b[i]
        if c in WS:
            i += 1
        elif c == 0x25:                                     # % comment
            j = b.find(b"\n", i)
            k = b.find(b"\r", i)
            j = min(x for x in (j, k, n) if x >= 0)
            i = j
        elif c == 0x28:                                     # ( string )
            depth, j, s = 1, i + 1, bytearray()
            while j < n and depth:
                d = b[j]
                if d == 0x5C and j + 1 < n:
                    e = b[j + 1]
                    j += 2
                    if 0x30 <= e <= 0x37:
                        v = e - 0x30
                        for _ in range(2):
                            if j < n and 0x30 <= b[j] <= 0x37:
                                v = v * 8 + b[j] - 0x30
                                j += 1
                        s.append(v & 255)
                    elif e in (0x0A, 0x0D):
                        if e == 0x0D and j < n and b[j] == 0x0A:
                            j += 1
                    else:
                        s.append({0x6E: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12}.get(e, e))
                    continue
                if d == 0x28:
                    depth += 1
                elif d == 0x29:
                    depth -= 1
                    if not depth:
                        j += 1
                        break
                s.append(d)
                j += 1
            out.append(("str", bytes(s)))
            i = j
        elif c == 0x3C:
            if b[i + 1:i + 2] == b"<":
                out.append(("punct", "<<")); i += 2
            elif b[i + 1:i + 2] == b"~":
                j = b.find(b"~>", i)
                j = n if j < 0 else j + 2
                out.append(("str", b[i:j])); i = j
            else:
                h, k = _unhex(b[i + 1:])
                out.append(("hex", h))
                i += 1 + k
                if i < n and b[i] == 0x3E:
                    i += 1
        elif c == 0x3E:
            out.append(("punct", ">>" if b[i + 1:i + 2] == b">" else ">")); i += 2 if b[i + 1:i + 2] == b">" else 1
        elif c in b"[]{}":
            out.append(("punct", chr(c))); i += 1
        elif c == 0x2F:                                     # /literal (//immediate)
            j = i + 1
            if j < n and b[j] == 0x2F:
                j += 1
            k = j
            while k < n and b[k] not in WS and b[k] not in _DELIM:
                k += 1
            out.append(("lit", b[j:k].decode("latin-1"))); i = k
        else:
            k = i
            while k < n and b[k] not in WS and b[k] not in _DELIM:
                k += 1
            if k == i:
                k = i + 1
            w = b[i:k]
            i = k
            if _INT.match(w):
                out.append(("int", int(w)))
            elif _REAL.match(w):
                try:
                    out.append(("real", float(w)))
                except ValueError:
                    out.append(("name", w.decode("latin-1")))
            elif _RADIX.match(w):
                m = _RADIX.match(w)
                try:
                    out.append(("int", int(m.group(2), int(m.group(1)))))
                except ValueError:
                    out.append(("name", w.decode("latin-1")))
            elif w in rd_names and out and out[-1][0] == "int":
                ln = out[-1][1]
                if ln < 0 or i + 1 + ln > n:
                    if problems is not None:
                        problems.append(f"binary string of {ln} bytes at offset {i} runs past the data; parsing stopped")
                    break
                out.append(("bin", b[i + 1:i + 1 + ln]))
                i += 1 + ln
            else:
                out.append(("name", w.decode("latin-1")))
    return out


def _value(toks, i, depth=0):
    """Parse one PostScript value at toks[i] -> (python value, next index). Arrays/procs -> lists."""
    k, v = toks[i]
    if depth > 50:
        return "<nested too deep>", _skip_value(toks, i)
    if k in ("int", "real"):
        return v, i + 1
    if k in ("str", "hex"):
        try:
            return v.decode("latin-1") if k == "str" else v.hex(), i + 1
        except Exception:
            return repr(v), i + 1
    if k == "lit":
        return v, i + 1
    if k == "name":
        return {"true": True, "false": False}.get(v, v), i + 1
    if k == "punct" and v in "[{":
        close = "]" if v == "[" else "}"
        out, j = [], i + 1
        while j < len(toks):
            kk, vv = toks[j]
            if kk == "punct" and vv in ("]", "}"):
                return out, j + 1
            x, j = _value(toks, j, depth + 1)
            out.append(x)
        return out, j
    return f"<{k}>", i + 1


def _skip_value(toks, i):
    """Index after a value (for big procedures we only count)."""
    if toks[i][0] == "punct" and toks[i][1] in "[{":
        depth = 0
        while i < len(toks):
            k, v = toks[i]
            if k == "punct" and v in "[{":
                depth += 1
            elif k == "punct" and v in "]}":
                depth -= 1
                if not depth:
                    return i + 1
            i += 1
        return i
    return i + 1


def _count_items(toks, i, procs_only=False):
    """Number of top-level items (or only procedures) in the array/proc at toks[i]."""
    depth, n = 0, 0
    while i < len(toks):
        k, v = toks[i]
        if k == "punct" and v in "[{":
            depth += 1
            if depth == 2:
                n += 1
        elif k == "punct" and v in "]}":
            depth -= 1
            if not depth:
                return n
        elif depth == 1 and not procs_only:
            n += 1
        i += 1
    return n


_NOT_DEF = frozenset(("copy", "index", "get", "known", "put", "exch", "eq", "ne", "load", "where", "roll"))


class _Walker:
    """Collects the font dict, FontInfo, Private, Encoding, Subrs and CharStrings from PostScript tokens."""

    def __init__(self, problems):
        self.root = {}
        self.stack = [self.root]
        self.pending = None
        self.dicts = {}
        self.encoding = None
        self.subrs = None
        self.charstrings = None
        self.cs_dict = None
        self.problems = problems

    def walk(self, toks):
        i, n = 0, len(toks)
        while i < n:
            k, v = toks[i]
            cur = self.stack[-1]
            if k == "name":
                if v == "dict" and i and toks[i - 1][0] == "int":
                    key = toks[i - 2][1] if i >= 2 and toks[i - 2][0] == "lit" else None
                    if key is None:
                        d = self.root if len(self.stack) == 1 and not self.root else {}
                    elif key == "CharStrings":
                        d = self.cs_dict = {}
                        self.charstrings = {}
                    else:
                        d = self.dicts.setdefault(key, {})
                        cur[key] = d
                    self.pending = d
                elif v == "begin":
                    self.stack.append(self.pending if self.pending is not None else {})
                    self.pending = None
                elif v == "end":
                    if len(self.stack) > 1:
                        self.stack.pop()
                i += 1
                continue
            if k != "lit" or i + 1 >= n:
                i += 1
                continue
            if cur is self.cs_dict and toks[i + 1][0] == "int" and i + 2 < n and toks[i + 2][0] == "bin":
                if len(self.charstrings) < MAX_GLYPHS:
                    self.charstrings.setdefault(v, toks[i + 2][1])
                else:
                    self.problems.append(f"more than {MAX_GLYPHS} charstrings; rest skipped")
                i += 3
                continue
            nk, nv = toks[i + 1]
            if v == "Encoding":
                i = self._encoding(toks, i + 1)
                continue
            if v == "Subrs" and nk == "int" and i + 2 < n and toks[i + 2] == ("name", "array"):
                i = self._subrs(toks, i + 3, nv)
                continue
            if nk == "int" and i + 2 < n and toks[i + 2] == ("name", "dict"):
                i += 1                                  # handled by the 'dict' branch
                continue
            if v in ("OtherSubrs",) or (nk == "punct" and nv == "{" and v not in ("FontBBox", "MinFeature")):
                if nk == "punct" and nv in "[{":
                    cur[v] = f"<procedure: {_count_items(toks, i + 1)} items>" if v != "OtherSubrs" else \
                        f"<{_count_items(toks, i + 1, True)} PostScript procedures>"
                    i = _skip_value(toks, i + 1)
                    continue
            if nk == "name" and nv in ("def", "readonly", "noaccess", "executeonly", "begin", "end", "put", "get",
                                         "index", "dup", "exch", "pop", "known", "if", "ifelse", "for", "currentdict"):
                i += 1
                continue
            if nk == "bin":
                i += 2
                continue
            val, j = _value(toks, i + 1)
            if j < n and toks[j][0] == "name" and toks[j][1] in _NOT_DEF:
                i = j                                   # '/key 2 copy known' etc.: an expression, not a definition
                continue
            if v not in cur:
                cur[v] = val
            if j < n and toks[j] == ("name", "systemdict"):
                # URW idiom: /StemSnapH [12 values] systemdict /internaldict known {...} {true} ifelse {pop [2 values]} if def
                # -> the full array for interpreters with internaldict, the short one otherwise (fontTools takes that)
                for q in range(j, min(n - 2, j + 80)):
                    if toks[q] == ("name", "def"):
                        break
                    if toks[q] == ("name", "pop") and toks[q + 1] == ("punct", "[") and toks[q - 1] == ("punct", "{"):
                        cur.setdefault(v + "_fallback", _value(toks, q + 1)[0])
                        break
            i = j

    def _encoding(self, toks, i):
        n = len(toks)
        k, v = toks[i]
        if k == "name" and v in ("StandardEncoding", "ISOLatin1Encoding"):
            self.encoding = v
            return i + 1
        if k == "int" and i + 1 < n and toks[i + 1] == ("name", "array"):
            enc, j = {}, i + 2
            while j < n:
                if toks[j] == ("name", "dup") and j + 3 < n and toks[j + 1][0] == "int" and toks[j + 2][0] == "lit" \
                        and toks[j + 3] == ("name", "put"):
                    if 0 <= toks[j + 1][1] < 256:
                        enc[toks[j + 1][1]] = toks[j + 2][1]
                    j += 4
                    continue
                if toks[j] == ("name", "def"):
                    break
                j += 1
            self.encoding = enc
            return j + 1
        self.encoding = f"<{v}>"
        return i + 1

    def _subrs(self, toks, i, count):
        count = max(0, min(count, MAX_SUBRS))
        subrs = [None] * count
        n = len(toks)
        while i < n:
            k, v = toks[i]
            if k == "name" and v == "dup" and i + 3 < n and toks[i + 1][0] == "int" and toks[i + 2][0] == "int" \
                    and toks[i + 3][0] == "bin":
                idx = toks[i + 1][1]
                if 0 <= idx < count:
                    subrs[idx] = toks[i + 3][1]
                else:
                    self.problems.append(f"Subrs entry {idx} outside the declared {count}")
                i += 4
                continue
            if k == "lit" or (k == "name" and v == "end"):
                break
            i += 1
        if self.subrs is None:
            self.subrs = subrs
        self.stack[-1]["Subrs"] = len(subrs)
        return i


# ---------------------------------------------------------------- charstrings

class _T1:
    """Type 1 charstring interpreter state."""

    def __init__(self, subrs, leniv):
        self.subrs = subrs
        self.leniv = leniv
        self.st, self.ps = [], []
        self.x = self.y = 0
        self.contours, self.cur = [], None
        self.width = None
        self.wy = None
        self.sbx = self.sby = 0
        self.seac = None
        self.stems = 0
        self.hint_replacements = 0
        self.flex = None
        self.flex_start = None
        self.done = False
        self.ops = 0
        self.dotsections = 0
        self.othersubrs = []
        self.cache = {}
        self.sbw = False

    def _close(self):
        if self.cur is not None and len(self.cur) > 1:
            self.contours.append(self.cur)
        self.cur = None

    def _move(self, dx, dy):
        self.x += dx; self.y += dy
        if self.flex is not None:
            return
        self._close()
        self.cur = [("M", (self.x, self.y))]

    def _start(self):
        if self.cur is None:
            self.cur = [("M", (self.x, self.y))]

    def _line(self, dx, dy):
        self._start()
        self.x += dx; self.y += dy
        self.cur.append(("L", (self.x, self.y)))

    def _curve(self, a, b, c, d, e, f):
        self._start()
        p1 = (self.x + a, self.y + b)
        p2 = (p1[0] + c, p1[1] + d)
        p3 = (p2[0] + e, p2[1] + f)
        self.x, self.y = p3
        self.cur.append(("C", p1, p2, p3))

    def _args(self, k, op):
        if len(self.st) < k:
            raise T1Error(f"{op}: needs {k} operands, has {len(self.st)}")
        return self.st[-k:]

    def _subr(self, k):
        if not 0 <= k < len(self.subrs) or self.subrs[k] is None:
            raise T1Error(f"callsubr {k} out of range ({len(self.subrs)} Subrs)")
        if k not in self.cache:
            self.cache[k] = decrypt(self.subrs[k], 4330, self.leniv) if self.leniv >= 0 else self.subrs[k]
        return self.cache[k]

    def _othersubr(self, idx, args):
        self.othersubrs.append(idx)
        if idx == 1:                                   # flex start
            self.flex, self.flex_start = [], (self.x, self.y)
            self.ps = []
        elif idx == 2:                                 # flex point
            if self.flex is not None:
                if len(self.flex) > 64:
                    raise T1Error("runaway flex")
                self.flex.append((self.x, self.y))
            self.ps = []
        elif idx == 0 and self.flex is not None:       # flex end
            pts, self.flex = self.flex, None
            self.x, self.y = self.flex_start
            if len(pts) >= 7:
                self._start()
                self.cur.append(("C", pts[1], pts[2], pts[3]))
                self.cur.append(("C", pts[4], pts[5], pts[6]))
                self.x, self.y = pts[6]
            else:
                raise T1Error(f"flex with {len(pts)} points (7 needed)")
            ex, ey = (args[1], args[2]) if len(args) >= 3 else (self.x, self.y)
            self.ps = [ey, ex]                          # pop pop -> x y for setcurrentpoint
        elif idx == 3:                                 # hint replacement: subr# comes back, callsubr runs it
            self.hint_replacements += 1
            self.ps = list(args)
        else:                                          # unknown / counter control / MM: arguments come back
            self.ps = list(args)

    def run(self, cs: bytes, depth=0):
        if depth > MAX_DEPTH:
            raise T1Error("subroutine nesting too deep")
        i, n, st = 0, len(cs), self.st
        while i < n and not self.done:
            self.ops += 1
            if self.ops > MAX_OPS:
                raise T1Error("too many operators")
            b0 = cs[i]
            i += 1
            if b0 >= 32:
                if b0 <= 246:
                    st.append(b0 - 139)
                elif b0 <= 250:
                    st.append((b0 - 247) * 256 + cs[i] + 108); i += 1
                elif b0 <= 254:
                    st.append(-(b0 - 251) * 256 - cs[i] - 108); i += 1
                else:
                    st.append(struct.unpack_from(">i", cs, i)[0]); i += 4
                if len(st) > MAX_STACK:
                    raise T1Error("argument stack overflow")
                continue
            if b0 == 13:                                # hsbw
                sbx, wx = self._args(2, "hsbw")
                self.sbx, self.width = sbx, wx
                self.x, self.y = sbx, 0
            elif b0 in (1, 3):                          # hstem vstem
                self.stems += 1
            elif b0 == 21:
                self._move(*self._args(2, "rmoveto"))
            elif b0 == 22:
                self._move(self._args(1, "hmoveto")[0], 0)
            elif b0 == 4:
                self._move(0, self._args(1, "vmoveto")[0])
            elif b0 == 5:
                self._line(*self._args(2, "rlineto"))
            elif b0 == 6:
                self._line(self._args(1, "hlineto")[0], 0)
            elif b0 == 7:
                self._line(0, self._args(1, "vlineto")[0])
            elif b0 == 8:
                self._curve(*self._args(6, "rrcurveto"))
            elif b0 == 30:
                dy1, dx2, dy2, dx3 = self._args(4, "vhcurveto")
                self._curve(0, dy1, dx2, dy2, dx3, 0)
            elif b0 == 31:
                dx1, dx2, dy2, dy3 = self._args(4, "hvcurveto")
                self._curve(dx1, 0, dx2, dy2, 0, dy3)
            elif b0 == 9:
                self._close()
            elif b0 == 10:
                if not st:
                    raise T1Error("callsubr with empty stack")
                k = st.pop()
                if not isinstance(k, int):
                    k = int(k)
                self.run(self._subr(k), depth + 1)
                continue
            elif b0 == 11:
                return
            elif b0 == 14:
                self._close()
                self.done = True
            elif b0 == 12:
                if i >= n:
                    raise T1Error("escape at charstring end")
                e = cs[i]
                i += 1
                if e == 12:                             # div
                    if len(st) < 2:
                        raise T1Error("div: stack underflow")
                    b, a = st.pop(), st.pop()
                    if b == 0:
                        raise T1Error("div by zero")
                    st.append(a / b)
                    continue
                if e == 16:                             # callothersubr
                    if len(st) < 2:
                        raise T1Error("callothersubr: stack underflow")
                    idx, na = int(st.pop()), int(st.pop())
                    if na < 0 or na > len(st):
                        raise T1Error(f"callothersubr {idx}: {na} arguments, {len(st)} on the stack")
                    args = st[len(st) - na:] if na else []
                    del st[len(st) - na:]
                    self._othersubr(idx, args)
                    continue
                if e == 17:                             # pop
                    st.append(self.ps.pop() if self.ps else 0)
                    continue
                if e == 0:
                    self.dotsections += 1
                elif e in (1, 2):                       # vstem3 hstem3
                    self.stems += 3
                elif e == 6:                            # seac
                    asb, adx, ady, bchar, achar = self._args(5, "seac")
                    self.seac = (asb, adx, ady, bchar, achar)
                    self._close()
                    self.done = True
                elif e == 7:                            # sbw
                    sbx, sby, wx, wy = self._args(4, "sbw")
                    self.sbx, self.sby, self.width, self.wy = sbx, sby, wx, wy
                    self.sbw = True
                    self.x, self.y = sbx, sby
                elif e == 33:                           # setcurrentpoint
                    self.x, self.y = self._args(2, "setcurrentpoint")
                else:
                    raise T1Error(f"escaped operator 12 {e} unsupported")
            else:
                raise T1Error(f"reserved operator {b0}")
            st.clear()


def interpret(cs: bytes, subrs, leniv=4):
    """One encrypted charstring -> _T1 state (contours like fonts_cff: ('M', p) / ('L', p) / ('C', p1, p2, p3))."""
    t = _T1(subrs, leniv)
    t.run(decrypt(cs, 4330, leniv) if leniv >= 0 else cs)
    t._close()
    return t


# ---------------------------------------------------------------- font

FONTINFO_KEYS = ("version", "Notice", "Copyright", "FullName", "FamilyName", "Weight", "ItalicAngle", "isFixedPitch",
                 "UnderlinePosition", "UnderlineThickness")


def _clean(d):
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            continue
        out[k] = [_num(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else x for x in v] \
            if isinstance(v, list) else (_num(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
    return out


def _readable_private(b: bytes, rd_names):
    """Decrypted eexec text with each binary charstring / subr replaced by '<N bytes>' (readable, small)."""
    out, i, n = [], 0, len(b)
    pat = re.compile(rb"(\d+)\s(" + b"|".join(re.escape(x) for x in rd_names) + rb") ")
    while i < n:
        m = pat.search(b, i)
        if not m:
            out.append(b[i:])
            break
        ln = int(m.group(1))
        if m.start(1) > 0 and b[m.start(1) - 1] not in WS:
            out.append(b[i:m.end()])
            i = m.end()
            continue
        out.append(b[i:m.end()] + b"<%d bytes>" % ln)
        i = m.end() + ln
        if len(out) > 400_000:
            out.append(b"...")
            break
    return b"".join(out).decode("latin-1")


def decode_type1(data: bytes, warn=None):
    """Type 1 font file -> (info dict, glyphs dict like fonts_glyf.decode_glyphs)."""
    from .pdf import glyph_to_unicode
    sp = split_font(data)
    problems = list(sp["problems"])
    info = {"container": sp["container"], "segments": sp["segments"]}
    if sp.get("eexec_encoding"):
        info["eexec_encoding"] = sp["eexec_encoding"]
    if sp.get("trailing_bytes"):
        info["trailing_bytes"] = sp["trailing_bytes"]
    clear = sp["cleartext"]
    m = re.match(rb"%!(PS-AdobeFont-[\d.]+|FontType1-[\d.]+|PS-AdobeFont|FontType1)[: ]*([^\r\n]*)", clear)
    if m:
        info["header"] = (m.group(1) + b" " + m.group(2)).decode("latin-1").strip()
    info["cleartext"] = clear.decode("latin-1")
    w = _Walker(problems)
    w.walk(tokens(clear, problems=problems))
    priv = b""
    if sp.get("encrypted"):
        if len(sp["encrypted"]) < 4:
            problems.append("eexec section shorter than its 4 lead bytes")
        priv = decrypt(sp["encrypted"], 55665, 4)
        rd = {b"RD", b"-|"} | set(re.findall(rb"/(\S+?)\s*\{\s*string\s+currentfile\s+exch\s+readstring\s+pop\s*\}",
                                            priv[:20000]))
        info["eexec_bytes"] = len(sp["encrypted"])
        info["private_text"] = _readable_private(priv, rd)
        w.walk(tokens(priv, frozenset(rd), problems))
    root = w.root
    fi = w.dicts.get("FontInfo", {})
    pr = w.dicts.get("Private", {})
    info["font_name"] = root.get("FontName")
    info["font_info"] = _clean(fi)
    info["font_dict"] = _clean({k: v for k, v in root.items() if k not in ("FontInfo", "Private", "Encoding")})
    enc = w.encoding
    if isinstance(enc, dict):
        info["encoding"] = {"type": "custom", "codes": len(enc), "map": {str(k): v for k, v in sorted(enc.items())}}
        code_map = enc
    elif enc == "StandardEncoding":
        info["encoding"] = {"type": "StandardEncoding"}
        code_map = {c: nm for c, nm in enumerate(STANDARD_ENCODING) if nm != ".notdef"}
    else:
        info["encoding"] = {"type": enc or "none"}
        code_map = {}
    leniv = pr.get("lenIV", 4)
    if not isinstance(leniv, int) or leniv < -1 or leniv > 64:
        problems.append(f"lenIV {leniv!r} ignored (4 used)")
        leniv = 4
    info["private"] = _clean(pr)
    subrs = w.subrs or []
    css = w.charstrings or {}
    if not css:
        problems.append("no CharStrings found")
    info["charstrings"] = len(css)
    info["subrs"] = len(subrs)
    codes_of = {}
    for c, nm in sorted(code_map.items()):
        codes_of.setdefault(nm, []).append(c)
    gid_of = {nm: i for i, nm in enumerate(css)}
    st = {"glyphs": len(css), "simple": 0, "composite": 0, "empty": 0, "damaged": 0, "contours": 0, "points": 0,
          "instruction_bytes": 0, "max_points": 0, "max_contours": 0, "charstring_bytes": 0, "hint_stems": 0,
          "hint_replacements": 0, "flex": 0}
    out, total = [], 0
    for gid, (name, cs) in enumerate(css.items()):
        r = {"gid": gid, "name": name}
        if name in codes_of:
            r["codes"] = codes_of[name]
        u = glyph_to_unicode(name)
        if u:
            r["unicode"] = u
        st["charstring_bytes"] += len(cs)
        try:
            t = interpret(cs, subrs, leniv)
        except (T1Error, struct.error, IndexError, ZeroDivisionError, OverflowError, ValueError, TypeError) as ex:
            r["problem"] = f"charstring damaged: {ex}"
            st["damaged"] += 1
            out.append(r)
            continue
        if t.width is not None:
            r["advance"] = r["width"] = _num(t.width)
            r["lsb"] = _num(t.sbx)
        if t.sbw:
            r["sbw"] = {"sbx": _num(t.sbx), "sby": _num(t.sby), "wx": _num(t.width), "wy": _num(t.wy)}
        if t.stems:
            r["stems"] = t.stems
            st["hint_stems"] += t.stems
        if t.hint_replacements:
            r["hint_replacements"] = t.hint_replacements
            st["hint_replacements"] += t.hint_replacements
        nflex = t.othersubrs.count(0)
        if nflex:
            r["flex"] = nflex
            st["flex"] += nflex
        cons = t.contours
        npts = sum(1 + sum(1 if s[0] == "L" else 3 for s in c[1:]) for c in cons)
        if t.seac:
            st["composite"] += 1
            asb, adx, ady, bchar, achar = t.seac
            comps = []
            for code, dx, dy in ((bchar, 0, 0), (achar, adx + t.sbx - asb, ady)):
                nm = STANDARD_ENCODING[int(code)] if 0 <= int(code) < 256 else ".notdef"
                comps.append({"glyph": gid_of.get(nm), "glyph_name": nm, "dx": _num(dx), "dy": _num(dy)})
            r["components"] = comps
            r["seac"] = True
        if cons:
            if not t.seac:
                st["simple"] += 1
            r["contours"], r["points"] = len(cons), npts
            r["bbox"] = _bounds(cons)
            st["contours"] += len(cons)
            st["points"] += npts
            st["max_points"] = max(st["max_points"], npts)
            st["max_contours"] = max(st["max_contours"], len(cons))
            total += npts
            if total <= MAX_POINTS_TOTAL:
                r["outline"], r["path"] = _strings(cons)
        elif not t.seac:
            r["empty"] = True
            st["empty"] += 1
        out.append(r)
    if total > MAX_POINTS_TOTAL:
        problems.append(f"outline strings omitted past {MAX_POINTS_TOTAL} points (raw font kept)")
    if warn:
        for p in problems:
            warn(p)
    if problems:
        info["problems"] = problems
    res = {"stats": st, "outline_type": "cubic (Type 1 charstrings)",
           "units": "glyph space (FontMatrix maps it to text space; usually 1000 units per em), y up, baseline y=0; "
                    "outline: 'x,y' on-curve, '~x,y' off-curve (two cubic control points before each curve end point), "
                    "contours separated by ' | '; path: SVG path with cubic C segments; width/advance and lsb from "
                    "hsbw/sbw; seac accents as components (accent offset = adx + sbx - asb); codes = encoding codes; "
                    "unicode = guess from the glyph name",
           "list": out}
    return info, res
