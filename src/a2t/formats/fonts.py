"""Fonts: TrueType / OpenType (TTF, OTF/CFF, TTC collections), WOFF and WOFF2.

Table directory (tag, checksum + verification, offset, length), head, hhea, maxp (glyph count), name table
(every record decoded: platform/encoding/language, name ID meaning, string), OS/2 (weight/width class,
vendor, fsType embedding, Unicode/codepage ranges, metrics), post (italic angle, glyph names for v2),
cmap (subtables, format, coverage: mapped code points, ranges, Unicode blocks summary), kern (format 0 pairs)
and GPOS presence for kerning, CFF name. WOFF tables are zlib-inflated and decoded the same way; WOFF2
tables are Brotli-decoded by the pure-Python ``a2t.brotli`` (the ``brotli`` module is used when installed) and
decoded the same way; the transformed glyf/loca and hmtx tables are reversed to the original tables
(``fonts_glyf``); undecodable streams stay raw. glyf/loca/hmtx give per-glyph metrics, contours/points, bbox,
composite components and outlines (lossless point lists + SVG paths).
"""
from __future__ import annotations

import struct
import zlib

from .. import budget
from ..core import Blob, Report
from ..markdown import esc, table
from ..registry import register
from . import fonts_cff as CFF
from . import fonts_glyf as GL
from . import fonts_t1 as T1

MAX_TABLES = 512
MAX_NAME_RECORDS = 5000
MAX_CMAP_CODES = 1_200_000
MAX_KERN_PAIRS = 50000
MAX_KERN_LISTED = 500
MAX_TTC_FONTS = 64

NAME_IDS = {0: "copyright", 1: "family", 2: "subfamily", 3: "unique id", 4: "full name", 5: "version", 6: "postscript name",
            7: "trademark", 8: "manufacturer", 9: "designer", 10: "description", 11: "vendor url", 12: "designer url",
            13: "license", 14: "license url", 16: "typographic family", 17: "typographic subfamily", 18: "compatible full",
            19: "sample text", 20: "postscript cid", 21: "wws family", 22: "wws subfamily", 25: "variations ps prefix"}
PLATFORMS = {0: "Unicode", 1: "Macintosh", 2: "ISO", 3: "Windows", 4: "Custom"}
WEIGHTS = {100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular", 500: "Medium", 600: "SemiBold", 700: "Bold",
           800: "ExtraBold", 900: "Black"}
BLOCKS = [(0x0000, 0x007F, "Basic Latin"), (0x0080, 0x00FF, "Latin-1 Supplement"), (0x0100, 0x024F, "Latin Extended-A/B"),
          (0x0370, 0x03FF, "Greek"), (0x0400, 0x04FF, "Cyrillic"), (0x0590, 0x05FF, "Hebrew"), (0x0600, 0x06FF, "Arabic"),
          (0x0900, 0x097F, "Devanagari"), (0x0E00, 0x0E7F, "Thai"), (0x1E00, 0x1EFF, "Latin Extended Additional"),
          (0x2000, 0x206F, "General Punctuation"), (0x20A0, 0x20CF, "Currency"), (0x2100, 0x214F, "Letterlike"),
          (0x2190, 0x21FF, "Arrows"), (0x2200, 0x22FF, "Math Operators"), (0x2500, 0x257F, "Box Drawing"),
          (0x25A0, 0x25FF, "Geometric Shapes"), (0x2600, 0x26FF, "Misc Symbols"), (0x3040, 0x30FF, "Hiragana/Katakana"),
          (0x4E00, 0x9FFF, "CJK Unified Ideographs"), (0xAC00, 0xD7AF, "Hangul"), (0xE000, 0xF8FF, "Private Use"),
          (0x1F300, 0x1FAFF, "Emoji & pictographs")]
WOFF2_TAGS = ["cmap", "head", "hhea", "hmtx", "maxp", "name", "OS/2", "post", "cvt ", "fpgm", "glyf", "loca", "prep", "CFF ",
              "VORG", "EBDT", "EBLC", "gasp", "hdmx", "kern", "LTSH", "PCLT", "VDMX", "vhea", "vmtx", "BASE", "GDEF", "GPOS",
              "GSUB", "EBSC", "JSTF", "MATH", "CBDT", "CBLC", "COLR", "CPAL", "SVG ", "sbix", "acnt", "avar", "bdat", "bloc",
              "bsln", "cvar", "fdsc", "feat", "fmtx", "fvar", "gvar", "hsty", "just", "lcar", "mort", "morx", "opbd", "prop",
              "trak", "Zapf", "Silf", "Glat", "Gloc", "Feat", "Sill"]

# standard Macintosh glyph order (post format 1 / format 2 indices < 258)
MAC_GLYPH_NAMES = (
    ".notdef .null nonmarkingreturn space exclam quotedbl numbersign dollar percent ampersand quotesingle parenleft "
    "parenright asterisk plus comma hyphen period slash zero one two three four five six seven eight nine colon "
    "semicolon less equal greater question at A B C D E F G H I J K L M N O P Q R S T U V W X Y Z bracketleft "
    "backslash bracketright asciicircum underscore grave a b c d e f g h i j k l m n o p q r s t u v w x y z "
    "braceleft bar braceright asciitilde Adieresis Aring Ccedilla Eacute Ntilde Odieresis Udieresis aacute agrave "
    "acircumflex adieresis atilde aring ccedilla eacute egrave ecircumflex edieresis iacute igrave icircumflex "
    "idieresis ntilde oacute ograve ocircumflex odieresis otilde uacute ugrave ucircumflex udieresis dagger degree "
    "cent sterling section bullet paragraph germandbls registered copyright trademark acute dieresis notequal AE "
    "Oslash infinity plusminus lessequal greaterequal yen mu partialdiff summation product pi integral ordfeminine "
    "ordmasculine Omega ae oslash questiondown exclamdown logicalnot radical florin approxequal Delta guillemotleft "
    "guillemotright ellipsis nonbreakingspace Agrave Atilde Otilde OE oe endash emdash quotedblleft quotedblright "
    "quoteleft quoteright divide lozenge ydieresis Ydieresis fraction currency guilsinglleft guilsinglright fi fl "
    "daggerdbl periodcentered quotesinglbase quotedblbase perthousand Acircumflex Ecircumflex Aacute Edieresis Egrave "
    "Iacute Icircumflex Idieresis Igrave Oacute Ocircumflex apple Ograve Uacute Ucircumflex Ugrave dotlessi "
    "circumflex tilde macron breve dotaccent ring cedilla hungarumlaut ogonek caron Lslash lslash Scaron scaron "
    "Zcaron zcaron brokenbar Eth eth Yacute yacute Thorn thorn minus multiply onesuperior twosuperior threesuperior "
    "onehalf onequarter threequarters franc Gbreve gbreve Idotaccent Scedilla scedilla Cacute cacute Ccaron ccaron "
    "dcroat").split()


def _u(b, fmt, off):
    return struct.unpack_from(">" + fmt, b, off)


def checksum(b):
    b = b + b"\0" * (-len(b) % 4)
    return sum(struct.unpack(">%dI" % (len(b) // 4), b)) & 0xFFFFFFFF


def _tag(t):
    return t.decode("latin-1")


def dec_name(b, rep):
    fmt, count, so = _u(b, "HHH", 0)
    out = []
    for i in range(min(count, MAX_NAME_RECORDS)):
        p = 6 + i * 12
        if p + 12 > len(b):
            rep.warn("name table truncated")
            break
        pid, eid, lid, nid, ln, off = _u(b, "6H", p)
        raw = b[so + off:so + off + ln]
        if pid in (0, 3) or (pid == 2 and eid == 1):
            s = raw.decode("utf-16-be", "replace")
        else:
            s = raw.decode("mac_roman", "replace")
        out.append({"platform": PLATFORMS.get(pid, pid), "encoding": eid, "language": lid, "name_id": nid,
                    "meaning": NAME_IDS.get(nid, "font-specific" if nid >= 256 else ""), "string": s})
    return {"format": fmt, "records": out}


def dec_os2(b):
    ver, avg, wc, wd, fst = _u(b, "HhHHH", 0)
    d = {"version": ver, "xAvgCharWidth": avg, "usWeightClass": wc, "weight": WEIGHTS.get(wc, ""), "usWidthClass": wd,
         "fsType": fst, "embedding": "installable" if fst & 0xF == 0 else "restricted" if fst & 2 else "preview & print" if fst & 4
         else "editable" if fst & 8 else f"0x{fst:x}"}
    if len(b) >= 68:
        d["panose"] = list(b[32:42])
        d["ulUnicodeRange"] = ["%08x" % x for x in _u(b, "4I", 42)]
        d["achVendID"] = b[58:62].decode("latin-1")
        sel, first, last = _u(b, "HHH", 62)
        d.update({"fsSelection": sel, "italic": bool(sel & 1), "bold": bool(sel & 32), "first_char": first, "last_char": last})
    if len(b) >= 78:
        d["sTypoAscender"], d["sTypoDescender"], d["sTypoLineGap"], d["usWinAscent"], d["usWinDescent"] = _u(b, "hhhHH", 68)
    if ver >= 1 and len(b) >= 86:
        d["ulCodePageRange"] = ["%08x" % x for x in _u(b, "2I", 78)]
    if ver >= 2 and len(b) >= 96:
        d["sxHeight"], d["sCapHeight"] = _u(b, "hh", 86)
    return d


def _cmap_codes(b, off):
    fmt = _u(b, "H", off)[0]
    codes = {}
    if fmt == 0:
        for c in range(256):
            g = b[off + 6 + c]
            if g:
                codes[c] = g
    elif fmt == 4:
        segx2 = _u(b, "H", off + 6)[0]
        n = segx2 // 2
        ends = _u(b, "%dH" % n, off + 14)
        starts = _u(b, "%dH" % n, off + 16 + segx2)
        deltas = _u(b, "%dh" % n, off + 16 + 2 * segx2)
        ro_pos = off + 16 + 3 * segx2
        ros = _u(b, "%dH" % n, ro_pos)
        for i in range(n):
            if starts[i] > ends[i]:
                continue
            for c in range(starts[i], ends[i] + 1):
                if c == 0xFFFF or len(codes) >= MAX_CMAP_CODES:
                    break
                if ros[i] == 0:
                    g = (c + deltas[i]) & 0xFFFF
                else:
                    gp = ro_pos + 2 * i + ros[i] + 2 * (c - starts[i])
                    g = _u(b, "H", gp)[0] if gp + 2 <= len(b) else 0
                    g = (g + deltas[i]) & 0xFFFF if g else 0
                if g:
                    codes[c] = g
    elif fmt == 6:
        first, cnt = _u(b, "HH", off + 6)
        for i, g in enumerate(_u(b, "%dH" % cnt, off + 10)):
            if g:
                codes[first + i] = g
    elif fmt == 12 or fmt == 13:
        n = _u(b, "I", off + 12)[0]
        for i in range(min(n, 100000)):
            s, e, g = _u(b, "3I", off + 16 + 12 * i)
            for c in range(s, min(e, 0x10FFFF) + 1):
                if len(codes) >= MAX_CMAP_CODES:
                    break
                codes[c] = g if fmt == 13 else g + c - s
    else:
        return fmt, None
    return fmt, codes


def dec_cmap(b, rep):
    ver, n = _u(b, "HH", 0)
    subs, best = [], None
    for i in range(min(n, 64)):
        pid, eid, off = _u(b, "HHI", 4 + 8 * i)
        e = {"platform": PLATFORMS.get(pid, pid), "encoding": eid, "offset": off}
        try:
            fmt, codes = _cmap_codes(b, off)
            e["format"] = fmt
            if codes is not None:
                e["mapped"] = len(codes)
                if (pid, eid) in ((3, 10), (0, 4), (0, 6)) or (best is None and (pid, eid) in ((3, 1), (0, 3), (0, 1), (0, 0))) or \
                        (best is not None and (pid, eid) in ((3, 1), (0, 3)) and len(codes) > len(best)):
                    best = codes
            else:
                e["note"] = "format not expanded (kept raw)"
        except struct.error as ex:
            e["problem"] = f"truncated: {ex}"
        subs.append(e)
    out = {"version": ver, "subtables": subs}
    if best:
        cps = sorted(best)
        ranges, s = [], cps[0]
        for a, b2 in zip(cps, cps[1:] + [None]):
            if b2 != a + 1:
                ranges.append(f"U+{s:04X}" + (f"-U+{a:04X}" if a != s else ""))
                s = b2
        out["unicode"] = {"code_points": len(cps), "ranges": ranges[:500], "ranges_total": len(ranges),
                          "blocks": {nm: sum(1 for c in cps if lo <= c <= hi) for lo, hi, nm in BLOCKS if any(lo <= c <= hi for c in cps)},
                          "sample": "".join(chr(c) for c in cps if 0x20 < c < 0x2FFFF and chr(c).isprintable())[:200]}
        out["_map"] = best
    return out


def dec_kern(b, rep, glyph_names):
    ver, n = _u(b, "HH", 0)
    out = {"version": ver, "subtables": []}
    p = 4
    for _ in range(min(n, 64)):
        if p + 6 > len(b):
            break
        _sv, ln, cov = _u(b, "HHH", p)
        fmt = cov >> 8
        st = {"format": fmt, "horizontal": bool(cov & 1), "cross_stream": bool(cov & 4)}
        if fmt == 0:
            np_ = _u(b, "H", p + 6)[0]
            st["pairs"] = np_
            pairs = []
            for i in range(min(np_, MAX_KERN_PAIRS, (len(b) - p - 14) // 6)):
                l, r, v = _u(b, "HHh", p + 14 + 6 * i)
                if i < MAX_KERN_LISTED:
                    pairs.append({"left": glyph_names.get(l, l), "right": glyph_names.get(r, r), "value": v})
            st["listed"] = pairs
            if np_ > MAX_KERN_LISTED:
                st["not_listed"] = np_ - MAX_KERN_LISTED
        out["subtables"].append(st)
        p += max(ln, 6)
    return out


def dec_post(b, ng):
    ver = _u(b, "I", 0)[0]
    ia = _u(b, "i", 4)[0] / 65536
    d = {"version": f"{ver >> 16}.{(ver & 0xFFFF) >> 12}", "italicAngle": ia, "underlinePosition": _u(b, "h", 8)[0],
         "isFixedPitch": bool(_u(b, "I", 12)[0])}
    names = {}
    if ver == 0x20000 and len(b) >= 34:
        n = _u(b, "H", 32)[0]
        idx = _u(b, "%dH" % n, 34)
        p = 34 + 2 * n
        extra = []
        while p < len(b) and len(extra) < 65536:
            ln = b[p]
            extra.append(b[p + 1:p + 1 + ln].decode("latin-1"))
            p += 1 + ln
        for g, i in enumerate(idx):
            if i >= 258 and i - 258 < len(extra):
                names[g] = extra[i - 258]
            elif i < 258:
                names[g] = MAC_GLYPH_NAMES[i]
        d["glyph_names"] = len(names)
    elif ver == 0x10000:
        names = dict(enumerate(MAC_GLYPH_NAMES[:ng]))
        d["glyph_names"] = len(names)
    return d, names


def decode_sfnt(tables, rep, opts, directory):
    """tables: {tag: bytes}. Returns data dict."""
    D = {"table_directory": directory}
    s = {}
    g = tables.get
    try:
        if g("head") and len(g("head")) >= 54:
            h = g("head")
            ver, rev, csa, magic, flags, upem = _u(h, "IIIIHH", 0)
            xmn, ymn, xmx, ymx = _u(h, "4h", 36)
            D["head"] = {"fontRevision": round(rev / 65536, 4), "magic_ok": magic == 0x5F0F3CF5, "flags": flags, "unitsPerEm": upem,
                         "bbox": [xmn, ymn, xmx, ymx], "macStyle": _u(h, "H", 44)[0], "indexToLocFormat": _u(h, "h", 50)[0],
                         "checkSumAdjustment": f"{csa:08x}"}
            s["unitsPerEm"] = upem
        if g("maxp") and len(g("maxp")) >= 6:
            D["maxp"] = {"version": hex(_u(g("maxp"), "I", 0)[0]), "numGlyphs": _u(g("maxp"), "H", 4)[0]}
            s["glyphs"] = D["maxp"]["numGlyphs"]
        if g("hhea") and len(g("hhea")) >= 36:
            a, d_, lg = _u(g("hhea"), "hhh", 4)
            D["hhea"] = {"ascender": a, "descender": d_, "lineGap": lg, "numberOfHMetrics": _u(g("hhea"), "H", 34)[0]}
        if g("name"):
            D["name"] = dec_name(g("name"), rep)
            by = {}
            for r in D["name"]["records"]:
                if r["platform"] == "Windows" or r["name_id"] not in by:
                    by[r["name_id"]] = r["string"]
            s.update({"family": by.get(16) or by.get(1), "style": by.get(17) or by.get(2), "full_name": by.get(4),
                      "version": by.get(5), "postscript_name": by.get(6)})
        if g("OS/2") and len(g("OS/2")) >= 10:
            D["OS/2"] = dec_os2(g("OS/2"))
            s.update({"weight": D["OS/2"]["usWeightClass"], "vendor": D["OS/2"].get("achVendID"), "embedding": D["OS/2"]["embedding"]})
        names = {}
        if g("post") and len(g("post")) >= 32:
            D["post"], names = dec_post(g("post"), s.get("glyphs", 0))
        if g("cmap"):
            D["cmap"] = dec_cmap(g("cmap"), rep)
            cm = D["cmap"].pop("_map", None)
            if D["cmap"].get("unicode"):
                s["code_points"] = D["cmap"]["unicode"]["code_points"]
                s["blocks"] = list(D["cmap"]["unicode"]["blocks"])
            if cm and not names:
                names = {gid: f"U+{c:04X}" for c, gid in sorted(cm.items(), reverse=True)}
        if g("kern"):
            D["kern"] = dec_kern(g("kern"), rep, names)
            s["kern_pairs"] = sum(t.get("pairs", 0) for t in D["kern"]["subtables"])
        s["kerning"] = ", ".join(x for x in ("kern table" if g("kern") else "", "GPOS" if g("GPOS") else "") if x) or "none"
        s["outlines"] = "CFF2" if g("CFF2") else "CFF (PostScript)" if g("CFF ") else "TrueType (glyf)" if g("glyf") else "bitmap/other"
        _glyphs(tables, D, s, names, rep)
        if g("fvar") and len(g("fvar")) >= 16:
            f = g("fvar")
            ao, _r, ac, asz = _u(f, "HHHH", 4)
            axes = []
            for i in range(min(ac, 64)):
                p = ao + i * asz
                if p + 20 <= len(f):
                    t, mn, df, mx = _u(f, "4siii", p)
                    axes.append({"tag": _tag(t), "min": mn / 65536, "default": df / 65536, "max": mx / 65536})
            D["fvar"] = {"axes": axes}
            s["variable_axes"] = [a["tag"] for a in axes]
    except struct.error as ex:
        rep.errors.append({"converter": "font", "error": f"table decode truncated: {ex}"})
    for tag, b in tables.items():
        if tag not in ("head", "maxp", "hhea", "name", "OS/2", "post", "cmap", "kern"):
            D.setdefault("raw_tables", {})[tag] = Blob(b, None, f"table {tag}")
    return D, s


def _glyphs(tables, D, s, names, rep):
    """glyf/loca/hmtx -> D["glyphs"] (per-glyph metrics + outlines) or D["hmtx"] metrics only."""
    g = tables.get
    ng = (D.get("maxp") or {}).get("numGlyphs", 0)
    nh = (D.get("hhea") or {}).get("numberOfHMetrics", 0)
    if g("glyf") is not None and g("loca") and D.get("head"):
        lf = D["head"]["indexToLocFormat"]
        D["glyphs"] = GL.decode_glyphs(g("glyf"), g("loca"), ng, lf, g("hmtx"), nh, names, warn=rep.warn)
        st = D["glyphs"]["stats"]
        s["glyph_outlines"] = {k: st[k] for k in ("simple", "composite", "empty", "contours", "points") if k in st}
        if st.get("damaged"):
            s["glyph_outlines"]["damaged"] = st["damaged"]
    elif g("CFF ") and not g("glyf"):
        pn = names if (D.get("post") or {}).get("glyph_names") else {}
        m = GL.parse_hmtx(g("hmtx"), min(ng, GL.MAX_GLYPHS), nh) if g("hmtx") and ng else None
        try:
            D["cff"], D["glyphs"], cn = CFF.decode_cff(g("CFF "), m, pn, warn=rep.warn)
        except (CFF.CFFError, struct.error, IndexError, ValueError) as ex:
            rep.warn(f"CFF table not decoded: {ex}")
            if m:
                D["hmtx"] = {"numberOfHMetrics": nh, "metrics": [{"gid": i, "name": names.get(i), "advance": a, "lsb": l}
                                                                  for i, (a, l) in enumerate(m)]}
            return
        st = D["glyphs"]["stats"]
        s["glyph_outlines"] = {k: st[k] for k in ("simple", "composite", "empty", "contours", "points") if k in st}
        s["glyph_outlines"]["outline_type"] = "cubic (CFF)"
        if st.get("damaged"):
            s["glyph_outlines"]["damaged"] = st["damaged"]
        if D["cff"].get("font_name"):
            s["cff_font_name"] = D["cff"]["font_name"]
        if D["cff"].get("cid_keyed"):
            s["cff_cid"] = D["cff"]["top_dict"].get("ROS", True)
    elif g("hmtx") and ng:
        m = GL.parse_hmtx(g("hmtx"), min(ng, GL.MAX_GLYPHS), nh)
        D["hmtx"] = {"numberOfHMetrics": nh, "metrics": [{"gid": i, "name": names.get(i), "advance": a, "lsb": l}
                                                          for i, (a, l) in enumerate(m)]}


def _md_glyphs(rep, D, opts):
    gd = D.get("glyphs")
    if not gd:
        return
    st = gd["stats"]
    rows = []
    uni = any("unicode" in r for r in gd["list"][:300])
    for r in gd["list"][:300]:
        rows.append({"gid": r["gid"], "name": r.get("name", ""), **({"char": r.get("unicode", "")} if uni else {}),
                     "advance": r.get("advance", r.get("width", "")), "lsb": r.get("lsb", ""),
                     "contours": r.get("contours", 0), "points": r.get("points", ""), "bbox": r.get("bbox", ""),
                     "components": ", ".join(str(c.get("glyph_name", c["glyph"])) for c in r.get("components", [])),
                     "path": (r.get("path") or "")[:120] + ("…" if len(r.get("path") or "") > 120 else "")})
    head = (f"{st['glyphs']} glyphs: {st['simple']} simple, {st['composite']} composite, {st['empty']} empty"
            f"{', ' + str(st['damaged']) + ' damaged' if st['damaged'] else ''}; {st['contours']} contours, {st['points']} points, "
            f"{(str(st['charstring_bytes']) + ' charstring bytes, ' + str(st['hint_stems']) + ' hint stems (' + ('Type 1' if 'Type 1' in gd.get('outline_type', '') else 'CFF') + ' cubic outlines)') if 'charstring_bytes' in st else str(st['instruction_bytes']) + ' instruction bytes'}. Full outlines (lossless point lists + SVG paths) in the JSON output"
            f"{' (first 300 listed here)' if len(gd['list']) > 300 else ''}.\n\n")
    rep.markdown_sections.append(("Glyphs", head + table(rows, opts)))


def _md(rep, D, opts):
    nm = (D.get("name") or {}).get("records", [])
    if nm:
        rep.markdown_sections.append(("Names", table([{"id": r["name_id"], "meaning": r["meaning"], "platform": r["platform"],
                                                        "lang": r["language"], "string": r["string"][:300]} for r in nm[:400]], opts)))
    u = (D.get("cmap") or {}).get("unicode")
    if u:
        rep.markdown_sections.append(("Character coverage", f"{u['code_points']} code points in {u['ranges_total']} ranges.\n\n" +
                                      "\n".join(f"- {esc(k)}: {v}" for k, v in u["blocks"].items()) + f"\n\nSample: {esc(u['sample'][:120])}"))
    _md_glyphs(rep, D, opts)
    rep.markdown_sections.append(("Tables", table([{k: v for k, v in t.items()} for t in D.get("table_directory", [])], opts)))


def parse_sfnt(data, base, rep, opts, full=None):
    full = data if full is None else full
    ver, n = _u(data, "4sH", base)
    directory, tables = [], {}
    for i in range(min(n, MAX_TABLES)):
        p = base + 12 + 16 * i
        if p + 16 > len(data):
            rep.errors.append({"converter": "font", "error": "table directory truncated", "offset": p})
            break
        tag, cs, off, ln = _u(data, "4sIII", p)
        t = _tag(tag)
        body = data[off:off + ln]
        e = {"tag": t, "checksum": f"{cs:08x}", "offset": off, "length": ln}
        if len(body) < ln:
            e["problem"] = f"runs past end of file ({len(body)} of {ln} bytes)"
        elif t != "head":
            e["checksum_ok"] = checksum(body) == cs
        directory.append(e)
        tables[t] = body
    return ver, directory, tables


class FontConverter:
    id = "font"
    name = "TrueType / OpenType / WOFF font"
    extensions = (".ttf", ".otf", ".ttc", ".otc", ".woff", ".woff2", ".dfont", ".cff")
    description = ("Table directory with checksums, name strings, OS/2, head/hhea/maxp (glyph count), post, cmap coverage "
                   "(ranges, Unicode blocks), kern pairs / GPOS, variable axes; TTC collections; WOFF inflated; WOFF2 "
                   "Brotli stream decoded (pure-Python a2t.brotli) -> tables (glyf/loca/hmtx transforms reversed); per-glyph metrics + "
                   "TrueType outlines (point lists, SVG paths, composites); CFF Type 2 charstrings interpreted -> cubic outlines, widths, "
                   "seac accents, CID FDArray/FDSelect, Private DICT hints; bare .cff files (raw CFF table) the same way.")

    def sniff(self, head, path):
        m = head[:4]
        if m in (b"wOFF", b"wOF2", b"ttcf", b"OTTO"):
            return 1.0
        if _bare_cff(head):
            return 0.2 if not path.lower().endswith(".cff") else 0.8
        if m in (b"\0\1\0\0", b"true") and len(head) >= 12:
            n = struct.unpack_from(">H", head, 4)[0]
            if 0 < n < 200 and len(head) >= 12 + 16 * min(n, 4) and all(32 <= c < 127 for c in head[12:16]):
                return 0.95
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        m = data[:4]
        try:
            if m == b"ttcf":
                ver, n = _u(data, "II", 4)
                rep.data["collection"] = {"version": hex(ver), "fonts": n}
                fonts = []
                for i in range(min(n, MAX_TTC_FONTS)):
                    off = _u(data, "I", 12 + 4 * i)[0]
                    sv, dirs, tables = parse_sfnt(data, off, rep, opts)
                    D, s = decode_sfnt(tables, rep, opts, dirs)
                    for k in list(D.get("raw_tables", {})):
                        D["raw_tables"][k] = f"{len(tables[k])} bytes (shared file data kept once below)"
                    fonts.append({"offset": off, "summary": s, **D})
                rep.data["fonts"] = fonts
                rep.data["raw"] = Blob(data, 0, "TTC file")
                rep.summary.update({"kind": "TrueType collection", "fonts": n, "families": [f["summary"].get("full_name") for f in fonts]})
                return rep
            if m == b"wOFF":
                return self._woff(data, rep, opts)
            if m == b"wOF2":
                return self._woff2(data, rep, opts)
            if _bare_cff(data) and m not in (b"\0\1\0\0", b"true", b"OTTO"):
                return self._cff(data, rep, opts)
            sv, dirs, tables = parse_sfnt(data, 0, rep, opts)
            D, s = decode_sfnt(tables, rep, opts, dirs)
            rep.data.update({"sfnt_version": "OpenType (CFF)" if sv == b"OTTO" else "TrueType", **D})
            rep.summary.update({"kind": "OpenType/CFF" if sv == b"OTTO" else "TrueType", "tables": len(dirs), **s})
            _md(rep, D, opts)
            covered = 12 + 16 * len(dirs) + sum(len(t) for t in tables.values())
            if covered < len(data) - 3 * len(dirs) - 4:
                rep.data["file"] = Blob(data, 0, "font file (padding / unreferenced bytes included)")
        except (struct.error, IndexError, zlib.error, ValueError) as ex:
            rep.errors.append({"converter": self.id, "error": f"truncated or damaged: {type(ex).__name__}: {ex}"})
            rep.unparsed.append(Blob(data, 0, "font data"))
        return rep

    def _cff(self, data, rep, opts):
        """Bare CFF (a raw 'CFF ' table: .cff files, SWF DefineFont4 / PDF FontFile3 payloads)."""
        rep.data["file"] = Blob(data, 0, "CFF data")
        if data[0] != 1:
            rep.summary.update({"kind": f"bare CFF{data[0]}", "cff_version": f"{data[0]}.{data[1]}"})
            rep.warn(f"CFF major version {data[0]} (CFF2 variable fonts) not interpreted; data kept raw")
            return rep
        try:
            info, gl, _names = CFF.decode_cff(data, None, {}, warn=rep.warn)
        except (CFF.CFFError, struct.error, IndexError, ValueError) as ex:
            rep.errors.append({"converter": self.id, "error": f"CFF not decoded: {ex}"})
            rep.summary["kind"] = "bare CFF"
            return rep
        D = {"cff": info, "glyphs": gl}
        st = gl["stats"]
        go = {k: st[k] for k in ("simple", "composite", "empty", "contours", "points") if k in st}
        go["outline_type"] = "cubic (CFF)"
        if st.get("damaged"):
            go["damaged"] = st["damaged"]
        top = info.get("top_dict", {})
        s = {"kind": "bare CFF (Compact Font Format)", "cff_font_name": info.get("font_name"), "glyphs": st["glyphs"],
             "glyph_outlines": go}
        for k, lab in (("FullName", "full_name"), ("FamilyName", "family"), ("Weight", "weight"), ("version", "version")):
            if top.get(k):
                s[lab] = top[k]
        if info.get("cid_keyed"):
            s["cff_cid"] = top.get("ROS", True)
        rep.data.update(D)
        rep.summary.update(s)
        rep.markdown_sections.append(("CFF", table([{"key": k, "value": str(v)[:300]} for k, v in
                                                    [("font name", info.get("font_name"))] + list(top.items()) +
                                                    [("charset", info.get("charset")), ("encoding", info.get("encoding"))] +
                                                    [("private " + k, v) for k, v in (info.get("private") or {}).items()]],
                                                   opts)))
        _md_glyphs(rep, D, opts)
        return rep

    def _woff(self, data, rep, opts):
        sig, flavor, length, n, _res, tot = _u(data, "4s4sIHHI", 0)
        hdr = {"flavor": _tag(flavor) if flavor != b"\0\1\0\0" else "TrueType", "length": length, "numTables": n,
               "totalSfntSize": tot, "version": f"{_u(data, 'H', 20)[0]}.{_u(data, 'H', 22)[0]}"}
        mo, ml, mol, po, pl = _u(data, "5I", 24)
        dirs, tables = [], {}
        for i in range(min(n, MAX_TABLES)):
            tag, off, cl, ol, cs = _u(data, "4s4I", 44 + 20 * i)
            t = _tag(tag)
            body = data[off:off + cl]
            e = {"tag": t, "offset": off, "compressed": cl, "length": ol, "checksum": f"{cs:08x}"}
            if cl < ol:
                inf = budget.inflate(body, 15, max_out=ol)
                body = bytes(inf)
                if len(body) != ol:
                    e["problem"] = f"inflated to {len(body)} of {ol} bytes"
            if t != "head" and len(body) == ol:
                e["checksum_ok"] = checksum(body) == cs
            dirs.append(e)
            tables[t] = body
        if mo and ml:
            inf = budget.inflate(data[mo:mo + ml], 15, max_out=mol or None)
            meta = bytes(inf)
            hdr["metadata_xml"] = meta.decode("utf-8", "replace")
        if po and pl:
            hdr["private_data"] = Blob(data[po:po + pl], po, "WOFF private data")
        D, s = decode_sfnt(tables, rep, opts, dirs)
        rep.data.update({"woff": hdr, **D, "file": Blob(data, 0, "WOFF file")})
        rep.summary.update({"kind": f"WOFF ({hdr['flavor']})", "tables": len(dirs), **s})
        _md(rep, D, opts)
        return rep

    @staticmethod
    def _woff2_untransform(tables, tv, hdr, rep):
        """Reverse the glyf/loca and hmtx transforms in place; returns tags left transformed (kept raw)."""
        raw = set()
        if "glyf" in tables and tv.get("glyf") == 0:
            mx, hd = tables.get("maxp") or b"", tables.get("head") or b""
            ng = _u(mx, "H", 4)[0] if len(mx) >= 6 else None
            try:
                gl, lo, info = GL.woff2_reconstruct_glyf(tables["glyf"], ng)
            except (GL.GlyfError, struct.error, IndexError) as ex:
                rep.warn(f"WOFF2 glyf transform could not be reversed ({ex}); transformed stream kept raw")
                hdr["glyf_transform"] = {"reversed": False, "error": str(ex)}
                raw |= {"glyf", "loca"} & set(tables)
                if tv.get("hmtx") == 1:
                    raw.add("hmtx")
                return raw
            info["reversed"] = True
            info["transformed_bytes"] = len(tables["glyf"])
            if len(hd) >= 54 and _u(hd, "h", 50)[0] != info["indexFormat"]:
                rep.warn(f"WOFF2 glyf indexFormat {info['indexFormat']} differs from head.indexToLocFormat")
            tables["glyf"], tables["loca"] = gl, lo
            hdr["glyf_transform"] = info
            if info.get("unused_stream_bytes"):
                rep.warn(f"WOFF2 glyf transform: unused stream bytes {info['unused_stream_bytes']}")
        elif tv.get("glyf") == 0 or tv.get("loca") == 0:
            raw |= {"glyf", "loca"} & set(tables)
        if "hmtx" in tables and tv.get("hmtx") == 1:
            if "glyf" in raw or "glyf" not in tables or "loca" not in tables:
                raw.add("hmtx")
                return raw
            mx, hh, hd = tables.get("maxp") or b"", tables.get("hhea") or b"", tables.get("head") or b""
            try:
                ng, nh, lf = _u(mx, "H", 4)[0], _u(hh, "H", 34)[0], _u(hd, "h", 50)[0]
                tables["hmtx"], info = GL.woff2_reconstruct_hmtx(tables["hmtx"], ng, nh, tables["glyf"], tables["loca"], lf)
                info["reversed"] = True
                hdr["hmtx_transform"] = info
            except (GL.GlyfError, struct.error, IndexError) as ex:
                rep.warn(f"WOFF2 hmtx transform could not be reversed ({ex}); transformed table kept raw")
                hdr["hmtx_transform"] = {"reversed": False, "error": str(ex)}
                raw.add("hmtx")
        return raw

    def _woff2(self, data, rep, opts):
        sig, flavor, length, n, _res, tot, ctot = _u(data, "4s4sIHHII", 0)
        hdr = {"flavor": _tag(flavor) if flavor != b"\0\1\0\0" else "TrueType", "length": length, "numTables": n,
               "totalSfntSize": tot, "totalCompressedSize": ctot}
        mo, ml, mol, po, pl = _u(data, "5I", 28)

        def b128(p):
            v = 0
            for k in range(5):
                c = data[p + k]
                v = (v << 7) | (c & 0x7F)
                if not c & 0x80:
                    return v, p + k + 1
            raise struct.error("bad UIntBase128")

        p = 48
        dirs = []
        for _ in range(min(n, MAX_TABLES)):
            fl = data[p]
            p += 1
            if fl & 0x3F == 63:
                tag = _tag(data[p:p + 4])
                p += 4
            else:
                tag = WOFF2_TAGS[fl & 0x3F]
            ol, p = b128(p)
            tv = fl >> 6
            e = {"tag": tag, "length": ol, "transform_version": tv}
            if (tag in ("glyf", "loca") and tv == 0) or (tag not in ("glyf", "loca") and tv != 0):
                e["transformLength"], p = b128(p)
            dirs.append(e)
        hdr["compressed_stream"] = {"offset": p, "length": ctot}
        from .. import budget
        from .. import brotli as _br
        try:
            raw = budget.decompress_brotli(data[p:p + ctot])
        except _br.BrotliError as ex:
            raw = None
            rep.warn(f"WOFF2 Brotli stream could not be decoded ({ex}); header + table directory decoded, "
                     "compressed stream kept raw")
            hdr["brotli"] = f"undecodable: {ex}"
            rep.markdown_sections.append(("Tables (WOFF2 directory)", table(dirs, opts)))
        if raw is not None:
            if raw.truncated:
                budget.note(rep, "WOFF2 Brotli stream", raw.cap, kept="partial tables")
            hdr["brotli"] = {"decompressed_bytes": len(raw)}
            raw = bytes(raw)
            q, tables = 0, {}
            for e in dirs:
                ln = e.get("transformLength", e["length"])
                tables[e["tag"]] = raw[q:q + ln]
                q += ln
            if q != len(raw):
                rep.warn(f"WOFF2 table directory accounts for {q} bytes, Brotli stream gave {len(raw)}")
            # glyf/loca (transform 0) and hmtx (transform 1) are stored transformed: reversed to the original tables
            tv = {e["tag"]: e["transform_version"] for e in dirs}
            kept_raw = self._woff2_untransform(tables, tv, hdr, rep)
            D, s = decode_sfnt({k: v for k, v in tables.items() if k not in kept_raw}, rep, opts, dirs)
            if kept_raw:
                for k in kept_raw:
                    D.setdefault("raw_tables", {})[k] = Blob(tables[k], None, f"table {k} (WOFF2-transformed, not reversed)")
                if "glyf" in kept_raw:
                    s["outlines"] = "TrueType (glyf; WOFF2-transformed stream kept raw)"
            rep.data.update(D)
            rep.summary.update(s)
            _md(rep, D, opts)
        rep.data.update({"woff2": hdr, "table_directory": dirs, "file": Blob(data, 0, "WOFF2 file")})
        rep.summary.update({"kind": f"WOFF2 ({hdr['flavor']})", "tables": len(dirs)})
        return rep


def _bare_cff(b):
    """CFF header: major 1 (hdrSize 4, offSize 1-4) or CFF2 (major 2, hdrSize 5)."""
    return len(b) >= 8 and ((b[0] == 1 and b[2] == 4 and 1 <= b[3] <= 4) or (b[0] == 2 and b[1] == 0 and b[2] == 5))


register(FontConverter)


class Type1FontConverter:
    id = "font_type1"
    name = "Adobe Type 1 font (PFB / PFA)"
    extensions = (".pfb", ".pfa", ".t1")
    description = ("PFB segments / PFA (hex or binary eexec); cleartext FontInfo, FontName, FontMatrix, FontBBox, Encoding "
                   "(StandardEncoding or custom); eexec-decrypted Private dict (blues, stems, lenIV, Subrs, OtherSubrs) "
                   "and CharStrings; Type 1 charstrings interpreted (hsbw/sbw, lines, curves, flex and hint replacement "
                   "OtherSubrs, seac, div) -> per-glyph cubic outlines, widths, side bearings, bboxes, point lists + SVG paths.")

    def sniff(self, head, path):
        if head[:2] == b"\x80\x01" and b"%!" in head[6:16]:
            return 1.0
        h = head[:64].lstrip()
        if h.startswith((b"%!PS-AdobeFont", b"%!FontType1")):
            return 1.0
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        rep.data["file"] = Blob(data, 0, "Type 1 font file")
        try:
            info, gl = T1.decode_type1(data, warn=rep.warn)
        except (T1.T1Error, struct.error, IndexError, ValueError, RecursionError) as ex:
            rep.errors.append({"converter": self.id, "error": f"truncated or damaged: {type(ex).__name__}: {ex}"})
            return rep
        D = {"type1": info, "glyphs": gl}
        st = gl["stats"]
        fi = info.get("font_info", {})
        go = {k: st[k] for k in ("simple", "composite", "empty", "contours", "points") if k in st}
        go["outline_type"] = "cubic (Type 1)"
        if st.get("damaged"):
            go["damaged"] = st["damaged"]
        s = {"kind": f"Type 1 font ({info['container']})", "font_name": info.get("font_name")}
        for k, lab in (("FullName", "full_name"), ("FamilyName", "family"), ("Weight", "weight"), ("version", "version"),
                       ("Notice", "notice")):
            if fi.get(k) is not None:
                s[lab] = fi[k]
        s.update({"glyphs": st["glyphs"], "encoding": info["encoding"]["type"], "eexec": info.get("eexec_encoding"),
                  "glyph_outlines": go})
        if info.get("subrs"):
            s["subrs"] = info["subrs"]
        rep.data.update(D)
        rep.summary.update(s)
        rows = [{"dict": "header", "key": "", "value": info.get("header", "")}]
        rows += [{"dict": "FontInfo", "key": k, "value": str(v)[:300]} for k, v in fi.items()]
        rows += [{"dict": "font", "key": k, "value": str(v)[:300]} for k, v in info.get("font_dict", {}).items()]
        rows += [{"dict": "Private", "key": k, "value": str(v)[:300]} for k, v in info.get("private", {}).items()]
        rep.markdown_sections.append(("Font dictionary", table(rows, opts)))
        enc = info["encoding"]
        if enc.get("map"):
            txt = f"Custom encoding, {enc['codes']} codes: " + ", ".join(f"{k}={v}" for k, v in list(enc["map"].items())[:256])
        else:
            txt = f"Encoding: {enc['type']}."
        seg = ", ".join(f"{x['type']}" + (f" {x['length']} B" if "length" in x else "") for x in info.get("segments", []))
        rep.markdown_sections.append(("Encoding and container", esc(txt) + f"\n\nContainer {info['container']}" +
                                      (f" (segments: {seg})" if seg else "") +
                                      f"; eexec section {info.get('eexec_encoding', 'absent')}, {info.get('eexec_bytes', 0)} bytes; "
                                      f"{info['subrs']} Subrs, {info['charstrings']} CharStrings."))
        _md_glyphs(rep, D, opts)
        return rep


register(Type1FontConverter)
