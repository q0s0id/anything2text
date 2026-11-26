"""Generate the TrueType glyf + WOFF2 transform samples in tests/samples/fonts (needs fontTools + brotli: run with
/workspace/a2t-devvenv/bin/python):

* ``glyf_tiny.ttf``: synthetic glyf font (short loca) exercising the glyph decoder and every WOFF2 transform
  path: empty glyphs, simple glyphs with on/off-curve runs, an all-off-curve contour, OVERLAP_SIMPLE, hinting
  instructions, coordinates needing every triplet size (deltas 0, <256, <1024, <4096, >= 4096, negative),
  composites with offsets, anchor points, scale / x-y scale / 2x2 matrices, USE_MY_METRICS, ROUND_XY_TO_GRID,
  composite instructions, a nested composite; numberOfHMetrics < numGlyphs (monospaced tail); post format 2 names.
* ``glyf_tiny.woff2``: glyf/loca transformed (+ overlapSimpleBitmap); ``glyf_tiny_hmtx.woff2``: glyf/loca + hmtx
  transformed (lsb == xMin for every glyph, so both lsb arrays are dropped).
* ``dejavu_subset.ttf`` / ``dejavu_subset.woff2`` / ``dejavu_subset_hmtx.woff2``: a hinted subset of the real
  DejaVuSans.ttf when /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf exists.
"""
import io
import os

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, woff2 as W2
from fontTools.ttLib.tables import ttProgram
from fontTools.ttLib.tables._g_l_y_f import Glyph, GlyphComponent, GlyphCoordinates

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
F = os.path.join(ROOT, "tests", "samples", "fonts")
DEJAVU = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def simple(contours, instr=b"", overlap=False):
    """contours: list of [(x, y, on)]"""
    g = Glyph()
    pts, flags, ends = [], [], []
    for c in contours:
        for x, y, on in c:
            pts.append((x, y))
            flags.append(1 if on else 0)
        ends.append(len(pts) - 1)
    g.numberOfContours = len(contours)
    g.coordinates = GlyphCoordinates(pts)
    g.flags = bytearray(flags)
    if overlap:
        g.flags[0] |= 0x40
    g.endPtsOfContours = ends
    g.program = ttProgram.Program()
    g.program.fromBytecode(instr)
    return g


def comp(name, x=0, y=0, flags=0x4, transform=None, anchor=None):
    c = GlyphComponent()
    c.glyphName = name
    c.flags = flags
    if anchor:
        c.firstPt, c.secondPt = anchor
    else:
        c.x, c.y = x, y
    if transform:
        c.transform = transform
    return c


def composite(comps, instr=None):
    g = Glyph()
    g.numberOfContours = -1
    g.components = comps
    if instr is not None:
        g.program = ttProgram.Program()
        g.program.fromBytecode(instr)
        comps[0].flags |= 0x100
    return g


def tiny():
    order = [".notdef", "space", "A", "O", "ring", "big", "Aring", "Ascaled", "Askew", "Aanchor", "Anested", "uni00A0"]
    box = [(100, 0, 1), (100, 700, 1), (500, 700, 1), (500, 0, 1)]
    glyphs = {
        ".notdef": simple([box, [(150, 50, 1), (450, 50, 1), (450, 650, 1), (150, 650, 1)]], instr=bytes([0xB0, 1, 0x2C])),
        "space": Glyph(),
        "A": simple([[(20, 0, 1), (300, 700, 1), (580, 0, 1), (450, 0, 1), (380, 200, 1), (220, 200, 1), (150, 0, 1)],
                     [(250, 300, 1), (350, 300, 1), (300, 480, 1)]], instr=bytes([0xB1, 3, 7, 0x2C, 0x2C])),
        # off-curve runs (implied on-curve midpoints) and an all-off-curve contour
        "O": simple([[(300, 0, 1), (550, 0, 0), (550, 700, 0), (300, 700, 1), (50, 700, 0), (50, 0, 0)],
                     [(300, 150, 0), (400, 350, 0), (300, 550, 0), (200, 350, 0)]], overlap=True),
        "ring": simple([[(250, 800, 0), (350, 800, 0), (350, 900, 0), (250, 900, 0)]]),
        # deltas of every triplet class: 0 / <256 / <1024 / <4096 / >=4096, both signs
        "big": simple([[(0, 0, 1), (0, 900, 1), (5000, 900, 1), (5000, -3000, 0), (4000, -3000, 1), (3100, -2000, 1),
                        (3100, -1980, 1), (-200, -1980, 1), (-200, -10, 1), (-201, -10, 0)]]),
        "Aring": composite([comp("A", flags=0x4 | 0x200), comp("ring", 50, 10)], instr=bytes([0xB0, 0, 0x2C])),
        "Ascaled": composite([comp("A", 10, -300, flags=0x4, transform=[[0.5, 0], [0, 0.5]]),
                              comp("O", 1000, 20, flags=0x4 | 0x800, transform=[[1.25, 0], [0, 0.75]])]),
        "Askew": composite([comp("A", 0, 0, flags=0x4 | 0x400, transform=[[1, 0.25], [-0.125, 1]])]),
        "Aanchor": composite([comp("A"), comp("ring", flags=0x0, anchor=(2, 1))]),
        "Anested": composite([comp("Aring", 300, 0), comp("A", 1000, 0, flags=0x4 | 0x1000)]),
        "uni00A0": Glyph(),
    }
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({0x20: "space", 0x41: "A", 0x4F: "O", 0xC5: "Aring", 0xA0: "uni00A0", 0x2DA: "ring"})
    fb.setupGlyf(glyphs)
    gl = fb.font["glyf"]
    metrics = {}
    for n in order:
        g = gl[n]
        g.recalcBounds(gl)
        metrics[n] = (600, getattr(g, "xMin", 0))
    # monospace tail: last glyphs share the final advance (numberOfHMetrics < numGlyphs)
    metrics["Anested"] = (1700, gl["Anested"].xMin)
    for n in ("Aanchor",):
        metrics[n] = (1700, gl[n].xMin)
    metrics["uni00A0"] = (1700, 0)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=900, descent=-200)
    fb.setupNameTable({"familyName": "Glyf Tiny A2T", "styleName": "Regular"})
    fb.setupOS2(achVendID="Q0ID")
    fb.setupPost()
    fb.setupMaxp()
    fb.font["head"].created = fb.font["head"].modified = 3_870_000_000  # fixed timestamps: reproducible samples
    fb.font.recalcTimestamp = False
    b = io.BytesIO()
    fb.font.save(b)
    return b.getvalue()


def dejavu_subset():
    from fontTools import subset
    opts = subset.Options()
    opts.hinting = True
    opts.glyph_names = True
    opts.layout_features = ["*"]
    f = TTFont(DEJAVU)
    s = subset.Subsetter(opts)
    s.populate(text="AÅgé fiЖж½→Ωq0s")
    s.subset(f)
    f.recalcTimestamp = False
    b = io.BytesIO()
    f.save(b)
    return b.getvalue()


def woff2(ttf, tables):
    o = io.BytesIO()
    W2.compress(io.BytesIO(ttf), o, transform_tables=tables)
    return o.getvalue()


def main():
    outs = {"glyf_tiny": tiny()}
    if os.path.exists(DEJAVU):
        outs["dejavu_subset"] = dejavu_subset()
    for name, ttf in outs.items():
        open(os.path.join(F, name + ".ttf"), "wb").write(ttf)
        open(os.path.join(F, name + ".woff2"), "wb").write(woff2(ttf, {"glyf", "loca"}))
        open(os.path.join(F, name + "_hmtx.woff2"), "wb").write(woff2(ttf, {"glyf", "loca", "hmtx"}))
        print("wrote", name, len(ttf))


if __name__ == "__main__":
    main()
