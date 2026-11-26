#!/usr/bin/env python3
"""Write synthetic PDF samples into tests/samples/pdf/ (stdlib only, except aes.pdf which needs the
`cryptography` package to *encrypt*; the converter decrypts it with its own pure-Python AES).

basic.pdf     PDF 1.4, classic xref table: Info + XMP, 2 pages (A4; Letter rotated 90), Helvetica WinAnsi +
              Differences (uni0416, eacute), Times MacRoman, Courier StandardEncoding (quoteright), text
              written out of reading order, TJ kerning gaps, ' and " operators, Form XObject with text,
              outline (nested, GoTo + URI), link/text/FileAttachment annotations, AcroForm (parent/kid text
              field, checkbox, choice), EmbeddedFiles name tree, JPEG image XObject, inline image.
modern.pdf    PDF 1.5, xref stream (predictor 12) + object stream, Type0/Identity-H font with ToUnicode
              (bfrange + bfchar, Cyrillic) and /W widths, contents with [ASCII85 Flate], LZW (+predictor 2
              free), RunLength, ASCIIHex; then an incremental update (new Info title, page 2 replaced).
rc4.pdf       Standard security handler V2 R3 128-bit RC4, empty user password.
aes.pdf       V4 R4 AESV2 crypt filter, empty user password.
broken.pdf    basic text page with a wrong startxref and corrupted xref offsets -> object scan recovery.
"""
import hashlib
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "pdf")
PAD = bytes.fromhex("28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A")
FILE_ID = hashlib.md5(b"q0idmation pdf sample").digest()


def lit(s: str) -> bytes:
    b = s.encode("latin-1")
    return b"(" + b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def utf16(s: str) -> bytes:
    return b"<FEFF" + s.encode("utf-16-be").hex().upper().encode() + b">"


def stream(d: bytes, data: bytes) -> bytes:
    return b"<<" + d + b" /Length %d>>\nstream\n" % len(data) + data + b"\nendstream"


def a85(data: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(data), 4):
        chunk = data[i:i + 4]
        n = len(chunk)
        v = struct.unpack(">I", chunk.ljust(4, b"\0"))[0]
        if v == 0 and n == 4:
            out += b"z"
            continue
        c = []
        for _ in range(5):
            c.append(v % 85 + 33)
            v //= 85
        out += bytes(reversed(c))[:n + 1]
    return bytes(out) + b"~>"


def lzw_encode(data: bytes) -> bytes:
    table = {bytes([i]): i for i in range(256)}
    nxt, width = 258, 9
    bits, nb = 0, 0
    out = bytearray()

    def put(code):
        nonlocal bits, nb
        bits = (bits << width) | code
        nb += width
        while nb >= 8:
            nb -= 8
            out.append((bits >> nb) & 0xFF)
        bits &= (1 << nb) - 1
    put(256)
    w = b""
    for c in data:
        wc = w + bytes([c])
        if wc in table:
            w = wc
            continue
        put(table[w])
        table[wc] = nxt
        nxt += 1
        if nxt + 1 > (1 << width) and width < 12:
            width += 1
        w = bytes([c])
    if w:
        put(table[w])
    put(257)
    if nb:
        out.append((bits << (8 - nb)) & 0xFF)
    return bytes(out)


def rle_encode(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        j = i
        while j < len(data) and j - i < 128 and data[j] == data[i]:
            j += 1
        if j - i >= 3:
            out += bytes([257 - (j - i), data[i]])
            i = j
        else:
            k = min(len(data), i + 128)
            out += bytes([k - i - 1]) + data[i:k]
            i = k
    return bytes(out + b"\x80")


def rc4(key, data):
    S = list(range(256))
    j = 0
    for i in range(256):
        j = (j + S[i] + key[i % len(key)]) & 0xFF
        S[i], S[j] = S[j], S[i]
    i = j = 0
    out = bytearray()
    for c in data:
        i = (i + 1) & 0xFF
        j = (j + S[i]) & 0xFF
        S[i], S[j] = S[j], S[i]
        out.append(c ^ S[(S[i] + S[j]) & 0xFF])
    return bytes(out)


class W:
    def __init__(self, version="1.4"):
        self.objs = {}
        self.version = version

    def add(self, num, body: bytes):
        self.objs[num] = body

    def classic(self, root, info=None, extra_trailer=b"") -> bytes:
        out = bytearray(b"%PDF-" + self.version.encode() + b"\n%\xe2\xe3\xcf\xd3\n")
        offs = {}
        for n in sorted(self.objs):
            offs[n] = len(out)
            out += b"%d 0 obj\n" % n + self.objs[n] + b"\nendobj\n"
        size = max(self.objs) + 1
        x = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % size
        for n in range(1, size):
            out += (b"%010d 00000 n \n" % offs[n]) if n in offs else b"0000000000 00000 f \n"
        out += b"trailer\n<< /Size %d /Root %d 0 R" % (size, root)
        if info:
            out += b" /Info %d 0 R" % info
        out += extra_trailer + b" >>\nstartxref\n%d\n%%%%EOF\n" % x
        return bytes(out)


def jpeg():
    return open(os.path.join(ROOT, "tests", "samples", "media", "photo.jpg"), "rb").read()


def basic():
    w = W("1.4")
    xmp = ('<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
           'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about="" '
           'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
           'xmlns:pdf="http://ns.adobe.com/pdf/1.3/" xmp:CreatorTool="gen_pdf_samples.py"><dc:title><rdf:Alt>'
           '<rdf:li xml:lang="x-default">Basic &amp; Sample</rdf:li></rdf:Alt></dc:title><dc:creator><rdf:Seq>'
           '<rdf:li>Q0S0ID</rdf:li></rdf:Seq></dc:creator><pdf:Producer>a2t</pdf:Producer></rdf:Description>'
           '</rdf:RDF></x:xmpmeta><?xpacket end="w"?>').encode("utf-8")
    w.add(1, b"<< /Type /Catalog /Pages 2 0 R /Metadata 3 0 R /Outlines 20 0 R /AcroForm << /Fields [30 0 R 33 0 R 34 0 R] >> "
             b"/Names << /EmbeddedFiles 40 0 R >> /PageMode /UseOutlines >>")
    w.add(2, b"<< /Type /Pages /Kids [4 0 R 5 0 R] /Count 2 /MediaBox [0 0 595 842] /Resources 6 0 R >>")
    w.add(3, stream(b"/Type /Metadata /Subtype /XML", xmp))
    w.add(4, b"<< /Type /Page /Parent 2 0 R /Contents 10 0 R /Annots [50 0 R 51 0 R 52 0 R 31 0 R 32 0 R 33 0 R 34 0 R] >>")
    w.add(5, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Rotate 90 /Contents 11 0 R >>")
    w.add(6, b"<< /Font << /F1 7 0 R /F2 8 0 R /F3 9 0 R >> /XObject << /Im1 12 0 R /Fm1 13 0 R >> >>")
    w.add(7, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding << /Type /Encoding /BaseEncoding /WinAnsiEncoding "
             b"/Differences [1 /uni0416 /eacute] >> >>")
    w.add(8, b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman /Encoding /MacRomanEncoding >>")
    w.add(9, b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>")
    c1 = (b"BT /F1 18 Tf 72 700 Td (Second line comes later) Tj ET\n"
          b"BT /F1 24 Tf 72 760 Td (Hello PDF World) Tj ET\n"
          b"BT /F1 12 Tf 72 640 Td [(Kerned) -2000 (words) 120 (here)] TJ 0 -20 Td (Caf\\351 \\200 5 \\001\\002) Tj ET\n"
          b"BT /F2 12 Tf 14 TL 72 580 Td (Mac \\216t\\216) Tj (Next via quote) ' 2 1 (Dquote line) \" ET\n"
          b"BT /F3 12 Tf 72 520 Td (It\\047s Courier) Tj ET\n"
          b"q 100 0 0 50 300 300 cm /Im1 Do Q\n"
          b"q 1 0 0 1 72 400 cm /Fm1 Do Q\n"
          b"q 8 0 0 8 400 100 cm BI /W 2 /H 2 /BPC 8 /CS /G ID \x00\xff\xff\x00 EI Q\n")
    w.add(10, stream(b"/Filter /FlateDecode", zlib.compress(c1)))
    c2 = b"BT /F1 16 Tf 72 700 Td (Rotated page two) Tj ET\n"
    w.add(11, stream(b"", c2))
    j = jpeg()
    w.add(12, stream(b"/Type /XObject /Subtype /Image /Width 16 /Height 16 /BitsPerComponent 8 /ColorSpace /DeviceRGB "
                     b"/Filter /DCTDecode", j))
    w.add(13, stream(b"/Type /XObject /Subtype /Form /BBox [0 0 300 50] /Resources << /Font << /F1 7 0 R >> >>",
                     b"BT /F1 10 Tf 0 10 Td (Inside a form XObject) Tj ET"))
    # outlines
    w.add(20, b"<< /Type /Outlines /First 21 0 R /Last 22 0 R /Count 3 >>")
    w.add(21, b"<< /Title " + utf16("Chapter 1 — Intro") + b" /Parent 20 0 R /Next 22 0 R /First 23 0 R /Last 23 0 R /Count 1 "
              b"/Dest [4 0 R /XYZ 0 842 0] >>")
    w.add(22, b"<< /Title (Website) /Parent 20 0 R /Prev 21 0 R /A << /S /URI /URI (https://q0id.com/) >> >>")
    w.add(23, b"<< /Title (Section 1.1) /Parent 21 0 R /A << /S /GoTo /D [5 0 R /Fit] >> >>")
    # form fields
    w.add(30, b"<< /T (customer) /Kids [31 0 R 32 0 R] >>")
    w.add(31, b"<< /Type /Annot /Subtype /Widget /Parent 30 0 R /T (name) /FT /Tx /V " + utf16("Артем") +
              b" /TU (Your name) /Rect [72 200 272 220] /P 4 0 R >>")
    w.add(32, b"<< /Type /Annot /Subtype /Widget /Parent 30 0 R /T (email) /FT /Tx /V (none@q0id.com) /Rect [72 170 272 190] >>")
    w.add(33, b"<< /Type /Annot /Subtype /Widget /T (agree) /FT /Btn /V /Yes /AS /Yes /Rect [72 140 84 152] >>")
    w.add(34, b"<< /Type /Annot /Subtype /Widget /T (os) /FT /Ch /Ff 131072 /Opt [(Windows) (Linux)] /V (Linux) "
              b"/Rect [72 110 172 130] >>")
    # embedded files
    w.add(40, b"<< /Names [(notes.txt) 41 0 R] >>")
    w.add(41, b"<< /Type /Filespec /F (notes.txt) /UF " + utf16("notes.txt") + b" /Desc (attached notes) /EF << /F 42 0 R >> >>")
    note = b"These are attached notes.\nLine two.\n"
    w.add(42, stream(b"/Type /EmbeddedFile /Subtype /text#2Fplain /Params << /Size %d >> /Filter /FlateDecode" % len(note),
                     zlib.compress(note)))
    # annotations
    w.add(50, b"<< /Type /Annot /Subtype /Link /Rect [72 755 300 785] /A << /S /URI /URI (https://github.com/q0s0id/q0idmation) >> >>")
    w.add(51, b"<< /Type /Annot /Subtype /Link /Rect [72 695 300 715] /Dest [5 0 R /Fit] >>")
    w.add(52, b"<< /Type /Annot /Subtype /Text /Rect [400 700 420 720] /Contents (A sticky note) /T (Goji) >>")
    w.add(60, b"<< /Title (Basic sample) /Author (Q0S0ID) /Producer (gen_pdf_samples.py) /CreationDate (D:20261126052800+03'00') "
              b"/Subject " + utf16("Тест") + b" >>")
    return w.classic(1, 60, b" /ID [<%s> <%s>]" % (FILE_ID.hex().encode(), FILE_ID.hex().encode()))


def xref_stream(entries, size, root, info, prev=None, num=None, base=b""):
    """entries: {num: (type, f2, f3)} -> xref stream object bytes (W [1 4 2], predictor 12)."""
    nums = sorted(entries)
    rows = bytearray()
    idx = []
    prevrow = bytes(7)
    for n in nums:
        t, a, b = entries[n]
        row = bytes([t]) + a.to_bytes(4, "big") + b.to_bytes(2, "big")
        rows += b"\x02" + bytes((x - y) & 0xFF for x, y in zip(row, prevrow))
        prevrow = row
    # Index as consecutive runs
    run = []
    for n in nums:
        if run and n == run[-1][0] + run[-1][1]:
            run[-1][1] += 1
        else:
            run.append([n, 1])
    for a, b in run:
        idx += [a, b]
    d = (b"/Type /XRef /Size %d /W [1 4 2] /Index [%s] /Root %d 0 R /Info %d 0 R /Filter /FlateDecode "
         b"/DecodeParms << /Predictor 12 /Columns 7 >> /ID [<%s> <%s>]" %
         (size, " ".join(map(str, idx)).encode(), root, info, FILE_ID.hex().encode(), FILE_ID.hex().encode()))
    if prev is not None:
        d += b" /Prev %d" % prev
    return stream(d, zlib.compress(bytes(rows)))


def modern():
    out = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
    offs = {}
    tounicode = (b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /Q0-UCS def\n"
                 b"1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
                 b"2 beginbfrange <0010> <0015> <041F> <0020> <0022> [<0440> <0438> <0432>] endbfrange\n"
                 b"3 beginbfchar <0003> <0020> <0030> <0435> <0031> <0442> endbfchar\n"
                 b"endcmap CMapName currentdict /CMap defineresource pop end end")
    # "Привет мир": П=041F(0010) р=0440(0020) и=0438(0021) в=0432(0022) е=0435(0030) т=0442(0031) space 0003
    # м=043C via range 0010-0015 -> 041F..0424 doesn't contain м; use bfchar-like below
    tounicode = tounicode.replace(b"3 beginbfchar <0003> <0020> <0030> <0435> <0031> <0442>",
                                  b"4 beginbfchar <0003> <0020> <0030> <0435> <0031> <0442> <0040> <043C>")
    ru = bytes.fromhex("0010 0020 0021 0022 0030 0031 0003 0040 0021 0020".replace(" ", ""))
    c1 = b"BT /F1 20 Tf 72 500 Td <" + ru.hex().encode() + b"> Tj ET\nBT /F2 12 Tf 72 450 Td (ASCII85 plus Flate) Tj ET\n"
    c2 = b"BT /F2 12 Tf 72 500 Td (LZW encoded page) Tj ET\n"
    c3 = b"BT /F2 12 Tf 72 500 Td (RunLength and hex page) Tj ET\n"
    in_stm = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 /MediaBox [0 0 420 595] /Resources << /Font << /F1 6 0 R /F2 7 0 R >> >> >>",
        3: b"<< /Type /Page /Parent 2 0 R /Contents 10 0 R >>",
        4: b"<< /Type /Page /Parent 2 0 R /Contents 11 0 R >>",
        5: b"<< /Type /Page /Parent 2 0 R /Contents 12 0 R /Rotate 180 >>",
        6: b"<< /Type /Font /Subtype /Type0 /BaseFont /Q0Sans /Encoding /Identity-H /DescendantFonts [8 0 R] /ToUnicode 9 0 R >>",
        7: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        8: b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Q0Sans /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) "
           b"/Supplement 0 >> /DW 600 /W [16 [700 650] 32 34 550] >>",
        13: b"<< /Title (Modern sample v1) /Producer (gen_pdf_samples.py) >>",
    }
    hdr = b""
    body = b""
    for n, o in in_stm.items():
        hdr += b"%d %d " % (n, len(body))
        body += o + b"\n"
    objstm = zlib.compress(hdr + body)
    direct = {
        9: stream(b"/Filter /FlateDecode", zlib.compress(tounicode)),
        10: stream(b"/Filter [/ASCII85Decode /FlateDecode]", a85(zlib.compress(c1))),
        11: stream(b"/Filter /LZWDecode", lzw_encode(c2)),
        12: stream(b"/Filter [/ASCIIHexDecode /RunLengthDecode]", rle_encode(c3).hex().upper().encode() + b">"),
        20: stream(b"/Type /ObjStm /N %d /First %d /Filter /FlateDecode" % (len(in_stm), len(hdr)), objstm),
    }
    for n in sorted(direct):
        offs[n] = len(out)
        out += b"%d 0 obj\n" % n + direct[n] + b"\nendobj\n"
    entries = {0: (0, 0, 65535)}
    for i, n in enumerate(in_stm):
        entries[n] = (2, 20, i)
    for n, o in offs.items():
        entries[n] = (1, o, 0)
    xo = len(out)
    entries[21] = (1, xo, 0)
    out += b"21 0 obj\n" + xref_stream(entries, 22, 1, 13) + b"\nendobj\nstartxref\n%d\n%%%%EOF\n" % xo
    # incremental update: new Info + replaced page 2 content
    upd = {13: b"<< /Title (Modern sample v2) /Producer (gen_pdf_samples.py) /ModDate (D:20261126053000Z) >>",
           11: stream(b"/Filter /LZWDecode", lzw_encode(b"BT /F2 12 Tf 72 500 Td (Updated LZW page) Tj ET\n"))}
    e2 = {}
    for n in sorted(upd):
        e2[n] = (1, len(out), 0)
        out += b"%d 0 obj\n" % n + upd[n] + b"\nendobj\n"
    xo2 = len(out)
    e2[22] = (1, xo2, 0)
    out += b"22 0 obj\n" + xref_stream(e2, 23, 1, 13, prev=xo) + b"\nendobj\nstartxref\n%d\n%%%%EOF\n" % xo2
    return bytes(out)


def _key_r3(O, P):
    h = hashlib.md5(PAD + O + struct.pack("<i", P) + FILE_ID).digest()
    for _ in range(50):
        h = hashlib.md5(h[:16]).digest()
    return h[:16]


def _O_entry():
    # owner password "owner" (R3, 128-bit)
    k = hashlib.md5((b"owner" + PAD)[:32]).digest()
    for _ in range(50):
        k = hashlib.md5(k).digest()
    o = rc4(k, PAD)
    for i in range(1, 20):
        o = rc4(bytes(c ^ i for c in k), o)
    return o


def _U_entry(key):
    x = rc4(key, hashlib.md5(PAD + FILE_ID).digest())
    for i in range(1, 20):
        x = rc4(bytes(c ^ i for c in key), x)
    return x + bytes(16)


def _obj_key(key, n, aes=False):
    return hashlib.md5(key + struct.pack("<I", n)[:3] + b"\0\0" + (b"sAlT" if aes else b"")).digest()[:16]


def encrypted(aes: bool):
    P = -1340
    O = _O_entry()
    key = _key_r3(O, P)
    U = _U_entry(key)
    if aes:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        def enc(n, data):
            iv = hashlib.md5(b"iv%d" % n).digest()
            padn = 16 - len(data) % 16
            e = Cipher(algorithms.AES(_obj_key(key, n, True)), modes.CBC(iv)).encryptor()
            return iv + e.update(data + bytes([padn]) * padn) + e.finalize()
    else:
        def enc(n, data):
            return rc4(_obj_key(key, n), data)
    w = W("1.6" if aes else "1.4")
    text = b"Secret AES text" if aes else b"Secret RC4 text"
    content = zlib.compress(b"BT /F1 14 Tf 72 700 Td (" + text + b") Tj ET\n")
    w.add(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    w.add(2, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    w.add(3, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>")
    w.add(4, stream(b"/Filter /FlateDecode", enc(4, content)))
    w.add(5, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    title = b"Encrypted " + (b"AES" if aes else b"RC4")
    w.add(6, b"<< /Title <" + enc(6, title).hex().encode() + b"> >>")
    if aes:
        w.add(7, b"<< /Filter /Standard /V 4 /R 4 /Length 128 /CF << /StdCF << /CFM /AESV2 /AuthEvent /DocOpen /Length 16 >> >> "
                 b"/StmF /StdCF /StrF /StdCF /O <" + O.hex().encode() + b"> /U <" + U.hex().encode() + b"> /P %d >>" % P)
    else:
        w.add(7, b"<< /Filter /Standard /V 2 /R 3 /Length 128 /O <" + O.hex().encode() + b"> /U <" + U.hex().encode() +
              b"> /P %d >>" % P)
    return w.classic(1, 6, b" /Encrypt 7 0 R /ID [<%s> <%s>]" % (FILE_ID.hex().encode(), FILE_ID.hex().encode()))


def broken():
    w = W("1.3")
    w.add(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    w.add(2, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    w.add(3, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>")
    w.add(4, stream(b"", b"BT /F1 12 Tf 20 100 Td (Recovered by scanning) Tj ET"))
    w.add(5, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    b = bytearray(w.classic(1))
    i = b.find(b"xref\n")
    b[i:i + 4] = b"xreX"
    j = b.rfind(b"startxref\n") + 10
    b[j:j + 3] = b"999"
    return bytes(b)


def main():
    os.makedirs(OUT, exist_ok=True)
    files = {"basic.pdf": basic(), "modern.pdf": modern(), "rc4.pdf": encrypted(False), "broken.pdf": broken()}
    try:
        files["aes.pdf"] = encrypted(True)
    except ImportError:
        print("cryptography not installed: aes.pdf not regenerated")
    for n, b in files.items():
        with open(os.path.join(OUT, n), "wb") as f:
            f.write(b)
        print(n, len(b))


if __name__ == "__main__":
    main()
