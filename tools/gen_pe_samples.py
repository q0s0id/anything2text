#!/usr/bin/env python3
"""Hand-build small but structurally valid PE files for the tests (no mingw on the box,
no downloaded binaries). Writes tests/samples/exe/tiny64.exe (PE32+, imports, debug
CodeView RSDS, resources: VS_VERSION_INFO + manifest + PNG RCDATA, Rich header, ZIP overlay)
and tiny32.dll (PE32 DLL with exports incl. a forwarder, imports by ordinal, base relocs).
The machine code is a stub (`ret`); the files are for parsers, not for running."""
import io, os, struct, zipfile, zlib

OUT = os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "exe")
FA, SA = 0x200, 0x1000


def align(n, a):
    return (n + a - 1) // a * a


def rol(v, n):
    n &= 31
    return ((v << n) | (v >> (32 - n))) & 0xFFFFFFFF if n else v


def rich(dos_prefix: bytes, entries):
    start = len(dos_prefix)
    csum = start
    for i, b in enumerate(dos_prefix):
        if 0x3C <= i < 0x40:
            continue
        csum = (csum + rol(b, i)) & 0xFFFFFFFF
    for cid, cnt in entries:
        csum = (csum + rol(cid, cnt)) & 0xFFFFFFFF
    k = csum
    out = struct.pack("<4I", 0x536E6144 ^ k, k, k, k)
    for cid, cnt in entries:
        out += struct.pack("<II", cid ^ k, cnt ^ k)
    return out + b"Rich" + struct.pack("<I", k)


def png(w=4, h=4):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    raw = b"".join(b"\0" + bytes([(x * 50) % 256, 128, 255 - (x * 50) % 256, 255]) * w for x in range(h))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class Sec:
    def __init__(self, name, rva, chars):
        self.name, self.rva, self.chars, self.buf = name, rva, chars, bytearray()

    def add(self, b, al=4):
        while len(self.buf) % al:
            self.buf.append(0)
        off = len(self.buf)
        self.buf += b
        return self.rva + off


def u16z(s):
    return s.encode("utf-16-le") + b"\0\0"


def vs(key, value=b"", wtype=0, children=(), vlen=None):
    body = struct.pack("<HHH", 0, 0, wtype) + u16z(key)
    while len(body) % 4:
        body += b"\0"
    body += value
    for c in children:
        while len(body) % 4:
            body += b"\0"
        body += c
    if vlen is None:
        vlen = len(value) // 2 if wtype == 1 else len(value)
    return struct.pack("<HH", len(body), vlen) + body[4:]


def vs_str(k, v):
    return vs(k, u16z(v), 1)


def version_info():
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x10000, (1 << 16) | 2, (3 << 16) | 4, (1 << 16) | 2, (3 << 16) | 4, 0x3F, 0, 0x40004, 1, 0, 0, 0)
    strings = [("CompanyName", "q0id"), ("FileDescription", "anything2text PE sample"), ("FileVersion", "1.2.3.4"),
               ("ProductName", "a2t tiny"), ("OriginalFilename", "tiny64.exe")]
    st = vs("040904b0", b"", 1, [vs_str(k, v) for k, v in strings], vlen=0)
    sfi = vs("StringFileInfo", b"", 1, [st], vlen=0)
    vfi = vs("VarFileInfo", b"", 1, [vs("Translation", struct.pack("<HH", 0x409, 1200), 0)], vlen=0)
    return vs("VS_VERSION_INFO", fixed, 0, [sfi, vfi])


MANIFEST = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0"><assemblyIdentity name="q0id.a2t.tiny" version="1.2.3.4" type="win32"/></assembly>\n'


def resources(sec: Sec, leaves):
    """leaves: list of (type, name, lang, bytes); type/name int or str. Three-level tree."""
    tree = {}
    for t, n, l, b in leaves:
        tree.setdefault(t, {}).setdefault(n, {})[l] = b
    # layout: directories first, then strings, then data entries, then data
    dirs, strings, dentries, datas = [], [], [], []
    def key(k):
        return (0, k) if isinstance(k, str) else (1, k)
    # compute sizes with two passes: build structure list
    layout = []
    def build(node, depth):
        items = sorted(node.items(), key=lambda kv: key(kv[0]))
        d = {"items": items, "depth": depth, "entries": []}
        layout.append(d)
        for k, v in items:
            if depth < 2:
                d["entries"].append((k, build(v, depth + 1)))
            else:
                d["entries"].append((k, ("leaf", v)))
        return d
    build(tree, 0)
    off = 0
    for d in layout:
        d["off"] = off
        off += 16 + 8 * len(d["entries"])
    str_off = {}
    for d in layout:
        for k, _ in d["entries"]:
            if isinstance(k, str) and k not in str_off:
                str_off[k] = off
                off += 2 + 2 * len(k)
    off = align(off, 4)
    leaf_list = [(d, k, v) for d in layout for k, v in d["entries"] if isinstance(v, tuple)]
    de_off = {}
    for i, (d, k, v) in enumerate(leaf_list):
        de_off[id(v)] = off
        off += 16
    data_off = {}
    for d, k, v in leaf_list:
        off = align(off, 8)
        data_off[id(v)] = off
        off += len(v[1])
    blob = bytearray(align(off, 8))
    base = sec.rva
    for d in layout:
        named = sum(1 for k, _ in d["entries"] if isinstance(k, str))
        struct.pack_into("<IIHHHH", blob, d["off"], 0, 0, 4, 0, named, len(d["entries"]) - named)
        for i, (k, v) in enumerate(d["entries"]):
            nm = (0x80000000 | str_off[k]) if isinstance(k, str) else k
            od = de_off[id(v)] if isinstance(v, tuple) else (0x80000000 | v["off"])
            struct.pack_into("<II", blob, d["off"] + 16 + 8 * i, nm, od)
    for k, o in str_off.items():
        struct.pack_into("<H", blob, o, len(k))
        blob[o + 2:o + 2 + 2 * len(k)] = k.encode("utf-16-le")
    for d, k, v in leaf_list:
        struct.pack_into("<IIII", blob, de_off[id(v)], base + data_off[id(v)], len(v[1]), 0, 0)
        blob[data_off[id(v)]:data_off[id(v)] + len(v[1])] = v[1]
    sec.add(bytes(blob))
    return base, len(blob)


def imports(sec: Sec, dlls, is64):
    tsz = 8 if is64 else 4
    flag = (1 << 63) if is64 else (1 << 31)
    desc_rva = sec.add(b"\0" * (20 * (len(dlls) + 1)))
    descs = []
    for dll, funcs in dlls:
        hn = []
        for f in funcs:
            if isinstance(f, int):
                hn.append(flag | f)
            else:
                hn.append(sec.add(struct.pack("<H", 0) + f.encode() + b"\0", 2))
        fmt = "<Q" if is64 else "<I"
        ilt = sec.add(b"".join(struct.pack(fmt, x) for x in hn) + b"\0" * tsz, 8)
        iat = sec.add(b"".join(struct.pack(fmt, x) for x in hn) + b"\0" * tsz, 8)
        name = sec.add(dll.encode() + b"\0")
        descs.append((ilt, name, iat))
    o = desc_rva - sec.rva
    for i, (ilt, name, iat) in enumerate(descs):
        struct.pack_into("<5I", sec.buf, o + 20 * i, ilt, 0, 0, name, iat)
    return desc_rva, 20 * (len(dlls) + 1)


def exports(sec: Sec, dllname, funcs, text_rva):
    """funcs: list of (name, rva or forwarder-str)."""
    start = sec.add(b"\0" * 40)
    name_rva = sec.add(dllname.encode() + b"\0")
    fwd = {}
    for n, v in funcs:
        if isinstance(v, str):
            fwd[n] = sec.add(v.encode() + b"\0")
    eat = sec.add(b"".join(struct.pack("<I", fwd.get(n, v if isinstance(v, int) else 0)) for n, v in funcs))
    order = sorted(range(len(funcs)), key=lambda i: funcs[i][0])
    nrvas = [sec.add(funcs[i][0].encode() + b"\0") for i in order]
    ent = sec.add(b"".join(struct.pack("<I", r) for r in nrvas))
    eot = sec.add(b"".join(struct.pack("<H", i) for i in order))
    end = sec.rva + len(sec.buf)
    struct.pack_into("<IIHHIIIIIII", sec.buf, start - sec.rva, 0, 0x5F000000, 1, 0, name_rva, 1, len(funcs), len(funcs), eat, ent, eot)
    return start, end - start


def build(is64, dll, overlay=b"", with_rich=True, extra_resources=()):
    text = Sec(".text", 0x1000, 0x60000020)
    rdata = Sec(".rdata", 0x2000, 0x40000040)
    rsrc = Sec(".rsrc", 0x3000, 0x40000040)
    reloc = Sec(".reloc", 0x4000, 0x42000040)
    text.add(b"\xc3" + b"\xcc" * 15)  # ret; int3 padding
    text.add(b"\x31\xc0\xc3")  # xor eax,eax; ret (exported function)
    dirs = [(0, 0)] * 16
    if dll:
        dirs[0] = exports(rdata, "tiny32.dll", [("a2t_add", 0x1010), ("a2t_zero", 0x1010), ("a2t_forward", "KERNEL32.GetTickCount")], 0x1000)
        dirs[1] = imports(rdata, [("KERNEL32.dll", ["GetTickCount", 17]), ("USER32.dll", [None.__class__ and "MessageBoxW"])], is64)
    else:
        dirs[1] = imports(rdata, [("KERNEL32.dll", ["ExitProcess", "GetModuleHandleW", 0x2A]), ("msvcrt.dll", ["printf"])], is64)
        cv = b"RSDS" + bytes(range(16)) + struct.pack("<I", 3) + b"C:\\build\\a2t\\tiny64.pdb\0"
        cv_rva = rdata.add(cv)
        dbg_rva = rdata.add(struct.pack("<IIHHIIII", 0, 0x5F000000, 0, 0, 2, len(cv), cv_rva, 0))  # PointerToRawData patched later
        dirs[6] = (dbg_rva, 28)
        dirs[2] = resources(rsrc, [(16, 1, 0x409, version_info()), (24, 1, 0x409, MANIFEST), (10, "LOGO", 0x409, png()),
                                   ("A2TDATA", "BLOB", 0, b"just some custom bytes")] + list(extra_resources))
    relocs = struct.pack("<IIHH", 0x1000, 12, 0x3000 | 0x10 if not is64 else 0xA000 | 0x10, 0)
    reloc.add(relocs)
    dirs[5] = (0x4000, len(relocs))
    secs = [s for s in (text, rdata, rsrc, reloc) if s.buf]
    nsec = len(secs)
    soh_opt = (112 if is64 else 96) + 16 * 8
    stub_code = bytes.fromhex("0e1fba0e00b409cd21b8014ccd21") + b"This program cannot be run in DOS mode.\r\r\n$" + b"\0" * 7
    dos = bytearray(64)
    dos[0:2] = b"MZ"
    struct.pack_into("<13H", dos, 2, 0x90, 3, 0, 4, 0, 0xFFFF, 0, 0xB8, 0, 0, 0, 0x40, 0)
    prefix = bytes(dos) + stub_code
    rh = rich(prefix[:0x3C] + b"\0\0\0\0" + prefix[0x40:], [(0x01045B9C, 3), (0x00FF7809, 1), (0x01037809, 12)]) if with_rich else b""
    lfanew = align(len(prefix) + len(rh), 8)
    struct.pack_into("<I", dos, 60, lfanew)
    prefix = bytes(dos) + stub_code
    head = bytearray(prefix + rh)
    head += b"\0" * (lfanew - len(head))
    chars = 0x0022 | (0x2000 if dll else 0) | (0 if is64 else 0x100)
    head += b"PE\0\0" + struct.pack("<HHIIIHH", 0x8664 if is64 else 0x14C, nsec, 0x5F000000, 0, 0, soh_opt, chars)
    soh = align(len(head) + soh_opt + 40 * nsec, FA)
    size_image = max(s.rva + align(len(s.buf), SA) for s in secs)
    size_code = align(len(text.buf), FA)
    size_init = sum(align(len(s.buf), FA) for s in secs if s is not text)
    if is64:
        opt = struct.pack("<HBBIIIIIQIIHHHHHHIIIIHHQQQQII", 0x20B, 14, 0, size_code, size_init, 0, 0x1000, 0x1000, 0x140000000, SA, FA,
                          6, 0, 1, 2, 6, 0, 0, size_image, soh, 0, 3, 0x8160, 0x100000, 0x1000, 0x100000, 0x1000, 0, 16)
    else:
        opt = struct.pack("<HBBIIIIIIIIIHHHHHHIIIIHHIIIIII", 0x10B, 14, 0, size_code, size_init, 0, 0x1000, 0x1000, 0x2000, 0x10000000, SA, FA,
                          6, 0, 1, 2, 6, 0, 0, size_image, soh, 0, 2, 0x0140, 0x100000, 0x1000, 0x100000, 0x1000, 0, 16)
    opt += b"".join(struct.pack("<II", *d) for d in dirs)
    csum_off = len(head) + 64
    head += opt
    raw = soh
    table, bodies = b"", []
    for s in secs:
        rs = align(len(s.buf), FA)
        table += struct.pack("<8sIIIIIIHHI", s.name.encode(), len(s.buf), s.rva, rs, raw, 0, 0, 0, 0, s.chars)
        bodies.append((raw, bytes(s.buf) + b"\0" * (rs - len(s.buf))))
        raw += rs
    head += table
    head += b"\0" * (soh - len(head))
    img = bytearray(head)
    for off, b in bodies:
        img += b
    if not dll:  # patch debug PointerToRawData
        o = 0x2000
        rd = next(off for (off, _), s in zip(bodies, secs) if s is rdata)
        dbg_off = rd + (dirs[6][0] - 0x2000)
        struct.pack_into("<I", img, dbg_off + 24, rd + (struct.unpack_from("<I", img, dbg_off + 20)[0] - 0x2000))
    img += overlay
    # real PE checksum
    from_ = bytes(img)
    b = bytearray(from_)
    b[csum_off:csum_off + 4] = b"\0" * 4
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack(f"<{len(b) // 2}H", b))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    struct.pack_into("<I", img, csum_off, (s + len(from_)) & 0xFFFFFFFF)
    return bytes(img)


def main():
    os.makedirs(OUT, exist_ok=True)
    zb = io.BytesIO()
    with zipfile.ZipFile(zb, "w") as z:
        z.writestr("payload/readme.txt", "appended to the exe as overlay\n")
    for name, data in (("tiny64.exe", build(True, False, zb.getvalue())), ("tiny32.dll", build(False, True))):
        with open(os.path.join(OUT, name), "wb") as f:
            f.write(data)
        print(name, len(data))


if __name__ == "__main__":
    main()
