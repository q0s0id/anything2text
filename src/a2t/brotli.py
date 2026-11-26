"""Pure-Python Brotli decompressor (RFC 7932).

Stdlib only.  Supports the whole format: window sizes 10..24 bits, metadata / uncompressed / compressed
meta-blocks, simple and complex prefix codes, block types + block counts for literals / insert-and-copy /
distances, context modes (LSB6, MSB6, UTF8, Signed) + context maps (RLE, inverse move-to-front), NPOSTFIX /
NDIRECT distance codes, the last-distances ring buffer and static-dictionary references with all 121 word
transforms (dictionary + transforms in ``a2t.brotli_dict``, generated from the RFC text and CRC-checked).
The large-window extension (non-RFC, ``BROTLI_PARAM_LARGE_WINDOW``) is rejected.

    decompress(data, max_output=None) -> bytes      (BrotliError on damaged data, BrotliBudgetError with
                                                     ``partial`` when the output would exceed ``max_output``)
    decompress_ex(data, max_output=None) -> (bytes, consumed_input_bytes, info dict)

Brotli streams carry no magic number, so "is this Brotli?" can only be answered by decoding.  The ``brotli`` /
``brotlicffi`` modules are used for speed by ``a2t.budget.decompress_brotli`` when installed; this module is the
fallback and the reference for the tests (cross-checked against the ``brotli`` package).
"""

from . import brotli_dict as _bd


class BrotliError(ValueError):
    pass


class BrotliBudgetError(BrotliError):
    """Output budget hit; ``partial`` holds the bytes decoded so far (exactly ``max_output`` bytes)."""
    partial = b""


# ---------------------------------------------------------------- tables (RFC 7932)
CODE_LENGTH_ORDER = (1, 2, 3, 4, 0, 5, 17, 6, 16, 7, 8, 9, 10, 11, 12, 13, 14, 15)
# code-length-code lengths: 4 peeked bits -> (bits used, value)  (RFC 7932 section 3.5)
_CL_PREFIX_LEN = (2, 2, 2, 3, 2, 2, 2, 4, 2, 2, 2, 3, 2, 2, 2, 4)
_CL_PREFIX_VAL = (0, 4, 3, 2, 0, 4, 3, 1, 0, 4, 3, 2, 0, 4, 3, 5)
BLOCK_LEN_BASE = (1, 5, 9, 13, 17, 25, 33, 41, 49, 65, 81, 97, 113, 145, 177, 209, 241, 305, 369, 497, 753, 1265,
                  2289, 4337, 8433, 16625)
BLOCK_LEN_EXTRA = (2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 6, 6, 7, 8, 9, 10, 11, 12, 13, 24)
INSERT_BASE = (0, 1, 2, 3, 4, 5, 6, 8, 10, 14, 18, 26, 34, 50, 66, 98, 130, 194, 322, 578, 1090, 2114, 6210, 22594)
INSERT_EXTRA = (0, 0, 0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 7, 8, 9, 10, 12, 14, 24)
COPY_BASE = (2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 18, 22, 30, 38, 54, 70, 102, 134, 198, 326, 582, 1094, 2118)
COPY_EXTRA = (0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 7, 8, 9, 10, 24)
# insert-and-copy cell (code >> 6) -> (insert code base, copy code base, implicit distance code 0)
_CELLS = ((0, 0, True), (0, 8, True), (0, 0, False), (0, 8, False), (8, 0, False), (8, 8, False), (0, 16, False),
          (16, 0, False), (8, 16, False), (16, 8, False), (16, 16, False))
# precomputed per command code: (insert base, insert extra bits, copy base, copy extra bits, implicit distance 0)
_CMD = []
for _c in range(704):
    _ib, _cb, _z = _CELLS[_c >> 6]
    _i, _k = _ib + ((_c >> 3) & 7), _cb + (_c & 7)
    _CMD.append((INSERT_BASE[_i], INSERT_EXTRA[_i], COPY_BASE[_k], COPY_EXTRA[_k], _z))
_CMD = tuple(_CMD)
# distance short codes 0..15: (index into last-distances ring, 0 = last, 1 = second last...; delta)
_SHORT = ((0, 0), (1, 0), (2, 0), (3, 0), (0, -1), (0, 1), (0, -2), (0, 2), (0, -3), (0, 3),
          (1, -1), (1, 1), (1, -2), (1, 2), (1, -3), (1, 3))
NDBITS = _bd.NDBITS
DOFFSET = [0] * 26
for _l in range(25):
    DOFFSET[_l + 1] = DOFFSET[_l] + (_l * (1 << NDBITS[_l]) if _l >= 4 else 0)
LUT0, LUT1, LUT2 = _bd.LUT0, _bd.LUT1, _bd.LUT2
CONTEXT_MODES = ("LSB6", "MSB6", "UTF8", "Signed")
MAX_ROOT_BITS = 8   # small root tables: hostile streams with many prefix codes stay cheap


# ---------------------------------------------------------------- bit reader
class _Bits:
    __slots__ = ("data", "pos", "val", "nb", "n")

    def __init__(self, data):
        self.data = data
        self.n = len(data)
        self.pos = 0     # next byte to load
        self.val = 0     # loaded, unconsumed bits (LSB first)
        self.nb = 0      # number of bits in val

    def fill(self):
        p = self.pos
        chunk = self.data[p:p + 7]
        self.val |= int.from_bytes(chunk, "little") << self.nb
        self.nb += 56     # past the end: zero bits (overrun detected by consumed())
        self.pos = p + 7

    def read(self, n):
        if n == 0:
            return 0
        if self.nb < n:
            self.fill()
            if self.nb < n:
                self.fill()
        v = self.val & ((1 << n) - 1)
        self.val >>= n
        self.nb -= n
        return v

    def consumed(self):
        """Bits consumed so far."""
        return self.pos * 8 - self.nb

    def check(self):
        if self.pos * 8 - self.nb > self.n * 8:
            raise BrotliError("truncated stream (ran past the end of the input)")

    def align(self):
        """Skip to a byte boundary; the skipped bits must be zero."""
        r = self.consumed() & 7
        if r and self.read(8 - r):
            raise BrotliError("non-zero padding bits before a byte boundary")

    def take_bytes(self, n):
        """Byte-aligned raw bytes (after align())."""
        self.check()
        start = self.consumed() >> 3
        if start + n > self.n:
            raise BrotliError("truncated stream (uncompressed / metadata bytes)")
        self.pos = start + n
        self.val = 0
        self.nb = 0
        return self.data[start:start + n]


# ---------------------------------------------------------------- prefix codes
class _Huff:
    """Canonical prefix code: root table (``root`` bits, entries (symbol << 4) | length or -1) + per-length dicts
    for longer codes. A one-symbol code decodes without reading bits."""
    __slots__ = ("root", "mask", "tab", "long", "single")

    def __init__(self, lengths):
        syms = [(l, s) for s, l in enumerate(lengths) if l]
        self.single = None
        self.long = None
        if len(syms) == 1:
            self.single = syms[0][1]
            self.root = 0
            self.mask = 0
            self.tab = None
            return
        if not syms:
            raise BrotliError("empty prefix code")
        syms.sort()
        maxlen = syms[-1][0]
        root = min(maxlen, MAX_ROOT_BITS)
        self.root = root
        self.mask = (1 << root) - 1
        tab = [-1] * (1 << root)
        longd = {}
        code = 0
        prev = syms[0][0]
        for l, s in syms:
            code <<= (l - prev)
            prev = l
            rev = int(format(code, f"0{l}b")[::-1], 2)
            if l <= root:
                e = (s << 4) | l
                for k in range(rev, 1 << root, 1 << l):
                    tab[k] = e
            else:
                longd.setdefault(l, {})[rev] = s
            code += 1
        if code != (1 << maxlen):
            raise BrotliError("prefix code is incomplete or over-subscribed")
        self.tab = tab
        if longd:
            self.long = sorted(longd.items())

    def decode(self, br):
        if self.single is not None:
            return self.single
        if br.nb < 15:
            br.fill()
        v = br.val
        e = self.tab[v & self.mask]
        if e >= 0:
            n = e & 15
            br.val = v >> n
            br.nb -= n
            return e >> 4
        for l, d in self.long:
            s = d.get(v & ((1 << l) - 1))
            if s is not None:
                br.val = v >> l
                br.nb -= l
                return s
        raise BrotliError("invalid prefix code bits")


def _alphabet_bits(size):
    n = 0
    while (1 << n) < size:
        n += 1
    return n


def _read_prefix_code(br, alphabet_size):
    hskip = br.read(2)
    lengths = [0] * alphabet_size
    if hskip == 1:   # simple prefix code
        nsym = br.read(2) + 1
        abits = _alphabet_bits(alphabet_size)
        syms = []
        for _ in range(nsym):
            s = br.read(abits)
            if s >= alphabet_size:
                raise BrotliError(f"simple prefix code symbol {s} >= alphabet size {alphabet_size}")
            syms.append(s)
        if len(set(syms)) != nsym:
            raise BrotliError("simple prefix code has duplicate symbols")
        if nsym == 1:
            return _single(syms[0])
        if nsym == 2:
            lens = (1, 1)
        elif nsym == 3:
            lens = (1, 2, 2)
        else:
            lens = (1, 2, 3, 3) if br.read(1) else (2, 2, 2, 2)
        for s, l in zip(syms, lens):
            lengths[s] = l
        return _Huff(lengths)
    # complex prefix code: code lengths of the code-length alphabet first
    cl = [0] * 18
    space = 32
    num = 0
    for i in range(hskip, 18):
        if br.nb < 4:
            br.fill()
        p = br.val & 15
        n = _CL_PREFIX_LEN[p]
        br.val >>= n
        br.nb -= n
        v = _CL_PREFIX_VAL[p]
        cl[CODE_LENGTH_ORDER[i]] = v
        if v:
            space -= 32 >> v
            num += 1
            if space <= 0:
                break
    if not (num == 1 or space == 0):
        raise BrotliError("invalid code-length code")
    clh = _Huff(cl)
    sym = 0
    prev_len = 8
    repeat = 0
    repeat_len = 0
    space = 32768
    while sym < alphabet_size and space > 0:
        p = clh.decode(br)
        if p < 16:
            repeat = 0
            lengths[sym] = p
            if p:
                prev_len = p
                space -= 32768 >> p
            sym += 1
        else:
            extra = 2 if p == 16 else 3
            new_len = prev_len if p == 16 else 0
            if repeat_len != new_len:
                repeat = 0
                repeat_len = new_len
            old = repeat
            if repeat > 0:
                repeat = (repeat - 2) << extra
            repeat += br.read(extra) + 3
            delta = repeat - old
            if sym + delta > alphabet_size:
                raise BrotliError("code length repeat runs past the alphabet")
            for k in range(sym, sym + delta):
                lengths[k] = new_len
            sym += delta
            if new_len:
                space -= delta * (32768 >> new_len)
        br.check()
    if space != 0:
        raise BrotliError("prefix code lengths do not form a complete code")
    return _Huff(lengths)


def _single(s):
    h = _Huff.__new__(_Huff)
    h.single, h.root, h.mask, h.tab, h.long = s, 0, 0, None, None
    return h


def _var_u8(br):
    if not br.read(1):
        return 0
    n = br.read(3)
    return 1 if n == 0 else (1 << n) + br.read(n)


def _block_len(br, h):
    c = h.decode(br)
    return BLOCK_LEN_BASE[c] + br.read(BLOCK_LEN_EXTRA[c])


def _context_map(br, size, ntrees):
    rlemax = br.read(4) + 1 if br.read(1) else 0
    h = _read_prefix_code(br, ntrees + rlemax)
    m = bytearray(size)
    i = 0
    while i < size:
        s = h.decode(br)
        if s == 0:
            i += 1
        elif s <= rlemax:
            reps = (1 << s) + br.read(s)
            if i + reps > size:
                raise BrotliError("context map run-length runs past the end")
            i += reps
        else:
            m[i] = s - rlemax
            i += 1
        br.check()
    if br.read(1):   # inverse move-to-front
        mtf = list(range(256))
        for k in range(size):
            idx = m[k]
            v = mtf[idx]
            m[k] = v
            if idx:
                del mtf[idx]
                mtf.insert(0, v)
    return m


class _BlockSwitch:
    __slots__ = ("n", "types", "lens", "cur", "prev", "left")

    def __init__(self, br):
        self.n = _var_u8(br) + 1
        self.cur, self.prev = 0, 1
        if self.n >= 2:
            self.types = _read_prefix_code(br, self.n + 2)
            self.lens = _read_prefix_code(br, 26)
            self.left = _block_len(br, self.lens)
        else:
            self.types = self.lens = None
            self.left = 1 << 28

    def switch(self, br):
        c = self.types.decode(br)
        if c == 0:
            t = self.prev
        elif c == 1:
            t = self.cur + 1
        else:
            t = c - 2
        if t >= self.n:
            t -= self.n
        self.prev, self.cur = self.cur, t
        self.left = _block_len(br, self.lens)


def _transform(word, tid):
    pre, kind, suf = _bd.TRANSFORMS[tid]
    w = bytearray(word)
    if kind == 1:
        if w:
            _ferment(w, 0)
    elif kind == 2:
        i = 0
        while i < len(w):
            i += _ferment(w, i)
    elif 3 <= kind <= 11:
        w = w[kind - 2:]
    elif kind >= 12:
        k = kind - 11
        w = w[:len(w) - k] if len(w) > k else bytearray()
    return pre + bytes(w) + suf


def _ferment(w, p):
    c = w[p]
    if c < 192:
        if 97 <= c <= 122:
            w[p] = c ^ 32
        return 1
    if c < 224:
        if p + 1 < len(w):
            w[p + 1] ^= 32
        return 2
    if p + 2 < len(w):
        w[p + 2] ^= 5
    return 3


# ---------------------------------------------------------------- decoder
def _wbits(br):
    if br.read(1) == 0:
        return 16
    n = br.read(3)
    if n:
        return 17 + n
    n = br.read(3)
    if n == 1:
        raise BrotliError("large-window brotli (non-RFC) is not supported")
    return 8 + n if n else 17


def window_bits(data):
    """WBITS from the stream header (window = 2**WBITS - 16 bytes)."""
    if not data:
        raise BrotliError("empty input")
    return _wbits(_Bits(bytes(data[:2])))


def decompress_ex(data, max_output=None):
    """-> (output bytes, consumed input bytes, info). ``info``: window_bits, meta_blocks (counts per kind),
    metadata (list of metadata block payloads, at most 64 kept), dictionary_refs."""
    data = bytes(data)
    br = _Bits(data)
    out = bytearray()
    cap = max_output if max_output is not None else -1
    if not data:
        raise BrotliError("empty input")
    wbits = _wbits(br)
    window = (1 << wbits) - 16
    info = {"window_bits": wbits, "meta_blocks": {"compressed": 0, "uncompressed": 0, "metadata": 0, "empty_last": 0},
            "metadata": [], "dictionary_refs": 0}
    dist_ring = [16, 15, 11, 4]   # [..., second last, last]
    dic = None
    while True:
        br.check()
        islast = br.read(1)
        if islast and br.read(1):
            info["meta_blocks"]["empty_last"] += 1
            break
        mn = br.read(2)
        if mn == 3:   # metadata
            if br.read(1):
                raise BrotliError("reserved bit set in metadata meta-block")
            nb = br.read(2)
            ln = 0
            for k in range(nb):
                b = br.read(8)
                if k == nb - 1 and nb > 1 and b == 0:
                    raise BrotliError("metadata length has a superfluous zero byte")
                ln |= b << (8 * k)
            if nb:
                ln += 1
            br.align()
            md = br.take_bytes(ln)
            info["meta_blocks"]["metadata"] += 1
            if len(info["metadata"]) < 64:
                info["metadata"].append(md)
            if islast:
                break
            continue
        nibbles = mn + 4
        mlen = 0
        for k in range(nibbles):
            v = br.read(4)
            if k == nibbles - 1 and nibbles > 4 and v == 0:
                raise BrotliError("meta-block length has a superfluous zero nibble")
            mlen |= v << (4 * k)
        mlen += 1
        if not islast and br.read(1):   # uncompressed
            br.align()
            out += br.take_bytes(mlen)
            info["meta_blocks"]["uncompressed"] += 1
            if 0 <= cap < len(out):
                e = BrotliBudgetError(f"output budget of {cap} bytes exceeded")
                e.partial = bytes(out[:cap])
                raise e
            continue
        info["meta_blocks"]["compressed"] += 1
        bl = _BlockSwitch(br)
        bi = _BlockSwitch(br)
        bd = _BlockSwitch(br)
        npostfix = br.read(2)
        ndirect = br.read(4) << npostfix
        pmask = (1 << npostfix) - 1
        modes = bytes(br.read(2) for _ in range(bl.n))
        ntl = _var_u8(br) + 1
        cmap_l = _context_map(br, 64 * bl.n, ntl) if ntl >= 2 else bytes(64 * bl.n)
        ntd = _var_u8(br) + 1
        cmap_d = _context_map(br, 4 * bd.n, ntd) if ntd >= 2 else bytes(4 * bd.n)
        br.check()
        lit_trees = [_read_prefix_code(br, 256) for _ in range(ntl)]
        cmd_trees = [_read_prefix_code(br, 704) for _ in range(bi.n)]
        dalpha = 16 + ndirect + (48 << npostfix)
        dist_trees = [_read_prefix_code(br, dalpha) for _ in range(ntd)]
        br.check()
        end = len(out) + mlen
        while len(out) < end:
            if bi.left == 0:
                bi.switch(br)
            bi.left -= 1
            ib, ie, cb, ce, zero = _CMD[cmd_trees[bi.cur].decode(br)]
            ilen = ib + br.read(ie) if ie else ib
            clen = cb + br.read(ce) if ce else cb
            if ilen:
                if len(out) + ilen > end:
                    raise BrotliError("insert length runs past the meta-block")
                n = len(out)
                p1 = out[-1] if n else 0
                p2 = out[-2] if n > 1 else 0
                btype = bl.cur
                mode = modes[btype]
                cbase = btype << 6
                for _ in range(ilen):
                    if bl.left == 0:
                        bl.switch(br)
                        btype = bl.cur
                        mode = modes[btype]
                        cbase = btype << 6
                    bl.left -= 1
                    if mode == 2:
                        cid = LUT0[p1] | LUT1[p2]
                    elif mode == 0:
                        cid = p1 & 0x3F
                    elif mode == 1:
                        cid = p1 >> 2
                    else:
                        cid = (LUT2[p1] << 3) | LUT2[p2]
                    p2 = p1
                    p1 = lit_trees[cmap_l[cbase + cid]].decode(br)
                    out.append(p1)
                br.check()
                if len(out) >= end:
                    break
            # distance
            if zero:
                dist = dist_ring[-1]
                dcode = 0
            else:
                if bd.left == 0:
                    bd.switch(br)
                bd.left -= 1
                cid = 3 if clen > 4 else clen - 2
                dcode = dist_trees[cmap_d[(bd.cur << 2) + cid]].decode(br)
                if dcode < 16:
                    k, dlt = _SHORT[dcode]
                    dist = dist_ring[-1 - k] + dlt
                    if dist <= 0:
                        raise BrotliError(f"distance code {dcode} gives a non-positive distance")
                elif dcode < 16 + ndirect:
                    dist = dcode - 15
                else:
                    x = dcode - ndirect - 16
                    nbits = 1 + (x >> (npostfix + 1))
                    hc = x >> npostfix
                    lc = x & pmask
                    off = ((2 + (hc & 1)) << nbits) - 4
                    dist = ((off + br.read(nbits)) << npostfix) + lc + ndirect + 1
            n = len(out)
            maxd = n if n < window else window
            if dist > maxd:   # static dictionary reference
                if not 4 <= clen <= 24:
                    raise BrotliError(f"dictionary reference with copy length {clen} (must be 4..24)")
                if dic is None:
                    dic = _bd.dictionary()
                wid = dist - maxd - 1
                nd = NDBITS[clen]
                idx = wid & ((1 << nd) - 1)
                tid = wid >> nd
                if tid >= 121:
                    raise BrotliError(f"dictionary transform id {tid} > 120")
                o = DOFFSET[clen] + idx * clen
                w = _transform(dic[o:o + clen], tid)
                if n + len(w) > end:
                    raise BrotliError("dictionary word runs past the meta-block")
                out += w
                info["dictionary_refs"] += 1
            else:
                if dcode:
                    dist_ring.append(dist)
                    del dist_ring[0]
                if n + clen > end:
                    raise BrotliError("copy length runs past the meta-block")
                if dist >= clen:
                    out += out[n - dist:n - dist + clen]
                else:
                    pat = out[n - dist:]
                    out += (pat * (clen // dist + 1))[:clen]
            if 0 <= cap < len(out):
                br.check()
                e = BrotliBudgetError(f"output budget of {cap} bytes exceeded")
                e.partial = bytes(out[:cap])
                raise e
            br.check()
        if 0 <= cap < len(out):
            e = BrotliBudgetError(f"output budget of {cap} bytes exceeded")
            e.partial = bytes(out[:cap])
            raise e
        if islast:
            break
    br.check()
    # remaining bits of the last byte must be zero
    r = br.consumed() & 7
    if r and br.read(8 - r):
        raise BrotliError("non-zero padding bits after the last meta-block")
    return bytes(out), br.consumed() >> 3, info


def decompress(data, max_output=None):
    return decompress_ex(data, max_output)[0]
