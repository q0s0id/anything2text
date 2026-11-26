"""Excel 97-2003 binary workbooks (.xls/.xlt, BIFF8 "Workbook" stream; BIFF5/7 "Book" best effort) on the own CFB
reader ([MS-XLS]); stdlib only.

* record stream with CONTINUE handling (SST strings split across records incl. the per-continuation high-byte flag);
* globals: BOF/version, CODEPAGE, DATEMODE (1900/1904), FILEPASS (RC4 / RC4 CryptoAPI / XOR decrypted with supplied or default passwords via a2t.msocrypt), WRITEACCESS,
  BOUNDSHEET (sheet order, hidden/very hidden, worksheet/chart/macro/VB module), SST, FORMAT + XF (number formats ->
  dates/times/percent via the shared office helpers), FONT, NAME (defined names incl. built-ins with decompiled
  formulas), SUPBOOK/EXTERNSHEET/EXTERNNAME (3-D refs, add-in functions);
* sheet substreams: LABELSST/LABEL/RSTRING/NUMBER/RK/MULRK/BOOLERR/FORMULA (cached number/string/bool/error/empty
  results; STRING records), formulas decompiled from RPN ptgs to A1 text (refs/areas/3-D/names/functions incl.
  variable-arity and add-in, attr SUM/CHOOSE, array constants, shared formulas via SHRFMLA with relative ptgRefN/AreaN,
  array formulas), MERGEDCELLS, hidden rows (ROW) and columns (COLINFO), HLINK hyperlinks, NOTE comments with TXO
  text, HEADER/FOOTER, WINDOW2 flags, sheet protection, embedded chart substreams skipped as a unit;
* embedded OLE objects (MBD* storages) converted as children; every stream kept raw.
Not decoded (kept raw): conditional formats, data validation, pivot caches, drawings beyond comment text,
BIFF5 formulas (raw rgce), rich-text runs/phonetic data (strings only), encrypted workbooks whose password is unknown (reported).
"""
from __future__ import annotations

import math
import re
import struct
from decimal import Decimal

from .. import budget
from ..core import Report
from ..markdown import esc, table
from ..registry import register
from .legacy_common import (Streams, cfb_fallback, embedded_storages, flat_props, generic_fallback, has_stream, py_codec, u16, u32)

MAX_RECORDS = 5_000_000
MAX_CELLS = 1_000_000
MAX_SST = 2_000_000
MAX_MD_CHARS = 4 << 20
MAX_FORMULA_TOKENS = 20_000

ERR = {0x00: "#NULL!", 0x07: "#DIV/0!", 0x0F: "#VALUE!", 0x17: "#REF!", 0x1D: "#NAME?", 0x24: "#NUM!", 0x2A: "#N/A", 0x2B: "#GETTING_DATA"}
BUILTIN_NAMES = ["Consolidate_Area", "Auto_Open", "Auto_Close", "Extract", "Database", "Criteria", "Print_Area", "Print_Titles",
                 "Recorder", "Data_Form", "Auto_Activate", "Auto_Deactivate", "Sheet_Title", "_FilterDatabase"]
SHEET_TYPES = {0: "worksheet", 1: "macro", 2: "chart", 6: "vbmodule"}
STATES = {0: "visible", 1: "hidden", 2: "veryHidden"}
REC_NAMES = {0x0006: "FORMULA", 0x000A: "EOF", 0x000C: "CALCCOUNT", 0x000D: "CALCMODE", 0x000E: "PRECISION", 0x000F: "REFMODE",
             0x0010: "DELTA", 0x0011: "ITERATION", 0x0012: "PROTECT", 0x0013: "PASSWORD", 0x0014: "HEADER", 0x0015: "FOOTER",
             0x0017: "EXTERNSHEET", 0x0018: "NAME", 0x0019: "WINDOWPROTECT", 0x001C: "NOTE", 0x001D: "SELECTION", 0x0022: "DATEMODE",
             0x0023: "EXTERNNAME", 0x0026: "LEFTMARGIN", 0x0027: "RIGHTMARGIN", 0x0028: "TOPMARGIN", 0x0029: "BOTTOMMARGIN",
             0x002A: "PRINTHEADERS", 0x002B: "PRINTGRIDLINES", 0x002F: "FILEPASS", 0x0031: "FONT", 0x003C: "CONTINUE", 0x003D: "WINDOW1",
             0x0040: "BACKUP", 0x0041: "PANE", 0x0042: "CODEPAGE", 0x004D: "PLS", 0x0050: "DCON", 0x0055: "DEFCOLWIDTH",
             0x005C: "WRITEACCESS", 0x005D: "OBJ", 0x005E: "UNCALCED", 0x005F: "SAVERECALC", 0x007D: "COLINFO", 0x0080: "GUTS",
             0x0081: "WSBOOL", 0x0082: "GRIDSET", 0x0083: "HCENTER", 0x0084: "VCENTER", 0x0085: "BOUNDSHEET", 0x0086: "WRITEPROT",
             0x008C: "COUNTRY", 0x008D: "HIDEOBJ", 0x0092: "PALETTE", 0x009C: "FNGROUPCOUNT", 0x00A0: "SCL", 0x00A1: "SETUP",
             0x00BD: "MULRK", 0x00BE: "MULBLANK", 0x00C1: "MMS", 0x00D6: "RSTRING", 0x00D7: "DBCELL", 0x00DA: "BOOKBOOL",
             0x00E0: "XF", 0x00E1: "INTERFACEHDR", 0x00E2: "INTERFACEEND", 0x00E5: "MERGEDCELLS", 0x00EB: "MSODRAWINGGROUP",
             0x00EC: "MSODRAWING", 0x00ED: "MSODRAWINGSELECTION", 0x00FC: "SST", 0x00FD: "LABELSST", 0x00FF: "EXTSST",
             0x013D: "TABID", 0x0160: "USESELFS", 0x0161: "DSF", 0x01AE: "SUPBOOK", 0x01AF: "PROT4REV", 0x01B0: "CONDFMT",
             0x01B1: "CF", 0x01B2: "DVAL", 0x01B6: "TXO", 0x01B7: "REFRESHALL", 0x01B8: "HLINK", 0x01BA: "CODENAME", 0x01BC: "PROT4REVPASS",
             0x01BE: "DV", 0x01C0: "EXCEL9FILE", 0x01C1: "RECALCID", 0x0200: "DIMENSIONS", 0x0201: "BLANK", 0x0203: "NUMBER",
             0x0204: "LABEL", 0x0205: "BOOLERR", 0x0207: "STRING", 0x0208: "ROW", 0x020B: "INDEX", 0x0221: "ARRAY", 0x0225: "DEFAULTROWHEIGHT",
             0x0236: "TABLE", 0x023E: "WINDOW2", 0x027E: "RK", 0x0293: "STYLE", 0x041E: "FORMAT", 0x04BC: "SHRFMLA", 0x0800: "HLINKTOOLTIP",
             0x0809: "BOF", 0x0863: "BOOKEXT", 0x0892: "STYLEEXT", 0x088C: "COMPAT12", 0x0896: "THEME", 0x089A: "MTRSETTINGS",
             0x089B: "COMPRESSPICTURES", 0x08A3: "FORCEFULLCALCULATION", 0x0867: "FEATHEADR", 0x0868: "FEAT", 0x087B: "CFEX",
             0x087C: "XFCRC", 0x087D: "XFEXT", 0x0894: "LISTOBJ", 0x0895: "LISTFIELD", 0x01AA: "USERSVIEWBEGIN", 0x01AB: "USERSVIEWEND",
             0x00B0: "SXVIEW", 0x0099: "STANDARDWIDTH", 0x009D: "AUTOFILTERINFO", 0x009E: "AUTOFILTER", 0x0090: "SORT",
             0x001B: "HORIZONTALPAGEBREAKS", 0x001A: "VERTICALPAGEBREAKS", 0x00EF: "PHONETICINFO", 0x0866: "HEADERFOOTER",
             0x00D3: "OBJPROJ", 0x01B5: "UNKNOWN_1B5"}

# function table: id -> (name, fixed argument count or None when only used via ptgFuncVar)
FUNCS = {0: ("COUNT", None), 1: ("IF", None), 2: ("ISNA", 1), 3: ("ISERROR", 1), 4: ("SUM", None), 5: ("AVERAGE", None), 6: ("MIN", None),
         7: ("MAX", None), 8: ("ROW", None), 9: ("COLUMN", None), 10: ("NA", 0), 11: ("NPV", None), 12: ("STDEV", None), 13: ("DOLLAR", None),
         14: ("FIXED", None), 15: ("SIN", 1), 16: ("COS", 1), 17: ("TAN", 1), 18: ("ATAN", 1), 19: ("PI", 0), 20: ("SQRT", 1), 21: ("EXP", 1),
         22: ("LN", 1), 23: ("LOG10", 1), 24: ("ABS", 1), 25: ("INT", 1), 26: ("SIGN", 1), 27: ("ROUND", 2), 28: ("LOOKUP", None),
         29: ("INDEX", None), 30: ("REPT", 2), 31: ("MID", 3), 32: ("LEN", 1), 33: ("VALUE", 1), 34: ("TRUE", 0), 35: ("FALSE", 0),
         36: ("AND", None), 37: ("OR", None), 38: ("NOT", 1), 39: ("MOD", 2), 40: ("DCOUNT", 3), 41: ("DSUM", 3), 42: ("DAVERAGE", 3),
         43: ("DMIN", 3), 44: ("DMAX", 3), 45: ("DSTDEV", 3), 46: ("VAR", None), 47: ("DVAR", 3), 48: ("TEXT", 2), 49: ("LINEST", None),
         50: ("TREND", None), 51: ("LOGEST", None), 52: ("GROWTH", None), 56: ("PV", None), 57: ("FV", None), 58: ("NPER", None),
         59: ("PMT", None), 60: ("RATE", None), 61: ("MIRR", 3), 62: ("IRR", None), 63: ("RAND", 0), 64: ("MATCH", None), 65: ("DATE", 3),
         66: ("TIME", 3), 67: ("DAY", 1), 68: ("MONTH", 1), 69: ("YEAR", 1), 70: ("WEEKDAY", None), 71: ("HOUR", 1), 72: ("MINUTE", 1),
         73: ("SECOND", 1), 74: ("NOW", 0), 75: ("AREAS", 1), 76: ("ROWS", 1), 77: ("COLUMNS", 1), 78: ("OFFSET", None), 82: ("SEARCH", None),
         83: ("TRANSPOSE", 1), 86: ("TYPE", 1), 97: ("ATAN2", 2), 98: ("ASIN", 1), 99: ("ACOS", 1), 100: ("CHOOSE", None),
         101: ("HLOOKUP", None), 102: ("VLOOKUP", None), 105: ("ISREF", 1), 109: ("LOG", None), 111: ("CHAR", 1), 112: ("LOWER", 1),
         113: ("UPPER", 1), 114: ("PROPER", 1), 115: ("LEFT", None), 116: ("RIGHT", None), 117: ("EXACT", 2), 118: ("TRIM", 1),
         119: ("REPLACE", 4), 120: ("SUBSTITUTE", None), 121: ("CODE", 1), 124: ("FIND", None), 125: ("CELL", None), 126: ("ISERR", 1),
         127: ("ISTEXT", 1), 128: ("ISNUMBER", 1), 129: ("ISBLANK", 1), 130: ("T", 1), 131: ("N", 1), 140: ("DATEVALUE", 1),
         141: ("TIMEVALUE", 1), 142: ("SLN", 3), 143: ("SYD", 4), 144: ("DDB", None), 148: ("INDIRECT", None), 162: ("CLEAN", 1),
         163: ("MDETERM", 1), 164: ("MINVERSE", 1), 165: ("MMULT", 2), 167: ("IPMT", None), 168: ("PPMT", None), 169: ("COUNTA", None),
         183: ("PRODUCT", None), 184: ("FACT", 1), 189: ("DPRODUCT", 3), 190: ("ISNONTEXT", 1), 193: ("STDEVP", None), 194: ("VARP", None),
         195: ("DSTDEVP", 3), 196: ("DVARP", 3), 197: ("TRUNC", None), 198: ("ISLOGICAL", 1), 199: ("DCOUNTA", 3), 204: ("USDOLLAR", None),
         205: ("FINDB", None), 206: ("SEARCHB", None), 207: ("REPLACEB", 4), 208: ("LEFTB", None), 209: ("RIGHTB", None), 210: ("MIDB", 3),
         211: ("LENB", 1), 212: ("ROUNDUP", 2), 213: ("ROUNDDOWN", 2), 214: ("ASC", 1), 215: ("DBCS", 1), 216: ("RANK", None),
         219: ("ADDRESS", None), 220: ("DAYS360", None), 221: ("TODAY", 0), 222: ("VDB", None), 227: ("MEDIAN", None),
         228: ("SUMPRODUCT", None), 229: ("SINH", 1), 230: ("COSH", 1), 231: ("TANH", 1), 232: ("ASINH", 1), 233: ("ACOSH", 1),
         234: ("ATANH", 1), 235: ("DGET", 3), 244: ("INFO", 1), 247: ("DB", None), 252: ("FREQUENCY", 2), 261: ("ERROR.TYPE", 1),
         269: ("AVEDEV", None), 270: ("BETADIST", None), 271: ("GAMMALN", 1), 272: ("BETAINV", None), 273: ("BINOMDIST", 4),
         274: ("CHIDIST", 2), 275: ("CHIINV", 2), 276: ("COMBIN", 2), 277: ("CONFIDENCE", 3), 278: ("CRITBINOM", 3), 279: ("EVEN", 1),
         280: ("EXPONDIST", 3), 281: ("FDIST", 3), 282: ("FINV", 3), 283: ("FISHER", 1), 284: ("FISHERINV", 1), 285: ("FLOOR", 2),
         286: ("GAMMADIST", 4), 287: ("GAMMAINV", 3), 288: ("CEILING", 2), 289: ("HYPGEOMDIST", 4), 290: ("LOGNORMDIST", 3),
         291: ("LOGINV", 3), 292: ("NEGBINOMDIST", 3), 293: ("NORMDIST", 4), 294: ("NORMSDIST", 1), 295: ("NORMINV", 3),
         296: ("NORMSINV", 1), 297: ("STANDARDIZE", 3), 298: ("ODD", 1), 299: ("PERMUT", 2), 300: ("POISSON", 3), 301: ("TDIST", 3),
         302: ("WEIBULL", 4), 303: ("SUMXMY2", 2), 304: ("SUMX2MY2", 2), 305: ("SUMX2PY2", 2), 306: ("CHITEST", 2), 307: ("CORREL", 2),
         308: ("COVAR", 2), 309: ("FORECAST", 3), 310: ("FTEST", 2), 311: ("INTERCEPT", 2), 312: ("PEARSON", 2), 313: ("RSQ", 2),
         314: ("STEYX", 2), 315: ("SLOPE", 2), 316: ("TTEST", 4), 317: ("PROB", None), 318: ("DEVSQ", None), 319: ("GEOMEAN", None),
         320: ("HARMEAN", None), 321: ("SUMSQ", None), 322: ("KURT", None), 323: ("SKEW", None), 324: ("ZTEST", None), 325: ("LARGE", 2),
         326: ("SMALL", 2), 327: ("QUARTILE", 2), 328: ("PERCENTILE", 2), 329: ("PERCENTRANK", None), 330: ("MODE", None),
         331: ("TRIMMEAN", 2), 332: ("TINV", 2), 336: ("CONCATENATE", None), 337: ("POWER", 2), 342: ("RADIANS", 1), 343: ("DEGREES", 1),
         344: ("SUBTOTAL", None), 345: ("SUMIF", None), 346: ("COUNTIF", 2), 347: ("COUNTBLANK", 1), 350: ("ISPMT", 4),
         351: ("DATEDIF", 3), 352: ("DATESTRING", 1), 353: ("NUMBERSTRING", 2), 354: ("ROMAN", None), 358: ("GETPIVOTDATA", None),
         359: ("HYPERLINK", None), 360: ("PHONETIC", 1), 361: ("AVERAGEA", None), 362: ("MAXA", None), 363: ("MINA", None),
         364: ("STDEVPA", None), 365: ("VARPA", None), 366: ("STDEVA", None), 367: ("VARA", None), 255: ("_UDF", None)}
BINOPS = {0x03: "+", 0x04: "-", 0x05: "*", 0x06: "/", 0x07: "^", 0x08: "&", 0x09: "<", 0x0A: "<=", 0x0B: "=", 0x0C: ">=", 0x0D: ">",
          0x0E: "<>", 0x0F: " ", 0x10: ",", 0x11: ":"}


class XlsError(ValueError):
    pass


def col_name(c: int) -> str:
    from .office import col_letters
    return col_letters(c)


def a1(r, c, rrel=True, crel=True):
    return f"{'' if crel else '$'}{col_name(c)}{'' if rrel else '$'}{r + 1}"


def _plain_sheet(n: str) -> bool:
    return bool(n) and all(ch.isalnum() or ch in "_." for ch in n) and not n[0].isdigit()


def quote_sheet(n: str) -> str:
    if _plain_sheet(n):
        return n
    return "'" + n.replace("'", "''") + "'"


class Seg:
    """Reader over a record payload + its CONTINUE payloads (string characters may switch width per continuation)."""

    def __init__(self, parts):
        self.parts = [p for p in parts]
        self.i, self.p = 0, 0

    def _need(self):
        while self.i < len(self.parts) and self.p >= len(self.parts[self.i]):
            self.i += 1
            self.p = 0
        if self.i >= len(self.parts):
            raise XlsError("record data exhausted")

    def read(self, n):
        out = bytearray()
        while n > 0:
            self._need()
            part = self.parts[self.i]
            k = min(n, len(part) - self.p)
            out += part[self.p:self.p + k]
            self.p += k
            n -= k
        return bytes(out)

    def u8(self):
        return self.read(1)[0]

    def u16(self):
        return struct.unpack("<H", self.read(2))[0]

    def u32(self):
        return struct.unpack("<I", self.read(4))[0]

    def skip(self, n):
        while n > 0:
            if self.i >= len(self.parts):
                return
            part = self.parts[self.i]
            k = min(n, len(part) - self.p)
            self.p += k
            n -= k
            if self.p >= len(part):
                self.i += 1
                self.p = 0

    def chars(self, cch, high):
        out = []
        first = True
        while cch > 0:
            if not first or (self.i < len(self.parts) and self.p >= len(self.parts[self.i])):
                # crossing into a CONTINUE: a fresh option byte says the width of the rest
                if self.i < len(self.parts) and self.p >= len(self.parts[self.i]):
                    self.i += 1
                    self.p = 0
                    if self.i >= len(self.parts):
                        raise XlsError("string continues past the record data")
                    high = self.parts[self.i][self.p] & 1
                    self.p += 1
            first = False
            part = self.parts[self.i] if self.i < len(self.parts) else b""
            w = 2 if high else 1
            avail = (len(part) - self.p) // w
            if avail <= 0:
                if self.i >= len(self.parts) - 1:
                    raise XlsError("string truncated")
                self.p = len(part)
                continue
            k = min(cch, avail)
            raw = part[self.p:self.p + k * w]
            out.append(raw.decode("utf-16-le", "replace") if high else raw.decode("latin-1"))
            self.p += k * w
            cch -= k
        return "".join(out)


def xl_string(b: bytes, p: int, cch_bytes=2, biff=8, codec="cp1252"):
    """XLUnicodeString (cch u16) / ShortXLUnicodeString (cch u8) at p -> (text, end). BIFF5: cch + 8-bit bytes."""
    if cch_bytes == 2:
        cch = u16(b, p)
    else:
        cch = b[p]
    p += cch_bytes
    if biff < 8:
        return b[p:p + cch].decode(codec, "replace"), p + cch
    flags = b[p]
    p += 1
    rich = ext = 0
    if flags & 8:
        rich = u16(b, p)
        p += 2
    if flags & 4:
        ext = u32(b, p)
        p += 4
    if flags & 1:
        s = b[p:p + 2 * cch].decode("utf-16-le", "replace")
        p += 2 * cch
    else:
        s = b[p:p + cch].decode("latin-1")
        p += cch
    return s, p + 4 * rich + ext


class Workbook:
    def __init__(self, st: Streams, rep: Report, path: str, opts):
        self.st, self.rep, self.path, self.opts = st, rep, path, opts
        wb = st.get("Workbook", "Workbook stream (BIFF8 records)")
        self.biff = 8
        if wb is None:
            wb = st.get("Book", "Book stream (BIFF5/7 records)")
            self.biff = 5
        if wb is None:
            raise XlsError("no Workbook/Book stream")
        self.wb = wb
        self.codec = "cp1252"
        self.recs = self.records()
        self.decryption = None
        self._decrypt()
        self.by_off = {r[0]: i for i, r in enumerate(self.recs)}
        self.ncells = 0
        self.cut = False

    def records(self):
        b = self.wb
        out = []
        p = 0
        n = len(b)
        while p + 4 <= n:
            t, ln = struct.unpack_from("<HH", b, p)
            if t == 0 and ln == 0 and not b[p:p + 64].strip(b"\0"):
                break  # zero padding at the end of the stream
            data = b[p + 4:p + 4 + ln]
            if t == 0x003C and out:
                out[-1][3].append(data)
            else:
                out.append((p, t, data, []))
            p += 4 + ln
            if len(out) >= MAX_RECORDS:
                budget.note(self.rep, "BIFF records per workbook", MAX_RECORDS, kept="raw Workbook stream")
                break
        if p + 4 <= n and p < n and b[p:].strip(b"\0") and len(out) < MAX_RECORDS:
            self.rep.warn(f"Workbook stream: record parsing stopped at {p} of {n}")
        return out

    def _decrypt(self):
        """FILEPASS: try the supplied + default passwords; on success rebuild the stream with decrypted record data."""
        from .. import msocrypt
        fp = next(((i, r) for i, r in enumerate(self.recs[:64]) if r[1] == 0x002F), None)
        if fp is None:
            return
        i, (off, _t, d, _c) = fp
        try:
            if self.biff < 8 and len(d) >= 4:
                ci = msocrypt.XorCipher(u16(d, 0), u16(d, 2))
            elif len(d) >= 6 and u16(d, 0) == 0:
                ci = msocrypt.XorCipher(u16(d, 2), u16(d, 4))
            elif len(d) >= 2 and u16(d, 0) == 1:
                ci = msocrypt.parse_encryption_info(d, 2)
            else:
                raise msocrypt.CryptoError("unknown FILEPASS encryption type")
        except (msocrypt.CryptoError, struct.error) as ex:
            self.decryption = {"status": "unsupported", "error": str(ex)}
            return
        info = ci.describe()
        if not ci.unlock(msocrypt.password_list(self.opts)):
            self.decryption = {**info, "status": "password required (supply with --password)"}
            return
        b = bytearray(self.wb)
        n = len(b)
        ks = ci.keystream(n, 1024) if isinstance(ci, msocrypt.Rc4Cipher) else None
        p = off + 4 + len(d)
        while p + 4 <= n:
            t, ln = struct.unpack_from("<HH", b, p)
            ds, de = p + 4, min(p + 4 + ln, n)
            if t not in (0x0809, 0x002F, 0x00E1, 0x0194, 0x0195, 0x0196, 0x0138):
                s0 = ds + 4 if t == 0x0085 else ds
                if s0 < de:
                    if ks is not None:
                        b[s0:de] = msocrypt._xor(bytes(b[s0:de]), ks[s0:de])
                    else:
                        dec = ci.decrypt_record(bytes(b[ds:de]), ds)
                        b[s0:de] = dec[s0 - ds:]
            p += 4 + ln
        self.wb = bytes(b)
        self.recs = self.records()
        pw = ci.password
        self.decryption = {**info, "status": "decrypted",
                           "password": "VelvetSweatshop (Excel default: write-protected only)" if pw == "VelvetSweatshop" else
                           "(empty)" if pw == "" else "(supplied)"}
        self.rep.warn(f"workbook was encrypted ({info['method']}); decrypted with {self.decryption['password']} password")

    # -- globals
    def globals_(self):
        rep = self.rep
        g = {"sheets": [], "formats": {}, "xfs": [], "fonts": [], "names": [], "supbooks": [], "externsheets": [], "sst": [],
             "date1904": False, "record_counts": {}}
        if not self.recs or self.recs[0][1] not in (0x0809, 0x0409, 0x0209, 0x0009):
            raise XlsError("workbook stream does not start with BOF")
        bof = self.recs[0][2]
        if len(bof) >= 4:
            vers, dt = u16(bof, 0), u16(bof, 2)
            g["bof"] = {"version": f"0x{vers:04X}", "type": f"0x{dt:04X}"}
            if len(bof) >= 8:
                g["bof"].update({"build": u16(bof, 4), "year": u16(bof, 6)})
            if vers == 0x0600:
                self.biff = 8
            elif vers == 0x0500:
                self.biff = 5
            g["biff"] = self.biff
        i = 1
        cur_sup = None
        while i < len(self.recs):
            off, t, d, conts = self.recs[i]
            g["record_counts"][t] = g["record_counts"].get(t, 0) + 1
            try:
                if t == 0x000A:
                    break
                if t == 0x0042 and len(d) >= 2:
                    cp = u16(d, 0)
                    g["codepage"] = cp
                    if self.biff < 8:
                        self.codec = py_codec(32769 and (1252 if cp == 32769 else 10000 if cp == 32768 else cp))
                elif t == 0x0022 and len(d) >= 2:
                    g["date1904"] = bool(u16(d, 0))
                elif t == 0x002F:
                    kind = "XOR obfuscation" if len(d) >= 2 and u16(d, 0) == 0 else "RC4"
                    if len(d) >= 6 and u16(d, 0) == 1:
                        kind = {1: "RC4", 2: "RC4 CryptoAPI", 3: "RC4 CryptoAPI", 4: "RC4 CryptoAPI"}.get(u16(d, 2), "RC4")
                    if self.biff < 8:
                        kind = "XOR obfuscation"
                    if not (self.decryption and self.decryption.get("status") == "decrypted"):
                        g["encrypted"] = kind
                        break  # everything after FILEPASS is ciphertext
                elif t == 0x005C and d:
                    try:
                        g["write_access"] = (xl_string(d, 0, 2, self.biff, self.codec) if self.biff == 8 else
                                             xl_string(d, 0, 1, 5, self.codec))[0].rstrip(" \0")
                    except (IndexError, struct.error):
                        pass
                elif t == 0x0085 and len(d) >= 8:
                    pos, hs, dt = u32(d, 0), d[4], d[5]
                    name = xl_string(d, 6, 1, self.biff, self.codec)[0]
                    g["sheets"].append({"index": len(g["sheets"]), "name": name, "state": STATES.get(hs & 3, f"state{hs & 3}"),
                                        "kind": SHEET_TYPES.get(dt, f"type{dt}"), "bof_offset": pos})
                elif t == 0x041E and len(d) >= 3:
                    ifmt = u16(d, 0)
                    g["formats"][ifmt] = xl_string(d, 2, 2 if self.biff == 8 else 1, self.biff, self.codec)[0]
                elif t == 0x00E0 and len(d) >= 6:
                    g["xfs"].append({"font": u16(d, 0), "fmt": u16(d, 2), "style": bool(u16(d, 4) & 4)})
                elif t == 0x0031 and len(d) >= 15:
                    nm = xl_string(d, 14, 1, self.biff, self.codec)[0] if len(d) > 14 else None
                    g["fonts"].append({"name": nm, "height_pt": u16(d, 0) / 20, "bold": u16(d, 6) >= 700, "italic": bool(u16(d, 2) & 2)})
                elif t == 0x00FC:
                    g["sst"] = self.read_sst(d, conts)
                elif t == 0x01AE and len(d) >= 4:
                    ctab, cch = u16(d, 0), u16(d, 2)
                    if cch == 0x0401:
                        cur_sup = {"kind": "self", "names": []}
                    elif cch == 0x3A01:
                        cur_sup = {"kind": "addin", "names": []}
                    else:
                        try:
                            seg = Seg([d] + conts)
                            seg.skip(2)
                            c2 = seg.u16()
                            fl = seg.u8()
                            url = seg.chars(c2, fl & 1)
                            sheets = []
                            for _ in range(min(ctab, 4096)):
                                c3 = seg.u16()
                                f3 = seg.u8()
                                sheets.append(seg.chars(c3, f3 & 1))
                        except XlsError:
                            url, sheets = None, []
                        cur_sup = {"kind": "external", "url": url, "sheets": sheets, "names": []}
                    g["supbooks"].append(cur_sup)
                elif t == 0x0023 and cur_sup is not None and len(d) >= 7:
                    try:
                        nm = xl_string(d, 6, 1, self.biff, self.codec)[0]
                    except (IndexError, struct.error):
                        nm = "?"
                    cur_sup["names"].append(nm)
                elif t == 0x0017 and self.biff == 8 and len(d) >= 2:
                    seg = Seg([d] + conts)
                    n = seg.u16()
                    for _ in range(min(n, 65535)):
                        try:
                            sb, f, l_ = seg.u16(), struct.unpack("<h", seg.read(2))[0], struct.unpack("<h", seg.read(2))[0]
                        except XlsError:
                            break
                        g["externsheets"].append((sb, f, l_))
                elif t == 0x0018 and len(d) >= 14:
                    g["names"].append(self.read_name(d, conts))
                elif t == 0x01BA and d:
                    try:
                        g["codename"] = xl_string(d, 0, 2, self.biff, self.codec)[0]
                    except (IndexError, struct.error):
                        pass
                elif t == 0x00D3:
                    g["has_vba_project"] = True
                elif t == 0x0012 and len(d) >= 2:
                    g["structure_protected"] = bool(u16(d, 0))
            except (IndexError, struct.error, XlsError) as ex:
                rep.warn(f"{REC_NAMES.get(t, hex(t))} record at {off}: {ex}")
            i += 1
        return g

    def read_sst(self, d, conts):
        seg = Seg([d] + conts)
        out = []
        try:
            seg.u32()
            n = seg.u32()
        except XlsError:
            return out
        if n > MAX_SST:
            budget.note(self.rep, "shared strings", MAX_SST, declared=n)
            n = MAX_SST
        for _ in range(n):
            try:
                cch = seg.u16()
                fl = seg.u8()
                runs = seg.u16() if fl & 8 else 0
                ext = seg.u32() if fl & 4 else 0
                s = seg.chars(cch, fl & 1)
                seg.skip(4 * runs + ext)
            except XlsError as ex:
                self.rep.warn(f"SST: {ex} after {len(out)} of {n} strings")
                break
            out.append(s)
        return out

    def read_name(self, d, conts):
        grbit, chkey, cch, cce = u16(d, 0), d[2], d[3], u16(d, 4)
        itab = u16(d, 8)
        p = 14
        builtin = bool(grbit & 0x20)
        if self.biff == 8:
            fl = d[p]
            p += 1
            raw = d[p:p + cch * (2 if fl & 1 else 1)]
            nm = raw.decode("utf-16-le", "replace") if fl & 1 else raw.decode("latin-1")
            p += len(raw)
        else:
            nm = d[p:p + cch].decode(self.codec, "replace")
            p += cch
        if builtin and nm:
            code = ord(nm[0])
            nm = BUILTIN_NAMES[code] if code < len(BUILTIN_NAMES) else f"_builtin{code}"
        rgce = d[p:p + cce]
        rgcb = d[p + cce:]
        return {"name": nm, "hidden": bool(grbit & 1), "function": bool(grbit & 2), "builtin": builtin, "scope_sheet": itab or None,
                "_rgce": rgce, "_rgcb": rgcb}

    # -- formulas
    def sheet_ref(self, ixti):
        if ixti >= len(self.g["externsheets"]):
            return "#REF!"
        sb, f, l_ = self.g["externsheets"][ixti]
        sup = self.g["supbooks"][sb] if sb < len(self.g["supbooks"]) else None
        names = [s["name"] for s in self.g["sheets"]]
        if sup is None or sup["kind"] == "self":
            if f < 0 or f >= len(names):
                return "#REF!"
            a = names[f]
            b = names[l_] if 0 <= l_ < len(names) else a
            if a == b:
                return quote_sheet(a)
            return f"{a}:{b}" if _plain_sheet(a) and _plain_sheet(b) else "'" + f"{a}:{b}".replace("'", "''") + "'"
        if sup["kind"] == "external":
            sh = sup.get("sheets") or []
            if not sh and "\x03" in (sup.get("url") or ""):
                app, _, topic = sup["url"].partition("\x03")
                return f"{app}|{topic}"
            a = sh[f] if 0 <= f < len(sh) else "?"
            book = f"[{self.book_name(sb)}]"
            return book + a if _plain_sheet(a) else "'" + (book + a).replace("'", "''") + "'"
        return ""

    def ext_index(self, sb: int) -> int:
        """1-based position among the external SUPBOOKs (used when the book has no usable file name)."""
        return sum(1 for s in self.g["supbooks"][:sb + 1] if s["kind"] == "external")

    def book_name(self, sb: int) -> str:
        """External workbook as Excel displays it: the file name of the SUPBOOK's encoded virtual path."""
        url = (self.g["supbooks"][sb].get("url") or "") if sb < len(self.g["supbooks"]) else ""
        nm = re.split(r"[\x01-\x08/\\\\]", url)[-1] if url else ""
        return nm or str(self.ext_index(sb))

    def decompile(self, rgce: bytes, rgcb: bytes, row: int, col: int, shared=False) -> str:
        if self.biff != 8:
            raise XlsError("BIFF5 formula tokens not decompiled")
        st: list = []
        p = 0
        cb = [0]
        n = len(rgce)
        ntok = 0

        def pop(k):
            if k > len(st):
                raise XlsError("formula stack underflow")
            args = st[len(st) - k:] if k else []
            del st[len(st) - k:]
            return args

        def ref(rw, cf):
            colv = cf & 0x3FFF
            rrel, crel = bool(cf & 0x8000), bool(cf & 0x4000)
            if shared:
                if rrel:
                    rw = (row + struct.unpack("<h", struct.pack("<H", rw))[0]) & 0xFFFF
                if crel:
                    colv = (col + struct.unpack("<b", bytes([colv & 0xFF]))[0]) & 0xFF
            return a1(rw, colv, rrel, crel)

        def area(r1, r2, c1, c2):
            if r1 == 0 and r2 == 0xFFFF and not shared:  # whole columns
                a_, b_ = ("" if c1 & 0x4000 else "$") + col_name(c1 & 0x3FFF), ("" if c2 & 0x4000 else "$") + col_name(c2 & 0x3FFF)
                return f"{a_}:{b_}"
            x, y = ref(r1, c1), ref(r2, c2)
            return x if x == y else f"{x}:{y}"

        def arr_const():
            q = cb[0]
            ncol = rgcb[q] + 1
            nrow = u16(rgcb, q + 1) + 1
            q += 3
            rows = []
            for _ in range(nrow):
                vals = []
                for _ in range(ncol):
                    t = rgcb[q]
                    q += 1
                    if t == 1:
                        vals.append(num(struct.unpack_from("<d", rgcb, q)[0]))
                        q += 8
                    elif t == 2:
                        s, q = xl_string(rgcb, q, 2)
                        vals.append('"' + s.replace('"', '""') + '"')
                    elif t == 4:
                        vals.append("TRUE" if rgcb[q] else "FALSE")
                        q += 8
                    elif t == 16:
                        vals.append(ERR.get(rgcb[q], "#ERR"))
                        q += 8
                    else:
                        vals.append("")
                        q += 8
                rows.append(",".join(vals))
            cb[0] = q
            return "{" + ";".join(rows) + "}"

        while p < n:
            ntok += 1
            if ntok > MAX_FORMULA_TOKENS:
                raise XlsError("formula token budget")
            t = rgce[p]
            p += 1
            if t >= 0x20:
                base = 0x20 + (t & 0x1F)
                if base == 0x20:  # PtgArray
                    p += 7
                    st.append(arr_const())
                elif base == 0x21:
                    fid = u16(rgce, p)
                    p += 2
                    nm, argc = FUNCS.get(fid, (None, None))
                    if nm is None or argc is None:
                        raise XlsError(f"fixed-arity function id {fid} unknown")
                    st.append(f"{nm}({','.join(pop(argc))})")
                elif base == 0x22:
                    argc, fid = rgce[p] & 0x7F, u16(rgce, p + 1) & 0x7FFF
                    p += 3
                    args = pop(argc)
                    if fid == 255 and args:
                        nm = args[0]
                        if nm.startswith("_xlfn."):
                            nm = nm[6:]
                        st.append(f"{nm}({','.join(args[1:])})")
                    else:
                        nm = FUNCS.get(fid, (f"FUNC{fid}", None))[0]
                        st.append(f"{nm}({','.join(args)})")
                elif base == 0x23:
                    idx = u32(rgce, p)
                    p += 4
                    names = self.g["names"]
                    st.append(names[idx - 1]["name"] if 0 < idx <= len(names) else f"NAME{idx}")
                elif base in (0x24, 0x2C):
                    rw, cf = u16(rgce, p), u16(rgce, p + 2)
                    p += 4
                    st.append(ref(rw, cf) if base == 0x24 or shared else ref(rw, cf))
                elif base in (0x25, 0x2D):
                    r1, r2, c1, c2 = struct.unpack_from("<HHHH", rgce, p)
                    p += 8
                    st.append(area(r1, r2, c1, c2))
                elif base in (0x26, 0x27, 0x28):
                    p += 6
                    if base == 0x26:  # PtgExtraMem in rgcb
                        q = cb[0]
                        cnt = u16(rgcb, q) if q + 2 <= len(rgcb) else 0
                        cb[0] = q + 2 + 8 * cnt
                elif base == 0x29:
                    p += 2
                elif base == 0x2A:
                    p += 4
                    st.append("#REF!")
                elif base == 0x2B:
                    p += 8
                    st.append("#REF!")
                elif base == 0x39:
                    ixti, idx = u16(rgce, p), u32(rgce, p + 2)
                    p += 6
                    nm = None
                    if ixti < len(self.g["externsheets"]):
                        sb = self.g["externsheets"][ixti][0]
                        sup = self.g["supbooks"][sb] if sb < len(self.g["supbooks"]) else None
                        if sup and sup["kind"] == "self" and 0 < idx <= len(self.g["names"]):
                            n_ = self.g["names"][idx - 1]
                            nm = n_["name"]
                            if n_.get("scope_sheet") and n_["scope_sheet"] - 1 < len(self.g["sheets"]):
                                nm = quote_sheet(self.g["sheets"][n_["scope_sheet"] - 1]["name"]) + "!" + nm
                        elif sup and 0 < idx <= len(sup["names"]):
                            nm = sup["names"][idx - 1]
                            if sup["kind"] == "external":
                                if not sup.get("sheets") and "\x03" in (sup.get("url") or ""):
                                    app, _, topic = sup["url"].partition("\x03")
                                    nm = f"{app}|{topic}!'{nm}'"
                                else:
                                    nm = f"[{self.book_name(sb)}]!{nm}"
                    st.append(nm or f"NAMEX{ixti}_{idx}")
                elif base == 0x3A:
                    ixti, rw, cf = u16(rgce, p), u16(rgce, p + 2), u16(rgce, p + 4)
                    p += 6
                    sh = self.sheet_ref(ixti)
                    st.append("#REF!" if sh == "#REF!" else f"{sh}!{ref(rw, cf)}" if sh else ref(rw, cf))
                elif base == 0x3B:
                    ixti = u16(rgce, p)
                    r1, r2, c1, c2 = struct.unpack_from("<HHHH", rgce, p + 2)
                    p += 10
                    sh = self.sheet_ref(ixti)
                    st.append("#REF!" if sh == "#REF!" else (f"{sh}!" if sh else "") + area(r1, r2, c1, c2))
                elif base == 0x3C:
                    p += 6
                    st.append("#REF!")
                elif base == 0x3D:
                    p += 10
                    st.append("#REF!")
                else:
                    raise XlsError(f"ptg 0x{t:02X} not supported")
                continue
            if t == 0x01:
                rw, cc = u16(rgce, p), u16(rgce, p + 2)
                p += 4
                return ("__EXP__", rw, cc)
            if t == 0x02:
                rw, cc = u16(rgce, p), u16(rgce, p + 2)
                p += 4
                return ("__TBL__", rw, cc)
            if t in BINOPS:
                b_, a_ = st.pop() if st else "", st.pop() if st else ""
                st.append(f"{a_}{BINOPS[t]}{b_}")
            elif t == 0x12:
                st.append("+" + (st.pop() if st else ""))
            elif t == 0x13:
                st.append("-" + (st.pop() if st else ""))
            elif t == 0x14:
                st.append((st.pop() if st else "") + "%")
            elif t == 0x15:
                st.append("(" + (st.pop() if st else "") + ")")
            elif t == 0x16:
                st.append("")
            elif t == 0x17:
                s, p = xl_string(rgce, p, 1)
                st.append('"' + s.replace('"', '""') + '"')
            elif t == 0x18:
                raise XlsError("extended ptg 0x18 not supported")
            elif t == 0x19:
                grbit, w = rgce[p], u16(rgce, p + 1)
                p += 3
                if grbit & 0x04:  # tAttrChoose: jump table
                    p += 2 * (w + 1)
                elif grbit & 0x10:  # tAttrSum
                    st.append(f"SUM({st.pop() if st else ''})")
            elif t == 0x1C:
                st.append(ERR.get(rgce[p], "#ERR"))
                p += 1
            elif t == 0x1D:
                st.append("TRUE" if rgce[p] else "FALSE")
                p += 1
            elif t == 0x1E:
                st.append(str(u16(rgce, p)))
                p += 2
            elif t == 0x1F:
                st.append(num(struct.unpack_from("<d", rgce, p)[0]))
                p += 8
            else:
                raise XlsError(f"ptg 0x{t:02X} not supported")
        if len(st) != 1:
            raise XlsError(f"formula stack has {len(st)} items at the end")
        return st[0]

    def formula_text(self, rgce, rgcb, row, col, shared=False):
        try:
            r = self.decompile(rgce, rgcb, row, col, shared)
        except (XlsError, IndexError, struct.error) as ex:
            return None, str(ex)
        return r, None

    # -- sheets
    def sheet(self, sh):
        rep = self.rep
        out = {"cells": []}
        i = self.by_off.get(sh["bof_offset"])
        if i is None:
            rep.warn(f"sheet {sh['name']!r}: BOF offset {sh['bof_offset']} is not a record boundary")
            out["error"] = "BOF not found"
            return out
        bof = self.recs[i][2]
        if len(bof) >= 4:
            dt = u16(bof, 2)
            out["substream"] = {0x10: "worksheet", 0x20: "chart", 0x40: "macro", 0x06: "vb module", 0x05: "globals"}.get(dt, f"0x{dt:04X}")
        cells = {}
        merged, hidden_rows, hidden_cols, links, notes, txo, shared, arrays, pending = [], [], [], [], [], {}, {}, {}, []
        last_obj = None
        last_formula = None
        depth = 0
        i += 1
        g = self.g
        while i < len(self.recs):
            off, t, d, conts = self.recs[i]
            i += 1
            if t in (0x0809, 0x0409, 0x0209, 0x0009):
                depth += 1  # embedded chart substream
                continue
            if t == 0x000A:
                if depth == 0:
                    break
                depth -= 1
                continue
            if depth:
                continue
            try:
                if t == 0x0406:
                    t = 0x0006  # BIFF3/4 FORMULA record id written by some producers into BIFF8 files
                if t in (0x00FD, 0x0203, 0x027E, 0x0204, 0x00D6, 0x0205, 0x0006, 0x00BD):
                    if self.ncells >= MAX_CELLS:
                        if not self.cut:
                            self.cut = True
                            budget.note(rep, "cells decoded per workbook", MAX_CELLS, kept="raw Workbook stream")
                        continue
                if t == 0x00FD and len(d) >= 10:
                    r, c, xf, isst = u16(d, 0), u16(d, 2), u16(d, 4), u32(d, 6)
                    v = g["sst"][isst] if isst < len(g["sst"]) else None
                    cell = {"type": "s", "value": v, "display": v or ""}
                    if v is None:
                        cell["bad_shared_index"] = isst
                    self.put(cells, r, c, xf, cell)
                elif t == 0x0203 and len(d) >= 14:
                    r, c, xf = struct.unpack_from("<HHH", d, 0)
                    self.put(cells, r, c, xf, self.number(struct.unpack_from("<d", d, 6)[0], xf))
                elif t == 0x027E and len(d) >= 10:
                    r, c, xf = struct.unpack_from("<HHH", d, 0)
                    self.put(cells, r, c, xf, self.number(rk(u32(d, 6)), xf))
                elif t == 0x00BD and len(d) >= 6:
                    r, c0 = u16(d, 0), u16(d, 2)
                    k = (len(d) - 6) // 6
                    for j in range(k):
                        xf, v = u16(d, 4 + 6 * j), u32(d, 6 + 6 * j)
                        self.put(cells, r, c0 + j, xf, self.number(rk(v), xf))
                elif t in (0x0204, 0x00D6) and len(d) >= 8:
                    r, c, xf = struct.unpack_from("<HHH", d, 0)
                    if self.biff == 8:
                        s = Seg([d] + conts)
                        s.skip(6)
                        cch = s.u16()
                        fl = s.u8()
                        v = s.chars(cch, fl & 1)
                    else:
                        v = xl_string(d, 6, 2, 5, self.codec)[0]
                    self.put(cells, r, c, xf, {"type": "s" if t == 0x00D6 else "str", "value": v, "display": v})
                elif t == 0x0205 and len(d) >= 8:
                    r, c, xf = struct.unpack_from("<HHH", d, 0)
                    v, is_err = d[6], d[7]
                    if is_err:
                        self.put(cells, r, c, xf, {"type": "e", "value": ERR.get(v, f"#ERR{v}"), "display": ERR.get(v, f"#ERR{v}")})
                    else:
                        self.put(cells, r, c, xf, {"type": "b", "value": bool(v), "display": "TRUE" if v else "FALSE"})
                elif t == 0x0006 and len(d) >= 20:
                    r, c, xf = struct.unpack_from("<HHH", d, 0)
                    res = d[6:14]
                    cce = u16(d, 20) if len(d) >= 22 else 0
                    rgce, rgcb = d[22:22 + cce], d[22 + cce:]
                    if res[6:8] == b"\xff\xff":
                        kind = res[0]
                        if kind == 0:
                            cell = {"type": "str", "value": "", "display": ""}
                            last_formula = cell
                        elif kind == 1:
                            cell = {"type": "b", "value": bool(res[2]), "display": "TRUE" if res[2] else "FALSE"}
                        elif kind == 2:
                            cell = {"type": "e", "value": ERR.get(res[2], f"#ERR{res[2]}"), "display": ERR.get(res[2], f"#ERR{res[2]}")}
                        else:
                            cell = {"type": "str", "value": "", "display": ""}
                    else:
                        cell = self.number(struct.unpack_from("<d", res, 0)[0], xf)
                    if self.biff == 8:
                        f, err = self.formula_text(rgce, rgcb, r, c)
                        if isinstance(f, tuple):
                            pending.append((cell, f, r, c))
                        elif f is not None:
                            cell["formula"] = f
                        else:
                            cell["formula_error"] = err
                    else:
                        cell["formula_error"] = "BIFF5 formula tokens kept raw"
                    cell["record_offset"] = off
                    cell = self.put(cells, r, c, xf, cell)
                    for pend in pending[-1:]:
                        if pend[0] is not cell and pend[2:] == (r, c):
                            pending[-1] = (cell,) + pend[1:]
                    last_formula = cell if kind_is_string(res) else None
                    continue
                elif t == 0x0207 and last_formula is not None:
                    if self.biff == 8:
                        s = Seg([d] + conts)
                        cch = s.u16()
                        fl = s.u8()
                        v = s.chars(cch, fl & 1)
                    else:
                        v = xl_string(d, 0, 2, 5, self.codec)[0]
                    last_formula["value"] = v
                    last_formula["display"] = v
                elif t == 0x04BC and len(d) >= 10:
                    r1, r2, c1, c2 = u16(d, 0), u16(d, 2), d[4], d[5]
                    cce = u16(d, 8)
                    shared[(r1, c1)] = (d[10:10 + cce], d[10 + cce:], (r1, r2, c1, c2))
                elif t == 0x0221 and len(d) >= 14:
                    r1, r2, c1, c2 = u16(d, 0), u16(d, 2), d[4], d[5]
                    cce = u16(d, 12)
                    arrays[(r1, c1)] = (d[14:14 + cce], d[14 + cce:], (r1, r2, c1, c2))
                elif t == 0x0236 and len(d) >= 16:
                    r1, r2, c1, c2 = u16(d, 0), u16(d, 2), d[4], d[5]
                    fl = u16(d, 6)
                    rr, cr, rc_, cc_ = struct.unpack_from("<HHHH", d, 8)
                    if fl & 8:
                        txt = f"TABLE({a1(rr, cr)},{a1(rc_, cc_)})"
                    elif fl & 4:
                        txt = f"TABLE({a1(rr, cr)},)"
                    else:
                        txt = f"TABLE(,{a1(rr, cr)})"
                    arrays[(r1, c1)] = (None, txt, (r1, r2, c1, c2))
                elif t == 0x00E5 and len(d) >= 2:
                    n = u16(d, 0)
                    for j in range(min(n, (len(d) - 2) // 8)):
                        r1, r2, c1, c2 = struct.unpack_from("<HHHH", d, 2 + 8 * j)
                        merged.append(f"{a1(r1, c1)}:{a1(r2, c2)}")
                elif t == 0x0208 and len(d) >= 14:
                    if u16(d, 12) & 0x20:
                        hidden_rows.append(str(u16(d, 0) + 1))
                elif t == 0x007D and len(d) >= 10:
                    if u16(d, 8) & 1:
                        c1, c2 = u16(d, 0), u16(d, 2)
                        hidden_cols.append(col_name(c1) if c1 == c2 else f"{col_name(c1)}:{col_name(min(c2, 16383))}")
                elif t == 0x01B8 and len(d) >= 32:
                    h = hlink(d + b"".join(conts))
                    if h:
                        links.append(h)
                elif t == 0x0800 and len(d) >= 10 and links:
                    try:
                        links[-1]["tooltip"] = d[10:].decode("utf-16-le", "replace").rstrip("\0")
                    except Exception:  # noqa: BLE001
                        pass
                elif t == 0x005D and len(d) >= 8 and u16(d, 0) == 0x15:
                    last_obj = u16(d, 6)
                elif t == 0x01B6 and len(d) >= 14:
                    cch = u16(d, 10)
                    text = ""
                    if cch and conts:
                        try:
                            s = Seg(conts[:1] + conts[1:2])
                            fl = s.u8()
                            text = s.chars(cch, fl & 1)
                        except XlsError:
                            text = ""
                    if last_obj is not None:
                        txo[last_obj] = text
                elif t == 0x001C and len(d) >= 8:
                    r, c, fl, oid = struct.unpack_from("<HHHH", d, 0)
                    author = None
                    if self.biff == 8 and len(d) > 10:
                        try:
                            author = xl_string(d, 8, 2)[0].rstrip("\0")
                        except (IndexError, struct.error):
                            pass
                    notes.append({"ref": a1(r, c), "author": author, "shown": bool(fl & 2), "obj_id": oid})
                elif t in (0x0014, 0x0015) and d:
                    try:
                        v = xl_string(d, 0, 2, self.biff, self.codec)[0] if self.biff == 8 else xl_string(d, 0, 1, 5, self.codec)[0]
                        out["header" if t == 0x0014 else "footer"] = v
                    except (IndexError, struct.error):
                        pass
                elif t == 0x023E and len(d) >= 2:
                    fl = u16(d, 0)
                    out["window"] = {"show_formulas": bool(fl & 1), "gridlines": bool(fl & 2), "frozen": bool(fl & 8),
                                     "right_to_left": bool(fl & 0x40), "selected": bool(fl & 0x200), "page_break_preview": bool(fl & 0x800)}
                elif t == 0x0012 and len(d) >= 2 and u16(d, 0):
                    out["protected"] = True
                elif t == 0x0200 and len(d) >= 10 and self.biff == 8:
                    r1, r2, c1, c2 = u32(d, 0), u32(d, 4), u16(d, 8), u16(d, 10) if len(d) >= 12 else 0
                    out["dimension"] = f"{a1(r1, c1)}:{a1(max(r2 - 1, r1), max(c2 - 1, c1))}" if r2 > r1 and c2 > c1 else None
            except (IndexError, struct.error, XlsError) as ex:
                rep.warn(f"sheet {sh['name']!r}: {REC_NAMES.get(t, hex(t))} record at {off}: {ex}")
            if t not in (0x0006, 0x0207, 0x04BC, 0x0221, 0x0236, 0x003C):
                last_formula = None
        # shared / array formulas
        def containing(tbl, rr, cc):
            if len(tbl) > 20000:
                return None  # hostile number of shared ranges: leave the anchor unresolved (formula_error)
            for key, v in tbl.items():
                r1, r2, c1, c2 = v[2]
                if r1 <= rr <= r2 and c1 <= cc <= c2:
                    return key
            return None
        for cell, f, r, c in pending:
            kind, ar, ac = f
            if (ar, ac) not in shared and (ar, ac) not in arrays:
                k = containing(shared, ar, ac) or containing(shared, r, c)
                if k is None:
                    k = containing(arrays, ar, ac) or containing(arrays, r, c)
                if k is not None:
                    ar, ac = k
            if (ar, ac) in shared:
                rgce, rgcb, rng = shared[(ar, ac)]
                txt, err = self.formula_text(rgce, rgcb, r, c, shared=True)
                if txt is not None and not isinstance(txt, tuple):
                    cell["formula"] = txt
                    cell["formula_shared_from"] = a1(ar, ac)
                else:
                    cell["formula_error"] = err or "nested shared formula"
            elif (ar, ac) in arrays:
                rgce, rgcb, rng = arrays[(ar, ac)]
                if rgce is None:
                    cell["formula"] = rgcb
                    cell["formula_kind"] = "dataTable"
                else:
                    txt, err = self.formula_text(rgce, rgcb, ar, ac)
                    if txt is not None and not isinstance(txt, tuple):
                        cell["formula"] = txt
                    else:
                        cell["formula_error"] = err
                    cell["formula_kind"] = "array"
                cell["formula_range"] = f"{a1(rng[0], rng[2])}:{a1(rng[1], rng[3])}"
            else:
                cell["formula_error"] = f"shared/array formula anchor {a1(ar, ac)} not found"
        out["cells"] = [cells[k] for k in sorted(cells)]
        if merged:
            out["merged"] = merged
        if hidden_rows:
            out["hidden_rows"] = hidden_rows
        if hidden_cols:
            out["hidden_cols"] = hidden_cols
        if links:
            out["hyperlinks"] = links
        if notes:
            for nt in notes:
                if nt["obj_id"] in txo:
                    nt["text"] = txo[nt["obj_id"]]
            out["comments"] = notes
        return out

    def put(self, cells, r, c, xf, cell):
        self.ncells += 1
        cell = {"ref": a1(r, c), **cell, "xf": xf}
        cells[(r, c)] = cell
        return cell

    def number(self, v, xf):
        from .office import BUILTIN_FMT, fmt_kind, num_str, render_number
        g = self.g
        fid = g["xfs"][xf]["fmt"] if xf < len(g["xfs"]) else 0
        code = g["formats"].get(fid) or BUILTIN_FMT.get(fid) or ("yyyy-mm-dd" if fid in DATE_FMT_IDS else "General")
        if not math.isfinite(v):
            return {"type": "n", "value": repr(v), "display": repr(v), "note": "non-finite IEEE value"}
        val = v if v != int(v) or abs(v) > 1e15 else int(v)
        cell = {"type": "n", "value": val}
        k = fmt_kind(code)
        if k == "general":
            cell["display"] = num_str(v)
        else:
            try:
                cell["display"] = render_number(v, k, code, g["date1904"])
            except (ValueError, OverflowError):
                cell["display"] = num_str(v)
            cell["format"] = code
            cell["kind"] = k
        return cell

    def run(self):
        g = self.g = self.globals_()
        if g.get("encrypted"):
            st = (self.decryption or {}).get("status")
            self.rep.warn(f"workbook is encrypted ({g['encrypted']}); cells not decoded, streams kept raw" + (f" ({st})" if st else ""))
            return {**self.public_globals(), "encrypted": g["encrypted"]}
        for nm in g["names"]:
            txt, err = self.formula_text(nm["_rgce"], nm["_rgcb"], 0, 0)
            if txt is not None and not isinstance(txt, tuple):
                nm["value"] = txt
            elif nm["_rgce"]:
                nm["formula_error"] = err
        sheets = []
        for sh in g["sheets"]:
            s = dict(sh)
            if sh["kind"] in ("worksheet", "macro"):
                s.update(self.sheet(sh))
            elif sh["kind"] == "chart":
                s["kind"] = "chartsheet"
            sheets.append(s)
        out = self.public_globals()
        out["sheets"] = sheets
        return out

    def public_globals(self):
        g = self.g
        names = []
        for n in g["names"]:
            d = {k: v for k, v in n.items() if not k.startswith("_")}
            if d.get("scope_sheet") and d["scope_sheet"] - 1 < len(g["sheets"]):
                d["local_sheet"] = g["sheets"][d["scope_sheet"] - 1]["name"]
            names.append(d)
        return {"biff": self.biff, "encryption": self.decryption, "bof": g.get("bof"), "codepage": g.get("codepage"), "date1904": g["date1904"],
                "write_access": g.get("write_access"), "codename": g.get("codename"), "has_vba_project": g.get("has_vba_project", False),
                "structure_protected": g.get("structure_protected", False), "shared_strings": len(g["sst"]),
                "number_formats": {str(k): v for k, v in sorted(g["formats"].items())}, "xf_count": len(g["xfs"]), "fonts": g["fonts"],
                "defined_names": names, "supbooks": [{k: v for k, v in s.items()} for s in g["supbooks"]],
                "externsheets": [list(x) for x in g["externsheets"]],
                "global_record_counts": {REC_NAMES.get(k, f"0x{k:04X}"): v for k, v in sorted(g["record_counts"].items())}}


DATE_FMT_IDS = set(range(14, 23)) | {45, 46, 47} | set(range(27, 37)) | set(range(50, 59))


def kind_is_string(res: bytes) -> bool:
    return res[6:8] == b"\xff\xff" and res[0] == 0


def rk(v: int):
    if v & 2:
        x = v >> 2
        if x & 0x20000000:
            x -= 0x40000000
        val = float(x)
    else:
        val = struct.unpack("<d", struct.pack("<Q", (v & 0xFFFFFFFC) << 32))[0]
    if v & 1:
        val /= 100
    return val


def num(v: float) -> str:
    if not math.isfinite(v):
        return repr(v)
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    r = repr(v)
    if "e" in r:
        mant, ex = r.split("e")
        if -10 < int(ex) < 0:
            return format(Decimal(r), "f")  # 1.001e-05 -> 0.00001001 as typed
        return r.upper()  # 6.02e+23 -> 6.02E+23 as Excel shows it
    return r


URL_MONIKER = bytes.fromhex("e0c9ea79f9bace118c8200aa004ba90b")
FILE_MONIKER = bytes.fromhex("0303000000000000c000000000000046")


def hlink(d: bytes):
    """HLINK record -> {ref, url/file/location, display}."""
    try:
        r1, r2, c1, c2 = struct.unpack_from("<HHHH", d, 0)
        p = 8 + 16 + 4
        fl = u32(d, p)
        p += 4
        out = {"ref": a1(r1, c1) if (r1, c1) == (r2, c2) else f"{a1(r1, c1)}:{a1(r2, c2)}"}

        def hstr(p):
            n = u32(d, p)
            if n > 1 << 20:
                raise ValueError("hyperlink string too long")
            return d[p + 4:p + 4 + 2 * n].decode("utf-16-le", "replace").rstrip("\0"), p + 4 + 2 * n
        if fl & 0x14 == 0x14:
            out["display"], p = hstr(p)
        if fl & 0x80:
            out["frame"], p = hstr(p)
        if fl & 0x100 and fl & 1:
            out["target"], p = hstr(p)
        elif fl & 1:
            clsid = d[p:p + 16]
            p += 16
            if clsid == URL_MONIKER:
                n = u32(d, p)
                out["url"] = d[p + 4:p + 4 + n].decode("utf-16-le", "replace").split("\0")[0]
                p += 4 + n
            elif clsid == FILE_MONIKER:
                anti = u16(d, p)
                n = u32(d, p + 2)
                path = d[p + 6:p + 6 + n].split(b"\0")[0].decode("latin-1")
                q = p + 6 + n + 2 + 2 + 20
                cbu = u32(d, q)
                if cbu:
                    cbp = u32(d, q + 4)
                    path = d[q + 10:q + 10 + cbp].decode("utf-16-le", "replace")
                    q += 4 + cbu
                else:
                    q += 4
                out["file"] = "../" * anti + path
                p = q
            else:
                out["moniker_clsid"] = clsid.hex()
                return out
        if fl & 0x8:
            out["location"], p = hstr(p)
        return out
    except (struct.error, ValueError, IndexError):
        return None


# ------------------------------------------------------------------ converter

def xls_markdown(m, opts):
    from .office import xlsx_markdown
    d = {"sheets": [], "defined_names": [{"name": n["name"], "value": n.get("value") or n.get("formula_error") or "",
                                          "local_sheet": n.get("local_sheet"), "hidden": n.get("hidden")} for n in m.get("defined_names", [])
                                         if not n.get("builtin") or n["name"] in ("Print_Area", "Print_Titles", "_FilterDatabase")],
         "charts": []}
    for s in m.get("sheets", []):
        s2 = dict(s)
        if s.get("kind") == "macro":
            s2["kind"] = "worksheet"
        if s.get("kind") == "vbmodule":
            continue
        d["sheets"].append(s2)
    md = xlsx_markdown(d, opts)
    links = [(s["name"], h) for s in m.get("sheets", []) for h in s.get("hyperlinks", [])]
    if links:
        md += "\n### Hyperlinks\n\n" + "\n".join(f"- {esc(n)}!{h['ref']}: {esc(h.get('url') or h.get('file') or '')}"
                                                  + (f"#{esc(h['location'])}" if h.get("location") else "")
                                                  + (f" ({esc(h['display'])})" if h.get("display") else "") for n, h in links) + "\n"
    return md


@register
class XlsConverter:
    id = "xls"
    name = "Excel 97-2003 workbook (.xls)"
    extensions = (".xls", ".xlt", ".xla")
    description = ("Legacy binary Excel (BIFF8; BIFF5/7 best effort) on the own CFB reader: sheets (hidden), shared strings, cells with "
                   "number formats/dates, formulas decompiled to A1 text with cached values, shared/array formulas, merged cells, "
                   "hidden rows/cols, hyperlinks, comments, defined names, embedded objects; every stream kept raw.")

    def sniff(self, head, path):
        if has_stream(head, "Workbook") or (has_stream(head, "Book") and path.lower().endswith(self.extensions)):
            return 0.9
        if head[:8] == bytes.fromhex("d0cf11e0a1b11ae1") and path.lower().endswith(self.extensions):
            return 0.62
        return 0.0

    def convert(self, data, path, opts) -> Report:
        from ..cfb import CFBError
        rep = Report(self.id, self.name)
        try:
            st = Streams(data, rep)
        except CFBError as ex:
            return generic_fallback(data, path, opts, f"damaged compound file, workbook structure unavailable: {ex}")
        if "encryptioninfo" in st.root and "encryptedpackage" in st.root:  # password-protected OOXML (stub stream only)
            from .office_crypto import convert_encrypted
            return convert_encrypted(data, path, opts, st.cf)
        if "workbook" not in st.root and "book" not in st.root:
            return cfb_fallback(data, path, opts, "no Workbook/Book stream; shown as a generic compound file")
        return self.convert_streams(st, path, opts, rep)

    def convert_streams(self, st, path, opts, rep) -> Report:
        props = st.properties()
        model = {}
        try:
            wb = Workbook(st, rep, path, opts)
            model = wb.run()
        except (XlsError, struct.error, IndexError) as ex:
            rep.errors.append({"converter": self.id, "error": f"{type(ex).__name__}: {ex}"})
            rep.warn(f"workbook structure not decoded ({ex}); streams kept raw")
            model = {"error": str(ex)}
        mbd = [x for x in st.storages() if x[0].upper().startswith("MBD")]
        emb = embedded_storages(st, rep, path, opts, mbd) if mbd else []
        if emb:
            model["embedded_objects"] = emb
        rep.data = {"properties": props, "workbook": model, "streams": st.listing()}
        fp = flat_props(props)
        sheets = model.get("sheets", [])
        rep.summary = {k: v for k, v in {
            "kind": "xls", "biff": model.get("biff"), "title": fp.get("title"), "author": fp.get("author"),
            "last_author": fp.get("last_author"), "created": fp.get("created"), "last_saved": fp.get("last_saved"),
            "application": fp.get("application"), "encrypted": model.get("encrypted"),
            "decrypted": ((model.get("encryption") or {}).get("method") if (model.get("encryption") or {}).get("status") == "decrypted" else None),
            "sheets": len(sheets) if sheets else None,
            "hidden_sheets": sum(1 for x in sheets if x.get("state") != "visible") or None,
            "cells": sum(len(x.get("cells", [])) for x in sheets) if sheets else None,
            "formulas": sum(1 for x in sheets for c in x.get("cells", []) if c.get("formula") or c.get("formula_error")) or None,
            "formulas_not_decompiled": sum(1 for x in sheets for c in x.get("cells", []) if c.get("formula_error")) or None,
            "defined_names": len(model.get("defined_names", [])) or None, "date1904": model.get("date1904") or None,
            "embedded_objects": len(emb) or None, "vba_project": model.get("has_vba_project") or None,
        }.items() if v is not None}
        if sheets:
            md = xls_markdown(model, opts)
            if len(md) > MAX_MD_CHARS:
                budget.note(rep, "markdown characters per workbook", MAX_MD_CHARS, kept="every cell in JSON")
                md = md[:MAX_MD_CHARS] + "\n\n_(markdown truncated by budget; the JSON has everything)_\n"
            rep.markdown_sections.append(("Workbook", md))
        if fp:
            rep.markdown_sections.append(("Properties", table([{"property": k, "value": v} for k, v in fp.items()], opts)))
        if emb:
            rep.markdown_sections.append(("Embedded objects", table([{k: e.get(k) for k in ("storage", "prog_id", "detected", "child")} for e in emb], opts)))
        rep.markdown_sections.append(("Streams", table([{k: s.get(k) for k in ("path", "size", "decoded", "role")} for s in rep.data["streams"]], opts)))
        rep._md_skip_full = True
        return rep
