#!/usr/bin/env python3
"""Hostile-file generator: decompression bombs, huge header-declared sizes/counts, cyclic or very deep
structures, for every format family a2t decodes. Used by tools/run_hostile.py (bounded time/memory check
in a subprocess with an address-space limit) and by tests/test_hostile.py.

  tools/gen_hostile.py --out DIR [--only name,name] [--list]

Every case is a function returning (filename, bytes). ``SCALE`` controls bomb sizes (1 = real-world sized
bombs well above the a2t budgets; tests use the same generators, the bombs are small on disk anyway)."""
from __future__ import annotations

import argparse
import bz2
import io
import lzma
import os
import struct
import sys
import tarfile
import zlib

CASES = {}


def case(fn):
    CASES[fn.__name__] = fn
    return fn


# ------------------------------------------------------------------ helpers

def deflate_zeros(n: int, wrapper: str = "raw") -> bytes:
    """Deflate stream that inflates to n zero bytes, built from one 1 MiB full-flush block repeated
    (cheap to generate even for many GiB). wrapper: raw | zlib | gzip."""
    seg_n = 1 << 20
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    first = c.compress(bytes(seg_n)) + c.flush(zlib.Z_FULL_FLUSH)
    seg = c.compress(bytes(seg_n)) + c.flush(zlib.Z_FULL_FLUSH)
    k, r = divmod(n, seg_n)
    body = (first + seg * (k - 1)) if k else b""
    body += c.compress(bytes(r)) + c.flush()
    if wrapper == "raw":
        return body
    if wrapper == "zlib":
        return b"\x78\xda" + body + b"\0\0\0\1"  # adler32 left wrong on purpose (never reached under a budget)
    if wrapper == "gzip":
        return b"\x1f\x8b\x08\x00\0\0\0\0\x02\x03" + body + struct.pack("<II", 0, n & 0xFFFFFFFF)
    raise ValueError(wrapper)


def png_chunk(t: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + t + body + struct.pack(">I", zlib.crc32(t + body) & 0xFFFFFFFF)


def png(w, h, idat, ct=6, extra=b"") -> bytes:
    return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ct, 0, 0, 0)) + extra
            + png_chunk(b"IDAT", idat) + png_chunk(b"IEND", b""))


def zip_store(entries, comment=b"") -> bytes:
    """entries: (name, method, crc, csize, usize, payload). Raw writer so declared sizes can lie."""
    out, cd = bytearray(), bytearray()
    for name, method, crc, cs, us, payload in entries:
        nb = name.encode()
        off = len(out)
        out += struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, 0, method, 0, 0x21, crc, cs, us, len(nb), 0) + nb + payload
        cd += struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, 0, method, 0, 0x21, crc, cs, us, len(nb), 0, 0, 0, 0, 0, off) + nb
    n = len(entries)
    return bytes(out + cd + struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, min(n, 0xFFFF), min(n, 0xFFFF), len(cd), len(out), len(comment)) + comment)


def mp4_box(t: bytes, body: bytes) -> bytes:
    return struct.pack(">I", 8 + len(body)) + t + body


def ebml_id(i: int) -> bytes:
    return i.to_bytes((i.bit_length() + 7) // 8, "big")


def ebml_el(i: int, body: bytes, unknown=False) -> bytes:
    if unknown:
        return ebml_id(i) + b"\x01\xff\xff\xff\xff\xff\xff\xff" + body
    return ebml_id(i) + bytes([0x08]) + len(body).to_bytes(4, "big")[:0] + (0x10000000 | len(body)).to_bytes(4, "big")[0:0] + _vsize(len(body)) + body if False else ebml_id(i) + _vsize(len(body)) + body


def _vsize(n: int) -> bytes:
    return (0x0100000000000000 | n).to_bytes(8, "big")


def riff(form: bytes, body: bytes, tag=b"RIFF") -> bytes:
    return tag + struct.pack("<I", 4 + len(body)) + form + body


def chunk(tag: bytes, body: bytes) -> bytes:
    return tag + struct.pack("<I", len(body)) + body + (b"\0" if len(body) & 1 else b"")


def vlq(n: int) -> bytes:
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def leb(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


# ------------------------------------------------------------------ compressed streams / archives

@case
def gzip_bomb():
    return "bomb.gz", deflate_zeros(2 << 30, "gzip")


@case
def gzip_many_members():
    m = deflate_zeros(0, "gzip")
    return "members.gz", m * 200_000


@case
def bz2_bomb():
    one = bz2.compress(bytes(64 << 20), 9)
    return "bomb.bz2", one * 24  # 24 concatenated streams = 1.5 GiB


@case
def xz_bomb():
    one = lzma.compress(bytes(64 << 20), preset=0)
    return "bomb.xz", one * 24


@case
def zip_bomb_declared():
    body = deflate_zeros(3 << 30)
    return "declared.zip", zip_store([("zeros.bin", 8, 0, len(body), 0xFFFFFFF0, body)])


@case
def zip_overlap_bomb():
    """Fifield-style: thousands of central-directory entries share one local file (each inflates to 200 MiB)."""
    body = deflate_zeros(200 << 20)
    nb = b"a.bin"
    local = struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, 0, 8, 0, 0x21, 0, len(body), 200 << 20, len(nb), 0) + nb + body
    cd = bytearray()
    n = 4000
    for i in range(n):
        name = f"f{i}.bin".encode()
        cd += struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, 0, 8, 0, 0x21, 0, len(body), 200 << 20, len(name), 0, 0, 0, 0, 0, 0) + name
    return "overlap.zip", local + bytes(cd) + struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, n, n, len(cd), len(local), 0)


@case
def zip_nested_42():
    """42.zip-like: 8 entries per level, 5 levels, every leaf inflates to 64 MiB."""
    leaf_body = deflate_zeros(64 << 20)
    level = zip_store([(f"leaf{i}.bin", 8, 0, len(leaf_body), 64 << 20, leaf_body) for i in range(8)])
    for depth in range(4):
        c = zlib.compressobj(9, zlib.DEFLATED, -15)
        z = c.compress(level) + c.flush()
        level = zip_store([(f"l{depth}_{i}.zip", 8, zlib.crc32(level), len(z), len(level), z) for i in range(8)])
    return "nested42.zip", level


@case
def zip_many_entries():
    return "many.zip", zip_store([(f"e{i}", 0, 0, 0, 0, b"") for i in range(60000)])


@case
def tar_huge_size():
    ti = tarfile.TarInfo("big.bin")
    ti.size = 0
    hdr = bytearray(ti.tobuf(format=tarfile.GNU_FORMAT))
    hdr[124:136] = b"77777777777\0"  # 8 GiB declared
    chk = sum(hdr[:148]) + 8 * 32 + sum(hdr[156:512])
    hdr[148:156] = f"{chk:06o}\0 ".encode()
    return "huge.tar", bytes(hdr) + bytes(1024)


@case
def tar_many_members():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as t:
        for i in range(30000):
            t.addfile(tarfile.TarInfo(f"f{i}"), io.BytesIO(b""))
    return "many.tar", buf.getvalue()


# ------------------------------------------------------------------ images

@case
def png_idat_bomb():
    return "idat_bomb.png", png(20000, 20000, deflate_zeros(1600080000 // 2, "zlib"))


@case
def png_huge_dims_tiny_idat():
    return "huge_dims.png", png(0x7FFFFFFF, 0x7FFFFFFF, zlib.compress(b"\0" * 64))


@case
def png_slow_decode():
    """16 Mpixel (the decode limit) palette image: pure-Python pixel loop time."""
    w = h = 4000
    raw = bytes((w + 1) * h)
    plte = png_chunk(b"PLTE", bytes(range(3)) * 1)
    return "slow.png", png(w, h, zlib.compress(raw, 9), ct=3, extra=plte)


@case
def png_ztxt_bomb():
    z = png_chunk(b"zTXt", b"k\0\0" + deflate_zeros(600 << 20, "zlib"))
    return "ztxt.png", png(1, 1, zlib.compress(b"\0\0\0\0\0"), extra=z)


@case
def png_iccp_bomb():
    z = png_chunk(b"iCCP", b"icc\0\0" + deflate_zeros(600 << 20, "zlib"))
    return "iccp.png", png(1, 1, zlib.compress(b"\0\0\0\0\0"), extra=z)


@case
def gif_lzw_bomb():
    """2000x2000 frame (4 Mpixel, at the decode limit) whose LZW data is all-zero-index runs."""
    w = h = 2000
    # LZW stream: min code 2; emit clear + code 0 repeatedly via a real encoder
    idx = bytes(w * h)
    lz = _lzw_encode(idx, 2)
    subs = b"".join(bytes([len(lz[i:i + 255])]) + lz[i:i + 255] for i in range(0, len(lz), 255)) + b"\0"
    hdr = b"GIF89a" + struct.pack("<HHBBB", w, h, 0x80, 0, 0) + bytes(6)
    img = b"\x2c" + struct.pack("<HHHHB", 0, 0, w, h, 0) + b"\x02" + subs
    return "lzw.gif", hdr + img + b"\x3b"


def _lzw_encode(data: bytes, min_code: int) -> bytes:
    clear, end = 1 << min_code, (1 << min_code) + 1
    dic = {bytes([i]): i for i in range(clear)}
    size, nxt = min_code + 1, end + 1
    out, bitbuf, bits = bytearray(), 0, 0

    def emit(code):
        nonlocal bitbuf, bits
        bitbuf |= code << bits
        bits += size
        while bits >= 8:
            out.append(bitbuf & 255)
            bitbuf >>= 8
            bits -= 8
    emit(clear)
    w = b""
    for ch in data:
        wc = w + bytes([ch])
        if wc in dic:
            w = wc
            continue
        emit(dic[w])
        if nxt < 4096:
            dic[wc] = nxt
            nxt += 1
            if nxt - 1 == (1 << size) and size < 12:
                size += 1
        else:
            emit(clear)
            dic = {bytes([i]): i for i in range(clear)}
            size, nxt = min_code + 1, end + 1
        w = bytes([ch])
    if w:
        emit(dic[w])
    emit(end)
    if bits:
        out.append(bitbuf & 255)
    return bytes(out)


@case
def jpeg_huge_dims():
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, 0xFFFF, 0xFFFF, 3) + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    return "huge.jpg", b"\xff\xd8" + sof + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + b"\x00" * 64 + b"\xff\xd9"


@case
def tiff_exif_ifd_loop():
    # Exif IFD0 with an ExifIFD pointer back to IFD0 (cycle) and next-IFD pointing to itself
    t = b"II*\0" + struct.pack("<I", 8) + struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, 8) + struct.pack("<I", 8)
    app1 = b"Exif\0\0" + t
    return "exif_loop.jpg", b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9"


# ------------------------------------------------------------------ video / RIFF

@case
def mp4_deep_nesting():
    b = b""
    for _ in range(20000):
        b = mp4_box(b"moov", b)
    return "deep.mp4", mp4_box(b"ftyp", b"isom\0\0\0\0isom") + b


@case
def mp4_huge_table_counts():
    stsz = mp4_box(b"stsz", struct.pack(">IIII", 0, 0, 0x7FFFFFFF, 0) + bytes(16))
    stco = mp4_box(b"stco", struct.pack(">II", 0, 0x7FFFFFFF) + bytes(16))
    stts = mp4_box(b"stts", struct.pack(">II", 0, 0x7FFFFFFF) + struct.pack(">II", 0xFFFFFFFF, 1))
    stsc = mp4_box(b"stsc", struct.pack(">II", 0, 0x7FFFFFFF) + struct.pack(">III", 1, 0xFFFFFFFF, 1))
    stss = mp4_box(b"stss", struct.pack(">II", 0, 0x7FFFFFFF))
    ctts = mp4_box(b"ctts", struct.pack(">II", 0, 0x7FFFFFFF))
    stsd = mp4_box(b"stsd", struct.pack(">II", 0, 0x7FFFFFFF))
    stbl = mp4_box(b"stbl", stsd + stts + stsc + stsz + stco + stss + ctts)
    hdlr = mp4_box(b"hdlr", bytes(8) + b"vide" + bytes(13))
    mdhd = mp4_box(b"mdhd", bytes(4) + struct.pack(">IIII", 0, 0, 1000, 0xFFFFFFFF) + bytes(4))
    minf = mp4_box(b"minf", stbl)
    mdia = mp4_box(b"mdia", mdhd + hdlr + minf)
    tkhd = mp4_box(b"tkhd", bytes(84))
    elst = mp4_box(b"edts", mp4_box(b"elst", struct.pack(">II", 0, 0x7FFFFFFF)))
    trak = mp4_box(b"trak", tkhd + elst + mdia)
    mvhd = mp4_box(b"mvhd", bytes(100))
    return "tables.mp4", mp4_box(b"ftyp", b"isom\0\0\0\0isom") + mp4_box(b"moov", mvhd + trak)


@case
def mkv_deep_nesting():
    b = b""
    for _ in range(5000):
        b = ebml_el(0x1F43B675, b)  # Cluster inside Cluster...
    head = ebml_el(0x1A45DFA3, ebml_el(0x4282, b"matroska"))
    return "deep.mkv", head + ebml_el(0x18538067, b)


@case
def mkv_unknown_size_nesting():
    b = b"\xec\x81\x00"  # Void
    head = ebml_el(0x1A45DFA3, ebml_el(0x4282, b"webm"))
    return "unknown.webm", head + (ebml_id(0x18538067) + b"\x01\xff\xff\xff\xff\xff\xff\xff") * 3000 + b


@case
def avi_deep_lists():
    b = chunk(b"JUNK", b"x")
    for _ in range(20000):
        b = b"LIST" + struct.pack("<I", 4 + len(b)) + b"movi" + b
    return "deep.avi", riff(b"AVI ", b)


@case
def avi_huge_idx1():
    idx = chunk(b"idx1", struct.pack("<4sIII", b"00dc", 0x10, 0xFFFFFFF0, 0xFFFFFFF0) * 50000)
    hdrl = b"LIST" + struct.pack("<I", 4 + 64) + b"hdrl" + chunk(b"avih", struct.pack("<14I", 0, 0, 0, 0, 0x7FFFFFFF, 0, 0x7FFFFFFF, 0, 0xFFFF, 0xFFFF, 0, 0, 0, 0))
    return "idx1.avi", riff(b"AVI ", hdrl + b"LIST" + struct.pack("<I", 4) + b"movi" + idx)


@case
def wav_huge_data_chunk():
    fmt = chunk(b"fmt ", struct.pack("<HHIIHH", 1, 65535, 4294967295, 4294967295, 65535, 16))
    body = b"WAVE" + fmt + b"data" + struct.pack("<I", 0xFFFFFFF0) + bytes(4096)
    return "huge.wav", b"RIFF" + struct.pack("<I", 0xFFFFFFF0) + body


@case
def flv_tag_flood():
    hdr = b"FLV\x01\x05" + struct.pack(">I", 9) + struct.pack(">I", 0)
    tag = b"\x08" + (1).to_bytes(3, "big") + bytes(4) + bytes(3) + b"\xaf" + struct.pack(">I", 12)
    return "flood.flv", hdr + tag * 150_000


@case
def flv_amf_deep():
    amf = b"\x02\x00\x0aonMetaData" + b"\x0a\x00\x00\x00\x01" * 50000 + b"\x05"
    hdr = b"FLV\x01\x05" + struct.pack(">I", 9) + struct.pack(">I", 0)
    tag = b"\x12" + len(amf).to_bytes(3, "big") + bytes(4) + bytes(3) + amf + struct.pack(">I", len(amf) + 11)
    return "amf.flv", hdr + tag


# ------------------------------------------------------------------ music: MIDI / FLP

@case
def midi_huge_lengths():
    hdr = b"MThd" + struct.pack(">IHHH", 6, 1, 65535, 480)
    trk = b"MTrk" + struct.pack(">I", 0xFFFFFFFF) + b"\x00\xf0" + vlq(0x0FFFFFFF) + b"\x01\x02" + b"\x00\xff\x01" + vlq(0x0FFFFFFF) + b"abc"
    return "lengths.mid", hdr + trk


@case
def midi_event_flood():
    """Valid file: 2 M running-status note events (6 MB). Must stay bounded but complete."""
    ev = b"\x00\x90\x3c\x40" + b"\x00\x3c\x00" * 1_000_000 + b"\x00\xff\x2f\x00"
    return "flood.mid", b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + b"MTrk" + struct.pack(">I", len(ev)) + ev


@case
def midi_many_tracks():
    hdr = b"MThd" + struct.pack(">IHHH", 6, 1, 65535, 480)
    trk = b"MTrk" + struct.pack(">I", 4) + b"\x00\xff\x2f\x00"
    return "tracks.mid", hdr + trk * 65535


@case
def flp_huge_lengths():
    hdr = b"FLhd" + struct.pack("<IhHH", 6, 0, 65535, 96)
    ev = bytes([199]) + leb(0x7FFFFFFF) + b"20.8.4" + bytes([208 + 16]) + leb(1 << 62) + b"x" * 8 + bytes([192]) + b"\xff" * 12
    return "lengths.flp", hdr + b"FLdt" + struct.pack("<I", 0xFFFFFFFF) + ev


@case
def flp_event_flood():
    hdr = b"FLhd" + struct.pack("<IhHH", 6, 0, 1, 96)
    ev = bytes([199]) + leb(7) + b"20.8.4\0" + (bytes([64]) + b"\x00\x00") * 1_000_000
    return "flood.flp", hdr + b"FLdt" + struct.pack("<I", len(ev)) + ev


# ------------------------------------------------------------------ disc images

def _iso_dirrec(lba, size, flags, name=b"\0"):
    n = len(name)
    ln = 33 + n + (1 - n % 2)
    return bytes([ln, 0]) + struct.pack("<I", lba) + struct.pack(">I", lba) + struct.pack("<I", size) + struct.pack(">I", size) + bytes(7) + bytes([flags, 0, 0]) + struct.pack("<H", 1) + struct.pack(">H", 1) + bytes([n]) + name + (b"\0" if n % 2 == 0 else b"")


def _iso(root_lba, sectors):
    img = bytearray(2048 * max(20, max(sectors) + 1))
    pvd = bytearray(2048)
    pvd[0:6] = b"\x01CD001"
    pvd[6] = 1
    pvd[80:88] = struct.pack("<I", len(img) // 2048) + struct.pack(">I", len(img) // 2048)
    pvd[120:124] = struct.pack("<H", 1) + struct.pack(">H", 1)
    pvd[128:132] = struct.pack("<H", 2048) + struct.pack(">H", 2048)
    pvd[156:190] = _iso_dirrec(root_lba, 2048, 2)
    img[16 * 2048:17 * 2048] = pvd
    img[17 * 2048:17 * 2048 + 7] = b"\xffCD001\x01"
    for lba, data in sectors.items():
        img[lba * 2048:lba * 2048 + len(data)] = data
    return bytes(img)


@case
def iso_directory_loop():
    root = _iso_dirrec(18, 2048, 2) + _iso_dirrec(18, 2048, 2, b"\1") + _iso_dirrec(18, 2048, 2, b"LOOP") + _iso_dirrec(19, 2048, 2, b"SUB")
    sub = _iso_dirrec(19, 2048, 2) + _iso_dirrec(18, 2048, 2, b"\1") + _iso_dirrec(18, 2048, 2, b"BACK")
    return "loop.iso", _iso(18, {18: root, 19: sub})


@case
def iso_deep_chain():
    secs = {}
    n = 3000
    for i in range(n):
        lba = 18 + i
        rec = _iso_dirrec(lba, 2048, 2) + _iso_dirrec(lba - 1 if i else 18, 2048, 2, b"\1")
        if i + 1 < n:
            rec += _iso_dirrec(lba + 1, 2048, 2, b"D")
        secs[lba] = rec
    return "deep.iso", _iso(18, secs)


@case
def iso_huge_file_extent():
    root = _iso_dirrec(18, 2048, 2) + _iso_dirrec(18, 2048, 2, b"\1") + _iso_dirrec(19, 0xFFFFFFFF, 0, b"BIG.BIN;1")
    return "bigfile.iso", _iso(18, {18: root})


# ------------------------------------------------------------------ Flash: SWF / FLA (CFB)

def _swf(body: bytes, version=10, comp=b"F", flen=None):
    hdr_rest = bytes([0x08, 0x00]) + struct.pack("<HH", 0x1800, 1)  # RECT nbits=1 (tiny), rate, count
    payload = hdr_rest + body
    flen = 8 + len(payload) if flen is None else flen
    if comp == b"C":
        return b"CWS" + bytes([version]) + struct.pack("<I", flen) + zlib.compress(payload)
    return b"FWS" + bytes([version]) + struct.pack("<I", flen) + payload


def _tag(code, body):
    if len(body) < 63:
        return struct.pack("<H", (code << 6) | len(body)) + body
    return struct.pack("<HI", (code << 6) | 63, len(body)) + body


@case
def swf_zlib_bomb():
    z = zlib.compressobj(9)
    hdr_rest = bytes([0x08, 0x00]) + struct.pack("<HH", 0x1800, 1)
    stream = z.compress(hdr_rest) + z.flush(zlib.Z_FULL_FLUSH)
    stream += deflate_zeros(2 << 30)[:-8] if False else b""
    body = b"CWS\x0a" + struct.pack("<I", 0xFFFFFFFF) + b"\x78\xda" + deflate_zeros(2 << 30)
    return "bomb.swf", body


@case
def swf_nested_sprites():
    inner = _tag(0, b"")
    for i in range(3000):
        inner = _tag(39, struct.pack("<HH", i + 1, 1) + inner + _tag(0, b""))
    return "sprites.swf", _swf(inner + _tag(0, b""))


@case
def swf_lossless_bomb():
    z = deflate_zeros(800 << 20, "zlib")
    body = struct.pack("<HBHH", 1, 5, 0xFFFF, 0xFFFF) + z
    return "lossless.swf", _swf(_tag(36, body) + _tag(0, b""))


@case
def swf_avm1_huge_counts():
    # DoAction: ConstantPool with count 65535 and tiny body, DefineFunction with huge code size
    acts = b"\x88" + struct.pack("<HH", 2, 0xFFFF) + b"\x9b" + struct.pack("<H", 8) + b"f\0" + struct.pack("<H", 0xFFFF) + struct.pack("<H", 0xFFFF) + b"\x00"
    return "avm1.swf", _swf(_tag(12, acts) + _tag(0, b""))


def _cfb(fat_loop=False, dir_loop=False, deep=0):
    """Minimal CFB v3 (512-byte sectors). fat_loop: directory chain points to itself; dir_loop: sibling cycle."""
    ss = 512
    header = bytearray(512)
    header[0:8] = bytes.fromhex("d0cf11e0a1b11ae1")
    struct.pack_into("<HHHH", header, 24, 0x3E, 3, 0xFFFE, 9)
    struct.pack_into("<H", header, 32, 6)
    struct.pack_into("<I", header, 44, 1)  # FAT sectors
    struct.pack_into("<I", header, 48, 1)  # first dir sector
    struct.pack_into("<I", header, 56, 4096)
    struct.pack_into("<I", header, 60, 0xFFFFFFFE)  # no minifat
    struct.pack_into("<I", header, 68, 0xFFFFFFFE)
    header[76:76 + 436] = b"\xff" * 436
    struct.pack_into("<I", header, 76, 0)  # DIFAT[0] = sector 0 (FAT)
    fat = [0xFFFFFFFD, 0xFFFFFFFE if not fat_loop else 1] + [0xFFFFFFFF] * 126
    fat = bytearray(struct.pack("<128I", *fat))
    d = bytearray(512)

    def dirent(i, name, typ, left=0xFFFFFFFF, right=0xFFFFFFFF, child=0xFFFFFFFF):
        n = (name + "\0").encode("utf-16-le")
        e = bytearray(128)
        e[0:len(n)] = n
        struct.pack_into("<HBB", e, 64, len(n), typ, 1)
        struct.pack_into("<III", e, 68, left, right, child)
        struct.pack_into("<I", e, 116, 0xFFFFFFFE)
        d[i * 128:(i + 1) * 128] = e
    dirent(0, "Root Entry", 5, child=1)
    if dir_loop:
        dirent(1, "A", 2, left=2, right=2)
        dirent(2, "B", 2, left=1, right=1)
        dirent(3, "C", 1, child=3)
    else:
        dirent(1, "A", 2)
    return bytes(header + fat + d)


@case
def fla_cfb_fat_loop():
    return "fatloop.fla", _cfb(fat_loop=True)


@case
def fla_cfb_dir_loop():
    return "dirloop.fla", _cfb(dir_loop=True)


@case
def fla_xfl_zip_bomb():
    dom = b'<DOMDocument width="1" height="1"><timelines/></DOMDocument>'
    body = deflate_zeros(400 << 20)
    return "bomb.fla", zip_store([("DOMDocument.xml", 0, zlib.crc32(dom), len(dom), len(dom), dom),
                                  ("bin/M 1.dat", 8, 0, len(body), 400 << 20, body)])


# ------------------------------------------------------------------ q0idmation

@case
def q1s_packed_bomb():
    body = deflate_zeros(1 << 30)
    return "bomb.q1s", b"Q1S\0" + struct.pack("<HHI", 900, 7, 0xFFFFFFFF) + body


@case
def q0s_packed_bomb():
    body = deflate_zeros(1 << 30)
    return "bomb.q0s", b"Q0S\0" + struct.pack("<HHI", 42, 42, 0xFFFFFFFF) + body


def _q0v(width, height, frames_png, audio=b"", codec=0, rate=0, chans=0, spc=0):
    flags = 1 | (2 if audio else 0)
    payload = b"".join(frames_png)
    ao = 80 + len(payload)
    io_ = ao + len(audio)
    idx = bytearray()
    off = 80
    for i, p in enumerate(frames_png):
        idx += struct.pack("<QQII", i * 10_000_000 // 24, off, len(p), 0)
        off += len(p)
    hdr = struct.pack("<4sHHIIIII", b"Q0V\0", 2, flags, width, height, 24, len(frames_png), len(frames_png))
    hdr += struct.pack("<IHHIQQQII", rate, chans, 16, codec, spc, ao, io_, len(frames_png), 80) + bytes(8)
    assert len(hdr) == 80
    return hdr + payload + audio + bytes(idx)


@case
def q0v_frame_bigger_than_budget():
    """Header says 64x64, but the frame PNG declares 13000x13000 (169 Mpixel, under Pillow's bomb error)."""
    w = h = 13000
    z = deflate_zeros((w * 4 + 1) * h, "zlib")
    return "bigframe.q0v", _q0v(64, 64, [png(w, h, z)])


@case
def q0v_audio_block_bomb():
    blk_raw = deflate_zeros(300 << 20, "zlib")
    blocks = struct.pack("<II", 4096 * 4, len(blk_raw)) + blk_raw
    return "audiobomb.q0v", _q0v(1, 1, [png(1, 1, zlib.compress(b"\0" * 5))], audio=blocks, codec=1, rate=44100, chans=2, spc=4096)


@case
def q0v_huge_index():
    hdr = struct.pack("<4sHHIIIII", b"Q0V\0", 2, 1, 1, 1, 24, 0xFFFFFFFF, 0xFFFFFFFF)
    hdr += struct.pack("<IHHIQQQII", 0, 0, 16, 0, 0, 80, 80, 0xFFFFFFFF, 80) + bytes(8)
    return "index.q0v", hdr + bytes(24 * 1000)


# ------------------------------------------------------------------ structured / misc

@case
def json_deep_nesting():
    return "deep.json", b"[" * 200_000 + b"]" * 200_000


@case
def xml_billion_laughs():
    ents = "".join(f'<!ENTITY l{i} "' + f"&l{i-1};" * 10 + '">' for i in range(1, 10))
    return "laughs.xml", f'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY l0 "ha">{ents}]><r>&l9;</r>'.encode()


@case
def xml_deep_nesting():
    return "deep.xml", b"<a>" * 100_000 + b"</a>" * 100_000


@case
def bplist_cycle():
    # bplist00: object 0 = array [obj0] (self reference)
    objs = b"\xa1\x00"
    off = 8
    table = bytes([off])
    trailer = bytes(6) + bytes([1, 1]) + struct.pack(">QQQ", 1, 0, 8 + len(objs))
    return "cycle.plist", b"bplist00" + objs + table + trailer


@case
def bplist_huge_count():
    objs = b"\xaf\x13" + struct.pack(">I", 0x7FFFFFFF)[0:0] + b"\x12\x7f\xff\xff\xff"  # array, count int32 0x7FFFFFFF
    objs = b"\xaf\x12\x7f\xff\xff\xff"
    trailer = bytes(6) + bytes([1, 1]) + struct.pack(">QQQ", 1, 0, 8 + len(objs))
    return "count.plist", b"bplist00" + objs + bytes([8]) + trailer


def _bplist(objs: list) -> bytes:
    """objs: encoded objects (refs 2 bytes); offsets 4 bytes."""
    body, offs = bytearray(b"bplist00"), []
    for o in objs:
        offs.append(len(body))
        body += o
    table_off = len(body)
    for o in offs:
        body += struct.pack(">I", o)
    return bytes(body) + bytes(6) + bytes([4, 2]) + struct.pack(">QQQ", len(objs), 0, table_off)


@case
def bplist_deep():
    n = 3000
    objs = [b"\xa1" + struct.pack(">H", i + 1) for i in range(n)] + [b"\x10\x01"]
    return "deep.plist", _bplist(objs)


@case
def bplist_dag_bomb():
    """Each array holds the next object twice: 2^40 expanded leaves from 41 objects."""
    n = 40
    objs = [b"\xa2" + struct.pack(">HH", i + 1, i + 1) for i in range(n)] + [b"\x10\x01"]
    return "dag.plist", _bplist(objs)


@case
def xml_plist_deep():
    return "deepxml.plist", b'<?xml version="1.0"?><plist version="1.0">' + b"<array>" * 5000 + b"</array>" * 5000 + b"</plist>"


@case
def yaml_alias_bomb():
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    for i in range(1, 12):
        lines.append(f"a{i}: &a{i} [" + ", ".join([f"*a{i-1}"] * 10) + "]")
    return "aliases.yaml", ("\n".join(lines) + "\n").encode()


@case
def toml_deep_arrays():
    return "deep.toml", b"a = " + b"[" * 5000 + b"]" * 5000 + b"\n"


@case
def asn1_deep_nesting():
    """mobileprovision-like CMS blob: 5000 nested SEQUENCEs (indefinite length)."""
    return "deep.mobileprovision", b"\x30\x80" * 5000 + b"\x00\x00" * 5000


@case
def sqlite_overflow_cycle():
    page = 512
    hdr = bytearray(100)
    hdr[0:16] = b"SQLite format 3\0"
    struct.pack_into(">HBBBBBB", hdr, 16, page, 1, 1, 0, 64, 32, 32)
    struct.pack_into(">II", hdr, 24, 1, 2)
    struct.pack_into(">I", hdr, 44, 4)
    struct.pack_into(">I", hdr, 56, 1)
    p1 = bytearray(page)
    p1[0:100] = hdr
    # page 1: leaf table with one sqlite_master row whose payload overflows into page 2, page 2 -> page 2
    p1[100] = 0x0D
    struct.pack_into(">HHHB", p1, 101, 0, 1, 300, 0)
    struct.pack_into(">H", p1, 108, 300)
    cell = bytearray()
    cell += bytes([0x83, 0x60])  # payload length 480 (varint) > local max
    cell += bytes([1])  # rowid
    cell += bytes(200)
    p1[300:300 + len(cell)] = cell
    # overflow pointer after the local part (computed by the reader); fill tail with 0x00000002
    for q in range(300 + len(cell), page - 4, 4):
        struct.pack_into(">I", p1, q, 2)
    p2 = bytearray(page)
    struct.pack_into(">I", p2, 0, 2)
    return "overflow.sqlite", bytes(p1 + p2)


@case
def sqlite_btree_cycle():
    page = 512
    hdr = bytearray(100)
    hdr[0:16] = b"SQLite format 3\0"
    struct.pack_into(">HBBBBBB", hdr, 16, page, 1, 1, 0, 64, 32, 32)
    struct.pack_into(">II", hdr, 24, 1, 2)
    struct.pack_into(">I", hdr, 44, 4)
    struct.pack_into(">I", hdr, 56, 1)
    p1 = bytearray(page)
    p1[0:100] = hdr
    # page 1: interior table b-tree whose right-most pointer is page 1 itself, one cell -> page 2
    p1[100] = 0x05
    struct.pack_into(">HHHB", p1, 101, 0, 1, 500, 0)
    struct.pack_into(">I", p1, 108, 1)
    struct.pack_into(">H", p1, 112, 500)
    struct.pack_into(">I", p1, 500, 2)
    p1[504] = 1
    p2 = bytearray(page)
    p2[0] = 0x05
    struct.pack_into(">HHHB", p2, 1, 0, 1, 500, 0)
    struct.pack_into(">I", p2, 8, 1)
    struct.pack_into(">H", p2, 12, 500)
    struct.pack_into(">I", p2, 500, 2)
    p2[504] = 1
    return "cycle.sqlite", bytes(p1 + p2)


@case
def pe_resource_loop():
    from importlib import util
    # minimal PE32 with one .rsrc section whose root directory has a subdirectory entry pointing to itself
    dos = bytearray(64)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 60, 64)
    coff = struct.pack("<HHIIIHH", 0x14C, 1, 0, 0, 0, 224, 0x0102)
    opt = bytearray(224)
    struct.pack_into("<H", opt, 0, 0x10B)
    struct.pack_into("<I", opt, 92, 16)
    struct.pack_into("<II", opt, 96 + 2 * 8, 0x1000, 0x200)  # resource directory
    struct.pack_into("<I", opt, 32, 0x1000)  # section alignment
    struct.pack_into("<I", opt, 36, 0x200)
    sec = struct.pack("<8sIIIIIIHHI", b".rsrc", 0x200, 0x1000, 0x200, 0x200, 0, 0, 0, 0, 0x40000040)
    hdr = bytes(dos) + b"PE\0\0" + coff + bytes(opt) + sec
    hdr += bytes(0x200 - len(hdr))
    rs = bytearray(0x200)
    struct.pack_into("<IIHHHH", rs, 0, 0, 0, 0, 0, 0, 1)
    struct.pack_into("<II", rs, 16, 3, 0x80000000)  # id 3, subdir at offset 0 (itself)
    return "rsrcloop.exe", hdr + bytes(rs)


@case
def cso_huge_header():
    hdr = b"CISO" + struct.pack("<IQIBB2s", 0x18, 1 << 40, 2048, 1, 0, b"\0\0")
    return "huge.cso", hdr + struct.pack("<I", 0x80000000 | 0x18) * 16


def generate(only=None):
    for name, fn in CASES.items():
        if only and name not in only:
            continue
        fname, data = fn()
        yield name, fname, data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="out-hostile")
    ap.add_argument("--only", default="")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    if a.list:
        print("\n".join(CASES))
        return 0
    only = {x for x in a.only.split(",") if x} or None
    os.makedirs(a.out, exist_ok=True)
    for name, fname, data in generate(only):
        p = os.path.join(a.out, f"{name}__{fname}")
        with open(p, "wb") as f:
            f.write(data)
        print(f"{len(data):>11} {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
