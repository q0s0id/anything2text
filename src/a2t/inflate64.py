"""Deflate64 ("enhanced deflate", ZIP method 9, 7-Zip method 040109) decoder, pure Python. Same block structure as
RFC 1951 deflate with three differences: a 64 KiB window, length code 285 = base 3 + 16 extra bits, and distance codes
30 / 31 (base 32769 / 49153, 14 extra bits). Table-driven canonical Huffman decoding over an integer bit buffer."""
from __future__ import annotations

LEN_BASE = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 3]
LEN_EXTRA = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 16]
DIST_BASE = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073,
             4097, 6145, 8193, 12289, 16385, 24577, 32769, 49153]
DIST_EXTRA = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13, 14, 14]
CL_ORDER = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]


class Inflate64Error(ValueError):
    pass


def _table(lengths):
    """Canonical Huffman code lengths -> (maxbits, table): table[next maxbits input bits, LSB first] = (symbol, length),
    None for bit patterns no code covers (incomplete codes are allowed, as in zlib)."""
    maxbits = max(lengths) if lengths else 0
    if maxbits == 0:
        return 0, []
    count = [0] * (maxbits + 1)
    for L in lengths:
        if L:
            count[L] += 1
    code = 0
    nxt = [0] * (maxbits + 2)
    for b in range(1, maxbits + 1):
        code = (code + count[b - 1]) << 1
        nxt[b] = code
    size = 1 << maxbits
    tab = [None] * size
    for sym, L in enumerate(lengths):
        if not L:
            continue
        c = nxt[L]
        nxt[L] += 1
        r = int(f"{c:0{L}b}"[::-1], 2)  # LSB-first bit order
        entry = (sym, L)
        for k in range(r, size, 1 << L):
            tab[k] = entry
    return maxbits, tab


class _In:
    __slots__ = ("d", "p", "buf", "n")

    def __init__(self, d):
        self.d, self.p, self.buf, self.n = d, 0, 0, 0

    def need(self, k):
        while self.n < k:
            if self.p < len(self.d):
                self.buf |= self.d[self.p] << self.n
                self.p += 1
            elif self.p >= len(self.d) + 8:
                raise Inflate64Error("data ends early")
            else:
                self.p += 1  # zero padding past the end; the caller checks p after each symbol / block
            self.n += 8

    def bits(self, k):
        if k == 0:
            return 0
        self.need(k)
        v = self.buf & ((1 << k) - 1)
        self.buf >>= k
        self.n -= k
        return v

    def sym(self, tb):
        maxbits, tab = tb
        self.need(maxbits)
        e = tab[self.buf & ((1 << maxbits) - 1)]
        if e is None:
            raise Inflate64Error("invalid Huffman code")
        self.buf >>= e[1]
        self.n -= e[1]
        return e[0]


_FIXED = None


def _fixed():
    global _FIXED
    if _FIXED is None:
        ll = [8] * 144 + [9] * 112 + [7] * 24 + [8] * 8
        _FIXED = (_table(ll), _table([5] * 32))
    return _FIXED


def inflate64(data: bytes, max_out: int | None = None) -> bytes:
    """Decode a raw Deflate64 stream; stops at the final block or at ``max_out`` bytes."""
    src = _In(bytes(data))
    out = bytearray()
    limit = max_out if max_out is not None else 1 << 62
    while True:
        final = src.bits(1)
        btype = src.bits(2)
        if btype == 0:
            src.buf >>= src.n & 7
            src.n -= src.n & 7
            ln = src.bits(16)
            nl = src.bits(16)
            if ln ^ 0xFFFF != nl:
                raise Inflate64Error("stored block length check failed")
            # drain whole bytes left in the bit buffer, then copy
            while ln and src.n >= 8:
                out.append(src.bits(8))
                ln -= 1
            if src.p + ln > len(src.d):
                raise Inflate64Error("stored block truncated")
            out += src.d[src.p:src.p + ln]
            src.p += ln
        elif btype in (1, 2):
            if btype == 1:
                lt, dt = _fixed()
            else:
                hlit, hdist, hclen = src.bits(5) + 257, src.bits(5) + 1, src.bits(4) + 4
                cl = [0] * 19
                for i in range(hclen):
                    cl[CL_ORDER[i]] = src.bits(3)
                ct = _table(cl)
                if not ct[0]:
                    raise Inflate64Error("empty code-length code")
                lens = []
                while len(lens) < hlit + hdist:
                    s = src.sym(ct)
                    if s < 16:
                        lens.append(s)
                    elif s == 16:
                        if not lens:
                            raise Inflate64Error("repeat without a previous length")
                        lens += [lens[-1]] * (3 + src.bits(2))
                    elif s == 17:
                        lens += [0] * (3 + src.bits(3))
                    else:
                        lens += [0] * (11 + src.bits(7))
                if len(lens) > hlit + hdist:
                    raise Inflate64Error("code lengths overflow")
                lt, dt = _table(lens[:hlit]), _table(lens[hlit:])
            while True:
                s = src.sym(lt)
                if s < 256:
                    out.append(s)
                elif s == 256:
                    break
                else:
                    i = s - 257
                    if i >= 29:
                        raise Inflate64Error("bad length code")
                    length = LEN_BASE[i] + src.bits(LEN_EXTRA[i])
                    if not dt[0]:
                        raise Inflate64Error("match without a distance code")
                    ds = src.sym(dt)
                    if ds >= 32:
                        raise Inflate64Error("bad distance code")
                    dist = DIST_BASE[ds] + src.bits(DIST_EXTRA[ds])
                    n = len(out)
                    if dist > n:
                        raise Inflate64Error("distance before the start of the data")
                    st = n - dist
                    if dist >= length:
                        out += out[st:st + length]
                    else:  # overlapping copy: repeat the last `dist` bytes
                        pat = out[st:]
                        out += (pat * (length // dist + 1))[:length]
                if len(out) >= limit:
                    return bytes(out[:limit])
                if src.p > len(src.d) + 8:
                    raise Inflate64Error("data ends early")
        else:
            raise Inflate64Error("reserved block type 3")
        if len(out) >= limit:
            return bytes(out[:limit])
        if final:
            return bytes(out)
        if src.p > len(src.d) + 8:
            raise Inflate64Error("data ends early")
