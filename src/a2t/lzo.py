"""Clean-room LZO1X decompressor (stdlib only).

Written from the publicly documented LZO1X stream format (Linux kernel Documentation/staging/lzo.rst, "LZO stream
format as understood by Linux's LZO decompressor") and from observed behaviour; no code from liblzo2 / lzop / the
kernel was copied or translated.

Stream summary (all instruction lengths/distances as in lzo.rst):

* first byte 0..17: a regular instruction; 18..21: copy 1..3 literals (state = n); 22..255: copy n = byte-17 literals
  (state 4). The kernel's "byte 17 + version" prefix is the lzo-rle variant and is *not* LZO1X (not accepted here as
  such: 17 is read as a normal instruction, which is what LZO1X producers mean by it).
* 0000xxxx: state 0 -> literal run 3+L (L = 0: 18 + 255*zero bytes + next byte); state 1..3 -> 2-byte match,
  distance (H<<2)+D+1; state 4 -> 3-byte match, distance (H<<2)+D+2049
* 0001HLLL + LE16: match 2+L (L=0: 9 + ext), distance 16384 + (H<<14) + (LE16>>2); distance 16384 = end of stream
* 001LLLLL + LE16: match 2+L (L=0: 33 + ext), distance (LE16>>2)+1
* 01LDDDSS + H: match 3+L, distance (H<<3)+D+1;  1LLDDDSS + H: match 5+L, distance (H<<3)+D+1
* the low two bits S of the last instruction byte = literals copied after the match (and the next state).

Every read and write is bounds-checked: input overrun, look-behind before the start of the output, output past
``max_out`` and a missing end marker raise ``LzoError`` (a ValueError). The loop always consumes input, so it cannot
hang; work is bounded by ``max_out`` + the input size."""
from __future__ import annotations

__all__ = ["LzoError", "decompress", "decompress_exact"]


class LzoError(ValueError):
    pass


class LzoOutputLimit(LzoError):
    """Output would pass ``max_out``; ``partial`` holds what was decoded so far."""

    def __init__(self, msg, partial=b""):
        super().__init__(msg)
        self.partial = partial


def decompress(src, max_out: int, start: int = 0, end: int | None = None):
    """Decode one LZO1X stream from ``src[start:end]``. -> (bytes, input bytes consumed including the end marker).
    Raises LzoError (LzoOutputLimit when the output passes ``max_out``)."""
    src = memoryview(src).cast("B") if not isinstance(src, (bytes, bytearray)) else src
    n = len(src) if end is None else min(end, len(src))
    ip = start
    out = bytearray()
    if max_out < 0:
        max_out = 0

    def trunc(what):
        return LzoError(f"input truncated ({what} at input offset {ip - start})")

    def over(k):
        return LzoOutputLimit(f"output would exceed {max_out} bytes (+{k} at output offset {len(out)})", bytes(out))

    def ext(ip, base):
        # base + 255 * (number of zero bytes) + first non-zero byte
        z = ip
        while z < n and src[z] == 0:
            z += 1
        if z >= n:
            raise LzoError(f"input truncated (length extension at input offset {ip - start})")
        return base + 255 * (z - ip) + src[z], z + 1

    if ip >= n:
        raise LzoError("empty input")
    state = 0
    t = src[ip]
    if t > 17:
        ip += 1
        k = t - 17
        if ip + k > n:
            raise trunc("initial literal run")
        if k > max_out:
            raise over(k)
        out += src[ip:ip + k]
        ip += k
        state = 4 if k >= 4 else k
    while True:
        if ip >= n:
            raise trunc("instruction (no end-of-stream marker)")
        t = src[ip]
        ip += 1
        if t < 16:
            if state == 0:
                if t:
                    k = t + 3
                else:
                    k, ip = ext(ip, 15)
                    k += 3
                if ip + k > n:
                    raise trunc("literal run")
                if len(out) + k > max_out:
                    raise over(k)
                out += src[ip:ip + k]
                ip += k
                state = 4
                continue
            if ip >= n:
                raise trunc("short match")
            h = src[ip]
            ip += 1
            if state == 4:
                dist, length = (h << 2) + (t >> 2) + 2049, 3
            else:
                dist, length = (h << 2) + (t >> 2) + 1, 2
            s = t & 3
        elif t < 32:
            length = t & 7
            if not length:
                length, ip = ext(ip, 7)
            length += 2
            if ip + 2 > n:
                raise trunc("far match distance")
            v = src[ip] | (src[ip + 1] << 8)
            ip += 2
            dist = 16384 + ((t & 8) << 11) + (v >> 2)
            s = v & 3
            if dist == 16384:
                return bytes(out), ip - start
        elif t < 64:
            length = t & 31
            if not length:
                length, ip = ext(ip, 31)
            length += 2
            if ip + 2 > n:
                raise trunc("match distance")
            v = src[ip] | (src[ip + 1] << 8)
            ip += 2
            dist = (v >> 2) + 1
            s = v & 3
        else:
            if ip >= n:
                raise trunc("near match")
            h = src[ip]
            ip += 1
            dist = (h << 3) + ((t >> 2) & 7) + 1
            length = 3 + ((t >> 5) & 1) if t < 128 else 5 + ((t >> 5) & 3)
            s = t & 3
        o = len(out)
        if dist > o:
            raise LzoError(f"match distance {dist} before the start of the output (output offset {o}, "
                           f"input offset {ip - start})")
        if o + length > max_out:
            raise over(length)
        p = o - dist
        if dist >= length:
            out += out[p:p + length]
        else:  # overlapping copy: the last ``dist`` bytes repeat
            chunk = out[p:o]
            q, r = divmod(length, dist)
            out += chunk * q + chunk[:r]
        if s:
            if ip + s > n:
                raise trunc("trailing literals")
            if o + length + s > max_out:
                raise over(s)
            out += src[ip:ip + s]
            ip += s
        state = s


def decompress_exact(src, size: int, max_out: int | None = None) -> bytes:
    """Decode a whole buffer that must decode to exactly ``size`` bytes with no input left over."""
    out, used = decompress(src, size if max_out is None else min(size, max_out))
    if used != len(src):
        raise LzoError(f"{len(src) - used} byte(s) after the end-of-stream marker")
    if len(out) != size:
        raise LzoError(f"decoded {len(out)} bytes, expected {size}")
    return out
