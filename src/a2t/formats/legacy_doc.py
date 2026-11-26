"""Word 97-2003 binary documents (.doc/.dot) on the own CFB reader ([MS-DOC]); stdlib only.

* FIB: FibBase (version, flags: complex/encrypted/obfuscated/which table stream), FibRgW, FibRgLw (ccp* story
  lengths), every FibRgFcLcb pair with its name, nFibNew;
* piece table (CLX: Prc grpprls + PlcPcd) with ANSI ("compressed", cp1252) and UTF-16 pieces, in CP order;
  Word 6/95 files (nFib < 193): fcMin..fcMac text (+ their piece table when complex), best effort;
* stories split by the ccp* counts: main text, footnotes, headers/footers (PlcfHdd stories per section),
  comments (PlcfandRef/ATRD + author table), endnotes, text boxes, header text boxes;
* paragraphs from PAPX FKPs (style via STSH: built-in sti headings + outline level, lists via PlfLst/PlfLfo
  levels -> ordered/bullet, tables via sprmPFInTable/sprmPFTtp with cell marks), character runs from CHPX FKPs
  (bold/italic/strike/underline/super/sub/hidden, tracked insert/delete, special-character flag);
* fields (0x13/0x14/0x15): instruction kept, result text shown, HYPERLINK -> link; footnote/endnote/comment
  references -> Markdown note markers; pictures (0x01/0x08) and OfficeArt BLIPs from Data/WordDocument as
  children; fonts (SttbfFfn), bookmarks, Summary/DocumentSummary properties;
* every stream kept raw (decoded ones too); budgets on pieces, FKPs, paragraphs, text and Markdown.
Not decoded (kept raw): DOP, section properties beyond breaks, table geometry (TAP), list number text patterns,
OLE objects' native data, macros, Word XOR-obfuscated files and encrypted documents whose password is unknown (reported,
no text); RC4 / RC4 CryptoAPI documents are decrypted (a2t.msocrypt) with supplied or default passwords.
"""
from __future__ import annotations

import bisect
import re
import struct

from .. import budget
from ..core import Report
from ..markdown import esc, table
from ..registry import register
from .legacy_common import (Streams, add_picture_children, blip_payload, cfb_fallback, codepage_of, embedded_storages, flat_props,
                            generic_fallback, has_stream, py_codec, scan_blips, u16, u32, i16, i32)

MAX_PIECES = 500_000
MAX_FKP_PAGES = 200_000
MAX_PARAGRAPHS = 500_000
MAX_TEXT_CHARS = 64 << 20
MAX_MD_CHARS = 4 << 20
MAX_FIELDS = 200_000

FCLCB_NAMES = ["StshfOrig", "Stshf", "PlcffndRef", "PlcffndTxt", "PlcfandRef", "PlcfandTxt", "PlcfSed", "PlcPad", "PlcfPhe", "SttbfGlsy",
               "PlcfGlsy", "PlcfHdd", "PlcfBteChpx", "PlcfBtePapx", "PlcfSea", "SttbfFfn", "PlcfFldMom", "PlcfFldHdr", "PlcfFldFtn",
               "PlcfFldAtn", "PlcfFldMcr", "SttbfBkmk", "PlcfBkf", "PlcfBkl", "Cmds", "Unused1", "SttbfMcr", "PrDrvr", "PrEnvPort",
               "PrEnvLand", "Wss", "Dop", "SttbfAssoc", "Clx", "PlcfPgdFtn", "AutosaveSource", "GrpXstAtnOwners", "SttbfAtnBkmk",
               "Unused2", "Unused3", "PlcSpaMom", "PlcSpaHdr", "PlcfAtnBkf", "PlcfAtnBkl", "Pms", "FormFldSttbs", "PlcfendRef",
               "PlcfendTxt", "PlcfFldEdn", "Unused4", "DggInfo", "SttbfRMark", "SttbCaption", "SttbAutoCaption", "PlcfWkb", "PlcfSpl",
               "PlcftxbxTxt", "PlcfFldTxbx", "PlcfHdrtxbxTxt", "PlcffldHdrTxbx", "StwUser", "SttbTtmbd", "CookieData",
               "PgdMotherOldOld", "BkdMotherOldOld", "PgdFtnOldOld", "BkdFtnOldOld", "PgdEdnOldOld", "BkdEdnOldOld", "SttbfIntlFld",
               "RouteSlip", "SttbSavedBy", "SttbFnm", "PlfLst", "PlfLfo", "PlcfTxbxBkd", "PlcfTxbxHdrBkd", "DocUndoWord9", "RgbUse",
               "Usp", "Uskf", "PlcupcRgbUse", "PlcupcUsp", "SttbGlsyStyle", "Plgosl", "Plcocx", "PlcfBteLvc", "ftModified",
               "PlcfLvcPre10", "PlcfAsumy", "PlcfGram", "SttbListNames", "SttbfUssr"]
NFIB_NAMES = {0x65: "Word 6.0", 0x67: "Word 6.0 (Mac)", 0x68: "Word 95", 0x69: "Word 95", 0xC1: "Word 97", 0xC2: "Word 97 (Mac)",
              0xD9: "Word 2000", 0x101: "Word 2002", 0x10C: "Word 2003", 0x112: "Word 2007"}
STORY_ORDER = ["main", "footnotes", "headers", "macro", "comments", "endnotes", "textboxes", "header_textboxes"]
HDD_SEP = ["footnote separator", "footnote continuation separator", "footnote continuation notice", "endnote separator",
           "endnote continuation separator", "endnote continuation notice"]
HDD_KIND = ["even header", "odd header", "even footer", "odd footer", "first header", "first footer"]
# special characters
CELL, PARA, PAGE, LINE, FLD_BEGIN, FLD_SEP, FLD_END = "\x07", "\r", "\x0c", "\x0b", "\x13", "\x14", "\x15"


class DocError(ValueError):
    pass


# ------------------------------------------------------------------ sprms

def sprm_operand_size(sprm: int, b: bytes, p: int) -> int:
    spra = sprm >> 13
    if spra in (0, 1):
        return 1
    if spra in (2, 4, 5):
        return 2
    if spra == 3:
        return 4
    if spra == 7:
        return 3
    # variable
    if p >= len(b):
        return 1
    if sprm in (0xD608, 0xD606):  # sprmTDefTable / sprmTDefTable10: cb is 2 bytes and counts itself minus 1
        if p + 2 > len(b):
            return 2
        return u16(b, p) + 1
    if sprm == 0xC615 and b[p] == 255:  # sprmPChgTabs with the long form
        q = p + 1
        cdel = b[q] if q < len(b) else 0
        q += 1 + 4 * cdel
        cadd = b[q] if q < len(b) else 0
        return 1 + 1 + 4 * cdel + 1 + 3 * cadd
    return 1 + b[p]


def parse_grpprl(b: bytes) -> list:
    out, p = [], 0
    while p + 2 <= len(b):
        sprm = u16(b, p)
        p += 2
        n = sprm_operand_size(sprm, b, p)
        if p + n > len(b):
            out.append((sprm, b[p:]))
            break
        out.append((sprm, b[p:p + n]))
        p += n
    return out


TOGGLE_C = {0x0835: "bold", 0x0836: "italic", 0x0837: "strike", 0x083C: "hidden", 0x0801: "_ins", 0x0800: "_del", 0x0855: "_spec",
            0x080A: "_ole2", 0x0806: "_data", 0x0818: "_spec_vanish", 0x083B: "caps", 0x083A: "small_caps"}


def char_props(grpprl: bytes) -> dict:
    d = {}
    for sprm, op in parse_grpprl(grpprl):
        if sprm in TOGGLE_C and op:
            d[TOGGLE_C[sprm]] = op[0]  # 0 off, 1 on, 0x80 = as the style, 0x81 = opposite of the style (resolved later)
        elif sprm == 0x2A3E and op:
            if op[0]:
                d["underline"] = True
        elif sprm == 0x2A48 and op:
            if op[0] == 1:
                d["superscript"] = True
            elif op[0] == 2:
                d["subscript"] = True
        elif sprm == 0x6A03 and len(op) >= 4:
            d["_pic"] = u32(op, 0)
        elif sprm == 0x4A30 and len(op) >= 2:
            d["_cstyle"] = u16(op, 0)
    return d


TOGGLE_NAMES = set(TOGGLE_C.values())


def resolve_toggle(v, style_value) -> bool:
    if v is True or v is False:
        return v
    if v == 0x80:
        return bool(style_value)
    if v == 0x81:
        return not style_value
    return bool(v)


def para_props(grpprl: bytes) -> dict:
    d = {}
    for sprm, op in parse_grpprl(grpprl):
        if not op:
            continue
        if sprm == 0x2416:
            d["in_table"] = bool(op[0])
        elif sprm == 0x2417:
            d["ttp"] = bool(op[0])
        elif sprm == 0x6649 and len(op) >= 4:
            d["itap"] = i32(op, 0)
        elif sprm == 0x244B:
            d["inner_cell"] = bool(op[0])
        elif sprm == 0x244C:
            d["inner_ttp"] = bool(op[0])
        elif sprm == 0x2640:
            d["outline"] = op[0]
        elif sprm == 0x460B and len(op) >= 2:
            d["ilfo"] = i16(op, 0)
        elif sprm == 0x260A:
            d["ilvl"] = op[0]
        elif sprm == 0x2403:
            d["align"] = {0: "left", 1: "center", 2: "right", 3: "justify"}.get(op[0], op[0])
    return d


# ------------------------------------------------------------------ reader

class Doc:
    def __init__(self, st: Streams, rep: Report, path: str, opts):
        self.st, self.rep, self.path, self.opts = st, rep, path, opts
        w = st.get("WordDocument", "Word main stream (FIB, text, FKPs)")
        if w is None or len(w) < 0x22:
            raise DocError("no WordDocument stream (or shorter than a FIB base)")
        self.w = w
        self.fib = self.read_fib()
        self.table = b""
        self.fc = {}

    # -- FIB
    def read_fib(self) -> dict:
        w = self.w
        ident, nfib, _unused, lid, pn_next, flags = struct.unpack_from("<HHHHHH", w, 0)
        if ident not in (0xA5EC, 0xA5DC):
            raise DocError(f"bad FIB wIdent 0x{ident:04X}")
        nfib_back, lkey, envr, flags2 = struct.unpack_from("<HIBB", w, 12)
        fib = {"wIdent": f"0x{ident:04X}", "nFib": nfib, "lid": lid, "pnNext": pn_next, "nFibBack": nfib_back, "lKey": lkey,
               "envr": envr, "flags": f"0x{flags:04X}", "template": bool(flags & 1), "glossary": bool(flags & 2), "complex": bool(flags & 4),
               "has_pictures": bool(flags & 8), "quick_saves": (flags >> 4) & 0xF, "encrypted": bool(flags & 0x100),
               "table_stream": "1Table" if flags & 0x200 else "0Table", "read_only_recommended": bool(flags & 0x400),
               "write_reservation": bool(flags & 0x800), "ext_char": bool(flags & 0x1000), "far_east": bool(flags & 0x4000),
               "obfuscated": bool(flags & 0x8000), "mac": bool(flags2 & 1)}
        self.flags = flags
        self.word6 = nfib < 0xC1
        if self.word6:
            if len(w) < 0x58:
                raise DocError("Word 6/95 FIB truncated")
            fib["fcMin"], fib["fcMac"] = u32(w, 0x18), u32(w, 0x1C)
            names = ["ccpText", "ccpFtn", "ccpHdd", "ccpMcr", "ccpAtn", "ccpEdn", "ccpTxbx", "ccpHdrTxbx"]
            fib["ccp"] = {n: i32(w, 0x34 + 4 * k) for k, n in enumerate(names)}
            # Word 6/95: the fc/lcb pairs start right after the ccp counts, in the Word 97 order (fcClx = pair 33 at 0x160)
            self.fcs = {}
            for i, name in enumerate(FCLCB_NAMES[:60]):
                q = 0x58 + 8 * i
                if q + 8 > len(w):
                    break
                self.fcs[name] = struct.unpack_from("<II", w, q)
            fib["fcClx"], fib["lcbClx"] = self.fcs.get("Clx", (0, 0))
            fib["version"] = NFIB_NAMES.get(nfib, f"nFib {nfib} (pre-97)")
            return fib
        p = 0x20
        csw = u16(w, p)
        rgw = [u16(w, p + 2 + 2 * i) for i in range(min(csw, 64)) if p + 4 + 2 * i <= len(w)]
        p += 2 + 2 * csw
        if p + 2 > len(w):
            raise DocError("FIB truncated in FibRgW")
        cslw = u16(w, p)
        rglw = [i32(w, p + 2 + 4 * i) for i in range(min(cslw, 64)) if p + 6 + 4 * i <= len(w)]
        p += 2 + 4 * cslw
        if p + 2 > len(w):
            raise DocError("FIB truncated in FibRgLw")
        cb = u16(w, p)
        fcs = {}
        pairs = []
        for i in range(min(cb, 200)):
            q = p + 2 + 8 * i
            if q + 8 > len(w):
                break
            fc_, lcb = struct.unpack_from("<II", w, q)
            name = FCLCB_NAMES[i] if i < len(FCLCB_NAMES) else f"fcLcb{i}"
            pairs.append({"index": i, "name": name, "fc": fc_, "lcb": lcb})
            fcs[name] = (fc_, lcb)
        p += 2 + 8 * cb
        nfib_new = None
        if p + 4 <= len(w):
            csw_new = u16(w, p)
            if csw_new and p + 4 <= len(w):
                nfib_new = u16(w, p + 2)
        lw = lambda i: rglw[i] if i < len(rglw) else 0  # noqa: E731
        fib.update({"csw": csw, "fibRgW": rgw, "lidFE": rgw[13] if len(rgw) > 13 else None, "cslw": cslw, "fibRgLw": rglw,
                    "cbMac": lw(0), "cbRgFcLcb": cb, "fcLcb": [x for x in pairs if x["lcb"] or x["fc"]], "nFibNew": nfib_new,
                    "ccp": {"ccpText": lw(3), "ccpFtn": lw(4), "ccpHdd": lw(5), "ccpMcr": lw(6), "ccpAtn": lw(7), "ccpEdn": lw(8),
                            "ccpTxbx": lw(9), "ccpHdrTxbx": lw(10)},
                    "fib_end": p})
        fib["version"] = NFIB_NAMES.get(nfib_new or nfib, f"nFib 0x{(nfib_new or nfib):X}")
        self.fcs = fcs
        return fib

    def word6_codec(self) -> str:
        """Word 6/95 text is 8-bit in the document's codepage: summary codepage when it is a real ANSI one, else the
        charset of the font table (Cyrillic/CE/Greek/... fonts), else cp1252."""
        cp = self.codepage
        if cp in (874, 932, 936, 949, 950, 1250, 1251, 1253, 1254, 1255, 1256, 1257, 1258):
            return py_codec(cp)
        b = self.blob("SttbfFfn")
        cs = {}
        p = 2
        while p < len(b) and len(cs) < 256:
            cb = b[p] + 1
            ffn = b[p:p + cb]
            p += cb
            if len(ffn) > 6 and ffn[4] not in (0, 1, 2, 255):
                cs[ffn[4]] = cs.get(ffn[4], 0) + 1
        by_cs = {204: 1251, 238: 1250, 161: 1253, 162: 1254, 177: 1255, 178: 1256, 186: 1257, 163: 1258, 222: 874, 128: 932, 134: 936,
                 129: 949, 136: 950}
        cands = [by_cs[c] for c, _ in sorted(cs.items(), key=lambda x: -x[1]) if c in by_cs]
        if cands:
            self.rep.warn(f"Word 6/95 codepage guessed from the font table charsets: cp{cands[0]}")
            return py_codec(cands[0])
        return "cp1252"

    def blob(self, name: str) -> bytes:
        fc_, lcb = self.fcs.get(name, (0, 0))
        if not lcb:
            return b""
        b = self.table[fc_:fc_ + lcb]
        if len(b) < lcb:
            self.rep.warn(f"{name}: extends past the table stream ({fc_}+{lcb} > {len(self.table)})")
        return b

    # -- pieces
    def read_pieces(self):
        w = self.w
        pieces = []
        if self.word6:
            fib = self.fib
            clx = b""
            if fib["complex"] and fib.get("lcbClx"):
                clx = w[fib["fcClx"]:fib["fcClx"] + fib["lcbClx"]]
            if clx:
                pieces = self.parse_clx(clx, word6=True)
            if not pieces:
                total = max(0, fib["fcMac"] - fib["fcMin"])
                pieces = [{"cp": 0, "cp_end": total, "fc": fib["fcMin"], "compressed": True, "prm": 0}]
            return pieces
        clx = self.blob("Clx")
        if not clx:
            raise DocError("FIB has no CLX (piece table)")
        pieces = self.parse_clx(clx)
        if not pieces:
            raise DocError("CLX has no PlcPcd")
        return pieces

    def parse_clx(self, clx: bytes, word6=False) -> list:
        p = 0
        self.prcs = []
        while p < len(clx):
            t = clx[p]
            if t == 1:
                if p + 3 > len(clx):
                    break
                cb = i16(clx, p + 1)
                self.prcs.append(clx[p + 3:p + 3 + max(cb, 0)])
                p += 3 + max(cb, 0)
            elif t == 2:
                if p + 5 > len(clx):
                    break
                lcb = u32(clx, p + 1)
                plc = clx[p + 5:p + 5 + lcb]
                n = (len(plc) - 4) // 12
                if n > MAX_PIECES:
                    budget.note(self.rep, "pieces per document", MAX_PIECES, pieces=n)
                    n = MAX_PIECES
                if n <= 0:
                    return []
                cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
                out = []
                for i in range(n):
                    flags, fcv, prm = struct.unpack_from("<HIH", plc, 4 * (n + 1) + 8 * i)
                    if cps[i + 1] < cps[i]:
                        self.rep.warn(f"piece {i}: CP range decreasing ({cps[i]} > {cps[i + 1]}); skipped")
                        continue
                    if word6:
                        out.append({"cp": cps[i], "cp_end": cps[i + 1], "fc": fcv, "compressed": True, "prm": prm, "flags": flags})
                    else:
                        comp = bool(fcv & 0x40000000)
                        fc_ = (fcv & 0x3FFFFFFF) // 2 if comp else fcv & 0x3FFFFFFF
                        out.append({"cp": cps[i], "cp_end": cps[i + 1], "fc": fc_, "compressed": comp, "prm": prm, "flags": flags})
                return out
            else:
                self.rep.warn(f"CLX: unexpected clxt 0x{t:02X} at {p}; rest of the CLX ignored")
                break
        return []

    def piece_text(self) -> str:
        parts = []
        total = 0
        cp_cursor = 0
        codec = self.ansi_codec
        for pc in self.pieces:
            n = pc["cp_end"] - pc["cp"]
            if pc["cp"] != cp_cursor:
                self.rep.warn(f"piece table gap/overlap at CP {cp_cursor}..{pc['cp']}")
                if pc["cp"] > cp_cursor:
                    parts.append("\ufffd" * min(pc["cp"] - cp_cursor, 1 << 20))
            if total + n > MAX_TEXT_CHARS:
                budget.note(self.rep, "text characters per document", MAX_TEXT_CHARS, kept="raw WordDocument stream")
                n = max(0, MAX_TEXT_CHARS - total)
            if pc["compressed"]:
                raw = self.w[pc["fc"]:pc["fc"] + n]
                s = raw.decode(codec, "replace")
                if len(raw) < n:
                    self.rep.warn(f"ANSI piece at fc {pc['fc']} truncated ({len(raw)} of {n} bytes)")
                    s += "\ufffd" * (n - len(raw))
            else:
                raw = self.w[pc["fc"]:pc["fc"] + 2 * n]
                s = raw.decode("utf-16-le", "replace") if len(raw) % 2 == 0 else raw[:-1].decode("utf-16-le", "replace")
                if len(s) != n:
                    s = (s + "\ufffd" * n)[:n] if len(s) < n else s[:n]
                    if len(raw) < 2 * n:
                        self.rep.warn(f"Unicode piece at fc {pc['fc']} truncated ({len(raw)} of {2 * n} bytes)")
            parts.append(s)
            total += n
            cp_cursor = pc["cp_end"]
            if total >= MAX_TEXT_CHARS:
                break
        return "".join(parts)

    def cp_to_fc(self, cp: int):
        i = bisect.bisect_right(self._pc_starts, cp) - 1
        if i < 0:
            return None
        pc = self.pieces[i]
        if not (pc["cp"] <= cp < pc["cp_end"]):
            return None
        return pc["fc"] + (cp - pc["cp"]) * (1 if pc["compressed"] else 2), pc

    # -- FKPs
    def read_bte(self, name, kind):
        plc = self.blob(name)
        if len(plc) < 8:
            return []
        n = (len(plc) - 4) // 8
        pns = struct.unpack_from(f"<{n}I", plc, 4 * (n + 1))
        runs = []
        pages = 0
        for pn in pns:
            pn &= 0x3FFFFF
            pages += 1
            if pages > MAX_FKP_PAGES:
                budget.note(self.rep, f"{kind} FKP pages", MAX_FKP_PAGES)
                break
            page = self.w[pn * 512:pn * 512 + 512]
            if len(page) < 512:
                self.rep.warn(f"{kind} FKP page {pn} outside the WordDocument stream")
                continue
            crun = page[511]
            if 4 * (crun + 1) + (13 if kind == "PAPX" else 1) * crun > 511:
                self.rep.warn(f"{kind} FKP page {pn}: bad crun {crun}")
                continue
            rgfc = struct.unpack_from(f"<{crun + 1}I", page, 0)
            for i in range(crun):
                if kind == "PAPX":
                    bo = page[4 * (crun + 1) + 13 * i]
                    if not bo:
                        runs.append((rgfc[i], rgfc[i + 1], 0, {}))
                        continue
                    o = bo * 2
                    cb = page[o]
                    if cb == 0:
                        cb2 = page[o + 1] if o + 1 < 511 else 0
                        body = page[o + 2:o + 2 + 2 * cb2]
                    else:
                        body = page[o + 1:o + 1 + 2 * cb - 1]
                    if len(body) < 2:
                        runs.append((rgfc[i], rgfc[i + 1], 0, {}))
                        continue
                    runs.append((rgfc[i], rgfc[i + 1], u16(body, 0), para_props(body[2:])))
                else:
                    bo = page[4 * (crun + 1) + i]
                    if not bo:
                        runs.append((rgfc[i], rgfc[i + 1], None, {}))
                        continue
                    o = bo * 2
                    cb = page[o]
                    runs.append((rgfc[i], rgfc[i + 1], None, char_props(page[o + 1:o + 1 + cb])))
        runs.sort(key=lambda r: r[0])
        return runs

    def fkp_at(self, runs, starts, fc_):
        i = bisect.bisect_right(starts, fc_) - 1
        if i >= 0 and runs[i][0] <= fc_ < runs[i][1]:
            return runs[i]
        return None

    # -- styles / lists / fonts
    def read_styles(self):
        b = self.blob("Stshf")
        styles = {}
        if len(b) < 4:
            return styles
        cb_stshi = u16(b, 0)
        stshi = b[2:2 + cb_stshi]
        if len(stshi) < 4:
            return styles
        cstd, cb_base = u16(stshi, 0), u16(stshi, 2)
        p = 2 + cb_stshi
        for istd in range(min(cstd, 4096)):
            if p + 2 > len(b):
                break
            cbstd = u16(b, p)
            std = b[p + 2:p + 2 + cbstd]
            p += 2 + cbstd
            if not cbstd or len(std) < 10:
                continue
            sti = u16(std, 0) & 0xFFF
            w2 = u16(std, 2)
            stk, base = w2 & 0xF, w2 >> 4
            cupx = u16(std, 4) & 0xF
            name = None
            q = cb_base
            if q + 2 <= len(std):
                cch = u16(std, q)
                name = std[q + 2:q + 2 + 2 * cch].decode("utf-16-le", "replace")
                q += 2 + 2 * cch + 2
            st = {"istd": istd, "sti": sti, "name": name, "type": {1: "paragraph", 2: "character", 3: "table", 4: "list"}.get(stk, stk),
                  "base": None if base == 0xFFF else base}
            upx = []
            for _ in range(min(cupx, 3)):
                if q % 2:
                    q += 1
                if q + 2 > len(std):
                    break
                cbu = u16(std, q)
                upx.append(std[q + 2:q + 2 + cbu])
                q += 2 + cbu
            if stk == 1 and upx:
                if len(upx[0]) >= 2:
                    pp = para_props(upx[0][2:])
                    if "outline" in pp:
                        st["outline"] = pp["outline"]
                    if "ilfo" in pp:
                        st["ilfo"] = pp["ilfo"]
                        st["ilvl"] = pp.get("ilvl", 0)
                if len(upx) > 1:
                    st["_chp"] = char_props(upx[1])
            elif stk == 2 and upx:
                st["_chp"] = char_props(upx[0])
            styles[istd] = st
        return styles

    def style_chp(self, istd, depth=0) -> dict:
        """Resolved character toggles of a style (base chain applied)."""
        cache = self.__dict__.setdefault("_chp_cache", {})
        if istd in cache:
            return cache[istd]
        st = self.styles.get(istd)
        base = {}
        if st and st.get("base") is not None and st["base"] != istd and depth < 10:
            base = dict(self.style_chp(st["base"], depth + 1))
        for k, v in ((st or {}).get("_chp") or {}).items():
            if k in TOGGLE_NAMES:
                base[k] = resolve_toggle(v, base.get(k, False))
            else:
                base[k] = v
        cache[istd] = base
        return base

    def style_heading(self, istd, depth=0):
        st = self.styles.get(istd)
        if not st or depth > 10:
            return None
        if 1 <= st["sti"] <= 9:
            return st["sti"]
        if st.get("outline") is not None and st["outline"] < 9:
            return st["outline"] + 1
        if st.get("base") is not None and st["base"] != istd:
            return self.style_heading(st["base"], depth + 1)
        return None

    def read_lists(self):
        lsts, lfos = {}, []
        b = self.blob("PlfLst")
        fc_, lcb = self.fcs.get("PlfLst", (0, 0))
        if len(b) >= 2:
            c = i16(b, 0)
            p = fc_ + lcb  # LVLs follow the PlfLst in the table stream
            t = self.table
            heads = []
            for i in range(max(0, min(c, 4096))):
                q = 2 + 28 * i
                if q + 28 > len(b):
                    break
                lsid = i32(b, q)
                simple = bool(b[q + 26] & 1)
                heads.append((lsid, simple))
            for lsid, simple in heads:
                levels = []
                for _ in range(1 if simple else 9):
                    if p + 28 > len(t):
                        break
                    start_at, nfc = i32(t, p), t[p + 4]
                    cb_chpx, cb_papx = t[p + 24], t[p + 25]
                    q = p + 28 + cb_papx + cb_chpx
                    cch = u16(t, q) if q + 2 <= len(t) else 0
                    xst = t[q + 2:q + 2 + 2 * cch].decode("utf-16-le", "replace")
                    levels.append({"start": start_at, "nfc": nfc, "ordered": nfc not in (23, 255),
                                   "number_text": "".join(ch if ord(ch) > 8 else f"%{ord(ch) + 1}" for ch in xst)})
                    p = q + 2 + 2 * cch
                lsts[lsid] = {"lsid": lsid, "simple": simple, "levels": levels}
        b = self.blob("PlfLfo")
        if len(b) >= 4:
            n = u32(b, 0)
            for i in range(min(n, 65535)):
                q = 4 + 16 * i
                if q + 16 > len(b):
                    break
                lfos.append(i32(b, q))
        return lsts, lfos

    def list_info(self, ilfo, ilvl):
        if not ilfo or ilfo < 0:
            return None
        lsid = self.lfos[ilfo - 1] if ilfo - 1 < len(self.lfos) else None
        lv = None
        if lsid is not None and lsid in self.lsts:
            lvls = self.lsts[lsid]["levels"]
            lv = lvls[min(ilvl, len(lvls) - 1)] if lvls else None
        out = {"level": ilvl, "num_id": ilfo, "ordered": bool(lv and lv["ordered"])}
        if lv:
            out.update({"number_text": lv["number_text"], "lsid": lsid, "nfc": lv["nfc"]})
        return out

    def number_lists(self, blocks, counters=None, depth=0):
        """Compute list labels ("1.", "a)", "2.1") in document order from LVL start/nfc/number text."""
        counters = {} if counters is None else counters
        for b in blocks:
            if b.get("type") == "table" and depth < 8:
                for r in b["rows"]:
                    for c in r["cells"]:
                        self.number_lists(c.get("blocks", []), counters, depth + 1)
                continue
            li = b.get("list") or b.get("heading_list")
            if not li or "lsid" not in li or li["nfc"] in (23, 255):
                continue
            lvls = self.lsts[li["lsid"]]["levels"]
            cur = counters.setdefault(li["lsid"], [None] * 9)
            L = min(li["level"], 8)
            cur[L] = (lvls[min(L, len(lvls) - 1)]["start"] if cur[L] is None else cur[L] + 1)
            for k in range(L + 1, 9):
                cur[k] = None

            def fmt(k):
                lv = lvls[min(k, len(lvls) - 1)]
                n = cur[k] if cur[k] is not None else lv["start"]
                return fmt_number(n, lv["nfc"])
            label = re.sub(r"%([1-9])", lambda m: fmt(int(m.group(1)) - 1), li.get("number_text", ""))
            if label.strip():
                b["label"] = label.strip()

    def read_fonts(self):
        b = self.blob("SttbfFfn")
        out = []
        if len(b) < 4:
            return out
        n = u16(b, 0)
        p = 4
        for _ in range(min(n, 4096)):
            if p >= len(b):
                break
            cch = b[p]
            ffn = b[p + 1:p + 1 + cch]
            p += 1 + cch
            if len(ffn) > 39:
                nm = ffn[39:].decode("utf-16-le", "replace").split("\0")[0]
                out.append({"name": nm, "charset": ffn[3], "weight": u16(ffn, 1)})
        return out

    def read_sttb(self, name):
        b = self.blob(name)
        if len(b) < 6:
            return []
        p = 0
        ext = u16(b, 0) == 0xFFFF
        if ext:
            p = 2
        n, cbx = u16(b, p), u16(b, p + 2)
        p += 4
        out = []
        for _ in range(min(n, 65535)):
            if ext:
                if p + 2 > len(b):
                    break
                cch = u16(b, p)
                out.append(b[p + 2:p + 2 + 2 * cch].decode("utf-16-le", "replace"))
                p += 2 + 2 * cch + cbx
            else:
                if p >= len(b):
                    break
                cch = b[p]
                out.append(b[p + 1:p + 1 + cch].decode(self.ansi_codec, "replace"))
                p += 1 + cch + cbx
        return out

    def plc_cps(self, name, cb_data):
        b = self.blob(name)
        if len(b) < 4:
            return [], b""
        n = (len(b) - 4) // (4 + cb_data)
        cps = list(struct.unpack_from(f"<{n + 1}I", b, 0))
        return cps, b[4 * (n + 1):]

    def try_decrypt(self, tbl: bytes) -> None:
        """RC4 / RC4 CryptoAPI ([MS-DOC] 2.2.6.2): the EncryptionHeader opens the table stream (lKey bytes); the
        WordDocument stream after the 68-byte FibBase, the whole table stream and the Data stream are encrypted with
        512-byte RC4 blocks counted from stream offset 0."""
        from .. import msocrypt
        try:
            ci = msocrypt.parse_encryption_info(tbl, 0)
        except msocrypt.CryptoError as ex:
            self.decryption = {"status": "unsupported", "error": str(ex)}
            return
        info = ci.describe()
        if not ci.unlock(msocrypt.password_list(self.opts)):
            self.decryption = {**info, "status": "password required (supply with --password)"}
            return
        w = ci.decrypt_stream(self.w, 512)
        self.w = self.w[:68] + w[68:]
        lkey = self.fib.get("lKey") or 0
        self.fib = self.read_fib()  # FibRgW/FibRgLw/FibRgFcLcb were ciphertext
        t = ci.decrypt_stream(tbl, 512)
        self.dec["table"] = tbl[:lkey] + t[lkey:]
        d = self.st.get("Data")
        if d:
            self.dec["data"] = ci.decrypt_stream(d, 512)
        pw = ci.password
        self.decryption = {**info, "status": "decrypted", "password": "(empty)" if pw == "" else "VelvetSweatshop" if pw == "VelvetSweatshop" else "(supplied)"}
        if self.st.get("encryption") is not None:
            self.decryption["encrypted_summary_stream"] = "kept raw (CryptoAPI encrypted property sets not decoded)"
        self.rep.warn(f"document was encrypted ({info['method']}); decrypted with {self.decryption['password']} password")

    # -- main
    def run(self) -> dict:
        rep, fib = self.rep, self.fib
        self.dec: dict = {}
        self.decryption = None
        if fib["encrypted"]:
            kind = "XOR obfuscation" if fib["obfuscated"] else "RC4 / CryptoAPI"
            tbl = self.st.get(fib["table_stream"], "table stream (encrypted)")
            if tbl and not fib["obfuscated"] and len(tbl) >= 4:
                vmaj, vmin = u16(tbl, 0), u16(tbl, 2)
                kind = {1: "RC4", 2: "RC4 CryptoAPI", 3: "RC4 CryptoAPI", 4: "RC4 CryptoAPI"}.get(vmaj, f"v{vmaj}.{vmin}") + f" (EncryptionHeader {vmaj}.{vmin})"
                self.try_decrypt(tbl)
            if not self.dec:
                rep.warn(f"document is encrypted ({kind}); text not decoded, streams kept raw"
                         + (f" ({self.decryption['status']})" if self.decryption else ""))
                return {"fib": fib, "encrypted": True, "encryption": self.decryption or kind}
            fib = self.fib
        self.codepage = codepage_of(self.props)
        self.ansi_codec = "cp1252"
        if self.word6:
            self.table = self.w  # Word 6/95 keeps its tables in the WordDocument stream
            self.ansi_codec = self.word6_codec()
            rep.warn(f"{fib['version']} (pre-Word 97) file: text decoded best effort from fcMin..fcMac / its piece table "
                     f"({self.ansi_codec}); no paragraph/character properties")
        else:
            t = self.dec.get("table") or self.st.get(fib["table_stream"], "table stream (CLX, STSH, PLCs)")
            if t is None:
                raise DocError(f"FIB names {fib['table_stream']} but the stream is missing")
            self.table = t
        self.pieces = self.read_pieces()
        self.pieces.sort(key=lambda p: p["cp"])
        self._pc_starts = [p["cp"] for p in self.pieces]
        text = self.piece_text()
        self.text = text
        ccp = fib["ccp"]
        bounds, pos = {}, 0
        for k, n in zip(STORY_ORDER, ["ccpText", "ccpFtn", "ccpHdd", "ccpMcr", "ccpAtn", "ccpEdn", "ccpTxbx", "ccpHdrTxbx"]):
            n = max(0, ccp.get(n, 0) or 0)
            bounds[k] = (pos, pos + n)
            pos += n
        if pos and len(text) < pos:
            rep.warn(f"piece table covers {len(text)} CPs but the FIB story lengths add up to {pos}")
        if not ccp.get("ccpText") and text:
            bounds["main"] = (0, len(text))
        self.bounds = bounds
        if self.word6:
            self.styles, self.lsts, self.lfos, self.papx, self.chpx = {}, {}, [], [], []
        else:
            self.styles = self.read_styles()
            self.lsts, self.lfos = self.read_lists()
            self.papx = self.read_bte("PlcfBtePapx", "PAPX")
            self.chpx = self.read_bte("PlcfBteChpx", "CHPX")
            st_ = self.dec.get("data") or self.st.get("Data", "Data stream (pictures, form data)")
            self.data_stream = st_ or b""
        self.papx_starts = [r[0] for r in self.papx]
        self.chpx_starts = [r[0] for r in self.chpx]
        self.fields: list = []
        self.images: list = []
        # notes / comments references in the main story
        self.fn_ref, self.en_ref, self.atn_ref = ({}, []), ({}, []), {}
        self.fn_ref = self.note_refs("PlcffndRef", "PlcffndTxt", "footnotes")
        self.en_ref = self.note_refs("PlcfendRef", "PlcfendTxt", "endnotes")
        self.comments, self.atn_ref = self.read_comments()
        blocks = self.story_blocks("main")
        if self.lsts:
            self.number_lists(blocks)
        model = {"fib": fib, "encryption": self.decryption, "pieces": [{k: v for k, v in p.items()} for p in self.pieces[:2000]],
                 "piece_count": len(self.pieces), "stories": {k: {"cp": list(v), "chars": v[1] - v[0]} for k, v in bounds.items() if v[1] > v[0]},
                 "blocks": blocks}
        if len(self.pieces) > 2000:
            model["pieces_note"] = "first 2000 pieces listed"
        model["footnotes"] = {str(i + 1): n for i, n in enumerate(self.fn_ref[1])}
        model["endnotes"] = {str(i + 1): n for i, n in enumerate(self.en_ref[1])}
        model["comments"] = self.comments
        model["headers_footers"] = self.headers_footers()
        model["textboxes"] = self.textboxes("textboxes", "PlcftxbxTxt")
        model["header_textboxes"] = self.textboxes("header_textboxes", "PlcfHdrtxbxTxt")
        model["fields"] = self.fields
        model["styles"] = [{k: v for k, v in st_.items() if not k.startswith("_")} for st_ in self.styles.values()]
        if not self.word6:
            model["fonts"] = self.read_fonts()
            model["lists"] = list(self.lsts.values())
            bk = self.read_sttb("SttbfBkmk")
            if bk:
                cps, _ = self.plc_cps("PlcfBkf", 4)
                cpl, _ = self.plc_cps("PlcfBkl", 0)
                model["bookmarks"] = [{"name": n, "cp_start": cps[i] if i < len(cps) - 1 else None,
                                       "cp_end": cpl[i] if i < len(cpl) - 1 else None} for i, n in enumerate(bk)]
            model["saved_by"] = self.read_sttb("SttbSavedBy")
            model["associated_strings"] = [s for s in self.read_sttb("SttbfAssoc") if s]
        model["images"] = self.images
        model["text_chars"] = len(text)
        return model

    def note_refs(self, ref_name, txt_name, story):
        if self.word6:
            return {}, []
        refs, frd = self.plc_cps(ref_name, 2)
        txt, _ = self.plc_cps(txt_name, 0)
        s0, s1 = self.bounds[story]
        notes, by_cp = [], {}
        for i in range(max(0, len(refs) - 1)):
            auto = i16(frd, 2 * i) if 2 * i + 2 <= len(frd) else 1
            by_cp[refs[i]] = (i + 1, auto)
            a = s0 + txt[i] if i < len(txt) else None
            b = s0 + txt[i + 1] if i + 1 < len(txt) else None
            if a is None or b is None or b < a or b > s1:
                notes.append({"text": "", "cp_ref": refs[i], "error": "note text range invalid"})
                continue
            blocks = self.blocks_for(a, b, nested=True)
            notes.append({"text": "\n".join(bl.get("text", "") for bl in blocks).strip(), "cp_ref": refs[i], "auto_numbered": bool(auto),
                          "blocks": blocks})
        return by_cp, notes

    def read_comments(self):
        if self.word6:
            return [], {}
        refs, atrd = self.plc_cps("PlcfandRef", 30)
        txt, _ = self.plc_cps("PlcfandTxt", 0)
        owners = []
        b = self.blob("GrpXstAtnOwners")
        p = 0
        while p + 2 <= len(b) and len(owners) < 65535:
            cch = u16(b, p)
            owners.append(b[p + 2:p + 2 + 2 * cch].decode("utf-16-le", "replace"))
            p += 2 + 2 * cch
        s0, s1 = self.bounds["comments"]
        out, by_cp = [], {}
        for i in range(max(0, len(refs) - 1)):
            q = 30 * i
            initials = author = None
            if q + 30 <= len(atrd):
                cch = min(u16(atrd, q), 9)
                initials = atrd[q + 2:q + 2 + 2 * cch].decode("utf-16-le", "replace")
                ib = i16(atrd, q + 20)
                author = owners[ib] if 0 <= ib < len(owners) else None
            a = s0 + txt[i] if i < len(txt) else None
            bb = s0 + txt[i + 1] if i + 1 < len(txt) else None
            text = ""
            if a is not None and bb is not None and a <= bb <= s1:
                text = "\n".join(x.get("text", "") for x in self.blocks_for(a, bb, nested=True)).strip()
            out.append({"id": str(i + 1), "author": author, "initials": initials, "cp_ref": refs[i], "text": text})
            by_cp[refs[i]] = str(i + 1)
        return out, by_cp

    def headers_footers(self):
        if self.word6:
            return []
        cps, _ = self.plc_cps("PlcfHdd", 0)
        s0, s1 = self.bounds["headers"]
        out = []
        for i in range(max(0, len(cps) - 2 if len(cps) > 1 else 0)):
            a, b = s0 + cps[i], s0 + cps[i + 1]
            if b <= a or b > s1:
                continue
            if i < 6:
                kind, name = "separator", HDD_SEP[i]
            else:
                j = i - 6
                name = f"section {j // 6 + 1} {HDD_KIND[j % 6]}"
                kind = "header" if "header" in HDD_KIND[j % 6] else "footer"
            blocks = self.blocks_for(a, b, nested=True)
            out.append({"kind": kind, "part": name, "story": i, "cp": [a, b],
                        "text": "\n".join(x.get("text", "") for x in blocks).strip()})
        return out

    def textboxes(self, story, plc):
        s0, s1 = self.bounds[story]
        if s1 <= s0:
            return []
        cps, _ = self.plc_cps(plc, 22) if not self.word6 else ([], b"")
        out = []
        rngs = [(s0 + cps[i], s0 + cps[i + 1]) for i in range(len(cps) - 1)] if len(cps) > 1 else [(s0, s1)]
        for a, b in rngs:
            if not (s0 <= a < b <= s1):
                continue
            t = "\n".join(x.get("text", "") for x in self.blocks_for(a, b, nested=True)).strip()
            if t:
                out.append({"cp": [a, b], "text": t})
        return out

    def story_blocks(self, story):
        a, b = self.bounds[story]
        b = min(b, len(self.text))
        return self.blocks_for(a, b)

    # paragraphs -> blocks
    def para_ranges(self, a, b):
        text = self.text
        out, s = [], a
        i = a
        while i < b:
            j1 = text.find("\r", i, b)
            j2 = text.find("\x07", i, b)
            cands = [j for j in (j1, j2) if j >= 0]
            if not cands:
                break
            j = min(cands)
            out.append((s, j + 1))
            s = i = j + 1
            if len(out) >= MAX_PARAGRAPHS:
                budget.note(self.rep, "paragraphs per document", MAX_PARAGRAPHS, kept="raw WordDocument stream")
                return out
        if s < b:
            out.append((s, b))
        return out

    def pprops(self, cp_end_mark):
        r = self.cp_to_fc(cp_end_mark)
        if r is None or not self.papx:
            return 0, {}
        hit = self.fkp_at(self.papx, self.papx_starts, r[0])
        if hit is None:
            return 0, {}
        return hit[2], hit[3]

    def char_segments(self, a, b):
        """[(cp_start, cp_end, props)] covering a..b."""
        out = []
        cp = a
        while cp < b:
            r = self.cp_to_fc(cp)
            if r is None:
                out.append((cp, b, {}))
                break
            fc_, pc = r
            step = 1 if pc["compressed"] else 2
            pend = min(b, pc["cp_end"])
            if not self.chpx:
                out.append((cp, pend, {}))
                cp = pend
                continue
            hit = self.fkp_at(self.chpx, self.chpx_starts, fc_)
            if hit is None:
                # next run start inside this piece
                k = bisect.bisect_right(self.chpx_starts, fc_)
                nxt = self.chpx_starts[k] if k < len(self.chpx_starts) else None
                e = pend if nxt is None else min(pend, cp + max(1, -(-(nxt - fc_) // step)))
                out.append((cp, e, {}))
                cp = e
                continue
            e = min(pend, cp + max(1, -(-(hit[1] - fc_) // step)))
            out.append((cp, e, hit[3]))
            cp = e
        return out

    def blocks_for(self, a, b, nested=False):
        blocks, table_rows, row, cell = [], None, [], []
        for (pa, pb) in self.para_ranges(a, b):
            istd, pp = self.pprops(pb - 1)
            para = self.paragraph(pa, pb, istd, pp)
            end = self.text[pb - 1] if pb > pa else ""
            in_tbl = pp.get("in_table") or (not self.papx and end == CELL)
            if in_tbl and not nested:
                if table_rows is None:
                    table_rows = []
                if pp.get("ttp") or (pp.get("itap", 1) > 1 and pp.get("inner_ttp")):
                    if pp.get("itap", 1) > 1:
                        continue  # inner row end: nested table flattened into the outer cell
                    if cell:
                        row.append({"blocks": cell})
                        cell = []
                    table_rows.append({"cells": row})
                    row = []
                    continue
                if para.get("text") or para.get("runs"):
                    cell.append(para)
                if end == CELL and not (pp.get("itap", 1) > 1 and pp.get("inner_cell")):
                    row.append({"blocks": cell, "text": "\n".join(p.get("text", "") for p in cell)})
                    cell = []
                elif end == CELL and pp.get("itap", 1) > 1:
                    pass  # inner cell end stays inside the outer cell
                continue
            if table_rows is not None:
                if cell:
                    row.append({"blocks": cell, "text": "\n".join(p.get("text", "") for p in cell)})
                    cell = []
                if row:
                    table_rows.append({"cells": row})
                    row = []
                if table_rows:
                    blocks.append({"type": "table", "rows": table_rows})
                table_rows = None
            if not nested and end == CELL and not self.papx:
                pass
            blocks.append(para)
        if table_rows is not None:
            if cell:
                row.append({"blocks": cell, "text": "\n".join(p.get("text", "") for p in cell)})
            if row:
                table_rows.append({"cells": row})
            if table_rows:
                blocks.append({"type": "table", "rows": table_rows})
        for bl in blocks:
            if bl.get("type") == "table":
                for r in bl["rows"]:
                    for c in r["cells"]:
                        c.setdefault("text", "\n".join(p.get("text", "") for p in c.get("blocks", [])))
        return blocks

    def paragraph(self, pa, pb, istd, pp):
        text = self.text
        runs = []
        fld = self._fld_stack if hasattr(self, "_fld_stack") else []
        self._fld_stack = fld
        pchp = self.style_chp(istd) if self.styles else {}
        for (sa, sb, raw_props) in self.char_segments(pa, pb):
            buf = []
            sty = dict(pchp)
            if "_cstyle" in raw_props:
                for k, v in self.style_chp(raw_props["_cstyle"]).items():
                    sty[k] = v
            props = {"hidden": True} if sty.get("hidden") else {}  # style-level formatting is not repeated on runs, hidden text is
            for k, v in raw_props.items():
                props[k] = resolve_toggle(v, sty.get(k, False)) if k in TOGGLE_NAMES else v
            base = {k: v for k, v in props.items() if not k.startswith("_") and v}
            if props.get("_ins"):
                base["change"] = "ins"
            if props.get("_del"):
                base["change"] = "del"

            def flush():
                if buf:
                    r = dict(base, text="".join(buf))
                    if fld and fld[-1].get("link") and all(f["phase"] == "result" for f in fld):
                        r["link"] = fld[-1]["link"]
                    runs.append(r)
                    buf.clear()
            for k in range(sa, min(sb, len(text))):
                ch = text[k]
                o = ord(ch)
                if ch == FLD_BEGIN:
                    flush()
                    if len(fld) < 64:
                        fld.append({"phase": "instr", "instr": [], "result": [], "cp": k})
                    continue
                if ch == FLD_SEP and fld:
                    flush()
                    f = fld[-1]
                    f["phase"] = "result"
                    ins = "".join(c for c in "".join(f["instr"]) if c >= " " or c == "\t").strip()
                    if ins.upper().startswith("HYPERLINK"):
                        import shlex
                        try:
                            parts = shlex.split(ins, posix=True)
                        except ValueError:
                            parts = ins.split()
                        url = next((x for x in parts[1:] if not x.startswith("\\")), None)
                        sub = None
                        if "\\l" in parts:
                            i_ = parts.index("\\l")
                            sub = parts[i_ + 1] if i_ + 1 < len(parts) else None
                        f["link"] = (url or "") + (f"#{sub}" if sub else "") if (url or sub) else None
                    continue
                if ch == FLD_END and fld:
                    flush()
                    f = fld.pop()
                    ins = "".join(c for c in "".join(f["instr"]) if c >= " " or c == "\t").strip()
                    if len(self.fields) < MAX_FIELDS:
                        rec = {"instruction": ins, "type": (ins.split() or [""])[0].upper(), "result": "".join(f["result"]), "cp": f["cp"]}
                        if f.get("link"):
                            rec["link"] = f["link"]
                        self.fields.append(rec)
                    if fld and fld[-1]["phase"] == "instr":
                        fld[-1]["instr"].append(f"{{{ins}}}")
                    continue
                if fld and fld[-1]["phase"] == "instr":
                    fld[-1]["instr"].append(ch)
                    continue
                if fld:
                    for f in fld:
                        if f["phase"] == "result":
                            f["result"].append(ch)
                if ch in "\r\x07":
                    continue
                if o == 0x02 and k in self.fn_ref[0]:
                    flush()
                    runs.append({"note": "footnote", "note_id": str(self.fn_ref[0][k][0])})
                    continue
                if o == 0x02 and k in self.en_ref[0]:
                    flush()
                    runs.append({"note": "endnote", "note_id": str(self.en_ref[0][k][0])})
                    continue
                if o == 0x05 and k in self.atn_ref:
                    flush()
                    runs.append({"comment_ref": self.atn_ref[k]})
                    continue
                if o in (0x01, 0x08) and (props.get("_spec") or o == 0x08):
                    flush()
                    im = {"kind": "inline picture" if o == 1 else "drawn object", "cp": k}
                    if "_pic" in props:
                        im["data_offset"] = props["_pic"]
                    if props.get("_ole2"):
                        im["ole_object"] = True
                    self.images.append(im)
                    runs.append({"object": len(self.images) - 1})
                    continue
                if ch == LINE or o == 0x0E:
                    buf.append("\n")
                    continue
                if ch == PAGE:
                    buf.append("\n")
                    continue
                if o == 0x1E:
                    buf.append("-")
                    continue
                if o == 0x1F:
                    continue
                if o < 0x20 and ch != "\t":
                    continue  # other special characters (auto numbers, separators, annotation refs without a PLC entry)
                buf.append(ch)
            flush()
        runs = merge(runs)
        para = {"type": "paragraph", "text": "".join(r.get("text", "") for r in runs if not r.get("hidden") and r.get("change") != "del"),
                "cp": [pa, pb]}
        para["runs"] = runs
        st = self.styles.get(istd)
        if st and st.get("name"):
            para["style"] = st["name"]
        h = None
        if "outline" in pp and pp["outline"] < 9:
            h = pp["outline"] + 1
        if h is None:
            h = self.style_heading(istd)
        if h:
            para["heading"] = h
        ilfo = pp.get("ilfo", st.get("ilfo") if st else None)
        li = self.list_info(ilfo, pp.get("ilvl", st.get("ilvl", 0) if st else 0)) if self.lfos or ilfo else None
        if li:
            para["list" if not h else "heading_list"] = li
        if pp.get("align") not in (None, "left"):
            para["align"] = pp["align"]
        return para


def _roman(n):
    out = ""
    for v, r in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"),
                 (5, "v"), (4, "iv"), (1, "i")):
        while n >= v:
            out += r
            n -= v
    return out


def _letters(n):
    if n <= 0:
        return str(n)
    return chr(96 + (n - 1) % 26 + 1) * ((n - 1) // 26 + 1)


def fmt_number(n: int, nfc: int) -> str:
    if n is None:
        return ""
    if nfc == 1:
        return _roman(n).upper() if 0 < n < 5000 else str(n)
    if nfc == 2:
        return _roman(n) if 0 < n < 5000 else str(n)
    if nfc == 3:
        return _letters(n).upper()
    if nfc == 4:
        return _letters(n)
    if nfc == 22:
        return f"{n:02d}"
    return str(n)


def merge(runs):
    out = []
    for r in runs:
        if out and "text" in r and "text" in out[-1] and {k: v for k, v in r.items() if k != "text"} == {k: v for k, v in out[-1].items() if k != "text"}:
            out[-1] = dict(out[-1], text=out[-1]["text"] + r["text"])
        else:
            out.append(r)
    return out


# ------------------------------------------------------------------ markdown

def md_runs(runs) -> list:
    """Runs for office.md_inline: hidden / deleted runs dropped, objects as placeholders."""
    out = []
    for r in runs:
        if r.get("hidden"):
            continue
        if "object" in r:
            out.append({"text": "[picture]"})
            continue
        out.append(r)
    return out


def doc_markdown(d: dict) -> str:
    from .office import docx_markdown

    def fix(blocks, depth=0):
        res = []
        for b in blocks:
            b = dict(b)
            if b.get("type") == "table" and depth < 8:
                b["rows"] = [{"cells": [dict(c, blocks=fix(c.get("blocks", []), depth + 1)) for c in r["cells"]]} for r in b["rows"]]
            elif "runs" in b:
                b["runs"] = md_runs(b["runs"])
            if b.get("label") and "runs" in b:
                b["runs"] = [{"text": b["label"] + " "}] + b["runs"]
                if b.get("list"):
                    b["list"] = dict(b["list"], ordered=False)
            res.append(b)
        return res
    m = {"blocks": fix(d.get("blocks", [])), "images": [],
         "headers_footers": [h for h in d.get("headers_footers", []) if h["kind"] != "separator"],
         "footnotes": {f"{k}": v for k, v in d.get("footnotes", {}).items()}, "endnotes": d.get("endnotes", {}),
         "comments": [{"id": c["id"], "author": c.get("author"), "date": None, "text": c.get("text", "")} for c in d.get("comments", [])]}
    md = docx_markdown(m)
    for tb in d.get("textboxes", []):
        md += "\n> text box: " + esc(tb["text"]).replace("\n", " / ") + "\n"
    return md


# ------------------------------------------------------------------ converter

@register
class DocConverter:
    id = "doc"
    name = "Word 97-2003 document (.doc)"
    extensions = (".doc", ".dot", ".wiz")
    description = ("Legacy binary Word (MS-DOC) on the own CFB reader: FIB, piece table text (ANSI + Unicode pieces), paragraphs with "
                   "styles/headings/lists/tables, character runs, fields + hyperlinks, footnotes/endnotes/comments, headers/footers, "
                   "text boxes, pictures as children, fonts, bookmarks, summary properties; every stream kept raw.")

    def sniff(self, head, path):
        if has_stream(head, "WordDocument"):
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
            return generic_fallback(data, path, opts, f"damaged compound file, Word structure unavailable: {ex}")
        if "encryptioninfo" in st.root and "encryptedpackage" in st.root:  # password-protected OOXML (stub stream only)
            from .office_crypto import convert_encrypted
            return convert_encrypted(data, path, opts, st.cf)
        if "worddocument" not in st.root:
            return cfb_fallback(data, path, opts, "no WordDocument stream; shown as a generic compound file")
        return self.convert_streams(st, path, opts, rep)

    def convert_streams(self, st, path, opts, rep) -> Report:
        props = st.properties()
        doc = None
        try:
            doc = Doc(st, rep, path, opts)
            doc.props = props
            model = doc.run()
        except (DocError, struct.error, IndexError) as ex:
            rep.errors.append({"converter": self.id, "error": f"{type(ex).__name__}: {ex}"})
            rep.warn(f"Word structure not decoded ({ex}); streams kept raw")
            model = {"fib": getattr(doc, "fib", None), "error": str(ex)}
        pics = []
        if model.get("blocks") is not None:
            blips = []
            ds = getattr(doc, "data_stream", b"")
            if ds:
                blips += [(dict(i, stream="Data"), b) for i, b in scan_blips(ds, rep, "Data stream")]
            dgg_fc, dgg_lcb = doc.fcs.get("DggInfo", (0, 0)) if not doc.word6 else (0, 0)
            if dgg_lcb:
                # BStore BLIPs stored in the WordDocument (delay) stream are referenced by FBSE foDelay offsets
                dgg = doc.table[dgg_fc:dgg_fc + dgg_lcb]
                model["drawing_records"] = walk_dgg(dgg)
                seen = set()
                for off in bse_delay_offsets(dgg):
                    if off in seen:
                        continue
                    seen.add(off)
                    r = blip_payload(doc.w, off)
                    if r:
                        blips.append((dict(r[0], stream="WordDocument"), r[1]))
            pics = add_picture_children(blips, rep, path, opts, "pictures")
            model["pictures"] = pics
        pool = [x for x in st.storages() if x[0].lower() == "objectpool"]
        emb = []
        if pool:
            emb = embedded_storages(st, rep, path, opts, st.sub(pool[0][1], rep).storages())
            model["embedded_objects"] = emb
        rep.data = {"properties": props, "document": model, "streams": st.listing()}
        fp = flat_props(props)
        blocks = model.get("blocks") or []
        from .office import iter_paras
        paras = list(iter_paras(blocks))
        fib = model.get("fib") or {}
        rep.summary = {k: v for k, v in {
            "kind": "doc", "version": fib.get("version"), "title": fp.get("title"), "author": fp.get("author"),
            "last_author": fp.get("last_author"), "created": fp.get("created"), "last_saved": fp.get("last_saved"),
            "application": fp.get("application"), "encrypted": (fib.get("encrypted") and not (model.get("encryption") or {}).get("status") == "decrypted") or None,
            "decrypted": (model.get("encryption") or {}).get("method") if (model.get("encryption") or {}).get("status") == "decrypted" else None,
            "paragraphs": len(paras) if model.get("blocks") is not None else None,
            "headings": sum(1 for p in paras if p.get("heading")) or None,
            "tables": sum(1 for b in blocks if b.get("type") == "table") or None,
            "words": sum(len(p.get("text", "").split()) for p in paras) if paras else None,
            "footnotes": len(model.get("footnotes", {})) or None, "endnotes": len(model.get("endnotes", {})) or None,
            "comments": len(model.get("comments", [])) or None, "fields": len(model.get("fields", [])) or None,
            "pictures": len(pics) or None, "embedded_objects": len(emb) or None,
            "headers_footers": sum(1 for h in model.get("headers_footers", []) if h["kind"] != "separator" and h["text"]) or None,
        }.items() if v is not None}
        if model.get("blocks") is not None:
            md = doc_markdown(model)
            if len(md) > MAX_MD_CHARS:
                budget.note(rep, "markdown characters per document", MAX_MD_CHARS, kept="full model in JSON")
                md = md[:MAX_MD_CHARS] + "\n\n_(markdown truncated by budget; the JSON has everything)_\n"
            rep.markdown_sections.append(("Document", md))
        if fp:
            rep.markdown_sections.append(("Properties", table([{"property": k, "value": v} for k, v in fp.items()], opts)))
        if pics:
            rep.markdown_sections.append(("Pictures", table([{k: p.get(k) for k in ("stream", "offset", "type", "bytes", "detected", "child")}
                                                            for p in pics], opts)))
        if emb:
            rep.markdown_sections.append(("Embedded objects", table([{k: e.get(k) for k in ("storage", "prog_id", "detected", "child")} for e in emb], opts)))
        rep.markdown_sections.append(("Streams", table([{k: s.get(k) for k in ("path", "size", "decoded", "role")} for s in rep.data["streams"]], opts)))
        rep._md_skip_full = True
        return rep


def walk_dgg(dgg: bytes):
    from .legacy_common import walk_art
    # OfficeArtContent: DggContainer, then per-document drawings (Dg containers, prefixed by a 1-byte dgglbl)
    out, o = [], 0
    recs = walk_art(dgg, 0, len(dgg))
    out += recs
    o = sum(8 + r["length"] for r in recs)
    while o < len(dgg) and len(out) < 1000:
        more = walk_art(dgg, o + 1, len(dgg))
        if not more:
            break
        out += [dict(r, dgglbl=dgg[o]) for r in more]
        o = more[-1]["offset"] + 8 + more[-1]["length"]
    return out


def bse_delay_offsets(dgg: bytes):
    """foDelay offsets of FBSE records without an embedded BLIP (picture data lives in the WordDocument stream)."""
    from .legacy_common import art_header
    o = 0
    h = art_header(dgg, 0)
    if not h or h[2] != 0xF000:
        return
    end = min(len(dgg), 8 + h[3])
    o = 8
    while o + 8 <= end:
        ver, inst, t, ln = art_header(dgg, o)
        if t == 0xF001:
            q, qe = o + 8, min(end, o + 8 + ln)
            while q + 8 <= qe:
                v2, i2, t2, l2 = art_header(dgg, q)
                if t2 == 0xF007 and l2 >= 36 and q + 8 + 36 <= len(dgg):
                    size, cref, fodelay = struct.unpack_from("<III", dgg, q + 8 + 20)
                    cbname = dgg[q + 8 + 33]
                    if l2 <= 36 + cbname and cref and size:
                        yield fodelay
                q += 8 + l2
        o += 8 + ln
