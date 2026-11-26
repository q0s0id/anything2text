"""Cross-check a2t.formats.fonts_cff (CFF Type 2 charstring interpreter) against fontTools - run with the dev venv:

    /workspace/a2t-devvenv/bin/python tools/crosscheck_cff.py [font.otf|dir ...]

Default corpus: every .otf with a 'CFF ' table and every bare .cff under /usr/share/fonts (+ tests/samples/fonts). Per glyph the
contour segments (moveTo / lineTo / curveTo / closePath, via fontTools RecordingPen; lone moveTo contours dropped,
as a2t does) must be equal, the charstring width must equal fontTools' T2CharString.width, seac accents must be the
same components, and a2t's bbox must equal fontTools' BoundsPen bounds of those contours (curve extrema) within 0.01 units.
Prints mismatches and "OK <n fonts>, <m glyphs>"; exits 1 on any.
"""
import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from fontTools.pens.boundsPen import BoundsPen  # noqa: E402
from fontTools.pens.recordingPen import RecordingPen  # noqa: E402
from fontTools.ttLib import TTFont  # noqa: E402

from a2t.formats import fonts_cff as C  # noqa: E402


def ft_contours(rec):
    out, cur = [], None
    for op, args in rec:
        if op == "moveTo":
            cur = [("M", tuple(args[0]))]
        elif op == "lineTo":
            cur.append(("L", tuple(args[0])))
        elif op == "curveTo":
            cur.append(("C",) + tuple(tuple(a) for a in args))
        elif op in ("closePath", "endPath"):
            if cur is not None and len(cur) > 1:
                out.append(cur)
            cur = None
        elif op == "addComponent":
            pass
    return out


def norm(cons):
    return [[(s[0],) + tuple((round(p[0], 4), round(p[1], 4)) for p in s[1:]) for s in c] for c in cons]


SKIPPED = []


def check(path, errs, limit=None):
    if path.lower().endswith(".cff"):                 # bare CFF file (raw table)
        from io import BytesIO
        from fontTools.cffLib import CFFFontSet
        raw = open(path, "rb").read()
        cff = CFFFontSet()
        cff.decompile(BytesIO(raw), None)
    else:
        f = TTFont(path, lazy=True)
        if "CFF " not in f:
            return 0
        raw = f.reader["CFF "]
        cff = f["CFF "].cff
    top = cff.topDictIndex[0]
    order = top.charset
    keep = {}
    info, res, names = C.decode_cff(raw, keep=keep)
    if names != list(order):
        errs.append(f"{os.path.basename(path)}: charset names differ")
    cs = top.CharStrings
    n = 0
    base = os.path.basename(path)
    for gid, name in enumerate(order[:limit]):
        r = res["list"][gid]
        if "problem" in r:
            errs.append(f"{base} {name}: a2t problem {r['problem']}")
            continue
        t = cs[name]
        rp = RecordingPen()
        try:
            t.draw(rp)
        except NotImplementedError:   # fontTools has no arithmetic/storage operators (a2t tests cover them)
            SKIPPED.append(f"{base} {name}")
            continue
        comps = [(a[0], a[1][4], a[1][5]) for op, a in rp.value if op == "addComponent"]
        mine = keep[gid]
        if norm(ft_contours(rp.value)) != norm(mine.contours):
            errs.append(f"{base} {name}: contours differ")
        if abs(t.width - mine.width) > 1e-6:
            errs.append(f"{base} {name}: width {mine.width} != {t.width}")
        if comps != [(c["glyph_name"], c["dx"], c["dy"]) for c in r.get("components", [])]:
            errs.append(f"{base} {name}: components {r.get('components')} != {comps}")
        if not comps:
            bp = BoundsPen(None)   # replay without lone moveTo contours (fontTools' BoundsPen counts their point)
            for c in ft_contours(rp.value):
                bp.moveTo(c[0][1])
                for seg in c[1:]:
                    bp.lineTo(seg[1]) if seg[0] == "L" else bp.curveTo(*seg[1:])
                bp.closePath()
            if (bp.bounds is None) != (r.get("bbox") is None) or (bp.bounds and any(abs(a - b) > 0.01 for a, b in zip(bp.bounds, r["bbox"]))):
                errs.append(f"{base} {name}: bbox {r.get('bbox')} != {bp.bounds}")
        n += 1
    return n


def main(argv):
    paths = []
    for a in argv or ["/usr/share/fonts", os.path.join(ROOT, "tests", "samples", "fonts")]:
        paths += sorted(glob.glob(os.path.join(a, "**", "*.otf"), recursive=True) +
                        glob.glob(os.path.join(a, "**", "*.cff"), recursive=True)) if os.path.isdir(a) else [a]
    errs, nf, ng = [], 0, 0
    for p in paths:
        try:
            k = check(p, errs)
        except Exception as ex:
            errs.append(f"{os.path.basename(p)}: {type(ex).__name__}: {ex}")
            continue
        if k:
            nf += 1
            ng += k
    for e in errs[:200]:
        print("MISMATCH", e)
    if SKIPPED:
        print(f"{len(SKIPPED)} glyphs skipped (fontTools cannot draw arithmetic operators): {', '.join(SKIPPED[:10])}")
    print(f"{'FAIL' if errs else 'OK'} {nf} CFF fonts, {ng} glyphs ({len(errs)} mismatches)")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
