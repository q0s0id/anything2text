"""Crunch (.crn) texture transcoder (stdlib only): CRN -> DXT1 / DXT5 / DXT5A (BC4) / DXN (BC5) / ETC1 / ETC2A
(+ Daemon's ETC1S / ETC2AS) blocks, which ``a2t.texdecode`` then decodes to RGBA.

Ports of the decoding half of crunch's crn_decomp.h (zlib licence), both layouts that share the "Hx" header:
  * Unity / Daemon crunch v1.04U (Unity >= 2017.3 DXT1Crunched / DXT5Crunched, every ETC_RGB4Crunched /
    ETC2_RGBA8Crunched): static Huffman data models (canonical prefix codes sent as code-length codes with zero /
    repeat runs), XOR-coded selector palettes, 2x2 macro-block reference coding of the mip levels (left / upper /
    diagonal endpoint references, per-block selector indices);
  * Binomial crunch v1.04 "legacy" (Unity 5.x - 2017.2 DXT crunched, standalone .crn from the original tool):
    chunk-encoding model, endpoint / selector index deltas, delta-coded selector palettes, 2x2-block chunks in
    serpentine order.
Header fields (big-endian packed) are parsed with the header CRC16 checked.

    header(data) -> dict | None
    variant(data, hint=None) -> "unity" | "legacy"
    unpack_level(data, level=0, face=0, legacy=False) -> (a2t.texdecode block format, width, height, block bytes)
"""
import struct


class CrunchError(ValueError):
    pass


FORMATS = {0: "DXT1", 1: "DXT3", 2: "DXT5", 3: "DXT5_CCxY", 4: "DXT5_xGxR", 5: "DXT5_xGBR", 6: "DXT5_AGBR",
           7: "DXN_XY", 8: "DXN_YX", 9: "DXT5A", 10: "ETC1", 11: "ETC2", 12: "ETC2A", 13: "ETC1S", 14: "ETC2AS"}
# CRN format -> a2t.texdecode block format of the transcoded data
BLOCK_FORMAT = {0: "DXT1", 2: "DXT5", 3: "DXT5", 4: "DXT5", 5: "DXT5", 6: "DXT5", 7: "BC5", 8: "BC5", 9: "BC4",
                10: "ETC_RGB4", 11: "ETC_RGB4", 12: "ETC2_RGBA8", 13: "ETC_RGB4", 14: "ETC2_RGBA8"}
MAX_PIXELS = 4096 * 4096


def _be(b, o, n):
    return int.from_bytes(b[o:o + n], "big")


def header(data):
    """Parse the CRN header; None when the signature / sizes do not fit."""
    if len(data) < 62 or data[0:2] != b"Hx":
        return None
    h = {"header_size": _be(data, 2, 2), "header_crc16": _be(data, 4, 2), "data_size": _be(data, 6, 4),
         "data_crc16": _be(data, 10, 2), "width": _be(data, 12, 2), "height": _be(data, 14, 2), "levels": data[16],
         "faces": data[17], "format_code": data[18], "flags": _be(data, 19, 2), "reserved": _be(data, 21, 4),
         "userdata0": _be(data, 25, 4), "userdata1": _be(data, 29, 4)}
    o = 33
    for k in ("color_endpoints", "color_selectors", "alpha_endpoints", "alpha_selectors"):
        h[k] = {"ofs": _be(data, o, 3), "size": _be(data, o + 3, 3), "num": _be(data, o + 6, 2)}
        o += 8
    h["tables_size"], h["tables_ofs"] = _be(data, o, 2), _be(data, o + 2, 3)
    o += 5
    if h["header_size"] < o + 4 * h["levels"] or len(data) < o + 4 * h["levels"]:
        return None
    h["level_ofs"] = [_be(data, o + 4 * i, 4) for i in range(h["levels"])]
    h["format"] = FORMATS.get(h["format_code"], f"unknown({h['format_code']})")
    h["header_crc_ok"] = _crc16(data[6:h["header_size"]]) == h["header_crc16"]
    return h


def _crc16(b, crc=0):
    crc = ~crc & 0xFFFF
    for c in b:
        x = (c ^ (crc >> 8)) & 0xFF
        x ^= x >> 4
        crc = ((crc << 8) ^ (x << 12) ^ (x << 5) ^ x) & 0xFFFF
    return ~crc & 0xFFFF


class _Model:
    __slots__ = ("lut", "bits", "n")

    def __init__(self, sizes):
        """canonical prefix code from code sizes -> lookup table over max-code-size bits (MSB first)."""
        self.n = len(sizes)
        mx = max(sizes) if sizes else 0
        if not mx:
            self.lut, self.bits = None, 0
            return
        if mx > 16:
            raise CrunchError("code size > 16")
        cnt = [0] * 17
        for s in sizes:
            cnt[s] += 1
        cnt[0] = 0
        code, nxt = 0, [0] * 17
        for L in range(1, 17):
            code = (code + cnt[L - 1]) << 1
            nxt[L] = code
        lut = [None] * (1 << mx)
        for sym, L in enumerate(sizes):
            if L:
                c = nxt[L]
                nxt[L] += 1
                if c >= (1 << L):
                    raise CrunchError("over-subscribed prefix code")
                fill = mx - L
                v = (L << 16) | sym
                base = c << fill
                for j in range(1 << fill):
                    lut[base + j] = v
        self.lut, self.bits = lut, mx


class _Bits:
    """MSB-first bit reader (zero bits past the end, like crnd's symbol_codec)."""
    __slots__ = ("b", "n", "p")

    def __init__(self, data, ofs, size):
        b = data[ofs:ofs + size]
        if not size or len(b) < size:
            raise CrunchError(f"segment {ofs}+{size} outside the data")
        self.b = bytes(b) + b"\0" * 8
        self.n = (len(b) + 4) * 8      # bit count incl. 4 zero bytes (slack = n - 32 - p)
        self.p = 0

    def _peek(self, k):
        p = self.p
        i = p >> 3
        if i + 4 > len(self.b):
            return 0
        return (int.from_bytes(self.b[i:i + 4], "big") >> (32 - k - (p & 7))) & ((1 << k) - 1)

    def bits(self, k):
        if not k:
            return 0
        if k > 24:
            hi = self.bits(k - 16)
            return hi << 16 | self.bits(16)
        v = self._peek(k)
        self.p += k
        return v

    def check(self):
        """valid streams never consume past their last byte: stop early on corrupt / truncated levels"""
        if self.p > self.n - 32:
            raise CrunchError("level stream overrun (truncated or corrupt data)")

    def sym(self, m):
        if m.lut is None:
            return 0
        t = m.lut[self._peek(m.bits)]
        if t is None:
            raise CrunchError("invalid prefix code")
        self.p += t >> 16
        return t & 0xFFFF

    def model(self):
        """decode_receive_static_data_model."""
        total = self.bits(14)
        if not total:
            return _Model([])
        if total > 8192:
            raise CrunchError("too many symbols")
        ncl = self.bits(5)
        if not 1 <= ncl <= 21:
            raise CrunchError("bad code-length code count")
        cl = [0] * 21
        for i in range(ncl):
            cl[_MOST_PROBABLE[i]] = self.bits(3)
        dm = _Model(cl)
        sizes = [0] * total
        o = 0
        while o < total:
            c = self.sym(dm)
            if c <= 16:
                sizes[o] = c
                o += 1
            elif c == 17:
                o += self.bits(3) + 3
            elif c == 18:
                o += self.bits(7) + 11
            elif c in (19, 20):
                ln = self.bits(2) + 3 if c == 19 else self.bits(6) + 7
                if not o or not sizes[o - 1] or o + ln > total:
                    raise CrunchError("bad repeat run")
                sizes[o:o + ln] = [sizes[o - 1]] * ln
                o += ln
            else:
                raise CrunchError("bad code-length symbol")
            if o > total:
                raise CrunchError("run past the symbol count")
        return _Model(sizes)


_MOST_PROBABLE = (17, 18, 19, 20, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15, 16)
_DXT5_FROM_LINEAR = (0, 2, 3, 4, 5, 6, 7, 1)
_DXT5_FL64 = [_DXT5_FROM_LINEAR[i & 7] | _DXT5_FROM_LINEAR[i >> 3] << 3 for i in range(64)]
M32 = 0xFFFFFFFF


class _Unpacker:
    def __init__(self, data):
        h = header(data)
        if h is None:
            raise CrunchError("not a CRN file")
        self.d, self.h = data, h
        if h["width"] * h["height"] > MAX_PIXELS:
            raise CrunchError(f"{h['width']}x{h['height']} too large")
        fmt = h["format_code"]
        if fmt not in BLOCK_FORMAT:
            raise CrunchError(f"unsupported CRN format {h['format']}")
        if not h["color_endpoints"]["num"] and not h["alpha_endpoints"]["num"]:
            raise CrunchError("no endpoints")
        b = _Bits(data, h["tables_ofs"], h["tables_size"])
        self.ref_dm = b.model()
        self.ep_dm, self.sel_dm = [None, None], [None, None]
        if h["color_endpoints"]["num"]:
            self.ep_dm[0], self.sel_dm[0] = b.model(), b.model()
        if h["alpha_endpoints"]["num"]:
            self.ep_dm[1], self.sel_dm[1] = b.model(), b.model()
        self.etc = fmt in (10, 11, 12, 13, 14)
        self.sub = fmt in (10, 11, 12)
        self.cep = self.csel = self.aep = self.asel = None
        if h["color_endpoints"]["num"]:
            self._color_endpoints()
            self._color_selectors()
        if h["alpha_endpoints"]["num"]:
            self._alpha_endpoints()
            if fmt == 14:
                self._alpha_selectors_etc(False)
            elif fmt == 12:
                self._alpha_selectors_etc(True)
            else:
                self._alpha_selectors()

    def _seg(self, k):
        s = self.h[k]
        return _Bits(self.d, s["ofs"], s["size"])

    def _color_endpoints(self):
        n = self.h["color_endpoints"]["num"]
        b = self._seg("color_endpoints")
        dm = [b.model()] + ([] if self.etc else [b.model()])
        out = []
        a = bb = c = d = e = f = 0
        for _ in range(n):
            if self.etc:
                for sh in range(0, 32, 8):
                    a = (a + (b.sym(dm[0]) << sh)) & M32
                a &= 0x1F1F1F1F
                out.append(a if self.sub else ((a & 0x07000000) << 5 | (a & 0x07000000) << 2 | 0x02000000 | (a & 0x001F1F1F) << 3) & M32)
            else:
                a = (a + b.sym(dm[0])) & 31
                bb = (bb + b.sym(dm[1])) & 63
                c = (c + b.sym(dm[0])) & 31
                d = (d + b.sym(dm[0])) & 31
                e = (e + b.sym(dm[1])) & 63
                f = (f + b.sym(dm[0])) & 31
                out.append(c | (bb << 5) | (a << 11) | (f << 16) | (e << 21) | (d << 27))
        self.cep = out

    def _color_selectors(self):
        n = self.h["color_selectors"]["num"]
        b = self._seg("color_selectors")
        dm = b.model()
        out = [0] * (n << (1 if self.sub else 0))
        s = 0
        for i in range(n):
            for j in range(0, 32, 4):
                s ^= b.sym(dm) << j
            s &= M32
            if self.etc:
                sel = (~s & 0xAAAAAAAA) | (~(s ^ s >> 1) & 0x55555555)
                t = 8
                for hh in range(4):
                    for w in range(4):
                        if self.sub:
                            s0 = sel >> (w << 3 | hh << 1)
                            out[i << 1] |= ((s0 >> 1 & 1) | (s0 & 1) << 16) << (t & 15)
                        s1 = sel >> (hh << 3 | w << 1)
                        k = (i << 1 | 1) if self.sub else i
                        out[k] |= ((s1 >> 1 & 1) | (s1 & 1) << 16) << (t & 15)
                        t += 4
                    t -= 15
            else:
                out[i] = (((s ^ s << 1) & 0xAAAAAAAA) | (s >> 1 & 0x55555555)) & M32
        self.csel = [x & M32 for x in out]

    def _alpha_endpoints(self):
        n = self.h["alpha_endpoints"]["num"]
        b = self._seg("alpha_endpoints")
        dm = b.model()
        out = []
        a = c = 0
        for _ in range(n):
            a = (a + b.sym(dm)) & 255
            c = (c + b.sym(dm)) & 255
            out.append(a | (c << 8))
        self.aep = out

    def _alpha_selectors(self):
        """DXT5 alpha selectors -> list of 6-byte strings (48 index bits, little endian)."""
        n = self.h["alpha_selectors"]["num"]
        b = self._seg("alpha_selectors")
        dm = b.model()
        out = []
        s0l = s1l = 0
        for _ in range(n):
            s0 = s1 = 0
            for j in range(0, 24, 6):
                s0l ^= b.sym(dm) << j
                s0 |= _DXT5_FL64[s0l >> j & 0x3F] << j
            for j in range(0, 24, 6):
                s1l ^= b.sym(dm) << j
                s1 |= _DXT5_FL64[s1l >> j & 0x3F] << j
            out.append(struct.pack("<HHH", s0 & 0xFFFF, (s0 >> 16 | s1 << 8) & 0xFFFF, (s1 >> 8) & 0xFFFF))
        self.asel = out

    def _alpha_selectors_etc(self, flipped_too):
        """EAC alpha selectors -> 6-byte strings (ETC2A: pairs [unflipped, flipped])."""
        n = self.h["alpha_selectors"]["num"]
        b = self._seg("alpha_selectors")
        dm = b.model()
        out = []
        sl = [0] * 8
        for _ in range(n):
            a, f = bytearray(8), bytearray(8)
            sg = 0
            for p in range(16):
                if p & 1:
                    sg >>= 3
                else:
                    sl[p >> 1] = (sl[p >> 1] ^ b.sym(dm)) & 0xFF
                    sg = sl[p >> 1]
                s = sg & 7
                if s <= 3:
                    s = 3 - s
                d = 3 * (p + 1)
                if flipped_too:
                    bo, bi = d >> 3, d & 7
                    a[bo] |= (s << (8 - bi)) & 0xFF
                    if bi < 3:
                        a[bo - 1] |= (s >> bi) & 0xFF
                d = (d + 9 * ((p & 3) - (p >> 2))) & 0xFF
                bo, bi = d >> 3, d & 7
                f[bo] |= (s << (8 - bi)) & 0xFF
                if bi < 3:
                    f[bo - 1] |= (s >> bi) & 0xFF
            out.append((bytes(a[:6]), bytes(f[:6])) if flipped_too else bytes(f[:6]))
        self.asel = out

    def level(self, li):
        h = self.h
        if li >= h["levels"]:
            raise CrunchError("no such level")
        w, ht = max(h["width"] >> li, 1), max(h["height"] >> li, 1)
        bx, by = (w + 3) >> 2, (ht + 3) >> 2
        a = h["level_ofs"][li]
        e = h["level_ofs"][li + 1] if li + 1 < h["levels"] else len(self.d)
        if not a < e <= len(self.d):
            raise CrunchError("bad level offsets")
        b = _Bits(self.d, a, e - a)
        fmt = h["format_code"]
        nf = max(h["faces"], 1)
        if fmt in (0, 13):
            faces = self._dxt(b, bx, by, nf, alpha=False, color=True)
        elif fmt in (2, 3, 4, 5, 6, 14):
            faces = self._dxt(b, bx, by, nf, alpha=True, color=True)
        elif fmt == 9:
            faces = self._dxt(b, bx, by, nf, alpha=True, color=False)
        elif fmt in (7, 8):
            faces = self._dxn(b, bx, by, nf)
        else:
            faces = self._etc(b, bx, by, nf, alpha=fmt not in (10, 11))
        b.check()
        self.slack = b.n - 32 - b.p
        return BLOCK_FORMAT[fmt], w, ht, faces

    # 2x2 macro-block reference coding; the coder state runs on across faces; per face: concatenated visible blocks
    def _refs(self, b, x, y, buf):
        if y & 1:
            return buf[x][0]
        if not x & 1:
            self._rg = b.sym(self.ref_dm)
        r = self._rg & 3
        self._rg >>= 2
        buf[x][0] = self._rg & 3
        self._rg >>= 2
        return r

    def _dxt(self, b, bx, by, nf, alpha, color):
        W, H = (bx + 1) & ~1, (by + 1) & ~1
        buf = [[0, 0, 0] for _ in range(W)]        # endpoint_reference, colour index, alpha0 index
        nce = len(self.cep) if color else 0
        nae = len(self.aep) if alpha else 0
        ci = ai = 0
        faces = []
        self._rg = 0
        for _ in range(nf):
            out = []
            faces.append(out)
            for y in range(H):
                b.check()
                for x in range(W):
                    ref = self._refs(b, x, y, buf)
                    bf = buf[x]
                    if ref == 0:
                        if color:
                            ci += b.sym(self.ep_dm[0])
                            if ci >= nce:
                                ci -= nce
                            bf[1] = ci
                        if alpha:
                            ai += b.sym(self.ep_dm[1])
                            if ai >= nae:
                                ai -= nae
                            bf[2] = ai
                    elif ref == 1:
                        bf[1], bf[2] = ci, ai
                    else:
                        ci, ai = bf[1], bf[2]
                    cs = b.sym(self.sel_dm[0]) if color else 0
                    als = b.sym(self.sel_dm[1]) if alpha else 0
                    if y < by and x < bx:
                        blk = b""
                        if alpha:
                            blk = struct.pack("<H", self.aep[ai]) + self.asel[als]
                        if color:
                            blk += struct.pack("<II", self.cep[ci], self.csel[cs])
                        out.append(blk)
        return [b"".join(o) for o in faces]

    def _dxn(self, b, bx, by, nf):
        W, H = (bx + 1) & ~1, (by + 1) & ~1
        buf = [[0, 0, 0] for _ in range(W)]        # endpoint_reference, alpha0 index, alpha1 index
        nae = len(self.aep)
        a0 = a1 = 0
        faces = []
        self._rg = 0
        for _ in range(nf):
            out = []
            faces.append(out)
            for y in range(H):
                b.check()
                for x in range(W):
                    ref = self._refs(b, x, y, buf)
                    bf = buf[x]
                    if ref == 0:
                        a0 += b.sym(self.ep_dm[1])
                        if a0 >= nae:
                            a0 -= nae
                        bf[1] = a0
                        a1 += b.sym(self.ep_dm[1])
                        if a1 >= nae:
                            a1 -= nae
                        bf[2] = a1
                    elif ref == 1:
                        bf[1], bf[2] = a0, a1
                    else:
                        a0, a1 = bf[1], bf[2]
                    s0 = b.sym(self.sel_dm[1])
                    s1 = b.sym(self.sel_dm[1])
                    if y < by and x < bx:
                        out.append(struct.pack("<H", self.aep[a0]) + self.asel[s0] + struct.pack("<H", self.aep[a1]) + self.asel[s1])
        return [b"".join(o) for o in faces]

    def _etc(self, b, bx, by, nf, alpha):
        W, H = (bx + 1) & ~1, (by + 1) & ~1
        buf = [[0, 0, 0] for _ in range(W * 2)]    # [x<<1]: ref, colour, alpha; [x<<1|1]: second sub-block indices
        nce = len(self.cep)
        nae = len(self.aep) if alpha else 0
        ci = dci = ai = dai = 0
        faces = []
        for _ in range(nf):
            out = []
            faces.append(out)
            for y in range(H):
                b.check()
                for x in range(W):
                    bf = buf[x << 1]
                    if y & 1:
                        ref = bf[0]
                    else:
                        rg = b.sym(self.ref_dm)
                        ref = (rg & 3) | (rg >> 2 & 12)
                        bf[0] = (rg >> 2 & 3) | (rg >> 4 & 12)
                    r3 = ref & 3
                    if r3 == 0:
                        ci += b.sym(self.ep_dm[0])
                        if ci >= nce:
                            ci -= nce
                        if alpha:
                            ai += b.sym(self.ep_dm[1])
                            if ai >= nae:
                                ai -= nae
                        bf[1], bf[2] = ci, ai
                    elif r3 == 1:
                        bf[1], bf[2] = ci, ai
                    elif r3 == 3:
                        ci, ai = dci, dai
                        bf[1], bf[2] = ci, ai
                    else:
                        ci, ai = bf[1], bf[2]
                    ref >>= 2
                    e0 = self.cep[ci]
                    cs = b.sym(self.sel_dm[0])
                    als = b.sym(self.sel_dm[1]) if alpha else 0
                    if ref:
                        ci += b.sym(self.ep_dm[0])
                        if ci >= nce:
                            ci -= nce
                    e1 = self.cep[ci]
                    b2 = buf[x << 1 | 1]
                    dci, dai = b2[1], b2[2]
                    b2[1], b2[2] = ci, ai
                    if y < by and x < bx:
                        flip = (ref >> 1) ^ 1
                        p0, p1 = e0.to_bytes(4, "little"), e1.to_bytes(4, "little")
                        diff = all(p0[c] + 3 >= p1[c] and p1[c] + 4 >= p0[c] for c in range(3))
                        be = bytes([(p0[c] << 3 | ((p1[c] - p0[c]) & 7)) & 0xFF if diff else ((p0[c] << 3 & 0xF0) | p1[c] >> 1) & 0xFF
                                    for c in range(3)] + [(p0[3] << 5 | p1[3] << 2 | int(diff) << 1 | flip) & 0xFF])
                        blk = be + struct.pack("<I", self.csel[cs << 1 | flip])
                        if alpha:
                            blk = struct.pack("<H", self.aep[ai]) + self.asel[als][flip] + blk
                        out.append(blk)
        return [b"".join(o) for o in faces]


_DXT1_FROM_LINEAR = (0, 2, 3, 1)
_TILES = ((0, 0, 0, 0), (0, 0, 1, 1), (0, 1, 0, 1), (0, 0, 1, 2), (1, 2, 0, 0), (0, 1, 0, 2), (1, 0, 2, 0), (0, 1, 2, 3))
_NUM_TILES = (1, 2, 2, 3, 3, 3, 3, 4)


class _LegacyUnpacker(_Unpacker):
    """Binomial crunch v1.04 (crn_decomp.h as used by Unity 5.x - 2017.2 for DXT crunched textures): chunk-encoding
    table + endpoint / selector delta models, delta-coded selector palettes and 2x2-block chunks in serpentine order."""

    def __init__(self, data):
        h = header(data)
        if h is None:
            raise CrunchError("not a CRN file")
        self.d, self.h = data, h
        if h["width"] * h["height"] > MAX_PIXELS:
            raise CrunchError(f"{h['width']}x{h['height']} too large")
        fmt = h["format_code"]
        if fmt not in BLOCK_FORMAT or fmt > 9:
            raise CrunchError(f"unsupported legacy CRN format {h['format']}")
        if not h["color_endpoints"]["num"] and not h["alpha_endpoints"]["num"]:
            raise CrunchError("no endpoints")
        b = _Bits(data, h["tables_ofs"], h["tables_size"])
        self.chunk_dm = b.model()
        self.ep_dm, self.sel_dm = [None, None], [None, None]
        if h["color_endpoints"]["num"]:
            self.ep_dm[0], self.sel_dm[0] = b.model(), b.model()
        if h["alpha_endpoints"]["num"]:
            self.ep_dm[1], self.sel_dm[1] = b.model(), b.model()
        self.etc = self.sub = False
        self.cep = self.csel = self.aep = self.asel = None
        if h["color_endpoints"]["num"]:
            self._color_endpoints()
            self.csel = self._delta_selectors("color_selectors", 3, _DXT1_FROM_LINEAR, 2)
        if h["alpha_endpoints"]["num"]:
            self._alpha_endpoints()
            self.asel = self._delta_selectors("alpha_selectors", 7, _DXT5_FROM_LINEAR, 3)

    def _delta_selectors(self, k, mx, fl, nb):
        n = self.h[k]["num"]
        b = self._seg(k)
        dm = b.model()
        span = 2 * mx + 1
        cur = [0] * 16
        out = []
        for _ in range(n):
            for j in range(8):
                sym = b.sym(dm)
                cur[2 * j] = (cur[2 * j] + sym % span - mx) & mx
                cur[2 * j + 1] = (cur[2 * j + 1] + sym // span - mx) & mx
            v = 0
            for i in range(16):
                v |= fl[cur[i]] << (nb * i)
            out.append(v if nb == 2 else v.to_bytes(6, "little"))
        return out

    def level(self, li):
        h = self.h
        if li >= h["levels"]:
            raise CrunchError("no such level")
        w, ht = max(h["width"] >> li, 1), max(h["height"] >> li, 1)
        bx, by = (w + 3) >> 2, (ht + 3) >> 2
        a = h["level_ofs"][li]
        e = h["level_ofs"][li + 1] if li + 1 < h["levels"] else len(self.d)
        if not a < e <= len(self.d):
            raise CrunchError("bad level offsets")
        b = _Bits(self.d, a, e - a)
        fmt = h["format_code"]
        # per stream: (endpoint model/palette index 0 colour 1 alpha, previous endpoint, previous selector)
        streams = [1] if fmt == 9 else [1, 1] if fmt in (7, 8) else [0] if fmt == 0 else [1, 0]
        pe, ps = [0] * len(streams), [0] * len(streams)
        cx, cy = (bx + 1) >> 1, (by + 1) >> 1
        enc = 1
        faces = []
        for _ in range(max(h["faces"], 1)):
            grid = [[None] * bx for _ in range(by)]
            for y in range(cy):
                b.check()
                for x in (range(cx) if not y & 1 else range(cx - 1, -1, -1)):
                    if enc == 1:
                        enc = b.sym(self.chunk_dm) | 512
                    ei = enc & 7
                    enc >>= 3
                    tiles = _TILES[ei]
                    eps = []
                    for si, k in enumerate(streams):
                        pal = self.cep if k == 0 else self.aep
                        lst = []
                        for _t in range(_NUM_TILES[ei]):
                            pe[si] += b.sym(self.ep_dm[k])
                            if pe[si] >= len(pal):
                                pe[si] -= len(pal)
                            lst.append(pal[pe[si]])
                        eps.append(lst)
                    for qy in range(2):
                        for qx in range(2):
                            parts = []
                            for si, k in enumerate(streams):
                                sel = self.csel if k == 0 else self.asel
                                ps[si] += b.sym(self.sel_dm[k])
                                if ps[si] >= len(sel):
                                    ps[si] -= len(sel)
                                ep = eps[si][tiles[qx + 2 * qy]]
                                parts.append(struct.pack("<II", ep, sel[ps[si]]) if k == 0 else struct.pack("<H", ep) + sel[ps[si]])
                            X, Y = 2 * x + qx, 2 * y + qy
                            if X < bx and Y < by:
                                grid[Y][X] = b"".join(parts)
            faces.append(b"".join(b"".join(r) for r in grid))
        b.check()
        self.slack = b.n - 32 - b.p
        return BLOCK_FORMAT[fmt], w, ht, faces


def _fits(cls, data):
    """True when every mip level's stream decodes and ends in its last byte (the encoder byte-aligns each level)."""
    try:
        u = cls(data)
        for li in range(u.h["levels"]):
            u.level(li)
            if not 0 <= u.slack < 8:
                return False
        return True
    except (CrunchError, IndexError, KeyError, struct.error, TypeError):
        return False


def variant(data, hint=None):
    """'unity' or 'legacy' layout. ETC formats exist only in the Unity layout; otherwise the variant whose decoder
    consumes every level exactly wins, ties / no fit -> hint (e.g. from the Unity version), default 'unity'."""
    h = header(data)
    if h is None or h["format_code"] >= 10:
        return "unity"
    u, lg = _fits(_Unpacker, data), _fits(_LegacyUnpacker, data)
    if u != lg:
        return "unity" if u else "legacy"
    return hint or "unity"


def unpack_level(data, level=0, face=0, legacy=False):
    """-> (a2t.texdecode format, width, height, block bytes of the level/face); CrunchError on bad data.
    legacy=True decodes the Binomial crunch v1.04 layout instead of the Unity one (same header, different streams;
    see variant())."""
    h = header(data)
    if h is None:
        raise CrunchError("not a CRN file")
    if h["width"] * h["height"] > MAX_PIXELS:
        raise CrunchError(f"{h['width']}x{h['height']} too large")
    try:
        u = (_LegacyUnpacker if legacy else _Unpacker)(data)
        fmt, w, ht, faces = u.level(level)
    except (IndexError, KeyError, struct.error, TypeError) as ex:
        raise CrunchError(f"corrupt CRN data ({type(ex).__name__}: {ex})") from None
    return fmt, w, ht, faces[face]
