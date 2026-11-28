"""Synthetic Inno Setup installers for the tests (tests/samples/exe/inno_*.exe).

    python3 tools/gen_inno_samples.py [OUTDIR]

ISCC does not run on Linux (and a real setup.exe is >= 1.5 MB because of the embedded Setup program), so these
are built byte by byte from the record layouts in Inno Setup's Shared.Struct.pas (6.4.3) and the 5.5.0 ANSI
layout, independently of a2t's decoder: a PE32 stub (tools/gen_pe_samples.build) whose RCDATA 11111 resource holds
the SetupLdr offset table, setup-1 ``zlb\\x1a`` chunks, setup-0 (ID + two CRC-chunked LZMA1 blocks) and a small
call-filtered "setup.e32" (tiny32.dll). Real installers (Inno Setup's own 5.5.3 - 6.4.3 setups) were cross-checked
against innoextract with tools/crosscheck_inno.py.

* inno_643_lzma2.exe — data version 6.4.3 (Unicode), LZMA2: a solid chunk with two files + a second chunk holding
  a call-filtered x86 file, one location shared by two [Files] entries, every record type, 2 languages
  (English / Russian) with compiled messages, a wizard image, compiled-code bytes, SHA-256 checksums.
* inno_550_zlib_ansi.exe — data version 5.5.0 (ANSI, cp1251 Russian language), zlib chunks, SHA-1, decompressor DLL.
"""
from __future__ import annotations

import hashlib
import lzma
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gen_pe_samples as PE  # noqa: E402

OUT = os.path.join(HERE, "..", "tests", "samples", "exe")
FT = 133800000000000000  # 2025-01-01T... FILETIME, fixed for reproducibility
LDR_ID = b"rDlPtS\xcd\xe6\xd7{\x0b*"


class W:
    def __init__(self, unicode=True, cp="cp1252"):
        self.b, self.u, self.cp = bytearray(), unicode, cp

    def raw(self, b): self.b += b
    def u8(self, v): self.b += struct.pack("<B", v)
    def u16(self, v): self.b += struct.pack("<H", v)
    def i16(self, v): self.b += struct.pack("<h", v)
    def u32(self, v): self.b += struct.pack("<I", v)
    def i32(self, v): self.b += struct.pack("<i", v)
    def u64(self, v): self.b += struct.pack("<Q", v)
    def i64(self, v): self.b += struct.pack("<q", v)

    def bstr(self, b):
        self.u32(len(b))
        self.b += b

    def s(self, t=""):
        self.bstr(t.encode("utf-16-le") if self.u else t.encode(self.cp))

    def ws(self, t=""):
        self.bstr(t.encode("utf-16-le"))

    def a(self, b=b""):
        self.bstr(b if isinstance(b, bytes) else b.encode("cp1252"))

    def set(self, nbits, on=()):
        nb = (nbits + 7) // 8
        v = 0
        for i in on:
            v |= 1 << i
        self.b += v.to_bytes(nb, "little")
        if nb == 3:
            self.b += b"\0"

    def winver(self):  # MinVersion 6.1 (NT) / OnlyBelowVersion 0
        self.raw(struct.pack("<HBB", 0, 0, 0) + struct.pack("<HBB", 7601, 1, 6) + b"\0\0")
        self.raw(b"\0" * 10)


def cond(w, components="", tasks="", languages="", check=""):
    for x in (components, tasks, languages, check, "", ""):
        w.s(x)


def messages(texts, unicode=True):
    body = "".join(t + "\0" for t in texts)
    body = body.encode("utf-16-le") if unicode else body.encode("cp1252")
    hid = (b"Inno Setup Messages (6.4.0) (u)" if unicode else b"Inno Setup Messages (5.5.0)").ljust(64, b"\0")
    tot = 64 + 16 + len(body)
    return hid + struct.pack("<IIIi", len(texts), tot, ~tot & 0xFFFFFFFF, zlib.crc32(body) - (1 << 32 if zlib.crc32(body) >= 1 << 31 else 0)) + body


def encode_calls(b: bytes) -> bytes:
    """Inno's TransformCallInstructions(Encode=True, AddrOffset=0) over one buffer (flip variant, 5.3.9+)."""
    a = bytearray(b)
    size, i = len(a) - 4, 0
    while i < size:
        if a[i] in (0xE8, 0xE9):
            i += 1
            if a[i + 3] in (0, 0xFF):
                addr = (i + 4) & 0xFFFFFF
                rel = a[i] | a[i + 1] << 8 | a[i + 2] << 16
                if rel & 0x800000:
                    a[i + 3] ^= 0xFF
                rel = (rel + addr) & 0xFFFFFFFF
                a[i], a[i + 1], a[i + 2] = rel & 0xFF, rel >> 8 & 0xFF, rel >> 16 & 0xFF
            i += 4
        else:
            i += 1
    return bytes(a)


def lzma1(b):
    f = {"id": lzma.FILTER_LZMA1, "dict_size": 1 << 20, "lc": 3, "lp": 0, "pb": 2}
    return bytes([0x5D]) + struct.pack("<I", 1 << 20) + lzma.compress(b, format=lzma.FORMAT_RAW, filters=[f])


def lzma2(b):
    return bytes([16]) + lzma.compress(b, format=lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "dict_size": 1 << 20}])


def block(payload: bytes) -> bytes:
    c = lzma1(payload)
    body = b"".join(struct.pack("<I", zlib.crc32(c[i:i + 4096])) + c[i:i + 4096] for i in range(0, len(c), 4096))
    hdr = struct.pack("<IB", len(body), 1)
    return struct.pack("<I", zlib.crc32(hdr)) + hdr + body


def payloads():
    readme = ("Readme of the a2t Inno Setup sample.\r\n" * 40).encode()
    data = bytes(range(256)) * 40
    x86 = bytearray(b"\x55\x8b\xec" + b"\x90" * 13)
    for k in range(64):  # CALL / JMP rel32 with small forward and backward targets
        x86 += (b"\xe8" if k % 2 else b"\xe9") + struct.pack("<i", (k * 37 - 900)) + b"\x90" * 11
    x86 += b"\xc3" * 16
    return readme, data, bytes(x86)


def build(v643: bool) -> bytes:
    uni = v643
    cp = "cp1252"
    readme, data, x86 = payloads()
    # ---- setup-1: chunk 0 (solid: readme + data), chunk 1 (x86, call filter)
    comp = lzma2 if v643 else zlib.compress
    ch0 = b"zlb\x1a" + comp(readme + data)
    x86f = encode_calls(x86)
    ch1 = b"zlb\x1a" + comp(x86f)
    setup1 = ch0 + ch1
    locs = [  # (chunk offset, offset in chunk, size, chunk compressed size, content, filtered)
        (0, 0, len(readme), len(ch0) - 4, readme, False),
        (0, len(readme), len(data), len(ch0) - 4, data, False),
        (len(ch0), 0, len(x86), len(ch1) - 4, x86, True),
    ]
    # ---- block 1
    w = W(uni, cp)
    hs = ["A2T Inno Sample", "A2T Inno Sample 1.2.3", "{{8C5A1A2B-1111-2222-3333-444455556666}", "(c) q0s",
          "q0s", "https://example.invalid/a2t", "+1 555 0100", "https://example.invalid/support",
          "https://example.invalid/updates", "1.2.3", "{autopf}\\A2TInno", "A2T Inno", "inno_sample",
          "{app}", "", "{app}\\MyProg.exe", "A2TInnoMutex", "", "", "", "", "", "", "",
          "yes", "yes", "*.exe,*.dll,*.chm"]
    if v643:
        hs += ["", "no", "no", "", "", ""]  # setup mutex, changes env/assoc, archs allowed / 64-bit, close-apps excludes
    for x in hs:
        w.s(x)
    w.a("MIT-like test license\r\n")
    w.a()
    w.a()
    w.a(b"IFPS" + bytes(60))  # compiled [Code] (ROPS bytecode magic + padding)
    if not uni:
        w.raw(bytes(32))  # lead bytes
    nlang = 2
    counts = [nlang, 2, 0, 2, 2, 1, 1, 4, 3, 1, 1, 2, 1, 1, 1, 1]
    for c in counts:
        w.i32(c)
    w.winver()
    if not v643:
        w.u32(0x00800000)
        w.u32(0)
        w.u32(0x00FFFFFF)  # back colours, image back colour (< 5.5.7)
    if v643:
        w.u8(1)  # wizard style modern
        w.u32(100)
        w.u32(100)
        w.u8(0)  # alpha format
        w.raw(b"\0" * 4 + bytes(16) + struct.pack("<i", 220000) + bytes(24))
    else:
        w.raw(bytes(20) + bytes(8))
    w.i64(1048576)
    w.u32(1)
    w.u8(1)  # uninstall log: new
    w.u8(0)  # dir exists warning auto
    w.u8(3 if v643 else 2)  # privileges lowest / admin
    if v643:
        w.set(2, [1])  # overrides: dialog
    w.u8(2)  # show language dialog auto
    w.u8(0)  # language detection ui
    w.u8(4 if v643 else 1)  # lzma2 / zlib
    if not v643:
        w.set(4, [1])
        w.set(4, [])
    w.u8(0)
    w.u8(0)
    w.u64(123456)
    w.set(44 if v643 else 47, [0, 1, 2])  # DisableStartupPrompt, CreateAppDir, (6.4.3) AllowNoIcons / (5.5) AllowNoIcons
    # languages
    for name, lname, lid, cpg, texts in (("en", "English", 0x409, 0, ["Setup", "Welcome to the [name] Setup Wizard"]),
                                         ("ru", "Русский", 0x419, 1251, ["Установка", "Вас приветствует Мастер установки"])):
        w.s(name)
        w.ws(lname)
        for f in ("Tahoma", "Arial", "Verdana", "Arial"):
            w.s(f)
        if uni:
            w.a(messages(texts, True))
        else:
            body = "".join(t + "\0" for t in texts).encode(f"cp{cpg or 1252}")
            hid = b"Inno Setup Messages (5.5.0)".ljust(64, b"\0")
            tot = 80 + len(body)
            crc = zlib.crc32(body)
            w.a(hid + struct.pack("<IIII", len(texts), tot, ~tot & 0xFFFFFFFF, crc) + body)
        w.a("License for " + name if name == "en" else "")
        w.a()
        w.a()
        w.u32(lid)
        if not uni:
            w.u32(cpg)
        for sz in (8, 12, 12, 8):
            w.u32(sz)
        w.u8(0)
    # custom messages
    w.s("Greeting")
    w.bstr("Hello".encode("utf-16-le") if uni else b"Hello")
    w.i32(0)
    w.s("Greeting")
    w.bstr("Привет от q0s".encode("utf-16-le") if uni else "Привет от q0s".encode("cp1251"))
    w.i32(1)
    # types
    for nm, ds, opt, typ in (("full", "Full installation", [], 1), ("custom", "Custom", [0], 3)):
        w.s(nm); w.s(ds); w.s(); w.s(); w.winver(); w.set(1, opt); w.u8(typ); w.u64(0)
    # components
    for nm, ds, ty, opt in (("main", "Main files", "full custom", [0]), ("extra", "Extra data", "full", [])):
        w.s(nm); w.s(ds); w.s(ty); w.s(); w.s(); w.u64(0); w.i32(0); w.u8(1); w.winver(); w.set(5, opt); w.u64(0)
    # task
    w.s("desktopicon"); w.s("Create a desktop icon"); w.s("Additional icons:"); w.s(); w.s(); w.s()
    w.i32(0); w.u8(1); w.winver(); w.set(5, [1])
    # dir
    w.s("{app}\\logs"); cond(w); w.u32(0); w.winver(); w.i16(-1); w.set(5, [2])
    # files: (source, dest, location, components, flags)
    files = [("readme.txt", "{app}\\readme.txt", 0, "main", []), ("readme.txt", "{app}\\docs\\readme_copy.txt", 0, "main", [12]),
             ("sub\\data.bin", "{app}\\sub\\data.bin", 1, "extra", []), ("prog.bin", "{app}\\prog.bin", 2, "main", [17])]
    for src, dst, loc, compn, fl in files:
        w.s(src); w.s(dst); w.s(); w.s(); cond(w, components=compn); w.winver()
        w.i32(loc); w.u32(0x20); w.u64(0); w.i16(-1); w.set(32, fl); w.u8(0)
    # icon
    w.s("{group}\\A2T Prog"); w.s("{app}\\prog.bin"); w.s("/x"); w.s("{app}"); w.s(); w.s("the sample program")
    cond(w); w.s("q0s.A2TInno")
    if v643:
        w.raw(bytes(16))
    w.winver(); w.i32(0); w.i32(1); w.u8(0); w.u16(0)
    w.set(6 if v643 else 6, [])
    # ini
    w.s("{app}\\settings.ini"); w.s("main"); w.s("lang"); w.s("{language}"); cond(w); w.winver(); w.set(5, [0, 4])
    # registry x2
    for vn, vt, vd in (("Path", 1, "{app}"), ("Runs", 3, "7")):
        w.s("Software\\q0s\\A2TInno"); w.s(vn); w.s(vd); cond(w); w.winver(); w.u32(0x80000001); w.i16(-1)
        w.u8(vt); w.set(12, [3])
    # install delete, uninstall delete
    w.s("{app}\\old.txt"); cond(w); w.winver(); w.u8(0)
    w.s("{app}\\logs"); cond(w); w.winver(); w.u8(1)
    # run, uninstall run
    for fn, par, once, desc, fl in (("{app}\\prog.bin", "/hello", "", "Launch", [2, 4]), ("{app}\\prog.bin", "/bye", "bye", "", [])):
        w.s(fn); w.s(par); w.s(); w.s(once); w.s(); w.s(); w.s(desc); cond(w); w.winver(); w.i32(1); w.u8(0)
        w.set(12 if v643 else 10, fl)
    # wizard images + DLLs
    bmp = b"BM" + struct.pack("<IHHI", 14 + 40 + 4, 0, 0, 54) + struct.pack("<IiiHHIIiiII", 40, 1, 1, 1, 24, 0, 4, 0, 0, 0, 0) + b"\x00\x80\xff\x00"
    if v643:
        w.u32(1); w.bstr(bmp); w.u32(0)
    else:
        w.bstr(bmp); w.bstr(b"")
        w.bstr(open(os.path.join(OUT, "tiny32.dll"), "rb").read())  # "decompressor DLL" (zlib, >= 4.2.6)
    b1 = bytes(w.b)
    # ---- block 2: file locations
    w2 = W(uni, cp)
    for co, oc, sz, cs, content, filt in locs:
        w2.u32(0); w2.u32(0); w2.u32(co); w2.u64(oc); w2.u64(sz); w2.u64(cs)
        if v643:
            w2.raw(hashlib.sha256(content).digest())
        else:
            w2.raw(hashlib.sha1(content).digest())
        w2.i64(FT); w2.u32(0x00010002); w2.u32(0x00030004)
        if v643:  # VersionInfoValid, TimeStampInUTC, CallInstructionOptimized, ChunkEncrypted, ChunkCompressed
            w2.set(5, [0, 1, 4] + ([2] if filt else []))
        else:  # ... + Sign / SignOnce are 5.5.7+ only: 9 flags
            w2.set(9, [0, 2, 7] + ([4] if filt else []))
    b2 = bytes(w2.b)
    vid = (b"Inno Setup Setup Data (6.4.3)" if v643 else b"Inno Setup Setup Data (5.5.0)").ljust(64, b"\0")
    setup0 = vid + block(b1) + block(b2)
    # ---- setup.e32 (tiny32.dll, call-filtered) as a block
    e32 = open(os.path.join(OUT, "tiny32.dll"), "rb").read()
    e32blk = block(encode_calls(e32))
    # ---- stub with the offset table resource; layout: stub | setup-1 | setup-0 | setup.e32
    def table(stub_len):
        o1 = stub_len
        o0 = o1 + len(setup1)
        oe = o0 + len(setup0)
        tot = oe + len(e32blk)
        body = LDR_ID + struct.pack("<IIIIIII", 1, tot, oe, len(e32), zlib.crc32(e32), o0, o1)
        return body + struct.pack("<I", zlib.crc32(body))
    stub = PE.build(False, False, with_rich=False, extra_resources=[(10, 11111, 0, table(0))])
    stub = PE.build(False, False, with_rich=False, extra_resources=[(10, 11111, 0, table(len(stub)))])
    return stub + setup1 + setup0 + e32blk


def main(argv):
    out = argv[0] if argv else OUT
    os.makedirs(out, exist_ok=True)
    for name, v in (("inno_643_lzma2.exe", True), ("inno_550_zlib_ansi.exe", False)):
        b = build(v)
        with open(os.path.join(out, name), "wb") as f:
            f.write(b)
        print(name, len(b))


if __name__ == "__main__":
    main(sys.argv[1:])
