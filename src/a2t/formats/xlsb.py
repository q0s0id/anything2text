"""Excel Binary Workbook (.xlsb, BIFF12 / [MS-XLSB]) — decoded into the same model as XLSX.

An .xlsb is an OOXML package (ZIP + [Content_Types].xml + rels + docProps XML) whose workbook, sheets, shared
strings, styles, comments, tables and external links are binary record streams (``xl/*.bin``): each record is
a 1–2 byte varint type + 1–4 byte varint size + payload. The OfficeConverter detects ``xl/workbook.bin`` and calls
:class:`Xlsb` here, so encrypted .xlsb (OLE EncryptedPackage) gets the same treatment via office_crypto.

Decoded: workbook (sheets + state, BrtWbProp 1904 flag, calc props, file version, defined names with formula
text + comments, external references for 3-D refs), shared strings (rich/phonetic text = plain string), styles
(BrtFmt number formats + cell XFs -> date/time/percent rendering), worksheets (every cell record: blank / RK /
error / bool / real / inline string / shared string / rich string, the 7 undocumented "short" cell records
12–18, formula cells with cached string/number/bool/error values, shared + array formulas via PtgExp, data
tables), formula text decompiled from BIFF12 Ptg tokens (refs/areas incl. relative N forms, 3-D refs, names,
NameX, structured table references, functions incl. the Excel 2007 BIFF12-only ids, array constants), merged
cells, hyperlinks (relationship targets / locations / tooltips), hidden rows/cols, dimension, sheet protection,
comments (authors + text), table parts (names + columns), drawings/charts. Every record type seen is counted
per part (``records``) so nothing is silently skipped; undecoded parts stay children / raw blobs.
"""
from __future__ import annotations

import posixpath
import re
import struct

from .. import budget
from .legacy_xls import BINOPS, ERR, FUNCS, a1, col_name, num, quote_sheet, rk
from .xlsb_records import REC_NAMES

MAX_RECORDS = 20_000_000
MAX_FORMULA_TOKENS = 20_000
MAX_ROW = 0xFFFFF
MAX_COL = 0x3FFF

# Excel 2007 function ids only present in BIFF12 (name, fixed argc or None for PtgFuncVar)
FUNCS12 = {368: ('BAHTTEXT', 1), 369: ('THAIDAYOFWEEK', 1), 370: ('THAIDIGIT', 1), 371: ('THAIMONTHOFYEAR', 1),
           372: ('THAINUMSOUND', 1), 373: ('THAINUMSTRING', 1), 374: ('THAISTRINGLENGTH', 1), 375: ('ISTHAIDIGIT', 1),
           376: ('ROUNDBAHTDOWN', 1), 377: ('ROUNDBAHTUP', 1), 378: ('THAIYEAR', 1), 379: ('RTD', None), 380: ('CUBEVALUE', None),
           381: ('CUBEMEMBER', None), 382: ('CUBEMEMBERPROPERTY', 3), 383: ('CUBERANKEDMEMBER', None), 384: ('HEX2BIN', None),
           385: ('HEX2DEC', 1), 386: ('HEX2OCT', None), 387: ('DEC2BIN', None), 388: ('DEC2HEX', None), 389: ('DEC2OCT', None),
           390: ('OCT2BIN', None), 391: ('OCT2HEX', None), 392: ('OCT2DEC', 1), 393: ('BIN2DEC', 1), 394: ('BIN2OCT', None),
           395: ('BIN2HEX', None), 396: ('IMSUB', 2), 397: ('IMDIV', 2), 398: ('IMPOWER', 2), 399: ('IMABS', 1), 400: ('IMSQRT', 1),
           401: ('IMLN', 1), 402: ('IMLOG2', 1), 403: ('IMLOG10', 1), 404: ('IMSIN', 1), 405: ('IMCOS', 1), 406: ('IMEXP', 1),
           407: ('IMARGUMENT', 1), 408: ('IMCONJUGATE', 1), 409: ('IMAGINARY', 1), 410: ('IMREAL', 1), 411: ('COMPLEX', None),
           412: ('IMSUM', None), 413: ('IMPRODUCT', None), 414: ('SERIESSUM', 4), 415: ('FACTDOUBLE', 1), 416: ('SQRTPI', 1),
           417: ('QUOTIENT', 2), 418: ('DELTA', None), 419: ('GESTEP', None), 420: ('ISEVEN', 1), 421: ('ISODD', 1), 422: ('MROUND', 2),
           423: ('ERF', None), 424: ('ERFC', 1), 425: ('BESSELJ', 2), 426: ('BESSELK', 2), 427: ('BESSELY', 2), 428: ('BESSELI', 2),
           429: ('XIRR', None), 430: ('XNPV', 3), 431: ('PRICEMAT', None), 432: ('YIELDMAT', None), 433: ('INTRATE', None),
           434: ('RECEIVED', None), 435: ('DISC', None), 436: ('PRICEDISC', None), 437: ('YIELDDISC', None), 438: ('TBILLEQ', 3),
           439: ('TBILLPRICE', 3), 440: ('TBILLYIELD', 3), 441: ('PRICE', None), 442: ('YIELD', None), 443: ('DOLLARDE', 2),
           444: ('DOLLARFR', 2), 445: ('NOMINAL', 2), 446: ('EFFECT', 2), 447: ('CUMPRINC', 6), 448: ('CUMIPMT', 6), 449: ('EDATE', 2),
           450: ('EOMONTH', 2), 451: ('YEARFRAC', None), 452: ('COUPDAYBS', None), 453: ('COUPDAYS', None), 454: ('COUPDAYSNC', None),
           455: ('COUPNCD', None), 456: ('COUPNUM', None), 457: ('COUPPCD', None), 458: ('DURATION', None), 459: ('MDURATION', None),
           460: ('ODDLPRICE', None), 461: ('ODDLYIELD', None), 462: ('ODDFPRICE', None), 463: ('ODDFYIELD', None),
           464: ('RANDBETWEEN', 2), 465: ('WEEKNUM', None), 466: ('AMORDEGRC', None), 467: ('AMORLINC', None), 468: ('CONVERT', 3),
           469: ('ACCRINT', None), 470: ('ACCRINTM', None), 471: ('WORKDAY', None), 472: ('NETWORKDAYS', None), 473: ('GCD', None),
           474: ('MULTINOMIAL', None), 475: ('LCM', None), 476: ('FVSCHEDULE', 2), 477: ('CUBEKPIMEMBER', None), 478: ('CUBESET', None),
           479: ('CUBESETCOUNT', 1), 480: ('IFERROR', 2), 481: ('COUNTIFS', None), 482: ('SUMIFS', None), 483: ('AVERAGEIF', None),
           484: ('AVERAGEIFS', None)}
ALLFUNCS = {**FUNCS, **FUNCS12}
STATES = {0: "visible", 1: "hidden", 2: "veryHidden"}
LIST_ROWS = {0x01: "#All", 0x02: "#Headers", 0x04: "#Data", 0x08: "#Totals"}


class XlsbError(ValueError):
    pass


# ------------------------------------------------------------------ record stream

def records(b: bytes):
    """Yield (type, payload, offset) for a BIFF12 record stream; raises XlsbError on a truncated record."""
    p, n = 0, len(b)
    count = 0
    while p < n:
        start = p
        t = 0
        for i in range(2):
            if p >= n:
                raise XlsbError(f"truncated record type at {start}")
            c = b[p]
            p += 1
            t |= (c & 0x7F) << (7 * i)
            if not c & 0x80:
                break
        size = 0
        for i in range(4):
            if p >= n:
                raise XlsbError(f"truncated record size at {start}")
            c = b[p]
            p += 1
            size |= (c & 0x7F) << (7 * i)
            if not c & 0x80:
                break
        if p + size > n:
            raise XlsbError(f"record {t} at {start} needs {size} bytes, {n - p} left")
        count += 1
        if count > MAX_RECORDS:
            raise XlsbError("record budget")
        yield t, b[p:p + size], start
        p += size


class Rd:
    """Little-endian reader over one record payload."""
    __slots__ = ("b", "p")

    def __init__(self, b: bytes, p: int = 0):
        self.b, self.p = b, p

    def need(self, k):
        if self.p + k > len(self.b):
            raise XlsbError("record payload too short")

    def u8(self):
        self.need(1)
        self.p += 1
        return self.b[self.p - 1]

    def u16(self):
        self.need(2)
        self.p += 2
        return struct.unpack_from("<H", self.b, self.p - 2)[0]

    def u32(self):
        self.need(4)
        self.p += 4
        return struct.unpack_from("<I", self.b, self.p - 4)[0]

    def i32(self):
        self.need(4)
        self.p += 4
        return struct.unpack_from("<i", self.b, self.p - 4)[0]

    def f64(self):
        self.need(8)
        self.p += 8
        return struct.unpack_from("<d", self.b, self.p - 8)[0]

    def raw(self, k):
        self.need(k)
        self.p += k
        return self.b[self.p - k:self.p]

    def wstr(self, nullable=False):
        cch = self.u32()
        if cch == 0xFFFFFFFF and nullable:
            return None
        if cch > 0x7FFFFFFF // 2:
            raise XlsbError("string length out of range")
        return self.raw(2 * cch).decode("utf-16-le", "replace")

    def rfx(self):
        r1, r2, c1, c2 = struct.unpack_from("<IIII", self.raw(16))
        return r1, r2, c1, c2

    def left(self):
        return len(self.b) - self.p


def rich_str(r: Rd):
    """RichStr: flags byte (fRichStr, fExtStr) + XLWideString [+ runs + phonetic data]; returns (text, flags)."""
    fl = r.u8()
    return r.wstr(), {"rich": bool(fl & 1), "phonetic": bool(fl & 2)}


def ref_range(r1, r2, c1, c2) -> str:
    a = a1(r1, c1)
    return a if (r1, c1) == (r2, c2) else f"{a}:{a1(r2, c2)}"


def parsed_formula(r: Rd):
    cce = r.u32()
    rgce = r.raw(cce)
    cb = r.u32() if r.left() >= 4 else 0
    rgcb = r.raw(min(cb, r.left()))
    return rgce, rgcb


# ------------------------------------------------------------------ formula decompiler (BIFF12 Ptgs)

class FormulaContext:
    def __init__(self):
        self.sheets: list = []  # sheet names
        self.names: list = []  # workbook defined names (dicts) in BrtName order (PtgName index is 1-based)
        self.supbooks: list = []  # {"kind": self|same|external|addin, "names": [...], "book": str, "sheets": [...]}
        self.xti: list = []  # (iSupBook, itabFirst, itabLast)
        self.tables: dict = {}  # idList -> {"name", "columns": [...]}

    def sheet_ref(self, ixti):
        if ixti >= len(self.xti):
            return "#REF!"
        sb, f, l_ = self.xti[ixti]
        sup = self.supbooks[sb] if sb < len(self.supbooks) else {"kind": "self"}
        if f == -1:
            return "#REF!"
        if f == -2:
            return "" if sup["kind"] in ("self", "same") else f"[{sup.get('book') or sb}]"
        if sup["kind"] in ("self", "same"):
            names = self.sheets
            if not 0 <= f < len(names):
                return "#REF!"
            a, b = names[f], names[l_] if 0 <= l_ < len(names) else names[f]
            if a == b:
                return quote_sheet(a)
            both = f"{a}:{b}"
            return both if quote_sheet(a) == a and quote_sheet(b) == b else "'" + both.replace("'", "''") + "'"
        sh = sup.get("sheets") or []
        a = sh[f] if 0 <= f < len(sh) else str(f)
        bk = f"[{sup.get('book') or sb}]"
        return bk + a if quote_sheet(a) == a else "'" + (bk + a).replace("'", "''") + "'"


def decompile(rgce: bytes, rgcb: bytes, row: int, col: int, ctx: FormulaContext):
    """Return formula text (no leading '=') or ('__EXP__', row) for a PtgExp-only formula."""
    st: list = []
    p, n = 0, len(rgce)
    cb = [0]
    ntok = 0

    def u16(o):
        if o + 2 > n:
            raise XlsbError("formula truncated")
        return struct.unpack_from("<H", rgce, o)[0]

    def u32(o):
        if o + 4 > n:
            raise XlsbError("formula truncated")
        return struct.unpack_from("<I", rgce, o)[0]

    def pop(k):
        if k > len(st):
            raise XlsbError("formula stack underflow")
        args = st[len(st) - k:] if k else []
        del st[len(st) - k:]
        return args

    def loc(rw, cf, rel):
        c = cf & 0x3FFF
        rrel, crel = bool(cf & 0x8000), bool(cf & 0x4000)
        if rel:
            if rrel:
                rw = (row + (rw - (1 << 32) if rw & 0x80000000 else rw)) & MAX_ROW
            if crel:
                c = (col + (c - 0x4000 if c & 0x2000 else c)) & MAX_COL
        return rw, c, rrel, crel

    def ref(rw, cf, rel=False):
        r_, c_, rr, cr = loc(rw, cf, rel)
        return a1(r_, c_, rr, cr)

    def area(r1, r2, c1, c2, rel=False):
        ra, ca, rra, cra = loc(r1, c1, rel)
        rb, cb_, rrb, crb = loc(r2, c2, rel)
        if not rel and r1 == 0 and r2 == MAX_ROW:  # whole columns (row flags are irrelevant)
            return f"{'' if cra else '$'}{col_name(ca)}:{'' if crb else '$'}{col_name(cb_)}"
        if not rel and c1 & 0x3FFF == 0 and c2 & 0x3FFF == MAX_COL:  # whole rows
            return f"{'' if rra else '$'}{ra + 1}:{'' if rrb else '$'}{rb + 1}"
        x, y = a1(ra, ca, rra, cra), a1(rb, cb_, rrb, crb)
        return x if x == y else f"{x}:{y}"

    def arr_const():
        q = cb[0]
        rows, cols = struct.unpack_from("<II", rgcb, q)
        q += 8
        if rows * cols > 1_000_000:
            raise XlsbError("array constant too large")
        out = []
        for _ in range(rows):
            vals = []
            for _ in range(cols):
                t = rgcb[q]
                q += 1
                if t == 0:
                    vals.append(num(struct.unpack_from("<d", rgcb, q)[0]))
                    q += 8
                elif t == 1:
                    cch = struct.unpack_from("<H", rgcb, q)[0]
                    s = rgcb[q + 2:q + 2 + 2 * cch].decode("utf-16-le", "replace")
                    q += 2 + 2 * cch
                    vals.append('"' + s.replace('"', '""') + '"')
                elif t == 2:
                    vals.append("TRUE" if rgcb[q] else "FALSE")
                    q += 1
                elif t == 4:
                    vals.append(ERR.get(rgcb[q], "#ERR"))
                    q += 4
                else:
                    raise XlsbError(f"array constant item type {t}")
            out.append(",".join(vals))
        cb[0] = q
        return "{" + ";".join(out) + "}"

    def name_text(idx):
        if 0 < idx <= len(ctx.names):
            nm = ctx.names[idx - 1]
            s = nm["name"]
            return s
        return f"NAME{idx}"

    def list_ref(ixti, flags, idx, c1, c2):
        t = ctx.tables.get(idx)
        tname = t["name"] if t else f"Table{idx}"
        cols = t["columns"] if t else []

        def cname(i):
            s = cols[i] if 0 <= i < len(cols) else f"Column{i + 1}"
            return re.sub(r"([\[\]#'])", r"'\1", s)
        coltype, rowtype = flags & 3, (flags >> 2) & 0x1F
        colpart = "" if coltype == 0 else f"[{cname(c1)}]" if coltype == 1 or c1 == c2 else f"[{cname(c1)}]:[{cname(c2)}]"
        if rowtype == 0x10:
            inner = colpart if coltype else ""
            if coltype == 1 or (coltype == 2 and c1 == c2):
                inner = cname(c1)
            elif coltype == 2:
                inner = colpart
            return f"{tname}[@{inner}]" if coltype != 2 or c1 == c2 else f"{tname}[@[{cname(c1)}]:[{cname(c2)}]]"
        if rowtype == 0x04 and coltype:  # [#Data] alone is the default: Table1[[#Data],[Qty]] == Table1[Qty]
            rowtype = 0
        rows = [LIST_ROWS[b] for b in (1, 2, 4, 8) if rowtype & b] if rowtype else []
        parts = [f"[{x}]" for x in rows] + ([colpart] if colpart else [])
        if not parts:
            return f"{tname}[]"
        if len(parts) == 1:
            only = parts[0]
            return f"{tname}{only}" if coltype != 2 or c1 == c2 else f"{tname}[{only}]"
        return f"{tname}[{','.join(parts)}]"

    while p < n:
        ntok += 1
        if ntok > MAX_FORMULA_TOKENS:
            raise XlsbError("formula token budget")
        t = rgce[p]
        p += 1
        if t >= 0x20:
            base = 0x20 + (t & 0x1F)
            if base == 0x20:  # PtgArray
                p += 14
                st.append(arr_const())
            elif base == 0x21:  # PtgFunc
                fid = u16(p)
                p += 2
                nm, argc = ALLFUNCS.get(fid, (None, None))
                if nm is None or argc is None:
                    raise XlsbError(f"fixed-arity function id {fid} unknown")
                st.append(f"{nm}({','.join(pop(argc))})")
            elif base == 0x22:  # PtgFuncVar
                if p + 3 > n:
                    raise XlsbError("formula truncated")
                argc, fid = rgce[p] & 0x7F, u16(p + 1) & 0x7FFF
                p += 3
                args = pop(argc)
                if fid == 255 and args:
                    nm = args[0]
                    if nm.startswith("_xlfn."):
                        nm = nm[6:]
                    st.append(f"{nm}({','.join(args[1:])})")
                else:
                    st.append(f"{ALLFUNCS.get(fid, (f'FUNC{fid}', None))[0]}({','.join(args)})")
            elif base == 0x23:  # PtgName
                st.append(name_text(u32(p)))
                p += 4
            elif base in (0x24, 0x2C):  # PtgRef / PtgRefN
                st.append(ref(u32(p), u16(p + 4), base == 0x2C))
                p += 6
            elif base in (0x25, 0x2D):  # PtgArea / PtgAreaN
                r1, r2, c1, c2 = u32(p), u32(p + 4), u16(p + 8), u16(p + 10)
                p += 12
                st.append(area(r1, r2, c1, c2, base == 0x2D))
            elif base in (0x26, 0x27, 0x28):  # PtgMemArea / MemErr / MemNoMem: subexpression follows
                p += 6
                if base == 0x26 and cb[0] + 4 <= len(rgcb):
                    cnt = struct.unpack_from("<I", rgcb, cb[0])[0]
                    cb[0] += 4 + 16 * cnt
            elif base == 0x29:  # PtgMemFunc
                p += 2
            elif base in (0x2A, 0x2B):  # PtgRefErr / PtgAreaErr
                p += 6 if base == 0x2A else 12
                st.append("#REF!")
            elif base == 0x39:  # PtgNameX
                ixti, idx = u16(p), u32(p + 2)
                p += 6
                nm = None
                if ixti < len(ctx.xti):
                    sb = ctx.xti[ixti][0]
                    sup = ctx.supbooks[sb] if sb < len(ctx.supbooks) else None
                    if sup and sup["kind"] in ("self", "same"):
                        nm = name_text(idx) if 0 < idx <= len(ctx.names) else None
                    elif sup and 0 < idx <= len(sup.get("names", [])):
                        nm = sup["names"][idx - 1]
                        if sup["kind"] == "external":
                            nm = f"[{sup.get('book') or sb}]!{nm}"
                st.append(nm or f"NAMEX{ixti}_{idx}")
            elif base == 0x3A:  # PtgRef3d
                ixti = u16(p)
                rw, cf = u32(p + 2), u16(p + 6)
                p += 8
                sh = ctx.sheet_ref(ixti)
                st.append("#REF!" if sh == "#REF!" else f"{sh}!{ref(rw, cf)}" if sh else ref(rw, cf))
            elif base == 0x3B:  # PtgArea3d
                ixti = u16(p)
                r1, r2, c1, c2 = u32(p + 2), u32(p + 6), u16(p + 10), u16(p + 12)
                p += 14
                sh = ctx.sheet_ref(ixti)
                st.append("#REF!" if sh == "#REF!" else (f"{sh}!" if sh else "") + area(r1, r2, c1, c2))
            elif base in (0x3C, 0x3D):  # PtgRefErr3d / PtgAreaErr3d
                ixti = u16(p)
                p += 8 if base == 0x3C else 14
                sh = ctx.sheet_ref(ixti)
                st.append(f"{sh}!#REF!" if sh and sh != "#REF!" else "#REF!")
            else:
                raise XlsbError(f"ptg 0x{t:02X} not supported")
            continue
        if t == 0x01:  # PtgExp: BIFF12 stores only the row; the column comes from the cell
            if n == 5:
                return ("__EXP__", u32(p))
            raise XlsbError("PtgExp inside a formula")
        if t == 0x02:  # PtgTbl
            return ("__TBL__", u32(p))
        if t in BINOPS:
            a_, b_ = pop(2)
            st.append(f"{a_}{BINOPS[t]}{b_}")
        elif t == 0x12:
            st.append("+" + pop(1)[0])
        elif t == 0x13:
            st.append("-" + pop(1)[0])
        elif t == 0x14:
            st.append(pop(1)[0] + "%")
        elif t == 0x15:
            st.append("(" + pop(1)[0] + ")")
        elif t == 0x16:
            st.append("")
        elif t == 0x17:  # PtgStr: 2-byte cch + UTF-16
            cch = u16(p)
            if p + 2 + 2 * cch > n:
                raise XlsbError("formula truncated")
            s = rgce[p + 2:p + 2 + 2 * cch].decode("utf-16-le", "replace")
            p += 2 + 2 * cch
            st.append('"' + s.replace('"', '""') + '"')
        elif t == 0x18:  # extended
            if p >= n:
                raise XlsbError("formula truncated")
            e = rgce[p]
            p += 1
            if e == 0x19:  # PtgList (structured reference)
                ixti, flags, idx, c1, c2 = u16(p), u16(p + 2), u32(p + 4), u16(p + 8), u16(p + 10)
                p += 12
                st.append(list_ref(ixti, flags, idx, c1, c2))
            elif e == 0x1D:  # PtgSxName
                st.append(f"SXNAME{u32(p)}")
                p += 4
            else:
                raise XlsbError(f"extended ptg 0x18/0x{e:02X} not supported")
        elif t == 0x19:  # PtgAttr
            if p + 3 > n:
                raise XlsbError("formula truncated")
            grbit, w = rgce[p], u16(p + 1)
            p += 3
            if grbit & 0x04:
                p += 2 * (w + 1)
            elif grbit & 0x10:
                st.append(f"SUM({pop(1)[0]})")
            elif grbit & 0x40:  # PtgAttrSpace: whitespace (kept out of the text like Excel's stored form)
                pass
        elif t == 0x1C:
            st.append(ERR.get(rgce[p], "#ERR"))
            p += 1
        elif t == 0x1D:
            st.append("TRUE" if rgce[p] else "FALSE")
            p += 1
        elif t == 0x1E:
            st.append(str(u16(p)))
            p += 2
        elif t == 0x1F:
            if p + 8 > n:
                raise XlsbError("formula truncated")
            st.append(num(struct.unpack_from("<d", rgce, p)[0]))
            p += 8
        else:
            raise XlsbError(f"ptg 0x{t:02X} not supported")
    if len(st) != 1:
        raise XlsbError(f"formula stack has {len(st)} items at the end")
    return st[0]


def formula_text(rgce, rgcb, row, col, ctx):
    try:
        return decompile(rgce, rgcb, row, col, ctx), None
    except (XlsbError, IndexError, struct.error) as ex:
        return None, str(ex)


# ------------------------------------------------------------------ workbook model

CELL_RECS = {1: "blank", 2: "rk", 3: "error", 4: "bool", 5: "real", 6: "st", 7: "isst", 8: "fstr", 9: "fnum", 10: "fbool",
             11: "ferr", 62: "rstr", 12: "blank", 13: "rk", 14: "error", 15: "bool", 16: "real", 17: "st", 18: "isst"}


class Xlsb:
    def __init__(self, pkg, rep, main):
        self.pkg, self.rep, self.main = pkg, rep, main
        self.ncells = 0
        self.cut = False
        self.ctx = FormulaContext()
        self.formula_errors = 0
        self.part_records: dict = {}

    # -- helpers
    def stream(self, part, role):
        b = self.pkg.read(part)
        if b is None:
            return
        self.pkg.decoded.setdefault(part, role)
        hist = self.part_records.setdefault(part, {})
        try:
            for t, d, off in records(b):
                hist[t] = hist.get(t, 0) + 1
                yield t, d, off
        except XlsbError as ex:
            self.rep.warn(f"{part}: {ex}")
            self.rep.errors.append({"converter": "xlsb", "part": part, "error": str(ex)})

    def safe(self, part, t, off, fn):
        try:
            return fn()
        except (XlsbError, struct.error, IndexError) as ex:
            self.rep.warn(f"{part}: record {REC_NAMES.get(t, t)} at {off}: {ex}")
            return None

    # -- top level
    def run_all(self):
        from .office import BUILTIN_FMT, chart_summary
        import re
        pkg, rels = self.pkg, self.pkg.rels(self.main)
        wb = {"date1904": False, "calc": {}, "file_version": {}}
        sheets_meta, names, protection = [], [], None
        for t, d, off in self.stream(self.main, "workbook"):
            r = Rd(d)
            if t == 153:  # BrtWbProp
                fl = self.safe(self.main, t, off, r.u32)
                if fl is not None:
                    wb["date1904"] = bool(fl & 1)
                    wb["workbook_flags"] = fl
            elif t == 156:  # BrtBundleSh
                def bundle():
                    for skip in (0, 4):  # some writers put an extra dword before strRelID
                        try:
                            q = Rd(d)
                            st_ = q.u32()
                            q.raw(skip)
                            tab = q.u32()
                            rid = q.wstr(nullable=True)
                            nm = q.wstr()
                            if q.left() == 0 or skip:
                                return {"state": STATES.get(st_, str(st_)), "sheet_id": tab, "rid": rid, "name": nm}
                        except XlsbError:
                            if skip:
                                raise
                    return None
                v = self.safe(self.main, t, off, bundle)
                if v:
                    sheets_meta.append(v)
            elif t == 39:  # BrtName
                v = self.safe(self.main, t, off, lambda: self.read_name(r))
                if v:
                    names.append(v)
            elif t == 157:  # BrtCalcProp
                def calc():
                    rid, mode, cnt = r.u32(), r.u32(), r.u32()
                    delta = r.f64()
                    threads = r.i32()
                    out_ = {"calc_id": rid, "calc_mode": {0: "manual", 1: "auto", 2: "autoNoTable"}.get(mode, mode), "iterate_count": cnt,
                            "iterate_delta": delta, "threads": threads}
                    if r.left() >= 2:
                        f = r.u16()
                        out_.update(full_calc_on_load=bool(f & 1), ref_style="A1" if f & 2 else "R1C1", iterate=bool(f & 4),
                                    full_precision=bool(f & 8))
                    return out_
                wb["calc"] = self.safe(self.main, t, off, calc) or {}
            elif t == 128:  # BrtFileVersion
                def fv():
                    r.raw(16)
                    out_ = {}
                    for k in ("app", "last_edited", "lowest_edited", "build"):
                        if r.left() < 4:
                            break
                        out_[k] = r.wstr()
                    return out_
                wb["file_version"] = self.safe(self.main, t, off, fv) or {}
            elif t in (357, 358):  # BrtSupSelf / BrtSupSame
                self.ctx.supbooks.append({"kind": "self" if t == 357 else "same", "names": []})
            elif t == 355:  # BrtSupBookSrc
                rid = self.safe(self.main, t, off, r.wstr)
                self.ctx.supbooks.append(self.external_book(rels.get(rid, {})) | {"rid": rid})
            elif t == 667:  # BrtSupAddin
                self.ctx.supbooks.append({"kind": "addin", "names": []})
            elif t == 577 and self.ctx.supbooks:  # BrtSupNameStart (add-in / external name)
                nm = self.safe(self.main, t, off, r.wstr)
                if nm is not None:
                    self.ctx.supbooks[-1].setdefault("names", []).append(nm)
            elif t == 362:  # BrtExternSheet
                def xs():
                    cnt = r.u32()
                    return [(r.u32(), r.i32(), r.i32()) for _ in range(min(cnt, r.left() // 12))]
                self.ctx.xti = self.safe(self.main, t, off, xs) or []
            elif t in (534, 677):  # BrtBookProtection(Iso)
                protection = True
        self.ctx.sheets = [s["name"] for s in sheets_meta]
        self.ctx.names = names
        # shared strings + styles
        sst, numfmts, xfs = [], dict(BUILTIN_FMT), []
        for r_ in rels.values():
            if r_["external"]:
                continue
            if r_["type"] == "sharedStrings":
                for t, d, off in self.stream(r_["target"], "shared strings"):
                    if t == 19:
                        v = self.safe(r_["target"], t, off, lambda: rich_str(Rd(d))[0])
                        sst.append(v if v is not None else "")
            elif r_["type"] == "styles":
                in_xfs = False
                for t, d, off in self.stream(r_["target"], "styles"):
                    rd = Rd(d)
                    if t == 44:
                        v = self.safe(r_["target"], t, off, lambda: (rd.u16(), rd.wstr()))
                        if v:
                            numfmts[v[0]] = v[1]
                    elif t == 617:
                        in_xfs = True
                    elif t == 618:
                        in_xfs = False
                    elif t == 47 and in_xfs:
                        v = self.safe(r_["target"], t, off, lambda: (rd.u16(), rd.u16()))
                        xfs.append(v[1] if v else 0)
        self.sst, self.numfmts, self.xfs, self.date1904 = sst, numfmts, xfs, wb["date1904"]
        # tables first (structured references in any sheet's formulas need every table's name)
        self.sheet_rels = {}
        for s in sheets_meta:
            tgt = rels.get(s["rid"], {})
            if tgt.get("target") and not tgt.get("external"):
                srels = pkg.rels(tgt["target"])
                self.sheet_rels[tgt["target"]] = srels
                for r_ in srels.values():
                    if r_["type"] == "table" and not r_["external"]:
                        self.read_table(r_["target"])
        for n_ in names:  # names can contain structured refs too: decompile after tables
            g, b = n_.pop("_rgce"), n_.pop("_rgcb")
            txt, err = formula_text(g, b, 0, 0, self.ctx) if g else (None, None)
            n_["value"] = txt
            if err:
                n_["formula_error"] = err
        sheets = []
        for i, s in enumerate(sheets_meta):
            r_ = rels.get(s["rid"], {})
            sh = {"index": i, "name": s["name"], "sheet_id": s["sheet_id"], "state": s["state"], "part": r_.get("target"),
                  "kind": r_.get("type")}
            if r_.get("target") and not r_.get("external"):
                if r_.get("type") in ("worksheet", "dialogsheet", "xlMacrosheet", "xlIntlMacrosheet"):
                    sh.update(self.sheet(r_["target"], i))
                elif r_.get("type") == "chartsheet":
                    sh["charts"] = self.drawing_charts(r_["target"])
                    self.stream_all(r_["target"], "chartsheet")
            sheets.append(sh)
        charts = [chart_summary(pkg, nm) for nm in sorted(pkg.names()) if re.match(r"xl/charts/chart\d*\.xml$", nm)]
        defined = [{"name": n_["name"], "value": n_.get("value"), "local_sheet": n_.get("local_sheet"), "hidden": n_.get("hidden", False),
                    **{k: n_[k] for k in ("comment", "function", "builtin", "future_function", "formula_error") if n_.get(k)}} for n_ in names]
        out = {"date1904": wb["date1904"], "sheets": sheets, "defined_names": defined, "shared_strings": len(sst), "charts": charts,
               "calc": wb["calc"], "file_version": wb["file_version"], "binary": True}
        if protection:
            out["workbook_protected"] = True
        if self.ctx.supbooks:
            out["external_references"] = [{k: v for k, v in s.items() if k != "names" or v} for s in self.ctx.supbooks]
        if self.ctx.tables:
            out["tables"] = list(self.ctx.tables.values())
        if self.formula_errors:
            out["formulas_not_decompiled"] = self.formula_errors
        out["records"] = {part: {REC_NAMES.get(t, f"rt{t}"): c for t, c in sorted(h.items())} for part, h in self.part_records.items()}
        return out

    def stream_all(self, part, role):
        for _ in self.stream(part, role):
            pass

    def external_book(self, rel):
        sup = {"kind": "external", "names": [], "sheets": []}
        tgt = rel.get("target")
        if not tgt or rel.get("external"):
            if tgt:
                sup["book"] = posixpath.basename(tgt.replace("\\", "/")) or tgt
            return sup
        sup["part"] = tgt
        for r_ in self.pkg.rels(tgt).values():
            if r_["external"] or r_["type"] in ("externalLinkPath", "xlExternalLinkPath/xlPathMissing", "xlPathMissing"):
                sup["path"] = r_["target"]
                sup["book"] = posixpath.basename(r_["target"].replace("\\", "/")) or r_["target"]
        for t, d, off in self.stream(tgt, "external link"):
            rd = Rd(d)
            if t == 359:  # BrtSupTabs
                def tabs():
                    cnt = rd.u32()
                    return [rd.wstr() for _ in range(min(cnt, 65536))]
                sup["sheets"] = self.safe(tgt, t, off, tabs) or []
            elif t == 577:
                nm = self.safe(tgt, t, off, rd.wstr)
                if nm is not None:
                    sup["names"].append(nm)
        return sup

    def read_name(self, r: Rd):
        fl = r.u32()
        r.u8()  # chKey
        itab = r.u32()
        name = r.wstr()
        rgce, rgcb = parsed_formula(r)
        comment = r.wstr(nullable=True) if r.left() >= 4 else None
        d = {"name": ("_xlnm." + name) if fl & 0x20 and not name.startswith("_xlnm.") else name,
             "local_sheet": None if itab == 0xFFFFFFFF else str(itab), "hidden": bool(fl & 1), "_rgce": rgce, "_rgcb": rgcb}
        if fl & 0x2:
            d["function"] = True
        if fl & 0x20:
            d["builtin"] = True
        if fl & (1 << 17):
            d["future_function"] = True
        if comment:
            d["comment"] = comment
        if fl & 0x8 and r.left() >= 4:  # fProc: description + help topic
            try:
                r.wstr(nullable=True)
                desc, helpt = r.wstr(nullable=True), r.wstr(nullable=True)
                if desc:
                    d["description"] = desc
                if helpt:
                    d["help_topic"] = helpt
            except XlsbError:
                pass
        return d

    def read_table(self, part):
        cur = None
        for t, d, off in self.stream(part, "table"):
            rd = Rd(d)
            if t == 343:  # BrtBeginList
                def bl():
                    r1, r2, c1, c2 = rd.rfx()
                    lt, idl, crh, crt = rd.u32(), rd.u32(), rd.u32(), rd.u32()
                    rd.raw(4 * 8)  # flags, 6 dxf ids, dwConnID
                    nm = rd.wstr(nullable=True)
                    disp = rd.wstr()
                    return {"id": idl, "name": disp or nm, "ref": ref_range(r1, r2, c1, c2), "header_rows": crh, "totals_rows": crt,
                            "source": {0: "worksheet", 1: "xml", 2: "query"}.get(lt, lt), "part": part, "columns": []}
                cur = self.safe(part, t, off, bl)
                if cur:
                    self.ctx.tables[cur["id"]] = cur
            elif t == 347 and cur is not None:  # BrtBeginListCol
                def lc():
                    rd.raw(24)
                    return rd.wstr(nullable=True)
                v = self.safe(part, t, off, lc)
                cur["columns"].append(v or f"Column{len(cur['columns']) + 1}")

    def drawing_charts(self, part):
        out = []
        for r in self.pkg.rels(part).values():
            if r["type"] == "drawing" and not r["external"]:
                self.pkg.xml(r["target"], "drawing")
                for r2 in self.pkg.rels(r["target"]).values():
                    if r2["type"] == "chart":
                        out.append(r2["target"])
        return out

    # -- worksheet
    def sheet(self, part, index):
        from .office import fmt_kind, render_number
        rels = self.sheet_rels.get(part) or self.pkg.rels(part)
        out: dict = {}
        cells, hidden_rows, hidden_cols, merged, links = [], [], [], [], []
        shared, arrays, tables_ = {}, {}, []
        pending = []  # (cell dict, rgce, rgcb, row, col) — PtgExp masters may come after the first cell
        row, last_col = 0, -1
        protected = False
        in_data = False
        for t, d, off in self.stream(part, "worksheet"):
            if t == 145:  # BrtBeginSheetData
                in_data = True
            elif t == 146:
                in_data = False
            elif t in CELL_RECS and in_data:
                if self.ncells >= MAX_CELLS:
                    if not self.cut:
                        self.cut = True
                        budget.note(self.rep, "cells decoded per workbook", MAX_CELLS, kept="raw part bytes")
                    continue
                c = self.safe(part, t, off, lambda: self.cell(t, Rd(d), row, last_col, pending, fmt_kind, render_number))
                if c is None:
                    continue
                last_col = c.pop("_col")
                self.ncells += 1
                cells.append(c)
            elif t == 0 and in_data:  # BrtRowHdr
                rd = Rd(d)
                v = self.safe(part, t, off, lambda: (rd.u32(), rd.u32(), rd.u16(), rd.u8(), rd.u8()))
                if v:
                    row, last_col = v[0], -1
                    if v[4] & 0x10:
                        hidden_rows.append(str(row + 1))
            elif t == 427:  # BrtShrFmla
                rd = Rd(d)
                v = self.safe(part, t, off, lambda: (rd.rfx(), parsed_formula(rd)))
                if v:
                    shared[(v[0][0], v[0][2])] = v
            elif t == 426:  # BrtArrFmla
                rd = Rd(d)
                v = self.safe(part, t, off, lambda: (rd.rfx(), rd.u8(), parsed_formula(rd)))
                if v:
                    arrays[(v[0][0], v[0][2])] = (v[0], v[2])
            elif t == 428:  # BrtTable (data table / what-if)
                rd = Rd(d)
                v = self.safe(part, t, off, lambda: (rd.rfx(), rd.u32(), rd.u32(), rd.u32(), rd.u32(), rd.u8()))
                if v:
                    r1, r2, c1, c2 = v[0]
                    tables_.append({"range": ref_range(r1, r2, c1, c2), "input1": a1(v[1], v[2]), "input2": a1(v[3], v[4]), "flags": v[5]})
            elif t == 148:  # BrtWsDim
                v = self.safe(part, t, off, lambda: Rd(d).rfx())
                if v:
                    out["dimension"] = ref_range(v[0], v[1], v[2], v[3])
            elif t == 60:  # BrtColInfo
                rd = Rd(d)
                v = self.safe(part, t, off, lambda: (rd.u32(), rd.u32(), rd.u32(), rd.u32(), rd.u16()))
                if v and v[4] & 1:
                    hidden_cols.append(f"{v[0] + 1}-{v[1] + 1}")
            elif t == 176:  # BrtMergeCell
                v = self.safe(part, t, off, lambda: Rd(d).rfx())
                if v:
                    merged.append(ref_range(*v))
            elif t == 494:  # BrtHLink
                rd = Rd(d)

                def hl():
                    r1, r2, c1, c2 = rd.rfx()
                    rid = rd.wstr(nullable=True)
                    loc_, tip, disp = rd.wstr(), rd.wstr(), rd.wstr()
                    tgt = rels.get(rid, {}).get("target") if rid else None
                    url = tgt or ("#" + loc_ if loc_ else None)
                    if tgt and loc_:
                        url = f"{tgt}#{loc_}"
                    h = {"ref": ref_range(r1, r2, c1, c2), "url": url, "display": disp or None}
                    if tip:
                        h["tooltip"] = tip
                    return h
                v = self.safe(part, t, off, hl)
                if v:
                    links.append(v)
            elif t in (535, 678):
                protected = True
            elif t == 147:  # BrtWsProp: tab colour / code name
                rd = Rd(d)

                def wsprop():
                    if len(d) < 23:  # older (Excel 12 beta) layout without codeName
                        return None
                    rd.raw(3 + 8 + 4 + 4)
                    return rd.wstr(nullable=True)
                cn = self.safe(part, t, off, wsprop)
                if cn:
                    out["code_name"] = cn
        # formulas
        for c, rgce, rgcb, r, col in pending:
            txt, err = formula_text(rgce, rgcb, r, col, self.ctx)
            if isinstance(txt, tuple):
                kind, mrow = txt
                arr = next(((rf, f) for (ar, ac), (rf, f) in arrays.items() if ar == mrow and rf[0] <= r <= rf[1] and rf[2] <= col <= rf[3]), None)
                shr = next(((rf, f) for (sr, sc), (rf, f) in shared.items() if sr == mrow and rf[0] <= r <= rf[1] and rf[2] <= col <= rf[3]), None)
                if kind == "__TBL__":
                    tb = next((x for x in tables_ if x["range"]), None)
                    c["formula_kind"] = "dataTable"
                    if tb:
                        c["formula_range"] = tb["range"]
                    continue
                if arr is not None:
                    rf, (g, b) = arr
                    if (r, col) == (rf[0], rf[2]):
                        txt, err = formula_text(g, b, r, col, self.ctx)
                        c["formula_kind"] = "array"
                        c["formula_range"] = ref_range(*rf)
                    else:
                        c["array_from"] = a1(rf[0], rf[2])
                        continue
                elif shr is not None:
                    rf, (g, b) = shr
                    txt, err = formula_text(g, b, r, col, self.ctx)
                    if (r, col) != (rf[0], rf[2]):
                        c["formula_shared_from"] = a1(rf[0], rf[2])
                else:
                    txt, err = None, f"PtgExp row {mrow + 1}: no shared/array formula found"
            if txt is not None:
                c["formula"] = txt
            if err:
                c["formula_error"] = err
                c["formula_rgce"] = rgce.hex()
                self.formula_errors += 1
        out["cells"] = cells
        if hidden_rows:
            out["hidden_rows"] = hidden_rows
        if hidden_cols:
            out["hidden_cols"] = hidden_cols
        out["merged"] = merged
        if links:
            out["hyperlinks"] = links
        if tables_:
            out["data_tables"] = tables_
        comments = []
        for r_ in rels.values():
            if r_["external"]:
                continue
            if r_["type"] == "comments":
                comments += self.comments(r_["target"])
            elif r_["type"] == "table":
                t_ = next((x for x in self.ctx.tables.values() if x["part"] == r_["target"]), None)
                if t_:
                    out.setdefault("tables", []).append(t_["name"])
            elif r_["type"] == "threadedComment":
                troot = self.pkg.xml(r_["target"], "threaded comments")
                from .office import all_text, at, kids
                for tc in kids(troot, "threadedComment"):
                    comments.append({"ref": at(tc, "ref"), "threaded": True, "date": at(tc, "dT"), "text": all_text(tc, "text")})
        if comments:
            out["comments"] = comments
        ch = self.drawing_charts(part)
        if ch:
            out["charts"] = ch
        if protected:
            out["protected"] = True
        return out

    def cell(self, t, r: Rd, row, last_col, pending, fmt_kind, render_number):
        kind = CELL_RECS[t]
        col = last_col + 1 if 12 <= t <= 18 else r.u32()
        sty = r.u32() & 0xFFFFFF
        d = {"ref": a1(row, col)}
        fmla = None
        if kind == "blank":
            d.update(type="blank", value=None, display="")
        elif kind == "rk":
            v = rk(r.u32())
            d.update(type="n", **self.number(v, sty, fmt_kind, render_number))
        elif kind == "real":
            d.update(type="n", **self.number(r.f64(), sty, fmt_kind, render_number))
        elif kind in ("error", "ferr"):
            e = ERR.get(r.u8(), "#ERR")
            d.update(type="e", value=e, display=e)
        elif kind in ("bool", "fbool"):
            b = bool(r.u8())
            d.update(type="b", value=b, display="TRUE" if b else "FALSE")
        elif kind == "st":
            s = r.wstr()
            d.update(type="inlineStr", value=s, display=s)
        elif kind == "rstr":
            s, fl = rich_str(r)
            d.update(type="inlineStr", value=s, display=s, rich=True)
        elif kind == "isst":
            i = r.u32()
            if i < len(self.sst):
                d.update(type="s", value=self.sst[i], display=self.sst[i])
            else:
                d.update(type="s", value=None, display="", bad_shared_index=i)
        elif kind == "fstr":
            s = r.wstr()
            d.update(type="str", value=s, display=s)
        elif kind == "fnum":
            d.update(type="n", **self.number(r.f64(), sty, fmt_kind, render_number))
        if kind.startswith("f"):
            r.u16()  # grbitFlags (fAlwaysCalc, ...)
            fmla = parsed_formula(r)
            pending.append((d, fmla[0], fmla[1], row, col))
        d["_col"] = col
        return d

    def number(self, v, sty, fmt_kind, render_number):
        fid = self.xfs[sty] if sty < len(self.xfs) else 0
        code = self.numfmts.get(fid, "General")
        out = {"value": v if v != int(v) or abs(v) > 1e15 else int(v)}
        k = fmt_kind(code)
        out["display"] = render_number(v, k, code, self.date1904)
        if k != "general":
            out["format"] = code
        return out

    def comments(self, part):
        authors, out, cur = [], [], None
        for t, d, off in self.stream(part, "comments"):
            rd = Rd(d)
            if t == 632:
                a = self.safe(part, t, off, rd.wstr)
                authors.append(a)
            elif t == 635:
                v = self.safe(part, t, off, lambda: (rd.u32(), rd.rfx()))
                if v:
                    au = authors[v[0]] if v[0] < len(authors) else None
                    cur = {"ref": ref_range(*v[1]), "author": au, "text": ""}
                    out.append(cur)
            elif t == 637 and cur is not None:
                v = self.safe(part, t, off, lambda: rich_str(rd)[0])
                cur["text"] = v or ""
            elif t == 636:
                cur = None
        return out


MAX_CELLS = 1_000_000
