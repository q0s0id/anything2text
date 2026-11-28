"""CFF (Compact Font Format, Adobe TN #5176) + Type 2 charstrings (TN #5177) -> per-glyph outlines (stdlib only).

``decode_cff`` parses the header, Name / Top DICT / String / Global Subr INDEXes, the Top DICT (font info strings,
FontMatrix, FontBBox, charset, CharStrings, Private, CID ROS / FDArray / FDSelect), each Private DICT (Subrs,
defaultWidthX, nominalWidthX, hint values) and interprets every Type 2 charstring: width, hints (stem counts,
hintmask bytes), rmoveto/h/v, line and curve operators incl. hh/vv/hv/vh variants, flex / hflex / hflex1 /
flex1, local + global subroutines with bias, arithmetic/storage operators, seac-style endchar accents (reported
as base + accent components, like fontTools). Each glyph gives the same record shape as TrueType glyf glyphs:
contours, points, exact bbox (curve extrema), lossless point list ('x,y' on-curve, '~x,y' cubic control points)
and an SVG path with cubic 'C' segments. CFF2 (variable) tables are not interpreted here.
"""
import struct

from .cff_data import STANDARD_ENCODING, STANDARD_STRINGS

MAX_GLYPHS = 65536
MAX_POINTS_TOTAL = 20_000_000
MAX_OPS = 200_000      # per glyph, guards against hostile subroutine loops
MAX_DEPTH = 32


class CFFError(Exception):
    pass


def _num(v):
    if isinstance(v, float):
        v = round(v, 6)
        return int(v) if v == int(v) else v
    return v


# ---------------------------------------------------------------- INDEX / DICT

def read_index(b: bytes, p: int):
    """-> (list of bytes, end offset)."""
    if p + 2 > len(b):
        raise CFFError(f"INDEX at {p} runs past the table")
    count = struct.unpack_from(">H", b, p)[0]
    if count == 0:
        return [], p + 2
    osz = b[p + 2]
    if not 1 <= osz <= 4:
        raise CFFError(f"INDEX at {p}: offSize {osz}")
    q = p + 3
    if q + (count + 1) * osz > len(b):
        raise CFFError(f"INDEX at {p}: offset array runs past the table")
    offs = [int.from_bytes(b[q + i * osz:q + (i + 1) * osz], "big") for i in range(count + 1)]
    base = q + (count + 1) * osz - 1
    if offs[0] != 1 or any(offs[i] > offs[i + 1] for i in range(count)) or base + offs[-1] > len(b):
        raise CFFError(f"INDEX at {p}: bad offsets")
    return [b[base + offs[i]:base + offs[i + 1]] for i in range(count)], base + offs[-1]


def _real(b, i):
    s = ""
    while i < len(b):
        x = b[i]
        i += 1
        for n in (x >> 4, x & 15):
            if n == 0xF:
                try:
                    return float(s) if s not in ("", "-") else 0.0, i
                except ValueError:
                    return 0.0, i
            s += "0123456789.EE?-"[n] + ("-" if n == 0xC else "")
    raise CFFError("real number runs past DICT")


def read_dict(b: bytes):
    """-> {op: [operands]}; escaped ops are 1200 + x."""
    d, ops, i = {}, [], 0
    while i < len(b):
        b0 = b[i]
        if b0 <= 21:
            op = b0
            i += 1
            if b0 == 12:
                if i >= len(b):
                    raise CFFError("escape at DICT end")
                op = 1200 + b[i]
                i += 1
            d[op] = ops
            ops = []
        elif b0 == 28:
            ops.append(struct.unpack_from(">h", b, i + 1)[0]); i += 3
        elif b0 == 29:
            ops.append(struct.unpack_from(">i", b, i + 1)[0]); i += 5
        elif b0 == 30:
            v, i = _real(b, i + 1); ops.append(v)
        elif 32 <= b0 <= 246:
            ops.append(b0 - 139); i += 1
        elif 247 <= b0 <= 250:
            ops.append((b0 - 247) * 256 + b[i + 1] + 108); i += 2
        elif 251 <= b0 <= 254:
            ops.append(-(b0 - 251) * 256 - b[i + 1] - 108); i += 2
        else:
            raise CFFError(f"DICT byte {b0} reserved")
    return d


TOP_STRINGS = {0: "version", 1: "Notice", 1200: "Copyright", 2: "FullName", 3: "FamilyName", 4: "Weight", 1221: "PostScript",
               1222: "BaseFontName", 1238: "FontName"}
TOP_NUMS = {1201: "isFixedPitch", 1202: "ItalicAngle", 1203: "UnderlinePosition", 1204: "UnderlineThickness",
            1205: "PaintType", 1206: "CharstringType", 1207: "FontMatrix", 13: "UniqueID", 5: "FontBBox", 1208: "StrokeWidth",
            14: "XUID", 15: "charset", 16: "Encoding", 17: "CharStrings", 18: "Private", 1220: "SyntheticBase",
            1230: "ROS", 1231: "CIDFontVersion", 1232: "CIDFontRevision", 1233: "CIDFontType", 1234: "CIDCount",
            1235: "UIDBase", 1236: "FDArray", 1237: "FDSelect"}
PRIV_NAMES = {6: "BlueValues", 7: "OtherBlues", 8: "FamilyBlues", 9: "FamilyOtherBlues", 1209: "BlueScale", 1210: "BlueShift",
              1211: "BlueFuzz", 10: "StdHW", 11: "StdVW", 1212: "StemSnapH", 1213: "StemSnapV", 1214: "ForceBold",
              1217: "LanguageGroup", 1218: "ExpansionFactor", 1219: "initialRandomSeed", 19: "Subrs", 20: "defaultWidthX",
              21: "nominalWidthX"}
DELTA = {"BlueValues", "OtherBlues", "FamilyBlues", "FamilyOtherBlues", "StemSnapH", "StemSnapV"}


def _sid(strings, sid):
    if sid < len(STANDARD_STRINGS):
        return STANDARD_STRINGS[sid]
    k = sid - len(STANDARD_STRINGS)
    return strings[k].decode("latin-1") if 0 <= k < len(strings) else f"sid{sid}"


def _bias(n):
    return 107 if n < 1240 else 1131 if n < 33900 else 32768


def _private(b, size, off, problems, label):
    """-> dict with named values, subrs list, defaultWidthX, nominalWidthX."""
    if size < 0 or off < 0 or off + size > len(b):
        problems.append(f"{label}: Private DICT {off}+{size} outside the table")
        return {"info": {}, "subrs": [], "dw": 0, "nw": 0}
    pd = read_dict(b[off:off + size])
    info = {}
    for op, v in pd.items():
        name = PRIV_NAMES.get(op, f"op{op}")
        if name in DELTA:
            acc, out = 0, []
            for x in v:
                acc += x
                out.append(_num(acc))
            v = out
        info[name] = [_num(x) for x in v] if len(v) != 1 else _num(v[0])
    subrs = []
    if 19 in pd and pd[19]:
        try:
            subrs, _ = read_index(b, off + int(pd[19][0]))
        except CFFError as ex:
            problems.append(f"{label}: local Subrs: {ex}")
        info["Subrs"] = len(subrs)
    return {"info": info, "subrs": subrs, "dw": pd.get(20, [0])[0], "nw": pd.get(21, [0])[0]}


def _charset(b, off, n, strings, cid, problems):
    """-> (format label, list of names per gid)."""
    if off in (0, 1, 2) and not cid:
        if off == 0:
            return "ISOAdobe (predefined)", [STANDARD_STRINGS[i] if i < 229 else f"gid{i}" for i in range(n)]
        return ("Expert (predefined)" if off == 1 else "ExpertSubset (predefined)"), [f"gid{i}" for i in range(n)]
    sids = [0]
    fmt = b[off] if off < len(b) else -1
    p = off + 1
    try:
        if fmt == 0:
            sids += list(struct.unpack_from(f">{n - 1}H", b, p))
        elif fmt in (1, 2):
            while len(sids) < n:
                first = struct.unpack_from(">H", b, p)[0]
                left = b[p + 2] if fmt == 1 else struct.unpack_from(">H", b, p + 2)[0]
                p += 3 if fmt == 1 else 4
                sids += range(first, first + left + 1)
            sids = sids[:n]
        else:
            problems.append(f"charset format {fmt} unknown")
            return f"format {fmt}", [f"gid{i}" for i in range(n)]
    except struct.error:
        problems.append("charset runs past the table")
        sids += [None] * (n - len(sids))
    names = [(".notdef" if i == 0 else f"cid{s:05d}" if cid else _sid(strings, s)) if s is not None else f"gid{i}"
             for i, s in enumerate(sids)]
    return f"format {fmt}", names


def _encoding(b, off, names, strings, problems):
    """Custom CFF Encoding (format 0 / 1, optional supplements) -> {code: glyph name}."""
    out = {}
    try:
        fmt = b[off]
        p = off + 1
        if fmt & 0x7F == 0:
            nc = b[p]
            for i in range(nc):
                if i + 1 < len(names) and b[p + 1 + i]:  # code 0 = unencoded glyph (fontTools / FontForge writers)
                    out[b[p + 1 + i]] = names[i + 1]
            p += 1 + nc
        elif fmt & 0x7F == 1:
            nr = b[p]
            gid = 1
            for i in range(nr):
                first, left = b[p + 1 + 2 * i], b[p + 2 + 2 * i]
                for c in range(first, min(first + left, 255) + 1):
                    if gid < len(names):
                        out[c] = names[gid]
                    gid += 1
            p += 1 + 2 * nr
        else:
            problems.append(f"Encoding format {fmt & 0x7F} unknown")
            return out
        if fmt & 0x80:
            ns = b[p]
            for i in range(ns):
                code, sid = struct.unpack_from(">BH", b, p + 1 + 3 * i)
                out.setdefault(code, _sid(strings, sid))
    except (IndexError, struct.error):
        problems.append("Encoding runs past the table")
    return {k: out[k] for k in sorted(out)}


def _fdselect(b, off, n, problems):
    fmt = b[off] if off < len(b) else -1
    try:
        if fmt == 0:
            return list(b[off + 1:off + 1 + n]) + [0] * max(0, n - (len(b) - off - 1))
        if fmt == 3:
            nr = struct.unpack_from(">H", b, off + 1)[0]
            out = [0] * n
            p = off + 3
            for _ in range(nr):
                first, fd, nxt = struct.unpack_from(">HBH", b, p)
                for g in range(first, min(nxt, n)):
                    out[g] = fd
                p += 3
            return out
    except struct.error:
        pass
    problems.append(f"FDSelect format {fmt} unreadable")
    return [0] * n


# ---------------------------------------------------------------- Type 2 charstrings

class _T2:
    def __init__(self, gsubrs, lsubrs, nw, dw):
        self.gs, self.ls, self.nw, self.dw = gsubrs, lsubrs, nw, dw
        self.gb, self.lb = _bias(len(gsubrs)), _bias(len(lsubrs))
        self.st, self.x, self.y = [], 0, 0
        self.width = None
        self.stems = 0
        self.contours, self.cur = [], None
        self.trans = [0] * 32
        self.ops = 0
        self.seac = None
        self.hintmask_bytes = 0
        self.done = False

    def _w(self, extra):
        if self.width is None:
            self.width = self.nw + self.st.pop(0) if extra else self.dw

    def _close(self):
        if self.cur is not None and len(self.cur) > 1:
            self.contours.append(self.cur)
        self.cur = None

    def _move(self, dx, dy):
        self._close()
        self.x += dx; self.y += dy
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

    def _alt(self, a, horiz):
        while len(a) >= 4:
            last = len(a) == 5
            if horiz:
                dxa, dxb, dyb, dyc = a[:4]
                dxc = a[4] if last else 0
                self._curve(dxa, 0, dxb, dyb, dxc, dyc)
            else:
                dya, dxb, dyb, dxc = a[:4]
                dyc = a[4] if last else 0
                self._curve(0, dya, dxb, dyb, dxc, dyc)
            a = a[5:] if last else a[4:]
            horiz = not horiz

    def run(self, cs: bytes, depth=0):
        if depth > MAX_DEPTH:
            raise CFFError("subroutine nesting too deep")
        i, n, st = 0, len(cs), self.st
        while i < n and not self.done:
            self.ops += 1
            if self.ops > MAX_OPS:
                raise CFFError("too many operators")
            b0 = cs[i]
            i += 1
            if b0 >= 32 or b0 == 28:
                if b0 == 28:
                    st.append(struct.unpack_from(">h", cs, i)[0]); i += 2
                elif b0 <= 246:
                    st.append(b0 - 139)
                elif b0 <= 250:
                    st.append((b0 - 247) * 256 + cs[i] + 108); i += 1
                elif b0 <= 254:
                    st.append(-(b0 - 251) * 256 - cs[i] - 108); i += 1
                else:
                    st.append(struct.unpack_from(">i", cs, i)[0] / 65536); i += 4
                if len(st) > 513:
                    raise CFFError("argument stack overflow")
                continue
            if b0 in (1, 3, 18, 23):          # hstem vstem hstemhm vstemhm
                self._w(len(st) % 2)
                self.stems += len(st) // 2
            elif b0 in (19, 20):              # hintmask cntrmask
                self._w(len(st) % 2)
                self.stems += len(st) // 2
                k = (self.stems + 7) // 8
                self.hintmask_bytes += k
                i += k
            elif b0 == 21:
                self._w(len(st) > 2)
                self._move(st[-2], st[-1])
            elif b0 == 22:
                self._w(len(st) > 1)
                self._move(st[-1], 0)
            elif b0 == 4:
                self._w(len(st) > 1)
                self._move(0, st[-1])
            elif b0 == 5:
                for k in range(0, len(st) - 1, 2):
                    self._line(st[k], st[k + 1])
            elif b0 in (6, 7):
                h = b0 == 6
                for v in st:
                    self._line(v, 0) if h else self._line(0, v)
                    h = not h
            elif b0 == 8:
                for k in range(0, len(st) - 5, 6):
                    self._curve(*st[k:k + 6])
            elif b0 == 24:
                k = 0
                while len(st) - k >= 8:
                    self._curve(*st[k:k + 6]); k += 6
                if len(st) - k < 2:
                    raise CFFError(f"rcurveline: {len(st)} arguments, no closing line")
                self._line(st[k], st[k + 1])
            elif b0 == 25:
                k = 0
                while len(st) - k >= 8:
                    self._line(st[k], st[k + 1]); k += 2
                if len(st) - k < 6:
                    raise CFFError(f"rlinecurve: {len(st)} arguments, no closing curve")
                self._curve(*st[k:k + 6])
            elif b0 == 26:
                a = st[:]
                dx1 = a.pop(0) if len(a) % 2 else 0
                for k in range(0, len(a) - 3, 4):
                    self._curve(dx1, a[k], a[k + 1], a[k + 2], 0, a[k + 3]); dx1 = 0
            elif b0 == 27:
                a = st[:]
                dy1 = a.pop(0) if len(a) % 2 else 0
                for k in range(0, len(a) - 3, 4):
                    self._curve(a[k], dy1, a[k + 1], a[k + 2], a[k + 3], 0); dy1 = 0
            elif b0 in (30, 31):
                self._alt(st[:], b0 == 31)
            elif b0 in (10, 29):
                if not st:
                    raise CFFError("callsubr with empty stack")
                subrs, bias = (self.ls, self.lb) if b0 == 10 else (self.gs, self.gb)
                k = int(st.pop()) + bias
                if not 0 <= k < len(subrs):
                    raise CFFError(f"{'callsubr' if b0 == 10 else 'callgsubr'} index {k} out of range ({len(subrs)})")
                self.run(subrs[k], depth + 1)
                continue
            elif b0 == 11:
                return
            elif b0 == 14:
                self._w(len(st) in (1, 5))
                if len(st) == 4:
                    self.seac = tuple(st)
                self._close()
                self.done = True
            elif b0 == 12:
                if i >= n:
                    raise CFFError("escape at charstring end")
                e = cs[i]
                i += 1
                if self._esc(e, st):
                    continue
            else:
                raise CFFError(f"reserved operator {b0}")
            st.clear()

    def _esc(self, e, st):
        """Escaped operator; returns True when the stack must be kept (arithmetic)."""
        if e == 35 and len(st) >= 13:
            self._curve(*st[0:6]); self._curve(*st[6:12])
        elif e == 34 and len(st) >= 7:
            dx1, dx2, dy2, dx3, dx4, dx5, dx6 = st[:7]
            self._curve(dx1, 0, dx2, dy2, dx3, 0); self._curve(dx4, 0, dx5, -dy2, dx6, 0)
        elif e == 36 and len(st) >= 9:
            dx1, dy1, dx2, dy2, dx3, dx4, dx5, dy5, dx6 = st[:9]
            self._curve(dx1, dy1, dx2, dy2, dx3, 0); self._curve(dx4, 0, dx5, dy5, dx6, -(dy1 + dy2 + dy5))
        elif e == 37 and len(st) >= 11:
            a = st[:11]
            dx = sum(a[0:10:2]); dy = sum(a[1:10:2])
            if abs(dx) > abs(dy):
                dx6, dy6 = a[10], -dy
            else:
                dx6, dy6 = -dx, a[10]
            self._curve(*a[0:6]); self._curve(a[6], a[7], a[8], a[9], dx6, dy6)
        elif e == 0:
            pass  # dotsection: deprecated Type 1 leftover, a no-op in Type 2 (fontTools / FreeType ignore it)
        elif e in (3, 4, 5, 9, 10, 11, 12, 14, 15, 18, 20, 21, 22, 24, 26, 27, 28, 29, 30):
            self._arith(e, st)
            return True
        else:
            raise CFFError(f"escaped operator 12 {e} unsupported")
        return False

    def _arith(self, e, st):
        try:
            if e == 3: b, a = st.pop(), st.pop(); st.append(int(bool(a and b)))
            elif e == 4: b, a = st.pop(), st.pop(); st.append(int(bool(a or b)))
            elif e == 5: st.append(int(not st.pop()))
            elif e == 9: st.append(abs(st.pop()))
            elif e == 10: b, a = st.pop(), st.pop(); st.append(a + b)
            elif e == 11: b, a = st.pop(), st.pop(); st.append(a - b)
            elif e == 12: b, a = st.pop(), st.pop(); st.append(a / b if b else 0)
            elif e == 14: st.append(-st.pop())
            elif e == 15: b, a = st.pop(), st.pop(); st.append(int(a == b))
            elif e == 18: st.pop()
            elif e == 20: k = int(st.pop()); self.trans[k % 32] = st.pop()
            elif e == 21: st.append(self.trans[int(st.pop()) % 32])
            elif e == 22: v2, v1, s2, s1 = st.pop(), st.pop(), st.pop(), st.pop(); st.append(s1 if v1 <= v2 else s2)
            elif e == 24: b, a = st.pop(), st.pop(); st.append(a * b)
            elif e == 26: st.append(abs(st.pop()) ** 0.5)
            elif e == 27: st.append(st[-1])
            elif e == 28: st[-1], st[-2] = st[-2], st[-1]
            elif e == 29:
                k = int(st.pop()); st.append(st[-1 - k] if 0 <= k < len(st) else st[-1])
            elif e == 30:
                j, n = int(st.pop()), int(st.pop())
                if 0 < n <= len(st):
                    seg = st[-n:]; j %= n
                    st[-n:] = seg[-j:] + seg[:-j] if j else seg
        except IndexError:
            raise CFFError(f"stack underflow in 12 {e}") from None


def _cubic_ext(a, b, c, d):
    """t in (0,1) where the cubic's derivative is 0."""
    qa, qb, qc = -a + 3 * b - 3 * c + d, 2 * (a - 2 * b + c), b - a
    qa *= 3; qb *= 3; qc *= 3
    out = []
    if abs(qa) < 1e-12:
        if abs(qb) > 1e-12:
            out.append(-qc / qb)
    else:
        disc = qb * qb - 4 * qa * qc
        if disc >= 0:
            r = disc ** 0.5
            out += [(-qb + r) / (2 * qa), (-qb - r) / (2 * qa)]
    return [t for t in out if 0 < t < 1]


def _bounds(contours):
    xs, ys = [], []
    for c in contours:
        px, py = c[0][1]
        xs.append(px); ys.append(py)
        for seg in c[1:]:
            if seg[0] == "C":
                (x1, y1), (x2, y2), (x3, y3) = seg[1:]
                for vals, acc in (((px, x1, x2, x3), xs), ((py, y1, y2, y3), ys)):
                    for t in _cubic_ext(*vals):
                        m = 1 - t
                        acc.append(m * m * m * vals[0] + 3 * m * m * t * vals[1] + 3 * m * t * t * vals[2] + t * t * t * vals[3])
            px, py = seg[-1]
            xs.append(px); ys.append(py)
    if not xs:
        return None
    return [_num(round(min(xs), 4)), _num(round(min(ys), 4)), _num(round(max(xs), 4)), _num(round(max(ys), 4))]


def _strings(contours):
    pts, path = [], []
    f = lambda p: f"{_num(p[0])},{_num(p[1])}"
    g = lambda p: f"{_num(p[0])} {_num(p[1])}"
    for c in contours:
        q = [f(c[0][1])]
        out = [f"M{g(c[0][1])}"]
        for seg in c[1:]:
            if seg[0] == "L":
                q.append(f(seg[1])); out.append(f"L{g(seg[1])}")
            else:
                q += ["~" + f(seg[1]), "~" + f(seg[2]), f(seg[3])]
                out.append(f"C{g(seg[1])} {g(seg[2])} {g(seg[3])}")
        pts.append(" ".join(q))
        path.append(" ".join(out) + " Z")
    return " | ".join(pts), " ".join(path)


def interpret(cs, gsubrs, lsubrs, nw, dw):
    """One charstring -> _T2 state (contours = lists of ('M', p) / ('L', p) / ('C', p1, p2, p3); width; seac)."""
    t = _T2(gsubrs, lsubrs, nw, dw)
    t.run(cs)
    t._close()
    if t.width is None:
        t.width = dw
    return t


# ---------------------------------------------------------------- table

def decode_cff(b: bytes, metrics=None, names=None, warn=None, keep=None):
    """CFF table -> (cff info dict, glyphs dict like fonts_glyf.decode_glyphs, list of CFF glyph names)."""
    if len(b) < 4:
        raise CFFError("CFF table shorter than its header")
    major, minor, hdr, osz = b[0], b[1], b[2], b[3]
    if major != 1:
        raise CFFError(f"CFF major version {major} (only 1 handled here)")
    problems = []
    names_idx, p = read_index(b, hdr)
    tops, p = read_index(b, p)
    strings, p = read_index(b, p)
    gsubrs, p = read_index(b, p)
    if not tops:
        raise CFFError("no Top DICT")
    if len(tops) > 1:
        problems.append(f"{len(tops)} fonts in this CFF (FontSet); only the first decoded")
    td = read_dict(tops[0])
    info = {"version": f"{major}.{minor}", "header_size": hdr, "offSize": osz,
            "font_name": names_idx[0].decode("latin-1") if names_idx else None, "strings": len(strings),
            "global_subrs": len(gsubrs)}
    top = {}
    for op, v in td.items():
        if op in TOP_STRINGS and v:
            top[TOP_STRINGS[op]] = _sid(strings, int(v[0]))
        elif op == 1230 and len(v) == 3:
            top["ROS"] = f"{_sid(strings, int(v[0]))}-{_sid(strings, int(v[1]))}-{_num(v[2])}"
        elif op not in (15, 17, 18, 1236, 1237, 16):
            top[TOP_NUMS.get(op, f"op{op}")] = [_num(x) for x in v] if len(v) != 1 else _num(v[0])
    info["top_dict"] = top
    ct = td.get(1206, [2])[0]
    if ct != 2:
        raise CFFError(f"CharstringType {ct} not supported")
    if 17 not in td:
        raise CFFError("Top DICT has no CharStrings")
    css, _ = read_index(b, int(td[17][0]))
    n = min(len(css), MAX_GLYPHS)
    cid = 1230 in td
    info["cid_keyed"] = cid
    info["charstrings"] = len(css)
    cs_fmt, cff_names = _charset(b, int(td.get(15, [0])[0]), n, strings, cid, problems)
    info["charset"] = cs_fmt
    enc = int(td.get(16, [0])[0])
    info["encoding"] = {0: "Standard", 1: "Expert"}.get(enc, f"custom at {enc}") if not cid else None
    if not cid and enc > 1:
        em = _encoding(b, enc, cff_names, strings, problems)
        if em:
            info["encoding_map"] = em
    if cid:
        fds = []
        if 1236 in td:
            for k, fdb in enumerate(read_index(b, int(td[1236][0]))[0]):
                fd = read_dict(fdb)
                pr = _private(b, int(fd[18][0]), int(fd[18][1]), problems, f"FD {k}") if 18 in fd and len(fd[18]) == 2 else \
                    {"info": {}, "subrs": [], "dw": 0, "nw": 0}
                pr["name"] = _sid(strings, int(fd[1238][0])) if 1238 in fd else None
                if 1207 in fd and len(fd[1207]) == 6:
                    pr["info"] = dict(pr["info"], FontMatrix=list(fd[1207]))  # unrounded: it scales every width
                fds.append(pr)
        if not fds:
            raise CFFError("CID font without FDArray")
        sel = _fdselect(b, int(td[1237][0]), n, problems) if 1237 in td else [0] * n
        info["fd_array"] = [{"name": f["name"], **f["info"]} for f in fds]
        info["fd_select_counts"] = {str(k): sel.count(k) for k in sorted(set(sel))}
    else:
        if 18 not in td or len(td[18]) != 2:
            raise CFFError("Top DICT has no Private DICT")
        fds = [_private(b, int(td[18][0]), int(td[18][1]), problems, "Private")]
        sel = [0] * n
        info["private"] = fds[0]["info"]

    names = dict(names or {})
    st = {"glyphs": n, "simple": 0, "composite": 0, "empty": 0, "damaged": 0, "contours": 0, "points": 0,
          "instruction_bytes": 0, "max_points": 0, "max_contours": 0, "charstring_bytes": 0, "hint_stems": 0}
    out, total = [], 0
    gid_of = {nm: i for i, nm in enumerate(cff_names)}
    for gid in range(n):
        r = {"gid": gid, "name": names.get(gid) or cff_names[gid]}
        if metrics and gid < len(metrics):
            r["advance"], lsb = metrics[gid]
            if lsb is not None:
                r["lsb"] = lsb
        fd = fds[sel[gid]] if sel[gid] < len(fds) else fds[0]
        st["charstring_bytes"] += len(css[gid])
        try:
            t = interpret(css[gid], gsubrs, fd["subrs"], fd["nw"], fd["dw"])
        except (CFFError, struct.error, IndexError, ZeroDivisionError, OverflowError, ValueError) as ex:
            r["problem"] = f"charstring damaged: {ex}"
            st["damaged"] += 1
            out.append(r)
            continue
        if keep is not None:
            keep[gid] = t
        r["width"] = _num(t.width)
        if t.stems:
            r["stems"] = t.stems
            st["hint_stems"] += t.stems
        if t.hintmask_bytes:
            r["hintmask_bytes"] = t.hintmask_bytes
        cons = t.contours
        npts = sum(1 + sum(1 if s[0] == "L" else 3 for s in c[1:]) for c in cons)
        if t.seac:
            st["composite"] += 1
            adx, ady, bchar, achar = t.seac
            comps = []
            for code, dx, dy in ((bchar, 0, 0), (achar, adx, ady)):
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
        problems.append(f"outline strings omitted past {MAX_POINTS_TOTAL} points (raw CFF table kept)")
    if len(css) > MAX_GLYPHS:
        problems.append(f"only the first {MAX_GLYPHS} of {len(css)} glyphs decoded")
    if warn:
        for pr in problems:
            warn(pr)
    if problems:
        info["problems"] = problems
    res = {"stats": st, "outline_type": "cubic (CFF Type 2 charstrings)",
           "units": "font units (unitsPerEm per em), y up, baseline y=0; outline: 'x,y' on-curve, '~x,y' off-curve (two cubic "
                    "control points before each curve end point), contours separated by ' | '; path: SVG path with cubic C "
                    "segments; width: charstring advance (defaultWidthX or nominalWidthX + operand); seac accents as components",
           "list": out}
    return info, res, cff_names
