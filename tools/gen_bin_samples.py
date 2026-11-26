#!/usr/bin/env python3
"""Generate the unknown-binary / game+firmware .dat/.bin samples (dev tool; deterministic).

  python3 tools/gen_bin_samples.py -> tests/samples/bindat/

* carve_mix.bin     random-ish header + PNG + zeros + zlib + text + gzip + ELF + bzip2 + xz + zstd(raw block)
                    + RIFF + SQLite header page + PDF + record table + UTF-16LE/BE strings (carving / entropy map)
* records.dat       2000 fixed 24-byte LE records (record size, endianness, offset-table hints)
* NTUSER.DAT        regf hive: root -> Software\\Q0id\\q0editor (SZ, EXPAND_SZ, MULTI_SZ, DWORD, DWORD_BE, QWORD,
                    BINARY, big REG_BINARY via db), lf/lh/li/ri subkey lists, class name, one free cell
* archive.rpa       Ren'Py RPA-3.0 (XOR key, prefix member) ; archive2.rpa RPA-2.0
* game.pck          Godot PCK format 2 (file_base) ; game_v1.pck format 1
* data.win          GameMaker FORM: GEN8 + STRG + TXTR(PNG) + CODE
* boot.img          Android boot image v2 (gzip kernel, gzip ramdisk, dtb) ; boot_v3.img header v3
* kernel.uimg       U-Boot uImage (gzip Linux ARM kernel) ; multi.uimg multi-file
* bundle.unity3d    UnityFS v6, LZ4 blocks info + one uncompressed and one LZ4 block, CAB node = SerializedFile v17
"""
import bz2, gzip, hashlib, io, lzma, os, pickle, random, struct, sys, zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "bindat")
R = random.Random(1234)


def rnd(n):
    return bytes(R.getrandbits(8) for _ in range(n))


def png(w=4, h=3):
    raw = b"".join(b"\0" + bytes([(x * 40 + y * 70) & 255 for x in range(w * 3)]) for y in range(h))
    def ch(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b"")


def elf():
    # minimal ELF64 LE executable: header + 1 phdr + 16 bytes code
    code = b"\x48\x31\xff\xb8\x3c\x00\x00\x00\x0f\x05" + b"\x90" * 6
    eh = b"\x7fELF" + bytes([2, 1, 1, 0]) + bytes(8) + struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0x400078, 64, 0, 0, 64, 56, 1, 0, 0, 0)
    ph = struct.pack("<IIQQQQQQ", 1, 5, 0, 0x400000, 0x400000, 120 + len(code), 120 + len(code), 0x1000)
    return eh + ph + code


def zstd_raw(payload):
    # frame: magic, FHD (single segment, FCS 1 byte), FCS, one raw last block
    return b"\x28\xb5\x2f\xfd" + bytes([0x20, len(payload)]) + struct.pack("<I", (len(payload) << 3) | 1)[:3] + payload


def riff():
    fmt = struct.pack("<HHIIHH", 1, 1, 8000, 16000, 2, 16)
    pcm = b"".join(struct.pack("<h", int(1000 * ((i % 40) - 20))) for i in range(400))
    body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(pcm)) + pcm
    return b"RIFF" + struct.pack("<I", len(body)) + body


def sqlite_page():
    h = bytearray(b"SQLite format 3\0" + struct.pack(">HBBBBBBIIIIIIIIIIII", 512, 1, 1, 0, 64, 32, 32, 1, 1, 0, 0, 1, 4, 0, 0, 1, 0, 0, 0))
    h += bytes(512 - len(h))
    h[100] = 0x0D  # empty table leaf
    h[105:107] = struct.pack(">H", 512)
    return bytes(h)


PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\n"
       b"trailer<</Root 1 0 R>>\n%%EOF\n")


def carve_mix():
    parts = [b"\x01\x02Q0BINHDR" + rnd(1200), png(), bytes(5000), zlib.compress(b"zlib payload line\n" * 40),
             b"Plain text region: the quick brown fox jumps over the lazy dog.\n" * 20,
             gzip.compress(b"gzip member text\n" * 30, mtime=0), elf(), bz2.compress(b"bzip2 data " * 50),
             lzma.compress(b"xz data " * 50), zstd_raw(b"zstd raw block payload!"), riff(), sqlite_page(), PDF,
             b"".join(struct.pack("<IIHH", i, i * 3, 7, 0) for i in range(64)),
             "UTF16 little endian string".encode("utf-16-le") + b"\0\0", b"\0" + "UTF16 big endian str".encode("utf-16-be"),
             rnd(700)]
    return b"".join(parts)


def records():
    return b"".join(struct.pack("<IIfI8s", i, 1000 + i * 24, i * 0.5, 0xA5A5, b"rec%05d" % i) for i in range(2000))


# ------------------------------------------------------------------------------------------- regf
class HiveW:
    def __init__(self):
        self.buf = bytearray()

    def cell(self, payload, free=False):
        sz = (len(payload) + 4 + 7) & ~7
        off = len(self.buf)
        self.buf += struct.pack("<i", sz if free else -sz) + payload + bytes(sz - 4 - len(payload))
        return off

    def nk(self, name, parent, subs_off=0xFFFFFFFF, nsub=0, vals_off=0xFFFFFFFF, nval=0, cls_off=0xFFFFFFFF, clen=0, root=False):
        n = name.encode("latin-1")
        flags = 0x20 | (0x0C if root else 0)
        p = (b"nk" + struct.pack("<HQII", flags, 132000000000000000 + len(self.buf), 0, parent) +
             struct.pack("<IIIIIIII", nsub, 0, subs_off, 0xFFFFFFFF, nval, vals_off, 0xFFFFFFFF, cls_off) +
             bytes(20) + struct.pack("<HH", len(n), clen) + n)
        return self.cell(p)

    def vk(self, name, typ, data):
        n = name.encode("latin-1")
        if len(data) <= 4:
            doff = struct.unpack("<I", data.ljust(4, b"\0"))[0]
            dsize = len(data) | 0x80000000
        elif len(data) > 16344:
            segs = [self.cell(data[i:i + 16344]) for i in range(0, len(data), 16344)]
            lst = self.cell(b"".join(struct.pack("<I", s) for s in segs))
            doff = self.cell(b"db" + struct.pack("<HI", len(segs), lst))
            dsize = len(data)
        else:
            doff = self.cell(data)
            dsize = len(data)
        return self.cell(b"vk" + struct.pack("<HIIIHH", len(n), dsize, doff, typ, 1, 0) + n)


def hive_file():
    w = HiveW()
    w.buf = bytearray(32)  # hbin header placeholder so cell offsets are hbin-relative
    sz = lambda s: (s + "\0").encode("utf-16-le")
    vals = [w.vk("Theme", 1, sz("dark.q7s")), w.vk("Path", 2, sz("%APPDATA%\\q0editor")),
            w.vk("Recent", 7, sz("a.q1s") + sz("b.q1s") + b"\0\0"), w.vk("Width", 4, struct.pack("<I", 1920)),
            w.vk("BE", 5, struct.pack(">I", 0x01020304)), w.vk("Big64", 11, struct.pack("<Q", 1 << 40)),
            w.vk("Blob", 3, bytes(range(16))), w.vk("Huge", 3, bytes(i & 255 for i in range(20000))),
            w.vk("", 1, sz("default value"))]
    vlist = w.cell(b"".join(struct.pack("<I", v) for v in vals))
    cls = w.cell("Q0Class".encode("utf-16-le"))
    w.cell(b"deleted key remnant", free=True)
    q0e = w.nk("q0editor", 0, vals_off=vlist, nval=len(vals), cls_off=cls, clen=14)
    lh = w.cell(b"lh" + struct.pack("<H", 1) + struct.pack("<II", q0e, 0x1234))
    q0id = w.nk("Q0id", 0, subs_off=lh, nsub=1)
    lf = w.cell(b"lf" + struct.pack("<H", 1) + struct.pack("<I", q0id) + b"Q0id")
    soft = w.nk("Software", 0, subs_off=lf, nsub=1)
    fs = w.vk("FontSize", 4, struct.pack("<I", 14))
    con = w.nk("Console", 0, vals_off=w.cell(struct.pack("<I", fs)), nval=1)
    env = w.nk("Environment", 0)
    li1 = w.cell(b"li" + struct.pack("<HI", 1, con))
    li2 = w.cell(b"li" + struct.pack("<HII", 2, env, soft))
    ri = w.cell(b"ri" + struct.pack("<HII", 2, li1, li2))
    root = w.nk("ROOT", 0, subs_off=ri, nsub=3, root=True)
    size = (len(w.buf) + 8 + 4095) // 4096 * 4096
    w.buf[0:32] = b"hbin" + struct.pack("<IIQQI", 0, size, 0, 132000000000000000, 0)
    w.buf += struct.pack("<i", size - len(w.buf)) + bytes(size - len(w.buf) - 4)
    base = bytearray(4096)
    base[0:4] = b"regf"
    struct.pack_into("<IIQIIIIIII", base, 4, 7, 7, 132000000000000000, 1, 5, 0, 1, root, size, 1)
    base[48:48 + 64] = "\\??\\C:\\Users\\q0s\\ntuser.dat".encode("utf-16-le")[:64].ljust(64, b"\0")
    x = 0
    for i in range(127):
        x ^= struct.unpack_from("<I", base, 4 * i)[0]
    struct.pack_into("<I", base, 508, x)
    return bytes(base) + bytes(w.buf)


def rpa(version=3):
    files = {"script.rpy": b"label start:\n    \"Hello from q0.\"\n    return\n", "images/bg.png": png(8, 8),
             "audio/x.txt": b"prefix-split member body"}
    key = 0x42424242 if version == 3 else 0
    hdr_len = 34 if version == 3 else 25
    body = bytearray(b"Made with Ren'Py.")
    index = {}
    for name, d in files.items():
        prefix = d[:6] if name == "audio/x.txt" and version == 3 else b""
        rest = d[len(prefix):]
        off = hdr_len + len(body)
        body += rest
        index[name] = [(off ^ key, len(rest) ^ key, prefix)] if version == 3 else [(off, len(rest))]
    idx_off = hdr_len + len(body)
    idx = zlib.compress(pickle.dumps(index, protocol=2))
    head = (b"RPA-3.0 %016x %08x\n" % (idx_off, key)) if version == 3 else (b"RPA-2.0 %016x\n" % idx_off)
    assert len(head) == hdr_len, len(head)
    return head + bytes(body) + idx


def pck(fmt=2):
    files = [("res://project.godot", b"config_version=5\n[application]\nconfig/name=\"q0 demo\"\n"),
             ("res://icon.png", png(16, 16)), ("res://scenes/main.tscn", b"[gd_scene format=3]\n[node name=\"Main\" type=\"Node2D\"]\n")]
    hdr = b"GDPC" + struct.pack("<4I", fmt, 4 if fmt == 2 else 3, 2, 1)
    if fmt >= 2:
        hdr_rest = 12
    else:
        hdr_rest = 0
    dir_entries = []
    dir_size = 4 + sum(4 + ((len(n) + 3) & ~3) + 32 + (4 if fmt >= 2 else 0) for n, _ in files)
    data_start = 20 + hdr_rest + 64 + dir_size
    base = data_start if fmt >= 2 else 0
    blob = bytearray()
    for n, d in files:
        p = n.encode()
        p = p + bytes(((len(p) + 3) & ~3) - len(p))
        off = (data_start + len(blob)) - base
        e = struct.pack("<I", len(p)) + p + struct.pack("<QQ", off, len(d)) + hashlib.md5(d).digest()
        if fmt >= 2:
            e += struct.pack("<I", 0)
        dir_entries.append(e)
        blob += d
    out = hdr + (struct.pack("<IQ", 0, base) if fmt >= 2 else b"") + bytes(64) + struct.pack("<I", len(files)) + b"".join(dir_entries)
    assert len(out) == data_start
    return out + bytes(blob)


def gamemaker():
    # strings live in STRG; GEN8 pointers point at the string characters
    strs = ["q0game", "q0game.win", "Default", "obj_player", "Hello GameMaker"]
    gen8_size = 72
    strg_off = 8 + 8 + gen8_size  # FORM hdr + GEN8 hdr + body
    strg_body_hdr = 4 + 4 * len(strs)
    ptrs, sbuf = [], bytearray()
    base = strg_off + 8 + strg_body_hdr
    for s in strs:
        ptrs.append(base + len(sbuf))
        b = s.encode()
        sbuf += struct.pack("<I", len(b)) + b + b"\0"
    strg = struct.pack("<I", len(strs)) + b"".join(struct.pack("<I", p) for p in ptrs) + bytes(sbuf)
    sp = lambda i: ptrs[i] + 4
    gen8 = bytes([0, 17, 0, 0]) + struct.pack("<5I", sp(1), sp(2), 100000, 10000000, 4242) + bytes(range(16)) + \
        struct.pack("<7I", sp(0), 1, 0, 0, 7, 1280, 720) + bytes(4)
    assert len(gen8) == gen8_size, len(gen8)
    txtr = struct.pack("<I", 1) + struct.pack("<I", 0) + png(8, 4)
    code = b"\x00" * 16
    chunks = b"GEN8" + struct.pack("<I", len(gen8)) + gen8 + b"STRG" + struct.pack("<I", len(strg)) + strg + \
        b"TXTR" + struct.pack("<I", len(txtr)) + txtr + b"CODE" + struct.pack("<I", len(code)) + code
    return b"FORM" + struct.pack("<I", len(chunks)) + chunks


def bootimg(v=2):
    kernel = gzip.compress(b"Linux kernel image q0 " * 100, mtime=0)
    ramdisk = gzip.compress(b"070701" + b"0" * 100 + b"TRAILER!!!", mtime=0)
    dtb = b"\xd0\x0d\xfe\xed" + bytes(60)
    osv = (13 << 25) | (26 << 4) | 11  # Android 13.0.0, patch level 2026-11
    if v >= 3:
        page = 4096
        h = bytearray(4096)
        h[0:8] = b"ANDROID!"
        struct.pack_into("<4I", h, 8, len(kernel), len(ramdisk), osv, 1580)
        struct.pack_into("<I", h, 40, 3)
        h[44:44 + 23] = b"console=ttyS0 q0=boot3\0"
        secs = [kernel, ramdisk]
    else:
        page = 2048
        h = bytearray(page)
        h[0:8] = b"ANDROID!"
        struct.pack_into("<10I", h, 8, len(kernel), 0x10008000, len(ramdisk), 0x11000000, 0, 0x10F00000, 0x10000100, page, 2, osv)
        h[48:56] = b"q0board\0"
        h[64:64 + 26] = b"console=ttyMSM0 androidboot\0"[:26]
        struct.pack_into("<IQI", h, 1632, 0, 0, 1660)
        struct.pack_into("<IQ", h, 1648, len(dtb), 0x1F00000)
        secs = [kernel, ramdisk, dtb]
    out = bytes(h)
    for s in secs:
        out += s + bytes((-len(s)) % page)
    return out


def uimage(multi=False):
    if multi:
        a, b = gzip.compress(b"kernel part", mtime=0), b"\xd0\x0d\xfe\xed" + bytes(28)
        body = struct.pack(">III", len(a), len(b), 0) + a + bytes((-len(a)) % 4) + b
        typ, comp = 4, 0
    else:
        body = gzip.compress(b"Linux ARM zImage q0 " * 64, mtime=0)
        typ, comp = 2, 1
    hdr = bytearray(struct.pack(">7I4B", 0x27051956, 0, 1700000000, len(body), 0x80008000, 0x80008000, zlib.crc32(body),
                                5, 2, typ, comp) + b"q0 Linux".ljust(32, b"\0"))
    struct.pack_into(">I", hdr, 4, zlib.crc32(bytes(hdr)))
    return bytes(hdr) + body


def lz4_literals(data):
    """LZ4 block containing only literals (valid stream)."""
    n = len(data)
    if n < 15:
        return bytes([n << 4]) + data
    rest, out = n - 15, bytearray([0xF0])
    while rest >= 255:
        out.append(255)
        rest -= 255
    out.append(rest)
    return bytes(out) + data


def serialized():
    meta = b"2021.3.16f1\0" + struct.pack("<I", 5) + b"\x01" + struct.pack("<I", 0) + bytes(16)
    md = len(meta)
    doff = 4096
    fsz = doff + 64
    h = struct.pack(">4I", md, fsz, 17, doff) + b"\0\0\0\0"
    body = h + meta
    return body + bytes(doff - len(body)) + b"object data " * 5 + bytes(4)


def unityfs():
    cab = serialized()
    res = b"resS raw stream bytes " * 10
    stream = cab + res
    b1, b2 = stream[:3000], stream[3000:]
    c2 = lz4_literals(b2)
    nodes = [(0, len(cab), 4, b"CAB-0123456789abcdef"), (len(cab), len(res), 0, b"CAB-0123456789abcdef.resS")]
    bi = bytes(16) + struct.pack(">I", 2) + struct.pack(">IIH", len(b1), len(b1), 0) + struct.pack(">IIH", len(b2), len(c2), 2)
    bi += struct.pack(">I", len(nodes)) + b"".join(struct.pack(">QQI", o, s, f) + n + b"\0" for o, s, f, n in nodes)
    cbi = lz4_literals(bi)
    head = b"UnityFS\0" + struct.pack(">I", 6) + b"5.x.x\0" + b"2021.3.16f1\0"
    total = len(head) + 20 + len(cbi) + len(b1) + len(c2)
    head += struct.pack(">QIII", total, len(cbi), len(bi), 0x40 | 2)
    return head + cbi + b1 + c2


def main():
    os.makedirs(OUT, exist_ok=True)
    out = {"carve_mix.bin": carve_mix(), "records.dat": records(), "NTUSER.DAT": hive_file(),
           "archive.rpa": rpa(3), "archive2.rpa": rpa(2), "game.pck": pck(2), "game_v1.pck": pck(1),
           "data.win": gamemaker(), "boot.img": bootimg(2), "boot_v3.img": bootimg(3), "kernel.uimg": uimage(),
           "multi.uimg": uimage(True), "bundle.unity3d": unityfs(), "level0.assets": serialized()}
    for n, d in out.items():
        with open(os.path.join(OUT, n), "wb") as f:
            f.write(d)
        print(n, len(d))


if __name__ == "__main__":
    main()
