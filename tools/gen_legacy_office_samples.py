"""Generate the legacy binary Office samples in tests/samples/legacy_office/ (dev tool; deterministic).

  python3 tools/gen_legacy_office_samples.py [--soffice]

* synthetic_pieces.doc  - hand-built Word 97 file (tools/cfbwrite.py): piece table with ANSI (compressed) and UTF-16 pieces
                          stored out of file order, Cyrillic text, a HYPERLINK field, a footnote with its reference;
* synthetic_edits.ppt   - hand-built PowerPoint 97 file: two slides + notes, a hidden slide flag, outline + drawing text, and
                          an incremental save (second UserEditAtom / PersistDirectoryAtom replacing slide 1);
* xlwt_features.xls     - written by xlwt (if importable): dates, formulas, merged cells, hidden sheet, booleans, unicode,
                          a shared-string table long enough to need CONTINUE records;
* lo_sample.doc/.xls/.ppt (--soffice) - LibreOffice conversions of tests/samples/office/sample.docx/.xlsx and of a small
                          python-pptx deck (title, bullets, notes, hidden slide;
                          re-packed without LibreOffice's 0.6 MB SummaryInformation thumbnail).
"""
import datetime
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from cfbwrite import build_cfb  # noqa: E402

OUT = os.path.join(HERE, "..", "tests", "samples", "legacy_office")


# ------------------------------------------------------------------ .doc
def fib(ccp_text, ccp_ftn, fclcb: dict, fc_min=0x400, fc_mac=0):
    base = struct.pack("<HHHHHHHIBBHHII", 0xA5EC, 0xC1, 0, 0x0419, 0, 0x0200 | 0x0004, 0xBF, 0, 0, 0, 0, 0, 0, 0)
    rgw = struct.pack("<H", 14) + b"\0" * 28
    lw = [0] * 22
    lw[0], lw[3], lw[4] = fc_mac, ccp_text, ccp_ftn
    rglw = struct.pack("<H", 22) + struct.pack("<22i", *lw)
    from importlib import util
    names = None
    spec = util.spec_from_file_location("ld", os.path.join(HERE, "..", "src", "a2t", "formats", "legacy_doc.py"))
    src = open(spec.origin, encoding="utf-8").read()
    start = src.index("FCLCB_NAMES = [")
    names = eval(src[start + len("FCLCB_NAMES = "):src.index("]", start) + 1])  # noqa: S307 - own source, a list literal
    pairs = b"".join(struct.pack("<II", *fclcb.get(n, (0, 0))) for n in names[:93])
    return base + rgw + rglw + struct.pack("<H", 93) + pairs + struct.pack("<HH", 0, 0)


def synthetic_doc(table_prefix: bytes = b"") -> bytes:
    """table_prefix: bytes reserved at the start of the table stream (room for an encryption header)."""
    # story text (CPs): main text, then the footnote story
    p1 = "Legacy Word sample. "                                  # ANSI piece A
    p2 = "Привет, мир! Юникод-фрагмент.\r"                      # Unicode piece B
    p3 = ("See \x13 HYPERLINK \"https://q0id.com/\" \x14q0id site\x15 for more.\x02 End of main text.\r")  # ANSI piece C
    main = p1 + p2 + p3
    ftn = "\x02 A footnote with Ünïcødé text.\r"
    tail = "\r"  # final paragraph mark after the subsidiary stories
    ccp_text, ccp_ftn = len(main), len(ftn)
    # stream layout: FIB, then piece C (ANSI), then piece B (UTF-16), then piece A + footnote (ANSI) -> out of CP order
    c_bytes = p3.encode("cp1252")
    b_bytes = p2.encode("utf-16-le")
    a_bytes = (p1 + ftn + tail).encode("cp1252")
    head_len = 0x400
    fc_c = head_len
    fc_b = fc_c + len(c_bytes)
    fc_a = fc_b + len(b_bytes)
    end = fc_a + len(a_bytes)
    # pieces in CP order: A(p1), B, C, A'(ftn+tail)
    cps = [0, len(p1), len(p1) + len(p2), len(main), len(main) + len(ftn) + len(tail)]
    pcds = [(fc_a, True), (fc_b, False), (fc_c, True), (fc_a + len(p1), True)]
    plc = struct.pack(f"<{len(cps)}I", *cps)
    for fc_, comp in pcds:
        plc += struct.pack("<HIH", 0, (fc_ * 2 | 0x40000000) if comp else fc_, 0)
    clx = b"\x02" + struct.pack("<I", len(plc)) + plc
    ref_cp = main.index("\x02")
    plcffnd_ref = struct.pack("<II", ref_cp, ccp_text) + struct.pack("<H", 1)
    plcffnd_txt = struct.pack("<III", 0, ccp_ftn - 1, ccp_ftn)
    table = table_prefix
    fcl = {}
    for name, blob in (("Clx", clx), ("PlcffndRef", plcffnd_ref), ("PlcffndTxt", plcffnd_txt)):
        fcl[name] = (len(table), len(blob))
        table += blob
    f = fib(ccp_text, ccp_ftn, fcl, fc_mac=end)
    assert len(f) <= head_len
    word = f + b"\0" * (head_len - len(f)) + c_bytes + b_bytes + a_bytes
    return build_cfb({"WordDocument": word, "1Table": table})


# ------------------------------------------------------------------ .ppt
def rec(t, body=b"", ver=0, inst=0):
    return struct.pack("<HHI", (inst << 4) | ver, t, len(body)) + body


def cont(t, kids, inst=0):
    return rec(t, b"".join(kids), 0xF, inst)


def text_atoms(kind, text):
    body = rec(3999, struct.pack("<I", kind))
    try:
        body += rec(4008, text.encode("latin-1"))
    except UnicodeEncodeError:
        body += rec(4000, text.encode("utf-16-le"))
    return body


def shape(kind, text, ph=None):
    kids = [rec(0xF00A, struct.pack("<II", 1024, 0), 2, 1)]
    if ph is not None:
        kids.append(cont(0xF011, [rec(3011, struct.pack("<IBBH", 0, ph, 0, 0))]))
    kids.append(cont(0xF00D, [text_atoms(kind, text)]))
    return cont(0xF004, kids)


def drawing(shapes):
    return cont(1036, [cont(0xF002, [rec(0xF008, struct.pack("<II", len(shapes), 1024), 0, 1), cont(0xF003, shapes)])])


def slide(shapes, notes_id=0, hidden=False):
    kids = [rec(1007, struct.pack("<I8BIIHH", 16, *([0] * 8), 0x80000000, notes_id, 7, 0), 2)]
    if hidden:
        kids.append(rec(1017, struct.pack("<IIHHB3x", 0, 0, 0, 4, 0)))
    kids.append(drawing(shapes))
    return cont(1006, kids)


def notes(slide_id, text):
    return cont(1008, [rec(1009, struct.pack("<IHH", slide_id, 7, 0), 1), drawing([shape(2, text, 12)])])


def synthetic_ppt() -> bytes:
    out = bytearray()
    offsets = {}

    def put(pid, blob):
        offsets[pid] = len(out)
        out.extend(blob)

    s1_title, s2_title = "Legacy PowerPoint sample", "Second slide"
    slwt = cont(4080, [rec(1011, struct.pack("<IIiII", 3, 0, 0, 256, 0)), text_atoms(0, s1_title), text_atoms(1, "Outline-only body text"),
                       rec(1011, struct.pack("<IIiII", 4, 0, 0, 257, 0)), text_atoms(0, s2_title)], 0)
    notes_list = cont(4080, [rec(1011, struct.pack("<IIiII", 5, 0, 0, 256, 0))], 2)
    hyper = cont(1033, [rec(1034, struct.pack("<I", 1)),
                        cont(4055, [rec(4051, struct.pack("<I", 1)), rec(4026, "q0id".encode("utf-16-le"), 0, 0),
                                    rec(4026, "https://q0id.com/".encode("utf-16-le"), 0, 1)])])
    doc = cont(1000, [rec(1001, struct.pack("<iiii", 5760, 4320, 0, 0) + b"\0" * 24, 1), hyper, slwt, notes_list,
                      rec(1002)])
    put(1, doc)
    put(3, slide([shape(0, "Old title (superseded)", 13)], notes_id=256))
    put(4, slide([shape(0, s2_title, 13), shape(1, "Привет из второго слайда\rSecond paragraph", 14)], hidden=True))
    put(5, notes(256, "Speaker notes for slide one."))
    d1 = len(out)
    out += rec(6002, struct.pack("<I", 1 | (1 << 20)) + struct.pack("<I", offsets[1]) + struct.pack("<I", 3 | (3 << 20))
               + struct.pack("<III", offsets[3], offsets[4], offsets[5]))
    e1 = len(out)
    out += rec(4085, struct.pack("<IHBBIIIIHH", 256, 0, 0, 3, 0, d1, 1, 6, 1, 0))
    # incremental save: slide 1 rewritten
    put(3, slide([shape(0, s1_title, 13), shape(4, "Text box with Ünïcødé ✓")], notes_id=256))
    d2 = len(out)
    out += rec(6002, struct.pack("<I", 3 | (1 << 20)) + struct.pack("<I", offsets[3]))
    e2 = len(out)
    out += rec(4085, struct.pack("<IHBBIIIIHH", 256, 0, 0, 3, e1, d2, 1, 6, 1, 0))
    user = b"q0s"
    cu = rec(4086, struct.pack("<IIIHHBBH", 20, 0xE391C05F, e2, len(user), 0x03F4, 3, 0, 0) + user + struct.pack("<I", 8)
             + user.decode().encode("utf-16-le"))
    return build_cfb({"PowerPoint Document": bytes(out), "Current User": cu})


# ------------------------------------------------------------------ .xls (xlwt)
def xlwt_xls(path):
    import xlwt
    wb = xlwt.Workbook(encoding="utf-8")
    ws = wb.add_sheet("Data")
    hid = wb.add_sheet("Hidden")
    hid.write(0, 0, "secret value")
    hid.visibility = 1
    bold = xlwt.easyxf("font: bold on")
    datef = xlwt.easyxf(num_format_str="YYYY-MM-DD")
    money = xlwt.easyxf(num_format_str="#,##0.00")
    for c, h in enumerate(["Item", "Date", "Price", "Qty", "Total", "Flag"]):
        ws.write(0, c, h, bold)
    rows = [("Кисть", datetime.date(2026, 11, 1), 12.5, 3, True), ("Холст ✓", datetime.date(2026, 11, 2), 40.0, 1, False),
            ("Q0 brush", datetime.datetime(2026, 11, 3, 14, 30), 0.125, 8, True)]
    for r, (a, d, p, q, f) in enumerate(rows, 1):
        ws.write(r, 0, a)
        ws.write(r, 1, d, datef)
        ws.write(r, 2, p, money)
        ws.write(r, 3, q)
        ws.write(r, 4, xlwt.Formula(f"C{r + 1}*D{r + 1}"))
        ws.write(r, 5, f)
    ws.write(4, 3, "Sum")
    ws.write(4, 4, xlwt.Formula("SUM(E2:E4)"))
    ws.write(5, 4, xlwt.Formula('IF(E5>50,"big","small")'))
    ws.write(6, 4, xlwt.Formula("Hidden!A1&\" + \"&TEXT(B2,\"yyyy\")"))
    ws.write_merge(8, 9, 0, 2, "Merged block A9:C10")
    ws.write(10, 0, 1e-7)
    ws.write(10, 1, -123456789.25)
    ws.write(10, 2, 2 ** 40)
    big = wb.add_sheet("Strings")
    for i in range(1200):  # > 8224 bytes of unique strings -> SST CONTINUE records
        big.write(i, 0, f"unique string number {i:04d} — ёжик {i * 7919 % 10007}")
    wb.save(path)


# ------------------------------------------------------------------ LibreOffice
def soffice_convert(src, fmt, outdir):
    so = shutil.which("soffice")
    if not so:
        return None
    with tempfile.TemporaryDirectory() as prof, tempfile.TemporaryDirectory() as t:
        subprocess.run([so, "--headless", f"-env:UserInstallation=file://{prof}", "--convert-to", fmt, "--outdir", t, src],
                       capture_output=True, timeout=180)
        out = os.path.join(t, os.path.splitext(os.path.basename(src))[0] + "." + fmt.split(":")[0])
        if os.path.exists(out):
            dst = os.path.join(outdir, "lo_" + os.path.basename(out))
            shutil.copy(out, dst)
            return dst
    return None


def shrink_without_thumbnail(path):
    """LibreOffice stores a ~0.6 MB uncompressed thumbnail in SummaryInformation; the fuzz harness skips files > 400 KB,
    so the deck is re-packed (own CFB writer) without that one stream."""
    import olefile
    o = olefile.OleFileIO(path)
    tree = {}
    for parts in o.listdir():
        if parts == ["\x05SummaryInformation"]:
            continue
        d = tree
        for p in parts[:-1]:
            d = d.setdefault(p, {})
        d[parts[-1]] = o.openstream(parts).read()
    o.close()
    open(path, "wb").write(build_cfb(tree))


def small_pptx(path):
    from pptx import Presentation
    pr = Presentation()
    s = pr.slides.add_slide(pr.slide_layouts[0])
    s.shapes.title.text = "q0idmation deck"
    s.placeholders[1].text = "Converted by LibreOffice"
    s = pr.slides.add_slide(pr.slide_layouts[1])
    s.shapes.title.text = "Components"
    tf = s.placeholders[1].text_frame
    tf.text = "q0editor"
    tf.add_paragraph().text = "q0player"
    s.notes_slide.notes_text_frame.text = "Mention the Discord community."
    s = pr.slides.add_slide(pr.slide_layouts[5])
    s.shapes.title.text = "Hidden slide"
    s._element.set("show", "0")
    pr.save(path)


def main():
    os.makedirs(OUT, exist_ok=True)
    open(os.path.join(OUT, "synthetic_pieces.doc"), "wb").write(synthetic_doc())
    open(os.path.join(OUT, "synthetic_edits.ppt"), "wb").write(synthetic_ppt())
    try:
        xlwt_xls(os.path.join(OUT, "xlwt_features.xls"))
    except ImportError:
        print("xlwt not installed: xlwt_features.xls not regenerated")
    if "--soffice" in sys.argv:
        office = os.path.join(HERE, "..", "tests", "samples", "office")
        soffice_convert(os.path.join(office, "sample.docx"), "doc", OUT)
        soffice_convert(os.path.join(office, "sample.xlsx"), "xls", OUT)
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "deck.pptx")
            try:
                small_pptx(p)
                dst = soffice_convert(p, "ppt", OUT)
                if dst:
                    shrink_without_thumbnail(dst)
            except ImportError:
                print("python-pptx not installed: lo_deck.ppt not regenerated")
    for f in sorted(os.listdir(OUT)):
        print(f, os.path.getsize(os.path.join(OUT, f)))


if __name__ == "__main__":
    main()
