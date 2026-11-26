"""Pure-Python Zstandard decompressor (RFC 8878) + XXH64.

Stdlib only.  Supports: zstd frames (single-segment / windowed, optional dictionary id - dictionaries themselves
are not supported), raw / RLE / compressed blocks, raw / RLE / Huffman-compressed literals (1 or 4 streams,
treeless = repeat of the previous Huffman table), FSE-compressed Huffman weights, sequences with predefined /
RLE / FSE-compressed / repeat table modes, repeat offsets, skippable frames (incl. Blender's seek-table
frame 0x184D2A5E), multiple concatenated frames, XXH64 content checksums and an output-size budget.

    decompress(data, max_output=...) -> bytes
    frames(data) -> list of frame descriptions (no decoding)
"""

import struct

MAGIC = 0xFD2FB528
MAGIC_BYTES = b"\x28\xb5\x2f\xfd"
SKIPPABLE_MASK = 0xFFFFFFF0
SKIPPABLE = 0x184D2A50
SEEK_TABLE_MAGIC = 0x8F92EAB1   # trailing magic of the zstd seekable format (Blender 3.0+ writes it)


class ZstdError(ValueError):
    pass


class ZstdBudgetError(ZstdError):
    """Output budget hit; ``partial`` holds the bytes decoded so far."""
    partial = b""


# ---------------------------------------------------------------- XXH64
_P1 = 11400714785074694791
_P2 = 14029467366897019727
_P3 = 1609587929392839161
_P4 = 9650029242287828579
_P5 = 2870177450012600261
_M = 0xFFFFFFFFFFFFFFFF


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & _M


def _round(acc, lane):
    acc = (acc + lane * _P2) & _M
    return (((acc << 31) | (acc >> 33)) & _M) * _P1 & _M


def xxh64(data, seed=0):
    data = bytes(data)
    n = len(data)
    i = 0
    if n >= 32:
        v1 = (seed + _P1 + _P2) & _M
        v2 = (seed + _P2) & _M
        v3 = seed & _M
        v4 = (seed - _P1) & _M
        lim = n - 32
        unpack = struct.Struct("<4Q").unpack_from
        while i <= lim:
            a, b, c, d = unpack(data, i)
            v1 = _round(v1, a); v2 = _round(v2, b); v3 = _round(v3, c); v4 = _round(v4, d)
            i += 32
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & _M
        for v in (v1, v2, v3, v4):
            h = ((h ^ _round(0, v)) * _P1 + _P4) & _M
    else:
        h = (seed + _P5) & _M
    h = (h + n) & _M
    while i + 8 <= n:
        k = _round(0, int.from_bytes(data[i:i + 8], "little"))
        h = (_rotl(h ^ k, 27) * _P1 + _P4) & _M
        i += 8
    if i + 4 <= n:
        h = (_rotl(h ^ (int.from_bytes(data[i:i + 4], "little") * _P1 & _M), 23) * _P2 + _P3) & _M
        i += 4
    while i < n:
        h = (_rotl(h ^ (data[i] * _P5 & _M), 11) * _P1) & _M
        i += 1
    h ^= h >> 33; h = h * _P2 & _M
    h ^= h >> 29; h = h * _P3 & _M
    h ^= h >> 32
    return h


# ---------------------------------------------------------------- bit readers
class _Fwd:
    """Little-endian forward bit reader (FSE table headers)."""
    __slots__ = ("d", "pos", "end")

    def __init__(self, d, pos, end):
        self.d, self.pos, self.end = d, pos * 8, end * 8

    def bits(self, n):
        p = self.pos
        byte = p >> 3
        chunk = int.from_bytes(self.d[byte:byte + 8], "little") >> (p & 7)
        self.pos = p + n
        if self.pos > self.end:
            raise ZstdError("FSE header overrun")
        return chunk & ((1 << n) - 1)


def _rev_stream(d, start, end):
    """Backward bitstream as a big int; returns (value, bitcount) after dropping the padding/sentinel."""
    if end <= start:
        raise ZstdError("empty bitstream")
    last = d[end - 1]
    if last == 0:
        raise ZstdError("bitstream without end mark")
    val = int.from_bytes(d[start:end], "little")
    nbits = (end - start) * 8 - (8 - last.bit_length()) - 1
    return val, nbits


# ---------------------------------------------------------------- FSE
def _read_fse_dist_exact(d, pos, end, max_sym, max_log):
    """Bit-exact reader (spec algorithm: small values use nb-1 bits)."""
    r = _Fwd(d, pos, end)
    acc = r.bits(4) + 5
    if acc > max_log:
        raise ZstdError("FSE accuracy log too large")
    remaining = (1 << acc) + 1
    threshold = 1 << acc
    nbits = acc + 1
    probs = []
    while remaining > 1:
        if len(probs) > max_sym:
            raise ZstdError("too many FSE symbols")
        maxv = (2 * threshold - 1) - remaining
        p0 = r.pos
        v = r.bits(nbits)  # peek nbits
        low = v & (threshold - 1)
        if low < maxv:
            r.pos = p0 + nbits - 1
            v = low
        else:
            if v >= threshold:
                v -= maxv
        p = v - 1
        remaining -= -p if p < 0 else p
        probs.append(p)
        if p == 0:
            while True:
                rep = r.bits(2)
                probs.extend([0] * rep)
                if rep != 3:
                    break
        while remaining < threshold:
            nbits -= 1
            threshold >>= 1
    if remaining != 1 or len(probs) > max_sym + 1:
        raise ZstdError("bad FSE distribution")
    return acc, probs, (r.pos + 7) // 8 - pos


def _build_fse(probs, acc):
    """Decoding table: list of (symbol, nbits, baseline)."""
    size = 1 << acc
    syms = [0] * size
    high = size - 1
    counts = [0] * len(probs)
    for s, p in enumerate(probs):
        if p == -1:
            syms[high] = s
            high -= 1
            counts[s] = 1
    step = (size >> 1) + (size >> 3) + 3
    mask = size - 1
    pos = 0
    for s, p in enumerate(probs):
        if p <= 0:
            continue
        counts[s] = p
        for _ in range(p):
            syms[pos] = s
            pos = (pos + step) & mask
            while pos > high:
                pos = (pos + step) & mask
    if pos != 0:
        raise ZstdError("bad FSE table")
    nb = [0] * size
    base = [0] * size
    nxt = counts[:]
    for i in range(size):
        s = syms[i]
        ns = nxt[s]
        nxt[s] += 1
        n = acc - (ns.bit_length() - 1)
        nb[i] = n
        base[i] = (ns << n) - size
    return (syms, nb, base, acc)


def _rle_table(sym):
    return ([sym], [0], [0], 0)


# predefined distributions (RFC 8878 3.1.1.3.2.2)
_LL_DEF = [4, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 3, 2, 1, 1, 1, 1, 1,
           -1, -1, -1, -1]
_ML_DEF = [1, 4, 3, 2, 2, 2, 2, 2, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
           1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, -1, -1, -1, -1, -1, -1, -1]
_OF_DEF = [1, 1, 1, 1, 1, 1, 2, 2, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, -1, -1, -1, -1, -1]
LL_DEFAULT = _build_fse(_LL_DEF, 6)
ML_DEFAULT = _build_fse(_ML_DEF, 6)
OF_DEFAULT = _build_fse(_OF_DEF, 5)

LL_BASE = list(range(16)) + [16, 18, 20, 22, 24, 28, 32, 40, 48, 64, 128, 256, 512, 1024, 2048, 4096, 8192,
                             16384, 32768, 65536]
LL_BITS = [0] * 16 + [1, 1, 1, 1, 2, 2, 3, 3, 4, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]
ML_BASE = list(range(3, 35)) + [35, 37, 39, 41, 43, 47, 51, 59, 67, 83, 99, 131, 259, 515, 1027, 2051, 4099,
                                8195, 16387, 32771, 65539]
ML_BITS = [0] * 32 + [1, 1, 1, 1, 2, 2, 3, 3, 4, 4, 5, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]


# ---------------------------------------------------------------- Huffman
def _huf_weights(d, pos, end):
    hb = d[pos]
    pos += 1
    if hb >= 128:
        n = hb - 127
        nbytes = (n + 1) // 2
        if pos + nbytes > end:
            raise ZstdError("truncated Huffman weights")
        w = []
        for i in range(nbytes):
            b = d[pos + i]
            w.append(b >> 4)
            w.append(b & 15)
        return w[:n], pos + nbytes
    # FSE-compressed weights (two interleaved states)
    if pos + hb > end:
        raise ZstdError("truncated Huffman weights")
    acc, probs, used = _read_fse_dist_exact(d, pos, pos + hb, 255, 6)
    t = _build_fse(probs, acc)
    syms, nb, base, al = t
    val, bits = _rev_stream(d, pos + used, pos + hb)
    def rd(n):
        nonlocal bits
        bits -= n
        if bits < 0:
            v = (val << -bits) & ((1 << n) - 1) if n else 0
            return v
        return (val >> bits) & ((1 << n) - 1)
    s1 = rd(al); s2 = rd(al)
    w = []
    while True:
        w.append(syms[s1])
        s1 = base[s1] + rd(nb[s1])
        if bits < 0:
            w.append(syms[s2]); break
        w.append(syms[s2])
        s2 = base[s2] + rd(nb[s2])
        if bits < 0:
            w.append(syms[s1]); break
        if len(w) > 255:
            raise ZstdError("too many Huffman weights")
    return w, pos + hb


def _build_huf(weights):
    total = 0
    for w in weights:
        if w:
            total += 1 << (w - 1)
    if total == 0:
        raise ZstdError("empty Huffman table")
    maxbits = total.bit_length()
    left = (1 << maxbits) - total
    if left & (left - 1):
        raise ZstdError("bad Huffman weights")
    weights = list(weights) + [left.bit_length()]
    if maxbits > 11:
        raise ZstdError("Huffman table too deep")
    size = 1 << maxbits
    sym = [0] * size
    nbits = [0] * size
    # assign codes: ascending weight, then symbol order
    pos = 0
    for w in range(1, maxbits + 1):
        for s, ws in enumerate(weights):
            if ws == w:
                n = 1 << (w - 1)
                nb = maxbits + 1 - w
                for k in range(pos, pos + n):
                    sym[k] = s
                    nbits[k] = nb
                pos += n
    return (sym, nbits, maxbits)


def _huf_stream(d, start, end, table, out, count):
    sym, nbits, mb = table
    if end <= start or d[end - 1] == 0:
        raise ZstdError("Huffman stream without end mark")
    bits = (end - start) * 8 - (8 - d[end - 1].bit_length()) - 1   # bit position, relative to start
    mask = (1 << mb) - 1
    fb = int.from_bytes
    app = out.append
    base = 0
    win = 0
    hi = -1   # window valid for positions [base, hi)
    for _ in range(count):
        if bits - mb < base or bits > hi:
            lb = (bits - 56) >> 3
            if lb < 0:
                lb = 0
            win = fb(d[start + lb:min(start + lb + 8, end)], "little")
            base = lb * 8
            hi = base + 64
        sh = bits - base - mb
        if sh >= 0:
            k = (win >> sh) & mask
        else:
            if bits <= 0:
                raise ZstdError("Huffman stream overrun")
            k = (win << -sh) & mask
        app(sym[k])
        bits -= nbits[k]
    if bits != 0:
        raise ZstdError("Huffman stream not fully consumed")


# ---------------------------------------------------------------- decoder
class _State:
    __slots__ = ("huf", "ll", "ml", "of", "rep")

    def __init__(self):
        self.huf = None
        self.ll = self.ml = self.of = None
        self.rep = [1, 4, 8]


def _literals(d, pos, end, st):
    b0 = d[pos]
    ltype = b0 & 3
    sf = (b0 >> 2) & 3
    if ltype < 2:
        if sf in (0, 2):
            size = b0 >> 3; hl = 1
        elif sf == 1:
            size = (b0 >> 4) | (d[pos + 1] << 4); hl = 2
        else:
            size = (b0 >> 4) | (d[pos + 1] << 4) | (d[pos + 2] << 12); hl = 3
        pos += hl
        if ltype == 0:
            if pos + size > end:
                raise ZstdError("truncated raw literals")
            return bytes(d[pos:pos + size]), pos + size
        if pos >= end:
            raise ZstdError("truncated RLE literals")
        return bytes([d[pos]]) * size, pos + 1
    if pos + 5 > end:
        raise ZstdError("truncated literals header")
    if sf <= 1:
        h = int.from_bytes(d[pos:pos + 3], "little")
        rsize = (h >> 4) & 0x3FF; csize = h >> 14; hl = 3; streams = 1 if sf == 0 else 4
    elif sf == 2:
        h = int.from_bytes(d[pos:pos + 4], "little")
        rsize = (h >> 4) & 0x3FFF; csize = h >> 18; hl = 4; streams = 4
    else:
        h = int.from_bytes(d[pos:pos + 5], "little")
        rsize = (h >> 4) & 0x3FFFF; csize = h >> 22; hl = 5; streams = 4
    pos += hl
    cend = pos + csize
    if cend > end or rsize > 131072:
        raise ZstdError("bad compressed literals size")
    if ltype == 2:
        w, p2 = _huf_weights(d, pos, cend)
        st.huf = _build_huf(w)
        pos = p2
    elif st.huf is None:
        raise ZstdError("treeless literals without a previous Huffman table")
    out = []
    if streams == 1:
        _huf_stream(d, pos, cend, st.huf, out, rsize)
    else:
        if pos + 6 > cend:
            raise ZstdError("truncated jump table")
        s1, s2, s3 = struct.unpack_from("<3H", d, pos)
        pos += 6
        seg = (rsize + 3) // 4
        bounds = [pos, pos + s1, pos + s1 + s2, pos + s1 + s2 + s3, cend]
        if bounds[3] > cend:
            raise ZstdError("bad jump table")
        for i in range(4):
            n = seg if i < 3 else rsize - 3 * seg
            if n < 0:
                raise ZstdError("bad literal stream sizes")
            _huf_stream(d, bounds[i], bounds[i + 1], st.huf, out, n)
    return bytes(out), cend


def _table(d, pos, end, mode, default, max_sym, max_log, prev):
    if mode == 0:
        return default, pos
    if mode == 1:
        if pos >= end:
            raise ZstdError("truncated RLE table")
        if d[pos] > max_sym:
            raise ZstdError("RLE symbol out of range")
        return _rle_table(d[pos]), pos + 1
    if mode == 2:
        acc, probs, used = _read_fse_dist_exact(d, pos, end, max_sym, max_log)
        return _build_fse(probs, acc), pos + used
    if prev is None:
        raise ZstdError("repeat table mode without a previous table")
    return prev, pos


def _block(d, pos, end, st, out, window_limit, out_start):
    lits, pos = _literals(d, pos, end, st)
    if pos >= end:
        raise ZstdError("missing sequences header")
    b0 = d[pos]
    if b0 < 128:
        nseq = b0; pos += 1
    elif b0 < 255:
        nseq = ((b0 - 128) << 8) + d[pos + 1]; pos += 2
    else:
        nseq = d[pos + 1] + (d[pos + 2] << 8) + 0x7F00; pos += 3
    if nseq == 0:
        out += lits
        return
    modes = d[pos]; pos += 1
    if modes & 3:
        raise ZstdError("reserved sequence mode bits")
    st.ll, pos = _table(d, pos, end, modes >> 6, LL_DEFAULT, 35, 9, st.ll)
    st.of, pos = _table(d, pos, end, (modes >> 4) & 3, OF_DEFAULT, 31, 8, st.of)
    st.ml, pos = _table(d, pos, end, (modes >> 2) & 3, ML_DEFAULT, 52, 9, st.ml)
    if pos >= end or d[end - 1] == 0:
        raise ZstdError("sequence bitstream without end mark")
    bits = (end - pos) * 8 - (8 - d[end - 1].bit_length()) - 1
    fb = int.from_bytes
    s0 = pos
    lls, llb, llbase, lla = st.ll
    ofs, ofb, ofbase, ofa = st.of
    mls, mlb, mlbase, mla = st.ml
    if bits < lla + ofa + mla:
        raise ZstdError("sequence bitstream too short")
    lb = max(0, (bits - 64) >> 3)
    val = fb(d[s0 + lb:end], "little"); bits -= lb * 8
    bits -= lla; sll = (val >> bits) & ((1 << lla) - 1)
    bits -= ofa; sof = (val >> bits) & ((1 << ofa) - 1)
    bits -= mla; sml = (val >> bits) & ((1 << mla) - 1)
    bits += lb * 8
    rep = st.rep
    r0, r1, r2 = rep
    lpos = 0
    nlit = len(lits)
    BL = LL_BITS; BM = ML_BITS; LB = LL_BASE; MB = ML_BASE
    for i in range(nseq):
        lb = (bits - 128) >> 3
        if lb < 0:
            lb = 0
        val = fb(d[s0 + lb:s0 + lb + 17], "little")
        bits -= lb * 8          # bits now relative to the window
        ofc = ofs[sof]; llc = lls[sll]; mlc = mls[sml]
        n = BM[mlc]; m = BL[llc]
        need = ofc + n + m
        if i + 1 < nseq:
            need += llb[sll] + mlb[sml] + ofb[sof]
        if need > bits + lb * 8:
            raise ZstdError("sequence bitstream overrun")
        if ofc:
            bits -= ofc
            ofv = (1 << ofc) + ((val >> bits) & ((1 << ofc) - 1))
        else:
            ofv = 1
        if n:
            bits -= n
            ml = MB[mlc] + ((val >> bits) & ((1 << n) - 1))
        else:
            ml = MB[mlc]
        if m:
            bits -= m
            ll = LB[llc] + ((val >> bits) & ((1 << m) - 1))
        else:
            ll = llc
        if i + 1 < nseq:
            n = llb[sll]
            bits -= n; sll = llbase[sll] + ((val >> bits) & ((1 << n) - 1))
            n = mlb[sml]
            bits -= n; sml = mlbase[sml] + ((val >> bits) & ((1 << n) - 1))
            n = ofb[sof]
            bits -= n; sof = ofbase[sof] + ((val >> bits) & ((1 << n) - 1))
        bits += lb * 8
        # repeat offsets
        if ofv > 3:
            off = ofv - 3
            r2 = r1; r1 = r0; r0 = off
        else:
            idx = ofv - 1 if ll else ofv
            if idx == 0:
                off = r0
            elif idx == 1:
                off = r1; r1 = r0; r0 = off
            elif idx == 2:
                off = r2; r2 = r1; r1 = r0; r0 = off
            else:
                off = r0 - 1
                if off <= 0:
                    raise ZstdError("invalid repeat offset")
                r2 = r1; r1 = r0; r0 = off
        if ll:
            if lpos + ll > nlit:
                raise ZstdError("literal length exceeds literals")
            out += lits[lpos:lpos + ll]
            lpos += ll
        olen = len(out)
        if off > olen or off > olen - out_start + window_limit:
            raise ZstdError("match offset beyond window")
        src = olen - off
        if off >= ml:
            out += out[src:src + ml]
        else:
            pat = out[src:olen]
            q, rmd = divmod(ml, off)
            out += pat * q + pat[:rmd]
    if bits != 0:
        raise ZstdError("sequence bitstream not fully consumed")
    rep[0], rep[1], rep[2] = r0, r1, r2
    if lpos < nlit:
        out += lits[lpos:]


def _frame_header(d, pos):
    if pos + 1 > len(d):
        raise ZstdError("truncated frame header")
    fhd = d[pos]; pos += 1
    fcs_flag = fhd >> 6
    single = (fhd >> 5) & 1
    if fhd & 8:
        raise ZstdError("reserved frame header bit set")
    checksum = (fhd >> 2) & 1
    did_size = (0, 1, 2, 4)[fhd & 3]
    window = None
    if not single:
        wd = d[pos]; pos += 1
        exp = (wd >> 3) + 10
        base = 1 << exp
        window = base + (base >> 3) * (wd & 7)
    dict_id = int.from_bytes(d[pos:pos + did_size], "little") if did_size else 0
    pos += did_size
    fcs_size = (1 if single else 0, 2, 4, 8)[fcs_flag]
    fcs = None
    if fcs_size:
        fcs = int.from_bytes(d[pos:pos + fcs_size], "little")
        if fcs_size == 2:
            fcs += 256
        pos += fcs_size
    if pos > len(d):
        raise ZstdError("truncated frame header")
    if window is None:
        window = fcs
    return {"window": window, "content_size": fcs, "dict_id": dict_id, "checksum": bool(checksum),
            "single_segment": bool(single)}, pos


def _decode_frame(d, pos, out, max_output, verify):
    hdr, pos = _frame_header(d, pos)
    if hdr["dict_id"]:
        raise ZstdError("zstd dictionaries are not supported (dict id %d)" % hdr["dict_id"])
    start = len(out)
    st = _State()
    window = hdr["window"] or 0
    if window > (1 << 31):
        raise ZstdError("window too large")
    bmax = min(window, 131072) if window else 131072
    n = len(d)
    while True:
        if pos + 3 > n:
            raise ZstdError("truncated block header")
        bh = d[pos] | (d[pos + 1] << 8) | (d[pos + 2] << 16)
        pos += 3
        last = bh & 1
        btype = (bh >> 1) & 3
        bsize = bh >> 3
        if btype == 0:
            if pos + bsize > n:
                raise ZstdError("truncated raw block")
            out += d[pos:pos + bsize]; pos += bsize
        elif btype == 1:
            if pos >= n:
                raise ZstdError("truncated RLE block")
            if bsize > bmax:
                raise ZstdError("RLE block too large")
            out += bytes([d[pos]]) * bsize; pos += 1
        elif btype == 2:
            if bsize > bmax or pos + bsize > n:
                raise ZstdError("bad compressed block size")
            before = len(out)
            _block(d, pos, pos + bsize, st, out, window, start)
            if len(out) - before > 131072:
                raise ZstdError("block decompressed beyond 128 KiB")
            pos += bsize
        else:
            raise ZstdError("reserved block type")
        if len(out) > max_output:
            e = ZstdBudgetError("output budget exceeded (%d bytes)" % max_output)
            e.partial = bytes(out[:max_output])
            raise e
        if last:
            break
    produced = len(out) - start
    if hdr["content_size"] is not None and produced != hdr["content_size"]:
        raise ZstdError("frame content size mismatch (%d != %d)" % (produced, hdr["content_size"]))
    if hdr["checksum"]:
        if pos + 4 > n:
            raise ZstdError("truncated checksum")
        want = int.from_bytes(d[pos:pos + 4], "little")
        pos += 4
        if verify and (xxh64(memoryview(out)[start:]) & 0xFFFFFFFF) != want:
            raise ZstdError("content checksum mismatch")
    return pos


def decompress(data, max_output=1 << 31, verify_checksum=True):
    try:
        return _decompress(data, max_output, verify_checksum)
    except (IndexError, struct.error) as e:   # any out-of-range read on damaged input
        raise ZstdError("damaged zstd data: %s" % e) from None


def _decompress(data, max_output, verify_checksum):
    d = bytes(data)
    out = bytearray()
    pos = 0
    n = len(d)
    nframes = 0
    while pos < n:
        if pos + 4 > n:
            raise ZstdError("trailing garbage")
        magic = int.from_bytes(d[pos:pos + 4], "little")
        if magic == MAGIC:
            pos = _decode_frame(d, pos + 4, out, max_output, verify_checksum)
            nframes += 1
        elif magic & SKIPPABLE_MASK == SKIPPABLE:
            if pos + 8 > n:
                raise ZstdError("truncated skippable frame")
            sz = int.from_bytes(d[pos + 4:pos + 8], "little")
            pos += 8 + sz
            if pos > n:
                raise ZstdError("truncated skippable frame")
        else:
            raise ZstdError("bad zstd magic at %d" % pos)
    if not nframes:
        raise ZstdError("no zstd frame")
    return bytes(out)


def _skip_frame(d, pos):
    """Return end of a zstd frame without decoding (walks block headers)."""
    hdr, pos = _frame_header(d, pos + 4)
    while True:
        if pos + 3 > len(d):
            raise ZstdError("truncated block header")
        bh = int.from_bytes(d[pos:pos + 3], "little")
        btype = (bh >> 1) & 3
        pos += 3 + (1 if btype == 1 else bh >> 3)
        if bh & 1:
            break
    if hdr["checksum"]:
        pos += 4
    return hdr, pos


def frames(data):
    """List frames (zstd + skippable) with offsets; decodes the seek table if present."""
    try:
        return _frames(data)
    except (IndexError, struct.error) as e:
        raise ZstdError("damaged zstd data: %s" % e) from None


def _frames(data):
    d = bytes(data)
    res = []
    pos = 0
    while pos + 8 <= len(d):
        magic = int.from_bytes(d[pos:pos + 4], "little")
        if magic == MAGIC:
            hdr, end = _skip_frame(d, pos)
            hdr.update(type="zstd", offset=pos, compressed_size=end - pos)
            res.append(hdr)
            pos = end
        elif magic & SKIPPABLE_MASK == SKIPPABLE:
            sz = int.from_bytes(d[pos + 4:pos + 8], "little")
            fr = {"type": "skippable", "offset": pos, "magic": "0x%08X" % magic, "size": sz}
            body = d[pos + 8:pos + 8 + sz]
            st = seek_table(body)
            if st is not None:
                fr["seek_table"] = st
            res.append(fr)
            pos += 8 + sz
        else:
            break
    return res


def seek_table(body):
    """Decode a zstd seekable-format seek table (skippable frame body); None if not one."""
    if len(body) < 9 or int.from_bytes(body[-4:], "little") != SEEK_TABLE_MAGIC:
        return None
    nfr = int.from_bytes(body[-9:-5], "little")
    flags = body[-5]
    has_ck = bool(flags & 0x80)
    esz = 12 if has_ck else 8
    if nfr * esz + 9 != len(body):
        return None
    entries = []
    for i in range(nfr):
        c, u = struct.unpack_from("<II", body, i * esz)
        e = {"compressed": c, "decompressed": u}
        if has_ck:
            e["checksum"] = "0x%08x" % struct.unpack_from("<I", body, i * esz + 8)[0]
        entries.append(e)
    return {"frames": nfr, "checksums": has_ck, "entries": entries}
