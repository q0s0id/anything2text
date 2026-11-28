"""Clean-room XPRESS Huffman ("LZ77 + Huffman") decompressor (stdlib only), as used by WIM resources (and by
Windows hibernation / prefetch / NTFS compression in other places).

Written from Microsoft's published [MS-XCA] "Xpress Compression Algorithm" specification, section 2.1-2.2 (LZ77 +
Huffman decoding pseudocode); no code from wimlib / ntfs-3g / 7-Zip / Wine was copied or translated.

Stream summary: the output is produced in 65536-byte blocks. Every block starts with a 256-byte table holding the
4-bit code lengths of the 512 symbols (low nibble = even symbol); codes are canonical (shorter first, then by symbol),
at most 15 bits. The bitstream is read as 16-bit little-endian words, most-significant bit first; extra length bytes
are taken inline from the byte stream at the current word-read position. Symbols < 256 are literals; for the others
(s - 256) the low 4 bits are the length header (15 -> +1 byte, 255 -> +2 bytes) and the high 4 bits the number of
offset bits; offset = (1 << bits) + bits read, length = header + 3.

Every read is bounds-checked; damaged input raises ``XpressError`` (a ValueError); each step produces output, so work
is bounded by ``out_size``."""
from __future__ import annotations

__all__ = ["XpressError", "decompress"]

BLOCK = 65536
_MAXBITS = 15


class XpressError(ValueError):
    pass


def _table(lens):
    """Canonical decode table: index = next 15 bits, entry = symbol << 4 | length (-1 = invalid code)."""
    tbl = [-1] * (1 << _MAXBITS)
    code = 0
    used = 0
    for ln in range(1, _MAXBITS + 1):
        for sym in range(512):
            if lens[sym] != ln:
                continue
            span = 1 << (_MAXBITS - ln)
            start = code << (_MAXBITS - ln)
            if start + span > len(tbl):
                raise XpressError("over-subscribed Huffman code lengths")
            tbl[start:start + span] = [sym << 4 | ln] * span
            code += 1
            used += 1
        code <<= 1
    if not used:
        raise XpressError("empty Huffman table")
    return tbl


def decompress(src, out_size: int) -> bytes:
    """Decode exactly ``out_size`` bytes of XPRESS Huffman data (one WIM chunk, or a whole stream)."""
    src = bytes(src)
    n = len(src)
    out = bytearray()
    ip = 0
    while len(out) < out_size:
        if ip + 256 > n:
            raise XpressError(f"Huffman table truncated at input byte {ip}")
        lens = []
        for b in src[ip:ip + 256]:
            lens.append(b & 15)
            lens.append(b >> 4)
        tbl = _table(lens)
        ip += 256
        if ip + 4 > n:
            raise XpressError("bitstream truncated")
        bits = (src[ip] | src[ip + 1] << 8) << 16 | (src[ip + 2] | src[ip + 3] << 8)
        ip += 4
        extra = 16
        bend = min(len(out) + BLOCK, out_size)

        def word():
            nonlocal ip
            if ip + 2 > n:
                if ip >= n + 4:
                    raise XpressError("bitstream truncated")
                ip += 2  # the encoder pads the stream; reading past the end yields zeros (checked above)
                return 0
            v = src[ip] | src[ip + 1] << 8
            ip += 2
            return v

        while len(out) < bend:
            e = tbl[bits >> (32 - _MAXBITS)]
            if e < 0:
                raise XpressError(f"invalid Huffman code at output position {len(out)}")
            ln = e & 15
            sym = e >> 4
            bits = (bits << ln) & 0xFFFFFFFF
            extra -= ln
            if extra < 0:
                bits |= word() << -extra
                extra += 16
            if sym < 256:
                out.append(sym)
                continue
            sym -= 256
            mlen = sym & 15
            obits = sym >> 4
            if mlen == 15:
                if ip >= n:
                    raise XpressError("match length byte truncated")
                mlen = src[ip]
                ip += 1
                if mlen == 255:
                    if ip + 2 > n:
                        raise XpressError("match length word truncated")
                    mlen = src[ip] | src[ip + 1] << 8
                    ip += 2
                    if mlen < 15:
                        raise XpressError("match length word below 15")
                    mlen -= 15
                mlen += 15
            mlen += 3
            off = (bits >> (32 - obits)) if obits else 0
            off += 1 << obits
            bits = (bits << obits) & 0xFFFFFFFF
            extra -= obits
            if extra < 0:
                bits |= word() << -extra
                extra += 16
            pos = len(out)
            if off > pos:
                raise XpressError(f"match offset {off} before the start of the output (position {pos})")
            if pos + mlen > out_size:
                mlen = out_size - pos  # the last match may only be needed partially
            p = pos - off
            if off >= mlen:
                out += out[p:p + mlen]
            else:
                chunk = out[p:pos]
                q, r = divmod(mlen, off)
                out += chunk * q + chunk[:r]
    return bytes(out[:out_size])
