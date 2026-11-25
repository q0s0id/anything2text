#!/usr/bin/env python3
"""Build synthetic Sony PSP samples (dev-only; the ISO needs pycdlib:
/workspace/a2t-devvenv/bin/python tools/gen_psp_samples.py). The builder functions below have
no third-party dependencies, so tests/test_psp.py imports them to build variants on the fly
(e.g. the ~1 MiB PS1-classic EBOOT, which is mostly zero padding and therefore not committed).

tests/samples/psp/:
- game.iso: PSP UMD game layout: UMD_DATA.BIN, PSP_GAME/PARAM.SFO (UG), ICON0.PNG, PIC1.PNG,
  SYSDIR/EBOOT.BIN (~PSP header + random "encrypted" payload), SYSDIR/BOOT.BIN (zero-filled),
  USRDIR/DATA.BIN (half compressible text, half random -> plain blocks in CSO/ZSO).
- game.cso: CISO v1, raw deflate, index_shift 0.  game_a2.cso: CISO v1, index_shift 2 (4-byte
  aligned blocks with zero padding).  game_v2.cso: CISO v2 (LZ4 + deflate, best per block).
- game.zso: ZISO, LZ4 blocks (own LZ4 compressor below; cross-checked with the lz4 module if installed).
- homebrew.pbp: EBOOT.PBP with PARAM.SFO (MG), ICON0.PNG, PIC1.PNG, DATA.PSP = plain MIPS ELF with
  .rodata.sceModuleInfo, no DATA.PSAR.
- npumd.pbp: EBOOT.PBP with DATA.PSP = ~PSP module and DATA.PSAR = NPUMDIMG header + random bytes.
- savedata.sfo: save-data PARAM.SFO (MS) with utf8-S binary entries (SAVEDATA_FILE_LIST/PARAMS).

The CSO/ZSO writers follow maxcso's README_CSO.md (CISO v1/v2) and ziso (ZISO = CISO layout with
LZ4 blocks, bit 31 = stored uncompressed).
"""
import io
import os
import random
import struct
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "psp")


def png(w, h, rgb):
    chunk = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b) & 0xFFFFFFFF)  # noqa: E731
    raw = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


# ------------------------------------------------------------------------------ PARAM.SFO
def build_sfo(entries):
    """entries: list of (key, kind, value, max_len|None); kind in utf8 / utf8-S / int32."""
    entries = sorted(entries, key=lambda e: e[0])
    keys, datas, index = b"", b"", []
    for key, kind, value, mx in entries:
        koff = len(keys)
        keys += key.encode() + b"\0"
        if kind == "int32":
            raw, fmt, mx = struct.pack("<I", value), 0x0404, 4
        elif kind == "utf8":
            raw, fmt = value.encode("utf-8") + b"\0", 0x0204
        else:
            raw, fmt = bytes(value), 0x0004
        mx = mx or (len(raw) + 3) // 4 * 4
        index.append(struct.pack("<HHIII", koff, fmt, len(raw), mx, len(datas)))
        datas += raw + bytes(mx - len(raw))
    keys += bytes(-len(keys) % 4)
    kt = 20 + 16 * len(entries)
    dt = kt + len(keys)
    return b"\0PSF" + b"\x01\x01\x00\x00" + struct.pack("<III", kt, dt, len(entries)) + b"".join(index) + keys + datas


def game_sfo():
    return build_sfo([("BOOTABLE", "int32", 1, None), ("CATEGORY", "utf8", "UG", 4), ("DISC_ID", "utf8", "ULUS99999", 16),
                      ("DISC_NUMBER", "int32", 1, None), ("DISC_TOTAL", "int32", 1, None), ("DISC_VERSION", "utf8", "1.02", 8),
                      ("PARENTAL_LEVEL", "int32", 5, None), ("PSP_SYSTEM_VER", "utf8", "3.50", 8), ("REGION", "int32", 0x8000, None),
                      ("TITLE", "utf8", "A2T Test Game", 128), ("TITLE_0", "utf8", "テストゲーム", 128), ("ATTRIBUTE", "int32", 0x3, None)])


def homebrew_sfo():
    return build_sfo([("BOOTABLE", "int32", 1, None), ("CATEGORY", "utf8", "MG", 4), ("DISC_ID", "utf8", "UCJS10041", 16),
                      ("DISC_VERSION", "utf8", "1.00", 8), ("PARENTAL_LEVEL", "int32", 1, None), ("PSP_SYSTEM_VER", "utf8", "1.00", 8),
                      ("REGION", "int32", 0x8000, None), ("TITLE", "utf8", "A2T Homebrew", 128), ("MEMSIZE", "int32", 1, None)])


def savedata_sfo():
    return build_sfo([("CATEGORY", "utf8", "MS", 4), ("PARENTAL_LEVEL", "int32", 1, None),
                      ("SAVEDATA_DETAIL", "utf8", "Chapter 3\r\nLevel 12", 1024), ("SAVEDATA_DIRECTORY", "utf8", "ULUS99999SAVE00", 64),
                      ("SAVEDATA_FILE_LIST", "utf8-S", b"DATA.BIN\0\0\0\0\0\0\0\0\0\0\0\0" + bytes(range(1, 17)), 3168),
                      ("SAVEDATA_PARAMS", "utf8-S", bytes([0x41] + [0x00] * 3 + list(range(0x80, 0x9c))), 128),
                      ("SAVEDATA_TITLE", "utf8", "Slot 1", 128), ("TITLE", "utf8", "A2T Test Game", 128)])


# ------------------------------------------------------------------------- ~PSP / ELF / PBP
def psp_module(modname=b"A2TGame", payload_len=4096, seed=7):
    rnd = random.Random(seed)
    payload = rnd.randbytes(payload_len)
    h = bytearray(0x150)
    h[0:4] = b"~PSP"
    struct.pack_into("<HH", h, 4, 0x0000, 0x0001)
    h[8], h[9] = 1, 1
    h[0x0A:0x0A + len(modname)] = modname
    h[0x26], h[0x27] = 1, 2
    struct.pack_into("<IIIIi", h, 0x28, 0x5000, 0x150 + payload_len, 0x8C, 0x3A10, 0x400)
    struct.pack_into("<4H", h, 0x3C, 64, 16, 0, 0)
    struct.pack_into("<4I", h, 0x44, 0x08804000, 0x08808000, 0, 0)
    struct.pack_into("<4i", h, 0x54, 0x3000, 0x800, 0, 0)
    struct.pack_into("<I", h, 0x78, 0x05000010)
    h[0x7C] = 3
    h[0x80:0x150] = rnd.randbytes(0xD0)
    struct.pack_into("<II", h, 0xB0, payload_len, 0x150)
    struct.pack_into("<I", h, 0xD0, 0xD91609F0)
    return bytes(h) + payload


def mips_elf(modname=b"a2t_homebrew"):
    text = struct.pack("<II", 0x03E00008, 0x00000000)  # jr $ra ; nop
    mi = struct.pack("<HBB", 0x0000, 1, 1) + modname.ljust(28, b"\0")[:28] + struct.pack("<5I", 0x08810000, 0x08804100, 0x08804110, 0x08804110, 0x08804120)
    shstr = b"\0.text\0.rodata.sceModuleInfo\0.shstrtab\0"
    off_text = 52 + 32
    off_mi = off_text + len(text)
    off_str = off_mi + len(mi)
    shoff = (off_str + len(shstr) + 3) // 4 * 4
    eh = b"\x7fELF" + bytes([1, 1, 1, 0]) + bytes(8) + struct.pack("<HHIIIIIHHHHHH", 2, 8, 1, 0x08804000, 52, shoff, 0x10A23001, 52, 32, 1, 40, 4, 3)
    ph = struct.pack("<8I", 1, off_text, 0x08804000, off_mi, len(text) + len(mi), len(text) + len(mi), 5, 16)
    sh = bytes(40)
    sh += struct.pack("<10I", 1, 1, 6, 0x08804000, off_text, len(text), 0, 0, 4, 0)
    sh += struct.pack("<10I", 7, 1, 2, 0x08804008, off_mi, len(mi), 0, 0, 4, 0)
    sh += struct.pack("<10I", 29, 3, 0, 0, off_str, len(shstr), 0, 0, 1, 0)
    body = eh + ph + text + mi + shstr
    return body + bytes(shoff - len(body)) + sh


def build_pbp(sections, version=0x00010000):
    """sections: dict name -> bytes for the 8 PBP sections (missing = empty)."""
    names = ("PARAM.SFO", "ICON0.PNG", "ICON1.PMF", "PIC0.PNG", "PIC1.PNG", "SND0.AT3", "DATA.PSP", "DATA.PSAR")
    offs, body, pos = [], b"", 0x28
    for n in names:
        b = sections.get(n, b"")
        offs.append(pos)
        body += b
        pos += len(b)
    return b"\0PBP" + struct.pack("<I8I", version, *offs) + body


def homebrew_pbp():
    return build_pbp({"PARAM.SFO": homebrew_sfo(), "ICON0.PNG": png(144, 80, (0x20, 0x60, 0xC0)), "PIC1.PNG": png(48, 27, (0, 0, 0)),
                      "DATA.PSP": mips_elf()})


def npumd_pbp():
    sfo = build_sfo([("BOOTABLE", "int32", 1, None), ("CATEGORY", "utf8", "EG", 4), ("DISC_ID", "utf8", "NPUH10001", 16),
                     ("DISC_VERSION", "utf8", "1.00", 8), ("PARENTAL_LEVEL", "int32", 3, None), ("PSP_SYSTEM_VER", "utf8", "6.20", 8),
                     ("REGION", "int32", 0x8000, None), ("TITLE", "utf8", "A2T PSN Game", 128)])
    psar = b"NPUMDIMG" + struct.pack("<II", 2, 0x10) + b"UP9999-NPUH10001_00-A2TPSNGAME000000".ljust(0x30, b"\0") + random.Random(3).randbytes(4000)
    return build_pbp({"PARAM.SFO": sfo, "ICON0.PNG": png(144, 80, (0xC0, 0x20, 0x20)), "DATA.PSP": psp_module(b"A2TPsn", 1024, 9), "DATA.PSAR": psar})


# ------------------------------------------------------------------------------- PS1 classic
def _bcd(n):
    return (n // 10) << 4 | n % 10


def raw_mode2(cooked):
    """2048-byte sectors -> 2352-byte MODE2 form-1 sectors (EDC/ECC left zero)."""
    out = bytearray()
    for i in range(len(cooked) // 2048):
        lba = i + 150
        m, s, f = lba // 4500, lba // 75 % 60, lba % 75
        out += b"\x00" + b"\xff" * 10 + b"\x00" + bytes([_bcd(m), _bcd(s), _bcd(f), 2]) + b"\x00\x00\x08\x00" * 2
        out += cooked[i * 2048:(i + 1) * 2048] + bytes(280)
    return bytes(out)


def build_psisoimg(raw, disc_id=b"_SLUS_99999", title=b"A2T PS1 TEST", stored_blocks=(1,)):
    blk = 0x9300
    raw = raw + bytes(-len(raw) % blk)
    hdr = bytearray(0x100000)
    hdr[0:12] = b"PSISOIMG0000"
    hdr[0x400:0x400 + len(disc_id)] = disc_id
    hdr[0xE2C:0xE2C + len(title)] = title
    data, pos = b"", 0
    for i in range(len(raw) // blk):
        chunk = raw[i * blk:(i + 1) * blk]
        if i in stored_blocks:
            comp = chunk
        else:
            c = zlib.compressobj(9, zlib.DEFLATED, -15)
            comp = c.compress(chunk) + c.flush()
        struct.pack_into("<IH", hdr, 0x4000 + 32 * i, pos, len(comp))
        data += comp
        pos += len(comp)
    struct.pack_into("<I", hdr, 0xC, 0x100000 + len(data))
    sd = b"STARTDAT" + struct.pack("<4I", 1, 1, 0x50, 0) + bytes(0x50 - 24)
    return bytes(hdr) + data + sd + png(8, 8, (9, 9, 9))


def ps1_pbp(cooked_iso):
    sfo = build_sfo([("BOOTABLE", "int32", 1, None), ("CATEGORY", "utf8", "ME", 4), ("DISC_ID", "utf8", "SLUS99999", 16),
                     ("DISC_VERSION", "utf8", "1.00", 8), ("PARENTAL_LEVEL", "int32", 3, None), ("PSP_SYSTEM_VER", "utf8", "3.01", 8),
                     ("REGION", "int32", 0x8000, None), ("TITLE", "utf8", "A2T PS1 Classic", 128)])
    return build_pbp({"PARAM.SFO": sfo, "ICON0.PNG": png(80, 80, (1, 2, 3)), "DATA.PSP": psp_module(b"pops", 512, 5),
                      "DATA.PSAR": build_psisoimg(raw_mode2(cooked_iso))})


# ------------------------------------------------------------------------------------ LZ4
def lz4_compress(src):
    """Greedy LZ4 block compressor (format: lz4 block spec; last 5 bytes literals, no match
    starting within the last 12 bytes)."""
    n = len(src)
    out = bytearray()
    table = {}
    anchor = i = 0

    def length(v):
        while v >= 255:
            out.append(255)
            v -= 255
        out.append(v)

    while i + 12 < n:
        key = src[i:i + 4]
        ref = table.get(key)
        table[key] = i
        if ref is None or i - ref > 65535:
            i += 1
            continue
        ml = 4
        while i + ml < n - 5 and src[ref + ml] == src[i + ml]:
            ml += 1
        lit = i - anchor
        out.append((min(lit, 15) << 4) | min(ml - 4, 15))
        if lit >= 15:
            length(lit - 15)
        out += src[anchor:i]
        out += struct.pack("<H", i - ref)
        if ml - 4 >= 15:
            length(ml - 4 - 15)
        i += ml
        anchor = i
    lit = n - anchor
    out.append(min(lit, 15) << 4)
    if lit >= 15:
        length(lit - 15)
    out += src[anchor:]
    return bytes(out)


def deflate_raw(b):
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return c.compress(b) + c.flush()


def write_ciso(iso, magic=b"CISO", version=1, block_size=2048, shift=0):
    n = -(-len(iso) // block_size)
    align = 1 << shift
    pos = 24 + 4 * (n + 1)
    pos += -pos % align
    idx, body = [], bytearray()
    start = pos
    for i in range(n):
        blk = iso[i * block_size:(i + 1) * block_size]
        if magic == b"ZISO":
            comp = lz4_compress(blk)
            plain = len(comp) >= len(blk)
            flag = 0x80000000 if plain else 0
        elif version == 2:
            d, z = deflate_raw(blk), lz4_compress(blk)
            comp, flag = (z, 0x80000000) if len(z) < len(d) else (d, 0)
            plain = len(comp) + (-len(comp) % align) >= block_size
            if plain:
                flag = 0
        else:
            comp = deflate_raw(blk)
            plain = len(comp) >= len(blk)
            flag = 0x80000000 if plain else 0
        data = blk if plain else comp
        idx.append(flag | (pos >> shift))
        body += data + bytes(-len(data) % align)
        pos += len(data) + (-len(data) % align)
    idx.append(pos >> shift)
    hdr = magic + struct.pack("<IQIBB", 0x18, len(iso), block_size, version, shift) + b"\0\0"
    head = hdr + struct.pack(f"<{n + 1}I", *idx)
    return head + bytes(start - len(head)) + bytes(body)


# ------------------------------------------------------------------------------------- ISO
def build_iso():
    import pycdlib

    rnd = random.Random(1)
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=1, sys_ident="PSP GAME", vol_ident="UMD", app_ident_str="PSP GAME", pub_ident_str="ANYTHING2TEXT")
    for d in ("/PSP_GAME", "/PSP_GAME/SYSDIR", "/PSP_GAME/USRDIR"):
        iso.add_directory(d)

    def add(data, p):
        iso.add_fp(io.BytesIO(data), len(data), p + ";1")

    add(b"ULUS-99999|0123456789ABCDEF|0001|G|", "/UMD_DATA.BIN")
    add(game_sfo(), "/PSP_GAME/PARAM.SFO")
    add(png(144, 80, (0x10, 0x80, 0x40)), "/PSP_GAME/ICON0.PNG")
    add(png(96, 54, (0x30, 0x30, 0x60)), "/PSP_GAME/PIC1.PNG")
    add(psp_module(), "/PSP_GAME/SYSDIR/EBOOT.BIN")
    add(bytes(8192), "/PSP_GAME/SYSDIR/BOOT.BIN")
    text = b"".join(b"level %04d: the quick brown fox jumps over the lazy dog\n" % i for i in range(300))
    add(text[:16384] + rnd.randbytes(16384), "/PSP_GAME/USRDIR/DATA.BIN")
    b = io.BytesIO()
    iso.write_fp(b)
    return b.getvalue()


def main():
    os.makedirs(OUT, exist_ok=True)
    iso = build_iso()
    files = {"game.iso": iso, "game.cso": write_ciso(iso), "game_a2.cso": write_ciso(iso, shift=2),
             "game_v2.cso": write_ciso(iso, version=2), "game.zso": write_ciso(iso, b"ZISO", 1),
             "homebrew.pbp": homebrew_pbp(), "npumd.pbp": npumd_pbp(), "savedata.sfo": savedata_sfo()}
    try:  # cross-check the LZ4 compressor against the reference implementation when available
        import lz4.block
        blk = iso[16 * 2048:48 * 2048]
        assert lz4.block.decompress(lz4_compress(blk), uncompressed_size=len(blk)) == blk
        print("lz4 module cross-check ok")
    except ImportError:
        print("lz4 module not installed; skipped cross-check", file=sys.stderr)
    for n, b in files.items():
        with open(os.path.join(OUT, n), "wb") as f:
            f.write(b)
        print(n, len(b))


if __name__ == "__main__":
    main()
