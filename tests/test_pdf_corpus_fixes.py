"""Fixes from the real-world PDF corpus run (2026-11-28; pdf.js test/pdfs + py-pdf/sample-files vs pdftotext):
full Adobe Glyph List + TeX names, Symbol / ZapfDingbats built-in encodings, predefined CJK CMaps, Adobe CID
collections, ToUnicode usecmap / bogus codespace, code 32 without glyph, overprinted (fake bold) glyphs, damaged
Flate streams. The PDFs are built in the tests (synthetic)."""
import re
import zlib

import pytest

from a2t.core import Options
from a2t.formats import pdf as P
from a2t.registry import convert_bytes


def build_pdf(fonts: dict, content: bytes, extra: dict | None = None, raw_content: bytes | None = None) -> bytes:
    """fonts: {resource name: font dict bytes (may reference extra objects)}; extra: {num: object bytes}."""
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>", 2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"}
    fres = []
    n = 10
    for name, fd in fonts.items():
        objs[n] = fd
        fres.append(b"/%s %d 0 R" % (name.encode(), n))
        n += 1
    objs[3] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << "
               + b" ".join(fres) + b" >> >> >>")
    if raw_content is not None:
        objs[4] = b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(raw_content) + raw_content + b"\nendstream"
    else:
        objs[4] = b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
    objs.update(extra or {})
    out = bytearray(b"%PDF-1.7\n")
    offs = {}
    for k in sorted(objs):
        offs[k] = len(out)
        out += b"%d 0 obj\n" % k + objs[k] + b"\nendobj\n"
    x = len(out)
    top = max(objs) + 1
    out += b"xref\n0 %d\n0000000000 65535 f \n" % top
    for k in range(1, top):
        out += (b"%010d 00000 n \n" % offs[k]) if k in offs else b"0000000000 65535 f \n"
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (top, x)
    return bytes(out)


def text_of(data: bytes):
    rep = convert_bytes(data, "t.pdf", Options())
    return rep, rep.data["pages"][0]["text"]


def type0(base: bytes, enc: bytes, csi=b"(Adobe) /Ordering (Identity)", extra=b"") -> tuple:
    return (b"<< /Type /Font /Subtype /Type0 /BaseFont /%s /Encoding %s /DescendantFonts [20 0 R]%s >>" % (base, enc, extra),
            {20: b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /%s /CIDSystemInfo << /Registry %s /Supplement 0 >> "
                 b"/DW 1000 >>" % (base, csi)})


def test_glyph_list_names():
    g = P.glyph_to_unicode
    assert (g("alpha"), g("Aogonek"), g("afii10017"), g("arrowdblright")) == ("α", "Ą", "А", "⇒")
    assert (g("f_f_i"), g("uni0041.sc"), g("uni00410042"), g("u1F600")) == ("ffi", "A", "AB", "😀")
    # TeX (CMSY / CMMI / CMEX / AMS) names outside the AGL, CMEX size variants
    assert (g("prime"), g("negationslash"), g("angbracketleft"), g("epsilon1")) == ("′", "\u0338", "⟨", "ε")
    assert (g("parenleftbig"), g("summationdisplay"), g("integraltext"), g("braceleftBigg")) == ("(", "∑", "∫", "{")
    assert g("arrowhookleft") == "↩" and g("subsetnoteql") == "⊊"
    # ZapfDingbats names stay out of the general table (subset fonts use /a12 for unrelated glyphs)
    assert g("a12") is None and g(".notdef") is None and g("uniD800") is None and g("f_xyzzy") is None


def test_symbol_and_zapfdingbats_builtin_encodings():
    data = build_pdf({"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /Symbol >>",
                      "F2": b"<< /Type /Font /Subtype /Type1 /BaseFont /ZapfDingbats >>",
                      "F3": b"<< /Type /Font /Subtype /Type1 /BaseFont /ZapfDingbats /Encoding << /Differences [65 /a20] >> >>"},
                     b"BT /F1 12 Tf 72 700 Td (abp\\245) Tj ET BT /F2 12 Tf 72 680 Td (4n) Tj ET "
                     b"BT /F3 12 Tf 72 660 Td (A) Tj ET")
    rep, t = text_of(data)
    assert t.split("\n") == ["αβπ∞", "✔■", "✔"]
    assert not rep.warnings


def test_predefined_cjk_cmaps_decode_text():
    fonts, extra = {}, {}
    cases = [(b"/90ms-RKSJ-H", "A\u3042\u65e5"), (b"/EUC-H", "\u3042"), (b"/GBK-EUC-H", "\u4e2d\u6587"),
             (b"/KSCms-UHC-H", "\ud55c"), (b"/UniGB-UTF16-H", "\u76ee\U00020bb7"), (b"/UniJIS-UTF8-H", "A\u3042"),
             (b"/B5pc-H", "\u4e2d"), (b"/H", "\u3042"), (b"/GBK2K-H", "\u20ac")]
    content = b""
    for i, (enc, txt) in enumerate(cases):
        nm = f"C{i}"
        fd, ex = type0(b"Cjk%d" % i, enc, b"(Adobe) /Ordering (Japan1)")
        fd = fd.replace(b"[20 0 R]", b"[%d 0 R]" % (40 + i))
        extra[40 + i] = ex[20]
        fonts[nm] = fd
        codec = {b"/90ms-RKSJ-H": "cp932", b"/EUC-H": "euc_jp", b"/GBK-EUC-H": "gbk", b"/KSCms-UHC-H": "cp949",
                 b"/UniGB-UTF16-H": "utf-16-be", b"/UniJIS-UTF8-H": "utf-8", b"/B5pc-H": "cp950", b"/GBK2K-H": "gb18030"}
        raw = (bytes(b & 0x7F for b in txt.encode("euc_jp")) if enc == b"/H" else txt.encode(codec[enc]))
        content += b"BT /%s 12 Tf 72 %d Td <%s> Tj ET\n" % (nm.encode(), 700 - 20 * i, raw.hex().encode())
    rep, t = text_of(build_pdf(fonts, content, extra))
    assert t.split("\n") == [c[1] for c in cases]
    f0 = next(f for f in rep.data["fonts"] if f["resource"] == "C0")
    assert f0["predefined_cmap"]["decoded_with"] == "cp932" and "cp932 codec" in f0["encoding"]
    assert f0["predefined_cmap"]["codespace"][3] == [2, "8140", "9FFC"]
    assert not any("no Unicode mapping" in w for w in rep.warnings)


def test_adobe_collection_cid_to_unicode():
    j = P.adobe_collection("Japan1")
    assert j[34] == "A" and j[1] == " " and j[843] == "\u3042"
    assert P.adobe_collection("GB1")[34] == "A" and P.adobe_collection("Korea1")[34] == "A"
    assert P.adobe_collection("CNS1")[34] == "A" and P.adobe_collection("KR")[34] == "A"
    assert P.adobe_collection("Nonexistent") is None
    fd, ex = type0(b"KozMinPro-Regular", b"/Identity-H", b"(Adobe) /Ordering (Japan1)")
    rep, t = text_of(build_pdf({"F1": fd}, b"BT /F1 12 Tf 72 700 Td <0022034B> Tj ET", ex))
    assert t == "A\u3042"
    f = rep.data["fonts"][0]
    assert f["cid_system_info"] == "Adobe-Japan1-0" and "Japan1" in f["cid_unicode_fallback"]
    # Ordering Identity: no table, CIDs stay unmapped
    fd, ex = type0(b"Foo", b"/Identity-H")
    rep, t = text_of(build_pdf({"F1": fd}, b"BT /F1 12 Tf 72 700 Td <0022> Tj ET", ex))
    assert t == "\ufffd"


def test_to_unicode_usecmap_and_bogus_codespace():
    # ToUnicode built on /Adobe-Korea1-UCS2 usecmap (only three own entries) + a codespace claiming 1-byte codes
    tu = (b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /Adobe-Korea1-UCS2 usecmap\n"
          b"/CMapName /X-Korea1 def 2 begincodespacerange <00> <FF> <0100> <FFFF> endcodespacerange\n"
          b"1 beginbfchar <0029> <0048> endbfchar endcmap CMapName currentdict /CMap defineresource pop end end")
    fd, ex = type0(b"Unidocs", b"/Identity-H", b"(Unidocs) /Ordering (Korea1)", b" /ToUnicode 30 0 R")
    ex[30] = b"<< /Length %d >>\nstream\n" % len(tu) + tu + b"\nendstream"
    rep, t = text_of(build_pdf({"F1": fd}, b"BT /F1 12 Tf 72 700 Td <00290022> Tj ET", ex))
    assert t == "HA"  # <0029> from the ToUnicode entry, <0022> (CID 34) from Adobe-Korea1-UCS2; codes split as 2 bytes
    f = rep.data["fonts"][0]
    assert f["to_unicode_codespace_ignored"] == [[1, "00", "FF"], [2, "0100", "FFFF"]]


def test_to_unicode_one_byte_keys_for_two_byte_codes():
    tu = (b"begincmap 1 begincodespacerange <00> <FF> endcodespacerange 2 beginbfchar <48> <0048> <69> <0069> endbfchar "
          b"endcmap")
    fd, ex = type0(b"Odd", b"/Identity-H", extra=b" /ToUnicode 30 0 R")
    ex[30] = b"<< /Length %d >>\nstream\n" % len(tu) + tu + b"\nendstream"
    rep, t = text_of(build_pdf({"F1": fd}, b"BT /F1 12 Tf 72 700 Td <00480069> Tj ET", ex))
    assert t == "Hi"


def test_code_32_without_glyph_is_a_space():
    data = build_pdf({"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman /Encoding << /Differences [32 /.notdef] >> >>"},
                     b"BT /F1 12 Tf 72 700 Td (two words) Tj ET")
    rep, t = text_of(data)
    assert t == "two words" and not rep.warnings


def test_overprinted_glyphs_dropped():
    # fake bold: every glyph drawn twice, 0.3 pt apart (Tc -> negative re-advance); real double letters survive
    content = b"BT /F1 12 Tf 72 700 Td "
    x = 0.0
    for ch in b"look":
        content += b"1 0 0 1 %.2f 700 Tm (%c) Tj 1 0 0 1 %.2f 700 Tm (%c) Tj " % (72 + x, ch, 72.3 + x, ch)
        x += P.std14_widths("Helvetica")[chr(ch)] * 12 / 1000  # Helvetica AFM advances (no /Widths in the font)
    content += b"ET"
    rep, t = text_of(build_pdf({"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"}, content))
    assert t == "look"
    assert rep.data["pages"][0]["overprinted_glyphs_dropped"] == 4


def test_standard14_widths_without_widths_array():
    assert P.std14_name("ABCDEF+Arial,BoldItalic") == "Helvetica-BoldOblique"
    assert P.std14_name("TimesNewRomanPSMT") == "Times-Roman" and P.std14_name("CourierNewPS-BoldMT") == "Courier-Bold"
    assert P.std14_name("Verdana") is None and P.std14_name("ArialNarrow-Bold") is None
    assert P.std14_name("Helvetica-Condensed") is None and P.std14_name("ArialUnicodeMS") is None
    assert P.std14_name("Times-BoldItalic") == "Times-BoldItalic" and P.std14_name("Courier") == "Courier"
    w = P.std14_widths("Helvetica")
    assert (w["A"], w[" "], w["é"], w["fi"]) == (667, 278, 556, 500)
    assert P.std14_widths("Symbol")["α"] == 631 and P.std14_widths("ZapfDingbats")["✔"] == 846
    # 'ill' in Helvetica is 222+222+278 = 722 units: a following word 1 pt after the true end is not glued on
    content = b"BT /F1 10 Tf 72 700 Td (ill) Tj ET BT /F1 10 Tf %.2f 700 Td (x) Tj ET" % (72 + 7.22 + 3.5)
    rep, t = text_of(build_pdf({"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"}, content))
    assert t == "ill x"  # with the old 500-unit guess (15 pt) the gap looked negative -> 'illx'


def test_std14_metrics_module_consistent():
    from a2t.formats import std14_metrics as M
    assert len(M.WIDTHS) == 14 and set(M.WIDTHS) == set(M.DEFAULT)
    for fn in M.WIDTHS:
        w = P.std14_widths(fn)
        assert len(w) > 180, fn
        if fn in M.DEFAULT:
            assert w[" "] == M.DEFAULT[fn]
        if fn.startswith("Courier"):
            assert set(w.values()) == {600}
    # the generator reproduces the committed module (AFMs from the download cache; skipped when offline)
    import os
    import subprocess
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isdir(os.path.expanduser("~/.cache/a2t-std14-afm")):
        return
    r = subprocess.run([sys.executable, os.path.join(root, "tools", "gen_std14_metrics.py"), "--check"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr


def test_word_gap_with_real_widths_and_letter_spacing():
    helv = {"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"}
    # 0.2 em gap after a correctly measured glyph is a word break (threshold 0.15 em when widths are known)
    rep, t = text_of(build_pdf(helv, b"BT /F1 10 Tf 72 700 Td [(Ab) -200 (cd)] TJ ET"))
    assert t == "Ab cd"
    # letter-spaced caps: every gap 0.16 em, the word gap 0.28 em -> only the word gap breaks
    rep, t = text_of(build_pdf(helv, b"BT /F1 10 Tf 72 700 Td [(R)-160(E)-160(A)-160(S)-160(O)-160(N)-160(S)-278(A)-160(N)"
                                     b"-160(D)] TJ ET"))
    assert t == "REASONS AND"
    # a font without /Widths and without standard-14 metrics: widths are guessed, the looser 0.25 em threshold applies
    odd = {"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /SomeUnknownFont >>"}
    rep, t = text_of(build_pdf(odd, b"BT /F1 10 Tf 72 700 Td [(Ab) -200 (cd)] TJ ET"))
    assert t == "Abcd"


def test_damaged_flate_content_keeps_the_good_part():
    good = b"BT /F1 12 Tf 72 700 Td (Hello world) Tj ET\n" + b"% padding " * 400
    z = bytearray(zlib.compress(good + b"BT /F1 12 Tf 72 600 Td (lost tail) Tj ET\n" * 50))
    cut = len(z) * 3 // 4
    z[cut:cut + 8] = b"\xff" * 8  # corrupt the deflate data three quarters in
    data = build_pdf({"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"}, b"", raw_content=bytes(z))
    rep, t = text_of(data)
    assert t.startswith("Hello world")
    part = P._inflate_partial(bytes(z), 1 << 20)
    assert part.startswith(good[:200]) and len(part) >= len(good) // 2


HELV = {"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"}


def test_missing_pdf_header_still_read_as_pdf():
    # pdf.js bug1606566: the file starts with the binary-marker comment, no '%PDF-' line
    data = build_pdf(HELV, b"BT /F1 12 Tf 72 700 Td (No header) Tj ET").replace(b"%PDF-1.7\n", b"%\xe2\xe3\xcf\xd3\n", 1)
    rep = convert_bytes(data, "x.bin", Options())
    assert rep.format_id == "pdf" and rep.data["pages"][0]["text"] == "No header"
    assert rep.data["header"]["offset"] == -1 and any("%PDF-" in w for w in rep.warnings)
    # plain text that merely mentions 'obj' is not a PDF
    assert convert_bytes(b"notes: 1 0 obj is fine\n", "n.txt", Options()).format_id != "pdf"


def test_wrong_xref_offsets_and_root_recovered_by_scanning():
    # pdf.js issue9418: every xref offset is wrong and trailer /Root names a non-catalog object
    good = build_pdf(HELV, b"BT /F1 12 Tf 72 700 Td (Recovered) Tj ET", extra={5: b"<< /Producer (x) >>"})
    i = good.index(b"xref\n")
    body, tail = good[:i], good[i:]
    tail = re.sub(rb"(\d{10}) 00000 n", lambda m: b"%010d 00000 n" % (int(m.group(1)) + 7), tail)
    tail = tail.replace(b"/Root 1 0 R", b"/Root 5 0 R")
    rep = convert_bytes(body + tail, "t.pdf", Options())
    assert rep.data["pages"][0]["text"] == "Recovered"
    assert any("found by scanning" in w for w in rep.warnings)
    assert any("not a catalog" in w for w in rep.warnings)
    assert rep.data["xref"]["entries_repaired_by_scan"] >= 4
    # an xref entry pointing at another object: the scanned object with the right number wins
    tail2 = good[i:]
    o1 = re.findall(rb"(\d{10}) 00000 n", tail2)
    tail2 = tail2.replace(o1[1], o1[2], 1)  # object 2 (Pages) -> offset of object 3 (Page)
    rep = convert_bytes(body + tail2, "t.pdf", Options())
    assert rep.data["pages"][0]["text"] == "Recovered"
    assert any("points at object 3" in w and "found by scanning" in w for w in rep.warnings)


def test_xref_chain_continues_after_shared_prev():
    # pdf.js prefilled_f1040: a hybrid update (table + /XRefStm stream) where both name the same /Prev; the second
    # visit of that offset used to stop the whole chain, losing the original section (no pages at all)
    import struct
    out = bytearray(build_pdf(HELV, b"BT /F1 12 Tf 72 700 Td (Chain) Tj ET"))
    off_a = int(re.findall(rb"startxref\n(\d+)", bytes(out))[-1])
    o5 = len(out)
    out += b"5 0 obj\n<< /Producer (update 1) >>\nendobj\n"
    off_b = len(out)
    out += b"xref\n5 1\n%010d 00000 n \ntrailer\n<< /Size 11 /Root 1 0 R /Info 5 0 R /Prev %d >>\nstartxref\n%d\n%%%%EOF\n" % (
        o5, off_a, off_b)
    off_s = len(out)
    data = struct.pack(">BIH", 1, off_s, 0)
    out += (b"6 0 obj\n<< /Type /XRef /Size 11 /W [1 4 2] /Index [6 1] /Prev %d /Length %d >>\nstream\n" % (off_b, len(data))
            + data + b"\nendstream\nendobj\n")
    off_c = len(out)
    out += (b"xref\n0 0\ntrailer\n<< /Size 11 /Root 1 0 R /Info 5 0 R /Prev %d /XRefStm %d >>\nstartxref\n%d\n%%%%EOF\n"
            % (off_b, off_s, off_c))
    rep = convert_bytes(bytes(out), "t.pdf", Options())
    assert len(rep.data["xref"]["sections"]) == 4
    assert rep.data["pages"][0]["text"] == "Chain" and rep.data["info"]["Producer"] == "update 1"


def test_many_wrong_xref_entries_warn_once_each_up_to_20():
    out = bytearray(b"%PDF-1.7\n")
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>", 2: b"<< /Type /Pages /Kids [] /Count 0 >>"}
    objs.update({k: b"<< /N %d >>" % k for k in range(3, 60)})
    for k, v in objs.items():
        out += b"%d 0 obj\n" % k + v + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 60\n0000000000 65535 f \n" + b"0000000003 00000 n \n" * 59
    out += b"trailer\n<< /Size 60 /Root 1 0 R /Extra [%s] >>\nstartxref\n%d\n%%%%EOF\n" % (
        b" ".join(b"%d 0 R" % k for k in range(3, 60)), x)
    rep = convert_bytes(bytes(out), "t.pdf", Options())
    fixed = [w for w in rep.warnings if "found by scanning" in w]
    assert len(fixed) == 20 and any("more xref entries" in w for w in rep.warnings)
    assert rep.data["xref"]["entries_repaired_by_scan"] == 59


def _gen_pdf_samples():
    import importlib.util
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "gen_pdf_samples.py")
    spec = importlib.util.spec_from_file_location("gen_pdf_samples", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("indirect_cf", [False, True])
def test_v4_crypt_filters_strf_stmf_eff_and_named_crypt(indirect_cf):
    # pdf.js crypt_filters.pdf: StmF AESV2, StrF RC4 (V2), EFF Identity, a stream with /Crypt /Name /RC4CF.
    # Strings used to be decrypted with the stream method (garbage field names / values) and named /Crypt
    # filters were treated as Identity (that Form XObject's text was lost).
    import hashlib
    from a2t import aes
    G = _gen_pdf_samples()
    P_ = -1340
    O = G._O_entry()
    key = G._key_r3(O, P_)
    U = G._U_entry(key)

    def aes_enc(n, data):
        iv = hashlib.md5(b"iv%d" % n).digest()
        padn = 16 - len(data) % 16
        return iv + aes.cbc_encrypt(G._obj_key(key, n, True), iv, data + bytes([padn]) * padn)

    def rc4_enc(n, data):
        return G.rc4(G._obj_key(key, n), data)

    w = G.W("1.6")
    w.add(1, b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [8 0 R] >> /Names << /EmbeddedFiles << /Names "
             b"[(a.txt) 10 0 R] >> >> >>")
    w.add(2, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    w.add(3, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Annots [8 0 R] "
             b"/Resources << /Font << /F1 5 0 R >> /XObject << /X1 9 0 R >> >> >>")
    w.add(4, G.stream(b"", aes_enc(4, b"BT /F1 14 Tf 72 700 Td (AES content) Tj ET /X1 Do\n")))
    w.add(5, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    w.add(8, b"<< /Type /Annot /Subtype /Widget /FT /Tx /P 3 0 R /Rect [20 20 300 50] /T <%s> /V <%s> >>" % (
        rc4_enc(8, b"field").hex().encode(), rc4_enc(8, b"RC4 string").hex().encode()))
    w.add(9, G.stream(b"/Type /XObject /Subtype /Form /BBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> "
                      b"/Filter /Crypt /DecodeParms << /Name /RC4CF >>",
                      rc4_enc(9, b"BT /F1 14 Tf 72 600 Td (Named crypt filter) Tj ET")))
    w.add(10, b"<< /Type /Filespec /F (a.txt) /EF << /F 11 0 R >> >>")
    w.add(11, G.stream(b"/Type /EmbeddedFile", b"plain embedded bytes"))
    cf = b"<< /StdCF << /CFM /AESV2 /Length 16 >> /RC4CF 13 0 R >>"
    w.add(13, b"<< /CFM /V2 /Length 16 >>")
    if indirect_cf:  # pdf.js issue7665: /CF 7 0 R (indirect) used to be ignored -> content not decrypted
        w.add(12, cf)
        cf = b"12 0 R"
    w.add(7, b"<< /Filter /Standard /V 4 /R 4 /Length 128 /CF " + cf + b" /StmF /StdCF /StrF /RC4CF /EFF /Identity /O <" + O.hex().encode() + b"> /U <"
             + U.hex().encode() + b"> /P %d >>" % P_)
    data = w.classic(1, None, b" /Encrypt 7 0 R /ID [<%s> <%s>]" % (G.FILE_ID.hex().encode(), G.FILE_ID.hex().encode()))
    rep = convert_bytes(data, "t.pdf", Options())
    assert rep.data["encryption"]["decrypted"] and rep.data["encryption"]["crypt_filter"]["StrF_CFM"] == "V2"
    assert rep.data["pages"][0]["text"] == "AES content\nNamed crypt filter"
    f = rep.data["acroform"]["fields"][0]
    assert (f["name"], f["value"]) == ("field", "RC4 string")
    assert rep.children[0].data["text"] == "plain embedded bytes"
