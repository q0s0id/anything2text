"""Generate the TNEF samples (dev tool; deterministic).

  python3 tools/gen_tnef_samples.py -> tests/samples/mail/winmail.dat, tests/samples/mail/tnef-wrapped.eml

winmail.dat ([MS-OXTNEF], written attribute by attribute; compressed RTF from tools/gen_msg_samples.lzfu_compress):
* message attributes: attTnefVersion, attOemCodepage 1251, attMessageClass, attFrom (TRP triple), attSubject (cp1251),
  attDateSent/attDateRecd, attPriority (high), attMessageStatus, attMessageID, attBody;
* attRecipTable: To + Cc rows (unicode props);
* attMsgProps: unicode + string8 + int32 + bool + filetime + multi-valued unicode + named properties (LID and string
  kind), PR_RTF_COMPRESSED (LZFu) and PR_HTML;
* attachment 1: file (attAttachRendData, attAttachTitle 8.3, attAttachData, attAttachMetaFile icon, create/modify dates,
  attAttachment with long file name / MIME tag / content id);
* attachment 2: embedded message (PR_ATTACH_DATA_OBJ, IID_IMessage + nested TNEF with its own subject/body/attachment);
* one attribute with a deliberately wrong checksum is NOT included (checksums are all valid; damage is tested in tests).
tnef-wrapped.eml: multipart/mixed text body + winmail.dat as application/ms-tnef (base64).
"""
import base64
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from gen_msg_samples import lzfu_compress  # noqa: E402

OUT = os.path.join(os.path.dirname(HERE), "tests", "samples", "mail")
IID_IMESSAGE = bytes.fromhex("0703020000000000c000000000000046")
PS_PUBLIC_STRINGS = bytes.fromhex("2903020000000000c000000000000046")
PSETID_COMMON = bytes.fromhex("0820060000000000c000000000000046")


def attr(level, aid, data):
    return struct.pack("<BII", level, aid, len(data)) + data + struct.pack("<H", sum(data) & 0xFFFF)


def date(y, mo, d, h, mi, s):
    import datetime
    return struct.pack("<7H", y, mo, d, h, mi, s, datetime.date(y, mo, d).isoweekday() % 7)


def pad(b):
    return b + b"\0" * (-len(b) % 4)


def p_uni(pid, s):
    raw = (s + "\0").encode("utf-16-le")
    return struct.pack("<HHII", 0x001F, pid, 1, len(raw)) + pad(raw)


def p_str8(pid, s, cp="cp1251"):
    raw = s.encode(cp) + b"\0"
    return struct.pack("<HHII", 0x001E, pid, 1, len(raw)) + pad(raw)


def p_bin(pid, b, pt=0x0102):
    return struct.pack("<HHII", pt, pid, 1, len(b)) + pad(b)


def p_i32(pid, v):
    return struct.pack("<HHi", 0x0003, pid, v)


def p_bool(pid, v):
    return struct.pack("<HHI", 0x000B, pid, 1 if v else 0)


def p_time(pid, ft):
    return struct.pack("<HHQ", 0x0040, pid, ft)


def p_mv_uni(pid, vals):
    out = struct.pack("<HHI", 0x101F, pid, len(vals))
    for s in vals:
        raw = (s + "\0").encode("utf-16-le")
        out += struct.pack("<I", len(raw)) + pad(raw)
    return out


def named_lid(pid, guid, lid, value_bytes_after_tag):
    pt = struct.unpack_from("<H", value_bytes_after_tag)[0]
    return struct.pack("<HH", pt, pid) + guid + struct.pack("<II", 0, lid) + value_bytes_after_tag[4:]


def named_str(pid, guid, name, value_bytes_after_tag):
    pt = struct.unpack_from("<H", value_bytes_after_tag)[0]
    nm = (name + "\0").encode("utf-16-le")
    return struct.pack("<HH", pt, pid) + guid + struct.pack("<II", 1, len(nm)) + pad(nm) + value_bytes_after_tag[4:]


def props(*items):
    return struct.pack("<I", len(items)) + b"".join(items)


FT = 133_000_000_000_000_000  # 2022-06-18 FILETIME


def inner_tnef():
    b = struct.pack("<IH", 0x223E9F78, 0x0102)
    b += attr(1, 0x00089006, struct.pack("<I", 0x00010000))
    b += attr(1, 0x00069007, struct.pack("<II", 1252, 0))
    b += attr(1, 0x00078008, b"IPM.Note\0")
    b += attr(1, 0x00018004, b"Inner forwarded note\0")
    b += attr(1, 0x00069003, props(p_uni(0x1000, "Body of the embedded message."), p_uni(0x0C1A, "Inner Sender")))
    b += attr(2, 0x00069002, struct.pack("<HIhhI", 1, 0xFFFFFFFF, 32, 32, 0))
    b += attr(2, 0x00018010, b"inner.txt\0")
    b += attr(2, 0x0006800F, b"inner attachment text\n")
    return b


def build():
    rtf = rb"{\rtf1\ansi\ansicpg1252\deff0{\fonttbl{\f0 Arial;}}\f0\fs20 {\b Rich} body of the TNEF message.\par Second paragraph.\par}"
    html = b"<html><body><p>HTML <b>body</b> of the TNEF message.</p></body></html>"
    b = struct.pack("<IH", 0x223E9F78, 0x0A1B)
    b += attr(1, 0x00089006, struct.pack("<I", 0x00010000))
    b += attr(1, 0x00069007, struct.pack("<II", 1251, 0))
    b += attr(1, 0x00078008, b"IPM.Note\0")
    name, addr = b"Matt Q0\0", b"SMTP:matt@example.com\0"
    b += attr(1, 0x00008000, struct.pack("<4H", 4, 8 + len(name) + len(addr) + 8, len(name), len(addr)) + name + addr + b"\0" * 8)
    b += attr(1, 0x00018004, "Отчёт за ноябрь".encode("cp1251") + b"\0")
    b += attr(1, 0x00038005, date(2026, 11, 26, 9, 30, 15))
    b += attr(1, 0x00038006, date(2026, 11, 26, 9, 31, 0))
    b += attr(1, 0x0004800D, struct.pack("<H", 1))
    b += attr(1, 0x00068007, b"\x20")
    b += attr(1, 0x00018009, b"00000000A2T0TNEF0SAMPLE00000001\0")
    b += attr(1, 0x0002800C, "Plain attBody text (cp1251: привет).\r\n".encode("cp1251") + b"\0")
    rows = struct.pack("<I", 2)
    for kind, nm, em in ((1, "Alice Example", "alice@example.com"), (2, "Боб", "bob@example.org")):
        rows += struct.pack("<I", 5) + p_i32(0x0C15, kind) + p_uni(0x3001, nm) + p_uni(0x3002, "SMTP") + p_uni(0x3003, em) + p_uni(0x39FE, em)
    b += attr(1, 0x00069004, rows)
    b += attr(1, 0x00069003, props(
        p_uni(0x0037, "Отчёт за ноябрь"), p_str8(0x0070, "Отчёт"), p_i32(0x0017, 2), p_bool(0x0E1B, True), p_time(0x0039, FT),
        named_str(0x8000, PS_PUBLIC_STRINGS, "Keywords", p_mv_uni(0, ["Work", "Reports"])),
        named_lid(0x8001, PSETID_COMMON, 0x8580, p_uni(0, "IPM.Note")), p_mv_uni(0x3A4E, ["one", "two"]),
        p_bin(0x1009, lzfu_compress(rtf)), p_bin(0x1013, html), p_i32(0x3FDE, 1251)))
    # attachment 1: file
    data = b"col1,col2\n1,2\n3,4\n"
    b += attr(2, 0x00069002, struct.pack("<HIhhI", 1, 0xFFFFFFFF, 32, 32, 0))
    b += attr(2, 0x00018010, b"REPORT~1.CSV\0")
    b += attr(2, 0x00038012, date(2026, 11, 25, 18, 0, 0))
    b += attr(2, 0x00038013, date(2026, 11, 26, 8, 0, 0))
    b += attr(2, 0x0006800F, data)
    b += attr(2, 0x00068011, b"\x01\x00\x09\x00\x00\x03" + b"\0" * 12)
    b += attr(2, 0x00069005, props(p_uni(0x3707, "report november.csv"), p_uni(0x3704, "REPORT~1.CSV"), p_uni(0x370E, "text/csv"),
                                    p_uni(0x3712, "report@a2t"), p_i32(0x3705, 1), p_i32(0x0E20, len(data))))
    # attachment 2: embedded message
    b += attr(2, 0x00069002, struct.pack("<HIhhI", 1, 0xFFFFFFFF, 32, 32, 0))
    b += attr(2, 0x00018010, b"Inner forwarded note\0")
    b += attr(2, 0x00069005, props(p_uni(0x3001, "Inner forwarded note"), p_i32(0x3705, 5),
                                    p_bin(0x3701, IID_IMESSAGE + inner_tnef(), pt=0x000D)))
    return b


def main():
    data = build()
    with open(os.path.join(OUT, "winmail.dat"), "wb") as f:
        f.write(data)
    b64 = base64.encodebytes(data).decode()
    eml = ("From: Matt Q0 <matt@example.com>\r\nTo: Alice Example <alice@example.com>\r\nSubject: =?utf-8?b?" +
           base64.b64encode("Отчёт за ноябрь".encode()).decode() + "?=\r\nDate: Thu, 26 Nov 2026 09:30:15 +0300\r\n"
           "Message-ID: <tnef-sample@a2t>\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=\"b1\"\r\n\r\n"
           "--b1\r\nContent-Type: text/plain; charset=us-ascii\r\n\r\nSee the attached rich text message.\r\n"
           "--b1\r\nContent-Type: application/ms-tnef; name=\"winmail.dat\"\r\nContent-Transfer-Encoding: base64\r\n"
           "Content-Disposition: attachment; filename=\"winmail.dat\"\r\n\r\n" + b64.replace("\n", "\r\n") + "--b1--\r\n")
    with open(os.path.join(OUT, "tnef-wrapped.eml"), "w", newline="") as f:
        f.write(eml)
    print("winmail.dat", len(data), "tnef-wrapped.eml", len(eml))


if __name__ == "__main__":
    main()
