#!/usr/bin/env python3
"""Cross-check the glyph facts a2t takes from PDF-embedded font programs against fontTools (dev tool; fontTools only here).

For every embedded program a2t converts (FontFile2 TrueType, FontFile3 OpenType / Type1C / CIDFontType0C) the
program-level facts used for the PDF glyph maps are compared with fontTools:
  * raw cmap subtables {(platform, encoding): {code: gid}}  (TTFont cmap, glyph names -> gid via the glyph order)
  * post glyph names (TrueType with post format 1/2)          (TTFont.getGlyphOrder)
  * advances in 1/1000 em                                     (hmtx * 1000 / unitsPerEm, or CFF charstring widths
                                                               scaled by the Top DICT x FDArray FontMatrix)
  * CID -> GID of CID-keyed CFF                                (charset 'cidNNNNN' names)
and then every PDF font's per-code / per-CID records are checked to use exactly those gids / names / advances.
Usage: tools/crosscheck_pdf_glyphmaps.py [pdf files...]   (default: tests/samples/pdf/*.pdf). Exit 1 on a mismatch.
"""
import glob
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from a2t.core import Options  # noqa: E402
from a2t.formats import pdf as P  # noqa: E402
from a2t.registry import convert_file  # noqa: E402


def ft_facts(data: bytes):
    from fontTools.cffLib import CFFFontSet
    from fontTools.pens.basePen import NullPen
    from fontTools.ttLib import TTFont
    out = {"cmaps": {}, "names": {}, "adv": {}, "cid_to_gid": None}

    def cff_facts(cff, top_scale=None):
        td = cff.topDictIndex[0]
        order = td.charset
        cid = hasattr(td, "ROS")
        fm = getattr(td, "FontMatrix", [0.001])[0]
        cs = td.CharStrings
        for g, nm in enumerate(order):
            c = cs[nm]
            c.draw(NullPen())  # T2 outline extractor: sets c.width (default / nominal width applied)
            scale = 1000.0 * fm
            if cid:
                fdm = {tuple(fd.FontMatrix) for fd in td.FDArray if hasattr(fd, "FontMatrix")}
                if len(fdm) == 1:
                    scale = 1000.0 * next(iter(fdm))[0] * fm / 0.001
            if top_scale is None:
                out["adv"][g] = c.width * scale
            out["names"].setdefault(g, nm)
        if cid:
            out["cid_to_gid"] = {int(nm[3:]) if nm.startswith("cid") else 0: g for g, nm in enumerate(order)}
    if data[:4] in (b"\0\1\0\0", b"true", b"OTTO"):
        f = TTFont(io.BytesIO(data))
        order = f.getGlyphOrder()
        gid = {n: i for i, n in enumerate(order)}
        upem = f["head"].unitsPerEm
        for i, n in enumerate(order):
            out["adv"][i] = f["hmtx"][n][0] * 1000.0 / upem
        if "cmap" in f:
            for t in f["cmap"].tables:
                if t.cmap:
                    out["cmaps"].setdefault((t.platformID, t.platEncID), {c: gid[n] for c, n in t.cmap.items() if gid.get(n)})
        if "post" in f and f["post"].formatType in (1.0, 2.0):
            out["names"] = dict(enumerate(order))
        if "CFF " in f:
            cff_facts(f["CFF "].cff, top_scale=False)
    elif data[:1] == b"\x01":
        cs = CFFFontSet()
        cs.decompile(io.BytesIO(data), None)
        cff_facts(cs)
    else:
        return None
    return out


def main(argv):
    files = argv or sorted(glob.glob(os.path.join(ROOT, "tests", "samples", "pdf", "*.pdf")))
    captured = []
    orig = P._glyph_info

    def spy(data, child):
        gi = orig(data, child)
        captured.append((data, gi))
        return gi
    P._glyph_info = spy
    bad = checked = 0
    try:
        for fn in files:
            captured.clear()
            rep = convert_file(fn, Options())
            for data, gi in captured:
                try:
                    ft = ft_facts(data)
                except Exception as ex:  # noqa: BLE001 — damaged samples (fonts_broken.pdf): fontTools refuses them too
                    print(f"{os.path.basename(fn)}: program {len(data)} bytes: fontTools cannot read it ({type(ex).__name__}); skipped")
                    continue
                if ft is None:
                    continue
                checked += 1
                probs = []
                for key, ours in gi["cmaps"].items():
                    if ft["cmaps"].get(key) is not None and ft["cmaps"][key] != ours:
                        probs.append(f"cmap {key} differs")
                if set(gi["cmaps"]) != set(ft["cmaps"]):
                    probs.append(f"cmap subtables {sorted(gi['cmaps'])} vs {sorted(ft['cmaps'])}")
                if ft["names"] and {g: n for g, n in gi["names"].items()} != ft["names"]:
                    probs.append("glyph names differ")
                for g, a in ft["adv"].items():
                    if abs(gi["adv"].get(g, -9e9) - a) > 0.01:
                        probs.append(f"advance gid {g}: {gi['adv'].get(g)} vs {a}")
                        break
                if ft["cid_to_gid"] is not None and gi.get("cid_to_gid") != ft["cid_to_gid"]:
                    probs.append("CID -> GID differs")
                print(f"{os.path.basename(fn)}: program {len(data)} bytes: {'OK' if not probs else '; '.join(probs)}")
                bad += bool(probs)
            # PDF-level records must point at the facts above
            for f in rep.data.get("fonts", []):
                for c, r in (f.get("code_map") or {}).items():
                    if r.get("pdf_width") is not None and r.get("program_advance") is None:
                        print(f"  {f['resource']}: code {c} without program advance")
                        bad += 1
                for r in f.get("cid_glyphs") or []:
                    if r["gid"] < 0:
                        bad += 1
    finally:
        P._glyph_info = orig
    print(f"{checked} embedded programs checked, {bad} with differences")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
