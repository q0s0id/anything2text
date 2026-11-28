#!/usr/bin/env python3
"""Write PDF samples with embedded font programs into tests/samples/pdf/ (hand-built PDFs, stdlib + fontTools for one
re-encoded CFF; the font programs come from tests/samples/fonts):

fonts_embedded.pdf  one page, every font kind the PDF converter hands to the font converters:
    F1  TrueType  FontFile2 (Flate)              glyf_tiny.ttf, WinAnsiEncoding
    F2  Type1     FontFile3 /Type1C              cff_tiny.cff (bare CFF), StandardEncoding built in
    F3  Type1     FontFile (Length1/2/3)         t1_tiny.pfb segments (cleartext + binary eexec + zeros), custom built-in
                                                  Encoding (200=A, 193=Aacute) and no /Encoding -> built-in encoding is used
    F4  Type1     FontFile3 /OpenType            cff_tiny.otf
    F5  Type0 / CIDFontType0 FontFile3 /CIDFontType0C  the CFF table of pretendard_cid_subset.otf, Identity-H + ToUnicode
                                                  (CIDs 3 and 537 = A, g)
    F6  Type1     FontFile3 /Type1C              cff_tiny.cff re-encoded with a custom CFF Encoding (128=A 129=B 130=Aacute
                                                  65=C), /Encoding << /Differences [131 /B] >> without BaseEncoding
    F7  TrueType  FontFile2 (unfiltered)         same bytes as F1's stream in another object -> deduplicated by content
    F8  TrueType  descriptor shared with F1      same stream object -> deduplicated by object
fonts_broken.pdf    damaged font programs that must only produce warnings:
    B1 FontFile2 with a corrupt Flate stream, B2 FontFile3 -> missing object, B3 FontFile that is not a font,
    B4 FontFile3 /Type1C truncated CFF, B5 FontFile2 that is a dictionary instead of a stream.
"""
import io
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONTS = os.path.join(ROOT, "tests", "samples", "fonts")
OUT = os.path.join(ROOT, "tests", "samples", "pdf")


def rd(name):
    with open(os.path.join(FONTS, name), "rb") as f:
        return f.read()


def stream(d: bytes, data: bytes) -> bytes:
    return b"<<" + d + b" /Length %d>>\nstream\n" % len(data) + data + b"\nendstream"


def pdf(objs: dict, root: int) -> bytes:
    out = bytearray(b"%PDF-1.6\n%\xe2\xe3\xcf\xd3\n")
    offs = {}
    for n in sorted(objs):
        offs[n] = len(out)
        out += b"%d 0 obj\n" % n + objs[n] + b"\nendobj\n"
    size = max(objs) + 1
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    for n in range(1, size):
        out += (b"%010d 00000 n \n" % offs[n]) if n in offs else b"0000000000 65535 f \n"
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, root, xref)
    return bytes(out)


def pfb_segments(b: bytes):
    segs, p = [], 0
    while p + 2 <= len(b) and b[p] == 0x80 and b[p + 1] in (1, 2):
        n = struct.unpack_from("<I", b, p + 2)[0]
        segs.append(b[p + 6:p + 6 + n])
        p += 6 + n
    return segs


def sfnt_table(b: bytes, tag: bytes) -> bytes:
    n = struct.unpack_from(">H", b, 4)[0]
    for i in range(n):
        t, _cs, off, ln = struct.unpack_from(">4sIII", b, 12 + 16 * i)
        if t == tag:
            return b[off:off + ln]
    raise KeyError(tag)


def custom_cff() -> bytes:
    from fontTools.ttLib import TTFont
    t = TTFont(os.path.join(FONTS, "cff_tiny.otf"), recalcBBoxes=False)
    cff = t["CFF "].cff
    enc = [".notdef"] * 256
    for c, n in {32: "space", 65: "C", 128: "A", 129: "B", 130: "Aacute"}.items():
        enc[c] = n
    cff.topDictIndex[0].Encoding = enc
    b = io.BytesIO()
    cff.compile(b, t)
    return b.getvalue()


def simple_font(n, sub, base, fd, extra=b""):
    return (b"<< /Type /Font /Subtype /%s /BaseFont /%s /FirstChar 32 /LastChar 255 /Widths [%s] /FontDescriptor %d 0 R%s >>"
            % (sub, base, b" ".join([b"600"] * 224), fd, extra))


def descriptor(base, key=None, ref=None, flags=32):
    ff = b" /%s %d 0 R" % (key, ref) if key else b""
    return (b"<< /Type /FontDescriptor /FontName /%s /Flags %d /FontBBox [0 -200 1000 900] /ItalicAngle 0 /Ascent 800 "
            b"/Descent -200 /CapHeight 700 /StemV 80%s >>" % (base, flags, ff))


def page_objs(objs, fonts: dict, content: bytes):
    """objects 1-3: catalog, pages, page; 4: content."""
    res = b" ".join(b"/%s %d 0 R" % (k.encode(), v) for k, v in fonts.items())
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[2] = b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"
    objs[3] = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << " + res + b" >> >> /Contents 4 0 R >>"
    objs[4] = stream(b"", content)


def embedded():
    ttf = rd("glyf_tiny.ttf")
    cff = rd("cff_tiny.cff")
    otf = rd("cff_tiny.otf")
    s1, s2, s3 = pfb_segments(rd("t1_tiny.pfb"))[:3]
    cid_cff = sfnt_table(rd("pretendard_cid_subset.otf"), b"CFF ")
    objs = {}
    content = (b"BT /F1 12 Tf 72 700 Td (AO) Tj ET\n"
               b"BT /F2 12 Tf 72 680 Td (ABC) Tj ET\n"
               b"BT /F3 12 Tf 72 660 Td (\\310\\301B) Tj ET\n"
               b"BT /F4 12 Tf 72 640 Td (DEF) Tj ET\n"
               b"BT /F5 12 Tf 72 620 Td <00030219> Tj ET\n"
               b"BT /F6 12 Tf 72 600 Td (\\200\\201\\202\\203A) Tj ET\n"
               b"BT /F7 12 Tf 72 580 Td (OA) Tj ET\n"
               b"BT /F8 12 Tf 72 560 Td (AA) Tj ET\n")
    page_objs(objs, {"F1": 10, "F2": 20, "F3": 30, "F4": 40, "F5": 50, "F6": 60, "F7": 70, "F8": 80}, content)
    # F1 TrueType, Flate FontFile2
    objs[10] = simple_font(10, b"TrueType", b"AAAAAA+GlyfTiny", 11, b" /Encoding /WinAnsiEncoding")
    objs[11] = descriptor(b"AAAAAA+GlyfTiny", b"FontFile2", 12)
    objs[12] = stream(b"/Filter /FlateDecode /Length1 %d" % len(ttf), zlib.compress(ttf))
    # F2 Type1C (bare CFF)
    objs[20] = simple_font(20, b"Type1", b"BBBBBB+CffTiny", 21)
    objs[21] = descriptor(b"BBBBBB+CffTiny", b"FontFile3", 22)
    objs[22] = stream(b"/Subtype /Type1C /Filter /FlateDecode", zlib.compress(cff))
    # F3 Type 1 (FontFile, Length1/2/3), no /Encoding -> built-in custom encoding
    objs[30] = simple_font(30, b"Type1", b"A2TType1Tiny", 31)
    objs[31] = descriptor(b"A2TType1Tiny", b"FontFile", 32, flags=4)
    objs[32] = stream(b"/Length1 %d /Length2 %d /Length3 %d" % (len(s1), len(s2), len(s3)), s1 + s2 + s3)
    # F4 OpenType in FontFile3
    objs[40] = simple_font(40, b"Type1", b"CCCCCC+CffTinyOTF", 41)
    objs[41] = descriptor(b"CCCCCC+CffTinyOTF", b"FontFile3", 42)
    objs[42] = stream(b"/Subtype /OpenType", otf)
    # F5 Type0 / CIDFontType0C
    objs[50] = (b"<< /Type /Font /Subtype /Type0 /BaseFont /DDDDDD+Pretendard-Identity-H /Encoding /Identity-H "
                b"/DescendantFonts [51 0 R] /ToUnicode 54 0 R >>")
    objs[51] = (b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /DDDDDD+Pretendard /CIDSystemInfo << /Registry (Adobe) "
                b"/Ordering (Identity) /Supplement 0 >> /DW 1000 /FontDescriptor 52 0 R >>")
    objs[52] = descriptor(b"DDDDDD+Pretendard", b"FontFile3", 53, flags=4)
    objs[53] = stream(b"/Subtype /CIDFontType0C /Filter /FlateDecode", zlib.compress(cid_cff))
    objs[54] = stream(b"", b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /A2T-UCS def\n"
                           b"1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
                           b"2 beginbfchar <0003> <0041> <0219> <0067> endbfchar\nendcmap end end\n")
    # F6 Type1C with a custom CFF Encoding; Differences without BaseEncoding apply on top of it
    objs[60] = simple_font(60, b"Type1", b"EEEEEE+CffTinyCustom", 61, b" /Encoding << /Type /Encoding /Differences [131 /B] >>")
    objs[61] = descriptor(b"EEEEEE+CffTinyCustom", b"FontFile3", 62, flags=4)
    objs[62] = stream(b"/Subtype /Type1C", custom_cff())
    # F7 same TrueType bytes in another (unfiltered) stream object
    objs[70] = simple_font(70, b"TrueType", b"FFFFFF+GlyfTiny", 71, b" /Encoding /WinAnsiEncoding")
    objs[71] = descriptor(b"FFFFFF+GlyfTiny", b"FontFile2", 72)
    objs[72] = stream(b"/Length1 %d" % len(ttf), ttf)
    # F8 shares F1's descriptor (same FontFile2 object)
    objs[80] = simple_font(80, b"TrueType", b"AAAAAA+GlyfTiny", 11, b" /Encoding /WinAnsiEncoding")
    return pdf(objs, 1)


def broken():
    cff = rd("cff_tiny.cff")
    objs = {}
    content = b"".join(b"BT /B%d 12 Tf 72 %d Td (Hello %d) Tj ET\n" % (i, 700 - 20 * i, i) for i in range(1, 6))
    page_objs(objs, {f"B{i}": 10 * i for i in range(1, 6)}, content)
    objs[10] = simple_font(10, b"TrueType", b"BadFlate", 11, b" /Encoding /WinAnsiEncoding")
    objs[11] = descriptor(b"BadFlate", b"FontFile2", 12)
    objs[12] = stream(b"/Filter /FlateDecode", b"x\x9c this is not deflate data at all \xff\xfe")
    objs[20] = simple_font(20, b"Type1", b"MissingStream", 21)
    objs[21] = descriptor(b"MissingStream", b"FontFile3", 99)
    objs[30] = simple_font(30, b"Type1", b"NotAFont", 31)
    objs[31] = descriptor(b"NotAFont", b"FontFile", 32)
    objs[32] = stream(b"/Length1 10 /Length2 0 /Length3 0", b"just some text, not a Type 1 font")
    objs[40] = simple_font(40, b"Type1", b"TruncatedCFF", 41)
    objs[41] = descriptor(b"TruncatedCFF", b"FontFile3", 42)
    objs[42] = stream(b"/Subtype /Type1C", cff[:60])
    objs[50] = simple_font(50, b"TrueType", b"DictNotStream", 51)
    objs[51] = descriptor(b"DictNotStream", b"FontFile2", 52)
    objs[52] = b"<< /Length1 100 >>"
    return pdf(objs, 1)


def main():
    os.makedirs(OUT, exist_ok=True)
    for name, fn in (("fonts_embedded.pdf", embedded), ("fonts_broken.pdf", broken)):
        with open(os.path.join(OUT, name), "wb") as f:
            f.write(fn())
        print("wrote", name)


if __name__ == "__main__":
    main()
