"""Generate the .xlsb (BIFF12 / MS-XLSB) samples (dev tool; deterministic).

  python3 tools/gen_xlsb_samples.py            -> tests/samples/office/features.xlsb
                                                  tests/samples/office_encrypted/agile_features.xlsb (password "xlsb-пароль")

features.xlsb is written record by record to [MS-XLSB] (no Excel available on the box) and exercises:
* every cell record: BrtCellBlank/Rk/Error/Bool/Real/St/Isst/RString and the undocumented short forms 12-18,
  formula cells BrtFmlaNum/String/Bool/Error with cached values;
* formula tokens: PtgRef/Area (value + reference class), PtgRefN shared formula (BrtShrFmla + PtgExp),
  array formula (BrtArrFmla), PtgRef3d/Area3d via BrtExternSheet, PtgName (defined name, future function
  _xlfn.CONCAT + PtgFuncVar 255), PtgFunc/PtgFuncVar incl. BIFF12-only IFERROR, PtgAttr if/goto/sum/space,
  PtgArray constants, PtgList structured reference, whole-column area, absolute/mixed refs, PtgRefErr, PtgStr;
* shared strings (plain + rich), styles (BrtFmt custom date-time format, built-in date/percent/0.00 XFs);
* worksheet: dimension, hidden row + hidden column, merged cells, hyperlinks (external URL via rels +
  internal location + tooltip), comments part (authors, text), table part (Table1, columns), sheet states
  (visible / hidden), workbook defined names (comment, built-in Print_Area with local scope), docProps.
The cross-check (tools/crosscheck_xlsb.py) reads it independently with pyxlsb and LibreOffice.
"""
import io
import os
import struct
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "tests", "samples", "office", "features.xlsb")
OUT_ENC = os.path.join(ROOT, "tests", "samples", "office_encrypted", "agile_features.xlsb")
PASSWORD = "xlsb-пароль"


def varint(v, maxlen):
    out = bytearray()
    for _ in range(maxlen):
        b = v & 0x7F
        v >>= 7
        out.append(b | (0x80 if v else 0))
        if not v:
            break
    return bytes(out)


def rec(t, payload=b""):
    return varint(t, 2) + varint(len(payload), 4) + payload


def ws(s):
    return struct.pack("<I", len(s)) + s.encode("utf-16-le")


NULL = struct.pack("<I", 0xFFFFFFFF)


def u32(*v):
    return struct.pack("<" + "I" * len(v), *v)


def i32(*v):
    return struct.pack("<" + "i" * len(v), *v)


def color(rgb=(0, 0, 0)):
    return bytes([0x05, 0]) + struct.pack("<h", 0) + bytes(rgb) + b"\xff"  # xColorType=2 (RGB), fValidRGB


# ---------------------------------------------------------------- formula token helpers
def ref(r, c, rabs=False, cabs=False, cls=0x24):
    return bytes([cls]) + u32(r) + struct.pack("<H", c | (0 if rabs else 0x8000) | (0 if cabs else 0x4000))


def area(r1, r2, c1, c2, cls=0x25, abs_=False):
    f = 0 if abs_ else 0xC000
    return bytes([cls]) + u32(r1, r2) + struct.pack("<HH", c1 | f, c2 | f)


def refn(dr, dc, cls=0x2C):
    return bytes([cls]) + i32(dr) + struct.pack("<H", (dc & 0x3FFF) | 0xC000)


def ref3d(ixti, r, c, abs_=True):
    return bytes([0x3A]) + struct.pack("<H", ixti) + u32(r) + struct.pack("<H", c | (0 if abs_ else 0xC000))


def area3d(ixti, r1, r2, c1, c2, abs_=True):
    f = 0 if abs_ else 0xC000
    return bytes([0x3B]) + struct.pack("<H", ixti) + u32(r1, r2) + struct.pack("<HH", c1 | f, c2 | f)


def pint(v):
    return b"\x1e" + struct.pack("<H", v)


def pnum(v):
    return b"\x1f" + struct.pack("<d", v)


def pstr(s):
    return b"\x17" + struct.pack("<H", len(s)) + s.encode("utf-16-le")


def func(fid):
    return b"\x41" + struct.pack("<H", fid)


def funcvar(argc, fid):
    return b"\x42" + bytes([argc]) + struct.pack("<H", fid)


def attr(grbit, w=0):
    return b"\x19" + bytes([grbit]) + struct.pack("<H", w)


def fml(rgce, rgcb=b""):
    return u32(len(rgce)) + rgce + u32(len(rgcb)) + rgcb


def exp(row):
    return fml(b"\x01" + u32(row))


def if_formula(cond, a, b):
    """IF(cond, a, b) with tAttrIf / tAttrGoto jump offsets as Excel writes them."""
    fv = funcvar(3, 1)
    goto_len = 4
    t_goto = attr(0x08, len(b) + len(fv) - 1)
    t_if = attr(0x02, len(a) + goto_len)
    return cond + t_if + a + t_goto + b + fv


# ---------------------------------------------------------------- cells
def cell(col, xf=0):
    return u32(col, xf)


def short(xf=0):
    return u32(xf)


def rk_int(v):
    return u32((v << 2) | 2)


def rk_x100(v100):
    return u32((v100 << 2) | 3)


def row_hdr(r, hidden=False):
    return rec(0, u32(r, 0) + struct.pack("<H", 300) + bytes([0, 0x10 if hidden else 0, 0]) + u32(0))


SST = ["Name", "Value", "Item", "Qty", "apple", "pear", "merged title", "rich text bold"]


def s(i):
    return SST.index(i)


def workbook():
    b = rec(131)
    b += rec(128, b"\0" * 16 + ws("xl") + ws("7") + ws("7") + ws("27328"))
    b += rec(153, u32(0) + b"\0" * 8 + u32(0xFFFFFFFF) + ws("ThisWorkbook"))
    b += rec(143)
    for i, (state, name) in enumerate([(0, "Sheet1"), (0, "Data"), (1, "Hidden")]):
        b += rec(156, u32(state, i + 1) + ws(f"rId{i + 1}") + ws(name))
    b += rec(144)
    b += rec(353) + rec(357) + rec(362, u32(3) + struct.pack("<Iii", 0, 0, 0) + struct.pack("<Iii", 0, 1, 1) +
                                       struct.pack("<Iii", 0, -2, -2)) + rec(354)
    # names: 1 myName = Data!$A$1 (comment), 2 _xlnm.Print_Area local to Sheet1, 3 _xlfn.CONCAT future function
    b += rec(39, u32(0) + b"\0" + u32(0xFFFFFFFF) + ws("myName") + fml(ref3d(1, 0, 0)) + ws("the first data value"))
    b += rec(39, u32(0x20) + b"\0" + u32(0) + ws("Print_Area") + fml(area3d(0, 0, 4, 0, 3)) + NULL)
    b += rec(39, u32(0x1 | 0x2 | (1 << 17) | (14 << 6)) + b"\0" + u32(0xFFFFFFFF) + ws("_xlfn.CONCAT") + fml(b"\x1c\x1d") + NULL)
    b += rec(157, u32(191029, 1, 100) + struct.pack("<d", 0.001) + i32(1) + struct.pack("<H", 0x6A))  # fRefA1 | fFullPrec | fSaveRecalc | fMTREnabled
    b += rec(132)
    return b


def sst():
    b = rec(159, u32(len(SST) + 3, len(SST)))
    for x in SST:
        if x.startswith("rich"):
            b += rec(19, b"\x01" + ws(x) + u32(2) + struct.pack("<HH", 0, 0) + struct.pack("<HH", 5, 1))
        else:
            b += rec(19, b"\x00" + ws(x))
    return b + rec(160)


def styles():
    b = rec(278)
    b += rec(615, u32(1)) + rec(44, struct.pack("<H", 164) + ws("yyyy\\-mm\\-dd\\ hh:mm")) + rec(616)
    font = struct.pack("<HHHH", 220, 0, 400, 0) + bytes([0, 2, 1, 0]) + color() + b"\x02" + ws("Calibri")
    bold = struct.pack("<HHHH", 220, 0, 700, 0) + bytes([0, 2, 1, 0]) + color() + b"\x02" + ws("Calibri")
    b += rec(611, u32(2)) + rec(43, font) + rec(43, bold) + rec(612)
    fill = u32(0) + color() + color((255, 255, 255)) + u32(0) + struct.pack("<5d", 0, 0, 0, 0, 0) + u32(0)
    b += rec(603, u32(2)) + rec(45, fill) + rec(45, u32(17) + fill[4:]) + rec(604)
    border = b"\0" + (b"\0\0" + color()) * 5
    b += rec(613, u32(1)) + rec(46, border) + rec(614)

    def xf(parent, fmt, font=0):
        return rec(47, struct.pack("<HHHHHBBHBB", parent, fmt, font, 0, 0, 0, 0, 0x1010, 0, 0))
    b += rec(626, u32(1)) + xf(0xFFFF, 0) + rec(627)
    # cell XFs: 0 General, 1 yyyy-mm-dd (14), 2 custom date-time (164), 3 0% (9), 4 0.00 (2), 5 bold
    b += rec(617, u32(6)) + xf(0, 0) + xf(0, 14) + xf(0, 164) + xf(0, 9) + xf(0, 2) + xf(0, 0, 1) + rec(618)
    b += rec(619, u32(1)) + rec(48, u32(0) + struct.pack("<HB", 1, 0xFF) + ws("Normal")) + rec(620)
    return b + rec(279)


def sheet1():
    b = rec(129) + rec(147, b"\x00\x00\x00" + color() + u32(0xFFFFFFFF, 0xFFFFFFFF) + ws("Sheet1"))
    b += rec(148, u32(0, 10, 0, 16))
    b += rec(390) + rec(60, u32(7, 7, 2560, 0) + struct.pack("<H", 1)) + rec(391)
    b += rec(145)
    # row 1: strings
    b += row_hdr(0)
    b += rec(7, cell(0, 5) + u32(s("Name"))) + rec(18, short(5) + u32(s("Value"))) + rec(6, cell(2) + ws("inline text"))
    b += rec(62, cell(3) + b"\x01" + ws("rich cell") + u32(1) + struct.pack("<HH", 0, 1))
    # row 2: numbers  A2 RK int 42, B2 short RK 0.01 (x100), C2 real pi, D2 short real -1.5e-7
    b += row_hdr(1)
    b += rec(2, cell(0) + rk_int(42)) + rec(13, short() + rk_x100(1)) + rec(5, cell(2, 4) + struct.pack("<d", 3.14159265358979))
    b += rec(16, short() + struct.pack("<d", -1.5e-7))
    # row 3: bool/error/blank/short string
    b += row_hdr(2)
    b += rec(4, cell(0) + b"\x01") + rec(15, short() + b"\x00") + rec(3, cell(2) + b"\x07") + rec(14, short() + b"\x2a")
    b += rec(1, cell(4, 5)) + rec(12, short(5)) + rec(17, short() + ws("short st"))
    # row 4: dates / percent
    b += row_hdr(3)
    b += rec(5, cell(0, 2) + struct.pack("<d", 45000.5)) + rec(2, cell(1, 1) + rk_int(45000)) + rec(2, cell(2, 3) + rk_x100(25))
    # row 5: formulas
    b += row_hdr(4)
    b += rec(9, cell(0) + struct.pack("<d", 42.02) + b"\0\0" + fml(ref(1, 0, cls=0x44) + ref(1, 1, cls=0x44) + pint(2) + b"\x05" + b"\x03"))
    b += rec(8, cell(1) + ws("Name x") + b"\0\0" + fml(ref(0, 0, cls=0x44) + pstr(" x") + b"\x08"))
    b += rec(10, cell(2) + b"\x01" + b"\0\0" + fml(ref(2, 0, cls=0x44) + b"\x1d\x01" + b"\x0b"))
    b += rec(11, cell(3) + b"\x07" + b"\0\0" + fml(pint(1) + pint(0) + b"\x06"))
    b += rec(9, cell(4) + struct.pack("<d", 42 + 0.01 + 3.14159265358979 - 1.5e-7) + b"\0\0" + fml(area(1, 1, 0, 3) + attr(0x10)))
    b += rec(8, cell(5) + ws("big") + b"\0\0" + fml(if_formula(ref(1, 0, cls=0x44) + pint(1) + b"\x0d", pstr("big"), pstr("small"))))
    b += rec(9, cell(6) + struct.pack("<d", 7) + b"\0\0" + fml(ref3d(1, 1, 1, abs_=False)))
    b += rec(9, cell(7) + struct.pack("<d", 6) + b"\0\0" + fml(area3d(1, 0, 2, 0, 0) + funcvar(1, 4)))
    b += rec(9, cell(8) + struct.pack("<d", 2) + b"\0\0" + fml(b"\x43" + u32(1) + pint(2) + b"\x05"))
    b += rec(9, cell(9) + struct.pack("<d", -1) + b"\0\0" + fml(pint(1) + pint(0) + b"\x06" + pint(1) + b"\x13" + func(480)))
    b += rec(9, cell(10) + struct.pack("<d", 42 + 45000.5 + 42.02 + 20 + 40 + 6) + b"\0\0" + fml(area(0, 0xFFFFF, 0, 0, abs_=False) + funcvar(1, 4)))
    b += rec(9, cell(11) + struct.pack("<d", 3.14) + b"\0\0" + fml(ref(1, 2, cls=0x44) + attr(0x40, 0x0100) + pint(2) + func(27)))
    arr = u32(2, 2) + b"".join(b"\x00" + struct.pack("<d", v) for v in (1, 2, 3, 4))
    b += rec(9, cell(12) + struct.pack("<d", 10) + b"\0\0" + fml(b"\x40" + b"\0" * 14 + funcvar(1, 4), arr))
    b += rec(9, cell(13) + struct.pack("<d", 15) + b"\0\0" + fml(b"\x18\x19" + struct.pack("<HHIHH", 0, 1 | (4 << 2), 1, 1, 1) + funcvar(1, 4)))
    b += rec(9, cell(14) + struct.pack("<d", 126) + b"\0\0" + fml(ref(1, 0, True, True) + ref(1, 0, True, False) + b"\x03" + ref(1, 0, False, True) + b"\x03"))
    b += rec(11, cell(15) + b"\x17" + b"\0\0" + fml(b"\x2a" + u32(0) + struct.pack("<H", 0)))
    b += rec(8, cell(16) + ws("Nameinline text") + b"\0\0" + fml(b"\x43" + u32(3) + ref(0, 0) + ref(0, 2) + funcvar(3, 255)))
    # rows 7-9: shared formula A7:A9 = B7*2 (PtgExp + BrtShrFmla), array formula B7:B8 {=C7:C8*10}
    shr = fml(refn(0, 1, 0x4C) + pint(2) + b"\x05")
    for r in (6, 7, 8):
        b += row_hdr(r, hidden=(r == 8))
        b += rec(9, cell(0) + struct.pack("<d", {6: 20, 7: 40, 8: 6}[r]) + b"\0\0" + exp(6))
        if r == 6:
            b += rec(427, u32(6, 8, 0, 0) + shr)
        if r in (6, 7):
            b += rec(9, cell(1) + struct.pack("<d", (r - 5) * 10) + b"\0\0" + exp(6))
            if r == 6:
                b += rec(426, u32(6, 7, 1, 1) + b"\x00" + fml(area(6, 7, 2, 2, cls=0x65) + pint(10) + b"\x05"))
        else:
            b += rec(2, cell(1) + rk_int(3))
        b += rec(2, cell(2) + rk_int(r - 5))
    # row 11: merged title
    b += row_hdr(10) + rec(7, cell(0, 5) + u32(s("merged title")))
    b += rec(146)
    b += rec(177, u32(1)) + rec(176, u32(10, 10, 0, 2)) + rec(178)
    b += rec(494, u32(0, 0, 0, 0) + ws("rId1") + ws("") + ws("example site") + ws("Name"))
    b += rec(494, u32(0, 0, 2, 2) + NULL + ws("Data!A1") + ws("") + ws("inline text"))
    return b + rec(130)


def sheet2():
    b = rec(129) + rec(148, u32(0, 2, 0, 4)) + rec(145)
    b += row_hdr(0) + rec(2, cell(0) + rk_int(1)) + rec(7, cell(3, 5) + u32(s("Item"))) + rec(18, short(5) + u32(s("Qty")))
    b += row_hdr(1) + rec(2, cell(0) + rk_int(2)) + rec(2, cell(1) + rk_int(7)) + rec(7, cell(3) + u32(s("apple"))) + rec(13, short() + rk_int(10))
    b += row_hdr(2) + rec(2, cell(0) + rk_int(3)) + rec(7, cell(3) + u32(s("pear"))) + rec(13, short() + rk_int(5))
    b += rec(146)
    b += rec(660, u32(1)) + rec(661, ws("rId1")) + rec(662)
    return b + rec(130)


def sheet3():
    return rec(129) + rec(148, u32(0, 0, 0, 0)) + rec(145) + row_hdr(0) + rec(6, cell(0) + ws("hidden sheet text")) + rec(146) + rec(130)


def table1():
    b = rec(343, u32(0, 2, 3, 4) + u32(0, 1, 1, 0) + u32(0) + u32(0xFFFFFFFF) * 6 + u32(0) + ws("Table1") + ws("Table1") + NULL + NULL + NULL + NULL)
    b += rec(345, u32(2))
    for i, nm in enumerate(["Item", "Qty"]):
        b += rec(347, u32(i + 1, 0) + u32(0xFFFFFFFF) * 3 + u32(0) + ws(nm) + NULL + NULL + NULL + NULL + NULL) + rec(348)
    b += rec(346)
    return b + rec(344)


def comments():
    b = rec(628) + rec(630) + rec(632, ws("Matt")) + rec(632, ws("Reviewer")) + rec(631) + rec(633)
    b += rec(635, u32(0) + u32(1, 1, 0, 0) + b"\0" * 16) + rec(637, b"\x00" + ws("number cell note")) + rec(636)
    b += rec(635, u32(1) + u32(4, 4, 5, 5) + b"\0" * 16) + rec(637, b"\x00" + ws("IF formula\nsecond line")) + rec(636)
    return b + rec(634) + rec(629)


CT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="bin" ContentType="application/vnd.ms-excel.sheet.binary.macroEnabled.main"/><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/worksheets/sheet1.bin" ContentType="application/vnd.ms-excel.worksheet"/><Override PartName="/xl/worksheets/sheet2.bin" ContentType="application/vnd.ms-excel.worksheet"/><Override PartName="/xl/worksheets/sheet3.bin" ContentType="application/vnd.ms-excel.worksheet"/><Override PartName="/xl/styles.bin" ContentType="application/vnd.ms-excel.styles"/><Override PartName="/xl/sharedStrings.bin" ContentType="application/vnd.ms-excel.sharedStrings"/><Override PartName="/xl/comments1.bin" ContentType="application/vnd.ms-excel.comments"/><Override PartName="/xl/tables/table1.bin" ContentType="application/vnd.ms-excel.table"/><Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/><Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/></Types>"""
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def rels(items):
    x = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    for rid, typ, tgt, *ext in items:
        x += f'<Relationship Id="{rid}" Type="{typ}" Target="{tgt}"' + (' TargetMode="External"' if ext else "") + "/>"
    return x + "</Relationships>"


CORE = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:title>XLSB feature sample</dc:title><dc:creator>a2t gen_xlsb_samples</dc:creator><dcterms:created xsi:type="dcterms:W3CDTF">2026-11-26T07:30:00Z</dcterms:created></cp:coreProperties>"""
APP = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>Microsoft Excel</Application></Properties>"""


def build() -> bytes:
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as z:
        def add(name, data):
            zi = zipfile.ZipInfo(name, (2026, 11, 26, 10, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, data)
        add("[Content_Types].xml", CT)
        add("_rels/.rels", rels([("rId1", R + "/officeDocument", "xl/workbook.bin"),
                                 ("rId2", "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties", "docProps/core.xml"),
                                 ("rId3", R + "/extended-properties", "docProps/app.xml")]))
        add("xl/_rels/workbook.bin.rels", rels([("rId1", R + "/worksheet", "worksheets/sheet1.bin"), ("rId2", R + "/worksheet", "worksheets/sheet2.bin"),
                                                ("rId3", R + "/worksheet", "worksheets/sheet3.bin"), ("rId4", R + "/styles", "styles.bin"),
                                                ("rId5", R + "/sharedStrings", "sharedStrings.bin")]))
        add("xl/workbook.bin", workbook())
        add("xl/sharedStrings.bin", sst())
        add("xl/styles.bin", styles())
        add("xl/worksheets/sheet1.bin", sheet1())
        add("xl/worksheets/_rels/sheet1.bin.rels", rels([("rId1", R + "/hyperlink", "https://example.com/a2t?x=1", True),
                                                          ("rId2", R + "/comments", "../comments1.bin")]))
        add("xl/worksheets/sheet2.bin", sheet2())
        add("xl/worksheets/_rels/sheet2.bin.rels", rels([("rId1", R + "/table", "../tables/table1.bin")]))
        add("xl/worksheets/sheet3.bin", sheet3())
        add("xl/comments1.bin", comments())
        add("xl/tables/table1.bin", table1())
        add("docProps/core.xml", CORE)
        add("docProps/app.xml", APP)
    return bio.getvalue()


def main():
    data = build()
    with open(OUT, "wb") as f:
        f.write(data)
    print(OUT, len(data))
    try:
        import msoffcrypto  # noqa: F401 - independent encryptor (a2t-devvenv)
        from msoffcrypto.format.ooxml import OOXMLFile
        out = io.BytesIO()
        OOXMLFile(io.BytesIO(data)).encrypt(PASSWORD, out)
        enc = out.getvalue()
        how = "msoffcrypto-tool"
    except ImportError:
        sys.path.insert(0, HERE)
        from encrypt_ooxml import encrypt_agile
        enc = encrypt_agile(data, PASSWORD, "SHA512", 256, spin=2000)
        how = "tools/encrypt_ooxml.py"
    with open(OUT_ENC, "wb") as f:
        f.write(enc)
    print(OUT_ENC, len(enc), how)


if __name__ == "__main__":
    main()
