"""Cross-check the WOFF2 glyf/loca/hmtx transform reversal and the glyf/loca/hmtx glyph decoder (a2t.formats.fonts_glyf)
against fontTools - run with the dev venv python:

    /workspace/a2t-devvenv/bin/python tools/crosscheck_woff2.py [--quick] [font.ttf|font.woff2|dir ...]

Default corpus: every TrueType-outline .ttf under /usr/share/fonts + /usr/share/sand-box-stock-fonts (glyf fonts
only; CFF skipped) plus the tests/samples/fonts glyf samples. For each .ttf:
  (1) fontTools compresses it twice (glyf/loca transform; glyf/loca + hmtx transform);
  (2) a2t output for the .ttf and both .woff2 must be identical (all decoded data incl. every glyph record, summary)
      except head.flags bit 11 + checkSumAdjustment, which the WOFF2 encoder changes;
  (3) every glyph compiled by fontTools from a2t's reconstructed glyf/loca (raw_tables) must equal the same
      glyph compiled from the original TTF (byte-identical after normalisation); reconstructed hmtx must equal
      the original hmtx bytes; raw-byte equality with fontTools' own WOFF2 decode (TTFont(woff2) -> save) is
      counted for information only (fontTools re-packs flags/coordinates and padding its own way);
      with node + wawoff2 (google/woff2 compiled to wasm, see tools/woff2_ref_decompress.js) the reconstructed
      glyf/loca/hmtx must equal the reference decoder's tables byte for byte;
  (4) a2t's glyph records for the .ttf must equal fontTools' glyph data (endPts, coordinates, on-curve flags,
      OVERLAP_SIMPLE, bbox, instruction length, components with offsets/anchors/transforms/flags, advance/lsb).
For given .woff2 files (real web fonts) checks (3) against fontTools' decode and (4) against fontTools' reading.
Prints mismatches and "OK <n fonts>"; exits 1 on any.
"""
import glob
import io
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from fontTools.ttLib import TTFont, woff2 as W2  # noqa: E402
from a2t import convert_bytes, Options  # noqa: E402
from a2t.core import jsonable  # noqa: E402

FLAG_NAMES = {0x4: "ROUND_XY_TO_GRID", 0x200: "USE_MY_METRICS", 0x400: "OVERLAP_COMPOUND",
              0x800: "SCALED_COMPONENT_OFFSET", 0x1000: "UNSCALED_COMPONENT_OFFSET"}


STATS = {"glyf_bytes_vs_fonttools": {True: 0, False: 0}, "glyphs_compared": 0, "ref_compared": 0, "ref_overlap": 0}


def conv(data, name):
    return convert_bytes(data, name)


def norm(r):
    d = {k: v for k, v in r.data.items() if k not in ("woff2", "woff", "table_directory", "file", "raw_tables", "sfnt_version")}
    d = jsonable(d, Options())
    if "head" in d:
        # the WOFF2 encoder sets flags bit 11, rewrites checkSumAdjustment and may switch to long loca (4-byte glyph
        # padding can overflow a short loca): those head fields legitimately differ
        d["head"] = dict(d["head"], flags=d["head"]["flags"] & ~0x800, checkSumAdjustment=None, indexToLocFormat=None)
    s = {k: v for k, v in r.summary.items() if k not in ("kind", "tables")}
    return d, s


def f2(v):
    return round(v, 6)


def ft_records(font):
    """fontTools view of every glyph in a2t's record shape."""
    gs, order = font["glyf"], font.getGlyphOrder()
    hm = font["hmtx"].metrics if "hmtx" in font else {}
    out = []
    for gid, nm in enumerate(order):
        g = gs[nm]
        r = {"gid": gid}
        if nm in hm:
            r["advance"], r["lsb"] = hm[nm]
        if g.numberOfContours == 0:
            r["empty"] = True
        elif g.isComposite():
            comps = []
            for c in g.components:
                cg = order.index(c.glyphName) if False else font.getGlyphID(c.glyphName)
                d = {"glyph": cg}
                if hasattr(c, "firstPt"):
                    d["anchor_points"] = [c.firstPt, c.secondPt]
                else:
                    d["dx"], d["dy"] = c.x, c.y
                if hasattr(c, "transform"):  # fontTools drops the scale-kind flag bits: compare as 2x2 matrices
                    (a, b), (cc, dd) = c.transform
                    d["matrix"] = [f2(a), f2(b), f2(cc), f2(dd)]
                fl = [n for b_, n in FLAG_NAMES.items() if c.flags & b_]
                if fl:
                    d["flags"] = fl
                comps.append(d)
            r.update({"contours": -1, "bbox": [g.xMin, g.yMin, g.xMax, g.yMax], "components": comps,
                      "instructions": len(g.program.getBytecode()) if hasattr(g, "program") else 0})
        else:
            pts = [tuple(p) for p in g.coordinates]
            fl = list(g.flags)
            ends = list(g.endPtsOfContours)
            r.update({"contours": g.numberOfContours, "bbox": [g.xMin, g.yMin, g.xMax, g.yMax],
                      "instructions": len(g.program.getBytecode()), "points": len(pts)})
            cs, s = [], 0
            for e in ends:
                cs.append(" ".join(f"{x},{y}" if fl[i] & 1 else f"~{x},{y}" for i, (x, y) in enumerate(pts[s:e + 1], s)))
                s = e + 1
            r["outline"] = " | ".join(cs)
            if fl and fl[0] & 0x40:
                r["overlap"] = True
        out.append(r)
    return out


def a2t_records(rep):
    keep = ("gid", "advance", "lsb", "empty", "contours", "bbox", "components", "instructions", "points", "outline", "overlap")
    out = []
    for r in rep.data["glyphs"]["list"]:
        d = {k: r[k] for k in keep if k in r}
        for c in d.get("components", []):
            c.pop("glyph_name", None)
            if "scale" in c:
                c["matrix"] = [c["scale"], 0, 0, c.pop("scale")]
            elif "scale_xy" in c:
                sx, sy = c.pop("scale_xy")
                c["matrix"] = [sx, 0, 0, sy]
        out.append(d)
    return out


REF_JS = os.path.join(ROOT, "tools", "woff2_ref_decompress.js")
HAVE_REF = bool(shutil.which("node")) and os.path.isdir(os.path.join(os.environ.get("WAWOFF2_DIR", "/workspace/a2t-woff2ref"),
                                                                        "node_modules", "wawoff2"))


def ref_decoded(data):
    """google/woff2 reference decoder output (TTFont) or None when node + wawoff2 are not set up."""
    if not HAVE_REF:
        return None
    with tempfile.TemporaryDirectory() as td:
        a, b = os.path.join(td, "in.woff2"), os.path.join(td, "out.ttf")
        open(a, "wb").write(data)
        subprocess.run(["node", REF_JS, a, b], check=True, timeout=300)
        return TTFont(io.BytesIO(open(b, "rb").read()))


def check_ref(raw, data, label, errs, overlap=False):
    ref = ref_decoded(data)
    if ref is None:
        return
    STATS["ref_compared"] += 1
    for t in ("glyf", "loca", "hmtx"):
        if t == "glyf" and overlap:
            # the wawoff2 build of google/woff2 predates overlapSimpleBitmap (it drops OVERLAP_SIMPLE): compare with
            # bit 0x40 cleared in the first flag byte of each flagged glyph instead
            STATS["ref_overlap"] += 1
            if t in raw and clear_overlap(raw[t].data, raw["loca"].data, ref) != ref.reader[t]:
                errs.append(f"{label}: reconstructed glyf (OVERLAP_SIMPLE cleared) != google/woff2 reference decoder")
            continue
        if t in raw and raw[t].data != ref.reader[t]:
            errs.append(f"{label}: reconstructed {t} != google/woff2 reference decoder ({len(raw[t].data)} vs {len(ref.reader[t])} bytes)")


def clear_overlap(glyf, loca, ref):
    import struct
    long_ = ref["head"].indexToLocFormat
    n = len(loca) // (4 if long_ else 2)
    offs = struct.unpack(f">{n}{'I' if long_ else 'H'}", loca)
    offs = offs if long_ else [o * 2 for o in offs]
    g = bytearray(glyf)
    for a, b in zip(offs, offs[1:]):
        if b > a:
            nc = struct.unpack_from(">h", g, a)[0]
            if nc > 0:
                il = struct.unpack_from(">H", g, a + 10 + 2 * nc)[0]
                g[a + 12 + 2 * nc + il] &= ~0x40 & 0xFF
    return bytes(g)


def ft_woff2_decoded(data):
    f = TTFont(io.BytesIO(data))
    f.flavor = None
    b = io.BytesIO()
    f.save(b, reorderTables=False)
    return TTFont(io.BytesIO(b.getvalue()))


def compare_glyphs(a_glyf, a_loca, ref_font, label, errs, loca_format=None):
    """Compile every glyph from a2t's glyf/loca via fontTools and compare with ref_font's compiled glyphs."""
    import copy
    f = TTFont()
    for t in ("maxp", "hhea"):
        f[t] = ref_font[t]
    f["head"] = copy.copy(ref_font["head"])
    if loca_format is not None:
        f["head"].indexToLocFormat = loca_format
    f.setGlyphOrder(ref_font.getGlyphOrder())
    from fontTools.ttLib import newTable
    lo = newTable("loca")
    lo.decompile(a_loca, f)
    f["loca"] = lo
    gl = newTable("glyf")
    gl.decompile(a_glyf, f)
    rg = ref_font["glyf"]
    bad = 0
    STATS["glyphs_compared"] += len(ref_font.getGlyphOrder())
    for nm in ref_font.getGlyphOrder():
        a, b = gl[nm], rg[nm]
        a.expand(gl)
        b.expand(rg)
        if a.compile(gl, recalcBBoxes=False) != b.compile(rg, recalcBBoxes=False):
            bad += 1
            if bad <= 3:
                errs.append(f"{label}: glyph {nm} differs after fontTools normalisation")
    return bad


def check_ttf(path, errs, quick=False):
    data = open(path, "rb").read()
    font = TTFont(io.BytesIO(data))
    if "glyf" not in font:
        return None
    name = os.path.basename(path)
    rt = conv(data, name)
    if rt.errors:
        errs.append(f"{name}: a2t errors on ttf {rt.errors[:2]}")
    nt = norm(rt)
    rec_ft = ft_records(font)
    rec_a = a2t_records(rt)
    if rec_ft != rec_a:
        n = sum(1 for x, y in zip(rec_ft, rec_a) if x != y)
        first = next((x, y) for x, y in zip(rec_ft, rec_a) if x != y) if n else (len(rec_ft), len(rec_a))
        errs.append(f"{name}: {n} glyph records differ from fontTools, first {str(first)[:400]}")
    variants = [("glyf+loca", {"glyf", "loca"})] + ([] if quick else [("glyf+loca+hmtx", {"glyf", "loca", "hmtx"})])
    for lab, tt in variants:
        bi, bo = io.BytesIO(data), io.BytesIO()
        W2.compress(bi, bo, transform_tables=tt)
        wd = bo.getvalue()
        rw = conv(wd, name + ".woff2")
        if rw.errors or rw.warnings:
            errs.append(f"{name} [{lab}]: a2t errors/warnings {rw.errors[:2]} {rw.warnings[:2]}")
        h = rw.data["woff2"]
        if not h.get("glyf_transform", {}).get("reversed"):
            errs.append(f"{name} [{lab}]: glyf not reversed {h.get('glyf_transform')}")
            continue
        nw = norm(rw)
        if nw != nt:
            ks = [k for k in set(nw[0]) | set(nt[0]) if nw[0].get(k) != nt[0].get(k)]
            errs.append(f"{name} [{lab}]: a2t output differs from the TTF in {ks} / summary {nw[1] != nt[1]}")
        raw = rw.data["raw_tables"]
        ref = ft_woff2_decoded(wd)
        STATS["glyf_bytes_vs_fonttools"][raw["glyf"].data == ref.reader["glyf"]] += 1
        check_ref(raw, wd, f"{name} [{lab}]", errs, bool(h["glyf_transform"]["optionFlags"] & 1))
        if lab.endswith("hmtx"):
            if h.get("hmtx_transform", {}).get("reversed") is not True and "hmtx_transform" in h:
                errs.append(f"{name}: hmtx not reversed {h['hmtx_transform']}")
            if raw["hmtx"].data != font.reader["hmtx"]:
                errs.append(f"{name}: reconstructed hmtx != original hmtx")
        compare_glyphs(raw["glyf"].data, raw["loca"].data, font, f"{name} [{lab}]", errs, h["glyf_transform"]["indexFormat"])
    return True


def check_woff2(path, errs):
    data = open(path, "rb").read()
    name = os.path.basename(path)
    rw = conv(data, name)
    h = rw.data.get("woff2", {})
    if rw.errors:
        errs.append(f"{name}: a2t errors {rw.errors[:2]}")
    if "glyf_transform" not in h:
        return None
    if not h["glyf_transform"].get("reversed"):
        errs.append(f"{name}: glyf not reversed {h['glyf_transform']}")
        return True
    ref = ft_woff2_decoded(data)
    raw = rw.data["raw_tables"]
    STATS["glyf_bytes_vs_fonttools"][raw["glyf"].data == ref.reader["glyf"]] += 1
    check_ref(raw, data, name, errs, bool(h["glyf_transform"]["optionFlags"] & 1))
    if "hmtx" in raw and raw["hmtx"].data != ref.reader["hmtx"]:
        errs.append(f"{name}: reconstructed hmtx != fontTools WOFF2 decode")
    compare_glyphs(raw["glyf"].data, raw["loca"].data, TTFont(io.BytesIO(data)), name, errs, h["glyf_transform"]["indexFormat"])
    if a2t_records(rw) != ft_records(TTFont(io.BytesIO(data))):
        errs.append(f"{name}: glyph records differ from fontTools")
    return True


def corpus():
    fs = sorted(glob.glob("/usr/share/fonts/**/*.ttf", recursive=True) +
                glob.glob("/usr/share/sand-box-stock-fonts/**/*.ttf", recursive=True))
    fs += sorted(glob.glob(os.path.join(ROOT, "tests", "samples", "fonts", "*glyf*.ttf")))
    return fs


def main(argv):
    quick = "--quick" in argv
    argv = [a for a in argv if a != "--quick"]
    paths = []
    for a in argv or corpus():
        paths += sorted(glob.glob(os.path.join(a, "**", "*.*"), recursive=True)) if os.path.isdir(a) else [a]
    errs, n, skipped = [], 0, 0
    for p in paths:
        low = p.lower()
        try:
            if low.endswith(".woff2"):
                ok = check_woff2(p, errs)
            elif low.endswith((".ttf", ".otf")):
                if os.path.getsize(p) > 25_000_000:
                    skipped += 1
                    continue
                ok = check_ttf(p, errs, quick)
            else:
                continue
        except Exception as ex:  # report and continue
            errs.append(f"{os.path.basename(p)}: {type(ex).__name__}: {ex}")
            continue
        if ok:
            n += 1
        else:
            skipped += 1
    for e in errs:
        print("MISMATCH", e)
    b = STATS["glyf_bytes_vs_fonttools"]
    print(f"{STATS['glyphs_compared']} glyphs compiled by fontTools from a2t's reconstructed glyf/loca == from the source; "
          f"raw glyf bytes == fontTools' own WOFF2 re-encode in {b[True]} of {b[True] + b[False]} decodes (fontTools "
          f"re-compiles glyphs with its own flag/coordinate packing and padding; a2t packs like google/woff2)")
    print(f"glyf/loca/hmtx byte-identical to the google/woff2 reference decoder (wawoff2) in {STATS['ref_compared']} decodes "
          f"({STATS['ref_overlap']} with overlapSimpleBitmap compared with OVERLAP_SIMPLE cleared: that build predates it)"
          if HAVE_REF else "google/woff2 reference decoder not set up (see tools/woff2_ref_decompress.js): byte check skipped")
    print(f"{'FAIL' if errs else 'OK'} {n} fonts checked ({skipped} skipped: CFF/no glyf/too big)")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
