"""Generate the font metrics samples in tests/samples/fonts (stdlib only, no a2t imports):

* ``afm_tiny.afm``: synthetic AFM 4.1 using every keyword of Adobe TN #5004: global header keys (incl. MappingScheme,
  EscChar, IsBaseFont, VVector, IsFixedV, IsCIDFont, CharacterSet, Characters, MetricsSets, StdHW/StdVW and an
  unknown key), Comment lines, StartDirection 0 / 1, StartCharMetrics with C, CH, WX, W0X, W1X, WY, W0Y, W1Y, W, W0,
  W1, VV, N, B and L, StartKernData with StartTrackKern, StartKernPairs / StartKernPairs0 / StartKernPairs1
  (KP, KPX, KPY, KPH) and StartComposites (CC / PCC).
* ``afm_tiny.amfm``: small multiple-master metrics file (StartMasterFontMetrics, StartAxis, StartMaster,
  StartPrimaryFonts, StartConversionPrograms blocks).
* ``pfm_tiny.pfm``: Windows PFM v1.00 (ANSI, PostScript device font): PFMHEADER, PFMEXTENSION, device / face names,
  EXTTEXTMETRIC, extent table for codes 32..90 (widths of afm_tiny.afm where defined), pair kerning table and track
  kerning table with leading count words, driver info = PostScript name.
* ``pfm_tiny_v2.pfm``: dfVersion 0x200, symbol charset, a width table (dfWidthBytes) before PFMEXTENSION, a pair
  kern table without the leading count (etmKernPairs only) and no track kerning.
"""
import os
import struct

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
F = os.path.join(ROOT, "tests", "samples", "fonts")

AFM = """StartFontMetrics 4.1
Comment a2t synthetic AFM covering every TN #5004 keyword
Comment second comment line
FontName A2TMetricsTiny
FullName a2t Metrics Tiny
FamilyName a2t Metrics
Weight Medium
FontBBox -50 -250 1050 900
Version 001.002
Notice a2t test metrics (synthetic, public domain)
EncodingScheme FontSpecific
MappingScheme 2
EscChar 255
CharacterSet ExtendedRoman
Characters 9
IsBaseFont true
VVector 500 880
IsFixedV false
IsCIDFont false
CapHeight 700
XHeight 480
Ascender 750
Descender -220
StdHW 40
StdVW 85.5
MetricsSets 2
XA2TVendorKey kept verbatim
StartDirection 0
UnderlinePosition -100
UnderlineThickness 50
ItalicAngle -12.5
CharWidth 600 0
IsFixedPitch false
EndDirection
StartDirection 1
UnderlinePosition -90
UnderlineThickness 40
ItalicAngle 0
CharWidth 0 -1000
IsFixedPitch true
EndDirection
StartCharMetrics 9
C 32 ; WX 250 ; N space ; B 0 0 0 0 ;
C 65 ; WX 700 ; N A ; B 10 0 690 700 ; L A Adieresis ;
C 70 ; W0X 520 ; W1X 0 ; N f ; B 20 0 560 720 ; L i fi ; L l fl ;
C 73 ; W 300 0 ; N I ; B 40 0 260 700 ;
C 86 ; WX 640 ; W1Y -1000 ; VV 320 880 ; N V ; B 5 0 635 700 ;
CH <5A> ; WX 610 ; WY 0 ; N Z ; B 30 0 580 700 ;
C -1 ; W0 750 0 ; W1 0 -1000 ; W0Y 0 ; N fi ; B 20 0 730 720 ;
C -1 ; WX 760 ; N fl ; B 20 0 740 720 ;
C 196 ; WX 700 ; N Adieresis ; B 10 0 690 880 ;
EndCharMetrics
StartKernData
StartTrackKern 2
TrackKern -1 6 0.1 72 -2.5
TrackKern -2 8 -0.5 48 -4
EndTrackKern
StartKernPairs 4
KPX A V -80
KP V A -75 0
KPY A Z 5
KPH <41> <5A> -20 0
EndKernPairs
StartKernPairs0 1
KPX f i -15
EndKernPairs
StartKernPairs1 1
KPY V V -30
EndKernPairs
EndKernData
StartComposites 2
CC Adieresis 2 ; PCC A 0 0 ; PCC dieresis 160 180 ;
CC Aring 3 ; PCC A 0 0 ; PCC ring 200 190 ; PCC dotaccent 220 300.5 ;
EndComposites
EndFontMetrics
"""

AMFM = """StartMasterFontMetrics 4.0
Comment a2t synthetic multiple-master metrics
FontName A2TMM
FullName a2t MM
FamilyName a2t MM
Version 001.000
Notice synthetic
EncodingScheme AdobeStandardEncoding
Masters 2
Axes 1
WeightVector [0.5 0.5]
BlendDesignPositions [[0] [1]]
BlendDesignMap [[[200 0][900 1]]]
BlendAxisTypes [/Weight]
StartAxis
AxisType Weight
AxisLabel Weight
EndAxis
StartMaster
FontName A2TMM-Light
FullName a2t MM Light
FamilyName a2t MM
Version 001.000
WeightVector [1 0]
EndMaster
StartMaster
FontName A2TMM-Black
FullName a2t MM Black
FamilyName a2t MM
Version 001.000
WeightVector [0 1]
EndMaster
StartPrimaryFonts 2
PC 200 ; PL (Light) ; PN A2TMM_200 LT ;
PC 900 ; PL (Black) ; PN A2TMM_900 BL ;
EndPrimaryFonts
StartConversionPrograms 1 1
[{200 sub 700 div}]
EndConversionPrograms
EndMasterFontMetrics
"""

WIDTHS = {32: 250, 65: 700, 70: 520, 73: 300, 86: 640, 90: 610}
HDR = struct.Struct("<HI60s7H3BHB2HB2H4BH4I")
EXT = struct.Struct("<H7I")


def pfm(version=0x100, charset=0, first=32, last=90, width_table=False, kern_count=True, tracks=True):
    n = last - first + 1
    widths = [WIDTHS.get(first + i, 500) for i in range(n)]
    wt = struct.pack(f"<{n + 1}H", *widths, 0) if width_table else b""
    hdr_size = HDR.size + len(wt)
    off = hdr_size + EXT.size
    etm_off = off
    off += 52
    device = b"PostScript\0"
    dev_off = off
    off += len(device)
    face = b"a2t Metrics Tiny\0"
    face_off = off
    off += len(face)
    ps = b"A2TMetricsTiny\0"
    ps_off = off
    off += len(ps)
    ext_off = off
    ext = struct.pack(f"<{n}H", *widths)
    off += len(ext)
    pairs = [(65, 86, -80), (86, 65, -75), (65, 90, 5), (70, 73, -15)]
    pk = (struct.pack("<H", len(pairs)) if kern_count else b"") + b"".join(struct.pack("<BBh", *p) for p in pairs)
    pk_off = off
    off += len(pk)
    tk_list = [(-1, 6, 0, 72, -3), (-2, 8, -1, 48, -4)] if tracks else []
    tk = (struct.pack("<H", len(tk_list)) + b"".join(struct.pack("<5h", *t) for t in tk_list)) if tracks else b""
    tk_off = off if tracks else 0
    off += len(tk)
    total = off
    etm = struct.pack("<H23hHH", 52, 240, 0, 1000, 3, 1000, 1000, 700, 480, 750, -220, -125, -300, 150, 600, 600,
                      -100, 50, -90, -130, 25, 25, 300, 50, len(pairs), len(tk_list))
    copyright_ = b"a2t synthetic PFM (public domain)".ljust(60, b"\0")
    hdr = HDR.pack(version, total, copyright_, 0x81, 10, 300, 300, 750, 0, 196, 1, 0, 0, 500, charset, 0, 1000,
                   0x21 if charset == 0 else 0x51, 560, 760, first, last, 0, 0, len(wt), dev_off, face_off, 0, 0)
    ext_s = EXT.pack(30, etm_off, ext_off, 0, pk_off, tk_off, ps_off, 0)
    data = hdr + wt + ext_s + etm + device + face + ps + ext + pk + tk
    assert len(data) == total
    return data


def main():
    os.makedirs(F, exist_ok=True)
    for name, txt in (("afm_tiny.afm", AFM), ("afm_tiny.amfm", AMFM)):
        with open(os.path.join(F, name), "w", newline="\n") as f:
            f.write(txt)
    with open(os.path.join(F, "pfm_tiny.pfm"), "wb") as f:
        f.write(pfm())
    with open(os.path.join(F, "pfm_tiny_v2.pfm"), "wb") as f:
        f.write(pfm(version=0x200, charset=2, first=32, last=70, width_table=True, kern_count=False, tracks=False))
    print("wrote afm_tiny.afm, afm_tiny.amfm, pfm_tiny.pfm, pfm_tiny_v2.pfm")


if __name__ == "__main__":
    main()
