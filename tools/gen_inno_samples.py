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

    python3 tools/gen_inno_samples.py --iscc ~/.wine-inno/drive_c [WORKDIR] [DATAVERSION ...]

* inno_iscc_<data version>.exe (6.5.0 6.5.2 6.6.0 6.6.1 6.7.0 7.0.0.1 7.0.0.3 7.1.1 7.2.0), + _zstd (7.2.0),
  _full_encrypted (6.7.0), _files_encrypted (7.1.1) — real ISCC builds of one script (iss_script: every section incl.
  [ISSigKeys], download / hash-verified / external entries, 64-bit entries, [Run] OnLog, dark / back wizard images),
  compiled by each Inno Setup release under 32-bit Wine and rewrapped small (see ``rewrap``). The full-size builds
  of all variants (lzma2 / zip / bzip / none / archive extraction / encryption) stay in WORKDIR for
  tools/crosscheck_inno.py.

    python3 tools/gen_inno_samples.py --iscc-encrypted ~/.wine-inno/drive_c [WORKDIR]

* inno_iscc_643_files_encrypted.exe (XChaCha20, KDF in the 6.4 setup header), inno_iscc_553_arc4.exe (ANSI),
  inno_iscc_558u_arc4.exe, inno_iscc_622_arc4.exe (ARC4 + SHA-1 password hash): Password=a2t-test, Encryption=yes.

    python3 tools/gen_inno_samples.py --iscc-span ~/.wine-inno/drive_c [WORKDIR]
    python3 tools/gen_inno_samples.py --iscc-old ~/.wine-inno/drive_c [WORKDIR]   (4.2.7 / 5.0.8 / 5.1.14 / 5.2.3)

* inno_span_643.exe + inno_span_643-1a.bin / -1b.bin, inno_span_711.exe + inno_span_711-1.bin / -2.bin: DiskSpanning
  setups whose solid chunk crosses from the first slice file into the second.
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


def encode_calls_4108(b: bytes) -> bytes:
    """Inno 4.1.8 - 5.1.x CALL/JMP transform (encode): each E8 / E9 operand += offset of the next instruction."""
    a = bytearray(b)
    i = 0
    while i < len(a):
        if a[i] in (0xE8, 0xE9):
            n = min(4, len(a) - i - 1)
            v = (int.from_bytes(a[i + 1:i + 1 + n], "little") + i + 5) & ((1 << (8 * n)) - 1)
            a[i + 1:i + 1 + n] = v.to_bytes(n, "little")
            i += 5
        else:
            i += 1
    return bytes(a)


def encode_calls(b: bytes, flip: bool = True) -> bytes:
    """Inno's TransformCallInstructions(Encode=True, AddrOffset=0) over one buffer (flip variant 5.3.9+, else 5.2.0)."""
    a = bytearray(b)
    size, i = len(a) - 4, 0
    while i < size:
        if a[i] in (0xE8, 0xE9):
            i += 1
            if a[i + 3] in (0, 0xFF):
                addr = (i + 4) & 0xFFFFFF
                rel = a[i] | a[i + 1] << 8 | a[i + 2] << 16
                if rel & 0x800000 and flip:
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


# ------------------------------------------------------------------------------------------- real ISCC builds
# Setup data versions 6.5 - 7.2: real installers compiled by each Inno Setup release's ISCC.exe under 32-bit Wine
# (WINEARCH=win32; the releases from github.com/jrsoftware/issrc/releases installed with
# ``wine innosetup-X.exe /VERYSILENT /CURRENTUSER /PORTABLE=1 /DIR=C:\isNNN``), then "rewrapped" into a small
# sample: the real setup-0 (ID, encryption header, both header blocks) and setup-1 (file chunks) bytes exactly as
# ISCC wrote them, behind the tiny PE stub + a new SetupLdr offset table, with the ~2 MB Setup program (setup.e32)
# replaced by the call-filtered tiny32.dll. The records are therefore genuine ISCC output; only the loader is ours.
ISCC = [  # (setup data version, Inno Setup release, folder under drive_c)
    ("6.5.0", "6.5.0", "is650"), ("6.5.2", "6.5.2", "is652"), ("6.6.0", "6.6.0", "is660"), ("6.6.1", "6.6.1", "is661"),
    ("6.7.0", "6.7.4", "is674"), ("7.0.0.1", "7.0.0-preview-2", "is700p2"), ("7.0.0.3", "7.0.2", "is702"),
    ("7.1.1", "7.1.1", "is711"), ("7.2.0", "7.2.0-preview-1", "is720p1"),
]
# Variants compiled for the cross-check; only "full" (and the zstd / encryption ones below) are kept as samples.
VARIANTS = ("full", "zip", "bzip", "none", "files_encrypted", "full_encrypted", "archive", "zstd", "same_images")
# Public key of the [ISSigKeys] example in Inno Setup's documentation (MyKey2) - no private key involved.
ISSIG_X = "515dc7d6c16d4a46272ceb3d158c5630a96466ab4d948e72c2029d737c823097"
ISSIG_Y = "f3c21f6b5156c52a35f6f28016ee3e31a3ded60c325b81fb7b1f88c221081a61"


def _vt(s):
    return tuple(int(x) for x in s.split(".")) + (0,) * (4 - len(s.split(".")))


def bmp(w, h, rgb):
    """Tiny 24-bit BMP (wizard images)."""
    row = (bytes(rgb) * w).ljust((w * 3 + 3) & ~3, b"\0")
    px = row * h
    return b"BM" + struct.pack("<IHHI", 54 + len(px), 0, 0, 54) + struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(px), 2835, 2835, 0, 0) + px


def iss_script(dv: str, variant: str) -> str:
    v = _vt(dv)
    comp = {"zip": "zip", "bzip": "bzip", "none": "none", "zstd": "zstd"}.get(variant, "lzma2")
    solid = "no" if variant in ("zip", "bzip") else "yes"
    S = ["[Setup]", "AppName=A2T Inno Sample", "AppVersion=1.2.3", "AppPublisher=q0s", "AppCopyright=(c) q0s",
         "AppId={{8C5A1A2B-1111-2222-3333-444455556666}", "AppPublisherURL=https://example.invalid/a2t",
         r"DefaultDirName={autopf}\A2TInno", "DefaultGroupName=A2T Inno", f"Compression={comp}",
         f"SolidCompression={solid}", "OutputDir=out", f"OutputBaseFilename=a2t_{dv}_{variant}",
         r"LicenseFile=src\license.txt", "PrivilegesRequired=lowest", "PrivilegesRequiredOverridesAllowed=dialog",
         r"WizardImageFile=src\wiz.bmp", r"WizardSmallImageFile=src\wizsmall.bmp", "UsePreviousAppDir=no",
         "ArchitecturesAllowed=x86compatible x64compatible", "ArchitecturesInstallIn64BitMode=x64compatible",
         "CloseApplicationsFilterExcludes=keep.exe", "SetupMutex=A2TInnoSetupMutex", "LZMAUseSeparateProcess=no",
         "LZMANumBlockThreads=1", "WizardSizePercent=110,105"]
    if v >= (6, 6, 0):
        S += ["WizardStyle=modern dynamic", r"WizardImageFileDynamicDark=src\wizdark.bmp",
              # identical light / dark small images: 6.6.1+ stores the dark list as count -1 ("same as light"),
              # which innoextract PR #210 does not handle (bad_alloc) -> only in the zstd / same_images variants
              "WizardSmallImageFileDynamicDark=src\\" + ("wizsmall.bmp" if variant in ("zstd", "same_images")
                                                          else "wizsmalldark.bmp")]
    else:
        S += ["WizardStyle=modern"]
    if v >= (6, 6, 1):
        S += ["WizardImageOpacity=200"]
    if v >= (6, 7, 0):
        S += [r"WizardBackImageFile=src\wizback.bmp", "WizardBackImageOpacity=50"]
    if variant == "files_encrypted":
        S += ["Password=a2t-test", "Encryption=yes"]
    if variant == "full_encrypted":
        S += ["Password=a2t-test", "Encryption=full"]
    if variant == "archive":
        S += ["ArchiveExtraction=enhanced/nopassword"]
    S += ["", "[Languages]", 'Name: "en"; MessagesFile: "compiler:Default.isl"',
          r'Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"', "",
          "[CustomMessages]", "en.Greeting=Hello", "ru.Greeting=Привет от q0s", "",
          "[Types]", 'Name: "full"; Description: "Full installation"',
          'Name: "custom"; Description: "Custom"; Flags: iscustom', "",
          "[Components]", 'Name: "main"; Description: "Main files"; Types: full custom; Flags: fixed',
          'Name: "extra"; Description: "Extra data"; Types: full', "",
          "[Tasks]", 'Name: "desktopicon"; Description: "Create a desktop icon"; Flags: unchecked', "",
          "[Dirs]", r'Name: "{app}\logs"; Flags: uninsalwaysuninstall', ""]
    S += ["[ISSigKeys]", f'Name: "a2tkey"; PublicX: "{ISSIG_X}"; PublicY: "{ISSIG_Y}"', ""]
    S += ["[Files]", r'Source: "src\MyProg.exe"; DestDir: "{app}"; Components: main',
          r'Source: "src\readme.txt"; DestDir: "{app}"; Flags: isreadme; Components: main',
          r'Source: "src\readme.txt"; DestDir: "{app}\docs"; DestName: "readme_copy.txt"; Components: main',
          r'Source: "src\sub\*"; DestDir: "{app}\sub"; Excludes: "*.tmp"; Flags: recursesubdirs; Components: extra',
          r'Source: "src\MyProg.exe"; DestDir: "{app}\x64"; Flags: 64bit; Check: Is64BitInstallMode',
          r'Source: "{src}\plugins\*"; DestDir: "{app}\plugins"; Excludes: "*.bak"; Flags: external recursesubdirs',
          'Source: "https://example.invalid/a2t/tool.bin"; DestDir: "{app}"; DestName: "tool.bin"; '
          'ExternalSize: 4096; Flags: external download ignoreversion issigverify; ISSigAllowedKeys: "a2tkey"; '
          'DownloadUserName: "user"; DownloadPassword: "pw"',
          'Source: "https://example.invalid/a2t/hash.bin"; DestDir: "{app}"; DestName: "hash.bin"; '
          'ExternalSize: 10; Flags: external download ignoreversion; '
          'Hash: "2f6294f9aa09f59a574b5dcd33be54e16b39377984f3d5658cda44950fa0f8fc"']
    if variant == "archive":
        S += [r'Source: "{src}\extra.7z"; DestDir: "{app}\extra"; Flags: external extractarchive ignoreversion '
              'recursesubdirs createallsubdirs; ExtractArchivePassword: "zip-pw"']
    S += ["", "[Icons]", r'Name: "{group}\A2T Prog"; Filename: "{app}\MyProg.exe"; Comment: "the sample program"',
          r'Name: "{autodesktop}\A2T Prog"; Filename: "{app}\MyProg.exe"; Tasks: desktopicon', "",
          "[INI]", r'Filename: "{app}\settings.ini"; Section: "main"; Key: "lang"; String: "{language}"', "",
          "[Registry]",
          r'Root: HKCU; Subkey: "Software\q0s\A2TInno"; ValueType: string; ValueName: "Path"; ValueData: "{app}"; Flags: uninsdeletekey',
          r'Root: HKCU; Subkey: "Software\q0s\A2TInno"; ValueType: dword; ValueName: "Runs"; ValueData: "7"',
          r'Root: HKLM64; Subkey: "Software\q0s\A2TInno64"; ValueType: qword; ValueName: "Big"; ValueData: "123456789012"; Flags: noerror; Check: IsAdminInstallMode', "",
          "[InstallDelete]", r'Type: files; Name: "{app}\old.txt"', "",
          "[UninstallDelete]", r'Type: filesandordirs; Name: "{app}\logs"', "",
          "[Run]", r'Filename: "{app}\MyProg.exe"; Parameters: "/hello"; Description: "Launch"; Flags: postinstall nowait skipifsilent',
          r'Filename: "{sys}\cmd.exe"; Parameters: "/c ver"; Flags: runhidden logoutput 64bit' +
          ("; OnLog: A2TOnLog" if v >= (7, 0, 0, 1) else ""), "",
          "[UninstallRun]", r'Filename: "{app}\MyProg.exe"; Parameters: "/bye"; RunOnceId: "bye"', "",
          "[Code]", "procedure A2TOnLog(const S: String; const Error, FirstLine: Boolean);", "begin", "  Log('a2t: ' + S);", "end;", ""]
    return "\r\n".join(S)


def iscc_sources(d):
    os.makedirs(os.path.join(d, "src", "sub"), exist_ok=True)
    readme, data, _x86 = payloads()
    files = {"MyProg.exe": open(os.path.join(OUT, "tiny32.dll"), "rb").read(), "readme.txt": readme,
             "license.txt": b"MIT-like test license\r\n", os.path.join("sub", "data.bin"): data,
             os.path.join("sub", "skip.tmp"): b"excluded", "wiz.bmp": bmp(8, 12, (200, 120, 40)),
             "wizsmall.bmp": bmp(4, 4, (40, 120, 200)), "wizdark.bmp": bmp(8, 12, (30, 30, 30)),
             "wizsmalldark.bmp": bmp(4, 4, (20, 20, 20)),
             "wizback.bmp": bmp(6, 6, (90, 90, 160))}
    for n, b in files.items():
        with open(os.path.join(d, "src", n), "wb") as f:
            f.write(b)


def iscc_build(drive_c, dv, rel, folder, variant, work):
    """Compile one variant with that release's ISCC.exe under Wine -> path of the setup .exe (None on failure)."""
    import subprocess
    os.makedirs(work, exist_ok=True)
    iscc_sources(work)
    iss = os.path.join(work, f"a2t_{dv}_{variant}.iss")
    with open(iss, "wb") as f:
        f.write(b"\xef\xbb\xbf" + iss_script(dv, variant).encode("utf-8"))
    env = dict(os.environ, WINEARCH="win32", WINEDEBUG="-all")
    env.setdefault("WINEPREFIX", os.path.dirname(os.path.abspath(drive_c)))
    r = subprocess.run(["wine", f"C:\\{folder}\\ISCC.exe", "/Q", os.path.basename(iss)], cwd=work, env=env,
                       capture_output=True, text=True, errors="replace", timeout=600)
    out = os.path.join(work, "out", f"a2t_{dv}_{variant}.exe")
    if r.returncode != 0 or not os.path.exists(out):
        print(f"ISCC {rel} {variant}: failed ({r.returncode}): {(r.stdout + r.stderr).strip()[-400:]}")
        return None
    return out


def _block_end(b, p, wide):
    hl = 13 if wide else 9
    stored = struct.unpack_from("<Q" if wide else "<I", b, p + 4)[0]
    return p + hl + stored


def rewrap(real: bytes, dv: str) -> bytes:
    """Real ISCC setup.exe -> small sample: same setup-0 / setup-1 bytes, tiny stub + loader table + setup.e32."""
    o = real.index(LDR_ID)
    rev = struct.unpack_from("<I", real, o + 12)[0]
    fmt = {1: "<IIIIiII", 2: "<IqqIiqq"}[rev]  # revision 1 (<= 6.4.x): 32-bit offsets; 2 (6.5+): 64-bit
    rev, tot, oe, ue, ce, o0, o1 = struct.unpack_from(fmt, real, o + 12)
    wide = _vt(dv) >= (6, 7, 0)  # TCompressedBlockHeader.StoredSize is an Int64 from 6.7.0 on
    p = o0 + 64 + (53 if _vt(dv) >= (6, 5, 0) else 0)  # ID (+ CRC32 + TSetupEncryptionHeader from 6.5)
    e0 = _block_end(real, _block_end(real, p, wide), wide)  # block headers are plain even with Encryption=full
    setup0 = real[o0:e0]
    setup1 = real[o1:tot] if o1 else b""
    if o1 and o1 < o0:
        setup1 = real[o1:o0]
    e32 = open(os.path.join(OUT, "tiny32.dll"), "rb").read()
    e32blk = _wblock(encode_calls(e32), wide)

    def table(stub_len):
        n1 = stub_len
        n0 = n1 + len(setup1)
        ne = n0 + len(setup0)
        t = ne + len(e32blk)
        body = LDR_ID + struct.pack(fmt + ("I" if rev == 2 else ""), rev, t, ne, len(e32), zlib.crc32(e32) - (1 << 32 if zlib.crc32(e32) >= 1 << 31 else 0),
                                    n0, n1 if setup1 else 0, *((0,) if rev == 2 else ()))  # rev 2: padding
        return body + struct.pack("<I", zlib.crc32(body))
    stub = PE.build(False, False, with_rich=False, extra_resources=[(10, 11111, 0, table(0))])
    stub = PE.build(False, False, with_rich=False, extra_resources=[(10, 11111, 0, table(len(stub)))])
    return stub + setup1 + setup0 + e32blk


def rewrap_old(real: bytes, dv: str) -> bytes:
    """rewrap() for loader tables without a revision field (Inno 4.1.6 - 5.1.4 SetupLdr): same ID, 32-bit fields."""
    sys.path.insert(0, os.path.join(HERE, "..", "src"))
    from a2t.formats.innosetup import find_loader
    t = find_loader(real)
    assert t and t.get("revision") is None and "exe_compressed_size" not in t, t
    lid = real[t["offset"]:t["offset"] + 12]
    o0, o1, tot = t["setup0_offset"], t["setup1_offset"], t["total_size"]
    e0 = _block_end(real, _block_end(real, o0 + 64, False), False)
    setup0 = real[o0:e0]
    setup1 = real[o1:o0] if o1 and o1 < o0 else (real[o1:tot] if o1 else b"")
    e32 = open(os.path.join(OUT, "tiny32.dll"), "rb").read()
    v = _vt(dv)
    e32blk = _wblock(encode_calls_4108(e32) if v < (5, 2, 0) else encode_calls(e32, flip=v >= (5, 3, 9)), False)

    def table(stub_len):
        n1 = stub_len
        n0 = n1 + len(setup1)
        ne = n0 + len(setup0)
        body = lid + struct.pack("<IIIIII", ne + len(e32blk), ne, len(e32), zlib.crc32(e32), n0, n1 if setup1 else 0)
        return body + struct.pack("<I", zlib.crc32(body))
    stub = PE.build(False, False, with_rich=False, extra_resources=[(10, 11111, 0, table(0))])
    stub = PE.build(False, False, with_rich=False, extra_resources=[(10, 11111, 0, table(len(stub)))])
    return stub + setup1 + setup0 + e32blk


# Pre-5.5 releases (``wine isetup-X.exe /VERYSILENT /DIR=C:\<folder>``): (folder, data version, sample name)
ISCC_OLD = [("is427", "4.2.6", "inno_iscc_426.exe"), ("is508", "5.0.4", "inno_iscc_504.exe"),
            ("is5114", "5.1.13", "inno_iscc_5113.exe"), ("is523", "5.2.3", "inno_iscc_523.exe")]


def main_iscc_old(argv):
    """--iscc-old DRIVE_C [WORKDIR]: small ANSI setups from the ISCC_OLD releases (CALL-filtered MyProg.exe, a
    component, a task, registry / INI / icon / run entries), rewrapped into samples."""
    import subprocess
    drive_c = argv[0]
    work = argv[1] if len(argv) > 1 else "/tmp/a2t-inno-iscc/old"
    os.makedirs(work, exist_ok=True)
    iscc_sources(work)
    for folder, dv, sample in ISCC_OLD:
        if not os.path.exists(os.path.join(drive_c, folder, "ISCC.exe")):
            print(f"skip {folder}: no ISCC.exe")
            continue
        base = f"a2t_{folder}"
        S = ["[Setup]", f"AppName=A2T Inno {dv}", "AppVerName=A2T Inno " + dv, "AppPublisher=q0s",
             r"DefaultDirName={pf}\A2TOld", "DefaultGroupName=A2T Old", "OutputDir=out", f"OutputBaseFilename={base}",
             "Compression=lzma", "SolidCompression=yes", "", "[Types]", "Name: full; Description: Full",
             "Name: custom; Description: Custom; Flags: iscustom", "", "[Components]",
             "Name: main; Description: Main files; Types: full custom; Flags: fixed", "Name: extra; Description: Extra; Types: full",
             "", "[Tasks]", "Name: desktopicon; Description: Desktop icon; Flags: unchecked", "", "[Files]",
             r'Source: "src\MyProg.exe"; DestDir: "{app}"; Components: main',
             r'Source: "src\readme.txt"; DestDir: "{app}"; Flags: isreadme; Components: main',
             r'Source: "src\sub\data.bin"; DestDir: "{app}\sub"; Components: extra',
             r'Source: "src\license.txt"; DestDir: "{app}"; Flags: nocompression', "",
             "[Icons]", r'Name: "{group}\A2T"; Filename: "{app}\MyProg.exe"',
             r'Name: "{userdesktop}\A2T"; Filename: "{app}\MyProg.exe"; Tasks: desktopicon', "",
             "[Registry]", r'Root: HKCU; Subkey: "Software\A2T"; ValueType: string; ValueName: "Path"; ValueData: "{app}"; Flags: uninsdeletekey',
             "", "[INI]", r'Filename: "{app}\a2t.ini"; Section: "Main"; Key: "Version"; String: "' + dv + '"', "",
             "[Run]", r'Filename: "{app}\MyProg.exe"; Description: "Run"; Flags: postinstall nowait skipifsilent', ""]
        with open(os.path.join(work, base + ".iss"), "w", encoding="cp1252", newline="") as f:
            f.write("\r\n".join(S))
        env = dict(os.environ, WINEARCH="win32", WINEDEBUG="-all")
        env.setdefault("WINEPREFIX", os.path.dirname(os.path.abspath(drive_c)))
        q = [] if folder == "is427" else ["/Q"]  # the Inno Setup 4 compiler has no /Q
        r = subprocess.run(["wine", f"C:\\{folder}\\ISCC.exe", *q, base + ".iss"], cwd=work, env=env,
                           capture_output=True, text=True, errors="replace", timeout=600)
        out = os.path.join(work, "out", base + ".exe")
        if not os.path.exists(out):
            print(f"ISCC {folder}: failed ({r.returncode}): {(r.stdout + r.stderr).strip()[-400:]}")
            continue
        real = open(out, "rb").read()
        b = rewrap_old(real, dv) if find_rev(real) is None else rewrap(real, dv)
        with open(os.path.join(OUT, sample), "wb") as f:
            f.write(b)
        print("sample", sample, len(real), "->", len(b))


def find_rev(real: bytes):
    sys.path.insert(0, os.path.join(HERE, "..", "src"))
    from a2t.formats.innosetup import find_loader
    return (find_loader(real) or {}).get("revision")


def _wblock(payload: bytes, wide: bool) -> bytes:
    c = lzma1(payload)
    body = b"".join(struct.pack("<I", zlib.crc32(c[i:i + 4096])) + c[i:i + 4096] for i in range(0, len(c), 4096))
    hdr = struct.pack("<QB" if wide else "<IB", len(body), 1)
    return struct.pack("<I", zlib.crc32(hdr)) + hdr + body


KEEP = {("full", None), ("zstd", "7.2.0"), ("full_encrypted", "6.7.0"), ("files_encrypted", "7.1.1"), ("same_images", "6.6.1")}


def main_iscc(argv):
    """--iscc DRIVE_C [WORKDIR] [VERSION ...]: compile every variant for every (or the given) data version, keep
    the real setups in WORKDIR (default /tmp/a2t-inno-iscc, for tools/crosscheck_inno.py) and write the rewrapped
    samples tests/samples/exe/inno_iscc_<version>[_<variant>].exe."""
    drive_c = argv[0]
    work = argv[1] if len(argv) > 1 and not argv[1][0].isdigit() else "/tmp/a2t-inno-iscc"
    only = [a for a in argv[1:] if a[0].isdigit()]
    for dv, rel, folder in ISCC:
        if only and dv not in only:
            continue
        if not os.path.exists(os.path.join(drive_c, folder, "ISCC.exe")):
            print(f"skip {dv}: no {folder}\\ISCC.exe (install Inno Setup {rel} there)")
            continue
        for variant in VARIANTS:
            if (variant == "zstd" and _vt(dv) < (7, 2, 0)) or (variant == "same_images" and _vt(dv) < (6, 6, 1)):
                continue
            exe = iscc_build(drive_c, dv, rel, folder, variant, os.path.join(work, dv))
            if not exe:
                continue
            real = open(exe, "rb").read()
            print(f"built {dv} {variant}: {len(real)} bytes")
            if (variant, None) in KEEP or (variant, dv) in KEEP:
                name = f"inno_iscc_{dv.replace('.', '')}" + ("" if variant == "full" else f"_{variant}") + ".exe"
                b = rewrap(real, dv)
                with open(os.path.join(OUT, name), "wb") as f:
                    f.write(b)
                print("  sample", name, len(b))


# Older releases built with Password= + Encryption=yes: (release folder under drive_c, sample name, solid, data version)
# 6.4.3 = XChaCha20 with the KDF in the setup header; 5.5.3 (ANSI) / 5.5.8 (Unicode) / 6.2.2 = ARC4 + SHA-1, which
# needs Inno Setup's ISCrypt.dll (https://jrsoftware.org/download.php/iscrypt.dll, SHA-1 bc8f404f...) next to ISCC.exe.
ISCC_ENC = [("is643", "inno_iscc_643_files_encrypted.exe", True, "6.4.3"),
            ("is553", "inno_iscc_553_arc4.exe", True, "5.5.0"),
            ("is558u", "inno_iscc_558u_arc4.exe", False, "5.5.7"),
            ("is622", "inno_iscc_622_arc4.exe", True, "6.1.0")]


def main_iscc_encrypted(argv):
    """--iscc-encrypted DRIVE_C [WORKDIR]: small password-protected setups ("a2t-test") from the ISCC_ENC releases
    (``wine innosetup-X.exe /VERYSILENT /CURRENTUSER /PORTABLE=1 /DIR=C:\\<folder>``), rewrapped into samples."""
    import subprocess
    drive_c = argv[0]
    work = argv[1] if len(argv) > 1 else "/tmp/a2t-inno-iscc/encrypted"
    os.makedirs(work, exist_ok=True)
    iscc_sources(work)
    for folder, sample, solid, dv in ISCC_ENC:
        if not os.path.exists(os.path.join(drive_c, folder, "ISCC.exe")):
            print(f"skip {folder}: no ISCC.exe")
            continue
        base = f"a2t_{folder}_encrypted"
        S = ["[Setup]", f"AppName=A2T Inno {folder} Encrypted", "AppVersion=1.0", "AppPublisher=q0s",
             r"DefaultDirName={pf}\A2TEnc", "OutputDir=out", f"OutputBaseFilename={base}",
             "Password=a2t-test", "Encryption=yes", "Compression=lzma2", f"SolidCompression={'yes' if solid else 'no'}",
             "PrivilegesRequired=lowest", "", "[Files]", r'Source: "src\MyProg.exe"; DestDir: "{app}"',
             r'Source: "src\readme.txt"; DestDir: "{app}"', r'Source: "src\sub\data.bin"; DestDir: "{app}\sub"',
             r'Source: "src\license.txt"; DestDir: "{app}"; Flags: nocompression', ""]
        with open(os.path.join(work, base + ".iss"), "w", encoding="utf-8-sig" if folder != "is553" else "cp1252", newline="") as f:
            f.write("\r\n".join(S))
        env = dict(os.environ, WINEARCH="win32", WINEDEBUG="-all")
        env.setdefault("WINEPREFIX", os.path.dirname(os.path.abspath(drive_c)))
        subprocess.run(["wine", f"C:\\{folder}\\ISCC.exe", "/Q", base + ".iss"], cwd=work, env=env,
                       check=True, capture_output=True, timeout=600)
        b = rewrap(open(os.path.join(work, "out", base + ".exe"), "rb").read(), dv)
        with open(os.path.join(OUT, sample), "wb") as f:
            f.write(b)
        print("sample", sample, len(b))


# DiskSpanning=yes: (folder, data version, sample stem, DiskSliceSize, SlicesPerDisk). The slice size is the release's
# bare setup.exe size + ~20 KB so the 40 KB random payload spans two slice files (setup.exe counts against disk 1).
ISCC_SPAN = [("is643", "6.4.3", "inno_span_643", 1879600, 2), ("is711", "7.1.1", "inno_span_711", 2173500, 1)]


def main_iscc_span(argv):
    """--iscc-span DRIVE_C [WORKDIR]: DiskSpanning setups -> tests/samples/exe/inno_span_<v>.exe (rewrapped, no setup-1
    inside) + the real slice files renamed to the sample's stem (inno_span_643-1a.bin / -1b.bin: 'idska32', 2 slices
    per disk; inno_span_711-1.bin / -2.bin: 'idskb32')."""
    import random
    import shutil
    import subprocess
    drive_c = argv[0]
    work = argv[1] if len(argv) > 1 else "/tmp/a2t-inno-iscc/span"
    os.makedirs(os.path.join(work, "src"), exist_ok=True)
    rnd = random.Random(7)
    with open(os.path.join(work, "src", "big.bin"), "wb") as f:
        f.write(bytes(rnd.getrandbits(8) for _ in range(40000)))
    with open(os.path.join(work, "src", "small.txt"), "wb") as f:
        f.write(b"q0s disk spanning sample\r\n" * 10)
    for folder, dv, stem, size, per_disk in ISCC_SPAN:
        if not os.path.exists(os.path.join(drive_c, folder, "ISCC.exe")):
            print(f"skip {folder}: no ISCC.exe")
            continue
        base = f"span_{folder}"
        S = ["[Setup]", "AppName=A2T Span", "AppVersion=1.0", r"DefaultDirName={autopf}\A2TSpan", "OutputDir=out",
             f"OutputBaseFilename={base}", "DiskSpanning=yes", f"DiskSliceSize={size}", f"SlicesPerDisk={per_disk}",
             "Compression=lzma2", "SolidCompression=yes", "PrivilegesRequired=lowest", "", "[Files]",
             r'Source: "src\small.txt"; DestDir: "{app}"', r'Source: "src\big.bin"; DestDir: "{app}"',
             r'Source: "src\small.txt"; DestDir: "{app}\copy"; DestName: "again.txt"; Flags: nocompression', ""]
        with open(os.path.join(work, base + ".iss"), "w", encoding="utf-8-sig", newline="") as f:
            f.write("\r\n".join(S))
        env = dict(os.environ, WINEARCH="win32", WINEDEBUG="-all")
        env.setdefault("WINEPREFIX", os.path.dirname(os.path.abspath(drive_c)))
        subprocess.run(["wine", f"C:\\{folder}\\ISCC.exe", "/Q", base + ".iss"], cwd=work, env=env,
                       check=True, capture_output=True, timeout=600)
        out = os.path.join(work, "out")
        with open(os.path.join(OUT, stem + ".exe"), "wb") as f:
            f.write(rewrap(open(os.path.join(out, base + ".exe"), "rb").read(), dv))
        for n in sorted(os.listdir(out)):
            if n.startswith(base + "-") and n.endswith(".bin"):
                shutil.copyfile(os.path.join(out, n), os.path.join(OUT, stem + n[len(base):]))
                print("slice", stem + n[len(base):])
        print("sample", stem + ".exe")


def main(argv):
    if argv[:1] == ["--iscc"]:
        return main_iscc(argv[1:])
    if argv[:1] == ["--iscc-span"]:
        return main_iscc_span(argv[1:])
    if argv[:1] == ["--iscc-old"]:
        return main_iscc_old(argv[1:])
    if argv[:1] == ["--iscc-encrypted"]:
        return main_iscc_encrypted(argv[1:])
    out = argv[0] if argv else OUT
    os.makedirs(out, exist_ok=True)
    for name, v in (("inno_643_lzma2.exe", True), ("inno_550_zlib_ansi.exe", False)):
        b = build(v)
        with open(os.path.join(out, name), "wb") as f:
            f.write(b)
        print(name, len(b))


if __name__ == "__main__":
    main(sys.argv[1:])
