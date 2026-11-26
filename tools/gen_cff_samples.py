"""Generate the CFF (Type 2 charstring) samples in tests/samples/fonts (needs fontTools: run with
/workspace/a2t-devvenv/bin/python):

* ``cff_tiny.otf``: synthetic CFF font whose hand-written charstrings exercise every path operator (rmoveto /
  hmoveto / vmoveto, rlineto / hlineto / vlineto, rrcurveto, hhcurveto / vvcurveto / hvcurveto / vhcurveto incl. odd
  leading args and the final extra arg, rcurveline / rlinecurve, flex / hflex / hflex1 / flex1), hstemhm / vstemhm /
  hintmask / cntrmask (incl. implicit vstems), local + global subroutines (bias 107), arithmetic and storage
  operators (put / get / add / sub / mul / div / neg / abs / dup / exch / index / roll / ifelse / eq / drop),
  16.16 fixed operands, defaultWidthX vs nominalWidthX widths and a seac-style endchar accent (Aacute).
* ``p052_subset.otf``: subset of URW P052-Bold (real Type 1-derived CFF with subroutines) when present.
* ``pretendard_cid_subset.otf``: CID-keyed subset (ROS, FDArray, FDSelect) of Pretendard-Regular when present.
"""
import os

from fontTools import subset
from fontTools.fontBuilder import FontBuilder
from fontTools.misc.psCharStrings import T2CharString
from fontTools.cffLib import SubrsIndex, GlobalSubrsIndex

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
F = os.path.join(ROOT, "tests", "samples", "fonts")
P052 = "/usr/share/fonts/opentype/urw-base35/P052-Bold.otf"
PRET = "/usr/share/fonts/truetype/sand-box/custom/Pretendard/Pretendard-Regular.otf"

DW, NW = 500, 600

PROGRAMS = {
    ".notdef": ["endchar"],                                                       # default width 500
    "space": [-350, "endchar"],                                                   # width 600 - 350 = 250
    "A": [100, 10, 20, 700, 30, "hstemhm", 50, 60, "vstemhm", "hintmask", b"\xe0",
          50, 0, "rmoveto", 500, "hlineto", 300, 700, "rlineto", -200, -50, "rlineto",
          "hintmask", b"\xa0", 20, "vlineto", -100, 30, "hlineto", "endchar"],
    "B": [40, 100, 100, 50, 30, "vstem", 10, 20, "rmoveto",                        # width 640, implicit hints
          10, 20, 30, 40, 50, 60, "rrcurveto",
          5, 10, 20, 30, 40, 50, 60, 70, 80, "hhcurveto",
          7, 10, 20, 30, 40, "vvcurveto",
          10, 20, 30, 40, 50, 60, 70, 80, 9, "hvcurveto",
          10, 20, 30, 40, 50, 60, 70, 80, "vhcurveto",
          10, 10, 20, 20, 30, 30, 15, -15, "rcurveline",
          5, 5, 10, -10, 20, 30, 40, 50, 60, 70, "rlinecurve", "endchar"],
    "C": [0, 300, "rmoveto",
          10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120, 50, "flex",
          30, 40, 10, 50, 60, 70, 80, "hflex",
          10, 5, 20, 15, 30, 40, 50, -10, 60, "hflex1",
          10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 25, "flex1",
          2, -10, 20, 10, 4, -60, 20, 10, 20, -60, 99, "flex1", "endchar"],
    "D": [100, 100, "rmoveto", -107, "callsubr", -106, "callgsubr", 0, -100, "rlineto", "endchar"],
    "E": [200, "hmoveto",
          7, 0, "put", 0, "get", 3, "add", 2, "mul", 4, "sub",                    # (7+3)*2-4 = 16
          10, "neg", "abs", "dup", "add", 4, "div",                                # 20/4 = 5
          "exch", 1, 2, 3, 3, 1, "roll", "drop", "drop", "drop", 0, "index", "drop",  # roll [1 2 3] -> [3 1 2], drop -> [5, 16]
          1, 2, 1, 1, "ifelse", "drop", 4, 4, "eq", "add",                       # pick 1, drop it; 16 + (4 == 4) -> [5, 17]
          "rlineto", 1.5, -2.25, "rlineto", 0, 30, "rlineto", "endchar"],
    "acute": [200, 600, "rmoveto", 80, 100, "rlineto", -40, 10, "rlineto", "endchar"],
    "Aacute": [100, 50, 65, 194, "endchar"],                                     # seac: A + acute (std codes)
    "F": [10, 20, "hstem", 50, 400, "rmoveto", 100, "vmoveto", 30, 0, "rlineto", 0, 30, "rlineto", "cntrmask", b"\x80", "endchar"],
}
LSUBRS = [[50, 50, "rlineto", -50, 50, "rlineto", "return"]]
GSUBRS = [[0, 0, "rmoveto", "return"], [-100, 0, "rlineto", "return"]]


def tiny():
    order = list(PROGRAMS)
    fb = FontBuilder(1000, isTTF=False)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({0x20: "space", 0x41: "A", 0x42: "B", 0x43: "C", 0x44: "D", 0x45: "E", 0xB4: "acute", 0xC1: "Aacute",
                          0x46: "F"})
    cs = {g: T2CharString(program=list(p)) for g, p in PROGRAMS.items()}
    for g in cs.values():
        g.program = [x if not isinstance(x, bytes) else x for x in g.program]
    fb.setupCFF("A2TCffTiny", {"FullName": "a2t CFF tiny", "Notice": "test font", "Weight": "Regular"}, cs,
                {"defaultWidthX": DW, "nominalWidthX": NW, "BlueValues": [-10, 0, 700, 710], "StdHW": 40})
    cff = fb.font["CFF "].cff
    top = cff.topDictIndex[0]
    pr = top.Private
    pr.Subrs = SubrsIndex()
    for p in LSUBRS:
        pr.Subrs.append(T2CharString(program=list(p), private=pr, globalSubrs=cff.GlobalSubrs))
    for p in GSUBRS:
        cff.GlobalSubrs.append(T2CharString(program=list(p), private=pr, globalSubrs=cff.GlobalSubrs))
    for g in top.CharStrings.values():
        g.private, g.globalSubrs = pr, cff.GlobalSubrs
    fb.setupHorizontalMetrics({g: (600, 0) for g in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "A2TCffTiny", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.font.recalcBBoxes = False   # fontTools cannot draw the arithmetic glyph "E"
    top.FontBBox = [-100, -200, 1200, 900]
    fb.save(os.path.join(F, "cff_tiny.otf"))


def sub(src, dst, text):
    o = subset.Options()
    o.desubroutinize = False
    o.glyph_names = True
    o.notdef_outline = True
    s = subset.Subsetter(o)
    from fontTools.ttLib import TTFont
    f = TTFont(src)
    s.populate(text=text)
    s.subset(f)
    f.save(dst)


if __name__ == "__main__":
    tiny()
    if os.path.exists(P052):
        sub(P052, os.path.join(F, "p052_subset.otf"), "AaBbÁéü&@ fiß")
    if os.path.exists(PRET):
        sub(PRET, os.path.join(F, "pretendard_cid_subset.otf"), "Ag한글@")
    for n in ("cff_tiny.otf", "p052_subset.otf", "pretendard_cid_subset.otf"):
        p = os.path.join(F, n)
        if os.path.exists(p):
            print(n, os.path.getsize(p))
