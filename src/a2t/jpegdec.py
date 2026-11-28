"""Pure-Python JPEG pixel decoder (clean-room from ITU-T T.81 and the IJG / libjpeg-turbo behaviour it mirrors):
baseline and extended sequential (SOF0 / SOF1) and progressive (SOF2) Huffman JPEGs and their arithmetic-coded
counterparts (SOF9 / SOF10, QM coder with DAC conditioning, as libjpeg's jdarith.c), 8 or 12-bit, 1 / 3 / 4 components,
any sampling factors, restart intervals. Reconstruction matches libjpeg-turbo's defaults bit for bit: the islow
integer IDCT, "fancy" (triangle) upsampling for 2x1 / 1x2 / 2x2 chroma, the fixed-point YCbCr -> RGB tables, Adobe
CMYK / YCCK; lossless JPEG (SOF3, 2 – 16 bit) as libjpeg-turbo 3 decodes it. Not decoded (JpegError): SOF11 (arithmetic
lossless), hierarchical."""

from __future__ import annotations

import struct

ZZ = [0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21,
      28, 35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61,
      54, 47, 55, 62, 63] + [63] * 16  # natural order, padded like libjpeg's for corrupt runs
MAX_PIXELS = 2_100_000  # pure Python, ~1 s per megapixel: up to 1920x1080 by default
MAX_DC_PIXELS = 16_000_000  # 1/8-scale DC preview of bigger sequential JPEGs (entropy decode only, ~0.2 – 0.45 s / MP)
MAX_DC_PROGRESSIVE_PIXELS = 120_000_000  # progressive: only the DC scans are read
MAX_DC_ARITH_PIXELS = 6_000_000  # sequential arithmetic: the QM decoder walks every coefficient (~1.4 s / MP)


class JpegError(ValueError):
    pass


def _huff_table(counts, symbols):
    """16-bit peek tables: length (0 = invalid code) and symbol."""
    lens, syms = bytearray(65536), bytearray(65536)
    code, k = 0, 0
    for ln in range(1, 17):
        for _ in range(counts[ln - 1]):
            if k >= len(symbols):
                raise JpegError("DHT: fewer symbols than counts")
            if code >= 1 << ln:
                raise JpegError("DHT: over-subscribed code")
            lo = code << (16 - ln)
            n = 1 << (16 - ln)
            lens[lo:lo + n] = bytes((ln,)) * n
            syms[lo:lo + n] = bytes((symbols[k],)) * n
            code += 1
            k += 1
        code <<= 1
    return lens, syms


class _Bits:
    """MSB-first reader over one entropy-coded segment (byte stuffing already removed); reads past the end give 0
    bits and set `over` (libjpeg pads the same way, finishes that MCU and skips the rest of the interval)."""
    __slots__ = ("d", "p", "n", "over")

    def __init__(self, d: bytes):
        self.d = d + bytes(264)  # zero padding for a whole block decoded past the end (64 x 32 bits + slack)
        self.p = 0
        self.n = len(d) * 8
        self.over = False

    def peek16(self):
        p = self.p
        b = p >> 3
        return (int.from_bytes(self.d[b:b + 3], "big") >> (8 - (p & 7))) & 0xFFFF

    def get(self, n):
        if not n:
            return 0
        p = self.p
        b = p >> 3
        v = (int.from_bytes(self.d[b:b + 4], "big") >> (32 - (p & 7) - n)) & ((1 << n) - 1)
        self.p = p + n
        if self.p > self.n:
            self.over = True
        return v

    def sym(self, t):
        pk = self.peek16()
        ln = t[0][pk]
        if not ln:
            raise JpegError("bad Huffman code")
        self.p += ln
        if self.p > self.n:
            self.over = True
        return t[1][pk]

    def receive_extend(self, s):
        if not s:
            return 0
        if s > 16:
            raise JpegError(f"coefficient magnitude category {s}")
        v = self.get(s)
        return v if v >= 1 << (s - 1) else v - (1 << s) + 1


# T.81 Table D.2 (QM coder probability estimation), packed as libjpeg's jaricom.c: Qe << 16 | Next_Index_MPS << 8 |
# Switch_MPS << 7 | Next_Index_LPS; entry 113 is the fixed 0.5 estimate used for signs and DC refinement bits
_QE = [
    (0x5a1d, 1, 1, 1), (0x2586, 14, 2, 0), (0x1114, 16, 3, 0), (0x080b, 18, 4, 0), (0x03d8, 20, 5, 0),
    (0x01da, 23, 6, 0), (0x00e5, 25, 7, 0), (0x006f, 28, 8, 0), (0x0036, 30, 9, 0), (0x001a, 33, 10, 0),
    (0x000d, 35, 11, 0), (0x0006, 9, 12, 0), (0x0003, 10, 13, 0), (0x0001, 12, 13, 0), (0x5a7f, 15, 15, 1),
    (0x3f25, 36, 16, 0), (0x2cf2, 38, 17, 0), (0x207c, 39, 18, 0), (0x17b9, 40, 19, 0), (0x1182, 42, 20, 0),
    (0x0cef, 43, 21, 0), (0x09a1, 45, 22, 0), (0x072f, 46, 23, 0), (0x055c, 48, 24, 0), (0x0406, 49, 25, 0),
    (0x0303, 51, 26, 0), (0x0240, 52, 27, 0), (0x01b1, 54, 28, 0), (0x0144, 56, 29, 0), (0x00f5, 57, 30, 0),
    (0x00b7, 59, 31, 0), (0x008a, 60, 32, 0), (0x0068, 62, 33, 0), (0x004e, 63, 34, 0), (0x003b, 32, 35, 0),
    (0x002c, 33, 9, 0), (0x5ae1, 37, 37, 1), (0x484c, 64, 38, 0), (0x3a0d, 65, 39, 0), (0x2ef1, 67, 40, 0),
    (0x261f, 68, 41, 0), (0x1f33, 69, 42, 0), (0x19a8, 70, 43, 0), (0x1518, 72, 44, 0), (0x1177, 73, 45, 0),
    (0x0e74, 74, 46, 0), (0x0bfb, 75, 47, 0), (0x09f8, 77, 48, 0), (0x0861, 78, 49, 0), (0x0706, 79, 50, 0),
    (0x05cd, 48, 51, 0), (0x04de, 50, 52, 0), (0x040f, 50, 53, 0), (0x0363, 51, 54, 0), (0x02d4, 52, 55, 0),
    (0x025c, 53, 56, 0), (0x01f8, 54, 57, 0), (0x01a4, 55, 58, 0), (0x0160, 56, 59, 0), (0x0125, 57, 60, 0),
    (0x00f6, 58, 61, 0), (0x00cb, 59, 62, 0), (0x00ab, 61, 63, 0), (0x008f, 61, 32, 0), (0x5b12, 65, 65, 1),
    (0x4d04, 80, 66, 0), (0x412c, 81, 67, 0), (0x37d8, 82, 68, 0), (0x2fe8, 83, 69, 0), (0x293c, 84, 70, 0),
    (0x2379, 86, 71, 0), (0x1edf, 87, 72, 0), (0x1aa9, 87, 73, 0), (0x174e, 72, 74, 0), (0x1424, 72, 75, 0),
    (0x119c, 74, 76, 0), (0x0f6b, 74, 77, 0), (0x0d51, 75, 78, 0), (0x0bb6, 77, 79, 0), (0x0a40, 77, 48, 0),
    (0x5832, 80, 81, 1), (0x4d1c, 88, 82, 0), (0x438e, 89, 83, 0), (0x3bdd, 90, 84, 0), (0x34ee, 91, 85, 0),
    (0x2eae, 92, 86, 0), (0x299a, 93, 87, 0), (0x2516, 86, 71, 0), (0x5570, 88, 89, 1), (0x4ca9, 95, 90, 0),
    (0x44d9, 96, 91, 0), (0x3e22, 97, 92, 0), (0x3824, 99, 93, 0), (0x32b4, 99, 94, 0), (0x2e17, 93, 86, 0),
    (0x56a8, 95, 96, 1), (0x4f46, 101, 97, 0), (0x47e5, 102, 98, 0), (0x41cf, 103, 99, 0), (0x3c3d, 104, 100, 0),
    (0x375e, 99, 93, 0), (0x5231, 105, 102, 0), (0x4c0f, 106, 103, 0), (0x4639, 107, 104, 0), (0x415e, 103, 99, 0),
    (0x5627, 105, 106, 1), (0x50e7, 108, 107, 0), (0x4b85, 109, 103, 0), (0x5597, 110, 109, 0), (0x504f, 111, 107, 0),
    (0x5a10, 110, 111, 1), (0x5522, 112, 109, 0), (0x59eb, 112, 111, 1), (0x5a1d, 113, 113, 0)]
_QE_V = [qe for qe, _l, _m, _s in _QE]
_QE_NL = [lps | (sw << 7) for _q, lps, _m, sw in _QE]
_QE_NM = [mps for _q, _l, mps, _s in _QE]


class _Arith:
    """T.81 Annex D QM decoder over one entropy-coded segment (unstuffed, split at RSTn): past the end it reads zero
    bytes, as libjpeg does once it has hit a marker. ct == -1 is libjpeg's "bad code, skip the rest of the interval"."""
    __slots__ = ("d", "p", "c", "a", "ct", "fixed")

    def __init__(self, d: bytes):
        self.d = d
        self.p = 0
        self.c = 0
        self.a = 0
        self.ct = -16  # two initial bytes fill C
        self.fixed = bytearray((113,))

    def bit(self, st, i):
        a, c, ct = self.a, self.c, self.ct
        while a < 0x8000:
            ct -= 1
            if ct < 0:
                p = self.p
                c = (c << 8) | (self.d[p] if p < len(self.d) else 0)
                self.p = p + 1
                ct += 8
                if ct < 0:
                    ct += 1
                    if not ct:
                        a = 0x8000
            a <<= 1
        sv = st[i]
        s = sv & 0x7F
        qe = _QE_V[s]
        a -= qe
        t = a << ct
        if c >= t:
            c -= t
            if a < qe:
                st[i] = (sv & 0x80) ^ _QE_NM[s]
            else:
                st[i] = (sv & 0x80) ^ _QE_NL[s]
                sv ^= 0x80
            a = qe
        elif a < 0x8000:
            if a < qe:
                st[i] = (sv & 0x80) ^ _QE_NL[s]
                sv ^= 0x80
            else:
                st[i] = (sv & 0x80) ^ _QE_NM[s]
        self.a, self.c, self.ct = a, c, ct
        return sv >> 7


def _s16(v):
    v &= 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


def _segments(d: bytes, p: int):
    """Entropy-coded bytes from p up to the next non-RST marker -> (list of unstuffed segments split at RSTn, end)."""
    segs, cur, q = [], bytearray(), p
    while True:
        f = d.find(b"\xff", q)
        if f < 0 or f + 1 >= len(d):
            cur += d[q:f if f >= 0 else len(d)]  # a lone 0xFF at the very end is a fill byte, not data
            segs.append(bytes(cur))
            return segs, len(d)
        cur += d[q:f]
        m = d[f + 1]
        if m == 0:
            cur.append(0xFF)
            q = f + 2
        elif 0xD0 <= m <= 0xD7:
            segs.append(bytes(cur))
            cur = bytearray()
            q = f + 2
        elif m == 0xFF:
            q = f + 1  # fill byte
        else:
            segs.append(bytes(cur))
            return segs, f


# islow IDCT constants (CONST_BITS 13, PASS1_BITS 2)
F0298, F0390, F0541, F0765, F0899, F1175 = 2446, 3196, 4433, 6270, 7373, 9633
F1501, F1847, F1961, F2053, F2562, F3072 = 12299, 15137, 16069, 16819, 20995, 25172
_CLAMP = bytes(max(0, min(255, (i - 1024 if i >= 512 else i) + 128)) for i in range(1024))
_CLAMP12 = [max(0, min(4095, (i - 16384 if i >= 8192 else i) + 2048)) for i in range(16384)]


def _idct(c, q, out, o, stride):
    """libjpeg jpeg_idct_islow on natural-order coefficients c with quant table q -> 8x8 samples into out[o::stride]."""
    ws = [0] * 64
    for x in range(8):
        if not (c[8 + x] or c[16 + x] or c[24 + x] or c[32 + x] or c[40 + x] or c[48 + x] or c[56 + x]):
            dc = (c[x] * q[x]) << 2
            for k in range(x, 64, 8):
                ws[k] = dc
            continue
        z2 = c[16 + x] * q[16 + x]
        z3 = c[48 + x] * q[48 + x]
        z1 = (z2 + z3) * F0541
        t2 = z1 - z3 * F1847
        t3 = z1 + z2 * F0765
        z2 = c[x] * q[x]
        z3 = c[32 + x] * q[32 + x]
        t0 = (z2 + z3) << 13
        t1 = (z2 - z3) << 13
        t10, t13, t11, t12 = t0 + t3, t0 - t3, t1 + t2, t1 - t2
        t0 = c[56 + x] * q[56 + x]
        t1 = c[40 + x] * q[40 + x]
        t2 = c[24 + x] * q[24 + x]
        t3 = c[8 + x] * q[8 + x]
        z1, z2, z3, z4 = t0 + t3, t1 + t2, t0 + t2, t1 + t3
        z5 = (z3 + z4) * F1175
        t0 *= F0298
        t1 *= F2053
        t2 *= F3072
        t3 *= F1501
        z1 *= -F0899
        z2 *= -F2562
        z3 = z3 * -F1961 + z5
        z4 = z4 * -F0390 + z5
        t0 += z1 + z3
        t1 += z2 + z4
        t2 += z2 + z3
        t3 += z1 + z4
        ws[x] = (t10 + t3 + 1024) >> 11
        ws[56 + x] = (t10 - t3 + 1024) >> 11
        ws[8 + x] = (t11 + t2 + 1024) >> 11
        ws[48 + x] = (t11 - t2 + 1024) >> 11
        ws[16 + x] = (t12 + t1 + 1024) >> 11
        ws[40 + x] = (t12 - t1 + 1024) >> 11
        ws[24 + x] = (t13 + t0 + 1024) >> 11
        ws[32 + x] = (t13 - t0 + 1024) >> 11
    cl = _CLAMP
    for y in range(0, 64, 8):
        r0, r1, r2, r3, r4, r5, r6, r7 = ws[y:y + 8]
        if not (r1 or r2 or r3 or r4 or r5 or r6 or r7):
            v = cl[((r0 + 16) >> 5) & 1023]
            out[o:o + 8] = bytes((v,)) * 8
            o += stride
            continue
        z1 = (r2 + r6) * F0541
        t2 = z1 - r6 * F1847
        t3 = z1 + r2 * F0765
        t0 = (r0 + r4) << 13
        t1 = (r0 - r4) << 13
        t10, t13, t11, t12 = t0 + t3, t0 - t3, t1 + t2, t1 - t2
        z1, z2, z3, z4 = r7 + r1, r5 + r3, r7 + r3, r5 + r1
        z5 = (z3 + z4) * F1175
        t0 = r7 * F0298
        t1 = r5 * F2053
        t2 = r3 * F3072
        t3 = r1 * F1501
        z1 *= -F0899
        z2 *= -F2562
        z3 = z3 * -F1961 + z5
        z4 = z4 * -F0390 + z5
        t0 += z1 + z3
        t1 += z2 + z4
        t2 += z2 + z3
        t3 += z1 + z4
        out[o:o + 8] = bytes((cl[((t10 + t3 + 131072) >> 18) & 1023], cl[((t11 + t2 + 131072) >> 18) & 1023],
                              cl[((t12 + t1 + 131072) >> 18) & 1023], cl[((t13 + t0 + 131072) >> 18) & 1023],
                              cl[((t13 - t0 + 131072) >> 18) & 1023], cl[((t12 - t1 + 131072) >> 18) & 1023],
                              cl[((t11 - t2 + 131072) >> 18) & 1023], cl[((t10 - t3 + 131072) >> 18) & 1023]))
        o += stride


def _idct12(c, q, out, o, stride):
    """12-bit jpeg_idct_islow (PASS1_BITS 1, RANGE_MASK 16383, centre 2048) -> 8x8 samples into the list out."""
    ws = [0] * 64
    for x in range(8):
        if not (c[8 + x] or c[16 + x] or c[24 + x] or c[32 + x] or c[40 + x] or c[48 + x] or c[56 + x]):
            dc = (c[x] * q[x]) << 1
            for k in range(x, 64, 8):
                ws[k] = dc
            continue
        z2 = c[16 + x] * q[16 + x]
        z3 = c[48 + x] * q[48 + x]
        z1 = (z2 + z3) * F0541
        t2 = z1 - z3 * F1847
        t3 = z1 + z2 * F0765
        z2 = c[x] * q[x]
        z3 = c[32 + x] * q[32 + x]
        t0 = (z2 + z3) << 13
        t1 = (z2 - z3) << 13
        t10, t13, t11, t12 = t0 + t3, t0 - t3, t1 + t2, t1 - t2
        t0 = c[56 + x] * q[56 + x]
        t1 = c[40 + x] * q[40 + x]
        t2 = c[24 + x] * q[24 + x]
        t3 = c[8 + x] * q[8 + x]
        z1, z2, z3, z4 = t0 + t3, t1 + t2, t0 + t2, t1 + t3
        z5 = (z3 + z4) * F1175
        t0 *= F0298
        t1 *= F2053
        t2 *= F3072
        t3 *= F1501
        z1 *= -F0899
        z2 *= -F2562
        z3 = z3 * -F1961 + z5
        z4 = z4 * -F0390 + z5
        t0 += z1 + z3
        t1 += z2 + z4
        t2 += z2 + z3
        t3 += z1 + z4
        ws[x] = (t10 + t3 + 2048) >> 12
        ws[56 + x] = (t10 - t3 + 2048) >> 12
        ws[8 + x] = (t11 + t2 + 2048) >> 12
        ws[48 + x] = (t11 - t2 + 2048) >> 12
        ws[16 + x] = (t12 + t1 + 2048) >> 12
        ws[40 + x] = (t12 - t1 + 2048) >> 12
        ws[24 + x] = (t13 + t0 + 2048) >> 12
        ws[32 + x] = (t13 - t0 + 2048) >> 12
    cl = _CLAMP12
    for y in range(0, 64, 8):
        r0, r1, r2, r3, r4, r5, r6, r7 = ws[y:y + 8]
        if not (r1 or r2 or r3 or r4 or r5 or r6 or r7):
            v = cl[((r0 + 8) >> 4) & 16383]
            out[o:o + 8] = [v] * 8
            o += stride
            continue
        z1 = (r2 + r6) * F0541
        t2 = z1 - r6 * F1847
        t3 = z1 + r2 * F0765
        t0 = (r0 + r4) << 13
        t1 = (r0 - r4) << 13
        t10, t13, t11, t12 = t0 + t3, t0 - t3, t1 + t2, t1 - t2
        z1, z2, z3, z4 = r7 + r1, r5 + r3, r7 + r3, r5 + r1
        z5 = (z3 + z4) * F1175
        t0 = r7 * F0298
        t1 = r5 * F2053
        t2 = r3 * F3072
        t3 = r1 * F1501
        z1 *= -F0899
        z2 *= -F2562
        z3 = z3 * -F1961 + z5
        z4 = z4 * -F0390 + z5
        t0 += z1 + z3
        t1 += z2 + z4
        t2 += z2 + z3
        t3 += z1 + z4
        out[o:o + 8] = [cl[((t10 + t3 + 65536) >> 17) & 16383], cl[((t11 + t2 + 65536) >> 17) & 16383],
                        cl[((t12 + t1 + 65536) >> 17) & 16383], cl[((t13 + t0 + 65536) >> 17) & 16383],
                        cl[((t13 - t0 + 65536) >> 17) & 16383], cl[((t12 - t1 + 65536) >> 17) & 16383],
                        cl[((t11 - t2 + 65536) >> 17) & 16383], cl[((t10 - t3 + 65536) >> 17) & 16383]]
        o += stride



NEVER = [-1] * 64
NEVER0 = [0] * 64


class _Comp:
    __slots__ = ("id", "h", "v", "tq", "bw", "bh", "w", "hgt", "coefs", "pred", "dc", "ac", "bits", "prev_bits", "dcctx", "planes",
                 "first", "prev")

    def __init__(self, cid, h, v, tq):
        self.id, self.h, self.v, self.tq = cid, h, v, tq
        self.pred = self.dcctx = 0
        self.planes = self.prev = None
        self.first = True


class Decoder:
    def __init__(self, data: bytes, tables: bytes | None = None, max_pixels: int = MAX_PIXELS, dc_only: bool = False):
        """dc_only: a 1/8-scale image from the DC coefficients alone (each 8x8 block -> one sample, libjpeg's 1x1
        IDCT; chroma box-upsampled). Sequential scans are still entropy-decoded in full (that is the only way through
        them), progressive AC scans are skipped, and no coefficient blocks are kept: the cheap preview for big photos."""
        self.dc_only = dc_only
        self.d = data
        self.qt = {}
        self.ht = {}
        self.restart = 0
        self.adobe = None
        self.jfif = False
        self.frame = None
        self.max_pixels = max_pixels
        self.notes = []
        self.arith = False
        self.lossless = False
        self.precision = 8
        self.p12 = False
        self.full = None
        self.dac_l, self.dac_u, self.dac_k = [0] * 16, [1] * 16, [5] * 16  # DAC conditioning (T.81 defaults)
        self.dcstats, self.acstats = {}, {}
        if tables:  # TIFF JPEGTables: an abbreviated table-specification stream
            self._markers(tables, tables_only=True)

    # ---------------------------------------------------------------- markers
    def _markers(self, d, tables_only=False):
        if d[:2] != b"\xff\xd8":
            raise JpegError("no SOI")
        p = 2
        while p + 4 <= len(d):
            if d[p] != 0xFF:
                p += 1
                continue
            m = d[p + 1]
            if m == 0xFF:
                p += 1
                continue
            if m == 0xD9:
                return
            if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                p += 2
                continue
            ln = struct.unpack_from(">H", d, p + 2)[0]
            body = d[p + 4:p + 2 + ln]
            if ln < 2 or len(body) < ln - 2:
                if self.frame and getattr(self, "scan_no", 0) and not tables_only:
                    self.notes.append(f"file ends inside marker 0xFF{m:02X}; decoded the scans before it")
                    return
                raise JpegError(f"marker 0xFF{m:02X} runs past the end")
            p += 2 + ln
            if m == 0xDB:
                self._dqt(body)
            elif m == 0xC4:
                self._dht(body)
            elif m == 0xDD:
                self.restart = struct.unpack_from(">H", body)[0]
            elif m == 0xE0 and body[:5] == b"JFIF\0":
                self.jfif = True
            elif m == 0xEE and body[:5] == b"Adobe" and len(body) >= 12:
                self.adobe = body[11]
            elif m == 0xCC:
                self._dac(body)
            elif m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC9, 0xCA):
                if tables_only:
                    raise JpegError("frame header inside JPEGTables")
                self._sof(m, body)
            elif 0xC3 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                raise JpegError({0xCB: "arithmetic lossless JPEG"}.get(m, f"SOF 0xFF{m:02X} (hierarchical)")
                                + " not decoded")
            elif m == 0xDA:
                if not self.frame:
                    raise JpegError("scan before the frame header")
                p = self._sos(body, d, p)
        if not tables_only and not self.frame:
            raise JpegError("no frame header")

    def _dqt(self, b):
        p = 0
        while p < len(b):
            pq, tq = b[p] >> 4, b[p] & 15
            n = 128 if pq else 64
            if p + 1 + n > len(b):
                raise JpegError("DQT truncated")
            vals = struct.unpack_from(">64H", b, p + 1) if pq else b[p + 1:p + 65]
            q = [0] * 64
            for i in range(64):
                q[ZZ[i]] = vals[i]
            self.qt[tq] = q
            p += 1 + n

    def _dht(self, b):
        p = 0
        while p + 17 <= len(b):
            tc, th = b[p] >> 4, b[p] & 15
            counts = b[p + 1:p + 17]
            n = sum(counts)
            syms = b[p + 17:p + 17 + n]
            if len(syms) < n:
                raise JpegError("DHT truncated")
            self.ht[(tc, th)] = _huff_table(counts, syms)
            p += 17 + n

    def _dac(self, b):
        for p in range(0, len(b) - 1, 2):
            tc, tb, cs = b[p] >> 4, b[p] & 15, b[p + 1]
            if tc:
                self.dac_k[tb] = cs
            else:
                self.dac_l[tb], self.dac_u[tb] = cs & 15, cs >> 4

    def _sof(self, m, b):
        if self.frame:
            raise JpegError("second frame header")
        if len(b) < 6:
            raise JpegError("frame header truncated")
        prec, h, w, nc = struct.unpack_from(">BHHB", b)
        self.lossless = m == 0xC3
        self.precision = prec
        if self.lossless and not 2 <= prec <= 16:
            raise JpegError(f"lossless JPEG with {prec}-bit samples (libjpeg allows 2 – 16)")
        if prec not in (8, 12) and not self.lossless:
            raise JpegError(f"{prec}-bit DCT samples (only 8 and 12 exist)")
        self.p12 = prec == 12 and not self.lossless
        if not w or not h:
            raise JpegError("zero width / height (DNL) not decoded")
        if w * h > self.max_pixels * (64 if self.dc_only and not self.lossless else 1):
            raise JpegError(f"{w}x{h} exceeds the pure-Python decode budget ({self.max_pixels} pixels)")
        if (nc not in (1, 3, 4) and not (self.lossless and nc == 2)) or len(b) < 6 + 3 * nc:
            raise JpegError(f"{nc} components not decoded")
        comps = [_Comp(b[6 + 3 * i], b[7 + 3 * i] >> 4, b[7 + 3 * i] & 15, b[8 + 3 * i]) for i in range(nc)]
        if any(not (1 <= c.h <= 4 and 1 <= c.v <= 4) for c in comps):
            raise JpegError("bad sampling factors")
        self.hmax, self.vmax = max(c.h for c in comps), max(c.v for c in comps)
        bs = 1 if self.lossless else 8  # lossless: one sample per "block"
        self.mcux = -(-w // (bs * self.hmax))
        self.mcuy = -(-h // (bs * self.vmax))
        for c in comps:
            c.w = -(-w * c.h // self.hmax)  # downsampled size
            c.hgt = -(-h * c.v // self.vmax)
            c.bw, c.bh = self.mcux * c.h, self.mcuy * c.v
            c.coefs = [None] * (c.bw * c.bh) if not self.lossless else None
        self.frame = (m, w, h, comps)
        self.progressive = m in (0xC2, 0xCA)
        self.arith = m in (0xC9, 0xCA)
        # progression status for libjpeg's block smoothing: per component, the Al each zigzag coefficient is known
        # to (-1: never seen) now and before that component's latest scan; the scan count; the last iMCU row the
        # latest scan decoded with data left (rows below it fall back to the previous status)
        for c in comps:
            c.bits, c.prev_bits = [-1] * 64, [0] * 64
        self.scan_no = 0
        self.last_good = 0

    # ---------------------------------------------------------------- scans
    def _sos(self, b, d, p):
        ns = b[0] if b else 0
        if not 1 <= ns <= 4 or len(b) < 4 + 2 * ns:
            raise JpegError("bad scan header")
        _m, w, h, comps = self.frame
        byid = {c.id: c for c in comps}
        sc = []
        for i in range(ns):
            c = byid.get(b[1 + 2 * i])
            if c is None:
                raise JpegError("scan names an unknown component")
            c.dc, c.ac = b[2 + 2 * i] >> 4, b[2 + 2 * i] & 15
            sc.append(c)
        ss, se, ah, al = b[1 + 2 * ns], b[2 + 2 * ns], b[3 + 2 * ns] >> 4, b[3 + 2 * ns] & 15
        segs, end = _segments(d, p)
        if self.lossless:
            self.scan_no += 1
            self._scan_lossless(sc, ss, se, ah, al, segs)
            return end
        if not self.progressive:
            ss, se, ah, al = 0, 63, 0, 0
        elif ss > se or se > 63 or (ss == 0 and se) or (ss and ns != 1):
            raise JpegError("bad progressive scan parameters")
        for c in sc:
            c.pred = 0
        self.eobrun = 0
        self.scan_no += 1
        if self.progressive:
            for c in sc:
                for k in range(min(ss, 1), max(se, 9) + 1):
                    c.prev_bits[k] = c.bits[k] if self.scan_no > 1 else 0
                for k in range(ss, se + 1):
                    c.bits[k] = al
        if self.dc_only and self.progressive and ss > 0:
            return end  # AC bands do not change the DC preview
        if ns == 1:
            c = sc[0]
            bx, by = -(-c.w // 8), -(-c.hgt // 8)
            nunits = bx * by
            imcu_units = bx * c.v

            def unit(i, c=c, bx=bx):
                return ((c, (i // bx) * c.bw + i % bx),)
        else:
            nunits = self.mcux * self.mcuy
            imcu_units = self.mcux
            offs = [(c, v * c.bw + hh) for c in sc for v in range(c.v) for hh in range(c.h)]

            def unit(i, offs=offs, mcux=self.mcux):
                my, mx = divmod(i, mcux)
                return [(c, my * c.v * c.bw + mx * c.h + o) for c, o in offs]
        if not self.progressive:
            fn = self._block_seq
        elif ss == 0:
            fn = self._block_dc_first if ah == 0 else self._block_dc_refine
        else:
            fn = self._block_ac_first if ah == 0 else self._block_ac_refine
        per = self.restart or nunits
        si = 0
        starved = False
        scratch = [0] * 64 if self.dc_only and not self.progressive else None
        if self.arith:
            if end >= len(d):
                self.notes.append("file ends inside an arithmetic-coded scan: the rest decoded from zero bits, as libjpeg "
                                  "does")
            return self._scan_arith(sc, segs, end, nunits, per, unit, imcu_units, scratch, ss, se, ah, al)
        for start in range(0, nunits, per or 1):
            if si >= len(segs):
                self.notes.append("entropy data ends before the last restart interval")
                if start and not starved:
                    # libjpeg finds no RSTn but the data was not short yet: it decodes the interval's first MCU
                    # from zero bits, then stops
                    br = _Bits(b"")
                    for c in sc:
                        c.pred = 0
                    self.eobrun = 0
                    self.last_good = start // imcu_units
                    try:
                        for c, bi in unit(start):
                            blk = c.coefs[bi]
                            if blk is None:
                                blk = c.coefs[bi] = [0] * (1 if self.dc_only else 64)
                            if scratch is not None:
                                fn(br, c, scratch, ss, se, ah, al)
                                c.coefs[bi] = scratch[0]
                            else:
                                fn(br, c, blk, ss, se, ah, al)
                    except JpegError:
                        pass
                break
            br = _Bits(segs[si])
            si += 1
            starved = False
            for c in sc:
                c.pred = 0
            self.eobrun = 0
            try:
                for ui in range(start, min(start + per, nunits)):
                    self.last_good = ui // imcu_units  # libjpeg: the row of the MCU in which the data ran out
                    for c, bi in unit(ui):
                        if scratch is not None:  # sequential, DC only: decode into a scratch block, keep the DC
                            fn(br, c, scratch, ss, se, ah, al)
                            c.coefs[bi] = scratch[0]
                            continue
                        blk = c.coefs[bi]
                        if blk is None:
                            blk = c.coefs[bi] = [0] * (1 if self.dc_only else 64)
                        fn(br, c, blk, ss, se, ah, al)
                    if br.over:
                        break
            except JpegError as ex:
                self.notes.append(f"scan damaged ({ex}); later blocks of this interval left as decoded so far")
            if br.over:
                self.notes.append("entropy data shorter than the scan needs (the rest of the interval left as is)")
                starved = True
                if si >= len(segs):
                    break  # libjpeg: out of data before a marker -> nothing more is decoded in this scan
        return end

    def _scan_lossless(self, sc, psv, se, ah, pt, segs):
        """Lossless (T.81 Annex H, Huffman) scan the way libjpeg-turbo 3 decodes it (jdlhuff.c / jddiffct.c /
        jdlossls.c): differences per sample (category 16 = 32768), predictors 1 – 7 with the 1-D first-row predictor
        2^(P-Pt-1) at the scan start and after every restart, 16-bit wrap, point transform Pt; once the data runs out
        every later MCU row is zero differences with the predictors reset."""
        if not 1 <= psv <= 7 or se or ah or pt >= self.precision:
            raise JpegError(f"bad lossless scan parameters (predictor {psv}, Se {se}, Ah {ah}, Pt {pt})")
        ns = len(sc)
        if ns > 1:
            mpr, mcu_rows, per_imcu = self.mcux, self.mcuy, 1
            layout = [(c, vy, hx) for c in sc for vy in range(c.v) for hx in range(c.h)]
        else:
            c = sc[0]
            mpr, mcu_rows, per_imcu = c.w, c.hgt, c.v
            layout = [(c, 0, 0)]
        tabs = {}
        for c in sc:
            t = self.ht.get((0, c.dc))
            if t is None:
                raise JpegError("missing Huffman table")
            tabs[c.id] = t
        if self.restart and self.restart % mpr:
            raise JpegError(f"restart interval {self.restart} is not a multiple of the {mpr} MCUs per row (libjpeg "
                            "refuses it in lossless mode)")
        rows_per_rst = self.restart // mpr if self.restart else 0
        init = 1 << (self.precision - pt - 1)
        for c in sc:
            if getattr(c, "planes", None) is None:
                c.planes = [None] * c.hgt
            c.first = True
            c.prev = None
        width = {c.id: (mpr * c.h if ns > 1 else mpr) for c in sc}
        si = 0
        br = _Bits(segs[0] if segs else b"")
        si = 1
        insufficient = False
        warned = False
        to_go = rows_per_rst
        total_imcu = self.mcuy
        for irow in range(total_imcu):
            n_mrows = 1 if ns > 1 else (per_imcu if irow < total_imcu - 1 else c.hgt - irow * per_imcu)
            dbuf = {c.id: [] for c in sc}
            for yo in range(n_mrows):
                if rows_per_rst:
                    if to_go == 0:
                        br = _Bits(segs[si] if si < len(segs) else b"")
                        if si < len(segs):
                            insufficient = False
                        si += 1
                        for cc in sc:
                            cc.first = True
                        to_go = rows_per_rst
                    to_go -= 1
                rowd = {c.id: [[0] * width[c.id] for _ in range(c.v if ns > 1 else 1)] for c in sc}
                if insufficient:
                    for cc in sc:
                        cc.first = True
                else:
                    try:
                        for mx in range(mpr):
                            for c, vy, hx in layout:
                                s_ = br.sym(tabs[c.id])
                                if s_ == 16:
                                    v = 32768
                                elif s_:
                                    v = br.receive_extend(s_)
                                else:
                                    v = 0
                                rowd[c.id][vy][mx * c.h + hx if ns > 1 else mx] = v
                    except JpegError as ex:
                        self.notes.append(f"lossless scan damaged ({ex}); the rest of the row left as zero differences")
                    if br.over:
                        insufficient = True
                        if not warned:
                            self.notes.append("lossless data shorter than the scan needs: the rest decoded as zero "
                                              "differences (mid-grey after the cut), as libjpeg does")
                            warned = True
                for c in sc:
                    dbuf[c.id].extend(rowd[c.id])
            for c in sc:
                rows = dbuf[c.id]
                y0 = irow * c.v if ns > 1 else irow * per_imcu
                for r, drow in enumerate(rows):
                    y = y0 + r
                    if y >= c.hgt:
                        break
                    c.planes[y] = c.prev = self._undiff(drow, c.prev, c, psv, init)
        sh = pt
        mask = 0xFF if self.precision <= 8 else 0xFFFF
        for c in sc:
            if sh or mask != 0xFFFF:
                c.planes = [[(v << sh) & mask for v in row] if row is not None else None for row in c.planes]

    @staticmethod
    def _undiff(d, prev, c, psv, init):
        w = c.w
        out = [0] * w
        if c.first or prev is None:
            ra = (d[0] + init) & 0xFFFF
            out[0] = ra
            for x in range(1, w):
                ra = (d[x] + ra) & 0xFFFF
                out[x] = ra
            c.first = False
            return out
        rb = prev[0]
        ra = (d[0] + rb) & 0xFFFF
        out[0] = ra
        if psv == 1:
            for x in range(1, w):
                ra = (d[x] + ra) & 0xFFFF
                out[x] = ra
            return out
        for x in range(1, w):
            rc, rb = rb, prev[x]
            if psv == 2:
                p = rb
            elif psv == 3:
                p = rc
            elif psv == 4:
                p = ra + rb - rc
            elif psv == 5:
                p = ra + ((rb - rc) >> 1)
            elif psv == 6:
                p = rb + ((ra - rc) >> 1)
            else:
                p = (ra + rb) >> 1
            ra = (d[x] + p) & 0xFFFF
            out[x] = ra
        return out

    def _lossless_output(self, colorspace):
        """Component planes (native precision, box-upsampled as libjpeg does in lossless mode) -> full-precision
        interleaved samples in self.full and the 8-bit (w, h, mode, bytes) for the preview."""
        _m, w, h, comps = self.frame
        prec = self.precision
        maxv = (1 << prec) - 1
        planes = []
        for c in comps:
            if getattr(c, "planes", None) is None:
                raise JpegError(f"component {c.id} has no scan")
            fh, fv = self.hmax // c.h, self.vmax // c.v
            if self.hmax % c.h or self.vmax % c.v:
                raise JpegError("fractional sampling factors (libjpeg does not upsample them)")
            flat = []
            zero = [0] * c.w
            for y in range(h):
                row = c.planes[min(y // fv, c.hgt - 1)] or zero
                if fh == 1:
                    flat.extend(row[:w])
                else:
                    flat.extend([v for v in row for _ in range(fh)][:w])
            planes.append(flat)
        return self._deep_output(planes, w, h, colorspace)

    def _deep_output(self, planes, w, h, colorspace):
        """Full-size planes at native precision (lossless 2 – 16 bit, or 12-bit DCT) -> self.full (interleaved
        samples after libjpeg's colour conversion) and the 8-bit (w, h, mode, bytes) preview."""
        comps = self.frame[3]
        prec = self.precision
        maxv = (1 << prec) - 1
        sbits = 8 if prec <= 8 else 12 if prec <= 12 else 16  # libjpeg's sample size
        what = "lossless" if self.lossless else f"{prec}-bit"
        nc = len(comps)
        if nc == 2:  # DNG-style LJ92 tiles: two interleaved columns of one raster
            self.notes.append("two-component lossless JPEG shown as one grey raster with the components interleaved "
                              f"column by column ({2 * w}x{h}), as DNG tiles store them")
            planes, w, nc = [[v for pair in zip(*planes) for v in pair]], 2 * w, 1
        mode = "L" if nc == 1 else "RGB" if nc == 3 else "CMYK"
        if nc == 3:
            ids = bytes(c.id for c in comps)
            rgb = False if self.jfif else self.adobe == 0 if self.adobe is not None else ids == b"RGB"
            if colorspace:
                rgb = colorspace == "RGB"
            if not rgb:
                planes = _ycc_generic(planes, sbits)
                if self.lossless:
                    self.notes.append("lossless YCbCr: converted to RGB with libjpeg's lossy-mode tables for the "
                                      f"{sbits}-bit sample size (libjpeg-turbo itself refuses colour conversion in "
                                      "lossless mode)")
        elif nc == 4:
            if self.adobe == 2 and not colorspace:  # YCCK: YCbCr -> RGB, inverted, K kept (then Adobe-inverted)
                if self.lossless:
                    raise JpegError(f"{what} YCCK not decoded")
                rgb3 = _ycc_generic(planes[:3], sbits)
                planes = [[maxv - v for v in pl] for pl in rgb3] + [planes[3]]
            if self.adobe is not None and not colorspace:
                planes = [[maxv - v for v in pl] for pl in planes]
        n = w * h
        full = [0] * (n * nc)
        for i, pl in enumerate(planes):
            full[i::nc] = pl
        self.full = (mode, prec, full)
        if prec == 8:
            px = bytes(full)
        elif prec > 8:
            sh = prec - 8
            px = bytes(min(255, v >> sh) for v in full)
        else:
            px = bytes(min(255, (v * 255 + maxv // 2) // maxv) for v in full)
        return w, h, mode, px

    def _scan_arith(self, sc, segs, end, nunits, per, unit, imcu_units, scratch, ss, se, ah, al):
        """Arithmetic-coded scan (jdarith.c): statistics bins per table, reset with the DC predictions at the scan
        start and at every restart; a marker or the end of the data reads as zero bits (libjpeg decodes every MCU,
        there is no "insufficient data" stop)."""
        dc_tabs = {c.dc for c in sc} if not self.progressive or (ss == 0 and ah == 0) else ()
        ac_tabs = {c.ac for c in sc} if not self.progressive or ss else ()
        if any(t > 3 for t in dc_tabs) or any(t > 3 for t in ac_tabs):
            raise JpegError("arithmetic conditioning table number over 3")
        if not self.progressive:
            fn = self._ablock_seq
        elif ss == 0:
            fn = self._ablock_dc_first if ah == 0 else self._ablock_dc_refine
        else:
            fn = self._ablock_ac_first if ah == 0 else self._ablock_ac_refine
        if len(segs) < -(-nunits // per):
            self.notes.append("entropy data ends before the last restart interval (decoded from zero bits)")
        si = 0
        for start in range(0, nunits, per):
            ar = _Arith(segs[si] if si < len(segs) else b"")
            si += 1
            for t in dc_tabs:
                self.dcstats[t] = bytearray(64)
            for t in ac_tabs:
                self.acstats[t] = bytearray(256)
            if dc_tabs:
                for c in sc:
                    c.pred = c.dcctx = 0
            for ui in range(start, min(start + per, nunits)):
                for c, bi in unit(ui):
                    if scratch is not None:
                        scratch[:] = NEVER0
                        fn(ar, c, scratch, ss, se, ah, al)
                        c.coefs[bi] = scratch[0]
                        continue
                    blk = c.coefs[bi]
                    if blk is None:
                        blk = c.coefs[bi] = [0] * (1 if self.dc_only else 64)
                    fn(ar, c, blk, ss, se, ah, al)
            if ar.ct == -1:
                self.notes.append("bad arithmetic code (corrupt data): the rest of the restart interval left as decoded "
                                  "so far, as libjpeg does")
        self.last_good = (nunits - 1) // imcu_units
        return end

    def _adc(self, ar, c):
        """Figures F.19 – F.24: one DC difference added to the component's prediction (16-bit wrap like libjpeg)."""
        st = self.dcstats[c.dc]
        bit = ar.bit
        i = c.dcctx
        if not bit(st, i):
            c.dcctx = 0
            return True
        sign = bit(st, i + 1)
        i += 2 + sign
        m = bit(st, i)
        if m:
            i = 20
            while bit(st, i):
                m <<= 1
                if m == 0x8000:
                    ar.ct = -1
                    return False
                i += 1
        if m < (1 << self.dac_l[c.dc]) >> 1:
            c.dcctx = 0
        elif m > (1 << self.dac_u[c.dc]) >> 1:
            c.dcctx = 12 + sign * 4
        else:
            c.dcctx = 4 + sign * 4
        v = m
        i += 14
        m >>= 1
        while m:
            if bit(st, i):
                v |= m
            m >>= 1
        v += 1
        c.pred = (c.pred + (-v if sign else v)) & 0xFFFF
        return True

    def _aac(self, ar, c, blk, ss, se, al):
        """Figure F.20: AC coefficients ss..se of one block (first pass when progressive)."""
        st = self.acstats[c.ac]
        bit = ar.bit
        kk = self.dac_k[c.ac]
        fixed = ar.fixed
        k = ss
        while k <= se:
            i = 3 * (k - 1)
            if bit(st, i):
                break  # EOB
            while not bit(st, i + 1):
                i += 3
                k += 1
                if k > se:
                    ar.ct = -1
                    return
            sign = bit(fixed, 0)
            i += 2
            m = bit(st, i)
            if m and bit(st, i):
                m <<= 1
                i = 189 if k <= kk else 217
                while bit(st, i):
                    m <<= 1
                    if m == 0x8000:
                        ar.ct = -1
                        return
                    i += 1
            v = m
            i += 14
            m >>= 1
            while m:
                if bit(st, i):
                    v |= m
                m >>= 1
            v += 1
            blk[ZZ[k]] = _s16((-v if sign else v) << al)
            k += 1

    def _ablock_seq(self, ar, c, blk, ss, se, ah, al):
        if ar.ct == -1:
            return
        if not self._adc(ar, c):
            return
        blk[0] = _s16(c.pred)
        self._aac(ar, c, blk, 1, 63, 0)

    def _ablock_dc_first(self, ar, c, blk, ss, se, ah, al):
        if ar.ct == -1:
            return
        if self._adc(ar, c):
            blk[0] = _s16(c.pred << al)

    def _ablock_dc_refine(self, ar, c, blk, ss, se, ah, al):
        if ar.bit(ar.fixed, 0):  # libjpeg does not check the error state here
            blk[0] |= 1 << al

    def _ablock_ac_first(self, ar, c, blk, ss, se, ah, al):
        if ar.ct == -1:
            return
        self._aac(ar, c, blk, ss, se, al)

    def _ablock_ac_refine(self, ar, c, blk, ss, se, ah, al):
        if ar.ct == -1:
            return
        st = self.acstats[c.ac]
        bit = ar.bit
        p1, m1 = 1 << al, -1 << al
        kex = se
        while kex > 0 and not blk[ZZ[kex]]:
            kex -= 1
        k = ss
        while k <= se:
            i = 3 * (k - 1)
            if k > kex and bit(st, i):
                break  # EOB
            while True:
                z = ZZ[k]
                v = blk[z]
                if v:
                    if bit(st, i + 2):
                        blk[z] = _s16(v + (m1 if v < 0 else p1))
                    break
                if bit(st, i + 1):
                    blk[z] = m1 if bit(ar.fixed, 0) else p1
                    break
                i += 3
                k += 1
                if k > se:
                    ar.ct = -1
                    return
            k += 1

    def _block_seq(self, br, c, blk, ss, se, ah, al):
        dct, act = self.ht.get((0, c.dc)), self.ht.get((1, c.ac))
        if dct is None or act is None:
            raise JpegError("missing Huffman table")
        s = br.sym(dct)
        c.pred += br.receive_extend(s)
        blk[0] = c.pred
        k = 1
        while k < 64:
            rs = br.sym(act)
            r, s = rs >> 4, rs & 15
            if s:
                k += r
                blk[ZZ[k]] = br.receive_extend(s)
                k += 1
            elif r == 15:
                k += 16
            else:
                break

    def _block_dc_first(self, br, c, blk, ss, se, ah, al):
        t = self.ht.get((0, c.dc))
        if t is None:
            raise JpegError("missing Huffman table")
        c.pred += br.receive_extend(br.sym(t))
        blk[0] = c.pred << al

    def _block_dc_refine(self, br, c, blk, ss, se, ah, al):
        if br.get(1):
            blk[0] |= 1 << al

    def _block_ac_first(self, br, c, blk, ss, se, ah, al):
        if self.eobrun:
            self.eobrun -= 1
            return
        t = self.ht.get((1, c.ac))
        if t is None:
            raise JpegError("missing Huffman table")
        k = ss
        while k <= se:
            rs = br.sym(t)
            r, s = rs >> 4, rs & 15
            if s:
                k += r
                blk[ZZ[k]] = br.receive_extend(s) * (1 << al)
            elif r < 15:
                self.eobrun = (1 << r) - 1
                if r:
                    self.eobrun += br.get(r)
                break
            else:
                k += 15
            k += 1

    def _block_ac_refine(self, br, c, blk, ss, se, ah, al):
        p1, m1 = 1 << al, -1 << al
        k = ss
        if not self.eobrun:
            t = self.ht.get((1, c.ac))
            if t is None:
                raise JpegError("missing Huffman table")
            while k <= se:
                rs = br.sym(t)
                r, s = rs >> 4, rs & 15
                if s:
                    s = p1 if br.get(1) else m1
                elif r != 15:
                    self.eobrun = 1 << r
                    if r:
                        self.eobrun += br.get(r)
                    break
                while k <= se:
                    z = ZZ[k]
                    v = blk[z]
                    if v:
                        if br.get(1) and not v & p1:
                            blk[z] = v + p1 if v >= 0 else v + m1
                    else:
                        r -= 1
                        if r < 0:
                            break
                    k += 1
                if s:  # k may be se + 1 (even 64: ZZ is padded with 63 like jpeg_natural_order) on corrupt data
                    blk[ZZ[k]] = s
                k += 1
        if self.eobrun:
            while k <= se:
                z = ZZ[k]
                v = blk[z]
                if v and br.get(1) and not v & p1:
                    blk[z] = v + p1 if v >= 0 else v + m1
                k += 1
            self.eobrun -= 1

    # ---------------------------------------------------------------- output
    def _plane(self, c, coefs=None):
        """IDCT of every block -> (stride, bytearray) of the component's padded sample plane."""
        q = self.qt.get(c.tq)
        if q is None:
            raise JpegError(f"missing quantization table {c.tq}")
        stride = c.bw * 8
        out = [0] * (stride * c.bh * 8) if self.p12 else bytearray(stride * c.bh * 8)
        idct = _idct12 if self.p12 else _idct
        zero = None
        coefs = coefs or c.coefs
        for by in range(c.bh):
            for bx in range(c.bw):
                blk = coefs[by * c.bw + bx]
                if blk is None:
                    if zero is None:
                        zero = [0] * 64
                    blk = zero
                idct(blk, q, out, by * 8 * stride + bx * 8, stride)
        return stride, out

    # ---------------------------------------------------------------- block smoothing
    def _smoothing_ok(self):
        """libjpeg's smoothing_ok(): progressive, every component's DC at least partly known, the quantizers of the
        DC and first 9 AC coefficients non-zero, and some of those AC coefficients not yet known to full precision
        (an incomplete progressive file: a partial download, or a stream cut short)."""
        if not self.progressive or self.dc_only:
            return False
        useful = False
        for c in self.frame[3]:
            q = self.qt.get(c.tq)
            if q is None or any(q[i] == 0 for i in (0, 1, 8, 16, 9, 2, 3, 10, 17, 24)):
                return False
            if c.bits[0] < 0:
                return False
            if any(c.bits[k] for k in range(1, 10)):
                useful = True
        return useful

    def _smoothed(self, c):
        """libjpeg-turbo's decompress_smooth_data() (jdcoefct.c, 2.1+): for each block, the first AC coefficients that
        are still zero and not known exactly are estimated from the DC values of the 5x5 neighbouring blocks; when no
        AC data at all has arrived, the DC is re-estimated too (Gaussian-like kernel). Returns new coefficient blocks
        (quantized, natural order); the stored coefficients stay as decoded."""
        q = self.qt[c.tq]
        Q00, Q01, Q10, Q20, Q11, Q02 = q[0], q[1], q[8], q[16], q[9], q[2]
        Q03, Q12, Q21, Q30 = q[3], q[10], q[17], q[24]
        coefs, bw, v = c.coefs, c.bw, c.v
        total = self.mcuy
        hib, wib = -(-c.hgt // 8), -(-c.w // 8)
        last_col = wib - 1
        new = list(coefs)
        zero = [0] * 64

        def est(num, qv, al):
            pred = (((qv << 7) + num) if num >= 0 else ((qv << 7) - num)) // (qv << 8)
            if al > 0 and pred >= 1 << al:
                pred = (1 << al) - 1
            return pred if num >= 0 else -pred

        for irow in range(total):
            block_rows = v if irow < total - 1 else (hib % v or v)
            # rows after the one where the latest scan ran out of data use the status before that scan (libjpeg
            # latches -1, "never seen", when only one scan was read)
            bits = (c.prev_bits if self.scan_no > 1 else NEVER) if irow > self.last_good else c.bits
            change_dc = all(bits[k] == -1 for k in range(1, 10))
            image_block_rows = block_rows * total
            for br in range(block_rows):
                ibr = irow * block_rows + br
                row = irow * v + br
                prow = row - 1 if ibr > 0 else row
                pprow = row - 2 if ibr > 1 else prow
                nrow = row + 1 if ibr < image_block_rows - 1 else row
                nnrow = row + 2 if ibr < image_block_rows - 2 else nrow
                rows = [[(b[0] if b else 0) for b in coefs[r * bw:r * bw + bw]] for r in (pprow, prow, row, nrow, nnrow)]
                D = []
                for r in rows:
                    D += [r[0]] * 5
                for bn in range(wib):
                    blk = coefs[row * bw + bn]
                    ws = list(blk) if blk else list(zero)
                    if bn == 0 and bn < last_col:
                        for i, r in enumerate(rows):
                            D[5 * i + 3] = D[5 * i + 4] = r[1]
                    if bn + 1 < last_col:
                        for i, r in enumerate(rows):
                            D[5 * i + 4] = r[bn + 2]
                    (DC01, DC02, DC03, DC04, DC05, DC06, DC07, DC08, DC09, DC10, DC11, DC12, DC13, DC14, DC15,
                     DC16, DC17, DC18, DC19, DC20, DC21, DC22, DC23, DC24, DC25) = D
                    al = bits[1]
                    if al and ws[1] == 0:
                        ws[1] = est(Q00 * ((-DC01 - DC02 + DC04 + DC05 - 3 * DC06 + 13 * DC07 - 13 * DC09 + 3 * DC10
                                            - 3 * DC11 + 38 * DC12 - 38 * DC14 + 3 * DC15 - 3 * DC16 + 13 * DC17
                                            - 13 * DC19 + 3 * DC20 - DC21 - DC22 + DC24 + DC25) if change_dc else
                                           (-7 * DC11 + 50 * DC12 - 50 * DC14 + 7 * DC15)), Q01, al)
                    al = bits[2]
                    if al and ws[8] == 0:
                        ws[8] = est(Q00 * ((-DC01 - 3 * DC02 - 3 * DC03 - 3 * DC04 - DC05 - DC06 + 13 * DC07
                                            + 38 * DC08 + 13 * DC09 - DC10 + DC16 - 13 * DC17 - 38 * DC18
                                            - 13 * DC19 + DC20 + DC21 + 3 * DC22 + 3 * DC23 + 3 * DC24 + DC25)
                                           if change_dc else (-7 * DC03 + 50 * DC08 - 50 * DC18 + 7 * DC23)), Q10, al)
                    al = bits[3]
                    if al and ws[16] == 0:
                        ws[16] = est(Q00 * ((DC03 + 2 * DC07 + 7 * DC08 + 2 * DC09 - 5 * DC12 - 14 * DC13 - 5 * DC14
                                             + 2 * DC17 + 7 * DC18 + 2 * DC19 + DC23) if change_dc else
                                            (-DC03 + 13 * DC08 - 24 * DC13 + 13 * DC18 - DC23)), Q20, al)
                    al = bits[4]
                    if al and ws[9] == 0:
                        ws[9] = est(Q00 * ((-DC01 + DC05 + 9 * DC07 - 9 * DC09 - 9 * DC17 + 9 * DC19 + DC21 - DC25)
                                           if change_dc else
                                           (DC10 + DC16 - 10 * DC17 + 10 * DC19 - DC02 - DC20 + DC22 - DC24 + DC04
                                            - DC06 + 10 * DC07 - 10 * DC09)), Q11, al)
                    al = bits[5]
                    if al and ws[2] == 0:
                        ws[2] = est(Q00 * ((2 * DC07 - 5 * DC08 + 2 * DC09 + DC11 + 7 * DC12 - 14 * DC13 + 7 * DC14
                                            + DC15 + 2 * DC17 - 5 * DC18 + 2 * DC19) if change_dc else
                                           (-DC11 + 13 * DC12 - 24 * DC13 + 13 * DC14 - DC15)), Q02, al)
                    if change_dc:
                        al = bits[6]
                        if al and ws[3] == 0:
                            ws[3] = est(Q00 * (DC07 - DC09 + 2 * DC12 - 2 * DC14 + DC17 - DC19), Q03, al)
                        al = bits[7]
                        if al and ws[10] == 0:
                            ws[10] = est(Q00 * (DC07 - 3 * DC08 + DC09 - DC17 + 3 * DC18 - DC19), Q12, al)
                        al = bits[8]
                        if al and ws[17] == 0:
                            ws[17] = est(Q00 * (DC07 - DC09 - 3 * DC12 + 3 * DC14 + DC17 - DC19), Q21, al)
                        al = bits[9]
                        if al and ws[24] == 0:
                            ws[24] = est(Q00 * (DC07 + 2 * DC08 + DC09 - DC17 - 2 * DC18 - DC19), Q30, al)
                        num = Q00 * (-2 * DC01 - 6 * DC02 - 8 * DC03 - 6 * DC04 - 2 * DC05 - 6 * DC06 + 6 * DC07
                                     + 42 * DC08 + 6 * DC09 - 6 * DC10 - 8 * DC11 + 42 * DC12 + 152 * DC13
                                     + 42 * DC14 - 8 * DC15 - 6 * DC16 + 6 * DC17 + 42 * DC18 + 6 * DC19
                                     - 6 * DC20 - 2 * DC21 - 6 * DC22 - 8 * DC23 - 6 * DC24 - 2 * DC25)
                        ws[0] = est(num, Q00, 0)
                    new[row * bw + bn] = ws
                    for i in range(0, 25, 5):
                        D[i:i + 4] = D[i + 1:i + 5]
        return new

    def _upsample(self, c, stride, plane, w, h):
        """Component plane -> full-size w x h bytes, libjpeg-turbo fancy upsampling where it applies."""
        fh, fv = self.hmax // c.h if self.hmax % c.h == 0 else 0, self.vmax // c.v if self.vmax % c.v == 0 else 0
        cw, ch = c.w, c.hgt
        mk, mka, join = (list, lambda n: [0] * n, lambda rs: [v for r in rs for v in r]) if self.p12 else \
            (bytes, bytearray, b"".join)
        rows = [plane[y * stride:y * stride + cw] for y in range(ch)]
        if (fh, fv) == (1, 1):
            return join(r[:w] for r in rows[:h])
        if not fh or not fv:
            raise JpegError(f"sampling {c.h}x{c.v} of {self.hmax}x{self.vmax} not decoded")
        fancy_h = fh == 2 and cw > 2
        if fh == 2 and fv == 1 and fancy_h:
            out = [_h2v1(r, cw, mka, mk) for r in rows]
        elif fh == 1 and fv == 2:
            out = []
            for y in range(ch):
                r = rows[y]
                up, dn = rows[max(y - 1, 0)], rows[min(y + 1, ch - 1)]
                out.append(mk((3 * a + b + 1) >> 2 for a, b in zip(r, up)))
                out.append(mk((3 * a + b + 2) >> 2 for a, b in zip(r, dn)))
        elif fh == 2 and fv == 2 and fancy_h:
            out = []
            for y in range(ch):
                r = rows[y]
                for nb, b0, b1 in ((rows[max(y - 1, 0)], 8, 7), (rows[min(y + 1, ch - 1)], 8, 7)):
                    cs = [3 * a + b for a, b in zip(r, nb)]
                    o = mka(2 * cw)
                    o[0] = (cs[0] * 4 + 8) >> 4
                    o[1] = (cs[0] * 3 + cs[1] + 7) >> 4
                    for x in range(1, cw - 1):
                        t = cs[x] * 3
                        o[2 * x] = (t + cs[x - 1] + 8) >> 4
                        o[2 * x + 1] = (t + cs[x + 1] + 7) >> 4
                    o[2 * cw - 2] = (cs[cw - 1] * 3 + cs[cw - 2] + 8) >> 4
                    o[2 * cw - 1] = (cs[cw - 1] * 4 + 7) >> 4
                    out.append(mk(o))
        else:  # box replication (int_upsample / h2v1 / h2v2 plain)
            out = []
            for r in rows:
                rr = mk(x for x in r for _ in range(fh))
                out.extend([rr] * fv)
        return join(r[:w] for r in out[:h])

    def _p12_planes(self, w, h):
        """12-bit DCT image -> full-size integer planes (IDCT / smoothing / upsampling as for 8 bits)."""
        comps = self.frame[3]
        if self.dc_only:
            w, h = -(-w // 8), -(-h // 8)
            planes = []
            for c in comps:
                stride, pl = self._dc_plane(c)
                fh, fv = self.hmax // c.h, self.vmax // c.v
                rows = [[x for x in pl[y * stride:(y + 1) * stride] for _ in range(fh)][:w] for y in range(c.bh)]
                flat = [v for r in rows for _ in range(fv) for v in r][:w * h]
                planes.append(flat + [2048] * (w * h - len(flat)))
            return planes
        smooth = self._smoothing_ok()
        if smooth:
            self.notes.append("incomplete progressive image: missing low-frequency coefficients estimated from "
                              "the neighbouring blocks (libjpeg block smoothing)")
        return [self._upsample(c, *self._plane(c, self._smoothed(c) if smooth else None), w, h) for c in comps]

    def _dc_plane(self, c):
        """dc_only: one sample per block (jpeg_idct_1x1: DESCALE(dc * q0, 3) + 128, clamped) -> (stride, plane)."""
        q = self.qt.get(c.tq)
        if q is None:
            raise JpegError(f"missing quantization table {c.tq}")
        q0, cl, mask = (q[0], _CLAMP12, 16383) if self.p12 else (q[0], _CLAMP, 1023)
        vals = []
        for v in c.coefs:
            dc = v if isinstance(v, int) else v[0] if v else 0
            vals.append(cl[((dc * q0 + 4) >> 3) & mask])
        return c.bw, vals if self.p12 else bytes(vals)

    def decode(self, colorspace: str | None = None):
        """-> (width, height, mode, bytes): mode 'L' (1 byte / pixel), 'RGB' or 'CMYK' (Adobe inversion undone).
        colorspace forces the stored colour space ("YCbCr" / "RGB" / "CMYK"), as TIFF does from its photometric
        (TIFF-JPEG streams carry no JFIF / Adobe marker)."""
        self._markers(self.d)
        _m, w, h, comps = self.frame
        if self.lossless:
            return self._lossless_output(colorspace)
        if self.p12:
            return self._deep_output(self._p12_planes(w, h), w if not self.dc_only else -(-w // 8),
                                     h if not self.dc_only else -(-h // 8), colorspace)
        if self.dc_only:
            w, h = -(-w // 8), -(-h // 8)
            planes = []
            for c in comps:
                stride, pl = self._dc_plane(c)
                fh, fv = self.hmax // c.h, self.vmax // c.v
                rows = [bytes(x for x in pl[y * stride:(y + 1) * stride] for _ in range(fh)) for y in range(c.bh)]
                planes.append(b"".join(r[:w] for r in rows for _ in range(fv))[:w * h].ljust(w * h, b"\x80"))
        else:
            smooth = self._smoothing_ok()
            if smooth:
                self.notes.append("incomplete progressive image: missing low-frequency coefficients estimated from "
                                  "the neighbouring blocks (libjpeg block smoothing)")
            planes = [self._upsample(c, *self._plane(c, self._smoothed(c) if smooth else None), w, h) for c in comps]
        if len(comps) == 1:
            return w, h, "L", planes[0]
        if len(comps) == 3:
            ids = bytes(c.id for c in comps)
            # libjpeg's default_decompress_parms: JFIF -> YCbCr, else the Adobe transform, else component ids "RGB"
            rgb = False if self.jfif else self.adobe == 0 if self.adobe is not None else ids == b"RGB"
            if colorspace:
                rgb = colorspace == "RGB"
            if rgb:
                out = bytearray(w * h * 3)
                for i in range(3):
                    out[i::3] = planes[i]
                return w, h, "RGB", bytes(out)
            return w, h, "RGB", ycc_to_rgb(*planes)
        if self.adobe == 2 and not colorspace:  # YCCK
            rgb = ycc_to_rgb(*planes[:3])
            out = bytearray(w * h * 4)
            for i in range(3):
                out[i::4] = bytes(255 - x for x in rgb[i::3])
            out[3::4] = planes[3]
        else:
            out = bytearray(w * h * 4)
            for i in range(4):
                out[i::4] = planes[i]
        if self.adobe is not None and not colorspace:  # Adobe writes inverted CMYK (Pillow's "CMYK;I")
            out = bytearray(255 - x for x in out)
        return w, h, "CMYK", bytes(out)


def _h2v1(r, cw, mka=bytearray, mk=bytes):
    o = mka(2 * cw)
    o[0] = r[0]
    o[1] = (r[0] * 3 + r[1] + 2) >> 2
    for x in range(1, cw - 1):
        t = r[x] * 3
        o[2 * x] = (t + r[x - 1] + 1) >> 2
        o[2 * x + 1] = (t + r[x + 1] + 2) >> 2
    o[2 * cw - 2] = (r[cw - 1] * 3 + r[cw - 2] + 1) >> 2
    o[2 * cw - 1] = r[cw - 1]
    return mk(o)


# libjpeg jdcolor.c fixed-point tables (SCALEBITS 16)
_CR_R = [(91881 * (i - 128) + 32768) >> 16 for i in range(256)]
_CB_B = [(116130 * (i - 128) + 32768) >> 16 for i in range(256)]
_CR_G = [-46802 * (i - 128) for i in range(256)]
_CB_G = [-22554 * (i - 128) + 32768 for i in range(256)]
_LIM = bytes(max(0, min(255, i - 512)) for i in range(1536))


def ycc_to_rgb(Y, Cb, Cr) -> bytes:
    n = len(Y)
    out = bytearray(3 * n)
    lim, crr, cbb, crg, cbg = _LIM, _CR_R, _CB_B, _CR_G, _CB_G
    out[0::3] = bytes(lim[y + crr[cr] + 512] for y, cr in zip(Y, Cr))
    out[1::3] = bytes(lim[y + ((cbg[cb] + crg[cr]) >> 16) + 512] for y, cb, cr in zip(Y, Cb, Cr))
    out[2::3] = bytes(lim[y + cbb[cb] + 512] for y, cb in zip(Y, Cb))
    return bytes(out)


def _ycc_generic(planes, bits):
    """jdcolor.c YCbCr -> RGB with the tables of libjpeg's sample size (8, 12 or 16 bits: MAXJSAMPLE / CENTERJSAMPLE
    belong to the sample size, not to the data precision) -> three planes."""
    maxj, center = (1 << bits) - 1, 1 << (bits - 1)
    crr = [(91881 * (i - center) + 32768) >> 16 for i in range(maxj + 1)]
    cbb = [(116130 * (i - center) + 32768) >> 16 for i in range(maxj + 1)]
    crg = [-46802 * (i - center) for i in range(maxj + 1)]
    cbg = [-22554 * (i - center) + 32768 for i in range(maxj + 1)]

    def lim(v):
        return 0 if v < 0 else maxj if v > maxj else v
    Y, Cb, Cr = ([min(v, maxj) for v in pl] for pl in planes)
    return ([lim(y + crr[cr]) for y, cr in zip(Y, Cr)],
            [lim(y + ((cbg[cb] + crg[cr]) >> 16)) for y, cb, cr in zip(Y, Cb, Cr)],
            [lim(y + cbb[cb]) for y, cb in zip(Y, Cb)])


def to_rgba(w, h, mode, px) -> bytes:
    """Decoded pixels -> RGBA, CMYK the way Pillow converts it (no ICC)."""
    n = w * h
    out = bytearray(4 * n)
    out[3::4] = b"\xff" * n
    if mode == "L":
        out[0::4] = out[1::4] = out[2::4] = px
    elif mode == "RGB":
        for i in range(3):
            out[i::4] = px[i::3]
    else:
        def mul(a, b):
            t = a * b + 128
            return ((t >> 8) + t) >> 8
        for i in range(n):
            c, m, y, k = px[4 * i:4 * i + 4]
            nk = 255 - k
            out[4 * i:4 * i + 3] = bytes((nk - mul(c, nk), nk - mul(m, nk), nk - mul(y, nk)))
    return bytes(out)
