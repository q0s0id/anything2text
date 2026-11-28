"""Cross-check a2t.formats.fonts_afm against the Type 1 outlines and (when installed) fontTools.afmLib:

    python3 tools/crosscheck_afm.py [file.afm|dir ...]          # fontTools part needs the dev venv:
    /workspace/a2t-devvenv/bin/python tools/crosscheck_afm.py

Default corpus: every .afm in /usr/share/fonts/type1/urw-base35 + tests/samples/fonts. For each AFM with a Type 1
program next to it (same stem .t1 / .pfb / .pfa, or /usr/share/fonts/X11/Type1/<stem>.pfb) every AFM glyph is looked
up by name in the a2t Type 1 decode and compared:
  * width: AFM WX == hsbw width (Type 1 widths are integers in URW fonts);
  * bbox: AFM B == exact outline bbox (curve extrema) rounded outward (floor / ceil) - "exact" - or within 1 unit
    - "near"; otherwise the rounded control-point box is tried ("bbox_controlbox", counted as near: some URW
    glyphs carry the box of their Bezier control points); empty glyphs must have a degenerate AFM box
    (0 0 0 0 or x y x y);
  * code: AFM C == a code of that glyph in the Type 1 encoding (StandardEncoding or custom), C -1 == no code;
  * glyph sets: AFM names missing from the font and font glyphs missing from the AFM.
fontTools.afmLib (if importable) parses the same file; its chars (code, width, bbox), KPX kerning, composites and
header attributes must equal a2t's parse (parse mismatches make the exit status 1; metric differences against the
outlines are only counted and listed).
"""
import glob
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from a2t.formats import fonts_afm as A  # noqa: E402
from a2t.formats import fonts_t1 as T  # noqa: E402

try:
    from fontTools import afmLib  # noqa: E402
except ImportError:  # pragma: no cover
    afmLib = None

DEFAULT = ["/usr/share/fonts/type1/urw-base35", os.path.join(ROOT, "tests", "samples", "fonts")]


def find_program(path):
    stem = os.path.splitext(path)[0]
    for ext in (".t1", ".pfb", ".pfa"):
        if os.path.exists(stem + ext):
            return stem + ext
    alt = os.path.join("/usr/share/fonts/X11/Type1", os.path.basename(stem) + ".pfb")
    return alt if os.path.exists(alt) else None


def outline_check(a, prog, tot, notes, base):
    info, gl = T.decode_type1(open(prog, "rb").read())
    t1 = {g["name"]: g for g in gl["list"]}
    c = {"glyphs": 0, "width_same": 0, "bbox_exact": 0, "bbox_near": 0, "code_same": 0, "identical": 0,
         "bbox_controlbox": 0, "identical_or_controlbox": 0,
         "not_in_font": 0}
    for r in a["glyphs"]:
        nm = r.get("name")
        g = t1.get(nm)
        c["glyphs"] += 1
        if g is None:
            c["not_in_font"] += 1
            notes.append(f"{base}: {nm} not in {os.path.basename(prog)}")
            continue
        w_ok = g.get("width") is not None and r.get("width") == g["width"]
        bb = r.get("bbox")
        if "bbox" in g:
            x0, y0, x1, y1 = g["bbox"]
            want = [math.floor(x0 + 1e-6), math.floor(y0 + 1e-6), math.ceil(x1 - 1e-6), math.ceil(y1 - 1e-6)]
            exact = bb == want
            near = bb is not None and all(abs(p - q) <= 1 for p, q in zip(bb, g["bbox"]))
            if not near and g.get("outline"):    # some AFM writers use the control-point box
                pts = [tuple(map(float, t.lstrip("~").split(","))) for t in g["outline"].replace("|", " ").split()]
                cb = [math.floor(min(p[0] for p in pts) + 1e-6), math.floor(min(p[1] for p in pts) + 1e-6),
                      math.ceil(max(p[0] for p in pts) - 1e-6), math.ceil(max(p[1] for p in pts) - 1e-6)]
                if bb == cb:
                    c["bbox_controlbox"] += 1
                    near = True
        else:   # empty glyph: AFM writes 0 0 0 0 or a degenerate box at the side bearing point
            exact = near = bb is None or (bb[0] == bb[2] and bb[1] == bb[3])
        code = r.get("code")
        codes = g.get("codes", [])
        code_ok = (code == -1 and not codes) or (code in codes) or (code == -1 and info["encoding"]["type"] != "custom"
                                                                     and not codes)
        c["width_same"] += w_ok
        c["bbox_exact"] += exact
        c["bbox_near"] += near
        c["code_same"] += code_ok
        c["identical"] += w_ok and exact and code_ok
        c["identical_or_controlbox"] += w_ok and near and code_ok
        if not (w_ok and near and code_ok):
            notes.append(f"{base}: {nm} width {r.get('width')}/{g.get('width')} bbox {bb}/{g.get('bbox')} "
                         f"code {code}/{codes}")
    afm_names = {r.get("name") for r in a["glyphs"]}
    c["font_only"] = sum(1 for n in t1 if n not in afm_names and n != ".notdef")
    for k, v in c.items():
        tot[k] = tot.get(k, 0) + v
    return c


def fonttools_check(path, a, errs):
    f = afmLib.AFM(path)
    mine = {r["name"]: (r.get("code"), r.get("width"), tuple(r["bbox"]) if "bbox" in r else None)
            for r in a["glyphs"] if "name" in r}
    theirs = {k: (v[0], v[1], tuple(v[2])) for k, v in f._chars.items()}
    if mine != theirs:
        diff = [k for k in set(mine) | set(theirs) if mine.get(k) != theirs.get(k)][:5]
        errs.append(f"{path}: chars differ from fontTools ({diff})")
    kp = {(p["left"], p["right"]): p["x"] for p in a["kerning"]["pairs"] if p["type"] == "KPX"}
    if kp != dict(f._kerning):
        errs.append(f"{path}: KPX kerning differs from fontTools ({len(kp)} vs {len(f._kerning)})")
    comps = {c["name"]: [(p["glyph"], p["dx"], p["dy"]) for p in c["parts"]] for c in a["composites"]}
    ftc = {k: [tuple(x) for x in v] for k, v in getattr(f, "_composites", {}).items()}
    if comps != ftc:
        errs.append(f"{path}: composites differ from fontTools")
    for k, v in f._attrs.items():
        m = a["header"].get(k)
        if isinstance(m, bool):
            m = "true" if m else "false"
        if isinstance(m, list):
            m = tuple(m)
        if isinstance(v, str) and not isinstance(m, str) and m is not None:
            m = str(m) if str(m) == v else m
            try:
                if float(v) == float(m):
                    m = v
            except (TypeError, ValueError):
                pass
        if m != v:
            errs.append(f"{path}: header {k} {m!r} != fontTools {v!r}")
    return len(theirs), len(kp)


def main(args):
    paths = []
    for p in args or DEFAULT:
        if os.path.isdir(p):
            paths += sorted(glob.glob(os.path.join(p, "*.afm")))
        elif os.path.exists(p):
            paths.append(p)
    errs, notes, tot = [], [], {}
    ft_fonts = ft_chars = ft_kern = 0
    for path in paths:
        base = os.path.basename(path)
        text, _ = A.decode_text(open(path, "rb").read())
        a = A.parse_afm(text)
        if a["problems"]:
            notes.extend(f"{base}: {p}" for p in a["problems"])
        prog = find_program(path)
        if prog:
            c = outline_check(a, prog, tot, notes, base)
            tot["fonts"] = tot.get("fonts", 0) + 1
            print(f"{base} vs {os.path.basename(prog)}: {c}")
        if afmLib is not None:
            try:
                nc, nk = fonttools_check(path, a, errs)
                ft_fonts += 1
                ft_chars += nc
                ft_kern += nk
            except Exception as ex:  # fontTools rejects some valid AFM keywords (KPH, W0X ...)
                notes.append(f"{base}: fontTools.afmLib could not parse: {type(ex).__name__}: {ex}")
    for n in notes[:60]:
        print("note:", n)
    if len(notes) > 60:
        print(f"note: ... {len(notes) - 60} more")
    print("OUTLINES", tot)
    if afmLib is not None:
        print(f"FONTTOOLS {ft_fonts} AFM files, {ft_chars} glyphs, {ft_kern} KPX pairs parsed identically"
              if not errs else f"FONTTOOLS mismatches: {len(errs)}")
    else:
        print("FONTTOOLS not installed (skipped)")
    for e in errs:
        print("MISMATCH", e)
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
