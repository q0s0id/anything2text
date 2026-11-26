"""Cross-check a2t.formats.fonts_t1 (Type 1 parser + charstring interpreter) against fontTools - run with the dev venv:

    /workspace/a2t-devvenv/bin/python tools/crosscheck_type1.py [font.pfb|font.pfa|font.t1|dir ...]

Default corpus: every .pfb / .pfa / .t1 under /usr/share (fonts, X11 Type1, sand-box stock fonts) + tests/samples/fonts.
fontTools.t1Lib parses the font (its own eexec / charstring decryption and PostScript interpreter); per glyph the
contour segments (moveTo / lineTo / curveTo, via T1CharString.draw + RecordingPen; lone moveTo contours dropped, as
a2t does) must be equal, the hsbw width must equal T1CharString.width, seac accents must be the same components
(fontTools: accent offset adx + sbx - asb), a2t's bbox must equal fontTools' BoundsPen bounds of the same contours
within 0.01 units, and FontName / FontMatrix / FontBBox / Encoding / glyph names must agree.
Private values written with the URW `systemdict /internaldict known ... {pop [..]} if` idiom: fontTools takes the
fallback array, a2t lists both (`StemSnapH` full, `StemSnapH_fallback`).
Prints mismatches and "OK <n fonts>, <m glyphs>"; exits 1 on any.
"""
import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from fontTools.pens.boundsPen import BoundsPen  # noqa: E402
from fontTools.pens.recordingPen import RecordingPen  # noqa: E402
from fontTools.t1Lib import T1Font  # noqa: E402

from a2t.formats import fonts_t1 as T  # noqa: E402
from a2t.formats.cff_data import STANDARD_ENCODING  # noqa: E402

EXTS = (".pfb", ".pfa", ".t1")
SKIPPED = []


def ft_contours(rec):
    out, cur = [], None
    for op, args in rec:
        if op == "moveTo":
            if cur is not None and len(cur) > 1:
                out.append(cur)
            cur = [("M", tuple(args[0]))]
        elif op == "lineTo":
            cur.append(("L", tuple(args[0])))
        elif op == "curveTo":
            cur.append(("C",) + tuple(tuple(a) for a in args))
        elif op in ("closePath", "endPath"):
            if cur is not None and len(cur) > 1:
                out.append(cur)
            cur = None
    if cur is not None and len(cur) > 1:
        out.append(cur)
    return out


def norm(cons):
    return [[(s[0],) + tuple((round(p[0], 4), round(p[1], 4)) for p in s[1:]) for s in c] for c in cons]


def check(path, errs):
    base = os.path.basename(path)
    data = open(path, "rb").read()
    info, res = T.decode_type1(data)
    f = T1Font(path)
    f.parse()
    fd = f.font
    if info["font_name"] != fd.get("FontName"):
        errs.append(f"{base}: FontName {info['font_name']} != {fd.get('FontName')}")
    for k in ("FontMatrix", "FontBBox"):
        if [round(x, 6) for x in info["font_dict"].get(k, [])] != [round(x, 6) for x in fd.get(k, [])]:
            errs.append(f"{base}: {k} {info['font_dict'].get(k)} != {fd.get(k)}")
    enc = fd.get("Encoding")
    if isinstance(enc, list):
        theirs = {i: n for i, n in enumerate(enc) if n != ".notdef"}
        if info["encoding"]["type"] == "StandardEncoding":
            mine = {i: n for i, n in enumerate(STANDARD_ENCODING) if n != ".notdef"}
        else:
            mine = {int(k): v for k, v in info["encoding"].get("map", {}).items() if v != ".notdef"}
        if mine != theirs:
            errs.append(f"{base}: encoding differs ({len(mine)} vs {len(theirs)} codes)")
    cs = fd["CharStrings"]
    recs = {r["name"]: r for r in res["list"]}
    if list(recs) != list(cs.keys()):
        errs.append(f"{base}: glyph names/order differ ({len(recs)} vs {len(cs)})")
    pr = fd["Private"]
    for k in ("BlueValues", "OtherBlues", "StdHW", "StdVW", "StemSnapH", "StemSnapV", "BlueScale", "lenIV"):
        want = list(pr[k]) if isinstance(pr.get(k), (list, tuple)) else pr.get(k)
        if k in pr and want not in (info["private"].get(k), info["private"].get(k + "_fallback")):
            errs.append(f"{base}: Private {k} {info['private'].get(k)} != {pr[k]}")
    n = 0
    for name, t in cs.items():
        r = recs.get(name)
        if r is None:
            continue
        if "problem" in r:
            errs.append(f"{base} {name}: a2t problem {r['problem']}")
            continue
        if r.get("sbw"):                # fontTools ignores sbw (no sidebearing point, width 0): unit-tested instead
            SKIPPED.append(f"{base} {name}")
            continue
        rp = RecordingPen()
        t.draw(rp)
        comps = [(a[0], a[1][4], a[1][5]) for op, a in rp.value if op == "addComponent"]
        theirs = ft_contours(rp.value)
        cons = _contours_from_record(r)
        if norm(theirs) != norm(cons):
            errs.append(f"{base} {name}: contours differ")
        if abs(t.width - r.get("width", 0)) > 1e-6:
            errs.append(f"{base} {name}: width {r.get('width')} != {t.width}")
        if comps != [(c["glyph_name"], c["dx"], c["dy"]) for c in r.get("components", [])]:
            errs.append(f"{base} {name}: components {r.get('components')} != {comps}")
        if not comps:
            bp = BoundsPen(None)
            for c in theirs:
                bp.moveTo(c[0][1])
                for seg in c[1:]:
                    bp.lineTo(seg[1]) if seg[0] == "L" else bp.curveTo(*seg[1:])
                bp.closePath()
            if (bp.bounds is None) != (r.get("bbox") is None) or (bp.bounds and any(abs(a - b) > 0.01 for a, b in zip(bp.bounds, r["bbox"]))):
                errs.append(f"{base} {name}: bbox {r.get('bbox')} != {bp.bounds}")
        n += 1
    return n


def _contours_from_record(r):
    """Rebuild contours from a2t's lossless outline string ('x,y' on-curve, '~x,y' cubic controls)."""
    out = []
    if not r.get("outline"):
        return out
    num = lambda s: float(s)
    for part in r["outline"].split(" | "):
        pts = part.split(" ")
        x, y = map(num, pts[0].split(","))
        c = [("M", (x, y))]
        i = 1
        while i < len(pts):
            if pts[i].startswith("~"):
                p1 = tuple(map(num, pts[i][1:].split(",")))
                p2 = tuple(map(num, pts[i + 1][1:].split(",")))
                p3 = tuple(map(num, pts[i + 2].split(",")))
                c.append(("C", p1, p2, p3))
                i += 3
            else:
                c.append(("L", tuple(map(num, pts[i].split(",")))))
                i += 1
        out.append(c)
    return out


def main(argv):
    paths = []
    for a in argv or ["/usr/share", os.path.join(ROOT, "tests", "samples", "fonts")]:
        if os.path.isdir(a):
            for e in EXTS:
                paths += sorted(glob.glob(os.path.join(a, "**", "*" + e), recursive=True))
        else:
            paths.append(a)
    errs, nf, ng = [], 0, 0
    for p in paths:
        try:
            k = check(p, errs)
        except Exception as ex:
            errs.append(f"{os.path.basename(p)}: {type(ex).__name__}: {ex}")
            continue
        nf += 1
        ng += k
    for e in errs[:200]:
        print("MISMATCH", e)
    if SKIPPED:
        print(f"{len(SKIPPED)} glyphs skipped (sbw, which fontTools does not implement): {', '.join(SKIPPED[:10])}")
    print(f"{'FAIL' if errs else 'OK'} {nf} Type 1 fonts, {ng} glyphs ({len(errs)} mismatches)")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
