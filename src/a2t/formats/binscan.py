"""Analysis toolkit for unknown binaries (.bin/.dat and anything unrecognised).

* ``carve(data)``: binwalk-style scan for embedded known signatures at any offset. Every hit is
  validated by parsing its header and, where the format allows, its exact length is determined
  (ZIP via EOCD, PNG chunk walk, JPEG segment walk to EOI, gzip/zlib/bzip2/xz by decompressing,
  zstd frame/block walk, 7z start header, ELF/PE headers, RIFF size, Ogg page walk, ID3+MPEG frame
  walk, SQLite page count, CSO index, ISO 9660 volume size, SWF header length, SquashFS bytes_used, cpio walk to
  TRAILER!!!, CAB cbCabinet, lzma-alone by decompressing, LZ4 frame block walk, LZ4 legacy block walk + first block decoded, FDT totalsize, lzop header
  checksum + block walk, CHM (ITSF) file size from header section 0 + ITSP directory check, ICO/CUR directory with
  every entry's PNG / DIB header checked (end of the last image), ...). Formats whose
  end cannot be computed run to the next accepted hit / end of file (``length_source: "to-next"``).
  Budgets: candidates per signature, accepted hits, decompressed bytes per probe. Scans are
  ``bytes.find`` loops (linear, C speed).
* ``entropy_map``: per-block entropy + class (zero / fill / text / low / structured /
  compressed-or-encrypted), merged runs.
* ``histogram``, ``structure_hints`` (record-size autocorrelation, endianness, pointer-like
  values, monotonic offset tables), ``strings`` (ASCII, UTF-16LE, UTF-16BE), raw media hints.
"""
from __future__ import annotations

import bz2
import lzma
import math
import re
import struct
import zlib
from collections import Counter

MAX_CANDIDATES_PER_SIG = 4000
MAX_HITS = 256
MAX_PROBE_OUT = 64 << 20   # decompressed bytes allowed per length probe
MAX_PROBE_TOTAL = 256 << 20
MIN_ZLIB_OUT = 32           # tiny zlib streams in random data are noise


class _Probe:
    """Per-scan state: decompression spending + cached occurrence lists for terminator searches
    (EOCD, JPEG EOI, %%EOF), so many candidates never re-scan the file (no quadratic behaviour)."""

    def __init__(self, data: bytes = b""):
        self.spent = 0
        self.data = data
        self._occ: dict = {}

    def find(self, pat: bytes, start: int) -> int:
        import bisect
        occ = self._occ.get(pat)
        if occ is None:
            occ, pos = [], 0
            while len(occ) < 1_000_000:
                i = self.data.find(pat, pos)
                if i < 0:
                    break
                occ.append(i)
                pos = i + 1
            self._occ[pat] = occ
        k = bisect.bisect_left(occ, start)
        return occ[k] if k < len(occ) else -1


def _decomp_len(dec, data, off, probe, chunk=1 << 20):
    """Feed ``data[off:]`` to a decompressor; return (consumed, out_len, eof)."""
    pos, out_len = off, 0
    n = len(data)
    while pos < n:
        piece = data[pos:pos + chunk]
        try:
            out = dec.decompress(piece)
        except (zlib.error, OSError, EOFError, lzma.LZMAError, ValueError):
            return None
        out_len += len(out)
        probe.spent += len(out)
        if getattr(dec, "eof", False):
            used = len(piece) - len(dec.unused_data)
            return pos + used - off, out_len, True
        pos += len(piece)
        if out_len > MAX_PROBE_OUT or probe.spent > MAX_PROBE_TOTAL:
            return None
    return n - off, out_len, False


# ---------------------------------------------------------------------------- validators
# each returns None (reject) or dict(length=int|None, info=dict)

def _v_zip(d, o, p):
    if len(d) < o + 30:
        return None
    ver, flags, method = struct.unpack_from("<HHH", d, o + 4)
    nlen, xlen = struct.unpack_from("<HH", d, o + 26)
    if ver > 100 or method not in (0, 1, 6, 8, 9, 12, 14, 93, 95, 98, 99) or nlen == 0 or nlen > 1024:
        return None
    name = d[o + 30:o + 30 + nlen]
    if len(name) < nlen or any(c < 32 for c in name):
        return None
    e = p.find(b"PK\x05\x06", o + 30)
    if e < 0 or e + 22 > len(d):
        return {"length": None, "info": {"first_member": name.decode("latin-1"), "eocd": None}}
    clen = struct.unpack_from("<H", d, e + 20)[0]
    entries = struct.unpack_from("<H", d, e + 10)[0]
    return {"length": e + 22 + clen - o, "info": {"first_member": name.decode("latin-1"), "entries": entries}}


def _v_png(d, o, p):
    pos = o + 8
    first = True
    while pos + 12 <= len(d):
        ln, = struct.unpack_from(">I", d, pos)
        typ = d[pos + 4:pos + 8]
        if ln > 0x7FFFFFFF or not typ.isalpha() or pos + 12 + ln > len(d):
            return None if first else {"length": None, "info": {"truncated_at": pos - o}}
        if first:
            if typ != b"IHDR" or zlib.crc32(d[pos + 4:pos + 8 + ln]) != struct.unpack_from(">I", d, pos + 8 + ln)[0]:
                return None
            w, h = struct.unpack_from(">II", d, pos + 8)
            info = {"width": w, "height": h}
            first = False
        pos += 12 + ln
        if typ == b"IEND":
            return {"length": pos - o, "info": info}
    return None if first else {"length": None, "info": info}


def _v_jpeg(d, o, p):
    pos = o + 2
    info = {}
    n = len(d)
    while pos + 4 <= n:
        if d[pos] != 0xFF:
            return None
        m = d[pos + 1]
        if m == 0xFF:
            pos += 1
            continue
        if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
            pos += 2
            continue
        ln, = struct.unpack_from(">H", d, pos + 2)
        if ln < 2:
            return None
        if m in (0xC0, 0xC1, 0xC2) and pos + 9 <= n:
            info["height"], info["width"] = struct.unpack_from(">HH", d, pos + 5)
        if m == 0xDA:
            e = p.find(b"\xff\xd9", pos + 2 + ln)
            if not info:
                return None
            return {"length": (e + 2 - o) if e >= 0 else None, "info": info}
        pos += 2 + ln
    return None


def _v_gif(d, o, p):
    if len(d) < o + 13:
        return None
    w, h, flags = struct.unpack_from("<HHB", d, o + 6)
    if not w or not h:
        return None
    pos = o + 13
    if flags & 0x80:
        pos += 3 << ((flags & 7) + 1)
    n = len(d)
    frames = 0
    while pos < n:
        b = d[pos]
        if b == 0x3B:
            return {"length": pos + 1 - o, "info": {"width": w, "height": h, "frames": frames}}
        if b == 0x21:
            pos += 2
        elif b == 0x2C:
            if pos + 10 > n:
                return None
            f2 = d[pos + 9]
            pos += 10
            if f2 & 0x80:
                pos += 3 << ((f2 & 7) + 1)
            pos += 1  # LZW min code size
            frames += 1
        else:
            return None
        while pos < n:  # sub-blocks
            s = d[pos]
            pos += 1 + s
            if s == 0:
                break
    return None


def _v_gzip(d, o, p):
    if len(d) < o + 18 or d[o + 2] != 8 or d[o + 3] & 0xE0:
        return None
    r = _decomp_len(zlib.decompressobj(31), d, o, p)
    if not r or not r[2]:
        return None
    return {"length": r[0], "info": {"decompressed_size": r[1]}}


def _v_zlib(d, o, p):
    cmf, flg = d[o], d[o + 1] if o + 1 < len(d) else 0
    if (cmf * 256 + flg) % 31 or flg & 0x20:
        return None
    r = _decomp_len(zlib.decompressobj(15), d, o, p)
    if not r or not r[2] or r[1] < MIN_ZLIB_OUT:
        return None
    return {"length": r[0], "info": {"decompressed_size": r[1]}}


def _v_bz2(d, o, p):
    if d[o + 4:o + 10] != b"1AY&SY" or not (0x31 <= d[o + 3] <= 0x39):
        return None
    r = _decomp_len(bz2.BZ2Decompressor(), d, o, p)
    if not r or not r[2]:
        return None
    return {"length": r[0], "info": {"decompressed_size": r[1]}}


def _v_xz(d, o, p):
    r = _decomp_len(lzma.LZMADecompressor(lzma.FORMAT_XZ), d, o, p)
    if not r or not r[2]:
        return None
    return {"length": r[0], "info": {"decompressed_size": r[1]}}


def _v_zstd(d, o, p):
    n = len(d)
    pos = o + 4
    if pos >= n:
        return None
    fhd = d[pos]
    if fhd & 0x08:  # reserved bit
        return None
    fcs_flag, single, dict_flag = fhd >> 6, (fhd >> 5) & 1, fhd & 3
    pos += 1 + (0 if single else 1) + (0, 1, 2, 4)[dict_flag]
    pos += (1 if single else 0, 2, 4, 8)[fcs_flag]
    blocks = 0
    while pos + 3 <= n:
        bh = d[pos] | d[pos + 1] << 8 | d[pos + 2] << 16
        last, btype, bsize = bh & 1, (bh >> 1) & 3, bh >> 3
        if btype == 3 or bsize > (128 << 10):
            return None
        pos += 3 + (1 if btype == 1 else bsize)
        blocks += 1
        if last:
            if fhd & 4:
                pos += 4
            return {"length": pos - o, "info": {"blocks": blocks}} if pos <= n else None
    return None


def _v_7z(d, o, p):
    if len(d) < o + 32:
        return None
    crc, = struct.unpack_from("<I", d, o + 8)
    if zlib.crc32(d[o + 12:o + 32]) != crc:
        return None
    nho, nhs = struct.unpack_from("<QQ", d, o + 12)
    return {"length": 32 + nho + nhs, "info": {"version": f"{d[o + 6]}.{d[o + 7]}"}}


def _v_elf(d, o, p):
    if len(d) < o + 52 or d[o + 4] not in (1, 2) or d[o + 5] not in (1, 2) or d[o + 6] != 1:
        return None
    e = "<" if d[o + 5] == 1 else ">"
    is64 = d[o + 4] == 2
    try:
        if is64:
            etype, mach = struct.unpack_from(e + "HH", d, o + 16)
            phoff, shoff = struct.unpack_from(e + "QQ", d, o + 32)
            phentsz, phnum, shentsz, shnum = struct.unpack_from(e + "HHHH", d, o + 54)
        else:
            etype, mach = struct.unpack_from(e + "HH", d, o + 16)
            phoff, shoff = struct.unpack_from(e + "II", d, o + 28)
            phentsz, phnum, shentsz, shnum = struct.unpack_from(e + "HHHH", d, o + 42)
    except struct.error:
        return None
    if etype > 4 or etype == 0:
        return None
    end = max(phoff + phentsz * phnum, shoff + shentsz * shnum)
    try:
        for i in range(min(shnum, 4096)):
            b = o + shoff + i * shentsz
            if is64:
                typ, = struct.unpack_from(e + "I", d, b + 4)
                off, size = struct.unpack_from(e + "QQ", d, b + 24)
            else:
                typ, = struct.unpack_from(e + "I", d, b + 4)
                off, size = struct.unpack_from(e + "II", d, b + 16)
            if typ != 8:
                end = max(end, off + size)
        for i in range(min(phnum, 4096)):
            b = o + phoff + i * phentsz
            if is64:
                off, = struct.unpack_from(e + "Q", d, b + 8)
                size, = struct.unpack_from(e + "Q", d, b + 32)
            else:
                off, size = struct.unpack_from(e + "II", d, b + 4)[0], struct.unpack_from(e + "I", d, b + 16)[0]
            end = max(end, off + size)
    except struct.error:
        pass
    if end <= 52 or o + end > len(d) + 0x1000000:
        return None
    return {"length": end, "info": {"class": 64 if is64 else 32, "endian": "little" if e == "<" else "big",
                                    "type": etype, "machine": mach}}


def _v_mz(d, o, p):
    if len(d) < o + 0x40:
        return None
    lfa, = struct.unpack_from("<I", d, o + 0x3C)
    if lfa < 0x40 or lfa > 0x10000 or d[o + lfa:o + lfa + 4] != b"PE\0\0":
        return None
    b = o + lfa + 4
    try:
        mach, nsec = struct.unpack_from("<HH", d, b)
        optsz, = struct.unpack_from("<H", d, b + 16)
        st = b + 20 + optsz
        end = st + 40 * nsec - o
        for i in range(min(nsec, 96)):
            rsz, rptr = struct.unpack_from("<II", d, st + 40 * i + 16)
            end = max(end, rptr + rsz)
    except struct.error:
        return None
    return {"length": end, "info": {"machine": hex(mach), "sections": nsec}}


def _v_riff(d, o, p):
    if len(d) < o + 12:
        return None
    sz, = struct.unpack_from("<I", d, o + 4)
    form = d[o + 8:o + 12]
    if sz < 4 or not all(48 <= c < 123 or c == 32 for c in form):
        return None
    return {"length": 8 + sz + (sz & 1 and 0), "info": {"form": form.decode("latin-1")}}


def _v_ogg(d, o, p):
    pos, pages, n = o, 0, len(d)
    while pos + 27 <= n and d[pos:pos + 4] == b"OggS" and d[pos + 4] == 0:
        ns = d[pos + 26]
        if pos + 27 + ns > n:
            break
        body = sum(d[pos + 27:pos + 27 + ns])
        pos += 27 + ns + body
        pages += 1
    if not pages or pos > n:
        return None if not pages else {"length": None, "info": {"pages": pages}}
    return {"length": pos - o, "info": {"pages": pages}}


def _v_flac(d, o, p):
    if len(d) < o + 42 or (d[o + 4] & 0x7F) != 0 or d[o + 5:o + 8] != b"\0\0\x22":
        return None
    sr = (d[o + 18] << 12 | d[o + 19] << 4 | d[o + 20] >> 4)
    return {"length": None, "info": {"sample_rate": sr}} if 0 < sr <= 655350 else None


_MP3_BR = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320]
_MP3_SR = [44100, 48000, 32000]


def _mp3_walk(d, pos):
    frames, n = 0, len(d)
    while pos + 4 <= n and d[pos] == 0xFF and (d[pos + 1] & 0xFE) == 0xFA:  # MPEG1 layer III
        bri, sri, pad = d[pos + 2] >> 4, (d[pos + 2] >> 2) & 3, (d[pos + 2] >> 1) & 1
        if bri in (0, 15) or sri == 3:
            break
        flen = 144000 * _MP3_BR[bri] // _MP3_SR[sri] + pad
        pos += flen
        frames += 1
    return pos, frames


def _v_id3(d, o, p):
    if len(d) < o + 10 or d[o + 3] not in (2, 3, 4) or any(c & 0x80 for c in d[o + 6:o + 10]):
        return None
    sz = d[o + 6] << 21 | d[o + 7] << 14 | d[o + 8] << 7 | d[o + 9]
    end, frames = _mp3_walk(d, o + 10 + sz)
    return {"length": (end - o) if frames else None, "info": {"id3_version": d[o + 3], "mpeg_frames": frames}}


def _v_pdf(d, o, p):
    if not re.match(rb"%PDF-\d\.\d", d[o:o + 8]):
        return None
    e = p.find(b"%%EOF", o)
    if e < 0:
        return {"length": None, "info": {}}
    last = e
    while True:  # incremental updates: the last %%EOF before a non-PDF byte run
        nx = p.find(b"%%EOF", last + 5)
        if nx < 0 or nx > last + 5 + (1 << 24) or 0 <= p.find(b"%PDF-", last) < nx:
            break
        last = nx
    end = last + 5
    while end < len(d) and d[end] in b"\r\n" and end - last < 7:
        end += 1
    return {"length": end - o, "info": {"version": d[o + 5:o + 8].decode("latin-1")}}


def _v_sqlite(d, o, p):
    if len(d) < o + 100:
        return None
    ps, = struct.unpack_from(">H", d, o + 16)
    ps = 65536 if ps == 1 else ps
    if ps < 512 or ps & (ps - 1):
        return None
    npages, = struct.unpack_from(">I", d, o + 28)
    return {"length": ps * npages if npages else None, "info": {"page_size": ps, "pages": npages}}


def _v_cso(d, o, p):
    if len(d) < o + 24:
        return None
    hs, total, bs, ver, align = struct.unpack_from("<IQIBB", d, o + 4)
    if bs == 0 or bs & (bs - 1) or bs > (1 << 20) or ver > 2 or total == 0:
        return None
    nblk = (total + bs - 1) // bs
    io = o + 24 + nblk * 4
    if io + 4 > len(d):
        return {"length": None, "info": {"total_bytes": total, "block_size": bs}}
    last, = struct.unpack_from("<I", d, io)
    return {"length": (last & 0x7FFFFFFF) << align, "info": {"total_bytes": total, "block_size": bs, "version": ver}}


def _v_swf(d, o, p):
    if len(d) < o + 8 or not (1 <= d[o + 3] <= 60):
        return None
    flen, = struct.unpack_from("<I", d, o + 4)
    sig = d[o:o + 3]
    if flen < 21 or flen > (1 << 30):
        return None
    if sig == b"FWS":
        rb = d[o + 8] >> 3
        if rb == 0:
            return None
        return {"length": flen, "info": {"version": d[o + 3], "uncompressed_length": flen}}
    if sig == b"CWS":
        r = _decomp_len(zlib.decompressobj(15), d, o + 8, p)
        if not r or r[1] + 8 != flen and r[2]:
            return None if not r else {"length": 8 + r[0], "info": {"version": d[o + 3], "note": "length mismatch"}}
        return {"length": 8 + r[0], "info": {"version": d[o + 3], "uncompressed_length": flen}}
    clen, = struct.unpack_from("<I", d, o + 8)
    return {"length": 17 + clen, "info": {"version": d[o + 3], "uncompressed_length": flen}}


def _v_iso(d, o, p):
    # hit at the "CD001" of the primary volume descriptor at 0x8001
    s = o - 0x8001
    if s < 0 or d[o - 1] != 1 or d[o + 5] != 1:
        return None
    vss, = struct.unpack_from("<I", d, o - 1 + 80)
    lbs, = struct.unpack_from("<H", d, o - 1 + 128)
    if lbs not in (512, 1024, 2048, 4096) or vss == 0:
        return None
    return {"start": s, "length": vss * lbs, "info": {"volume_id": d[o - 1 + 40:o - 1 + 72].decode("latin-1").strip(),
                                                    "blocks": vss, "block_size": lbs}}


def _v_bmp(d, o, p):
    if len(d) < o + 30:
        return None
    sz, res, off, hsz = struct.unpack_from("<IIII", d, o + 2)
    if res or hsz not in (12, 40, 52, 56, 64, 108, 124) or not (14 + hsz <= off < sz) or sz > (1 << 30):
        return None
    w, h = struct.unpack_from("<ii", d, o + 18) if hsz >= 40 else struct.unpack_from("<hh", d, o + 18)
    if w <= 0 or w > 65535 or h == 0 or abs(h) > 65535:
        return None
    return {"length": sz, "info": {"width": w, "height": abs(h)}}


def _v_ole(d, o, p):
    if len(d) < o + 512 or d[o + 28:o + 30] != b"\xfe\xff":
        return None
    shift, = struct.unpack_from("<H", d, o + 30)
    if shift not in (9, 12):
        return None
    return {"length": None, "info": {"sector_size": 1 << shift}}


def _v_mp4(d, o, p):
    s = o - 4
    if s < 0:
        return None
    pos, n, boxes = s, len(d), []
    known = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"uuid", b"meta", b"moof", b"mfra", b"sidx", b"styp", b"pdin"}
    while pos + 8 <= n:
        sz, typ = struct.unpack_from(">I4s", d, pos)
        if typ not in known:
            break
        if sz == 1:
            if pos + 16 > n:
                break
            sz, = struct.unpack_from(">Q", d, pos + 8)
        elif sz == 0:
            sz = n - pos
        if sz < 8:
            break
        boxes.append(typ.decode())
        pos += sz
    if not boxes or boxes[0] != "ftyp":
        return None
    return {"start": s, "length": pos - s, "info": {"brand": d[o + 4:o + 8].decode("latin-1"), "boxes": boxes[:16]}}


def _v_q0(d, o, p):
    return {"length": None, "info": {}}


def _v_rar(d, o, p):
    return {"length": None, "info": {"version": 5 if d[o + 6:o + 7] == b"\x01" else 4}}


def _v_regf(d, o, p):
    if len(d) < o + 512 or o % 512:
        return None
    hl, = struct.unpack_from("<I", d, o + 40)
    if hl % 4096 or hl == 0:
        return None
    return {"length": 4096 + hl, "info": {"hive_bins_size": hl}}


def _v_unityfs(d, o, p):
    m = re.match(rb"UnityFS\0(.{4})", d[o:o + 64], re.S)
    if not m:
        return None
    pos = d.find(b"\0", o + 12) + 1
    pos = d.find(b"\0", pos) + 1
    if pos <= 0 or pos + 8 > len(d):
        return None
    size, = struct.unpack_from(">Q", d, pos)
    return {"length": size if size > pos - o else None, "info": {"format": struct.unpack(">I", m.group(1))[0]}}


def _v_squashfs(d, o, p):
    from .firmware import squashfs_super, FwError
    try:
        sb = squashfs_super(d, o)
    except FwError:
        return None
    return {"length": sb["bytes_used"], "info": {"version": sb["version"], "compression": sb["compression"],
                                                 "inodes": sb["inodes"], "block_size": sb["block_size"]}}


def _v_cpio(d, o, p):
    from .firmware import cpio_walk, FwError
    try:
        members, end, variant, trailer = cpio_walk(d, o)
    except FwError:
        return None
    if len(members) < 2:
        return None
    return {"length": end - o, "info": {"variant": variant, "members": len(members) - trailer, "trailer": trailer}}


def _v_cab(d, o, p):
    from .firmware import cab_header, cab_parse, FwError
    try:
        h = cab_header(d, o)
        if o + h["cbCabinet"] > len(d):
            return {"length": None, "info": {"folders": h["folders"], "files": h["files"], "truncated": True}}
        h, folders, files, _ = cab_parse(d[o:o + h["cbCabinet"]])
    except (FwError, ValueError, struct.error):
        return None
    if not files or any(not h["coffFiles"] < f["data_offset"] < h["cbCabinet"] for f in folders):
        return None
    return {"length": h["cbCabinet"], "info": {"folders": h["folders"], "files": h["files"], "version": h["version"],
                                               "first_file": files[0]["name"]}}


def _v_lzma(d, o, p):
    if len(d) < o + 14 or d[o + 13] != 0:
        return None
    props, dic, usize = struct.unpack_from("<BIQ", d, o)
    if props >= 225 or dic & (dic - 1) or not 1 << 16 <= dic <= 1 << 26:
        return None
    if usize != 0xFFFFFFFFFFFFFFFF and usize > 1 << 40:
        return None
    r = _decomp_len(lzma.LZMADecompressor(lzma.FORMAT_ALONE), d, o, p)
    if not r or not r[2] or (r[1] < MIN_ZLIB_OUT and r[1] != usize):
        return None
    return {"length": r[0], "info": {"decompressed_size": r[1], "dictionary_size": dic,
                                     "size_in_header": None if usize == 0xFFFFFFFFFFFFFFFF else usize}}


def _v_lz4(d, o, p):
    from .. import lz4frame
    try:
        ln, info = lz4frame.walk(d, o)
    except (lz4frame.Lz4FrameError, struct.error):
        return None
    return {"length": ln, "info": {k: info[k] for k in ("blocks", "block_max_size", "content_size") if k in info}}


def _v_lz4_legacy(d, o, p):
    from .. import lz4frame
    try:
        ln, info = lz4frame.walk_legacy(d, o)
        sz = struct.unpack_from("<I", d, o + 4)[0]
        first = bytearray()
        lz4frame._block(d[o + 8:o + 8 + sz], first, lz4frame.LEGACY_BLOCK)  # the first block must decode
    except (lz4frame.Lz4FrameError, struct.error, IndexError):
        return None
    if info["blocks"] > 1 and len(first) != lz4frame.LEGACY_BLOCK:
        return None
    if len(first) < 64 and info["blocks"] == 1:
        return None
    return {"length": ln, "info": {"blocks": info["blocks"], "frames": info["frames"], "first_block_output": len(first)}}


def _v_lzop(d, o, p):
    from .lzop import walk, LzopError
    try:
        ln, info = walk(d, o)
    except (LzopError, struct.error, IndexError):
        return None
    return {"length": ln, "info": info}


def _v_dtb(d, o, p):
    from .firmware import dtb_header, FwError
    try:
        h = dtb_header(d, o)
    except FwError:
        return None
    if d[o + h["off_dt_struct"]:o + h["off_dt_struct"] + 4] != b"\0\0\0\x01":
        return None
    return {"length": h["totalsize"], "info": {"version": h["version"]}}


def _v_chm(d, o, p):
    from .chm import itsf_header, ChmError
    try:
        h = itsf_header(d[o:o + 0x200])
    except (ChmError, struct.error):
        return None
    do, size = h["directory"]["offset"], h.get("file_size")
    if d[o + do:o + do + 4] != b"ITSP" or not size or not h["content_offset"] < size <= len(d) - o:
        return None
    return {"length": size, "info": {"version": h["version"], "language_id": h["language_id"]}}


def _v_ico(d, o, p):
    """ICONDIR / CURSORDIR: up to 64 entries, every image must start inside the file with a PNG signature or a
    BITMAPINFOHEADER whose width equals the entry's and whose height is twice it (XOR bitmap + AND mask)."""
    typ, n = struct.unpack_from("<HH", d, o + 2)
    if not 0 < n <= 64 or len(d) < o + 6 + 16 * n:
        return None
    end, sizes = 0, []
    for i in range(n):
        w, h, _cc, res, _a, _b, size, off = struct.unpack_from("<BBBBHHII", d, o + 6 + 16 * i)
        if res not in (0, 255) or not 40 <= size < (1 << 24) or off < 6 + 16 * n or o + off + 40 > len(d):
            return None
        img = d[o + off:o + off + 24]
        w, h = w or 256, h or 256
        if img[:8] == b"\x89PNG\r\n\x1a\n":
            if img[12:16] != b"IHDR":
                return None
        else:
            hs, iw, ih, planes = struct.unpack_from("<IiiH", img)
            if hs != 40 or iw != w or ih != 2 * h or planes not in (0, 1):
                return None
        end = max(end, off + size)
        sizes.append(f"{w}x{h}")
    return {"length": end, "info": {"type": "cursor" if typ == 2 else "icon", "images": n, "sizes": sizes}}


# (magic, extension, description, validator, magic offset inside the payload [only for documentation]);
# a compiled regex instead of a bytes magic is scanned with finditer (one pass for a family of magics)
SIGNATURES = [
    (b"PK\x03\x04", "zip", "ZIP archive", _v_zip),
    (b"\x89PNG\r\n\x1a\n", "png", "PNG image", _v_png),
    (b"\xff\xd8\xff", "jpg", "JPEG image", _v_jpeg),
    (b"GIF87a", "gif", "GIF image", _v_gif), (b"GIF89a", "gif", "GIF image", _v_gif),
    (b"\x1f\x8b\x08", "gz", "gzip stream", _v_gzip),
    (b"\x78\x01", "zlib", "zlib stream", _v_zlib), (b"\x78\x5e", "zlib", "zlib stream", _v_zlib),
    (b"\x78\x9c", "zlib", "zlib stream", _v_zlib), (b"\x78\xda", "zlib", "zlib stream", _v_zlib),
    (b"BZh", "bz2", "bzip2 stream", _v_bz2),
    (b"\xfd7zXZ\x00", "xz", "xz stream", _v_xz),
    (b"\x28\xb5\x2f\xfd", "zst", "Zstandard frame", _v_zstd),
    (b"7z\xbc\xaf\x27\x1c", "7z", "7-Zip archive", _v_7z),
    (b"Rar!\x1a\x07", "rar", "RAR archive", _v_rar),
    (b"\x7fELF", "elf", "ELF executable", _v_elf),
    (b"MZ", "exe", "PE executable", _v_mz),
    (b"RIFF", "riff", "RIFF container", _v_riff),
    (b"OggS\x00\x02", "ogg", "Ogg stream", _v_ogg),
    (b"fLaC", "flac", "FLAC audio", _v_flac),
    (b"ID3", "mp3", "MP3 (ID3v2)", _v_id3),
    (b"%PDF-", "pdf", "PDF document", _v_pdf),
    (b"SQLite format 3\0", "sqlite", "SQLite database", _v_sqlite),
    (b"CISO", "cso", "CSO compressed ISO", _v_cso), (b"ZISO", "zso", "ZSO compressed ISO", _v_cso),
    (b"CD001", "iso", "ISO 9660 image", _v_iso),
    (b"FWS", "swf", "SWF (uncompressed)", _v_swf), (b"CWS", "swf", "SWF (zlib)", _v_swf),
    (b"ZWS", "swf", "SWF (LZMA)", _v_swf),
    (b"BM", "bmp", "BMP image", _v_bmp),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole", "OLE2 compound file", _v_ole),
    (b"ftyp", "mp4", "ISO media (MP4/MOV)", _v_mp4),
    (b"Q0S\0", "q0s", "q0idmation q0s movie", _v_q0), (b"Q1S\0", "q1s", "q0idmation q1s project", _v_q0),
    (b"QVM\0", "qvm", "q0vm bytecode", _v_q0),
    (b"regf", "hive", "Windows registry hive", _v_regf),
    (b"UnityFS\0", "unity3d", "Unity asset bundle", _v_unityfs),
    (b"hsqs", "squashfs", "SquashFS image", _v_squashfs), (b"sqsh", "squashfs", "SquashFS image (big-endian)", _v_squashfs),
    (b"070701", "cpio", "cpio archive (newc)", _v_cpio), (b"070702", "cpio", "cpio archive (newc crc)", _v_cpio),
    (b"070707", "cpio", "cpio archive (odc)", _v_cpio),
    (b"MSCF\0\0\0\0", "cab", "Microsoft Cabinet", _v_cab),
    # lzma-alone: default properties (lc=3 lp=0 pb=2) + power-of-two dictionary 64 KB..64 MB (all xz/lzma presets)
    *[(b"\x5d" + struct.pack("<I", 1 << k), "lzma", "LZMA (lzma-alone) stream", _v_lzma) for k in range(16, 27)],
    (b"\x04\x22\x4d\x18", "lz4", "LZ4 frame", _v_lz4),
    (b"\x02\x21\x4c\x18", "lz4", "LZ4 legacy frame", _v_lz4_legacy),
    (b"\xd0\x0d\xfe\xed", "dtb", "Flattened device tree", _v_dtb),
    (b"\x89LZO\x00\r\n\x1a\n", "lzo", "lzop file", _v_lzop),
    (re.compile(rb"\0\0\x01\0[\x01-\x40]\0"), "ico", "Windows icon (ICO)", _v_ico),
    (re.compile(rb"\0\0\x02\0[\x01-\x40]\0"), "cur", "Windows cursor (CUR)", _v_ico),
    (b"ITSF\x03\0\0\0", "chm", "Compiled HTML Help (CHM)", _v_chm), (b"ITSF\x02\0\0\0", "chm", "Compiled HTML Help (CHM)", _v_chm),
]


def carve(data: bytes, skip_whole: bool = True):
    """Return (hits, stats). Each hit: offset, length, end, kind, extension, length_source, info.
    Hits do not overlap: a hit inside an accepted hit's range is dropped (it belongs to that payload)."""
    n = len(data)
    probe = _Probe(data)
    cands = []
    stats = {"candidates": 0, "rejected": 0, "capped_signatures": []}
    for magic, ext, desc, fn in SIGNATURES:
        pos, k = 0, 0
        it = (m.start() for m in magic.finditer(data)) if isinstance(magic, re.Pattern) else None
        while True:
            i = next(it, -1) if it is not None else data.find(magic, pos)
            if i < 0:
                break
            k += 1
            if k > MAX_CANDIDATES_PER_SIG:
                stats["capped_signatures"].append(desc)
                break
            cands.append((i, magic, ext, desc, fn))
            pos = i + 1
    cands.sort(key=lambda c: c[0])
    hits = []
    covered_to = 0
    for i, magic, ext, desc, fn in cands:
        stats["candidates"] += 1
        if len(hits) >= MAX_HITS:
            stats["hit_budget_exhausted"] = MAX_HITS
            break
        try:
            r = fn(data, i, probe)
        except (struct.error, IndexError, ValueError, OverflowError):
            r = None
        if not r:
            stats["rejected"] += 1
            continue
        start = r.get("start", i)
        if start < covered_to:
            continue
        ln = r.get("length")
        src = "header"
        if ln is None or ln <= 0:
            ln, src = None, "to-next"
        elif start + ln > n:
            ln, src = n - start, "truncated"
        hits.append({"offset": start, "length": ln, "kind": desc, "extension": ext, "length_source": src,
                     "info": r.get("info", {})})
        if ln is not None:
            covered_to = start + ln
        else:
            covered_to = start + (len(magic) if isinstance(magic, bytes) else 6)
    # resolve "to-next" lengths
    for j, h in enumerate(hits):
        if h["length"] is None:
            nxt = hits[j + 1]["offset"] if j + 1 < len(hits) else n
            h["length"] = nxt - h["offset"]
        h["end"] = h["offset"] + h["length"]
    if skip_whole:
        hits = [h for h in hits if not (h["offset"] == 0 and h["end"] >= n)]
    stats["probe_decompressed_bytes"] = probe.spent
    return hits, stats


# ---------------------------------------------------------------------------- statistics

def entropy(data: bytes) -> float:
    if not data:
        return 0.0
    n = len(data)
    return -sum(v / n * math.log2(v / n) for v in Counter(data).values())


_PRINT = bytes(range(32, 127)) + b"\t\n\r"


def classify_block(b: bytes) -> tuple[str, float]:
    if not b:
        return "empty", 0.0
    if not b.strip(b"\0"):
        return "zero", 0.0
    if not b.strip(b[:1]):
        return f"fill(0x{b[0]:02x})", 0.0
    e = entropy(b)
    printable = len(b) - len(b.translate(None, _PRINT))
    if printable / len(b) > 0.95:
        return "text", e
    # max reachable entropy for a block of this size: log2(min(256, len))
    top = math.log2(min(256, len(b)))
    if e > top - 0.45 and e > 7.0 or (len(b) < 1024 and e > top - 0.3):
        return "compressed/encrypted", e
    if e < 3.0:
        return "low-entropy", e
    return "structured", e


def entropy_map(data: bytes, max_blocks: int = 4096):
    n = len(data)
    bs = 4096
    while n // bs > max_blocks:
        bs *= 2
    if n < 4 * bs:
        bs = max(256, 1 << max(8, (max(n, 1) // 4).bit_length() - 1))
    blocks = []
    for off in range(0, n, bs):
        cls, e = classify_block(data[off:off + bs])
        blocks.append((off, min(bs, n - off), cls, e))
    runs = []
    for off, ln, cls, e in blocks:
        if runs and runs[-1]["class"] == cls:
            r = runs[-1]
            r["length"] += ln
            r["_e"].append(e)
        else:
            runs.append({"offset": off, "length": ln, "class": cls, "_e": [e]})
    for r in runs:
        es = r.pop("_e")
        r["entropy_mean"] = round(sum(es) / len(es), 3)
        r["entropy_min"], r["entropy_max"] = round(min(es), 3), round(max(es), 3)
    totals = Counter()
    for r in runs:
        totals[r["class"]] += r["length"]
    return {"block_size": bs, "blocks": len(blocks), "runs": runs,
            "per_block_entropy": [round(e, 2) for _, _, _, e in blocks],
            "bytes_per_class": dict(totals.most_common())}


def histogram(data: bytes):
    c = Counter(data)
    n = len(data) or 1
    return {"counts": [c.get(i, 0) for i in range(256)],
            "top": [{"byte": f"0x{b:02x}", "count": k, "share": round(k / n, 4)} for b, k in c.most_common(16)],
            "distinct_values": len(c),
            "zero_share": round(c.get(0, 0) / n, 4),
            "printable_share": round(sum(c.get(b, 0) for b in _PRINT) / n, 4)}


def _match_ratio(a: bytes, lag: int) -> float:
    m = len(a) - lag
    if m <= 0:
        return 0.0
    x = int.from_bytes(a[:m], "little") ^ int.from_bytes(a[lag:], "little")
    return x.to_bytes(m, "little").count(0) / m


def structure_hints(data: bytes, sample_size: int = 16384, max_lag: int = 256):
    hints = {}
    # pick the most structured sample window (skip zero/high-entropy-only starts)
    n = len(data)
    start = 0
    if n > sample_size:
        best = None
        for off in range(0, n - 1, max(sample_size, n // 16)):
            cls, e = classify_block(data[off:off + 4096])
            if cls == "structured" and best is None:
                best = off
        start = best or 0
    s = data[start:start + sample_size]
    hints["sample"] = {"offset": start, "length": len(s)}
    if len(s) >= 64:
        c = Counter(s)
        base = sum((v / len(s)) ** 2 for v in c.values())
        ratios = [(lag, _match_ratio(s, lag)) for lag in range(1, min(max_lag, len(s) // 4) + 1)]
        peaks = sorted((r for r in ratios if r[1] > base * 1.5 + 0.05), key=lambda r: -r[1])[:8]
        hints["autocorrelation_baseline"] = round(base, 4)
        hints["record_size_candidates"] = [{"lag": l, "match_ratio": round(r, 4)} for l, r in peaks]
        if peaks:
            top = peaks[0][1]
            strong = sorted(l for l, r in peaks if r >= top * 0.85)
            fund = strong[0]
            if all(l % fund == 0 for l in strong):
                hints["record_size_guess"] = fund
    # endianness + pointer-like u32 values (aligned)
    m = len(s) // 4 * 4
    if m >= 16:
        le = struct.unpack_from(f"<{m // 4}I", s)
        be = struct.unpack_from(f">{m // 4}I", s)
        small_le = sum(1 for v in le if 0 < v < 0x10000)
        small_be = sum(1 for v in be if 0 < v < 0x10000)
        if small_le + small_be >= 8:
            guess = "little" if small_le > small_be * 1.5 else ("big" if small_be > small_le * 1.5 else "unclear")
        else:
            guess = "unclear"
        hints["endianness_guess"] = {"guess": guess, "small_u32_le": small_le, "small_u32_be": small_be}
        ptr_le = [v for v in le if 16 <= v < n]
        ptr_be = [v for v in be if 16 <= v < n]
        hints["pointer_like_u32"] = {"le": len(ptr_le), "be": len(ptr_be), "words": m // 4,
                                     "note": "aligned u32 values that fall inside the file (offset-like)"}
        tables = []
        for name, vals in (("u32le", le), ("u32be", be)):
            run_s, k = 0, 1
            for i in range(1, len(vals) + 1):
                if i < len(vals) and vals[i] > vals[i - 1] and 16 <= vals[i] < n and vals[i - 1] >= 1:
                    k += 1
                    continue
                if k >= 8:
                    tables.append({"type": name, "offset": start + run_s * 4, "entries": k,
                                   "first": vals[run_s], "last": vals[i - 1],
                                   "note": "monotonic increasing values inside the file: offset table?"})
                run_s, k = i, 1
                if len(tables) >= 32:
                    break
        hints["offset_tables"] = tables[:32]
    return hints


def strings(data: bytes, min_len: int = 5, limit: int = 20000):
    """ASCII, UTF-16LE and UTF-16BE runs with offsets. A zero-led run is ambiguous (LE shifted by one
    byte == BE): the longer reading wins, ties go to UTF-16LE (the common Windows encoding)."""
    out = []
    for m in re.finditer(rb"[\x20-\x7e\t]{%d,}" % min_len, data):
        out.append({"offset": m.start(), "encoding": "ascii", "text": m.group().decode("ascii")})
    be = {}
    for m in re.finditer(rb"(?:\x00[\x20-\x7e]){%d,}" % min_len, data):
        if m.start() > 0 and 0x20 <= data[m.start() - 1] < 0x7f:  # really UTF-16LE text seen one byte late
            continue
        be[m.start()] = m
    for m in re.finditer(rb"(?:[\x20-\x7e]\x00){%d,}" % min_len, data):
        s0 = m.start()
        rival = be.get(s0 - 1)
        if rival is not None:
            if rival.end() - rival.start() > m.end() - s0:
                continue
            del be[s0 - 1]
        out.append({"offset": s0, "encoding": "utf-16le", "text": m.group().decode("utf-16-le")})
    for st, m in be.items():
        out.append({"offset": st, "encoding": "utf-16be", "text": m.group().decode("utf-16-be")})
    out.sort(key=lambda s: s["offset"])
    total = len(out)
    return out[:limit], total


def media_hints(data: bytes, path: str = ""):
    """Cheap guesses: raw square textures (power-of-two side, 1/2/3/4 bytes per pixel, optional
    mip chain) and raw 16-bit PCM (smooth sample deltas)."""
    hints = []
    n = len(data)
    for bpp in (4, 3, 2, 1):
        if n % bpp:
            continue
        px = n // bpp
        side = int(math.isqrt(px))
        if side * side == px and side >= 16 and side & (side - 1) == 0:
            hints.append({"kind": "raw texture?", "width": side, "height": side, "bytes_per_pixel": bpp})
        # mip chain: side^2 * 4/3 roughly
        for s in (64, 128, 256, 512, 1024, 2048, 4096):
            tot, k = 0, s
            while k >= 1:
                tot += k * k
                k //= 2
            if tot == px:
                hints.append({"kind": "raw texture with mip chain?", "width": s, "height": s, "bytes_per_pixel": bpp})
    if n >= 4096 and n % 2 == 0:
        m = min(n, 1 << 18) // 2 * 2
        v = struct.unpack_from(f"<{m // 2}h", data)
        amp = sum(abs(x) for x in v) / len(v)
        dif = sum(abs(v[i] - v[i - 1]) for i in range(1, len(v))) / (len(v) - 1)
        if amp > 64 and dif < amp * 0.35:
            hints.append({"kind": "raw 16-bit PCM?", "endian": "little", "mean_abs": round(amp, 1),
                          "mean_abs_delta": round(dif, 1), "note": "smooth sample-to-sample changes"})
    low = path.lower()
    if low.endswith(".com") and n <= 0xFF00 and n and data[0] in (0xE9, 0xEB, 0xB4, 0xB8, 0xBA, 0xBE, 0xBF, 0xFC, 0x8C, 0x0E, 0x31, 0x33, 0xFA):
        hints.append({"kind": "DOS .COM program?", "note": "flat 16-bit x86 code loaded at CS:0100; size fits one segment",
                      "first_byte": f"0x{data[0]:02x}"})
    return hints
