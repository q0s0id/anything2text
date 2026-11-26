"""Hand-built Outlook .msg samples for tests/samples/msg/ ([MS-OXMSG] property streams on a CFB written by
tools/cfbwrite.py; compressed RTF made by the small LZFu compressor below):

* note.msg  IPM.Note, unicode properties, sender + To/Cc recipients, PR_BODY, PR_HTML, PR_RTF_COMPRESSED (LZFu,
            HTML-encapsulated), transport headers, submit time, importance, message id, named properties
            (PS_PUBLIC_STRINGS "Keywords" multi-valued -> categories; PSETID_Common LID 0x8580), attachments: PNG
            by value, embedded message (method 5, with its own attachment), OLE object (method 6, Ole10Native package).
* notmsg.msg  a plain compound file with a .msg name (generic CFB fallback).
* ansi.msg  string8 properties in codepage 1251, PR_RTF_COMPRESSED stored uncompressed (MELA), no PR_BODY.

  python3 tools/gen_msg_samples.py [outdir]
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from cfbwrite import build_cfb  # noqa: E402

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360f8cfc000000301010018dd8db00000000049454e44ae426082")
INIT = (b"{\\rtf1\\ansi\\mac\\deff0\\deftab720{\\fonttbl;}{\\f0\\fnil \\froman \\fswiss \\fmodern \\fscript \\fdecor MS Sans Serif"
        b"SymbolArialTimes New RomanCourier{\\colortbl\\red0\\green0\\blue0\r\n\\par \\pard\\plain\\f0\\fs20\\b\\i\\u\\tab\\tx")
MSG_CLSID = bytes.fromhex("0b0d020000000000c000000000000046")


def lzfu_compress(raw: bytes) -> bytes:
    import zlib
    d = bytearray(4096)
    d[:len(INIT)] = INIT
    w = len(INIT)
    out = bytearray()
    i = 0
    tokens = []
    while i < len(raw):
        best_len, best_off = 0, 0
        for off in range(4096):
            if off == w:
                continue
            k = 0
            sim = {}
            while k < 17 and i + k < len(raw):
                pos = (off + k) & 0xFFF
                c = sim.get(pos, d[pos])
                if c != raw[i + k]:
                    break
                sim[(w + k) & 0xFFF] = c
                k += 1
            if k > best_len:
                best_len, best_off = k, off
                if k == 17:
                    break
        if best_len >= 2:
            tokens.append((True, (best_off << 4) | (best_len - 2)))
            for k in range(best_len):
                d[w] = d[(best_off + k) & 0xFFF] if True else 0
                w = (w + 1) & 0xFFF
            i += best_len
        else:
            tokens.append((False, raw[i]))
            d[w] = raw[i]
            w = (w + 1) & 0xFFF
            i += 1
    tokens.append((True, w << 4))  # end marker: reference to the write position
    for j in range(0, len(tokens), 8):
        grp = tokens[j:j + 8]
        ctrl = sum(1 << b for b, (ref, _) in enumerate(grp) if ref)
        out.append(ctrl)
        for ref, v in grp:
            out += struct.pack(">H", v) if ref else bytes([v])
    crc = zlib.crc32(bytes(out), 0xFFFFFFFF) ^ 0xFFFFFFFF
    return struct.pack("<IIII", len(out) + 12, len(raw), 0x75465A4C, crc) + bytes(out)


def mela(raw: bytes) -> bytes:
    return struct.pack("<IIII", len(raw) + 12, len(raw), 0x414C454D, 0) + raw


def ft(y, mo, d, h, mi):
    import datetime as dt
    delta = dt.datetime(y, mo, d, h, mi, tzinfo=dt.timezone.utc) - dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 10_000_000


class Props:
    """Collect properties of one object -> (__properties_version1.0 bytes, {stream name: bytes})."""

    def __init__(self, enc="utf-16"):
        self.fixed = []
        self.streams = {}
        self.enc = enc

    def u(self, pid, s):  # PtypString
        b = s.encode("utf-16-le")  # streams carry no terminator; the property entry's size counts it
        self.streams[f"__substg1.0_{pid:04X}001F"] = b
        self.fixed.append((pid << 16 | 0x001F, struct.pack("<II", len(b) + 2, 0)))

    def a(self, pid, s, cp="cp1251"):  # PtypString8
        b = s.encode(cp)
        self.streams[f"__substg1.0_{pid:04X}001E"] = b
        self.fixed.append((pid << 16 | 0x001E, struct.pack("<II", len(b) + 1, 0)))

    def bin(self, pid, b):
        self.streams[f"__substg1.0_{pid:04X}0102"] = b
        self.fixed.append((pid << 16 | 0x0102, struct.pack("<II", len(b), 0)))

    def i32(self, pid, v):
        self.fixed.append((pid << 16 | 0x0003, struct.pack("<iI", v, 0)))

    def b(self, pid, v):
        self.fixed.append((pid << 16 | 0x000B, struct.pack("<HHI", int(v), 0, 0)))

    def time(self, pid, v):
        self.fixed.append((pid << 16 | 0x0040, struct.pack("<Q", v)))

    def obj(self, pid):
        self.fixed.append((pid << 16 | 0x000D, struct.pack("<II", 0xFFFFFFFF, 0)))

    def multi_u(self, pid, vals):
        lens = b""
        for i, v in enumerate(vals):
            b = v.encode("utf-16-le")
            self.streams[f"__substg1.0_{pid:04X}101F-{i:08X}"] = b
            lens += struct.pack("<I", len(b) + 2)
        self.streams[f"__substg1.0_{pid:04X}101F"] = lens
        self.fixed.append((pid << 16 | 0x101F, struct.pack("<II", len(lens), 0)))

    def build(self, header: bytes):
        body = b"".join(struct.pack("<II", tag, 6) + v for tag, v in self.fixed)
        return {"__properties_version1.0": header + body, **self.streams}


def top_header(nrec, natt):
    return b"\0" * 8 + struct.pack("<IIII", nrec, natt, nrec, natt) + b"\0" * 8


def emb_header(nrec, natt):
    return b"\0" * 8 + struct.pack("<IIII", nrec, natt, nrec, natt)


def recipient(kind, name, email):
    p = Props()
    p.i32(0x0C15, kind)
    p.u(0x3001, name)
    p.u(0x3002, "SMTP")
    p.u(0x3003, email)
    p.u(0x39FE, email)
    return p.build(b"\0" * 8)


HTML_RTF = (r"{\rtf1\ansi\ansicpg1252\fromhtml1 \deff0{\fonttbl{\f0\fswiss Arial;}}"
            r"{\*\htmltag19 <html>}{\*\htmltag50 <body>}{\*\htmltag64 <p>}Hello from the {\*\htmltag84 <b>}\htmlrtf {\b \htmlrtf0 RTF\htmlrtf }\htmlrtf0 {\*\htmltag92 </b>} body.{\*\htmltag72 </p>}"
            r"{\*\htmltag58 </body>}{\*\htmltag27 </html>}}").encode("latin-1")


def note(out):
    p = Props()
    p.u(0x001A, "IPM.Note")
    p.u(0x0037, "q0editor beta.6 — привет")
    p.u(0x0E1D, "q0editor beta.6 — привет")
    p.u(0x0C1A, "Артем")
    p.u(0x0C1F, "q0s@q0id.com")
    p.u(0x0C1E, "SMTP")
    p.u(0x5D01, "q0s@q0id.com")
    p.u(0x0042, "Артем")
    p.u(0x0E04, "Goji")
    p.u(0x0E03, "Bob B")
    p.u(0x1000, "Hi Goji,\r\n\r\nThe Linux port lands in beta.6.\r\n")
    p.bin(0x1013, b"<html><head><meta charset=utf-8></head><body><h2>Release</h2><p>The <a href=\"https://q0id.com/\">Linux port</a> lands in beta.6.</p></body></html>")
    p.bin(0x1009, lzfu_compress(HTML_RTF))
    p.u(0x007D, "Received: from mail.q0id.com by mx.example.org; Thu, 26 Nov 2026 07:00:01 +0300\r\nMessage-ID: <beta6.msg@q0id.com>\r\n"
                "Subject: =?UTF-8?Q?q0editor_beta=2E6?=\r\nX-Mailer: Microsoft Outlook 16.0\r\n\r\n")
    p.u(0x1035, "<beta6.msg@q0id.com>")
    p.time(0x0039, ft(2026, 11, 26, 4, 0))
    p.time(0x0E06, ft(2026, 11, 26, 4, 0))
    p.i32(0x0017, 2)
    p.i32(0x3FDE, 65001)
    p.b(0x0E1F, True)
    p.multi_u(0x8000, ["q0", "release"])  # named: PS_PUBLIC_STRINGS "Keywords"
    p.i32(0x8001, 7)                       # named: PSETID_Common LID 0x8580 (custom test value)
    tree = p.build(top_header(2, 3))
    tree["__recip_version1.0_#00000000"] = recipient(1, "Goji", "goji@example.org")
    tree["__recip_version1.0_#00000001"] = recipient(2, "Bob B", "bob@example.org")
    a = Props()
    a.u(0x3707, "logo.png")
    a.u(0x3704, "logo.png")
    a.u(0x370E, "image/png")
    a.u(0x3712, "logo@q0id")
    a.i32(0x3705, 1)
    a.bin(0x3701, PNG)
    tree["__attach_version1.0_#00000000"] = a.build(b"\0" * 8)
    # embedded message with its own attachment
    e = Props()
    e.u(0x001A, "IPM.Note")
    e.u(0x0037, "Original question")
    e.u(0x0C1A, "Bob B")
    e.u(0x0C1F, "bob@example.org")
    e.u(0x1000, "Does q0player embed in any site?")
    e.time(0x0039, ft(2026, 11, 25, 20, 15))
    emb = e.build(emb_header(1, 1))
    emb["__recip_version1.0_#00000000"] = recipient(1, "Артем", "q0s@q0id.com")
    ea = Props()
    ea.u(0x3707, "notes.txt")
    ea.i32(0x3705, 1)
    ea.bin(0x3701, b"embed notes: iframe snippet\n")
    emb["__attach_version1.0_#00000000"] = ea.build(b"\0" * 8)
    b = Props()
    b.u(0x3001, "Original question")
    b.i32(0x3705, 5)
    b.obj(0x3701)
    att2 = b.build(b"\0" * 8)
    att2["__substg1.0_3701000D"] = emb
    tree["__attach_version1.0_#00000001"] = att2
    # OLE attachment with an Ole10Native package
    payload = b"hello from an OLE attachment\n"
    tmp = b"C:\\Temp\\hello.txt\0"
    native = b"\x02\x00hello.txt\0C:\\src\\hello.txt\0\x03\x00" + struct.pack("<I", len(tmp)) + tmp + struct.pack("<I", len(payload)) + payload
    c = Props()
    c.u(0x3001, "Package")
    c.i32(0x3705, 6)
    c.obj(0x3701)
    att3 = c.build(b"\0" * 8)
    att3["__substg1.0_3701000D"] = {"\x01Ole10Native": struct.pack("<I", len(native)) + native, "\x01CompObj": b"\x01\x00\xfe\xff\x03\x0a\x00\x00" + b"\xff" * 4}
    tree["__attach_version1.0_#00000002"] = att3
    # named property mapping
    strings = "Keywords".encode("utf-16-le")
    strstream = struct.pack("<I", len(strings)) + strings
    strstream += b"\0" * (-len(strstream) % 4)
    guids = bytes.fromhex("0820060000000000c000000000000046")  # PSETID_Common {00062008-0000-0000-C000-000000000046}
    entries = struct.pack("<II", 0, (0 << 16) | (2 << 1) | 1) + struct.pack("<II", 0x8580, (1 << 16) | (3 << 1) | 0)
    tree["__nameid_version1.0"] = {"__substg1.0_00020102": guids, "__substg1.0_00030102": entries, "__substg1.0_00040102": strstream}
    with open(os.path.join(out, "note.msg"), "wb") as f:
        f.write(build_cfb(tree, MSG_CLSID))


def ansi(out):
    p = Props()
    p.a(0x001A, "IPM.Note")
    p.a(0x0037, "Отчёт за неделю")
    p.a(0x0C1A, "Иван")
    p.a(0x0C1F, "ivan@example.ru")
    p.i32(0x3FFD, 1251)
    p.bin(0x1009, mela(r"{\rtf1\ansi\ansicpg1251\deff0{\fonttbl{\f0\fcharset204 Arial;}}\pard \'cf\'f0\'e8\'e2\'e5\'f2 \b RTF\b0 .\par}".encode("latin-1")))
    p.time(0x0039, ft(2026, 11, 24, 7, 0))
    tree = p.build(top_header(0, 0))
    with open(os.path.join(out, "ansi.msg"), "wb") as f:
        f.write(build_cfb(tree, MSG_CLSID))


def notmsg(out):
    """A compound file named .msg that holds no MAPI streams (falls back to the generic CFB view)."""
    tree = {"Contents": b"just a compound file, not an Outlook item\n", "Storage": {"Inner": b"\x00\x01\x02"}}
    with open(os.path.join(out, "notmsg.msg"), "wb") as f:
        f.write(build_cfb(tree))


def main(out):
    os.makedirs(out, exist_ok=True)
    note(out)
    ansi(out)
    notmsg(out)
    for n in sorted(os.listdir(out)):
        print(n, os.path.getsize(os.path.join(out, n)))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "tests", "samples", "msg"))
