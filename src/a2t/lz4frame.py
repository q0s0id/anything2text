"""LZ4 frame format (magic 04 22 4D 18) decoder, stdlib only: frame descriptor (+ xxHash32 header checksum),
linked / independent blocks, uncompressed blocks, block + content checksums, skippable frames.
``walk`` only measures a frame (block-size walk, no decompression) - used by the binary carver.

Legacy frames (magic 02 21 4C 18, ``lz4 -l``, Linux kernel / initramfs LZ4): a magic, then independent blocks of
<= 8 MiB output each, every block preceded by its LE32 compressed size; no end mark — the stream ends at EOF, at a
size word that cannot be a block (> LZ4_compressBound(8 MiB), e.g. the kernel's appended uncompressed-size word) or
where another legacy magic starts a new frame (``decompress_legacy`` / ``walk_legacy``)."""
from __future__ import annotations

import struct

MAGIC = b"\x04\x22\x4d\x18"
P1, P2, P3, P4, P5 = 2654435761, 2246822519, 3266489917, 668265263, 374761393
M32 = 0xFFFFFFFF
MAX_CHECKSUM_VERIFY = 8 << 20
LEGACY_MAGIC = b"\x02\x21\x4c\x18"
LEGACY_BLOCK = 8 << 20
LEGACY_BOUND = LEGACY_BLOCK + LEGACY_BLOCK // 255 + 16  # LZ4_compressBound(8 MiB)


class Lz4FrameError(ValueError):
    pass


def _rotl(x, r):
    return ((x << r) | (x >> (32 - r))) & M32


def xxh32(b: bytes, seed: int = 0) -> int:
    n = len(b)
    p = 0
    if n >= 16:
        v1, v2, v3, v4 = (seed + P1 + P2) & M32, (seed + P2) & M32, seed & M32, (seed - P1) & M32
        lim = n - 16
        while p <= lim:
            a, b2, c, d = struct.unpack_from("<4I", b, p)
            v1 = _rotl((v1 + a * P2) & M32, 13) * P1 & M32
            v2 = _rotl((v2 + b2 * P2) & M32, 13) * P1 & M32
            v3 = _rotl((v3 + c * P2) & M32, 13) * P1 & M32
            v4 = _rotl((v4 + d * P2) & M32, 13) * P1 & M32
            p += 16
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & M32
    else:
        h = (seed + P5) & M32
    h = (h + n) & M32
    while p + 4 <= n:
        h = _rotl((h + struct.unpack_from("<I", b, p)[0] * P3) & M32, 17) * P4 & M32
        p += 4
    while p < n:
        h = _rotl((h + b[p] * P5) & M32, 11) * P1 & M32
        p += 1
    h ^= h >> 15
    h = h * P2 & M32
    h ^= h >> 13
    h = h * P3 & M32
    h ^= h >> 16
    return h


def _block(src: bytes, out: bytearray, limit: int):
    """Decode one LZ4 block appending to ``out`` (which holds the history for linked blocks)."""
    ip, n = 0, len(src)
    start = len(out)
    while ip < n:
        token = src[ip]
        ip += 1
        lit = token >> 4
        if lit == 15:
            while True:
                if ip >= n:
                    raise Lz4FrameError("literal length truncated")
                c = src[ip]
                ip += 1
                lit += c
                if c != 255:
                    break
        if ip + lit > n:
            raise Lz4FrameError("literals run past the block")
        out += src[ip:ip + lit]
        ip += lit
        if ip == n:
            break
        if ip + 2 > n:
            raise Lz4FrameError("match offset truncated")
        off = src[ip] | src[ip + 1] << 8
        ip += 2
        if off == 0 or off > len(out):
            raise Lz4FrameError(f"invalid match offset {off}")
        ml = token & 15
        if ml == 15:
            while True:
                if ip >= n:
                    raise Lz4FrameError("match length truncated")
                c = src[ip]
                ip += 1
                ml += c
                if c != 255:
                    break
        ml += 4
        s = len(out) - off
        if ml <= off:
            out += out[s:s + ml]
        else:  # overlapping copy: the last ``off`` bytes repeat
            chunk = out[s:s + off]
            q, r = divmod(ml, off)
            out += chunk * q + chunk[:r]
        if len(out) - start > limit:
            raise Lz4FrameError("block larger than its maximum size")


def _descriptor(d: bytes, o: int):
    if d[o:o + 4] != MAGIC:
        raise Lz4FrameError("not an LZ4 frame")
    if o + 7 > len(d):
        raise Lz4FrameError("frame descriptor truncated")
    flg, bd = d[o + 4], d[o + 5]
    if flg >> 6 != 1 or flg & 2 or bd & 0x8F or not 4 <= (bd >> 4) & 7 <= 7:
        raise Lz4FrameError("bad frame descriptor")
    p = o + 6
    info = {"block_independence": bool(flg & 0x20), "block_checksum": bool(flg & 0x10),
            "content_checksum": bool(flg & 4), "block_max_size": 1 << (2 * ((bd >> 4) & 7) + 8)}
    if flg & 8:
        info["content_size"] = struct.unpack_from("<Q", d, p)[0]
        p += 8
    if flg & 1:
        info["dict_id"] = struct.unpack_from("<I", d, p)[0]
        p += 4
    if p >= len(d):
        raise Lz4FrameError("frame descriptor truncated")
    if d[p] != (xxh32(d[o + 4:p]) >> 8) & 0xFF:
        raise Lz4FrameError("frame descriptor checksum mismatch")
    return info, p + 1


def walk(d: bytes, o: int = 0):
    """-> (frame length, info) without decompressing."""
    info, p = _descriptor(d, o)
    bmax, bcs = info["block_max_size"], 4 if info["block_checksum"] else 0
    blocks = 0
    while True:
        if p + 4 > len(d):
            raise Lz4FrameError("block header truncated")
        sz = struct.unpack_from("<I", d, p)[0]
        p += 4
        if sz == 0:
            break
        ln = sz & 0x7FFFFFFF
        if ln > bmax:
            raise Lz4FrameError("block larger than the maximum block size")
        p += ln + bcs
        blocks += 1
        if p > len(d):
            raise Lz4FrameError("block runs past the data")
    if info["content_checksum"]:
        p += 4
        if p > len(d):
            raise Lz4FrameError("content checksum truncated")
    info["blocks"] = blocks
    return p - o, info


def decompress(d: bytes, max_out: int | None = None):
    """All concatenated frames (skippable frames skipped). -> (bytes, frames info list, consumed, truncated)."""
    out = bytearray()
    frames = []
    p = 0
    truncated = False
    while p + 4 <= len(d):
        m = struct.unpack_from("<I", d, p)[0]
        if m & 0xFFFFFFF0 == 0x184D2A50:
            sz = struct.unpack_from("<I", d, p + 4)[0]
            frames.append({"skippable": True, "offset": p, "size": sz})
            p += 8 + sz
            continue
        if d[p:p + 4] != MAGIC:
            break
        info, q = _descriptor(d, p)
        info["offset"] = p
        fstart = len(out)
        bmax, bcs = info["block_max_size"], info["block_checksum"]
        blocks = 0
        while True:
            sz = struct.unpack_from("<I", d, q)[0]
            q += 4
            if sz == 0:
                break
            ln = sz & 0x7FFFFFFF
            if ln > bmax or q + ln > len(d):
                raise Lz4FrameError("bad block size")
            blk = d[q:q + ln]
            q += ln
            if bcs:
                if struct.unpack_from("<I", d, q)[0] != xxh32(blk):
                    raise Lz4FrameError(f"block {blocks} checksum mismatch")
                q += 4
            if sz & 0x80000000:
                out += blk
            elif info["block_independence"]:
                tmp = bytearray()
                _block(blk, tmp, bmax)
                out += tmp
            else:
                hist = max(fstart, len(out) - 65536)
                tmp = bytearray(out[hist:])
                h = len(tmp)
                _block(blk, tmp, bmax)
                out += tmp[h:]
            blocks += 1
            if max_out is not None and len(out) > max_out:
                truncated = True
                break
        info["blocks"] = blocks
        if truncated:
            frames.append(info)
            break
        if info["content_checksum"]:
            want = struct.unpack_from("<I", d, q)[0]
            q += 4
            if len(out) - fstart <= MAX_CHECKSUM_VERIFY:
                info["content_checksum_ok"] = want == xxh32(bytes(out[fstart:]))
        if "content_size" in info and info["content_size"] != len(out) - fstart:
            raise Lz4FrameError(f"content size {info['content_size']} != decoded {len(out) - fstart}")
        frames.append(info)
        p = q
    if not frames:
        raise Lz4FrameError("no LZ4 frame")
    return bytes(out[:max_out] if truncated else out), frames, p, truncated


def _legacy_blocks(d: bytes, o: int):
    """Yield (block offset, compressed size) of every legacy frame starting at ``o`` (frames may be concatenated)
    and finally ("end", end offset)."""
    if d[o:o + 4] != LEGACY_MAGIC:
        raise Lz4FrameError("not an LZ4 legacy frame")
    p = o + 4
    while p + 4 <= len(d):
        sz = struct.unpack_from("<I", d, p)[0]
        if d[p:p + 4] == LEGACY_MAGIC:
            p += 4
            yield ("frame", p)
            continue
        if sz == 0 or sz > LEGACY_BOUND or p + 4 + sz > len(d):
            break
        yield (p + 4, sz)
        p += 4 + sz
    yield ("end", p)


def walk_legacy(d: bytes, o: int = 0):
    """-> (length, info) of the legacy stream at ``o`` (block walk, no decompression)."""
    blocks = frames = 0
    end = o
    for a, b in _legacy_blocks(d, o):
        if a == "end":
            end = b
        elif a == "frame":
            frames += 1
        else:
            blocks += 1
    if not blocks:
        raise Lz4FrameError("LZ4 legacy frame without blocks")
    return end - o, {"legacy": True, "blocks": blocks, "frames": frames + 1, "block_max_size": LEGACY_BLOCK}


def decompress_legacy(d: bytes, max_out: int | None = None):
    """-> (bytes, info, consumed, truncated). Every block is independent (no history across blocks)."""
    out = bytearray()
    info = {"legacy": True, "offset": 0, "blocks": 0, "frames": 1, "block_max_size": LEGACY_BLOCK, "short_blocks": []}
    end = 4
    truncated = False
    for a, b in _legacy_blocks(d, 0):
        if a == "end":
            end = b
            break
        if a == "frame":
            info["frames"] += 1
            continue
        tmp = bytearray()
        _block(d[a:a + b], tmp, LEGACY_BLOCK)
        if len(tmp) < LEGACY_BLOCK:
            info["short_blocks"].append(info["blocks"])  # only the last block of a frame should be short
        out += tmp
        info["blocks"] += 1
        if max_out is not None and len(out) > max_out:
            truncated = True
            end = a + b
            break
    if not info["blocks"]:
        raise Lz4FrameError("LZ4 legacy frame without blocks")
    if not info["short_blocks"]:
        del info["short_blocks"]
    return bytes(out[:max_out] if truncated else out), info, end, truncated
