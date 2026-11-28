"""Small LZX encoder used only to build test samples (verbatim / aligned-offset / uncompressed blocks, E8 call
translation, CHM-style resets). Greedy hash-chain matching; written for the anything2text test-suite from the same
public format description as src/a2t/lzx.py. Output is cross-checked against libmspack (cabextract) by
tools/crosscheck_lzx.py. Not optimised: fine for a few hundred KiB."""
from __future__ import annotations

import heapq

FRAME = 32768
SLOTS = {15: 30, 16: 32, 17: 34, 18: 36, 19: 38, 20: 42, 21: 50}
EXTRA, BASE = [], []
_b = 0
for _i in range(50):
    _e = 0 if _i < 4 else min((_i - 2) >> 1, 17)
    EXTRA.append(_e)
    BASE.append(_b)
    _b += 1 << _e


class BitWriter:
    def __init__(self):
        self.words = bytearray()
        self.acc = 0
        self.n = 0

    def put(self, v, k):
        for i in range(k - 1, -1, -1):
            self.acc = (self.acc << 1) | ((v >> i) & 1)
            self.n += 1
            if self.n == 16:
                self.words += self.acc.to_bytes(2, "little")
                self.acc = self.n = 0

    def align(self, force=False):
        if self.n:
            self.put(0, 16 - self.n)
        elif force:
            self.put(0, 16)

    def raw(self, b):
        assert self.n == 0
        self.words += b

    def getvalue(self):
        self.align()
        return bytes(self.words)


def huff_lengths(freqs, limit):
    syms = [i for i, f in enumerate(freqs) if f]
    lens = [0] * len(freqs)
    if not syms:
        return lens
    if len(syms) == 1:  # a complete tree needs two codes
        other = 0 if syms[0] else 1
        lens[syms[0]] = lens[other] = 1
        return lens
    f = list(freqs)
    while True:
        heap = [(f[s], i, (s,)) for i, s in enumerate(syms)]
        heapq.heapify(heap)
        cnt = len(heap)
        depth = {s: 0 for s in syms}
        while len(heap) > 1:
            a = heapq.heappop(heap)
            b = heapq.heappop(heap)
            for s in a[2] + b[2]:
                depth[s] += 1
            heapq.heappush(heap, (a[0] + b[0], cnt, a[2] + b[2]))
            cnt += 1
        if max(depth.values()) <= limit:
            for s, d in depth.items():
                lens[s] = d
            return lens
        f = [(x >> 1) + 1 if x else 0 for x in f]


def codes(lens):
    counts = [0] * 17
    for ln in lens:
        if ln:
            counts[ln] += 1
    nxt, code = [0] * 17, 0
    for ln in range(1, 17):
        code = (code + counts[ln - 1]) << 1
        nxt[ln] = code
    out = [0] * len(lens)
    for s, ln in enumerate(lens):
        if ln:
            out[s] = nxt[ln]
            nxt[ln] += 1
    return out


def _pretree_items(prev, new):
    items = []
    x = 0
    n = len(new)
    while x < n:
        if new[x] == 0:
            r = 1
            while x + r < n and new[x + r] == 0 and r < 51:
                r += 1
            if r >= 20:
                items.append((18, r - 20, 5))
                x += r
                continue
            if r >= 4:
                items.append((17, r - 4, 4))
                x += r
                continue
        r = 1
        while x + r < n and new[x + r] == new[x] and r < 5:
            r += 1
        if r >= 4:
            items.append((19, r - 4, 1, (prev[x] - new[x]) % 17))
            x += r
            continue
        items.append(((prev[x] - new[x]) % 17,))
        x += 1
    return items


def write_lengths(bw, prev, new):
    items = _pretree_items(prev, new)
    fr = [0] * 20
    for it in items:
        fr[it[0]] += 1
        if it[0] == 19:
            fr[it[3]] += 1
    pl = huff_lengths(fr, 15)
    pc = codes(pl)
    for ln in pl:
        bw.put(ln, 4)
    for it in items:
        s = it[0]
        bw.put(pc[s], pl[s])
        if s in (17, 18):
            bw.put(it[1], it[2])
        elif s == 19:
            bw.put(it[1], 1)
            bw.put(pc[it[3]], pl[it[3]])


def e8_encode(data, size):
    b = bytearray(data)
    for fo in range(0, len(b), FRAME):
        if fo // FRAME >= 32768:
            break
        fe = min(fo + FRAME, len(b))
        if fe - fo <= 10:
            continue
        i = fo
        while i < fe - 10:
            if b[i] == 0xE8:
                rel = int.from_bytes(b[i + 1:i + 5], "little", signed=True)
                cur = i
                if -cur <= rel < size - cur:
                    a = rel + cur
                elif size - cur <= rel < size:
                    a = rel - size
                else:
                    a = rel
                b[i + 1:i + 5] = (a & 0xFFFFFFFF).to_bytes(4, "little")
                i += 5
            else:
                i += 1
    return bytes(b)


def _tokens(data, start, end, window, fence):
    """Greedy LZ77 over data[start:end]; matches stay inside their frame and never reach before ``fence``."""
    toks = []
    head = {}
    i = start
    maxoff = window - 3
    while i < end:
        fend = min((i // FRAME + 1) * FRAME, end)
        best_l = best_o = 0
        if i + 3 <= fend:
            key = data[i:i + 3]
            cand = head.get(key, ())
            for j in reversed(cand[-16:]):
                o = i - j
                if o > maxoff or j < fence:
                    break
                lim = min(257, fend - i)
                ln = 3
                while ln < lim and data[j + ln] == data[i + ln]:
                    ln += 1
                if ln > best_l:
                    best_l, best_o = ln, o
                    if ln == lim:
                        break
        if best_l >= 3:
            toks.append((best_l, best_o))
            for k in range(i, i + best_l):
                if k + 3 <= end:
                    head.setdefault(data[k:k + 3], []).append(k)
            i += best_l
        else:
            toks.append(data[i])
            if i + 3 <= end:
                head.setdefault(data[i:i + 3], []).append(i)
            i += 1
    return toks


def encode(data: bytes, window_bits: int = 16, block_size: int = FRAME, kinds=("verbatim",), e8_size: int = 0,
           reset_interval: int = 0):
    """-> (compressed bytes, input byte offsets of every reset point, input byte offsets where frames 2.. start).
    ``kinds`` cycles per block."""
    nslots = SLOTS[window_bits]
    nmain = 256 + 8 * nslots
    window = 1 << window_bits
    src = e8_encode(data, e8_size) if e8_size else data
    bw = BitWriter()
    resets = []
    frames = []  # input byte offset where each frame after the first starts
    span = reset_interval * FRAME if reset_interval else max(len(src), 1)
    bi = 0
    for rs in range(0, max(len(src), 1), span):
        re_ = min(rs + span, len(src))
        resets.append(len(bw.words))
        prev_main, prev_len = [0] * nmain, [0] * 249
        r = [1, 1, 1]
        if e8_size:
            bw.put(1, 1)
            bw.put(e8_size >> 16, 16)
            bw.put(e8_size & 0xFFFF, 16)
        else:
            bw.put(0, 1)
        pos = rs
        while pos < re_:
            bend = min(pos + block_size, re_)
            kind = kinds[bi % len(kinds)]
            bi += 1
            if kind == "uncompressed":
                bw.put(3, 3)
                bw.put((bend - pos) >> 8, 16)
                bw.put((bend - pos) & 0xFF, 8)
                # frames end inside the block: the bit writer realigns at a frame end only outside byte mode,
                # so the block header must start where no frame end falls between it and the raw bytes
                bw.align(force=True)
                bw.raw(b"".join(x.to_bytes(4, "little") for x in r))
                q = pos
                while q < bend:
                    nb = min(bend, (q // FRAME + 1) * FRAME)
                    bw.raw(src[q:nb])
                    q = nb
                    if q % FRAME == 0 and q < len(src):
                        if q == bend and (bend - pos) & 1:
                            bw.raw(b"\0")
                        frames.append(len(bw.words))
                if (bend - pos) & 1 and not (bend % FRAME == 0 and bend < len(src)):
                    bw.raw(b"\0")
                pos = bend
                continue
            toks = _tokens(src, pos, bend, window, rs)
            # turn matches into main symbols (+ repeated offsets)
            syms = []
            for t in toks:
                if isinstance(t, int):
                    syms.append((t,))
                    continue
                ln, off = t
                if off == r[0]:
                    slot = 0
                elif off == r[1]:
                    slot = 1
                    r[0], r[1] = r[1], r[0]
                elif off == r[2]:
                    slot = 2
                    r[0], r[2] = r[2], r[0]
                else:
                    f = off + 2
                    slot = 3
                    while slot + 1 < nslots and BASE[slot + 1] <= f:
                        slot += 1
                    r = [off, r[0], r[1]]
                lh = min(ln - 2, 7)
                syms.append((256 + slot * 8 + lh, ln, off, slot))
            mf, lf, af = [0] * nmain, [0] * 249, [0] * 8
            aligned = kind == "aligned"
            for s in syms:
                mf[s[0]] += 1
                if len(s) > 1:
                    if s[1] - 2 >= 7:
                        lf[s[1] - 9] += 1
                    if s[3] >= 3 and aligned and EXTRA[s[3]] >= 3:
                        af[(s[2] + 2 - BASE[s[3]]) & 7] += 1
            ml = huff_lengths(mf, 16)
            ll = huff_lengths(lf, 16)
            al = huff_lengths(af, 7) if aligned else None
            if aligned and not any(al):
                al = [3] * 8
            bw.put(2 if aligned else 1, 3)
            bw.put((bend - pos) >> 8, 16)
            bw.put((bend - pos) & 0xFF, 8)
            if aligned:
                for x in al:
                    bw.put(x, 3)
            write_lengths(bw, prev_main[:256], ml[:256])
            write_lengths(bw, prev_main[256:], ml[256:])
            write_lengths(bw, prev_len, ll)
            prev_main, prev_len = ml, ll
            mc, lc = codes(ml), codes(ll)
            ac = codes(al) if aligned else None
            q = pos
            for s in syms:
                bw.put(mc[s[0]], ml[s[0]])
                if len(s) == 1:
                    q += 1
                else:
                    ln, off, slot = s[1], s[2], s[3]
                    if ln - 2 >= 7:
                        bw.put(lc[ln - 9], ll[ln - 9])
                    if slot >= 3:
                        ex = EXTRA[slot]
                        v = off + 2 - BASE[slot]
                        if aligned and ex >= 3:
                            bw.put(v >> 3, ex - 3)
                            bw.put(ac[v & 7], al[v & 7])
                        else:
                            bw.put(v, ex)
                    q += ln
                if q % FRAME == 0 and q < len(src):
                    bw.align()
                    frames.append(len(bw.words))
            pos = bend
        if pos % FRAME:
            bw.align()
    return bw.getvalue(), resets, frames


def csum(b, seed=0):
    import struct
    c = seed
    n4 = len(b) & ~3
    for i in range(0, n4, 4):
        c ^= struct.unpack_from("<I", b, i)[0]
    ul = 0
    for x in b[n4:]:
        ul = (ul << 8) | x
    return c ^ ul


def cab(files, window_bits=16, **kw):
    """Single-folder LZX cabinet from [(name, bytes)] -> bytes."""
    import struct
    blob = b"".join(b for _, b in files)
    comp, _, frames = encode(blob, window_bits, **kw)
    cuts = [0] + frames + [len(comp)]
    blocks = []
    for i in range(len(cuts) - 1):
        u = min(FRAME, len(blob) - i * FRAME)
        blocks.append((comp[cuts[i]:cuts[i + 1]], u))
    ftab = bytearray()
    off = 0
    for name, b in files:
        ftab += struct.pack("<IIHHHH", len(b), off, 0, (46 << 9) | (11 << 5) | 28, (8 << 11) | (48 << 5), 0x20) + name.encode() + b"\0"
        off += len(b)
    coff = 36 + 8
    data_start = coff + len(ftab)
    dblob = b"".join(struct.pack("<IHH", csum(struct.pack("<HH", len(c), u), csum(c)), len(c), u) + c for c, u in blocks)
    total = data_start + len(dblob)
    h = b"MSCF" + struct.pack("<IIIIIBBHHHHH", 0, total, 0, coff, 0, 3, 1, 1, len(files), 0, 0x1234, 0)
    fol = struct.pack("<IHH", data_start, len(blocks), 3 | (window_bits << 8))
    return h + fol + bytes(ftab) + dblob
