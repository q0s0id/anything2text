#!/usr/bin/env python3
"""Write PDF samples for embedded-program glyph maps into tests/samples/pdf/ (hand-built PDFs; the TrueType programs are
built here with fontTools' FontBuilder — generator only, the converter is stdlib):

fonts_truetype_symbolic.pdf  simple TrueType fonts without ToUnicode:
    S1  symbolic (Flags 4), no /Encoding, (3,0) cmap only (U+F021.. -> Euro, A, uni0416, glyph7, space) + post names;
        /Widths with one deliberate mismatch (code 0x22: 900 vs 600)
    S2  symbolic, no /Encoding, (1,0) Mac cmap only: 0x41 -> Euro, 0x42 -> B (post names)
    S3  nonsymbolic, /WinAnsiEncoding + Differences [65 /Zhe.alt] (name not in the glyph list -> U+FFFD from the encoding);
        the program's post table names that glyph and its (3,1) cmap maps U+0416 to it -> filled from the program
fonts_cid_programs.pdf  Type 0 fonts without ToUnicode:
    C1  CIDFontType2, Identity-H, CIDToGIDMap /Identity, (3,1) cmap; /W [1 [600 600 750]] (CID 3: 750 vs 600 mismatch)
    C2  CIDFontType2, Identity-H, CIDToGIDMap stream (CID 100 -> GID 3, 101 -> GID 2, 102 -> GID 1), /W [100 102 600]
    C3  CIDFontType0, FontFile3 /OpenType (pretendard_cid_subset.otf: CID-keyed CFF + Unicode cmap), embedded CMap
        stream with 1-byte codespace + cidchar/cidrange (A -> CID 3, g -> CID 537); /W [3 [4000]] and g drawn exactly at
        A's advance (48 pt at 12 pt) -> no space only when /W is looked up by CID (not by the code 0x41)
    C4  CIDFontType0, FontFile3 /CIDFontType0C (the bare CID CFF: glyph names cidNNNNN, no cmap) -> records, no Unicode;
        FDArray FontMatrix 1/2048 applied; /W [3 [646] 537 [700]] (CID 537: 700 vs 579.1 mismatch)
    C5  CIDFontType2 with /Encoding /UniJIS-UCS2-H (predefined, no code -> CID table here) -> map recorded, text decoded
        from the UCS-2 codes (since 2026-11-28 06:40 MSK)
fonts_unused_resources.pdf  fonts no text operator selects (found by the resource sweep):
    T1 used Type 3 font whose /Resources list font R1 (TrueType, embedded); U1 page resource never selected (symbolic
    TrueType, (3,0) cmap); D1 AcroForm /DR font (Helvetica, not embedded); X1 Form XObject resource never drawn; 99 0 obj a
    /Type /Font object nothing refers to
"""
import os
import struct
import zlib

from gen_pdf_font_samples import FONTS, OUT, page_objs, pdf, rd, sfnt_table, stream


def tt_font(glyph_names, cmaps, post_names=True):
    """glyph_names: list (gid order, [0] = .notdef); cmaps: {(pid, eid): {code: name}} -> TrueType bytes."""
    import io

    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib.tables._c_m_a_p import cmap_format_4, cmap_format_0, CmapSubtable
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(glyph_names)
    glyphs = {}
    for i, n in enumerate(glyph_names):
        p = TTGlyphPen(None)
        if n not in ("space",):
            p.moveTo((50, 0))
            p.lineTo((50, 100 + 50 * i))
            p.lineTo((450, 100 + 50 * i))
            p.lineTo((450, 0))
            p.closePath()
        glyphs[n] = p.glyph()
    fb.setupGlyf(glyphs)
    fb.setupCharacterMap({})
    tabs = []
    for (pid, eid), m in cmaps.items():
        if pid == 1:
            st = cmap_format_0(0)
        else:
            st = cmap_format_4(4)
        st.platformID, st.platEncID, st.language = pid, eid, 0
        st.cmap = dict(m)
        tabs.append(st)
    fb.font["cmap"].tables = tabs
    fb.setupHorizontalMetrics({n: (600, 50) for n in glyph_names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "A2TSym", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost(keepGlyphNames=post_names)
    fb.font["head"].created = fb.font["head"].modified = 3786048000  # fixed timestamps -> reproducible samples
    b = io.BytesIO()
    fb.save(b)
    return b.getvalue()


def simple_tt(base, fd, widths: dict, extra=b""):
    fc, lc = min(widths), max(widths)
    ws = b" ".join(b"%d" % widths.get(c, 0) for c in range(fc, lc + 1))
    return (b"<< /Type /Font /Subtype /TrueType /BaseFont /%s /FirstChar %d /LastChar %d /Widths [%s] /FontDescriptor %d 0 R%s >>"
            % (base, fc, lc, ws, fd, extra))


def desc(base, key, ref, flags):
    return (b"<< /Type /FontDescriptor /FontName /%s /Flags %d /FontBBox [0 -200 1000 900] /ItalicAngle 0 /Ascent 800 "
            b"/Descent -200 /CapHeight 700 /StemV 80 /%s %d 0 R >>" % (base, flags, key, ref))


def symbolic():
    objs = {}
    content = (b"BT /S1 12 Tf 72 700 Td (!\"#$%) Tj ET\n"
               b"BT /S2 12 Tf 72 680 Td (AB) Tj ET\n"
               b"BT /S3 12 Tf 72 660 Td (AB) Tj ET\n")
    page_objs(objs, {"S1": 10, "S2": 20, "S3": 30}, content)
    s1 = tt_font([".notdef", "Euro", "A", "uni0416", "glyph7", "space"],
                 {(3, 0): {0xF021: "Euro", 0xF022: "A", 0xF023: "uni0416", 0xF024: "glyph7", 0xF025: "space"}})
    objs[10] = simple_tt(b"AAAAAA+SymTT", 11, {0x21: 600, 0x22: 900, 0x23: 600, 0x24: 600, 0x25: 600})
    objs[11] = desc(b"AAAAAA+SymTT", b"FontFile2", 12, 4)
    objs[12] = stream(b"/Filter /FlateDecode /Length1 %d" % len(s1), zlib.compress(s1))
    s2 = tt_font([".notdef", "Euro", "B"], {(1, 0): {0x41: "Euro", 0x42: "B"}})
    objs[20] = simple_tt(b"BBBBBB+MacTT", 21, {0x41: 600, 0x42: 600})
    objs[21] = desc(b"BBBBBB+MacTT", b"FontFile2", 22, 4)
    objs[22] = stream(b"/Length1 %d" % len(s2), s2)
    s3 = tt_font([".notdef", "Zhe.alt", "B"], {(3, 1): {0x416: "Zhe.alt", 0x42: "B"}})
    objs[30] = simple_tt(b"CCCCCC+DiffTT", 31, {0x41: 600, 0x42: 600},
                         b" /Encoding << /Type /Encoding /BaseEncoding /WinAnsiEncoding /Differences [65 /Zhe.alt] >>")
    objs[31] = desc(b"CCCCCC+DiffTT", b"FontFile2", 32, 32)
    objs[32] = stream(b"/Length1 %d" % len(s3), s3)
    return pdf(objs, 1)


def type0(base, enc: bytes, desc_ref, tu=b""):
    return (b"<< /Type /Font /Subtype /Type0 /BaseFont /%s /Encoding %s /DescendantFonts [%d 0 R]%s >>"
            % (base, enc, desc_ref, tu))


def cidfont(sub, base, fd, extra=b""):
    return (b"<< /Type /Font /Subtype /%s /BaseFont /%s /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) "
            b"/Supplement 0 >> /DW 1000 /FontDescriptor %d 0 R%s >>" % (sub, base, fd, extra))


def cid():
    objs = {}
    content = (b"BT /C1 12 Tf 72 700 Td <000100020003> Tj ET\n"
               b"BT /C2 12 Tf 72 680 Td <006400650066> Tj ET\n"
               b"BT /C3 12 Tf 72 660 Td (A) Tj 48 0 Td (g) Tj ET\n"
               b"BT /C4 12 Tf 72 640 Td <00030219> Tj ET\n"
               b"BT /C5 12 Tf 72 620 Td <0041> Tj ET\n")
    page_objs(objs, {"C1": 10, "C2": 20, "C3": 30, "C4": 40, "C5": 50}, content)
    t = tt_font([".notdef", "A", "uni0416", "Euro"], {(3, 1): {0x41: "A", 0x416: "uni0416", 0x20AC: "Euro"}})
    objs[10] = type0(b"AAAAAA+CidTT", b"/Identity-H", 11)
    objs[11] = cidfont(b"CIDFontType2", b"AAAAAA+CidTT", 12, b" /CIDToGIDMap /Identity /W [1 [600 600 750]]")
    objs[12] = desc(b"AAAAAA+CidTT", b"FontFile2", 13, 4)
    objs[13] = stream(b"/Filter /FlateDecode /Length1 %d" % len(t), zlib.compress(t))
    m = bytearray(2 * 103)
    for c, g in ((100, 3), (101, 2), (102, 1)):
        struct.pack_into(">H", m, 2 * c, g)
    objs[20] = type0(b"BBBBBB+CidTTMap", b"/Identity-H", 21)
    objs[21] = cidfont(b"CIDFontType2", b"BBBBBB+CidTTMap", 22, b" /CIDToGIDMap 24 0 R /W [100 102 600]")
    objs[22] = desc(b"BBBBBB+CidTTMap", b"FontFile2", 13, 4)
    objs[24] = stream(b"/Filter /FlateDecode", zlib.compress(bytes(m)))
    otf = rd("pretendard_cid_subset.otf")
    objs[30] = type0(b"CCCCCC+Pretendard", b"35 0 R", 31)
    objs[31] = cidfont(b"CIDFontType0", b"CCCCCC+Pretendard", 32, b" /W [3 [4000]]")
    objs[32] = desc(b"CCCCCC+Pretendard", b"FontFile3", 33, 4)
    objs[33] = stream(b"/Subtype /OpenType", otf)
    objs[35] = stream(b"/Type /CMap /CMapName /A2T-OneByte /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) "
                      b"/Supplement 0 >>",
                      b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /A2T-OneByte def\n"
                      b"1 begincodespacerange <00> <FF> endcodespacerange\n"
                      b"1 begincidchar <41> 3 endcidchar\n1 begincidrange <67> <67> 537 endcidrange\n"
                      b"endcmap CMapName currentdict /CMap defineresource pop end end\n")
    cff = sfnt_table(otf, b"CFF ")
    objs[40] = type0(b"DDDDDD+PretendardCFF", b"/Identity-H", 41)
    objs[41] = cidfont(b"CIDFontType0", b"DDDDDD+PretendardCFF", 42, b" /W [3 [646] 537 [700]]")
    objs[42] = desc(b"DDDDDD+PretendardCFF", b"FontFile3", 43, 4)
    objs[43] = stream(b"/Subtype /CIDFontType0C /Filter /FlateDecode", zlib.compress(cff))
    objs[50] = type0(b"EEEEEE+CidTTUni", b"/UniJIS-UCS2-H", 51)
    objs[51] = cidfont(b"CIDFontType2", b"EEEEEE+CidTTUni", 12)
    return pdf(objs, 1)


def unused():
    objs = {}
    content = b"BT /T1 12 Tf 72 700 Td (a) Tj ET\n"
    page_objs(objs, {"T1": 10, "U1": 20}, content)
    objs[3] = objs[3].replace(b"/Contents 4 0 R", b"/Contents 4 0 R /Annots []").replace(
        b">> >> /Contents", b">> /XObject << /Fm0 40 0 R >> >> /Contents")
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [] /DR << /Font << /D1 30 0 R >> >> /DA (/D1 0 Tf 0 g) >> >>"
    t = tt_font([".notdef", "A", "uni0416", "Euro"], {(3, 1): {0x41: "A", 0x416: "uni0416", 0x20AC: "Euro"}})
    sym = tt_font([".notdef", "Euro", "A"], {(3, 0): {0xF021: "Euro", 0xF022: "A"}})
    objs[10] = (b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1000 1000] /FontMatrix [0.001 0 0 0.001 0 0] "
                b"/CharProcs << /a 12 0 R >> /Encoding << /Type /Encoding /Differences [97 /a] >> /FirstChar 97 /LastChar 97 "
                b"/Widths [1000] /Resources << /Font << /R1 13 0 R >> >> >>")
    objs[12] = stream(b"", b"1000 0 d0 BT /R1 1 Tf (A) Tj ET")
    objs[13] = simple_tt(b"AAAAAA+Type3Inner", 14, {0x41: 600}, b" /Encoding /WinAnsiEncoding")
    objs[14] = desc(b"AAAAAA+Type3Inner", b"FontFile2", 15, 32)
    objs[15] = stream(b"/Length1 %d" % len(t), t)
    objs[20] = simple_tt(b"BBBBBB+UnusedSym", 21, {0x21: 600, 0x22: 600})
    objs[21] = desc(b"BBBBBB+UnusedSym", b"FontFile2", 22, 4)
    objs[22] = stream(b"/Length1 %d" % len(sym), sym)
    objs[30] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    objs[40] = stream(b"/Type /XObject /Subtype /Form /BBox [0 0 100 100] /Resources << /Font << /X1 41 0 R >> >>",
                      b"BT /X1 10 Tf (x) Tj ET")
    objs[41] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>"
    objs[99] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman >>"
    return pdf(objs, 1)


def main():
    os.makedirs(OUT, exist_ok=True)
    for name, fn in (("fonts_truetype_symbolic.pdf", symbolic), ("fonts_cid_programs.pdf", cid),
                     ("fonts_unused_resources.pdf", unused)):
        with open(os.path.join(OUT, name), "wb") as f:
            f.write(fn())
        print("wrote", name)


if __name__ == "__main__":
    main()
