"""Adobe font metrics: AFM / AMFM / ACFM text files and Windows PFM (printer font metrics) binaries.

AFM (Adobe Technical Note #5004, versions 2.0 - 4.1): global header keys (FontName, FullName, FamilyName, Weight,
FontBBox, Version, Notice, EncodingScheme, CharacterSet, Characters, MetricsSets, CapHeight, XHeight, Ascender,
Descender, StdHW / StdVW, MappingScheme, EscChar, IsBaseFont, VVector, IsFixedV, IsCIDFont ... unknown keys kept),
Comment lines, direction metrics (UnderlinePosition / UnderlineThickness / ItalicAngle / CharWidth / IsFixedPitch,
global or in StartDirection blocks), StartCharMetrics (C / CH, WX / W0X / W1X / WY / W0Y / W1Y / W / W0 / W1, VV, N,
B, L), StartKernData (StartTrackKern / TrackKern, StartKernPairs[0|1] with KP / KPX / KPY / KPH) and StartComposites
(CC / PCC). Master (.amfm, StartMasterFontMetrics) and composite (.acfm, StartCompFontMetrics) files: their keys and
every Start<X> ... End<X> block are kept generically (key, value entries in order). Malformed lines become warnings
and are listed verbatim (`unparsed_lines`), declared counts are checked.

PFM (Windows 3.x DDK "Printer Font Metrics" + Adobe Technical Note #5178): PFMHEADER (117 bytes), optional width
table (dfWidthBytes), PFMEXTENSION (30 bytes), device + face names, EXTTEXTMETRIC, extent table (widths in 1/1000 em
for dfFirstChar..dfLastChar), pair / track kerning tables (with or without the leading count word real files carry),
driver info (the PostScript font name for PostScript PFMs). Bytes no structure explains are kept as raw blobs.
"""
from __future__ import annotations

import re
import struct

from ..core import Blob, Coverage, Report
from ..markdown import esc, table
from ..registry import register

STR_KEYS = {"FontName", "FullName", "FamilyName", "Weight", "Version", "Notice", "EncodingScheme", "CharacterSet",
            "Comment", "CharacterSetName", "CIDFontName"}
NUM_KEYS = {"ItalicAngle", "UnderlinePosition", "UnderlineThickness", "CapHeight", "XHeight", "Ascender", "Descender",
            "StdHW", "StdVW", "Characters", "MetricsSets", "MappingScheme", "EscChar", "Masters", "Axes",
            "Descendents"}
NUMS_KEYS = {"FontBBox": 4, "CharWidth": 2, "VVector": 2}
BOOL_KEYS = {"IsFixedPitch", "IsBaseFont", "IsFixedV", "IsCIDFont"}
DIRECTION_KEYS = {"UnderlinePosition", "UnderlineThickness", "ItalicAngle", "CharWidth", "IsFixedPitch"}
KNOWN_KEYS = STR_KEYS | NUM_KEYS | set(NUMS_KEYS) | BOOL_KEYS
CHAR_KEYS = {"C", "CH", "WX", "W0X", "W1X", "WY", "W0Y", "W1Y", "W", "W0", "W1", "VV", "N", "B", "L"}
SPECIFIC = {"CharMetrics", "KernData", "TrackKern", "KernPairs", "KernPairs0", "KernPairs1", "Composites", "Direction"}
TOPS = {"FontMetrics", "MasterFontMetrics", "CompFontMetrics"}


class AFMError(Exception):
    pass


def num(s: str):
    """AFM number: int when integral text, else float; raises ValueError."""
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    v = float(s)
    if v != v or v in (float("inf"), float("-inf")):
        raise ValueError(s)
    return v


def _nums(toks, n, what):
    if len(toks) < n:
        raise ValueError(f"{what} needs {n} numbers, got {len(toks)}")
    return [num(t) for t in toks[:n]]


def _hex(s: str):
    m = re.fullmatch(r"<\s*([0-9A-Fa-f]+)\s*>", s.strip())
    if not m:
        raise ValueError(f"bad hex code {s!r}")
    return int(m.group(1), 16)


def _header_value(key, rest):
    if key in STR_KEYS:
        return rest
    if key in BOOL_KEYS:
        if rest.lower() in ("true", "false"):
            return rest.lower() == "true"
        raise ValueError(f"{key} expects true/false, got {rest!r}")
    if key in NUM_KEYS:
        return num(rest.split()[0]) if rest.split() else num(rest)
    if key in NUMS_KEYS:
        return _nums(rest.split(), NUMS_KEYS[key], key)
    return rest


def decode_text(data: bytes) -> tuple[str, str]:
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1"


def parse_char_line(line: str):
    """One StartCharMetrics line -> (record, problems)."""
    r, probs, extra = {}, [], []
    for part in line.split(";"):
        p = part.strip()
        if not p:
            continue
        toks = p.split()
        k, a = toks[0], toks[1:]
        try:
            if k == "C":
                r["code"] = int(a[0]) if a and re.fullmatch(r"[+-]?\d+", a[0]) else _hex(" ".join(a))
            elif k == "CH":
                r["code"] = _hex(" ".join(a))
                r["code_hex"] = True
            elif k in ("WX", "W0X"):
                r["width"] = num(a[0]) if a else num("")
                if k == "W0X":
                    r["W0X"] = r["width"]
            elif k in ("W1X", "WY", "W0Y", "W1Y"):
                r[k] = num(a[0]) if a else num("")
            elif k in ("W", "W0", "W1", "VV"):
                r[k] = _nums(a, 2, k)
                if k in ("W", "W0") and "width" not in r:
                    r["width"] = r[k][0]
            elif k == "N":
                if not a:
                    raise ValueError("N without a name")
                r["name"] = a[0]
            elif k == "B":
                r["bbox"] = _nums(a, 4, "B")
            elif k == "L":
                if len(a) < 2:
                    raise ValueError("L needs successor and ligature")
                r.setdefault("ligatures", []).append({"successor": a[0], "ligature": a[1]})
            else:
                extra.append(p)
                continue
        except (ValueError, IndexError) as ex:
            probs.append(f"{k}: {ex}")
            extra.append(p)
    if extra:
        r["unparsed"] = extra
    return r, probs


def parse_afm(text: str) -> dict:
    """AFM / AMFM / ACFM text -> dict (never raises on bad content; problems listed)."""
    from .pdf import glyph_to_unicode
    lines = re.split(r"\r\n|\r|\n", text)
    out = {"kind": None, "version": None, "header": {}, "comments": [], "directions": [], "glyphs": [],
           "kerning": {"tracks": [], "pairs": [], "declared": {}}, "composites": [], "blocks": [],
           "unknown_keys": [], "unparsed_lines": [], "problems": []}
    P = out["problems"]

    def bad(no, line, why):
        P.append(f"line {no}: {why}: {line.strip()[:120]}")
        out["unparsed_lines"].append({"line": no, "text": line, "problem": why})

    stack = []           # list of (name, ctx dict)
    header = out["header"]
    declared = {}
    ended = False
    trailing = []
    cur_dir = None
    dups = set()
    for no, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line:
            continue
        if ended:
            trailing.append(raw)
            continue
        toks = line.split(None, 1)
        key = toks[0]
        rest = toks[1].strip() if len(toks) > 1 else ""
        top = stack[-1][0] if stack else None
        if key == "Comment":
            out["comments"].append(rest)
            continue
        if key.startswith("Start") and len(key) > 5:
            name = key[5:]
            if name in TOPS:
                if out["kind"] is None:
                    out["kind"] = name
                    out["version"] = rest
                else:
                    out.setdefault("nested_tops", []).append({"line": no, "kind": name, "version": rest})
                stack.append((name, {}))
                continue
            if not stack:
                bad(no, raw, f"{key} before StartFontMetrics")
            ctx = {"line": no, "args": rest}
            if name in SPECIFIC:
                try:
                    declared[name] = int(rest.split()[0]) if rest else None
                except ValueError:
                    declared[name] = None
                    bad(no, raw, f"{key} {'direction' if name == 'Direction' else 'count'} is not an integer")
                if name == "Direction":
                    cur_dir = {"direction": declared[name], "line": no}
                    out["directions"].append(cur_dir)
                    ctx["dir"] = cur_dir
                if name.startswith("KernPairs"):
                    ctx["set"] = 1 if name == "KernPairs1" else 0
                    ctx["n"] = 0
                    out["kerning"]["declared"][name] = declared[name]
                if name in ("TrackKern",):
                    out["kerning"]["declared"]["TrackKern"] = declared[name]
                ctx["n"] = 0
                stack.append((name, ctx))
            else:
                blk = {"block": name, "line": no, "args": rest, "entries": []}
                if stack and "blk" in stack[-1][1]:
                    stack[-1][1]["blk"].setdefault("children", []).append(blk)
                else:
                    out["blocks"].append(blk)
                stack.append((name, {"blk": blk}))
            continue
        if key.startswith("End") and len(key) > 3:
            name = key[3:]
            canon = (lambda x: "KernPairs" if x.startswith("KernPairs") else x)
            names = [canon(s[0]) for s in stack]
            if canon(name) not in names:
                bad(no, raw, f"{key} without matching Start{name}")
                continue
            while stack and canon(stack[-1][0]) != canon(name):
                P.append(f"line {no}: Start{stack[-1][0]} (line {stack[-1][1].get('line')}) not closed before {key}")
                stack.pop()
            nm, ctx = stack.pop()
            if nm in SPECIFIC and nm != "Direction" and declared.get(nm) is not None:
                got = ctx.get("n", 0)
                if got != declared[nm]:
                    P.append(f"Start{nm} declares {declared[nm]} entries, {got} found")
            # the innermost Direction block still open (a nested / unclosed StartDirection keeps its own metrics)
            cur_dir = next((c.get("dir") for n, c in reversed(stack) if n == "Direction"), None)
            if nm in TOPS and not stack:
                ended = True
            continue
        # body lines
        if top == "CharMetrics":
            stack[-1][1]["n"] += 1
            r, probs = parse_char_line(line)
            r = {"index": len(out["glyphs"]), **r, "line": no}
            if "name" in r:
                u = glyph_to_unicode(r["name"])
                if u:
                    r["unicode"] = u
            if "code" not in r:
                probs.append("no C / CH code")
            for pr in probs:
                P.append(f"line {no}: char metrics {pr}: {line[:120]}")
            if probs:
                out["unparsed_lines"].append({"line": no, "text": raw, "problem": "; ".join(probs)})
            out["glyphs"].append(r)
            continue
        if top in ("KernPairs", "KernPairs0", "KernPairs1"):
            stack[-1][1]["n"] += 1
            a = line.rstrip(";").split()
            try:
                k = a[0]
                if k in ("KP", "KPH"):
                    if k == "KP":
                        l, r_ = a[1], a[2]
                        x, y = num(a[3]), num(a[4])
                    else:
                        m = re.fullmatch(r"KPH\s+(<[^>]*>)\s*(<[^>]*>)\s+(\S+)\s+(\S+)\s*;?", line)
                        if not m:
                            raise ValueError("KPH needs <hex> <hex> x y")
                        l, r_ = _hex(m.group(1)), _hex(m.group(2))
                        x, y = num(m.group(3)), num(m.group(4))
                    pair = {"left": l, "right": r_, "x": x, "y": y}
                    if k == "KPH":
                        pair["codes"] = True
                elif k == "KPX":
                    pair = {"left": a[1], "right": a[2], "x": num(a[3])}
                elif k == "KPY":
                    pair = {"left": a[1], "right": a[2], "y": num(a[3])}
                else:
                    raise ValueError(f"unknown kern pair keyword {k}")
                if len(a) > (5 if k in ("KP", "KPH") else 4) and k != "KPH":
                    raise ValueError("extra tokens")
            except (ValueError, IndexError) as ex:
                bad(no, raw, f"bad kern pair ({ex})")
                continue
            pair["type"] = k
            pair["set"] = stack[-1][1]["set"]
            out["kerning"]["pairs"].append(pair)
            continue
        if top == "TrackKern":
            stack[-1][1]["n"] += 1
            a = line.split()
            try:
                if a[0] != "TrackKern":
                    raise ValueError(f"unknown keyword {a[0]}")
                v = _nums(a[1:], 5, "TrackKern")
                out["kerning"]["tracks"].append({"degree": v[0], "min_ptsize": v[1], "min_kern": v[2],
                                                 "max_ptsize": v[3], "max_kern": v[4]})
            except (ValueError, IndexError) as ex:
                bad(no, raw, f"bad track kern ({ex})")
            continue
        if top == "Composites":
            stack[-1][1]["n"] += 1
            parts = [p.strip() for p in line.split(";") if p.strip()]
            try:
                cc = parts[0].split()
                if cc[0] != "CC":
                    raise ValueError(f"unknown keyword {cc[0]}")
                comp = {"name": cc[1], "count": int(cc[2]), "parts": []}
                for p in parts[1:]:
                    t = p.split()
                    if t[0] != "PCC":
                        raise ValueError(f"unknown keyword {t[0]}")
                    dx, dy = _nums(t[2:], 2, "PCC")
                    comp["parts"].append({"glyph": t[1], "dx": dx, "dy": dy})
                if comp["count"] != len(comp["parts"]):
                    P.append(f"line {no}: composite {comp['name']} declares {comp['count']} parts, "
                             f"{len(comp['parts'])} given")
                out["composites"].append(comp)
            except (ValueError, IndexError) as ex:
                bad(no, raw, f"bad composite ({ex})")
            continue
        if top == "KernData":
            bad(no, raw, "unexpected line in KernData")
            continue
        if stack and "blk" in stack[-1][1]:
            stack[-1][1]["blk"]["entries"].append([key, rest])
            continue
        if not stack:
            bad(no, raw, "line outside StartFontMetrics ... EndFontMetrics")
            continue
        # header key (global, or direction metrics)
        target = cur_dir if (top == "Direction" and cur_dir is not None) else header
        if top == "Direction" and key not in DIRECTION_KEYS:
            P.append(f"line {no}: {key} inside StartDirection (kept there)")
        try:
            val = _header_value(key, rest)
        except (ValueError, IndexError) as ex:
            bad(no, raw, f"bad {key} value ({ex})")
            val = rest
        if key not in KNOWN_KEYS and key not in out["unknown_keys"]:
            out["unknown_keys"].append(key)
        if key in target and key != "line":
            dk = id(target), key
            if dk in dups:
                target[key].append(val)
            else:
                target[key] = [target[key], val]
                dups.add(dk)
            P.append(f"line {no}: duplicate key {key} (all values kept as a list)")
        else:
            target[key] = val
    if out["kind"] is None:
        P.append("no StartFontMetrics / StartMasterFontMetrics / StartCompFontMetrics line")
    elif not ended:
        P.append("missing End" + (stack[0][0] if stack else out["kind"]) + " (truncated?)")
        for nm, ctx in stack[1:]:
            P.append(f"Start{nm} (line {ctx.get('line', '?')}) not closed")
    if any(t.strip() for t in trailing):
        out["trailing_lines"] = trailing
        P.append(f"{sum(1 for t in trailing if t.strip())} non-empty lines after EndFontMetrics kept")
    if "CharMetrics" in declared:
        out["glyphs_declared"] = declared["CharMetrics"]
    if "Composites" in declared:
        out["composites_declared"] = declared["Composites"]
    return out


def afm_stats(a: dict) -> dict:
    g = a["glyphs"]
    widths = [r["width"] for r in g if isinstance(r.get("width"), (int, float))]
    st = {"glyphs": len(g), "encoded": sum(1 for r in g if isinstance(r.get("code"), int) and r["code"] >= 0),
          "unencoded": sum(1 for r in g if r.get("code") == -1),
          "unicode_guessed": sum(1 for r in g if "unicode" in r),
          "with_bbox": sum(1 for r in g if "bbox" in r),
          "ligature_entries": sum(len(r.get("ligatures", ())) for r in g),
          "kern_pairs": len(a["kerning"]["pairs"]), "track_kerns": len(a["kerning"]["tracks"]),
          "composites": len(a["composites"]), "comments": len(a["comments"])}
    if widths:
        st["width_min"], st["width_max"] = min(widths), max(widths)
        st["width_mean"] = round(sum(widths) / len(widths), 3)
        st["distinct_widths"] = len(set(widths))
        st["all_same_width"] = len(set(widths)) == 1
    bbs = [r["bbox"] for r in g if "bbox" in r and (r["bbox"][0], r["bbox"][1]) != (r["bbox"][2], r["bbox"][3])]
    if bbs:
        st["glyph_bbox_union"] = [min(b[0] for b in bbs), min(b[1] for b in bbs),
                                  max(b[2] for b in bbs), max(b[3] for b in bbs)]
    sets = {}
    for p in a["kerning"]["pairs"]:
        sets[p["type"]] = sets.get(p["type"], 0) + 1
    if sets:
        st["kern_pair_types"] = sets
    names = [r.get("name") for r in g if r.get("name")]
    dup = len(names) - len(set(names))
    if dup:
        st["duplicate_names"] = dup
    known = set(names)
    missing = sorted({x for p in a["kerning"]["pairs"] for x in (p["left"], p["right"])
                      if isinstance(x, str) and x not in known}) if known else []
    if missing:
        st["kern_names_not_in_char_metrics"] = len(missing)
    return st


def _fmt(v):
    if isinstance(v, list):
        return " ".join(_fmt(x) for x in v)
    return str(v)


class AFMConverter:
    id = "font_afm"
    name = "Adobe Font Metrics (AFM / AMFM / ACFM)"
    extensions = (".afm", ".amfm", ".acfm")
    description = ("AFM text metrics (TN #5004): header keys (names, weight, angles, FontBBox, underline, cap/x heights, "
                   "ascender/descender, stems, encoding, character set, unknown keys kept), comments, direction "
                   "metrics, per-glyph C/CH, widths (WX/W0X/W1X/WY/W/VV), names, bboxes, ligatures + Unicode guesses, "
                   "track kerning, kern pairs (KP/KPX/KPY/KPH, sets 0/1), composites (CC/PCC); AMFM / ACFM blocks "
                   "kept generically; malformed lines -> warnings.")

    def sniff(self, head, path):
        h = head[:256].lstrip(b"\xef\xbb\xbf \t\r\n")
        if h.startswith((b"StartFontMetrics", b"StartMasterFontMetrics", b"StartCompFontMetrics")):
            return 1.0
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        text, enc = decode_text(data)
        a = parse_afm(text)
        for p in a.pop("problems"):
            rep.warn(p)
        st = afm_stats(a)
        h = a["header"]
        kind = {"FontMetrics": "AFM", "MasterFontMetrics": "AMFM (multiple master)",
                "CompFontMetrics": "ACFM (composite)"}.get(a["kind"], "unknown")
        s = {"kind": f"{kind} font metrics", "afm_version": a["version"], "text_encoding": enc}
        for k, lab in (("FontName", "font_name"), ("FullName", "full_name"), ("FamilyName", "family"),
                       ("Weight", "weight"), ("Version", "version"), ("Notice", "notice"),
                       ("EncodingScheme", "encoding_scheme"), ("CharacterSet", "character_set"),
                       ("FontBBox", "font_bbox"), ("ItalicAngle", "italic_angle"), ("IsFixedPitch", "fixed_pitch"),
                       ("CapHeight", "cap_height"), ("XHeight", "x_height"), ("Ascender", "ascender"),
                       ("Descender", "descender")):
            if h.get(k) is not None:
                s[lab] = h[k]
        s.update(st)
        if a.get("glyphs_declared") is not None:
            s["glyphs_declared"] = a["glyphs_declared"]
        if a["unknown_keys"]:
            s["unknown_keys"] = a["unknown_keys"]
        if a["blocks"]:
            s["blocks"] = [b["block"] for b in a["blocks"]]
        rep.summary.update(s)
        rep.data.update({"afm": {k: v for k, v in a.items() if k not in ("glyphs", "kerning", "composites")},
                         "glyphs": {"stats": st,
                                    "units": "1/1000 em (character space), y up; code -1 = unencoded; width = WX "
                                             "(or W0X / W x); bbox = llx lly urx ury; unicode = guess from the glyph name",
                                    "list": a["glyphs"]},
                         "kerning": a["kerning"], "composites": a["composites"]})
        if not a["unparsed_lines"]:
            rep.data["afm"].pop("unparsed_lines")
        else:
            rep.unparsed.extend(f"line {u['line']}: {u['text']}" for u in a["unparsed_lines"])
        rows = [{"key": "Start" + (a["kind"] or "?"), "value": a["version"] or ""}]
        rows += [{"key": k, "value": _fmt(v)[:300]} for k, v in h.items()]
        rows += [{"key": "Comment", "value": c[:300]} for c in a["comments"]]
        rep.markdown_sections.append(("Font metrics header", table(rows, opts)))
        if a["directions"]:
            rep.markdown_sections.append(("Writing directions", table(
                [{k: _fmt(v) for k, v in d.items()} for d in a["directions"]], opts)))
        gl = []
        for r in a["glyphs"]:
            row = {"code": r.get("code", ""), "name": r.get("name", ""), "char": r.get("unicode", ""),
                   "width": r.get("width", ""), "bbox": _fmt(r["bbox"]) if "bbox" in r else ""}
            for k in ("W1X", "WY", "W0Y", "W1Y", "W", "W0", "W1", "VV"):
                if k in r:
                    row[k] = _fmt(r[k])
            if r.get("ligatures"):
                row["ligatures"] = ", ".join(f"{x['successor']}→{x['ligature']}" for x in r["ligatures"])
            gl.append(row)
        if gl:
            rep.markdown_sections.append((f"Glyph metrics ({len(gl)})", table(gl, opts)))
        kp = a["kerning"]["pairs"]
        if a["kerning"]["tracks"]:
            rep.markdown_sections.append(("Track kerning", table(a["kerning"]["tracks"], opts)))
        if kp:
            rep.markdown_sections.append((f"Kern pairs ({len(kp)})", table(
                [{"left": p["left"], "right": p["right"], "x": p.get("x", ""), "y": p.get("y", ""),
                  "type": p["type"], "set": p["set"]} for p in kp], opts)))
        if a["composites"]:
            rep.markdown_sections.append(("Composites", table(
                [{"name": c["name"], "parts": ", ".join(f"{p['glyph']} ({_fmt(p['dx'])},{_fmt(p['dy'])})"
                                                        for p in c["parts"])} for c in a["composites"]], opts)))
        for b in a["blocks"]:
            rep.markdown_sections.append((f"Block {b['block']} {b['args']}".strip(), table(
                [{"key": k, "value": v[:300]} for k, v in b["entries"]] or [{"key": "", "value": "(empty)"}], opts)))
        rep._md_skip_full = True
        return rep


register(AFMConverter)

# ---------------------------------------------------------------------------------------------------------------- PFM

PFMHEADER = struct.Struct("<HI60s7H3BHB2HB2H4BH4I")
PFMHEADER_FIELDS = ("dfVersion", "dfSize", "dfCopyright", "dfType", "dfPoints", "dfVertRes", "dfHorizRes", "dfAscent",
                    "dfInternalLeading", "dfExternalLeading", "dfItalic", "dfUnderline", "dfStrikeOut", "dfWeight",
                    "dfCharSet", "dfPixWidth", "dfPixHeight", "dfPitchAndFamily", "dfAvgWidth", "dfMaxWidth",
                    "dfFirstChar", "dfLastChar", "dfDefaultChar", "dfBreakChar", "dfWidthBytes", "dfDevice", "dfFace",
                    "dfBitsPointer", "dfBitsOffset")
PFMEXT = struct.Struct("<H7I")
PFMEXT_FIELDS = ("dfSizeFields", "dfExtMetricsOffset", "dfExtentTable", "dfOriginTable", "dfPairKernTable",
                 "dfTrackKernTable", "dfDriverInfo", "dfReserved")
ETM_FIELDS = ("etmSize", "etmPointSize", "etmOrientation", "etmMasterHeight", "etmMinScale", "etmMaxScale",
              "etmMasterUnits", "etmCapHeight", "etmXHeight", "etmLowerCaseAscent", "etmLowerCaseDescent", "etmSlant",
              "etmSuperScript", "etmSubScript", "etmSuperScriptSize", "etmSubScriptSize", "etmUnderlineOffset",
              "etmUnderlineWidth", "etmDoubleUpperUnderlineOffset", "etmDoubleLowerUnderlineOffset",
              "etmDoubleUpperUnderlineWidth", "etmDoubleLowerUnderlineWidth", "etmStrikeOutOffset",
              "etmStrikeOutWidth", "etmKernPairs", "etmKernTracks")
ETM_UNSIGNED = {"etmSize", "etmKernPairs", "etmKernTracks"}
CHARSETS = {0: "ANSI", 1: "DEFAULT", 2: "SYMBOL", 77: "MAC", 128: "SHIFTJIS", 129: "HANGUL", 130: "JOHAB",
            134: "GB2312", 136: "CHINESEBIG5", 161: "GREEK", 162: "TURKISH", 163: "VIETNAMESE", 177: "HEBREW",
            178: "ARABIC", 186: "BALTIC", 204: "RUSSIAN", 222: "THAI", 238: "EASTEUROPE", 255: "OEM"}
CHARSET_CODEPAGE = {0: "cp1252", 161: "cp1253", 162: "cp1254", 163: "cp1258", 177: "cp1255", 178: "cp1256",
                    186: "cp1257", 204: "cp1251", 238: "cp1250", 222: "cp874", 255: "cp437"}
FAMILIES = {0: "FF_DONTCARE", 1: "FF_ROMAN", 2: "FF_SWISS", 3: "FF_MODERN", 4: "FF_SCRIPT", 5: "FF_DECORATIVE"}


def _cstr(data, off, cov, label, limit=256):
    if not off:
        return None
    if off >= len(data):
        raise ValueError(f"{label} offset {off} past end of file ({len(data)})")
    end = data.find(b"\0", off, off + limit)
    if end < 0:
        end = min(len(data), off + limit)
        term = 0
    else:
        term = 1
    cov.mark(off, end - off + term, label)
    return data[off:end].decode("latin-1")


def pfm_sniff(head: bytes, size: int | None = None) -> float:
    if len(head) < PFMHEADER.size + PFMEXT.size:
        return 0.0
    ver, dsize = struct.unpack_from("<HI", head)
    if ver not in (0x100, 0x200, 0x300):
        return 0.0
    wb = struct.unpack_from("<H", head, 99)[0]
    eo = PFMHEADER.size + wb
    if eo + 2 > len(head) or struct.unpack_from("<H", head, eo)[0] != PFMEXT.size:
        return 0.0
    if size is not None and dsize != size:
        return 0.45
    return 0.9


def parse_pfm(data: bytes, warn) -> tuple[dict, Coverage]:
    cov = Coverage(len(data))
    if len(data) < PFMHEADER.size:
        raise ValueError(f"file shorter than the 117-byte PFMHEADER ({len(data)} bytes)")
    h = dict(zip(PFMHEADER_FIELDS, PFMHEADER.unpack_from(data)))
    cov.mark(0, PFMHEADER.size, "PFMHEADER")
    h["dfCopyright"] = h["dfCopyright"].split(b"\0")[0].decode("latin-1").rstrip()
    out = {"header": h}
    if h["dfVersion"] not in (0x100, 0x200, 0x300):
        warn(f"unusual dfVersion 0x{h['dfVersion']:x}")
    if h["dfSize"] != len(data):
        warn(f"dfSize {h['dfSize']} != file length {len(data)}")
    dec = {"version": f"{h['dfVersion'] >> 8}.{h['dfVersion'] & 0xff:02x}",
           "type": {"vector": bool(h["dfType"] & 1), "device_font": bool(h["dfType"] & 0x80),
                    "raw": h["dfType"]},
           "charset": CHARSETS.get(h["dfCharSet"], f"unknown ({h['dfCharSet']})"),
           "pitch": "variable" if h["dfPitchAndFamily"] & 1 else "fixed",
           "family": FAMILIES.get(h["dfPitchAndFamily"] >> 4, f"unknown ({h['dfPitchAndFamily'] >> 4})"),
           "italic": bool(h["dfItalic"]), "underline": bool(h["dfUnderline"]), "strikeout": bool(h["dfStrikeOut"])}
    out["decoded"] = dec
    first, last = h["dfFirstChar"], h["dfLastChar"]
    if last < first:
        warn(f"dfLastChar {last} < dfFirstChar {first}")
    n = max(0, last - first + 1)
    if h["dfWidthBytes"]:
        wt = data[PFMHEADER.size:PFMHEADER.size + h["dfWidthBytes"]]
        cov.mark(PFMHEADER.size, len(wt), "width table")
        out["width_table"] = list(struct.unpack_from(f"<{len(wt) // 2}H", wt))
        if len(wt) < h["dfWidthBytes"]:
            warn("width table truncated")
    eo = PFMHEADER.size + h["dfWidthBytes"]
    if eo + PFMEXT.size > len(data):
        warn("PFMEXTENSION missing or truncated")
        return out, cov
    e = dict(zip(PFMEXT_FIELDS, PFMEXT.unpack_from(data, eo)))
    cov.mark(eo, PFMEXT.size, "PFMEXTENSION")
    out["extension"] = e
    if e["dfSizeFields"] != PFMEXT.size:
        warn(f"dfSizeFields {e['dfSizeFields']} (expected 30)")
    for k, label in (("dfDevice", "device name"), ("dfFace", "face name")):
        try:
            out[label.replace(" ", "_")] = _cstr(data, h[k], cov, label)
        except ValueError as ex:
            warn(str(ex))
    try:
        out["postscript_name"] = _cstr(data, e["dfDriverInfo"], cov, "driver info (PostScript name)")
    except ValueError as ex:
        warn(str(ex))
    etm = None
    o = e["dfExtMetricsOffset"]
    if o:
        if o + 2 > len(data):
            warn(f"EXTTEXTMETRIC offset {o} past end of file")
        else:
            size = struct.unpack_from("<H", data, o)[0]
            nf = min(len(ETM_FIELDS), max(1, size // 2), (len(data) - o) // 2)
            if size != 52:
                warn(f"etmSize {size} (expected 52)")
            vals = struct.unpack_from(f"<{nf}h", data, o)
            etm = {}
            for k, v in zip(ETM_FIELDS, vals):
                etm[k] = v & 0xFFFF if k in ETM_UNSIGNED else v
            cov.mark(o, nf * 2, "EXTTEXTMETRIC")
            if nf < len(ETM_FIELDS):
                warn(f"EXTTEXTMETRIC has only {nf} fields")
            out["exttextmetric"] = etm
    o = e["dfExtentTable"]
    if o:
        avail = max(0, (len(data) - o) // 2)
        cnt = min(n, avail)
        if cnt < n:
            warn(f"extent table truncated: {cnt} of {n} widths")
        ws = struct.unpack_from(f"<{cnt}H", data, o) if cnt else ()
        cov.mark(o, cnt * 2, "extent table")
        cp = CHARSET_CODEPAGE.get(h["dfCharSet"])
        rows = []
        for i, w in enumerate(ws):
            c = first + i
            r = {"code": c, "width": w}
            if cp and c >= 32:
                try:
                    ch = bytes([c]).decode(cp)
                    if ch.isprintable():
                        r["char"] = ch
                except UnicodeDecodeError:
                    pass
            rows.append(r)
        out["widths"] = rows
    if e["dfOriginTable"]:
        o = e["dfOriginTable"]
        cnt = min(n, max(0, (len(data) - o) // 2))
        out["origin_table"] = list(struct.unpack_from(f"<{cnt}h", data, o)) if cnt else []
        cov.mark(o, cnt * 2, "origin table")
        warn("dfOriginTable set (should be 0 in PFM files)")

    def counted(off, rec, expect, label):
        """Table with or without the leading WORD count real files carry -> (count, data start)."""
        if off + 2 <= len(data):
            c = struct.unpack_from("<H", data, off)[0]
            if (expect is None or c == expect) and off + 2 + c * rec <= len(data):
                cov.mark(off, 2, f"{label} count")
                return c, off + 2, True
        if expect is None:
            warn(f"{label}: no usable count")
            return 0, off, False
        return expect, off, False

    exp_pairs = etm.get("etmKernPairs") if etm else None
    o = e["dfPairKernTable"]
    if o:
        c, p, pref = counted(o, 4, exp_pairs, "pair kern table")
        avail = max(0, (len(data) - p) // 4)
        if c > avail:
            warn(f"pair kern table truncated: {avail} of {c} pairs")
            c = avail
        out["pair_kern_count_word"] = pref
        pairs = []
        for i in range(c):
            a, b, amt = struct.unpack_from("<BBh", data, p + 4 * i)
            pairs.append({"left": a, "right": b, "x": amt})
        cov.mark(p, 4 * c, "pair kern table")
        out["kern_pairs"] = pairs
    elif exp_pairs:
        warn(f"etmKernPairs {exp_pairs} but no pair kern table")
    exp_tr = etm.get("etmKernTracks") if etm else None
    o = e["dfTrackKernTable"]
    if o:
        c, p, pref = counted(o, 10, exp_tr, "track kern table")
        avail = max(0, (len(data) - p) // 10)
        if c > avail:
            warn(f"track kern table truncated: {avail} of {c} tracks")
            c = avail
        out["track_kern_count_word"] = pref
        tracks = []
        for i in range(c):
            v = struct.unpack_from("<5h", data, p + 10 * i)
            tracks.append(dict(zip(("degree", "min_size", "min_amount", "max_size", "max_amount"), v)))
        cov.mark(p, 10 * c, "track kern table")
        out["track_kerns"] = tracks
    if h["dfBitsOffset"] or h["dfBitsPointer"]:
        dec["bits_note"] = "dfBitsPointer / dfBitsOffset are nonzero (unused by PFM files)"
    return out, cov


class PFMConverter:
    id = "font_pfm"
    name = "Windows Printer Font Metrics (PFM)"
    extensions = (".pfm",)
    description = ("PFMHEADER (version, size, copyright, type, points, resolutions, ascent, leading, italic/underline/"
                   "strikeout, weight, charset, pixel size, pitch & family, avg/max width, first/last/default/break "
                   "char, offsets), width table, PFMEXTENSION, device / face names, EXTTEXTMETRIC, extent table "
                   "(per-code widths, chars via the charset code page), pair + track kerning, PostScript font name; "
                   "unexplained bytes kept raw.")

    def sniff(self, head, path):
        return pfm_sniff(head, len(head) if len(head) < 65536 else None)

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            p, cov = parse_pfm(data, rep.warn)
        except (ValueError, struct.error) as ex:
            rep.errors.append({"converter": self.id, "error": f"truncated or damaged: {ex}"})
            rep.unparsed.append(Blob(data, 0, "PFM file"))
            return rep
        h, d = p["header"], p["decoded"]
        etm = p.get("exttextmetric") or {}
        ws = [r["width"] for r in p.get("widths", [])]
        s = {"kind": "Windows PFM font metrics", "pfm_version": d["version"], "face_name": p.get("face_name"),
             "postscript_name": p.get("postscript_name"), "device": p.get("device_name"),
             "copyright": h["dfCopyright"], "weight": h["dfWeight"], "italic": d["italic"],
             "charset": d["charset"], "pitch": d["pitch"], "family": d["family"],
             "first_char": h["dfFirstChar"], "last_char": h["dfLastChar"], "ascent": h["dfAscent"],
             "avg_width": h["dfAvgWidth"], "max_width": h["dfMaxWidth"]}
        for k, lab in (("etmCapHeight", "cap_height"), ("etmXHeight", "x_height"),
                       ("etmLowerCaseDescent", "descender"), ("etmSlant", "slant")):
            if k in etm:
                s[lab] = etm[k]
        if ws:
            s.update({"widths": len(ws), "width_min": min(ws), "width_max": max(ws),
                      "width_mean": round(sum(ws) / len(ws), 3), "distinct_widths": len(set(ws))})
        s["kern_pairs"] = len(p.get("kern_pairs", []))
        s["track_kerns"] = len(p.get("track_kerns", []))
        gaps = cov.gaps()
        s["bytes_explained"] = cov.covered_bytes()
        rep.summary.update({k: v for k, v in s.items() if v is not None})
        rep.data["pfm"] = p
        for a, b in gaps:
            chunk = data[a:b]
            if chunk.strip(b"\0"):
                rep.unparsed.append(Blob(chunk, a, "bytes not referenced by any PFM structure"))
            else:
                rep.data.setdefault("zero_padding", []).append({"offset": a, "length": b - a})
        rows = [{"struct": "PFMHEADER", "field": k, "value": v} for k, v in h.items()]
        rows += [{"struct": "PFMEXTENSION", "field": k, "value": v} for k, v in p.get("extension", {}).items()]
        rows += [{"struct": "EXTTEXTMETRIC", "field": k, "value": v} for k, v in etm.items()]
        for k in ("device_name", "face_name", "postscript_name"):
            if p.get(k) is not None:
                rows.append({"struct": "string", "field": k, "value": p[k]})
        rep.markdown_sections.append(("PFM structures", table(rows, opts)))
        if p.get("widths"):
            rep.markdown_sections.append((f"Extent table ({len(ws)} widths, 1/1000 em)", table(p["widths"], opts)))
        if p.get("width_table"):
            rep.markdown_sections.append(("Width table (dfWidthBytes)", esc(" ".join(map(str, p["width_table"])))))
        if p.get("kern_pairs"):
            rep.markdown_sections.append((f"Kern pairs ({len(p['kern_pairs'])})", table(p["kern_pairs"], opts)))
        if p.get("track_kerns"):
            rep.markdown_sections.append(("Track kerning", table(p["track_kerns"], opts)))
        rep._md_skip_full = True
        return rep


register(PFMConverter)
