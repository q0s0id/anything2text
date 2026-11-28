"""Pure-Python VP8 key-frame decoder for lossy WebP (RFC 6386): boolean-entropy decoder, segment / filter / quantiser
headers, token partitions, intra prediction (16x16, 4x4, chroma), inverse WHT / DCT, normal and simple loop filters, and
YUV 4:2:0 -> RGB with libwebp's "fancy" upsampler and fixed-point colour conversion, so the RGB(A) output is
pixel-exact with libwebp's default decode (what Pillow returns).  Inter frames are not used by WebP and are refused.

``decode_vp8(data)`` -> (width, height, rgb bytes, info); ``decode_alpha(alph_chunk, w, h)`` -> alpha plane bytes.
"""
from __future__ import annotations

from .vp8_tables import AC_TABLE, BMODES_PROBA, COEFFS_PROBA0, COEFFS_UPDATE_PROBA, DC_TABLE

MAX_VP8_DECODE_PIXELS = 4_000_000


class VP8Error(ValueError):
    pass


_SHIFT = [0] + [7 ^ (r.bit_length() - 1) for r in range(1, 512)]
_BANDS = (0, 1, 2, 3, 6, 4, 5, 6, 6, 6, 6, 6, 6, 6, 6, 7, 0)
_ZIGZAG = (0, 1, 4, 8, 5, 2, 3, 6, 9, 12, 13, 10, 7, 11, 14, 15)
_CAT = ((173, 148, 140), (176, 155, 140, 135), (180, 157, 141, 134, 130),
        (254, 254, 243, 230, 196, 177, 153, 140, 133, 130, 129))
# libwebp mode numbers: 4x4 modes 0..9 = DC TM VE HE RD VR LD VL HD HU; 16x16 / chroma DC=0 TM=1 V=2 H=3
_BMODE_NAMES = ("DC", "TM", "VE", "HE", "RD", "VR", "LD", "VL", "HD", "HU")
_YMODE_NAMES = {0: "DC", 1: "TM", 2: "V", 3: "H"}
S = 32  # stride of the per-macroblock work buffers


class _BR:
    """Boolean decoder (RFC 6386 section 7) in libwebp's representation (range - 1, bit position counter)."""
    __slots__ = ("buf", "pos", "end", "value", "bits", "range", "eof")

    def __init__(self, buf, start, size):
        self.buf, self.pos, self.end = buf, start, start + size
        self.value, self.bits, self.range, self.eof = 0, -8, 254, False
        self.load()

    def load(self):
        if self.pos < self.end:
            n = min(6, self.end - self.pos)
            self.value = (self.value << (8 * n)) | int.from_bytes(self.buf[self.pos:self.pos + n], "big")
            self.bits += 8 * n
            self.pos += n
        else:  # past the end: zeros (libwebp flags the partition as truncated)
            self.value <<= 8
            self.bits += 8
            self.eof = True

    def bit(self, prob):
        if self.bits < 0:
            self.load()
        rng = self.range
        split = (rng * prob) >> 8
        pos = self.bits
        if (self.value >> pos) > split:
            rng -= split
            self.value -= (split + 1) << pos
            b = 1
        else:
            rng = split + 1
            b = 0
        s = _SHIFT[rng]
        self.range = (rng << s) - 1
        self.bits = pos - s
        return b

    def signed(self, v):
        if self.bits < 0:
            self.load()
        pos = self.bits
        split = self.range >> 1
        self.bits = pos - 1
        if (self.value >> pos) > split:
            self.range = (self.range - 1) | 1
            self.value -= (split + 1) << pos
            return -v
        self.range |= 1
        return v

    def value_bits(self, n):
        v = 0
        for _ in range(n):
            v = (v << 1) | self.bit(0x80)
        return v

    def signed_value(self, n):
        v = self.value_bits(n)
        return -v if self.bit(0x80) else v


def _large(br, p):
    bit = br.bit
    if not bit(p[3]):
        return 2 if not bit(p[4]) else 3 + bit(p[5])
    if not bit(p[6]):
        if not bit(p[7]):
            return 5 + bit(159)
        return 7 + 2 * bit(165) + bit(145)
    b1 = bit(p[8])
    cat = 2 * b1 + bit(p[9 + b1])
    v = 0
    for pr in _CAT[cat]:
        v = v + v + bit(pr)
    return v + 3 + (8 << cat)


def _coeffs(br, prob, ctx, dq0, dq1, n, out, base):
    """Tokens of one 4x4 block from position n -> index after the last non-zero coefficient (libwebp GetCoeffs)."""
    bit = br.bit
    p = prob[n][ctx]
    while n < 16:
        if not bit(p[0]):
            return n
        while not bit(p[1]):
            n += 1
            if n == 16:
                return 16
            p = prob[n][0]
        pc = prob[n + 1]
        if not bit(p[2]):
            v = 1
            p = pc[1]
        else:
            v = _large(br, p)
            p = pc[2]
        v = br.signed(v) * (dq1 if n else dq0)
        if not -32768 <= v <= 32767:
            v = ((v + 32768) & 0xFFFF) - 32768  # int16 store, as libwebp
        out[base + _ZIGZAG[n]] = v
        n += 1
    return 16


def _s16(v):
    return v if -32768 <= v <= 32767 else ((v + 32768) & 0xFFFF) - 32768


def _wht(i, out):
    t = [0] * 16
    for k in range(4):
        a0 = i[k] + i[12 + k]
        a1 = i[4 + k] + i[8 + k]
        a2 = i[4 + k] - i[8 + k]
        a3 = i[k] - i[12 + k]
        t[k], t[8 + k], t[4 + k], t[12 + k] = a0 + a1, a0 - a1, a3 + a2, a3 - a2
    o = 0
    for k in range(4):
        dc = t[4 * k] + 3
        a0 = dc + t[4 * k + 3]
        a1 = t[4 * k + 1] + t[4 * k + 2]
        a2 = t[4 * k + 1] - t[4 * k + 2]
        a3 = dc - t[4 * k + 3]
        out[o] = _s16((a0 + a1) >> 3)
        out[o + 16] = _s16((a3 + a2) >> 3)
        out[o + 32] = _s16((a0 - a1) >> 3)
        out[o + 48] = _s16((a3 - a2) >> 3)
        o += 64


def _idct_add(c, base, buf, off):
    t = [0] * 16
    for i in range(4):
        x0, x4, x8, x12 = c[base + i], c[base + 4 + i], c[base + 8 + i], c[base + 12 + i]
        a = x0 + x8
        b = x0 - x8
        cc = ((x4 * 35468) >> 16) - (((x12 * 20091) >> 16) + x12)
        d = (((x4 * 20091) >> 16) + x4) + ((x12 * 35468) >> 16)
        t[4 * i] = a + d
        t[4 * i + 1] = b + cc
        t[4 * i + 2] = b - cc
        t[4 * i + 3] = a - d
    for i in range(4):
        dc = t[i] + 4
        y4, y8, y12 = t[4 + i], t[8 + i], t[12 + i]
        a = dc + y8
        b = dc - y8
        cc = ((y4 * 35468) >> 16) - (((y12 * 20091) >> 16) + y12)
        d = (((y4 * 20091) >> 16) + y4) + ((y12 * 35468) >> 16)
        r = off + i * S
        for j, v in ((0, a + d), (1, b + cc), (2, b - cc), (3, a - d)):
            v = buf[r + j] + (v >> 3)
            buf[r + j] = 0 if v < 0 else 255 if v > 255 else v


def _dc_add(dcv, buf, off):
    dcv = (dcv + 4) >> 3
    for r in range(off, off + 4 * S, S):
        for j in range(r, r + 4):
            v = buf[j] + dcv
            buf[j] = 0 if v < 0 else 255 if v > 255 else v


def _avg3(a, b, c):
    return (a + 2 * b + c + 2) >> 2


def _pred4(mode, b, o):
    """4x4 intra prediction into buffer b at offset o (top row o - S, left column o - 1)."""
    T = o - S
    if mode == 0:  # DC
        dc = 4
        for i in range(4):
            dc += b[T + i] + b[o - 1 + i * S]
        dc >>= 3
        for r in range(4):
            b[o + r * S:o + r * S + 4] = [dc] * 4
    elif mode == 1:  # TM
        tl = b[T - 1]
        for r in range(4):
            lv = b[o + r * S - 1] - tl
            for j in range(4):
                v = b[T + j] + lv
                b[o + r * S + j] = 0 if v < 0 else 255 if v > 255 else v
    elif mode == 2:  # VE
        vals = [_avg3(b[T + j - 1], b[T + j], b[T + j + 1]) for j in range(4)]
        for r in range(4):
            b[o + r * S:o + r * S + 4] = vals
    elif mode == 3:  # HE
        A, B, C, D, E = b[T - 1], b[o - 1], b[o - 1 + S], b[o - 1 + 2 * S], b[o - 1 + 3 * S]
        for r, v in enumerate((_avg3(A, B, C), _avg3(B, C, D), _avg3(C, D, E), _avg3(D, E, E))):
            b[o + r * S:o + r * S + 4] = [v] * 4
    else:
        I, J, K, L = b[o - 1], b[o - 1 + S], b[o - 1 + 2 * S], b[o - 1 + 3 * S]
        X = b[T - 1]
        A, B, C, D, E, F, G, H = b[T:T + 8]
        d = {}
        if mode == 4:  # RD
            d[0, 3] = _avg3(J, K, L)
            d[1, 3] = d[0, 2] = _avg3(I, J, K)
            d[2, 3] = d[1, 2] = d[0, 1] = _avg3(X, I, J)
            d[3, 3] = d[2, 2] = d[1, 1] = d[0, 0] = _avg3(A, X, I)
            d[3, 2] = d[2, 1] = d[1, 0] = _avg3(B, A, X)
            d[3, 1] = d[2, 0] = _avg3(C, B, A)
            d[3, 0] = _avg3(D, C, B)
        elif mode == 5:  # VR
            d[0, 0] = d[1, 2] = (X + A + 1) >> 1
            d[1, 0] = d[2, 2] = (A + B + 1) >> 1
            d[2, 0] = d[3, 2] = (B + C + 1) >> 1
            d[3, 0] = (C + D + 1) >> 1
            d[0, 3] = _avg3(K, J, I)
            d[0, 2] = _avg3(J, I, X)
            d[0, 1] = d[1, 3] = _avg3(I, X, A)
            d[1, 1] = d[2, 3] = _avg3(X, A, B)
            d[2, 1] = d[3, 3] = _avg3(A, B, C)
            d[3, 1] = _avg3(B, C, D)
        elif mode == 6:  # LD
            d[0, 0] = _avg3(A, B, C)
            d[1, 0] = d[0, 1] = _avg3(B, C, D)
            d[2, 0] = d[1, 1] = d[0, 2] = _avg3(C, D, E)
            d[3, 0] = d[2, 1] = d[1, 2] = d[0, 3] = _avg3(D, E, F)
            d[3, 1] = d[2, 2] = d[1, 3] = _avg3(E, F, G)
            d[3, 2] = d[2, 3] = _avg3(F, G, H)
            d[3, 3] = _avg3(G, H, H)
        elif mode == 7:  # VL
            d[0, 0] = (A + B + 1) >> 1
            d[1, 0] = d[0, 2] = (B + C + 1) >> 1
            d[2, 0] = d[1, 2] = (C + D + 1) >> 1
            d[3, 0] = d[2, 2] = (D + E + 1) >> 1
            d[0, 1] = _avg3(A, B, C)
            d[1, 1] = d[0, 3] = _avg3(B, C, D)
            d[2, 1] = d[1, 3] = _avg3(C, D, E)
            d[3, 1] = d[2, 3] = _avg3(D, E, F)
            d[3, 2] = _avg3(E, F, G)
            d[3, 3] = _avg3(F, G, H)
        elif mode == 8:  # HD
            d[0, 0] = d[2, 1] = (I + X + 1) >> 1
            d[0, 1] = d[2, 2] = (J + I + 1) >> 1
            d[0, 2] = d[2, 3] = (K + J + 1) >> 1
            d[0, 3] = (L + K + 1) >> 1
            d[3, 0] = _avg3(A, B, C)
            d[2, 0] = _avg3(X, A, B)
            d[1, 0] = d[3, 1] = _avg3(I, X, A)
            d[1, 1] = d[3, 2] = _avg3(J, I, X)
            d[1, 2] = d[3, 3] = _avg3(K, J, I)
            d[1, 3] = _avg3(L, K, J)
        else:  # HU
            d[0, 0] = (I + J + 1) >> 1
            d[2, 0] = d[0, 1] = (J + K + 1) >> 1
            d[2, 1] = d[0, 2] = (K + L + 1) >> 1
            d[1, 0] = _avg3(I, J, K)
            d[3, 0] = d[1, 1] = _avg3(J, K, L)
            d[3, 1] = d[1, 2] = _avg3(K, L, L)
            d[3, 2] = d[2, 2] = d[0, 3] = d[1, 3] = d[2, 3] = d[3, 3] = L
        for (x, y), v in d.items():
            b[o + y * S + x] = v


def _pred_block(mode, b, o, size, mb_x, mb_y):
    """16x16 luma / 8x8 chroma prediction (mode 0 DC, 1 TM, 2 V, 3 H; DC adapts to missing edges like libwebp)."""
    T = o - S
    if mode == 0:
        sh = 4 if size == 16 else 3
        if mb_x and mb_y:
            dc = (sum(b[T:T + size]) + sum(b[o - 1 + r * S] for r in range(size)) + size) >> (sh + 1)
        elif mb_y:  # no left
            dc = (sum(b[T:T + size]) + (size >> 1)) >> sh
        elif mb_x:  # no top
            dc = (sum(b[o - 1 + r * S] for r in range(size)) + (size >> 1)) >> sh
        else:
            dc = 128
        row = [dc] * size
        for r in range(size):
            b[o + r * S:o + r * S + size] = row
    elif mode == 1:
        tl = b[T - 1]
        top = b[T:T + size]
        for r in range(size):
            lv = b[o + r * S - 1] - tl
            b[o + r * S:o + r * S + size] = [0 if v < 0 else 255 if v > 255 else v for v in (t + lv for t in top)]
    elif mode == 2:
        top = b[T:T + size]
        for r in range(size):
            b[o + r * S:o + r * S + size] = top
    else:
        for r in range(size):
            b[o + r * S:o + r * S + size] = [b[o + r * S - 1]] * size


# ---- loop filter (operates on whole planes, raster macroblock order) ----

def _c1(v):
    return 0 if v < 0 else 255 if v > 255 else v


def _sc1(v):
    return -128 if v < -128 else 127 if v > 127 else v


def _sc2(v):
    return -16 if v < -16 else 15 if v > 15 else v


def _simple(P, p, step, n, vstep, t2):
    for _ in range(n):
        p1, p0, q0, q1 = P[p - 2 * step], P[p - step], P[p], P[p + step]
        if 4 * abs(p0 - q0) + abs(p1 - q1) <= t2:
            a = 3 * (q0 - p0) + _sc1(p1 - q1)
            P[p - step] = _c1(p0 + _sc2((a + 3) >> 3))
            P[p] = _c1(q0 - _sc2((a + 4) >> 3))
        p += vstep


def _loop(P, p, hs, vs, n, thresh, it, hev, inner):
    t2 = 2 * thresh + 1
    for _ in range(n):
        p1, p0, q0, q1 = P[p - 2 * hs], P[p - hs], P[p], P[p + hs]
        d0 = p0 - q0 if p0 > q0 else q0 - p0
        d1 = p1 - q1 if p1 > q1 else q1 - p1
        if 4 * d0 + d1 > t2:
            p += vs
            continue
        dp = p1 - p0 if p1 > p0 else p0 - p1
        dq = q1 - q0 if q1 > q0 else q0 - q1
        if dp > it or dq > it:
            p += vs
            continue
        p3, p2, q2, q3 = P[p - 4 * hs], P[p - 3 * hs], P[p + 2 * hs], P[p + 3 * hs]
        if abs(p3 - p2) > it or abs(p2 - p1) > it or abs(q3 - q2) > it or abs(q2 - q1) > it:
            p += vs
            continue
        if dp > hev or dq > hev:
            a = 3 * (q0 - p0) + _sc1(p1 - q1)
            P[p - hs] = _c1(p0 + _sc2((a + 3) >> 3))
            P[p] = _c1(q0 - _sc2((a + 4) >> 3))
        elif inner:
            a = 3 * (q0 - p0)
            a1 = _sc2((a + 4) >> 3)
            a3 = (a1 + 1) >> 1
            P[p - 2 * hs] = _c1(p1 + a3)
            P[p - hs] = _c1(p0 + _sc2((a + 3) >> 3))
            P[p] = _c1(q0 - a1)
            P[p + hs] = _c1(q1 - a3)
        else:
            a = _sc1(3 * (q0 - p0) + _sc1(p1 - q1))
            a1 = (27 * a + 63) >> 7
            a2 = (18 * a + 63) >> 7
            a3 = (9 * a + 63) >> 7
            P[p - 3 * hs] = _c1(p2 + a3)
            P[p - 2 * hs] = _c1(p1 + a2)
            P[p - hs] = _c1(p0 + a1)
            P[p] = _c1(q0 - a1)
            P[p + hs] = _c1(q1 - a2)
            P[p + 2 * hs] = _c1(q2 - a3)
        p += vs


# ---- YUV -> RGB (libwebp yuv.h + fancy upsampler) ----

def _clip8(v):
    return v >> 6 if not v & ~16383 else 0 if v < 0 else 255


_YT = [(y * 19077) >> 8 for y in range(256)]
_VR = [((v * 26149) >> 8) - 14234 for v in range(256)]
_UG = [((u * 6419) >> 8) - 8708 for u in range(256)]
_VG = [(v * 13320) >> 8 for v in range(256)]
_UB = [((u * 33050) >> 8) - 17685 for u in range(256)]
_CO = 40000  # offset of the clip table (sums lie in [-31710, 51743])
_CL = bytes(_clip8(v - _CO) for v in range(_CO + 52000))


def _upsample_pair(ty, by, tu, tv, cu, cv, w, out_t, out_b):
    """libwebp UpsampleRgbLinePair: top row (ty) and optional bottom row (by) from two chroma rows."""
    YT, VR, UG, VG, UB, CL = _YT, _VR, _UG, _VG, _UB, _CL

    def put(y, u, v, out, x):
        yy = YT[y] + _CO
        x *= 3
        out[x] = CL[yy + VR[v]]
        out[x + 1] = CL[yy - UG[u] - VG[v]]
        out[x + 2] = CL[yy + UB[u]]
    tlu, tlv, lu, lv = tu[0], tv[0], cu[0], cv[0]
    put(ty[0], (3 * tlu + lu + 2) >> 2, (3 * tlv + lv + 2) >> 2, out_t, 0)
    if by is not None:
        put(by[0], (3 * lu + tlu + 2) >> 2, (3 * lv + tlv + 2) >> 2, out_b, 0)
    for x in range(1, ((w - 1) >> 1) + 1):
        t_u, t_v, uu, vv = tu[x], tv[x], cu[x], cv[x]
        avg_u = tlu + t_u + lu + uu + 8
        avg_v = tlv + t_v + lv + vv + 8
        d12u, d12v = (avg_u + 2 * (t_u + lu)) >> 3, (avg_v + 2 * (t_v + lv)) >> 3
        d03u, d03v = (avg_u + 2 * (tlu + uu)) >> 3, (avg_v + 2 * (tlv + vv)) >> 3
        put(ty[2 * x - 1], (d12u + tlu) >> 1, (d12v + tlv) >> 1, out_t, 2 * x - 1)
        put(ty[2 * x], (d03u + t_u) >> 1, (d03v + t_v) >> 1, out_t, 2 * x)
        if by is not None:
            put(by[2 * x - 1], (d03u + lu) >> 1, (d03v + lv) >> 1, out_b, 2 * x - 1)
            put(by[2 * x], (d12u + uu) >> 1, (d12v + vv) >> 1, out_b, 2 * x)
        tlu, tlv, lu, lv = t_u, t_v, uu, vv
    if not w & 1:
        put(ty[w - 1], (3 * tlu + lu + 2) >> 2, (3 * tlv + lv + 2) >> 2, out_t, w - 1)
        if by is not None:
            put(by[w - 1], (3 * lu + tlu + 2) >> 2, (3 * lv + tlv + 2) >> 2, out_b, w - 1)


def yuv_to_rgb(w, h, Y, ys, U, V, uvs):
    """Planes (row strides ys / uvs) -> packed RGB bytes, libwebp fancy upsampling."""
    out = bytearray(3 * w * h)
    row = lambda P, s, r, n: P[r * s:r * s + n]
    uw = (w + 1) >> 1
    t = bytearray(3 * w)
    u0, v0 = row(U, uvs, 0, uw), row(V, uvs, 0, uw)
    _upsample_pair(row(Y, ys, 0, w), None, u0, v0, u0, v0, w, t, None)
    out[0:3 * w] = t
    y = 1
    while y + 1 < h:
        k = y >> 1
        tu, tv = row(U, uvs, k, uw), row(V, uvs, k, uw)
        cu, cv = row(U, uvs, k + 1, uw), row(V, uvs, k + 1, uw)
        a, b = bytearray(3 * w), bytearray(3 * w)
        _upsample_pair(row(Y, ys, y, w), row(Y, ys, y + 1, w), tu, tv, cu, cv, w, a, b)
        out[3 * w * y:3 * w * (y + 1)] = a
        out[3 * w * (y + 1):3 * w * (y + 2)] = b
        y += 2
    if y < h:  # last row of an even-height picture
        k = y >> 1
        cu, cv = row(U, uvs, k, uw), row(V, uvs, k, uw)
        _upsample_pair(row(Y, ys, y, w), None, cu, cv, cu, cv, w, t, None)
        out[3 * w * y:3 * w * (y + 1)] = t
    return bytes(out)


def decode_vp8(data: bytes):
    """Decode a VP8 key frame (a WebP 'VP8 ' chunk payload) -> (w, h, rgb bytes, info dict)."""
    if len(data) < 10:
        raise VP8Error("VP8 chunk shorter than a key-frame header")
    bits = data[0] | (data[1] << 8) | (data[2] << 16)
    if bits & 1:
        raise VP8Error("not a key frame (WebP uses key frames only)")
    profile, show, part_len = (bits >> 1) & 7, (bits >> 4) & 1, bits >> 5
    if profile > 3:
        raise VP8Error(f"profile {profile} > 3")
    if not show:
        raise VP8Error("frame not displayable (show_frame = 0)")
    if data[3:6] != b"\x9d\x01\x2a":
        raise VP8Error("bad key-frame start code")
    w = (data[6] | (data[7] << 8)) & 0x3FFF
    h = (data[8] | (data[9] << 8)) & 0x3FFF
    if not w or not h:
        raise VP8Error("zero width or height")
    if w * h > MAX_VP8_DECODE_PIXELS:
        raise VP8Error(f"{w}x{h} exceeds the pure-Python decode budget ({MAX_VP8_DECODE_PIXELS} pixels)")
    if 10 + part_len > len(data):
        raise VP8Error(f"first partition ({part_len} bytes) runs past the chunk end")
    br = _BR(data, 10, part_len)
    g = lambda: br.bit(0x80)
    info = {"color_space": g(), "clamping_type": g()}
    use_seg = g()
    update_map, absolute, quant, fstr, seg_p = 0, 1, [0] * 4, [0] * 4, [255] * 3
    if use_seg:
        update_map = g()
        if g():
            absolute = g()
            quant = [br.signed_value(7) if g() else 0 for _ in range(4)]
            fstr = [br.signed_value(6) if g() else 0 for _ in range(4)]
        if update_map:
            seg_p = [br.value_bits(8) if g() else 255 for _ in range(3)]
    simple, level, sharp = g(), br.value_bits(6), br.value_bits(3)
    ref_d, mode_d = [0] * 4, [0] * 4
    use_lf_delta = g()
    if use_lf_delta and g():
        for arr in (ref_d, mode_d):
            for i in range(4):
                if g():
                    arr[i] = br.signed_value(6)
    filter_type = 0 if level == 0 else 1 if simple else 2
    nparts = 1 << br.value_bits(2)
    p = 10 + part_len
    if len(data) - p < 3 * (nparts - 1):
        raise VP8Error("partition size table truncated")
    sizes_at, p = p, p + 3 * (nparts - 1)
    parts = []
    for i in range(nparts - 1):
        ps = min(data[sizes_at + 3 * i] | (data[sizes_at + 3 * i + 1] << 8) | (data[sizes_at + 3 * i + 2] << 16), len(data) - p)
        parts.append(_BR(data, p, ps))
        p += ps
    if p >= len(data):
        raise VP8Error("last token partition is empty / missing")
    parts.append(_BR(data, p, len(data) - p))
    base_q = br.value_bits(7)
    dq = [br.signed_value(4) if g() else 0 for _ in range(5)]  # y1_dc y2_dc y2_ac uv_dc uv_ac
    clip = lambda v, m: 0 if v < 0 else m if v > m else v
    mats = []
    for s in range(4):
        q = (quant[s] + (0 if absolute else base_q)) if use_seg else base_q
        y2ac = (AC_TABLE[clip(q + dq[2], 127)] * 101581) >> 16
        mats.append(((DC_TABLE[clip(q + dq[0], 127)], AC_TABLE[clip(q, 127)]),
                     (DC_TABLE[clip(q + dq[1], 127)] * 2, max(8, y2ac)),
                     (DC_TABLE[clip(q + dq[3], 117)], AC_TABLE[clip(q + dq[4], 127)])))
    g()  # refresh_entropy_probs: irrelevant for a single frame
    probs = []
    for t in range(4):
        bands = []
        for b in range(8):
            ctxs = []
            for c in range(3):
                o = t * 264 + b * 33 + c * 11
                ctxs.append([br.value_bits(8) if br.bit(COEFFS_UPDATE_PROBA[o + i]) else COEFFS_PROBA0[o + i]
                             for i in range(11)])
            bands.append(ctxs)
        probs.append([bands[_BANDS[n]] for n in range(17)])
    use_skip = g()
    skip_p = br.value_bits(8) if use_skip else 0
    # filter strengths per segment / i4x4
    fstrengths = []
    for s in range(4):
        base_level = (fstr[s] + (0 if absolute else level)) if use_seg else level
        row = []
        for i4 in (0, 1):
            lv = base_level
            if use_lf_delta:
                lv += ref_d[0] + (mode_d[0] if i4 else 0)
            lv = clip(lv, 63)
            if lv > 0:
                il = lv
                if sharp > 0:
                    il >>= 2 if sharp > 4 else 1
                    il = min(il, 9 - sharp)
                il = max(il, 1)
                row.append((2 * lv + il, il, 2 if lv >= 40 else 1 if lv >= 15 else 0))
            else:
                row.append((0, 0, 0))
        fstrengths.append(row)
    info.update({"segmentation": bool(use_seg), "segment_map_updated": bool(update_map),
                 "segment_quantizers": quant if use_seg else None, "base_quantizer": base_q, "quantizer_deltas": dq,
                 "filter": ("none", "simple", "normal")[filter_type], "filter_level": level, "sharpness": sharp,
                 "token_partitions": nparts, "skip_probability": skip_p if use_skip else None})

    mbw, mbh = (w + 15) >> 4, (h + 15) >> 4
    ys, uvs = mbw * 16, mbw * 8
    Y = bytearray(ys * mbh * 16)
    U = bytearray(uvs * mbh * 8)
    V = bytearray(uvs * mbh * 8)
    intra_t = [0] * (4 * mbw)
    top_nz = [[0] * 8 for _ in range(mbw)]  # 4 luma columns, 2 U, 2 V
    top_dc = [0] * mbw
    finfo = []  # per MB: (limit, ilevel, hev, inner)
    stats = {"i16": 0, "i4": 0, "skipped": 0}
    ymodes, bmodes, uvmodes = {}, {}, {}
    yb = [0] * (S * 17)
    ub = [0] * (S * 9)
    vb = [0] * (S * 9)
    YO = S + 8
    for mby in range(mbh):
        tbr = parts[mby & (nparts - 1)]
        intra_l = [0] * 4
        left_nz = [0] * 8
        left_dc = 0
        for mbx in range(mbw):
            # --- modes (first partition) ---
            seg = 0
            if update_map:
                seg = br.bit(seg_p[1]) if not br.bit(seg_p[0]) else 2 + br.bit(seg_p[2])
            skip = br.bit(skip_p) if use_skip else 0
            is4 = not br.bit(145)
            if not is4:
                ym = (1 if br.bit(128) else 3) if br.bit(156) else (2 if br.bit(163) else 0)
                intra_t[4 * mbx:4 * mbx + 4] = [ym] * 4
                intra_l = [ym] * 4
                modes = None
                ymodes[ym] = ymodes.get(ym, 0) + 1
            else:
                modes = [0] * 16
                bit, pr = br.bit, BMODES_PROBA
                for y in range(4):
                    m = intra_l[y]
                    for x in range(4):
                        o = (intra_t[4 * mbx + x] * 10 + m) * 9
                        if not bit(pr[o]):
                            m = 0
                        elif not bit(pr[o + 1]):
                            m = 1
                        elif not bit(pr[o + 2]):
                            m = 2
                        elif not bit(pr[o + 3]):
                            m = 3 if not bit(pr[o + 4]) else (4 if not bit(pr[o + 5]) else 5)
                        elif not bit(pr[o + 6]):
                            m = 6
                        elif not bit(pr[o + 7]):
                            m = 7
                        else:
                            m = 8 if not bit(pr[o + 8]) else 9
                        intra_t[4 * mbx + x] = m
                        modes[4 * y + x] = m
                        bmodes[m] = bmodes.get(m, 0) + 1
                    intra_l[y] = m
            uvm = 0 if not br.bit(142) else (2 if not br.bit(114) else (1 if br.bit(183) else 3))
            uvmodes[uvm] = uvmodes.get(uvm, 0) + 1
            stats["i4" if is4 else "i16"] += 1
            # --- residuals (token partition) ---
            yq, y2q, uvq = mats[seg]
            co = [0] * 384
            codes = [0] * 24
            tn = top_nz[mbx]
            if skip:
                stats["skipped"] += 1
                tn[:] = [0] * 8
                left_nz = [0] * 8
                if not is4:
                    top_dc[mbx] = left_dc = 0
                coded = False
            else:
                if not is4:
                    dcb = [0] * 16
                    nz = _coeffs(tbr, probs[1], top_dc[mbx] + left_dc, y2q[0], y2q[1], 0, dcb, 0)
                    top_dc[mbx] = left_dc = 1 if nz > 0 else 0
                    if nz > 1:
                        _wht(dcb, co)
                    else:
                        dc0 = (dcb[0] + 3) >> 3
                        for i in range(0, 256, 16):
                            co[i] = dc0
                    first, acp = 1, probs[0]
                else:
                    first, acp = 0, probs[3]
                for y in range(4):
                    l = left_nz[y]
                    for x in range(4):
                        bi = 4 * y + x
                        nz = _coeffs(tbr, acp, l + tn[x], yq[0], yq[1], first, co, 16 * bi)
                        l = 1 if nz > first else 0
                        tn[x] = l
                        codes[bi] = 3 if nz > 3 else 2 if nz > 1 else (1 if co[16 * bi] else 0)
                    left_nz[y] = l
                for ch in (0, 1):
                    for y in range(2):
                        l = left_nz[4 + 2 * ch + y]
                        for x in range(2):
                            bi = 16 + 4 * ch + 2 * y + x
                            nz = _coeffs(tbr, probs[2], l + tn[4 + 2 * ch + x], uvq[0], uvq[1], 0, co, 16 * bi)
                            l = 1 if nz > 0 else 0
                            tn[4 + 2 * ch + x] = l
                            codes[bi] = 3 if nz > 3 else 2 if nz > 1 else (1 if co[16 * bi] else 0)
                        left_nz[4 + 2 * ch + y] = l
                coded = any(codes)
            if filter_type:
                lim, il, hev = fstrengths[seg][1 if is4 else 0]
                finfo.append((lim, il, hev, bool(is4 or coded)))
            # --- reconstruction into work buffers, then the planes ---
            x0, y0 = 16 * mbx, 16 * mby
            for P, buf, n, stride, px, py in ((Y, yb, 16, ys, x0, y0), (U, ub, 8, uvs, x0 >> 1, y0 >> 1),
                                               (V, vb, 8, uvs, x0 >> 1, y0 >> 1)):
                if mby == 0:
                    buf[YO - S - 1:YO - S + n + (4 if n == 16 else 0)] = [127] * (n + 1 + (4 if n == 16 else 0))
                else:
                    r = (py - 1) * stride + px
                    buf[YO - S - 1] = 129 if mbx == 0 else P[r - 1]
                    buf[YO - S:YO - S + n] = P[r:r + n]
                    if n == 16:
                        buf[YO - S + 16:YO - S + 20] = P[r + 16:r + 20] if mbx < mbw - 1 else [P[r + 15]] * 4
                if mbx == 0:
                    for j in range(n):
                        buf[YO - 1 + j * S] = 129
                else:
                    for j in range(n):
                        buf[YO - 1 + j * S] = P[(py + j) * stride + px - 1]
            if is4:
                tr = yb[YO - S + 16:YO - S + 20]
                for r in (3, 7, 11):
                    yb[YO + r * S + 16:YO + r * S + 20] = tr
                for bi in range(16):
                    o = YO + (bi >> 2) * 4 * S + (bi & 3) * 4
                    _pred4(modes[bi], yb, o)
                    c = codes[bi]
                    if c > 1:
                        _idct_add(co, 16 * bi, yb, o)
                    elif c:
                        _dc_add(co[16 * bi], yb, o)
            else:
                _pred_block(ym, yb, YO, 16, mbx, mby)
                for bi in range(16):
                    c = codes[bi]
                    if c:
                        o = YO + (bi >> 2) * 4 * S + (bi & 3) * 4
                        if c > 1:
                            _idct_add(co, 16 * bi, yb, o)
                        else:
                            _dc_add(co[16 * bi], yb, o)
            for ch, buf in ((0, ub), (1, vb)):
                _pred_block(uvm, buf, YO, 8, mbx, mby)
                cs = codes[16 + 4 * ch:20 + 4 * ch]
                if any(cs):
                    ac = any(c & 2 for c in cs)
                    for k in range(4):
                        o = YO + (k >> 1) * 4 * S + (k & 1) * 4
                        bi = 16 + 4 * ch + k
                        if ac:
                            _idct_add(co, 16 * bi, buf, o)
                        elif co[16 * bi]:
                            _dc_add(co[16 * bi], buf, o)
            for j in range(16):
                Y[(y0 + j) * ys + x0:(y0 + j) * ys + x0 + 16] = bytes(yb[YO + j * S:YO + j * S + 16])
            for j in range(8):
                r = ((y0 >> 1) + j) * uvs + (x0 >> 1)
                U[r:r + 8] = bytes(ub[YO + j * S:YO + j * S + 8])
                V[r:r + 8] = bytes(vb[YO + j * S:YO + j * S + 8])
        if br.eof or tbr.eof:
            info["truncated"] = True
    if filter_type:
        i = 0
        for mby in range(mbh):
            for mbx in range(mbw):
                lim, il, hev, inner = finfo[i]
                i += 1
                if not lim:
                    continue
                yo = 16 * mby * ys + 16 * mbx
                uo = 8 * mby * uvs + 8 * mbx
                if filter_type == 1:
                    if mbx:
                        _simple(Y, yo, 1, 16, ys, 2 * (lim + 4) + 1)
                    if inner:
                        for k in (4, 8, 12):
                            _simple(Y, yo + k, 1, 16, ys, 2 * lim + 1)
                    if mby:
                        _simple(Y, yo, ys, 16, 1, 2 * (lim + 4) + 1)
                    if inner:
                        for k in (4, 8, 12):
                            _simple(Y, yo + k * ys, ys, 16, 1, 2 * lim + 1)
                else:
                    if mbx:
                        _loop(Y, yo, 1, ys, 16, lim + 4, il, hev, False)
                        _loop(U, uo, 1, uvs, 8, lim + 4, il, hev, False)
                        _loop(V, uo, 1, uvs, 8, lim + 4, il, hev, False)
                    if inner:
                        for k in (4, 8, 12):
                            _loop(Y, yo + k, 1, ys, 16, lim, il, hev, True)
                        _loop(U, uo + 4, 1, uvs, 8, lim, il, hev, True)
                        _loop(V, uo + 4, 1, uvs, 8, lim, il, hev, True)
                    if mby:
                        _loop(Y, yo, ys, 1, 16, lim + 4, il, hev, False)
                        _loop(U, uo, uvs, 1, 8, lim + 4, il, hev, False)
                        _loop(V, uo, uvs, 1, 8, lim + 4, il, hev, False)
                    if inner:
                        for k in (4, 8, 12):
                            _loop(Y, yo + k * ys, ys, 1, 16, lim, il, hev, True)
                        _loop(U, uo + 4 * uvs, uvs, 1, 8, lim, il, hev, True)
                        _loop(V, uo + 4 * uvs, uvs, 1, 8, lim, il, hev, True)
    info["macroblocks"] = {"columns": mbw, "rows": mbh, "intra16x16": stats["i16"], "intra4x4": stats["i4"],
                           "skipped": stats["skipped"]}
    info["modes"] = {"luma16": {_YMODE_NAMES[k]: v for k, v in sorted(ymodes.items())},
                     "luma4": {_BMODE_NAMES[k]: v for k, v in sorted(bmodes.items())},
                     "chroma": {_YMODE_NAMES[k]: v for k, v in sorted(uvmodes.items())}}
    return w, h, yuv_to_rgb(w, h, Y, ys, U, V, uvs), info
