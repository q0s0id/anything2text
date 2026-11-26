"""TrueType glyph data: glyf/loca/hmtx decoding and the WOFF2 glyf/loca/hmtx transform reversal (stdlib only).

``decode_glyphs`` turns glyf + loca (+ hmtx) into one record per glyph: advance width / left side bearing,
contour + point counts, bbox, instruction byte count, the outline as a lossless point list
(``"x,y"`` on-curve, ``"~x,y"`` off-curve, contours separated by ``" | "``) and as an SVG path (quadratic
TrueType curves, implied on-curve midpoints made explicit, font units, y up), OVERLAP_SIMPLE flag, and composite
components (glyph, offset or anchor points, scale / 2x2 matrix, flags).

``woff2_reconstruct_glyf`` reverses the WOFF2 glyf transform (W3C WOFF2 section 5.1: nContour, nPoints, flag,
glyph (triplet-encoded coordinates + 255UInt16 instruction lengths), composite, bbox (bitmap + values) and
instruction streams, optional overlapSimpleBitmap) into the original glyf + loca tables, encoded the way the
reference decoder (google/woff2) does: flags with repeat runs, short/same x/y forms, each glyph padded to 4
bytes, loca in the transform's indexFormat. ``woff2_reconstruct_hmtx`` reverses the hmtx transform (absent
left side bearings = glyph xMin).
"""
from __future__ import annotations

import struct

MAX_GLYPHS = 65536
MAX_POINTS_TOTAL = 20_000_000

ON_CURVE, X_SHORT, Y_SHORT, REPEAT, X_SAME, Y_SAME, OVERLAP_SIMPLE = 1, 2, 4, 8, 0x10, 0x20, 0x40
C_WORDS, C_XY, C_ROUND, C_SCALE, C_MORE, C_XYSCALE, C_2X2, C_INSTR, C_MYMETRICS, C_OVERLAP, C_SCALED_OFS, C_UNSCALED_OFS = (
    1, 2, 4, 8, 0x20, 0x40, 0x80, 0x100, 0x200, 0x400, 0x800, 0x1000)
COMPONENT_FLAG_NAMES = {C_ROUND: "ROUND_XY_TO_GRID", C_MYMETRICS: "USE_MY_METRICS", C_OVERLAP: "OVERLAP_COMPOUND",
                        C_SCALED_OFS: "SCALED_COMPONENT_OFFSET", C_UNSCALED_OFS: "UNSCALED_COMPONENT_OFFSET"}


class GlyfError(ValueError):
    pass


def _num(v):
    return int(v) if v == int(v) else v


def _f2dot14(v):
    return round(v / 16384, 6)


# ---------------------------------------------------------------- glyf parsing

def parse_glyph(g: bytes):
    """One glyph's bytes -> dict (raises struct.error / GlyfError on damage). Empty bytes -> None."""
    if not g:
        return None
    nc, x0, y0, x1, y1 = struct.unpack_from(">hhhhh", g, 0)
    rec = {"contours": nc, "bbox": [x0, y0, x1, y1]}
    p = 10
    if nc >= 0:
        ends = list(struct.unpack_from(f">{nc}H", g, p))
        p += 2 * nc
        il = struct.unpack_from(">H", g, p)[0]
        p += 2
        if p + il > len(g):
            raise GlyfError("instructions run past glyph end")
        rec["instructions"] = il
        p += il
        npts = ends[-1] + 1 if nc else 0
        if any(b <= a for a, b in zip(ends, ends[1:])):
            raise GlyfError("endPtsOfContours not increasing")
        flags = []
        while len(flags) < npts:
            f = g[p]
            p += 1
            if f & REPEAT:
                r = g[p]
                p += 1
                flags.extend([f] * (r + 1))
            else:
                flags.append(f)
        flags = flags[:npts]
        xs, ys = [], []
        for coords, short, same in ((xs, X_SHORT, X_SAME), (ys, Y_SHORT, Y_SAME)):
            v = 0
            for f in flags:
                if f & short:
                    d = g[p]
                    p += 1
                    v += d if f & same else -d
                elif not f & same:
                    v += struct.unpack_from(">h", g, p)[0]
                    p += 2
                coords.append(v)
        if p > len(g):
            raise GlyfError("coordinates run past glyph end")
        rec["points"] = npts
        rec["_pts"] = (ends, flags, xs, ys)
        if flags and flags[0] & OVERLAP_SIMPLE:
            rec["overlap"] = True
    else:
        comps = []
        il = 0
        while True:
            fl, gi = struct.unpack_from(">HH", g, p)
            p += 4
            c = {"glyph": gi}
            if fl & C_WORDS:
                a, b = struct.unpack_from(">hh" if fl & C_XY else ">HH", g, p)
                p += 4
            else:
                a, b = struct.unpack_from(">bb" if fl & C_XY else ">BB", g, p)
                p += 2
            if fl & C_XY:
                c["dx"], c["dy"] = a, b
            else:
                c["anchor_points"] = [a, b]
            if fl & C_SCALE:
                c["scale"] = _f2dot14(struct.unpack_from(">h", g, p)[0])
                p += 2
            elif fl & C_XYSCALE:
                c["scale_xy"] = [_f2dot14(v) for v in struct.unpack_from(">hh", g, p)]
                p += 4
            elif fl & C_2X2:
                c["matrix"] = [_f2dot14(v) for v in struct.unpack_from(">hhhh", g, p)]
                p += 8
            names = [n for b, n in COMPONENT_FLAG_NAMES.items() if fl & b]
            if names:
                c["flags"] = names
            comps.append(c)
            if len(comps) > 4096:
                raise GlyfError("too many components")
            if not fl & C_MORE:
                break
        if fl & C_INSTR:
            il = struct.unpack_from(">H", g, p)[0]
            p += 2
            if p + il > len(g):
                raise GlyfError("instructions run past glyph end")
        rec["components"] = comps
        rec["instructions"] = il
    return rec


def outline_strings(ends, flags, xs, ys):
    """-> (lossless point list string, SVG path)."""
    pts, path = [], []
    s = 0
    for e in ends:
        c = [(xs[i], ys[i], bool(flags[i] & ON_CURVE)) for i in range(s, e + 1)]
        s = e + 1
        pts.append(" ".join(f"{x},{y}" if on else f"~{x},{y}" for x, y, on in c))
        if not c:
            continue
        # start at an on-curve point (or the midpoint of the first two off-curve points)
        k = next((i for i, q in enumerate(c) if q[2]), None)
        if k is None:
            start = ((c[0][0] + c[1][0]) / 2, (c[0][1] + c[1][1]) / 2) if len(c) > 1 else c[0][:2]
            seq = c[1:] + c[:1] if len(c) > 1 else []
        else:
            start = c[k][:2]
            seq = c[k + 1:] + c[:k]
        out = [f"M{_num(start[0])} {_num(start[1])}"]
        ctrl = None
        for x, y, on in seq + [(start[0], start[1], True)]:
            if on:
                out.append(f"Q{_num(ctrl[0])} {_num(ctrl[1])} {_num(x)} {_num(y)}" if ctrl else f"L{_num(x)} {_num(y)}")
                ctrl = None
            else:
                if ctrl:
                    mx, my = (ctrl[0] + x) / 2, (ctrl[1] + y) / 2
                    out.append(f"Q{_num(ctrl[0])} {_num(ctrl[1])} {_num(mx)} {_num(my)}")
                ctrl = (x, y)
        if len(out) > 1 and out[-1] == f"L{_num(start[0])} {_num(start[1])}":
            out.pop()
        path.append(" ".join(out) + " Z")
    return " | ".join(pts), " ".join(path)


def parse_loca(loca: bytes, n: int, fmt: int):
    if fmt == 0:
        cnt = min(n + 1, len(loca) // 2)
        return [v * 2 for v in struct.unpack_from(f">{cnt}H", loca, 0)]
    cnt = min(n + 1, len(loca) // 4)
    return list(struct.unpack_from(f">{cnt}I", loca, 0))


def parse_hmtx(hmtx: bytes, n: int, nh: int):
    """-> list of (advance, lsb) per glyph (lsb None when the table is short)."""
    adv, lsb = [], []
    nh = min(nh, n) if nh else 0
    p = 0
    for _ in range(nh):
        if p + 4 > len(hmtx):
            break
        a, l = struct.unpack_from(">Hh", hmtx, p)
        adv.append(a)
        lsb.append(l)
        p += 4
    last = adv[-1] if adv else None
    for _ in range(n - len(adv)):
        adv.append(last)
        if p + 2 <= len(hmtx):
            lsb.append(struct.unpack_from(">h", hmtx, p)[0])
            p += 2
        else:
            lsb.append(None)
    return list(zip(adv, lsb))


def decode_glyphs(glyf: bytes, loca: bytes, num_glyphs: int, loca_fmt: int, hmtx: bytes | None = None,
                  num_hmetrics: int = 0, names: dict | None = None, warn=None):
    """-> dict with stats + per-glyph list."""
    names = names or {}
    n = min(num_glyphs, MAX_GLYPHS)
    offs = parse_loca(loca, n, loca_fmt)
    metrics = parse_hmtx(hmtx, n, num_hmetrics) if hmtx else []
    st = {"glyphs": n, "simple": 0, "composite": 0, "empty": 0, "damaged": 0, "contours": 0, "points": 0,
          "instruction_bytes": 0, "max_points": 0, "max_contours": 0}
    out = []
    problems = []
    total_pts = 0
    if len(offs) < n + 1:
        problems.append(f"loca has {len(offs)} entries, numGlyphs + 1 = {n + 1}")
    for gid in range(n):
        r = {"gid": gid}
        if gid in names:
            r["name"] = names[gid]
        if gid < len(metrics):
            r["advance"], lsb = metrics[gid]
            if lsb is not None:
                r["lsb"] = lsb
        if gid + 1 < len(offs):
            a, b = offs[gid], offs[gid + 1]
            if b < a or b > len(glyf):
                r["problem"] = f"loca range {a}..{b} invalid (glyf {len(glyf)} bytes)"
                st["damaged"] += 1
                out.append(r)
                continue
            try:
                g = parse_glyph(glyf[a:b])
            except (struct.error, IndexError, GlyfError) as ex:
                r["problem"] = f"glyph data damaged: {ex}"
                st["damaged"] += 1
                out.append(r)
                continue
        else:
            g = None
            r["problem"] = "no loca entry"
        if g is None:
            r["empty"] = True
            st["empty"] += 1
        elif g["contours"] >= 0:
            st["simple"] += 1
            pts = g.pop("_pts")
            st["contours"] += g["contours"]
            st["points"] += g["points"]
            st["max_points"] = max(st["max_points"], g["points"])
            st["max_contours"] = max(st["max_contours"], g["contours"])
            st["instruction_bytes"] += g["instructions"]
            total_pts += g["points"]
            r.update(g)
            if total_pts <= MAX_POINTS_TOTAL:
                r["outline"], r["path"] = outline_strings(*pts)
        else:
            st["composite"] += 1
            st["instruction_bytes"] += g["instructions"]
            for c in g["components"]:
                if c["glyph"] in names:
                    c["glyph_name"] = names[c["glyph"]]
            r.update(g)
        out.append(r)
    if total_pts > MAX_POINTS_TOTAL:
        problems.append(f"outline strings omitted past {MAX_POINTS_TOTAL} points (raw glyf table kept)")
    if num_glyphs > MAX_GLYPHS:
        problems.append(f"only the first {MAX_GLYPHS} of {num_glyphs} glyphs decoded")
    if warn:
        for p in problems:
            warn(p)
    res = {"stats": st, "units": "font units (unitsPerEm per em), y up, baseline y=0; outline: 'x,y' on-curve, '~x,y' "
           "off-curve (quadratic control), contours separated by ' | '; path: SVG path with implied on-curve midpoints",
           "list": out}
    if problems:
        res["problems"] = problems
    return res


# ---------------------------------------------------------------- WOFF2 transform reversal

class _S:
    __slots__ = ("b", "p", "end", "name")

    def __init__(self, b, p, end, name):
        self.b, self.p, self.end, self.name = b, p, end, name

    def take(self, n):
        if self.p + n > self.end:
            raise GlyfError(f"WOFF2 {self.name} stream exhausted")
        v = self.b[self.p:self.p + n]
        self.p += n
        return v

    def u8(self):
        if self.p >= self.end:
            raise GlyfError(f"WOFF2 {self.name} stream exhausted")
        v = self.b[self.p]
        self.p += 1
        return v

    def u16(self):
        return struct.unpack(">H", self.take(2))[0]

    def i16(self):
        return struct.unpack(">h", self.take(2))[0]

    def u255(self):
        c = self.u8()
        if c == 253:
            return self.u16()
        if c == 255:
            return self.u8() + 253
        if c == 254:
            return self.u8() + 506
        return c


def _ws(flag, base):
    return base if flag & 1 else -base


def _triplets(flags, gs: _S):
    xs, ys, ons = [], [], []
    x = y = 0
    for fb in flags:
        on = not (fb >> 7)
        f = fb & 0x7F
        if f < 84:
            nb = 1
        elif f < 120:
            nb = 2
        elif f < 124:
            nb = 3
        else:
            nb = 4
        d = gs.take(nb)
        if f < 10:
            dx, dy = 0, _ws(f, ((f & 14) << 7) + d[0])
        elif f < 20:
            dx, dy = _ws(f, (((f - 10) & 14) << 7) + d[0]), 0
        elif f < 84:
            b0, b1 = f - 20, d[0]
            dx, dy = _ws(f, 1 + (b0 & 0x30) + (b1 >> 4)), _ws(f >> 1, 1 + ((b0 & 0x0C) << 2) + (b1 & 0x0F))
        elif f < 120:
            b0 = f - 84
            dx, dy = _ws(f, 1 + ((b0 // 12) << 8) + d[0]), _ws(f >> 1, 1 + (((b0 % 12) >> 2) << 8) + d[1])
        elif f < 124:
            dx, dy = _ws(f, (d[0] << 4) + (d[1] >> 4)), _ws(f >> 1, ((d[1] & 0x0F) << 8) + d[2])
        else:
            dx, dy = _ws(f, (d[0] << 8) + d[1]), _ws(f >> 1, (d[2] << 8) + d[3])
        x += dx
        y += dy
        xs.append(x)
        ys.append(y)
        ons.append(on)
    return xs, ys, ons


def _store_points(xs, ys, ons, overlap):
    """Flags (repeat runs) + x + y bytes like google/woff2 StorePoints."""
    fl = bytearray()
    xb, yb = bytearray(), bytearray()
    last_flag, rep = None, 0
    lx = ly = 0
    for i, (x, y, on) in enumerate(zip(xs, ys, ons)):
        f = ON_CURVE if on else 0
        if overlap and i == 0:
            f |= OVERLAP_SIMPLE
        dx, dy = x - lx, y - ly
        if dx == 0:
            f |= X_SAME
        elif -256 < dx < 256:
            f |= X_SHORT | (X_SAME if dx > 0 else 0)
            xb.append(abs(dx))
        else:
            xb += struct.pack(">h", dx)
        if dy == 0:
            f |= Y_SAME
        elif -256 < dy < 256:
            f |= Y_SHORT | (Y_SAME if dy > 0 else 0)
            yb.append(abs(dy))
        else:
            yb += struct.pack(">h", dy)
        if f == last_flag and rep != 255:
            fl[-1] |= REPEAT
            rep += 1
        else:
            if rep:
                fl.append(rep)
            fl.append(f)
            rep = 0
        last_flag = f
        lx, ly = x, y
    if rep:
        fl.append(rep)
    return bytes(fl) + bytes(xb) + bytes(yb)


def woff2_reconstruct_glyf(t: bytes, num_glyphs_hint: int | None = None):
    """Transformed WOFF2 glyf stream -> (glyf bytes, loca bytes, info dict). Raises GlyfError on damage."""
    if len(t) < 36:
        raise GlyfError("WOFF2 transformed glyf header truncated")
    _res, opt, ng, ifmt = struct.unpack_from(">HHHH", t, 0)
    sizes = struct.unpack_from(">7I", t, 8)
    names = ("nContour", "nPoints", "flag", "glyph", "composite", "bbox", "instruction")
    p = 36
    st = {}
    for nm, sz in zip(names, sizes):
        if p + sz > len(t):
            raise GlyfError(f"WOFF2 {nm} stream runs past the transformed glyf table")
        st[nm] = _S(t, p, p + sz, nm)
        p += sz
    bm_len = 4 * ((ng + 31) // 32)
    bbox = st["bbox"]
    bbox_bitmap = bbox.take(bm_len)
    ov = None
    if opt & 1:
        ov_len = (ng + 7) >> 3
        if p + ov_len > len(t):
            raise GlyfError("WOFF2 overlapSimpleBitmap truncated")
        ov = t[p:p + ov_len]
        p += ov_len
    info = {"version": _res, "optionFlags": opt, "numGlyphs": ng, "indexFormat": ifmt,
            "streams": dict(zip(names, sizes)), "overlapSimpleBitmap": bool(ov)}
    if ng > MAX_GLYPHS:
        raise GlyfError(f"numGlyphs {ng} too large")
    nc_s, np_s, fl_s, gs, cs, ins = (st[k] for k in ("nContour", "nPoints", "flag", "glyph", "composite", "instruction"))
    out = bytearray()
    loca = []
    total = 0
    for gid in range(ng):
        loca.append(len(out))
        nc = nc_s.i16()
        has_bbox = bbox_bitmap[gid >> 3] & (0x80 >> (gid & 7))
        if nc == 0:
            if has_bbox:
                raise GlyfError(f"glyph {gid}: empty glyph with an explicit bbox")
            continue
        if nc > 0:
            counts = [np_s.u255() for _ in range(nc)]
            npts = sum(counts)
            total += npts
            if total > MAX_POINTS_TOTAL:
                raise GlyfError("too many points")
            flags = fl_s.take(npts)
            xs, ys, ons = _triplets(flags, gs)
            il = gs.u255()
            instr = ins.take(il)
            if has_bbox:
                bb = struct.unpack(">4h", bbox.take(8))
            elif npts:
                bb = (min(xs), min(ys), max(xs), max(ys))
            else:
                bb = (0, 0, 0, 0)
            ends, e = [], -1
            for c in counts:
                e += c
                ends.append(e)
            if any(v > 0xFFFF or v < 0 for v in ends) or any(not -32768 <= v <= 32767 for v in bb):
                raise GlyfError(f"glyph {gid}: values out of range")
            overlap = bool(ov and ov[gid >> 3] & (0x80 >> (gid & 7)))
            out += struct.pack(">h4h", nc, *bb) + struct.pack(f">{nc}H", *ends) + struct.pack(">H", il) + instr
            out += _store_points(xs, ys, ons, overlap)
        elif nc == -1:
            if not has_bbox:
                raise GlyfError(f"glyph {gid}: composite glyph without bbox")
            bb = bbox.take(8)
            q0 = cs.p
            have_instr = False
            while True:
                fl = cs.u16()
                cs.take(2)
                n = (4 if fl & C_WORDS else 2) + (2 if fl & C_SCALE else 4 if fl & C_XYSCALE else 8 if fl & C_2X2 else 0)
                cs.take(n)
                have_instr |= bool(fl & C_INSTR)
                if not fl & C_MORE:
                    break
            out += struct.pack(">h", -1) + bb + t[q0:cs.p]
            if have_instr:
                il = gs.u255()
                out += struct.pack(">H", il) + ins.take(il)
        else:
            raise GlyfError(f"glyph {gid}: nContours {nc}")
        while len(out) % 4:
            out.append(0)
    loca.append(len(out))
    if ifmt == 0:
        if len(out) > 0x1FFFE:
            raise GlyfError("glyf too large for short loca")
        lb = struct.pack(f">{len(loca)}H", *(v >> 1 for v in loca))
    else:
        lb = struct.pack(f">{len(loca)}I", *loca)
    left = {k: s.end - s.p for k, s in st.items() if s.end != s.p}
    if left:
        info["unused_stream_bytes"] = left
    if num_glyphs_hint is not None and num_glyphs_hint != ng:
        info["maxp_numGlyphs_differs"] = num_glyphs_hint
    return bytes(out), lb, info


def woff2_reconstruct_hmtx(t: bytes, num_glyphs: int, num_hmetrics: int, glyf: bytes, loca: bytes, loca_fmt: int):
    """Transformed WOFF2 hmtx (version 1) -> (hmtx bytes, info)."""
    if not t:
        raise GlyfError("empty transformed hmtx")
    fl = t[0]
    if fl & 0xFC:
        raise GlyfError(f"transformed hmtx reserved flag bits set ({fl:#x})")
    nh = num_hmetrics
    if nh < 1 or nh > num_glyphs:
        raise GlyfError(f"numberOfHMetrics {nh} invalid for {num_glyphs} glyphs")
    s = _S(t, 1, len(t), "hmtx")
    adv = [s.u16() for _ in range(nh)]
    offs = parse_loca(loca, num_glyphs, loca_fmt)

    def xmin(g):
        if g + 1 >= len(offs) or offs[g + 1] <= offs[g]:
            return 0
        return struct.unpack_from(">h", glyf, offs[g] + 2)[0]
    lsb = [s.i16() for _ in range(nh)] if not fl & 1 else [xmin(g) for g in range(nh)]
    lsb2 = [s.i16() for _ in range(num_glyphs - nh)] if not fl & 2 else [xmin(g) for g in range(nh, num_glyphs)]
    b = b"".join(struct.pack(">Hh", a, l) for a, l in zip(adv, lsb)) + struct.pack(f">{len(lsb2)}h", *lsb2)
    info = {"flags": fl, "proportional_lsb_from_xMin": bool(fl & 1), "monospace_lsb_from_xMin": bool(fl & 2)}
    if s.p != s.end:
        info["unused_bytes"] = s.end - s.p
    return b, info
