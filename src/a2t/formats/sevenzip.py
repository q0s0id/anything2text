"""7-Zip archives (.7z): signature header (version, start-header CRC, next-header offset / size / CRC), the header
(plain or packed / encrypted "encoded header"), pack streams, folders with their coder graphs (methods, properties,
bind pairs), sub-streams with CRCs, and every file record (name, sizes, times, attributes, empty / anti flags).
Folders are decoded and every file is converted as a child, with its CRC32 verified.

Layout from the public 7z format description (7zFormat.txt in the LZMA SDK, public domain); decoders:
Copy, LZMA, LZMA2, BCJ x86 / PPC / IA64 / ARM / ARMT / SPARC, Delta (liblzma via Python's lzma module; a filter
alone is run through liblzma by feeding it an uncompressed LZMA2 container), ARM64 (pure Python), BCJ2 (pure
Python, 4-stream x86 branch converter), Deflate (zlib), BZip2 (bz2), zstd / Brotli (7-Zip ZS method IDs, a2t's own
decoders) and 7zAES (AES-256-CBC, key = SHA-256 iterated 2^N over salt + UTF-16LE password + counter) with the
user's --password; Deflate64 by a2t.inflate64, PPMd (variant H) by a2t.ppmd7."""
from __future__ import annotations

import bz2
import hashlib
import lzma
import os
import re
import struct
import time
import zlib

from .. import budget
from ..core import Blob, Report
from ..markdown import table
from ..registry import register
from .containers import convert_child

SIG = b"7z\xbc\xaf\x27\x1c"
MAX_FILES = 1_000_000
MAX_CODERS = 64
MAX_CHILD_FILES = 20000

(K_END, K_HEADER, K_ARCHIVE_PROPS, K_ADD_STREAMS, K_MAIN_STREAMS, K_FILES, K_PACK_INFO, K_UNPACK_INFO,
 K_SUBSTREAMS, K_SIZE, K_CRC, K_FOLDER, K_UNPACK_SIZE, K_NUM_UNPACK, K_EMPTY_STREAM, K_EMPTY_FILE, K_ANTI,
 K_NAME, K_CTIME, K_ATIME, K_MTIME, K_ATTRIBUTES, K_COMMENT, K_ENCODED_HEADER, K_START_POS, K_DUMMY) = range(26)

METHODS = {
    "00": "Copy", "03": "Delta", "04": "BCJ x86 (new id)", "05": "PPC", "06": "IA64", "07": "ARM", "08": "ARMT",
    "09": "SPARC", "0a": "ARM64", "0b": "RISCV", "21": "LZMA2",
    "030101": "LZMA", "03030103": "BCJ", "0303011b": "BCJ2", "03030205": "PPC", "03030401": "IA64",
    "03030501": "ARM", "03030701": "ARMT", "03030805": "SPARC", "030401": "PPMD",
    "040108": "Deflate", "040109": "Deflate64", "040202": "BZip2", "040301": "Rar1", "040302": "Rar2",
    "040303": "Rar3", "040305": "Rar5",
    "04f71101": "ZSTD", "04f71102": "Brotli", "04f71104": "LZ4", "04f71105": "LZS", "04f71106": "Lizard",
    "06f10701": "7zAES", "06f10303": "AES-256 (ZIP)",
}
LZMA_FILTERS = {"03030103": lzma.FILTER_X86, "04": lzma.FILTER_X86, "03030205": lzma.FILTER_POWERPC,
                "05": lzma.FILTER_POWERPC, "03030401": lzma.FILTER_IA64, "06": lzma.FILTER_IA64,
                "03030501": lzma.FILTER_ARM, "07": lzma.FILTER_ARM, "03030701": lzma.FILTER_ARMTHUMB,
                "08": lzma.FILTER_ARMTHUMB, "03030805": lzma.FILTER_SPARC, "09": lzma.FILTER_SPARC}
ATTR_NAMES = [(0x1, "READONLY"), (0x2, "HIDDEN"), (0x4, "SYSTEM"), (0x10, "DIRECTORY"), (0x20, "ARCHIVE"),
              (0x80, "NORMAL"), (0x100, "TEMPORARY"), (0x200, "SPARSE"), (0x400, "REPARSE_POINT"),
              (0x800, "COMPRESSED"), (0x1000, "OFFLINE"), (0x2000, "NOT_CONTENT_INDEXED"), (0x4000, "ENCRYPTED")]


class SevenZipError(ValueError):
    pass


class NeedPassword(SevenZipError):
    pass


class Unsupported(SevenZipError):
    pass


# ------------------------------------------------------------------ header reader

class _R:
    def __init__(self, d: bytes, p: int = 0):
        self.d, self.p = d, p

    def byte(self) -> int:
        if self.p >= len(self.d):
            raise SevenZipError("header truncated")
        b = self.d[self.p]
        self.p += 1
        return b

    def bytes(self, n: int) -> bytes:
        if n < 0 or self.p + n > len(self.d):
            raise SevenZipError("header truncated")
        b = self.d[self.p:self.p + n]
        self.p += n
        return b

    def u32(self) -> int:
        return struct.unpack("<I", self.bytes(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.bytes(8))[0]

    def num(self) -> int:
        first = self.byte()
        mask = 0x80
        v = 0
        for i in range(8):
            if not first & mask:
                return v | ((first & (mask - 1)) << (8 * i))
            v |= self.byte() << (8 * i)
            mask >>= 1
        return v

    def count(self, limit: int, what: str) -> int:
        n = self.num()
        if n > limit or n > len(self.d) * 8 + 8:
            raise SevenZipError(f"implausible {what} count {n}")
        return n

    def bits(self, n: int) -> list:
        out = []
        b = mask = 0
        for _ in range(n):
            if mask == 0:
                b, mask = self.byte(), 0x80
            out.append(bool(b & mask))
            mask >>= 1
        return out

    def defined(self, n: int) -> list:
        all_def = self.byte()
        return [True] * n if all_def else self.bits(n)

    def digests(self, n: int) -> list:
        return [self.u32() if d else None for d in self.defined(n)]


def _filetime(v):
    if not v:
        return None
    t = (v - 116444736000000000) / 1e7
    try:
        s = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(int(t // 1)))
    except (OverflowError, OSError, ValueError):
        return None
    frac = v % 10_000_000
    return s + (f".{frac:07d}".rstrip("0") if frac else "") + "Z"


def _pack_info(r: _R) -> dict:
    pi = {"pack_pos": r.num()}
    n = r.count(1 << 24, "pack stream")
    pi["sizes"], pi["crcs"] = [0] * n, [None] * n
    while True:
        t = r.num()
        if t == K_END:
            return pi
        if t == K_SIZE:
            pi["sizes"] = [r.num() for _ in range(n)]
        elif t == K_CRC:
            pi["crcs"] = r.digests(n)
        else:
            _skip_prop(r, t)


def _skip_prop(r: _R, t: int):
    size = r.num()
    r.bytes(size)


def _folder(r: _R) -> dict:
    ncoders = r.count(MAX_CODERS, "coder")
    if ncoders == 0:
        raise SevenZipError("folder without coders")
    coders = []
    tin = tout = 0
    for _ in range(ncoders):
        flag = r.byte()
        if flag & 0x80:
            raise SevenZipError("alternative coder methods (reserved flag 0x80) not supported")
        mid = r.bytes(flag & 0x0F).hex()
        nin, nout = (r.count(32, "coder stream"), r.count(32, "coder stream")) if flag & 0x10 else (1, 1)
        props = r.bytes(r.num()) if flag & 0x20 else b""
        coders.append({"method_id": mid, "method": METHODS.get(mid, f"unknown ({mid})"), "num_in": nin,
                       "num_out": nout, "props": props, "in_base": tin, "out_base": tout})
        tin += nin
        tout += nout
    if tout == 0:
        raise SevenZipError("folder without output streams")
    binds = [(r.num(), r.num()) for _ in range(tout - 1)]
    npacked = tin - len(binds)
    if npacked < 1:
        raise SevenZipError("folder bind pairs leave no packed stream")
    if npacked == 1:
        bound = {i for i, _ in binds}
        packed = [i for i in range(tin) if i not in bound][:1]
        if not packed:
            raise SevenZipError("folder: every input stream is bound")
    else:
        packed = [r.num() for _ in range(npacked)]
    return {"coders": coders, "bind_pairs": binds, "packed_streams": packed, "num_in": tin, "num_out": tout}


def _main_out(f: dict) -> int:
    bound_out = {o for _, o in f["bind_pairs"]}
    for i in range(f["num_out"]):
        if i not in bound_out:
            return i
    raise SevenZipError("folder has no unbound output stream")


def _unpack_info(r: _R) -> list:
    if r.num() != K_FOLDER:
        raise SevenZipError("UnPackInfo without Folder")
    n = r.count(1 << 22, "folder")
    if r.byte():
        raise SevenZipError("external folder data not supported")
    folders = [_folder(r) for _ in range(n)]
    if r.num() != K_UNPACK_SIZE:
        raise SevenZipError("UnPackInfo without CodersUnPackSize")
    for f in folders:
        f["unpack_sizes"] = [r.num() for _ in range(f["num_out"])]
        f["unpack_size"] = f["unpack_sizes"][_main_out(f)]
        f["crc"] = None
    while True:
        t = r.num()
        if t == K_END:
            return folders
        if t == K_CRC:
            for f, c in zip(folders, r.digests(n)):
                f["crc"] = c
        else:
            _skip_prop(r, t)


def _substreams(r: _R, folders: list) -> list:
    nums = [1] * len(folders)
    t = r.num()
    if t == K_NUM_UNPACK:
        nums = [r.count(MAX_FILES, "sub-stream") for _ in folders]
        t = r.num()
    sizes = []
    has_sizes = t == K_SIZE
    for f, n in zip(folders, nums):
        if n == 0:
            continue
        acc = 0
        if has_sizes:
            for _ in range(n - 1):
                s = r.num()
                sizes.append(s)
                acc += s
        if acc > f["unpack_size"]:
            raise SevenZipError("sub-stream sizes exceed the folder size")
        sizes.append(f["unpack_size"] - acc)
    if has_sizes:
        t = r.num()
    crcs = []
    unknown = sum(n for f, n in zip(folders, nums) if not (n == 1 and f["crc"] is not None))
    got = None
    while t != K_END:
        if t == K_CRC:
            got = r.digests(unknown)
        else:
            _skip_prop(r, t)
        t = r.num()
    it = iter(got or [None] * unknown)
    for f, n in zip(folders, nums):
        if n == 1 and f["crc"] is not None:
            crcs.append(f["crc"])
        else:
            crcs.extend(next(it, None) for _ in range(n))
    return [{"folder": fi, "size": s, "crc": c} for fi, s, c in
            zip([i for i, n in enumerate(nums) for _ in range(n)], sizes, crcs)]


def _streams_info(r: _R) -> dict:
    si = {"pack": {"pack_pos": 0, "sizes": [], "crcs": []}, "folders": [], "substreams": None}
    while True:
        t = r.num()
        if t == K_END:
            break
        if t == K_PACK_INFO:
            si["pack"] = _pack_info(r)
        elif t == K_UNPACK_INFO:
            si["folders"] = _unpack_info(r)
        elif t == K_SUBSTREAMS:
            si["substreams"] = _substreams(r, si["folders"])
        else:
            raise SevenZipError(f"unexpected property {t} in StreamsInfo")
    if si["substreams"] is None:
        si["substreams"] = [{"folder": i, "size": f["unpack_size"], "crc": f["crc"]} for i, f in enumerate(si["folders"])]
    return si


def _names(raw: bytes, n: int) -> list:
    out = []
    p = 0
    for _ in range(n):
        q = p
        while q + 1 < len(raw) and raw[q:q + 2] != b"\0\0":
            q += 2
        out.append(raw[p:q].decode("utf-16-le", "replace"))
        p = q + 2
    return out


def _files_info(r: _R) -> tuple:
    n = r.count(MAX_FILES, "file")
    files = [{} for _ in range(n)]
    empty_stream = [False] * n
    empty_file = anti = None
    extra = []
    while True:
        t = r.num()
        if t == K_END:
            break
        size = r.num()
        end = r.p + size
        if end > len(r.d):
            raise SevenZipError("file property truncated")
        sub = _R(r.d[:end], r.p)
        if t == K_EMPTY_STREAM:
            empty_stream = sub.bits(n)
        elif t in (K_EMPTY_FILE, K_ANTI):
            v = sub.bits(sum(empty_stream))
            if t == K_EMPTY_FILE:
                empty_file = v
            else:
                anti = v
        elif t == K_NAME:
            if sub.byte():
                raise SevenZipError("external file names not supported")
            for f, nm in zip(files, _names(r.d[sub.p:end], n)):
                f["name"] = nm
        elif t in (K_CTIME, K_ATIME, K_MTIME, K_START_POS, K_ATTRIBUTES):
            dfn = sub.defined(n)
            if sub.byte():
                raise SevenZipError("external file data not supported")
            key = {K_CTIME: "ctime", K_ATIME: "atime", K_MTIME: "mtime", K_START_POS: "start_pos",
                   K_ATTRIBUTES: "attributes"}[t]
            for f, d in zip(files, dfn):
                if d:
                    f[key] = sub.u32() if t == K_ATTRIBUTES else sub.u64()
        elif t == K_DUMMY:
            pass
        else:
            extra.append({"property": t, "size": size, "hex": r.d[r.p:end][:256].hex()})
        r.p = end
    ei = 0
    for i, f in enumerate(files):
        f["has_stream"] = not empty_stream[i]
        if empty_stream[i]:
            f["is_dir"] = not (empty_file[ei] if empty_file and ei < len(empty_file) else False)
            if anti and ei < len(anti) and anti[ei]:
                f["anti"] = True
            ei += 1
        else:
            f["is_dir"] = False
        a = f.get("attributes")
        if a is not None and a & 0x10:
            f["is_dir"] = True
    return files, extra


def parse_header(d: bytes) -> dict:
    r = _R(d)
    t = r.num()
    if t != K_HEADER:
        raise SevenZipError(f"header starts with property {t}, not Header")
    h = {"archive_properties": [], "additional_streams": None, "main": None, "files": [], "unknown_file_properties": []}
    t = r.num()
    if t == K_ARCHIVE_PROPS:
        while True:
            pt = r.num()
            if pt == K_END:
                break
            h["archive_properties"].append({"type": pt, "hex": r.bytes(r.num())[:256].hex()})
        t = r.num()
    if t == K_ADD_STREAMS:
        h["additional_streams"] = _streams_info(r)
        t = r.num()
    if t == K_MAIN_STREAMS:
        h["main"] = _streams_info(r)
        t = r.num()
    if t == K_FILES:
        h["files"], h["unknown_file_properties"] = _files_info(r)
        t = r.num()
    if t != K_END:
        raise SevenZipError(f"unexpected property {t} at the end of the header")
    h["header_length"] = r.p
    return h


# ------------------------------------------------------------------ decoders

def _lzma2_dict(p: int) -> int:
    if p > 40:
        raise SevenZipError(f"bad LZMA2 dictionary property {p}")
    return 0xFFFFFFFF if p == 40 else (2 | (p & 1)) << (p // 2 + 11)


def _lzma_filter(c: dict) -> dict:
    pr = c["props"]
    if c["method_id"] == "21":
        if len(pr) < 1:
            raise SevenZipError("LZMA2 without properties")
        return {"id": lzma.FILTER_LZMA2, "dict_size": max(_lzma2_dict(pr[0]), 4096)}
    if len(pr) < 5:
        raise SevenZipError("LZMA without properties")
    d = pr[0]
    if d >= 9 * 5 * 5:
        raise SevenZipError("bad LZMA properties")
    lc, lp, pb = d % 9, (d // 9) % 5, d // 45
    return {"id": lzma.FILTER_LZMA1, "lc": lc, "lp": lp, "pb": pb,
            "dict_size": max(struct.unpack_from("<I", pr, 1)[0], 4096)}


def _simple_filter(c: dict) -> dict:
    mid = c["method_id"]
    if mid == "03":
        dist = (c["props"][0] + 1) if c["props"] else 1
        return {"id": lzma.FILTER_DELTA, "dist": dist}
    f = {"id": LZMA_FILTERS[mid]}
    if len(c["props"]) >= 4:
        f["start_offset"] = struct.unpack_from("<I", c["props"])[0]
    return f


def _stored_lzma2(data: bytes) -> bytes:
    """Wrap bytes as an LZMA2 stream of uncompressed chunks (lets liblzma run a branch / delta filter alone)."""
    out = bytearray()
    first = True
    for p in range(0, len(data), 0x10000):
        chunk = data[p:p + 0x10000]
        out += bytes((1 if first else 2,)) + struct.pack(">H", len(chunk) - 1) + chunk
        first = False
    out += b"\0"
    return bytes(out)


def _raw_lzma(data: bytes, filters: list, size: int) -> bytes:
    dec = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=filters)
    try:
        out = dec.decompress(data, size)
    except lzma.LZMAError as ex:
        raise SevenZipError(f"LZMA data error: {ex}") from None
    if len(out) < size:
        try:
            out += dec.decompress(b"", size - len(out))
        except (lzma.LZMAError, EOFError):
            pass
    if len(out) != size:
        raise SevenZipError(f"decoded {len(out)} of {size} bytes")
    return out


def _arm64(data: bytes, start: int = 0) -> bytes:
    """ARM64 branch converter (decoder): BL and ADRP targets back to PC-relative (same algorithm as xz / 7-Zip)."""
    b = bytearray(data)
    n = len(b) & ~3
    for i in range(0, n, 4):
        ins, = struct.unpack_from("<I", b, i)
        pc = (start + i) & 0xFFFFFFFF
        if ins >> 26 == 0x25:
            ins = 0x94000000 | ((ins - (pc >> 2)) & 0x03FFFFFF)
            struct.pack_into("<I", b, i, ins)
        elif ins & 0x9F000000 == 0x90000000:
            src = ((ins >> 29) & 3) | ((ins >> 3) & 0x001FFFFC)
            if (src + 0x00020000) & 0x001C0000:
                continue
            dest = (src - (pc >> 12)) & 0xFFFFFFFF
            ins &= 0x9000001F
            ins |= (dest & 3) << 29
            ins |= (dest & 0x0003FFFC) << 3
            ins |= (-(dest & 0x00020000)) & 0x00E00000
            struct.pack_into("<I", b, i, ins & 0xFFFFFFFF)
    return bytes(b)


def _bcj2_core(main, call, jump, rc, size):
    """BCJ2 decoder: x86 CALL / JMP / Jcc targets from the call / jump streams, chosen by a range-coded bit
    (IsJ(prev, b): E8 / E9 anywhere, 0F 8x when 0F precedes in the output)."""
    if len(rc) < 5:
        raise SevenZipError("BCJ2 range coder stream too short")
    probs = [1024] * 258
    code = int.from_bytes(rc[1:5], "big")
    rng = 0xFFFFFFFF
    rp = 5
    cp = jp = 0
    out = bytearray()
    ip = 0
    prev = 0
    nmain = len(main)
    find = _CAND.search
    while len(out) < size:
        # find the next byte b with IsJ(prev, b): (b & 0xFE) == 0xE8 or (prev == 0x0F and (b & 0xF0) == 0x80)
        start = ip
        limit = min(nmain, start + (size - len(out)))
        j = -1
        k = start
        while k < limit:
            m = find(main, k, limit)
            if m is None:
                break
            q = m.start()
            c = main[q]
            if c in (0xE8, 0xE9):
                j = q
                break
            # c is 0x8x: needs the previous output byte to be 0x0F
            pb = main[q - 1] if q > start else prev
            if pb == 0x0F:
                j = q
                break
            k = q + 1
        if j < 0:
            out += main[start:limit]
            ip = limit
            break
        out += main[start:j + 1]
        ip = j + 1
        b = main[j]
        if j > start:
            prev = main[j - 1]
        if len(out) >= size:
            break
        pi = prev if b == 0xE8 else (256 if b == 0xE9 else 257)
        p = probs[pi]
        bound = (rng >> 11) * p
        if code < bound:
            rng = bound
            probs[pi] = p + ((2048 - p) >> 5)
            bit = 0
        else:
            rng -= bound
            code -= bound
            probs[pi] = p - (p >> 5)
            bit = 1
        if rng < (1 << 24):
            if rp >= len(rc):
                raise SevenZipError("BCJ2 range coder stream exhausted")
            rng = (rng << 8) & 0xFFFFFFFF
            code = ((code << 8) | rc[rp]) & 0xFFFFFFFF
            rp += 1
        if bit == 0:
            prev = b
            continue
        if b == 0xE8:
            if cp + 4 > len(call):
                raise SevenZipError("BCJ2 call stream exhausted")
            src = int.from_bytes(call[cp:cp + 4], "big")
            cp += 4
        else:
            if jp + 4 > len(jump):
                raise SevenZipError("BCJ2 jump stream exhausted")
            src = int.from_bytes(jump[jp:jp + 4], "big")
            jp += 4
        dest = (src - (len(out) + 4)) & 0xFFFFFFFF
        out += struct.pack("<I", dest)
        prev = dest >> 24
    if len(out) < size:
        raise SevenZipError(f"BCJ2 produced {len(out)} of {size} bytes")
    return bytes(out[:size])


_CAND = re.compile(rb"[\xe8\xe9\x80-\x8f]")


def aes_key(password: str, salt: bytes, cycles_power: int) -> bytes:
    pw = password.encode("utf-16-le")
    if cycles_power == 0x3F:
        return (salt + pw + bytes(32))[:32]
    h = hashlib.sha256()
    base = salt + pw
    for i in range(1 << cycles_power):
        h.update(base)
        h.update(i.to_bytes(8, "little"))
    return h.digest()


def aes_props(props: bytes) -> tuple:
    if not props:
        raise SevenZipError("7zAES without properties")
    b0 = props[0]
    power = b0 & 0x3F
    if b0 & 0xC0 == 0:
        return power, b"", bytes(16)
    if len(props) < 2:
        raise SevenZipError("7zAES properties truncated")
    b1 = props[1]
    ssize = ((b0 >> 7) & 1) + (b1 >> 4)
    isize = ((b0 >> 6) & 1) + (b1 & 0x0F)
    if 2 + ssize + isize > len(props):
        raise SevenZipError("7zAES properties truncated")
    salt = props[2:2 + ssize]
    iv = props[2 + ssize:2 + ssize + isize]
    return power, salt, iv + bytes(16 - len(iv))


class _KeyCache:
    def __init__(self):
        self.keys = {}

    def get(self, pw, salt, power):
        k = (pw, salt, power)
        if k not in self.keys:
            if power > 24:
                raise Unsupported(f"7zAES key derivation with 2^{power} rounds refused (limit 2^24)")
            self.keys[k] = aes_key(pw, salt, power)
        return self.keys[k]


def _run_coder(c: dict, inputs: list, size: int, ctx: dict) -> bytes:
    mid = c["method_id"]
    data = inputs[0] if inputs else b""
    if mid == "00":
        if len(data) < size:
            raise SevenZipError(f"stored stream has {len(data)} of {size} bytes")
        return bytes(data[:size])
    if mid in ("030101", "21"):
        return _raw_lzma(data, [_lzma_filter(c)], size)
    if mid in LZMA_FILTERS or mid == "03":
        return _raw_lzma(_stored_lzma2(data), [_simple_filter(c), {"id": lzma.FILTER_LZMA2}], size)
    if mid == "0a":
        start = struct.unpack_from("<I", c["props"])[0] if len(c["props"]) >= 4 else 0
        return _arm64(data, start)[:size]
    if mid == "0303011b":
        if len(inputs) != 4:
            raise SevenZipError("BCJ2 needs 4 input streams")
        return _bcj2_core(*inputs, size)
    if mid == "040108":
        d = zlib.decompressobj(-15)
        try:
            out = d.decompress(data, size)
        except zlib.error as ex:
            raise SevenZipError(f"Deflate data error: {ex}") from None
        if len(out) != size:
            raise SevenZipError(f"Deflate decoded {len(out)} of {size} bytes")
        return out
    if mid == "040109":
        from ..inflate64 import Inflate64Error, inflate64
        try:
            out = inflate64(data, size)
        except Inflate64Error as ex:
            raise SevenZipError(f"Deflate64 data error: {ex}") from None
        if len(out) != size:
            raise SevenZipError(f"Deflate64 decoded {len(out)} of {size} bytes")
        return out
    if mid == "030401":
        from ..ppmd7 import PpmdError, decode_7z
        pr = c.get("props") or b""
        if len(pr) < 5:
            raise SevenZipError("PPMd coder properties too short")
        order, mem = pr[0], struct.unpack_from("<I", pr, 1)[0]
        if mem > 256 << 20:
            raise Unsupported(f"PPMd model memory {mem >> 20} MB refused (limit 256 MB)")
        try:
            return decode_7z(data, order, mem, size)
        except (PpmdError, IndexError, ZeroDivisionError, struct.error) as ex:
            raise SevenZipError(f"PPMd data error: {ex}") from None
    if mid == "040202":
        out = bytearray()
        rest = data
        try:
            while rest and len(out) < size:  # 7-Zip's multithreaded BZip2 writes several streams
                dec = bz2.BZ2Decompressor()
                out += dec.decompress(rest, size - len(out))
                if not dec.eof:
                    break
                rest = dec.unused_data
        except OSError as ex:
            raise SevenZipError(f"BZip2 data error: {ex}") from None
        if len(out) != size:
            raise SevenZipError(f"BZip2 decoded {len(out)} of {size} bytes")
        return bytes(out)
    if mid == "04f71101":
        from .. import zstd
        out = zstd.decompress(data, max_output=size)
        return out[:size]
    if mid == "04f71102":
        from .. import brotli
        out = brotli.decompress(data, max_output=size)
        return out[:size]
    if mid == "06f10701":
        from .. import aes
        power, salt, iv = aes_props(c["props"])
        pws = ctx["passwords"]
        if not pws:
            raise NeedPassword("encrypted (7zAES); no password given")
        if len(data) % 16:
            raise SevenZipError("7zAES data is not a multiple of 16 bytes")
        pw = ctx.get("password_ok")
        pw = pw if pw is not None else pws[0]
        ctx["aes_used"] = pw
        return aes.cbc_decrypt(ctx["keys"].get(pw, salt, power), iv, bytes(data))[:size]
    raise Unsupported(f"method {c['method']} not supported")


def decode_folder(f: dict, packs: list, ctx: dict) -> bytes:
    """Decode a folder's main output. ``packs``: the folder's packed streams in order."""
    by_in = {pi: packs[k] for k, pi in enumerate(f["packed_streams"])}
    bind_in = {i: o for i, o in f["bind_pairs"]}
    cache = {}

    def coder_of_out(o):
        for c in f["coders"]:
            if c["out_base"] <= o < c["out_base"] + c["num_out"]:
                return c
        raise SevenZipError(f"no coder owns output stream {o}")

    def out(o, depth=0):
        if depth > MAX_CODERS:
            raise SevenZipError("coder graph loops")
        if o in cache:
            return cache[o]
        c = coder_of_out(o)
        if c["num_out"] != 1:
            raise Unsupported("coders with several outputs are not supported")
        ins = []
        for k in range(c["num_in"]):
            i = c["in_base"] + k
            if i in by_in:
                ins.append(by_in[i])
            elif i in bind_in:
                ins.append(out(bind_in[i], depth + 1))
            else:
                raise SevenZipError(f"input stream {i} is neither packed nor bound")
        size = f["unpack_sizes"][o]
        if size > ctx["cap"]:
            raise budget_error(size, ctx["cap"])
        res = _run_coder(c, ins, size, ctx)
        cache[o] = res
        return res
    return out(_main_out(f))


class BudgetHit(SevenZipError):
    pass


def budget_error(size, cap):
    return BudgetHit(f"folder stream of {size} bytes is above the decompression budget ({cap} bytes left)")


def _decode_checked(f: dict, packs: list, ctx: dict, check_crc=None) -> bytes:
    """decode_folder, trying each given password for 7zAES folders (accepted when the decode + CRC succeed)."""
    has_aes = any(c["method_id"] == "06f10701" for c in f["coders"])
    if not has_aes or ctx.get("password_ok") is not None or len(ctx["passwords"]) <= 1:
        try:
            out = decode_folder(f, packs, ctx)
        except (NeedPassword, Unsupported, BudgetHit):
            raise
        except (SevenZipError, ValueError, lzma.LZMAError, EOFError, OSError) as ex:
            if has_aes and ctx.get("password_ok") is None:
                raise SevenZipError(f"wrong password (decrypted data does not decode: {ex})") from None
            raise
        if has_aes:
            if check_crc is not None and not check_crc(out):
                raise SevenZipError("wrong password (decrypted data fails its CRC)") if ctx.get("password_ok") is None \
                    else SevenZipError("CRC mismatch")
            ctx["password_ok"] = ctx.get("aes_used")
        return out
    last = None
    for pw in ctx["passwords"]:
        sub = dict(ctx, passwords=[pw])
        try:
            out = decode_folder(f, packs, sub)
        except (SevenZipError, ValueError) as ex:
            last = ex
            continue
        if check_crc is None or check_crc(out):
            ctx["password_ok"] = pw
            return out
        last = SevenZipError("wrong password (decrypted data fails its CRC)")
    raise last or SevenZipError("no password worked")


def _coder_view(c: dict) -> dict:
    v = {"method": c["method"], "method_id": c["method_id"]}
    if c["num_in"] != 1 or c["num_out"] != 1:
        v["streams_in"], v["streams_out"] = c["num_in"], c["num_out"]
    pr = c["props"]
    mid = c["method_id"]
    try:
        if mid == "030101" and len(pr) >= 5:
            d = pr[0]
            v["props"] = {"lc": d % 9, "lp": (d // 9) % 5, "pb": d // 45, "dict_size": struct.unpack_from("<I", pr, 1)[0]}
        elif mid == "21" and pr:
            v["props"] = {"dict_size": _lzma2_dict(pr[0])}
        elif mid == "03" and pr:
            v["props"] = {"distance": pr[0] + 1}
        elif mid == "06f10701":
            power, salt, iv = aes_props(pr)
            v["props"] = {"key_rounds": f"2^{power}", "salt_hex": salt.hex(), "iv_hex": iv.hex()}
        elif mid == "030401" and len(pr) >= 5:
            v["props"] = {"order": pr[0], "mem_size": struct.unpack_from("<I", pr, 1)[0]}
        elif pr:
            v["props_hex"] = pr.hex()
    except (SevenZipError, struct.error):
        v["props_hex"] = pr.hex()
    return v


def method_string(f: dict) -> str:
    return " + ".join(_short(c) for c in f["coders"])


def _short(c):
    v = _coder_view(c)
    p = v.get("props") or {}
    if "dict_size" in p:
        ds = p["dict_size"]
        for unit, sh in (("g", 30), ("m", 20), ("k", 10)):
            if ds >= (1 << sh) and ds % (1 << sh) == 0:
                return f"{c['method']}:{ds >> sh}{unit}"
        return f"{c['method']}:{ds}"
    return c["method"]


def attr_view(a):
    if a is None:
        return None
    v = {"value": f"0x{a:08x}", "flags": [n for b, n in ATTR_NAMES if a & b]}
    if a & 0x8000:
        mode = a >> 16
        v["unix_mode"] = oct(mode)
    return v


# ------------------------------------------------------------------ converter

def _volumes(path: str, have: int, need: int) -> list:
    """Multi-volume archive (name.7z.001, .002, ...): the volume files next to the first one, in order, while they
    are needed to reach ``need`` bytes. [] when ``path`` is not a first volume or the next volume is missing."""
    m = re.search(r"\.(0*1)$", path)
    if not m or "!/" in path or not os.path.isfile(path):
        return []
    width = len(m.group(1))
    stem = path[:m.start()]
    vols = [path]
    total = have
    k = 2
    while total < need:
        v = f"{stem}.{k:0{width}d}"
        if not os.path.isfile(v):
            return []
        vols.append(v)
        total += os.path.getsize(v)
        k += 1
        if k > 100000:
            return []
    return vols


@register
class SevenZipConverter:
    id = "7z"
    name = "7-Zip archive (.7z)"
    extensions = (".7z",)
    description = ("Signature header with CRCs, plain / packed / encrypted header, folders with coder graphs (LZMA, "
                   "LZMA2, BCJ, BCJ2, ARM64, Delta, Deflate, Deflate64, PPMd, BZip2, zstd, Brotli, 7zAES with --password), every file "
                   "record (name, size, times, attributes) and a fully converted child per file with its CRC32 checked.")

    def sniff(self, head, path):
        return 0.96 if head[:6] == SIG else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        ctx = {"passwords": [p for p in (getattr(opts, "passwords", ()) or ()) if p], "keys": _KeyCache(),
               "cap": budget.inflate_cap()}
        if len(data) < 32 or data[:6] != SIG:
            rep.errors.append({"converter": self.id, "error": "no 7z signature header"})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        sh_crc, = struct.unpack_from("<I", data, 8)
        nho, nhs, nhc = struct.unpack_from("<QQI", data, 12)
        sig = {"version": f"{data[6]}.{data[7]}", "start_header_crc": f"{sh_crc:08x}",
               "start_header_crc_ok": zlib.crc32(data[12:32]) == sh_crc, "next_header_offset": nho,
               "next_header_size": nhs, "next_header_crc": f"{nhc:08x}"}
        if not sig["start_header_crc_ok"]:
            rep.warn("7z start header CRC mismatch")
        if data[6] != 0:
            rep.warn(f"7z major version {data[6]} (only 0.x is documented)")
        rep.data = {"signature_header": sig}
        hstart = 32 + nho
        if nhs == 0:
            rep.data["empty_archive"] = True
            rep.summary = {"container": "7z", "files": 0, "version": sig["version"]}
            if len(data) > 32:
                rep.unparsed.append(Blob(data[32:], 32, "bytes after an empty 7z archive"))
            return rep
        if hstart + nhs > len(data):
            vols = _volumes(path, len(data), hstart + nhs)
            if vols:
                parts = [data]
                for v in vols[1:]:
                    with open(v, "rb") as fh:
                        parts.append(fh.read())
                data = b"".join(parts)
                rep.data["volumes"] = [{"name": os.path.basename(v), "size": len(b)} for v, b in zip(vols, parts)]
        if hstart + nhs > len(data):
            rep.errors.append({"converter": self.id, "error": f"next header at {hstart} (+{nhs}) is past the end of "
                                                              f"the file ({len(data)} bytes): truncated or a multi-volume part"})
            rep.unparsed.append(Blob(data[32:], 32, "7z body (header missing)"))
            rep.summary = {"container": "7z", "version": sig["version"], "truncated": True}
            return rep
        hraw = data[hstart:hstart + nhs]
        sig["next_header_crc_ok"] = zlib.crc32(hraw) == nhc
        if not sig["next_header_crc_ok"]:
            rep.warn("7z next header CRC mismatch")
        encoded = []
        header = None
        hbytes = hraw
        try:
            for _ in range(4):
                if hbytes[:1] == bytes((K_ENCODED_HEADER,)):
                    r = _R(hbytes, 1)
                    si = _streams_info(r)
                    if not si["folders"]:
                        raise SevenZipError("encoded header without folders")
                    f = si["folders"][0]
                    pos = 32 + si["pack"]["pack_pos"]
                    packs = []
                    for s in si["pack"]["sizes"][:len(f["packed_streams"])]:
                        packs.append(data[pos:pos + s])
                        pos += s
                    enc = {"pack_pos": si["pack"]["pack_pos"], "packed_size": sum(si["pack"]["sizes"]),
                           "unpacked_size": f["unpack_size"], "methods": method_string(f),
                           "coders": [_coder_view(c) for c in f["coders"]],
                           "crc": f"{f['crc']:08x}" if f["crc"] is not None else None}
                    crc = f["crc"]
                    hbytes = _decode_checked(f, packs, ctx,
                                             (lambda b, c=crc: zlib.crc32(b) == c) if crc is not None else None)
                    if crc is not None:
                        enc["crc_ok"] = zlib.crc32(hbytes) == crc
                        if not enc["crc_ok"]:
                            rep.warn("decoded 7z header CRC mismatch")
                    if any(c["method_id"] == "06f10701" for c in f["coders"]):
                        enc["encrypted"] = True
                    encoded.append(enc)
                    continue
                header = parse_header(hbytes)
                break
            else:
                raise SevenZipError("header encoded more than 4 times")
        except NeedPassword:
            rep.data["encoded_header"] = encoded or None
            rep.data["password"] = "not given"
            rep.warn("the 7z header is encrypted (file names too); give the password with --password")
            rep.summary = {"container": "7z", "version": sig["version"], "header_encrypted": True, "password": "not given"}
            rep.unparsed.append(Blob(data[32:], 32, "encrypted 7z archive body"))
            return rep
        except (SevenZipError, struct.error, IndexError, lzma.LZMAError, ValueError) as ex:
            msg = str(ex)
            if encoded or hraw[:1] == bytes((K_ENCODED_HEADER,)):
                rep.data["encoded_header"] = encoded or None
            if "password" in msg:
                rep.data["password"] = "wrong"
                rep.summary = {"container": "7z", "version": sig["version"], "header_encrypted": True, "password": "wrong"}
            rep.errors.append({"converter": self.id, "error": f"7z header: {msg}"})
            rep.unparsed.append(Blob(data[32:], 32, "7z archive body (header undecodable)"))
            return rep
        if encoded:
            rep.data["encoded_header"] = encoded
        self._body(rep, data, path, opts, header, ctx, sig, hstart, nhs, bool(encoded and encoded[-1].get("encrypted")))
        return rep

    def _body(self, rep, data, path, opts, h, ctx, sig, hstart, nhs, header_encrypted):
        main = h["main"] or {"pack": {"pack_pos": 0, "sizes": [], "crcs": []}, "folders": [], "substreams": []}
        files = h["files"]
        folders = main["folders"]
        pack = main["pack"]
        # pack stream offsets
        pos = 32 + pack["pack_pos"]
        pack_off = []
        for s in pack["sizes"]:
            pack_off.append(pos)
            pos += s
        packed_end = pos
        if packed_end > hstart:
            rep.warn("pack streams overlap the header / run past it")
        # which pack streams belong to which folder
        fi_pack = []
        k = 0
        for f in folders:
            n = len(f["packed_streams"])
            fi_pack.append(list(range(k, k + n)))
            k += n
        subs = main["substreams"] or []
        # files with streams -> substreams, in order
        si = 0
        for f in files:
            if f["has_stream"]:
                if si < len(subs):
                    f["_sub"] = si
                    f["size"] = subs[si]["size"]
                    f["folder"] = subs[si]["folder"]
                si += 1
            else:
                f["size"] = 0
        if si != len(subs):
            rep.warn(f"{si} file stream(s) but {len(subs)} sub-stream(s) in the header")
        # folder offsets inside the unpacked folder data
        sub_off = []
        last_f, acc = None, 0
        for s in subs:
            if s["folder"] != last_f:
                last_f, acc = s["folder"], 0
            sub_off.append(acc)
            acc += s["size"]
        folder_views = []
        any_aes = False
        decoded = {}
        problems = []
        max_children = MAX_CHILD_FILES
        for i, f in enumerate(folders):
            pk = [data[pack_off[j]:pack_off[j] + pack["sizes"][j]] if j < len(pack_off) else b"" for j in fi_pack[i]]
            fv = {"index": i, "methods": method_string(f), "coders": [_coder_view(c) for c in f["coders"]],
                  "unpack_size": f["unpack_size"], "packed_size": sum(len(p) for p in pk),
                  "pack_streams": [{"index": j, "offset": pack_off[j] if j < len(pack_off) else None,
                                    "size": pack["sizes"][j] if j < len(pack["sizes"]) else None,
                                    "crc": (f"{pack['crcs'][j]:08x}" if j < len(pack["crcs"]) and pack["crcs"][j] is not None else None)}
                                   for j in fi_pack[i]],
                  "files": sum(1 for s in subs if s["folder"] == i)}
            if len(f["coders"]) > 1:
                fv["bind_pairs"] = [{"in": a, "out": b} for a, b in f["bind_pairs"]]
                fv["packed_in_streams"] = f["packed_streams"]
            if f["crc"] is not None:
                fv["crc"] = f"{f['crc']:08x}"
            if any(c["method_id"] == "06f10701" for c in f["coders"]):
                fv["encrypted"] = True
                any_aes = True
            for j in fi_pack[i]:
                if j < len(pack["crcs"]) and pack["crcs"][j] is not None and j < len(pack_off):
                    if zlib.crc32(data[pack_off[j]:pack_off[j] + pack["sizes"][j]]) != pack["crcs"][j]:
                        problems.append(f"folder {i}: pack stream {j} CRC mismatch")
            if any(len(p) < (pack["sizes"][j] if j < len(pack["sizes"]) else 0) for p, j in zip(pk, fi_pack[i])):
                fv["error"] = "pack stream truncated (file ends early)"
                rep.errors.append({"converter": self.id, "error": f"7z folder {i}: {fv['error']}"})
                folder_views.append(fv)
                continue
            ctx["cap"] = budget.inflate_cap(floor=f["unpack_size"])
            fsubs = [(n, s) for n, s in enumerate(subs) if s["folder"] == i]
            crc_check = None
            if f["crc"] is not None:
                crc_check = (lambda b, c=f["crc"]: zlib.crc32(b) == c)
            elif fsubs and fsubs[0][1]["crc"] is not None:
                n0, s0 = fsubs[0]
                crc_check = (lambda b, o=sub_off[n0], sz=s0["size"], c=s0["crc"]: zlib.crc32(b[o:o + sz]) == c)
            try:
                out = _decode_checked(f, pk, ctx, crc_check)
                budget.charge(len(out))
                decoded[i] = out
                if f["crc"] is not None:
                    fv["crc_ok"] = zlib.crc32(out) == f["crc"]
                    if not fv["crc_ok"]:
                        problems.append(f"folder {i}: CRC mismatch")
            except BudgetHit as ex:
                budget.note(rep, "decompressed bytes per stream / per conversion", ctx["cap"], folder=i,
                            kept="folder packed data kept raw")
                fv["error"] = str(ex)
            except NeedPassword as ex:
                fv["error"] = str(ex)
            except Unsupported as ex:
                fv["error"] = str(ex)
                rep.warn(f"7z folder {i}: {ex}; its {fv['files']} file(s) kept as packed bytes")
            except (SevenZipError, ValueError, lzma.LZMAError, EOFError, OSError, struct.error, IndexError) as ex:
                fv["error"] = str(ex)
                rep.errors.append({"converter": self.id, "error": f"7z folder {i}: {ex}"})
            if fv.get("error"):
                for p, j in zip(pk, fi_pack[i]):
                    rep.unparsed.append(Blob(p, pack_off[j] if j < len(pack_off) else None,
                                             f"7z folder {i} pack stream {j} (not decoded)"))
            folder_views.append(fv)
        if any_aes or header_encrypted:
            pw = "ok" if ctx.get("password_ok") is not None else ("wrong" if ctx["passwords"] else "not given")
            rep.data["password"] = pw
            if pw == "not given":
                rep.warn("encrypted 7z folders (7zAES); give the password with --password")
            elif pw == "wrong":
                rep.warn("none of the given passwords decrypts the 7z data")
        # files
        entries = []
        nchild = 0
        crc_bad = 0
        for idx, f in enumerate(files):
            e = {"index": idx, "name": f.get("name"), "type": "directory" if f["is_dir"] else ("anti-item" if f.get("anti") else "file"),
                 "size": f.get("size", 0)}
            if "folder" in f:
                e["folder"] = f["folder"]
            for key in ("mtime", "ctime", "atime"):
                if key in f:
                    e[key] = _filetime(f[key])
            if "attributes" in f:
                e["attributes"] = attr_view(f["attributes"])
            if "start_pos" in f:
                e["start_pos"] = f["start_pos"]
            body = None
            if f["has_stream"] and "_sub" in f:
                s = subs[f["_sub"]]
                if s["crc"] is not None:
                    e["crc32"] = f"{s['crc']:08x}"
                if s["folder"] in decoded:
                    off = sub_off[f["_sub"]]
                    body = decoded[s["folder"]][off:off + s["size"]]
                    if s["crc"] is not None:
                        e["crc_ok"] = zlib.crc32(body) == s["crc"]
                        if not e["crc_ok"]:
                            crc_bad += 1
                else:
                    e["decoded"] = False
            elif not f["has_stream"] and not f["is_dir"] and not f.get("anti"):
                body = b""
            if body is not None and nchild < max_children:
                e["child"] = len(rep.children)
                child = convert_child(body, f"{path}!/{f.get('name') or f'file{idx}'}", opts)
                e["detected"] = child.format_id
                rep.children.append(child)
                nchild += 1
            elif body is not None:
                e["child"] = None
            entries.append(e)
        if nchild >= max_children and len(files) > max_children:
            rep.warn(f"only the first {max_children} files converted as children")
        for pr in problems[:20]:
            rep.warn(pr)
        if crc_bad:
            rep.warn(f"{crc_bad} file(s) fail their CRC32")
        if h["unknown_file_properties"]:
            rep.data["unknown_file_properties"] = h["unknown_file_properties"]
        if h["archive_properties"]:
            rep.data["archive_properties"] = h["archive_properties"]
        if h["additional_streams"]:
            rep.data["additional_streams"] = {"folders": len(h["additional_streams"]["folders"])}
            rep.warn("7z additional streams (external data) are listed but not used")
        rep.data["folders"] = folder_views
        rep.data["files"] = entries
        # byte accounting: anything not covered by signature, pack streams and header
        covered = [(32, packed_end)] + [(32 + e["pack_pos"], 32 + e["pack_pos"] + e["packed_size"])
                                        for e in rep.data.get("encoded_header") or []]
        p = 32
        for a, b in sorted(covered):
            if a > p and p < hstart:
                rep.unparsed.append(Blob(data[p:min(a, hstart)], p, "bytes between the pack streams and the header"))
            p = max(p, b)
        if p < hstart:
            rep.unparsed.append(Blob(data[p:hstart], p, "bytes between the pack streams and the header"))
        tail = hstart + nhs
        if tail < len(data):
            extra = data[tail:]
            rep.warn(f"{len(extra)} byte(s) after the 7z header")
            rep.unparsed.append(Blob(extra, tail, "bytes after the 7z archive"))
        nfiles = sum(1 for e in entries if e["type"] == "file")
        methods = sorted({fv["methods"] for fv in folder_views})
        solid = any(fv["files"] > 1 for fv in folder_views)
        rep.summary = {"container": "7z", "version": sig["version"], "files": nfiles,
                       "directories": sum(1 for e in entries if e["type"] == "directory"),
                       "folders": len(folders), "solid": solid, "methods": methods,
                       "unpacked_bytes": sum(e["size"] for e in entries),
                       "packed_bytes": sum(pack["sizes"]), "header_packed": bool(rep.data.get("encoded_header")),
                       "header_encrypted": header_encrypted}
        if "password" in rep.data:
            rep.summary["password"] = rep.data["password"]
        if crc_bad:
            rep.summary["crc_failures"] = crc_bad
        rows = [{"name": e["name"], "type": e["type"], "size": e["size"], "mtime": e.get("mtime"),
                 "crc32": e.get("crc32"), "crc_ok": e.get("crc_ok"), "folder": e.get("folder"),
                 "detected": e.get("detected")} for e in entries]
        rep.markdown_sections.append(("Files", table(rows, opts)))
        frows = [{"folder": fv["index"], "methods": fv["methods"], "packed": fv["packed_size"],
                  "unpacked": fv["unpack_size"], "files": fv["files"], "crc_ok": fv.get("crc_ok"),
                  "error": fv.get("error")} for fv in folder_views]
        if frows:
            rep.markdown_sections.append(("Folders", table(frows, opts)))
