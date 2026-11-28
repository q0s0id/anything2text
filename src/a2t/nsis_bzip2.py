"""Decoder for the NSIS variant of bzip2 (makensis ``SetCompressor bzip2``): libbzip2's block format without the
stream header ("BZh9"), without block / stream CRCs and with one-byte markers -- 0x31 starts a block (followed by
the 24-bit BWT origin pointer, no randomisation bit), 0x17 ends the stream. Everything after the origin pointer
(mapping table, selectors, Huffman tables, MTF/RLE2 symbols, inverse BWT, RLE1) is standard bzip2. Pure Python:
python's ``bz2`` cannot read it (it needs the magic and verifies CRCs that NSIS does not write)."""
from __future__ import annotations


class NsisBzip2Error(ValueError):
    pass


class _Bits:
    __slots__ = ("d", "p", "n")

    def __init__(self, d: bytes):
        self.d, self.p, self.n = d, 0, len(d) * 8

    def get(self, k: int) -> int:
        p = self.p
        if p + k > self.n:
            raise NsisBzip2Error("bzip2 data ended early")
        b = p >> 3
        v = int.from_bytes(self.d[b:b + ((p & 7) + k + 7) // 8], "big")
        tot = ((p & 7) + k + 7) // 8 * 8
        self.p = p + k
        return (v >> (tot - (p & 7) - k)) & ((1 << k) - 1)

    def peek(self, k: int) -> int:
        """k bits at the current position, zero padded past the end."""
        p = self.p
        b = p >> 3
        chunk = self.d[b:b + 4].ljust(4, b"\0")
        return (int.from_bytes(chunk, "big") >> (32 - (p & 7) - k)) & ((1 << k) - 1)


def _table(lengths):
    """-> (lookup dict keyed by (len, code) flattened into a peek table, max_len)."""
    mx = max(lengths)
    if mx > 20 or min(lengths) < 1:
        raise NsisBzip2Error("bad Huffman code length")
    tab = [None] * (1 << mx)
    code = 0
    for ln in range(1, mx + 1):
        for sym, l in enumerate(lengths):
            if l == ln:
                if code >= (1 << ln):
                    raise NsisBzip2Error("over-subscribed Huffman code")
                base = code << (mx - ln)
                ent = (sym, ln)
                for i in range(base, base + (1 << (mx - ln))):
                    tab[i] = ent
                code += 1
        code <<= 1
    return tab, mx


def decompress(data: bytes, max_out: int | None = None, standard: bool = False):
    """-> (bytes, end_of_stream_seen, bytes_consumed). Raises NsisBzip2Error on damaged data (output so far is
    attached as ``.partial``). ``standard``: read a regular ``BZh`` stream instead (48-bit block / end magics,
    CRCs skipped, randomised blocks rejected) -- used by the tests to check the shared block decoder against
    python's bz2 on arbitrary data."""
    br = _Bits(data)
    out = bytearray()
    try:
        if standard:
            if data[:3] != b"BZh":
                raise NsisBzip2Error("not a bzip2 stream")
            br.p = 32
        while True:
            if standard:
                m = br.get(48)
                br.get(32)  # block / stream CRC
                if m == 0x177245385090:
                    return bytes(out), True, (br.p + 7) // 8
                if m != 0x314159265359 or br.get(1):
                    raise NsisBzip2Error("bad block magic or randomised block")
            else:
                m = br.get(8)
                if m == 0x17:
                    return bytes(out), True, (br.p + 7) // 8
                if m != 0x31:
                    raise NsisBzip2Error(f"bad block marker 0x{m:02X}")
            _block(br, out)
            if max_out is not None and len(out) >= max_out:
                return bytes(out[:max_out]), False, (br.p + 7) // 8
    except NsisBzip2Error as e:
        e.partial = bytes(out)
        raise


def _block(br: _Bits, out: bytearray) -> None:
    orig = br.get(24)
    if orig > 900010:
        raise NsisBzip2Error("origin pointer out of range")
    used16 = br.get(16)
    seq = []
    for i in range(16):
        if used16 & (0x8000 >> i):
            w = br.get(16)
            seq += [i * 16 + j for j in range(16) if w & (0x8000 >> j)]
    if not seq:
        raise NsisBzip2Error("empty symbol map")
    alpha = len(seq) + 2
    ngroups = br.get(3)
    nsel = br.get(15)
    if not 2 <= ngroups <= 6 or nsel < 1:
        raise NsisBzip2Error("bad selector header")
    mtf = list(range(ngroups))
    sels = []
    for _ in range(nsel):
        j = 0
        while br.get(1):
            j += 1
            if j >= ngroups:
                raise NsisBzip2Error("bad selector")
        v = mtf.pop(j)
        mtf.insert(0, v)
        sels.append(v)
    tables = []
    for _ in range(ngroups):
        cur = br.get(5)
        lens = []
        for _s in range(alpha):
            while True:
                if not 1 <= cur <= 20:
                    raise NsisBzip2Error("bad code length")
                if not br.get(1):
                    break
                cur += -1 if br.get(1) else 1
            lens.append(cur)
        tables.append(_table(lens))
    eob = alpha - 1
    mtfs = list(range(len(seq)))
    ll = bytearray()
    run, runw = 0, 1
    gi, left = 0, 0
    tab, mx = None, 0
    d, n = br.d, br.n
    while True:
        if left == 0:
            if gi >= len(sels):
                raise NsisBzip2Error("ran out of selectors")
            tab, mx = tables[sels[gi]]
            gi += 1
            left = 50
        left -= 1
        p = br.p
        b = p >> 3
        v = (int.from_bytes(d[b:b + 4].ljust(4, b"\0"), "big") >> (32 - (p & 7) - mx)) & ((1 << mx) - 1)
        ent = tab[v]
        if ent is None:
            raise NsisBzip2Error("invalid Huffman code")
        sym, ln = ent
        if p + ln > n:
            raise NsisBzip2Error("bzip2 data ended early")
        br.p = p + ln
        if sym <= 1:  # RUNA / RUNB
            run += runw << sym
            runw <<= 1
            if run > 900000:
                raise NsisBzip2Error("run too long")
            continue
        if run:
            ll += bytes((seq[mtfs[0]],)) * run
            run, runw = 0, 1
        if sym == eob:
            break
        k = sym - 1
        v = mtfs.pop(k)
        mtfs.insert(0, v)
        ll.append(seq[v])
        if len(ll) > 900000:
            raise NsisBzip2Error("block too large")
    nb = len(ll)
    if nb == 0:
        return
    if orig >= nb:
        raise NsisBzip2Error("origin pointer past the block")
    # inverse BWT
    cnt = [0] * 256
    for c in ll:
        cnt[c] += 1
    base, s = [0] * 256, 0
    for i in range(256):
        base[i] = s
        s += cnt[i]
    tt = [0] * nb
    for i, c in enumerate(ll):
        tt[base[c]] = i
        base[c] += 1
    blk = bytearray(nb)
    pos = tt[orig]
    for i in range(nb):
        blk[i] = ll[pos]
        pos = tt[pos]
    # RLE1: 4 equal bytes are followed by a repeat count
    i, last, same = 0, -1, 0
    res = bytearray()
    start = 0
    while i < nb:
        c = blk[i]
        if c == last:
            same += 1
            if same == 4:
                res += blk[start:i + 1]
                i += 1
                if i < nb:
                    res += bytes((c,)) * blk[i]
                start = i + 1
                last, same = -1, 0
                i += 1
                continue
        else:
            last, same = c, 1
        i += 1
    res += blk[start:nb]
    out += res
