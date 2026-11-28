"""RAR 5.0 decompression (algorithm version 0, "RAR 5" LZ): block headers with checksums, Huffman table sets
(bit-length code, main / distance / low-distance / repeat-length tables), LZ matches with the 4 last distances and
the "repeat last" slot, and the DELTA / E8 / E8E9 / ARM filters. Pure Python, written from RARLAB's freely
published format behaviour (unrar's Unpack5 is the reference implementation; no code taken from it).

Solid archives: one ``Rar5Unpacker`` is fed every member's packed data in order (history and tables carry over).
Output is the filtered data; the unfiltered history is kept for matches."""
from __future__ import annotations

NC, DC, LDC, RC = 306, 64, 16, 44
HUFF_TABLE = NC + DC + LDC + RC
BC = 20


class Rar5Error(ValueError):
    pass


class _Bits:
    __slots__ = ("d", "pos", "nbits")

    def __init__(self, data: bytes):
        self.d = bytes(data) + b"\0" * 8
        self.pos = 0
        self.nbits = len(data) * 8

    def get16(self):
        p = self.pos
        i = p >> 3
        d = self.d
        return (((d[i] << 16) | (d[i + 1] << 8) | d[i + 2]) >> (8 - (p & 7))) & 0xFFFF

    def get32(self):
        p = self.pos
        i = p >> 3
        return (int.from_bytes(self.d[i:i + 5], "big") >> (8 - (p & 7))) & 0xFFFFFFFF

    def add(self, n):
        self.pos += n

    def align(self):
        self.pos = (self.pos + 7) & ~7


class _Huff:
    __slots__ = ("limit", "pos", "syms", "quick_sym", "quick_len", "maxlen")
    QBITS = 10

    def __init__(self, lengths):
        count = [0] * 16
        for L in lengths:
            if L > 15:
                raise Rar5Error("bad code length")
            count[L] += 1
        count[0] = 0
        limit = [0] * 17
        pos = [0] * 17
        upper = 0
        for L in range(1, 16):
            upper += count[L] << (16 - L)
            if upper > 0x10000:
                raise Rar5Error("over-subscribed Huffman table")
            limit[L] = upper
            pos[L] = pos[L - 1] + count[L - 1] if L > 1 else 0
        limit[16] = 0x10000
        self.limit, self.pos = limit, pos
        fill = pos[:]
        syms = [0] * len(lengths)
        for s, L in enumerate(lengths):
            if L:
                syms[fill[L]] = s
                fill[L] += 1
        self.syms = syms
        # quick table for codes up to QBITS long
        q = self.QBITS
        qs = [0] * (1 << q)
        ql = [0] * (1 << q)
        code = 0
        for L in range(1, q + 1):
            start_code = (limit[L - 1] if L > 1 else 0)
            for k in range(count[L]):
                c = (start_code >> (16 - L)) + k
                sym = syms[pos[L] + k]
                base = c << (q - L)
                for j in range(1 << (q - L)):
                    qs[base + j] = sym
                    ql[base + j] = L
        self.quick_sym, self.quick_len = qs, ql
        self.maxlen = max([L for L in range(16) if count[L]] or [0])

    def decode(self, br: _Bits) -> int:
        bits = br.get16() & 0xFFFE
        qi = bits >> (16 - self.QBITS)
        L = self.quick_len[qi]
        if L:
            br.pos += L
            return self.quick_sym[qi]
        limit = self.limit
        L = self.QBITS + 1
        while L < 16 and bits >= limit[L]:
            L += 1
        if L > 15:
            L = 15
        idx = self.pos[L] + ((bits - limit[L - 1]) >> (16 - L))
        br.pos += L
        if idx >= len(self.syms):
            raise Rar5Error("invalid Huffman code")
        return self.syms[idx]


def _slot_to_length(br: _Bits, slot: int) -> int:
    if slot < 8:
        return 2 + slot
    lbits = slot // 4 - 1
    length = 2 + ((4 | (slot & 3)) << lbits)
    length += br.get16() >> (16 - lbits)
    br.pos += lbits
    return length


def _read_filter_data(br: _Bits) -> int:
    n = (br.get16() >> 14) + 1
    br.pos += 2
    v = 0
    for i in range(n):
        v += (br.get16() >> 8) << (i * 8)
        br.pos += 8
    return v


def _e8(data: bytearray, file_offset: int, e9: bool):
    size = len(data)
    fs = 0x1000000
    i = 0
    while i + 4 < size:
        b = data[i]
        i += 1
        if b == 0xE8 or (e9 and b == 0xE9):
            off = (i + file_offset) % fs
            addr = int.from_bytes(data[i:i + 4], "little")
            if addr & 0x80000000:
                if not ((addr + off) & 0x80000000):
                    data[i:i + 4] = ((addr + fs) & 0xFFFFFFFF).to_bytes(4, "little")
            elif (addr - fs) & 0x80000000:
                data[i:i + 4] = ((addr - off) & 0xFFFFFFFF).to_bytes(4, "little")
            i += 4


def _arm(data: bytearray, file_offset: int):
    for p in range(0, len(data) - 3, 4):
        if data[p + 3] == 0xEB:
            off = data[p] | (data[p + 1] << 8) | (data[p + 2] << 16)
            off = (off - (file_offset + p) // 4) & 0xFFFFFF
            data[p], data[p + 1], data[p + 2] = off & 0xFF, (off >> 8) & 0xFF, off >> 16


def _delta(src: bytes, channels: int) -> bytearray:
    out = bytearray(len(src))
    sp = 0
    for ch in range(channels):
        prev = 0
        for dp in range(ch, len(src), channels):
            prev = (prev - src[sp]) & 0xFF
            out[dp] = prev
            sp += 1
    return out


class Rar5Unpacker:
    def __init__(self, dict_size: int):
        self.hist = bytearray()  # unfiltered history (whole solid stream; dictionary limits only distances)
        self.dict_size = dict_size
        self.old = [0, 0, 0, 0]
        self.last_len = 0
        self.tables = None

    def _read_tables(self, br: _Bits):
        bl = []
        while len(bl) < BC:
            L = br.get16() >> 12
            br.pos += 4
            if L == 15:
                z = br.get16() >> 12
                br.pos += 4
                if z == 0:
                    bl.append(15)
                else:
                    bl.extend([0] * min(z + 2, BC - len(bl)))
            else:
                bl.append(L)
        bc = _Huff(bl)
        t = []
        while len(t) < HUFF_TABLE:
            if br.pos > br.nbits + 64:
                raise Rar5Error("tables run past the data")
            n = bc.decode(br)
            if n < 16:
                t.append(n)
            elif n < 18:
                if n == 16:
                    c = (br.get16() >> 13) + 3
                    br.pos += 3
                else:
                    c = (br.get16() >> 9) + 11
                    br.pos += 7
                if not t:
                    raise Rar5Error("repeat with no previous length")
                t.extend([t[-1]] * min(c, HUFF_TABLE - len(t)))
            else:
                if n == 18:
                    c = (br.get16() >> 13) + 3
                    br.pos += 3
                else:
                    c = (br.get16() >> 9) + 11
                    br.pos += 7
                t.extend([0] * min(c, HUFF_TABLE - len(t)))
        self.tables = (_Huff(t[:NC]), _Huff(t[NC:NC + DC]), _Huff(t[NC + DC:NC + DC + LDC]), _Huff(t[NC + DC + LDC:]))

    @staticmethod
    def _block_header(br: _Bits, d: bytes):
        br.align()
        p = br.pos >> 3
        if p + 3 > len(d):
            raise Rar5Error("block header past the data")
        flags = d[p]
        nbytes = ((flags >> 3) & 3) + 1
        if nbytes == 4:
            raise Rar5Error("bad block size field")
        csum = d[p + 1]
        size_b = d[p + 2:p + 2 + nbytes]
        s = 0x5A ^ flags
        for b in size_b:
            s ^= b
        if s != csum:
            raise Rar5Error("block header checksum mismatch")
        size = int.from_bytes(size_b, "little")
        start = p + 2 + nbytes
        br.pos = start * 8
        end_bits = (start + size - 1) * 8 + ((flags & 7) + 1)
        return {"last": bool(flags & 0x40), "tables": bool(flags & 0x80), "end_bits": end_bits}

    def unpack(self, packed: bytes, size: int, max_out: int | None = None) -> bytes:
        """Decode one member (``size`` bytes, None = until the last block) and return its filtered bytes."""
        br = _Bits(packed)
        hist = self.hist
        start = len(hist)
        want = size if size is not None else (max_out or (1 << 62))
        filters = []
        bh = self._block_header(br, packed)
        if bh["tables"]:
            self._read_tables(br)
        if self.tables is None:
            raise Rar5Error("no Huffman tables")
        ld, dd, ldd, rd = self.tables
        old = self.old
        while len(hist) - start < want:
            if br.pos >= bh["end_bits"]:
                if bh["last"]:
                    break
                bh = self._block_header(br, packed)
                if bh["tables"]:
                    self._read_tables(br)
                    ld, dd, ldd, rd = self.tables
                continue
            if br.pos > br.nbits:
                raise Rar5Error("data ends inside a block")
            slot = ld.decode(br)
            if slot < 256:
                hist.append(slot)
                continue
            if slot >= 262:
                length = _slot_to_length(br, slot - 262)
                ds = dd.decode(br)
                if ds < 4:
                    dbits = 0
                    dist = 1 + ds
                else:
                    dbits = ds // 2 - 1
                    dist = 1 + ((2 | (ds & 1)) << dbits)
                if dbits:
                    if dbits >= 4:
                        if dbits > 4:
                            dist += (br.get32() >> (36 - dbits)) << 4
                            br.pos += dbits - 4
                        dist += ldd.decode(br)
                    else:
                        dist += br.get32() >> (32 - dbits)
                        br.pos += dbits
                if dist > 0x100:
                    length += 1
                    if dist > 0x2000:
                        length += 1
                        if dist > 0x40000:
                            length += 1
                old[3], old[2], old[1], old[0] = old[2], old[1], old[0], dist
                self.last_len = length
            elif slot == 256:
                fs = _read_filter_data(br)
                fl = _read_filter_data(br)
                ft = br.get16() >> 13
                br.pos += 3
                ch = 0
                if ft == 0:
                    ch = (br.get16() >> 11) + 1
                    br.pos += 5
                filters.append((len(hist) - start + fs, fl, ft, ch))
                continue
            elif slot == 257:
                if not self.last_len:
                    continue
                length, dist = self.last_len, old[0]
            else:
                k = slot - 258
                dist = old[k]
                for j in range(k, 0, -1):
                    old[j] = old[j - 1]
                old[0] = dist
                length = _slot_to_length(br, rd.decode(br))
                self.last_len = length
            n = len(hist)
            if dist <= 0 or dist > n:
                raise Rar5Error(f"match distance {dist} before the start of the data")
            src = n - dist
            if dist >= length:
                hist += hist[src:src + length]
            else:
                for i in range(length):
                    hist.append(hist[src + i])
        out = bytearray(hist[start:start + want] if size is not None else hist[start:])
        if size is not None and len(out) < size:
            raise Rar5Error(f"decoded {len(out)} of {size} bytes")
        if size is not None and len(hist) > start + size:
            del hist[start + size:]
        fcount = {}
        self.stats = {"filters": fcount}
        for fstart, flen, ft, ch in filters:
            if flen == 0 or fstart >= len(out):
                continue
            fname = {0: "DELTA", 1: "E8", 2: "E8E9", 3: "ARM"}.get(ft, f"type {ft}")
            fcount[fname] = fcount.get(fname, 0) + 1
            seg = bytes(hist[start + fstart:start + fstart + flen])
            if ft == 0:
                res = _delta(seg, ch)
            elif ft in (1, 2):
                res = bytearray(seg)
                _e8(res, fstart, ft == 2)
            elif ft == 3:
                res = bytearray(seg)
                _arm(res, fstart)
            else:
                raise Rar5Error(f"unknown filter type {ft}")
            out[fstart:fstart + len(res)] = res[:len(out) - fstart]
        # keep only what the dictionary can reference
        if len(hist) > self.dict_size * 2 + (64 << 20):
            del hist[:len(hist) - self.dict_size]
        return bytes(out)
