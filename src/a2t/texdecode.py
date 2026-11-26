"""Block-compressed GPU texture decoders (stdlib only) -> RGBA8 rows (first row = first row of the data).

Formats: BC1/DXT1, BC2/DXT3, BC3/DXT5, BC4, BC5 (S3TC / RGTC), BC7 (BPTC, all 8 modes, partitions, rotation,
index selection), ETC1, ETC2 RGB (individual / differential / T / H /
planar modes), ETC2 RGBA1 (punch-through alpha), ETC2 RGBA8 (EAC alpha), EAC R11 / RG11 (unsigned + signed),
ASTC 2D LDR (any square block size Unity uses: 4x4 .. 12x12; all block modes, 1-4 partitions, dual plane,
trit/quint integer sequences, all LDR endpoint modes, void-extent blocks; HDR content -> magenta error colour),
BC6H (unsigned UF16 + signed SF16, all 14 modes; half floats clamped to [0, 1] for the 8-bit output - see the BC6H
section), ATC RGB / ATC RGBA explicit / ATC RGBA interpolated, PVRTC1 2bpp / 4bpp (RGB / RGBA; whole-image decode,
power-of-two block grids).
Checked block-for-block against the ``texture2ddecoder`` package (Perfare's Texture2DDecoder, what UnityPy /
AssetStudio export) on random blocks; identical except where the specs are followed on purpose:
* DXT3/DXT5 colour blocks always use 4-colour interpolation (D3D/Khronos spec; Texture2DDecoder switches to the
  BC1 3-colour mode when c0 <= c1);
* ETC2 RGBA1 punch-through transparent pixels are (0, 0, 0, 0) (spec) instead of the base colour with alpha 0;
* BC4 / EAC R single-channel output as grey (R = G = B) instead of red only; BC5 / EAC RG -> (R, G, 0);
* signed EAC (rare) may differ by 1 from Texture2DDecoder's float rounding.
DXT1 3-colour index 3 is opaque black (Unity's DXT1 has no alpha; same as Texture2DDecoder).

    decode(fmt, width, height, data) -> bytes (width*height*4 RGBA) | None for an unknown format
    block_bytes(fmt) -> 8 or 16; data_size(fmt, w, h) -> bytes needed for the top mip
    bc6h_range(w, h, data, signed) -> (min, max, clipped texel count) of the real HDR values
"""
import struct

FORMATS = {   # name -> (bytes per 4x4 block, decoder name)
    "DXT1": (8, "bc1"), "BC1": (8, "bc1"), "DXT3": (16, "bc2"), "BC2": (16, "bc2"), "DXT5": (16, "bc3"), "BC3": (16, "bc3"),
    "BC4": (8, "bc4"), "BC5": (16, "bc5"), "BC7": (16, "bc7"), "ETC_RGB4": (8, "etc1"), "ETC1": (8, "etc1"), "ETC2_RGB": (8, "etc2"),
    "ETC2_RGBA1": (8, "etc2a1"), "ETC2_RGBA8": (16, "etc2a8"), "EAC_R": (8, "eacr"), "EAC_R_SIGNED": (8, "eacrs"),
    "EAC_RG": (16, "eacrg"), "EAC_RG_SIGNED": (16, "eacrgs"), "BC6H": (16, "bc6h"), "BC6H_SIGNED": (16, "bc6hs"),
    "ATC_RGB4": (8, "atc"), "ATC_RGBA8": (16, "atcai"), "ATC_RGBA_EXPLICIT": (16, "atcae"),
    "PVRTC_RGB2": (8, "pvrtc2"), "PVRTC_RGBA2": (8, "pvrtc2"), "PVRTC_RGB4": (8, "pvrtc4"), "PVRTC_RGBA4": (8, "pvrtc4"),
}
WHOLE_IMAGE = {"pvrtc2", "pvrtc4"}   # decoders that need neighbouring blocks (decode() only, no decode_block)
BLOCK_DIMS = {"PVRTC_RGB2": (8, 4), "PVRTC_RGBA2": (8, 4)}  # name -> (block width, block height) when not 4x4
for _n in (4, 5, 6, 8, 10, 12):
    for _k in ("ASTC_RGB_", "ASTC_RGBA_", "ASTC_"):
        FORMATS[f"{_k}{_n}x{_n}"] = (16, f"astc{_n}")
        BLOCK_DIMS[f"{_k}{_n}x{_n}"] = (_n, _n)


def block_bytes(fmt):
    return FORMATS[fmt][0] if fmt in FORMATS else None


def block_dims(fmt):
    return BLOCK_DIMS.get(fmt, (4, 4))


def data_size(fmt, w, h):
    bw, bh = block_dims(fmt)
    return ((w + bw - 1) // bw) * ((h + bh - 1) // bh) * FORMATS[fmt][0]


# ---------------------------------------------------------------- BCn
def _c565(v):
    r, g, b = (v >> 11) & 31, (v >> 5) & 63, v & 31
    return (r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)


def _bc1_colors(blk, o, force4=False):
    c0 = blk[o] | blk[o + 1] << 8
    c1 = blk[o + 2] | blk[o + 3] << 8
    r0, g0, b0 = _c565(c0)
    r1, g1, b1 = _c565(c1)
    if c0 > c1 or force4:
        return ((r0, g0, b0, 255), (r1, g1, b1, 255),
                ((2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3, 255),
                ((r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3, 255))
    # 3-colour mode: index 3 is black; Unity's DXT1 has no alpha channel, so it is opaque (as Texture2DDecoder)
    return ((r0, g0, b0, 255), (r1, g1, b1, 255), ((r0 + r1) // 2, (g0 + g1) // 2, (b0 + b1) // 2, 255), (0, 0, 0, 255))


def _bc1(blk, o=0, force4=False):
    pal = _bc1_colors(blk, o, force4)
    idx = blk[o + 4] | blk[o + 5] << 8 | blk[o + 6] << 16 | blk[o + 7] << 24
    out = []
    for i in range(16):
        out.append(pal[(idx >> (2 * i)) & 3])
    return out


def _bc3_alpha(blk, o):
    a0, a1 = blk[o], blk[o + 1]
    if a0 > a1:
        pal = [a0, a1] + [((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)]
    else:
        pal = [a0, a1] + [((5 - i) * a0 + i * a1) // 5 for i in range(1, 5)] + [0, 255]
    bits = int.from_bytes(blk[o + 2:o + 8], "little")
    return [pal[(bits >> (3 * i)) & 7] for i in range(16)]


def _rgb_with_alpha(rgb, alpha):
    return [(c[0], c[1], c[2], a) for c, a in zip(rgb, alpha)]


def _bc2(blk):
    bits = int.from_bytes(blk[0:8], "little")
    alpha = [((bits >> (4 * i)) & 15) * 17 for i in range(16)]
    return _rgb_with_alpha(_bc1(blk, 8, True), alpha)


def _bc3(blk):
    return _rgb_with_alpha(_bc1(blk, 8, True), _bc3_alpha(blk, 0))


def _bc4(blk):
    return [(v, v, v, 255) for v in _bc3_alpha(blk, 0)]


def _bc5(blk):
    return [(r, g, 0, 255) for r, g in zip(_bc3_alpha(blk, 0), _bc3_alpha(blk, 8))]


# ---------------------------------------------------------------- ETC1 / ETC2 / EAC
_ETC1_MOD = ((2, 8), (5, 17), (9, 29), (13, 42), (18, 60), (24, 80), (33, 106), (47, 183))
_ETC2_DIST = (3, 6, 11, 16, 23, 32, 41, 64)
_EAC_MOD = ((-3, -6, -9, -15, 2, 5, 8, 14), (-3, -7, -10, -13, 2, 6, 9, 12), (-2, -5, -8, -13, 1, 4, 7, 12),
            (-2, -4, -6, -13, 1, 3, 5, 12), (-3, -6, -8, -12, 2, 5, 7, 11), (-3, -7, -9, -11, 2, 6, 8, 10),
            (-4, -7, -8, -11, 3, 6, 7, 10), (-3, -5, -8, -11, 2, 4, 7, 10), (-2, -6, -8, -10, 1, 5, 7, 9),
            (-2, -5, -8, -10, 1, 4, 7, 9), (-2, -4, -8, -10, 1, 3, 7, 9), (-2, -5, -7, -10, 1, 4, 6, 9),
            (-3, -4, -7, -10, 2, 3, 6, 9), (-1, -2, -3, -10, 0, 1, 2, 9), (-4, -6, -8, -9, 3, 5, 7, 8),
            (-3, -5, -7, -9, 2, 4, 6, 8))
_SIGNED3 = (0, 1, 2, 3, -4, -3, -2, -1)


def _cl(v):
    return 0 if v < 0 else 255 if v > 255 else v


def _etc(b, mode):
    """mode: 1 = ETC1, 2 = ETC2 RGB, 3 = ETC2 punch-through (RGBA1). -> 16 RGBA in row-major order."""
    hi = int.from_bytes(b[0:4], "big")
    lo = int.from_bytes(b[4:8], "big")
    bit33 = (hi >> 1) & 1
    out = [None] * 16
    diff = bit33 if mode != 3 else 1
    opaque = bit33 if mode == 3 else 1
    if diff:
        r, g, bl = hi >> 27, (hi >> 19) & 31, (hi >> 11) & 31
        dr, dg, db = _SIGNED3[(hi >> 24) & 7], _SIGNED3[(hi >> 16) & 7], _SIGNED3[(hi >> 8) & 7]
        r2, g2, b2 = r + dr, g + dg, bl + db
        if mode != 1 and not 0 <= r2 <= 31:
            return _etc2_t(hi, lo, opaque)
        if mode != 1 and not 0 <= g2 <= 31:
            return _etc2_h(hi, lo, opaque)
        if mode != 1 and not 0 <= b2 <= 31:
            return _etc2_planar(hi, lo)
        r2, g2, b2 = r2 & 31, g2 & 31, b2 & 31
        base = (((r << 3) | (r >> 2), (g << 3) | (g >> 2), (bl << 3) | (bl >> 2)),
                ((r2 << 3) | (r2 >> 2), (g2 << 3) | (g2 >> 2), (b2 << 3) | (b2 >> 2)))
    else:
        base = (((hi >> 28) * 17, ((hi >> 20) & 15) * 17, ((hi >> 12) & 15) * 17),
                (((hi >> 24) & 15) * 17, ((hi >> 16) & 15) * 17, ((hi >> 8) & 15) * 17))
    tabs = (_ETC1_MOD[(hi >> 5) & 7], _ETC1_MOD[(hi >> 2) & 7])
    flip = hi & 1
    for i in range(16):
        x, y = i >> 2, i & 3
        sb = (y >= 2) if flip else (x >= 2)
        idx = ((lo >> (i + 15)) & 2) | ((lo >> i) & 1)
        a, bb = tabs[sb]
        if not opaque:
            if idx == 2:
                out[y * 4 + x] = (0, 0, 0, 0)
                continue
            m = (0, bb, 0, -bb)[idx]
        else:
            m = (a, bb, -a, -bb)[idx]
        c = base[sb]
        out[y * 4 + x] = (_cl(c[0] + m), _cl(c[1] + m), _cl(c[2] + m), 255)
    return out


def _paint(lo, pal, opaque):
    out = [None] * 16
    for i in range(16):
        x, y = i >> 2, i & 3
        idx = ((lo >> (i + 15)) & 2) | ((lo >> i) & 1)
        out[y * 4 + x] = (0, 0, 0, 0) if (not opaque and idx == 2) else pal[idx]
    return out


def _etc2_t(hi, lo, opaque):
    r1 = (((hi >> 27) & 3) << 2) | ((hi >> 24) & 3)
    g1, b1 = (hi >> 20) & 15, (hi >> 16) & 15
    r2, g2, b2 = (hi >> 12) & 15, (hi >> 8) & 15, (hi >> 4) & 15
    d = _ETC2_DIST[(((hi >> 2) & 3) << 1) | (hi & 1)]
    c1 = (r1 * 17, g1 * 17, b1 * 17)
    c2 = (r2 * 17, g2 * 17, b2 * 17)
    pal = ((*c1, 255), (_cl(c2[0] + d), _cl(c2[1] + d), _cl(c2[2] + d), 255), (*c2, 255),
           (_cl(c2[0] - d), _cl(c2[1] - d), _cl(c2[2] - d), 255))
    return _paint(lo, pal, opaque)


def _etc2_h(hi, lo, opaque):
    r1 = (hi >> 27) & 15
    g1 = (((hi >> 24) & 7) << 1) | ((hi >> 20) & 1)
    b1 = (((hi >> 19) & 1) << 3) | ((hi >> 15) & 7)
    r2, g2, b2 = (hi >> 11) & 15, (hi >> 7) & 15, (hi >> 3) & 15
    c1 = (r1 * 17, g1 * 17, b1 * 17)
    c2 = (r2 * 17, g2 * 17, b2 * 17)
    v1 = (c1[0] << 16) | (c1[1] << 8) | c1[2]
    v2 = (c2[0] << 16) | (c2[1] << 8) | c2[2]
    d = _ETC2_DIST[(((hi >> 2) & 1) << 2) | ((hi & 1) << 1) | (1 if v1 >= v2 else 0)]
    pal = tuple((_cl(c[0] + s), _cl(c[1] + s), _cl(c[2] + s), 255) for c, s in ((c1, d), (c1, -d), (c2, d), (c2, -d)))
    return _paint(lo, pal, opaque)


def _etc2_planar(hi, lo):
    v = (hi << 32) | lo
    ro = (v >> 57) & 63
    go = (((v >> 56) & 1) << 6) | ((v >> 49) & 63)
    bo = (((v >> 48) & 1) << 5) | (((v >> 43) & 3) << 3) | ((v >> 39) & 7)
    rh = (((v >> 34) & 31) << 1) | ((v >> 32) & 1)
    gh, bh = (v >> 25) & 127, (v >> 19) & 63
    rv, gv, bv = (v >> 13) & 63, (v >> 6) & 127, v & 63
    e6 = lambda c: (c << 2) | (c >> 4)
    e7 = lambda c: (c << 1) | (c >> 6)
    O = (e6(ro), e7(go), e6(bo))
    H = (e6(rh), e7(gh), e6(bh))
    V = (e6(rv), e7(gv), e6(bv))
    out = []
    for y in range(4):
        for x in range(4):
            out.append(tuple(_cl((x * (H[k] - O[k]) + y * (V[k] - O[k]) + 4 * O[k] + 2) >> 2) for k in range(3)) + (255,))
    return out


def _eac8(b, o=0):
    """EAC alpha block (8-bit values), row-major."""
    v = int.from_bytes(b[o:o + 8], "big")
    base, mult, tab = v >> 56, (v >> 52) & 15, _EAC_MOD[(v >> 48) & 15]
    out = [0] * 16
    for i in range(16):
        out[(i & 3) * 4 + (i >> 2)] = _cl(base + tab[(v >> (45 - 3 * i)) & 7] * mult)
    return out


def _eac11(b, o=0, signed=False):
    """EAC R11 block -> 8-bit values (11-bit value >> 3; signed: mapped to 0..255 like Texture2DDecoder)."""
    v = int.from_bytes(b[o:o + 8], "big")
    base, mult, tab = v >> 56, (v >> 52) & 15, _EAC_MOD[(v >> 48) & 15]
    out = [0] * 16
    if signed:
        base = base - 256 if base > 127 else base
        if base == -128:
            base = -127
    for i in range(16):
        m = tab[(v >> (45 - 3 * i)) & 7]
        if signed:
            val = base * 8 + m * (mult * 8 if mult else 1)
            val = -1023 if val < -1023 else 1023 if val > 1023 else val
            px = (val + 1023) * 255 // 2046
        else:
            val = base * 8 + 4 + m * (mult * 8 if mult else 1)
            val = 0 if val < 0 else 2047 if val > 2047 else val
            px = val >> 3
        out[(i & 3) * 4 + (i >> 2)] = px
    return out


def _etc1(b):
    return _etc(b, 1)


def _etc2(b):
    return _etc(b, 2)


def _etc2a1(b):
    return _etc(b, 3)


def _etc2a8(b):
    return _rgb_with_alpha(_etc(b[8:16], 2), _eac8(b, 0))


def _eacr(b):
    return [(v, v, v, 255) for v in _eac11(b)]


def _eacrs(b):
    return [(v, v, v, 255) for v in _eac11(b, signed=True)]


def _eacrg(b):
    return [(r, g, 0, 255) for r, g in zip(_eac11(b, 0), _eac11(b, 8))]


def _eacrgs(b):
    return [(r, g, 0, 255) for r, g in zip(_eac11(b, 0, True), _eac11(b, 8, True))]


# ---------------------------------------------------------------- BC7 (BPTC)
# BPTC (BC7) partition / anchor tables (D3D11 / Khronos BPTC spec); partitions packed 2 bits per pixel
_BC7_P2 = (
    0x50505050, 0x40404040, 0x54545454, 0x54505040, 0x50404000, 0x55545450,
    0x55545040, 0x54504000, 0x50400000, 0x55555450, 0x55544000, 0x54400000,
    0x55555440, 0x55550000, 0x55555500, 0x55000000, 0x55150100, 0x00004054,
    0x15010000, 0x00405054, 0x00004050, 0x15050100, 0x05010000, 0x40505054,
    0x00404050, 0x05010100, 0x14141414, 0x05141450, 0x01155440, 0x00555500,
    0x15014054, 0x05414150, 0x44444444, 0x55005500, 0x11441144, 0x05055050,
    0x05500550, 0x11114444, 0x41144114, 0x44111144, 0x15055054, 0x01055040,
    0x05041050, 0x05455150, 0x14414114, 0x50050550, 0x41411414, 0x00141400,
    0x00041504, 0x00105410, 0x10541000, 0x04150400, 0x50410514, 0x41051450,
    0x05415014, 0x14054150, 0x41050514, 0x41505014, 0x40011554, 0x54150140,
    0x50505500, 0x00555050, 0x15151010, 0x54540404,
)
_BC7_P3 = (
    0xAA685050, 0x6A5A5040, 0x5A5A4200, 0x5450A0A8, 0xA5A50000, 0xA0A05050,
    0x5555A0A0, 0x5A5A5050, 0xAA550000, 0xAA555500, 0xAAAA5500, 0x90909090,
    0x94949494, 0xA4A4A4A4, 0xA9A59450, 0x2A0A4250, 0xA5945040, 0x0A425054,
    0xA5A5A500, 0x55A0A0A0, 0xA8A85454, 0x6A6A4040, 0xA4A45000, 0x1A1A0500,
    0x0050A4A4, 0xAAA59090, 0x14696914, 0x69691400, 0xA08585A0, 0xAA821414,
    0x50A4A450, 0x6A5A0200, 0xA9A58000, 0x5090A0A8, 0xA8A09050, 0x24242424,
    0x00AA5500, 0x24924924, 0x24499224, 0x50A50A50, 0x500AA550, 0xAAAA4444,
    0x66660000, 0xA5A0A5A0, 0x50A050A0, 0x69286928, 0x44AAAA44, 0x66666600,
    0xAA444444, 0x54A854A8, 0x95809580, 0x96969600, 0xA85454A8, 0x80959580,
    0xAA141414, 0x96960000, 0xAAAA1414, 0xA05050A0, 0xA0A5A5A0, 0x96000000,
    0x40804080, 0xA9A8A9A8, 0xAAAAAA44, 0x2A4A5254,
)
_BC7_A2 = (15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 2, 8, 2, 2, 8, 8, 15, 2, 8, 2, 2, 8, 8, 2, 2,
            15, 15, 6, 8, 2, 8, 15, 15, 2, 8, 2, 2, 2, 15, 15, 6, 6, 2, 6, 8, 15, 15, 2, 2, 15, 15, 15, 15, 15, 2, 2, 15)
_BC7_A3A = (3, 3, 15, 15, 8, 3, 15, 15, 8, 8, 6, 6, 6, 5, 3, 3, 3, 3, 8, 15, 3, 3, 6, 10, 5, 8, 8, 6, 8, 5, 15, 15,
            8, 15, 3, 5, 6, 10, 8, 15, 15, 3, 15, 5, 15, 15, 15, 15, 3, 15, 5, 5, 5, 8, 5, 10, 5, 10, 8, 13, 15, 12, 3, 3)
_BC7_A3B = (15, 8, 8, 3, 15, 15, 3, 8, 15, 15, 15, 15, 15, 15, 15, 8, 15, 8, 15, 3, 15, 8, 15, 8, 3, 15, 6, 10, 15, 15, 10, 8,
            15, 3, 15, 10, 10, 8, 9, 10, 6, 15, 8, 15, 3, 6, 6, 8, 15, 3, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 3, 15, 15, 8)
_BC7_W = {2: (0, 21, 43, 64), 3: (0, 9, 18, 27, 37, 46, 55, 64),
          4: (0, 4, 9, 13, 17, 21, 26, 30, 34, 38, 43, 47, 51, 55, 60, 64)}
# mode -> (subsets, partition bits, rotation bits, index-selection bit, colour bits, alpha bits, endpoint p-bits,
#          shared p-bits, index bits, secondary index bits)
_BC7_MODES = ((3, 4, 0, 0, 4, 0, 1, 0, 3, 0), (2, 6, 0, 0, 6, 0, 0, 1, 3, 0), (3, 6, 0, 0, 5, 0, 0, 0, 2, 0),
              (2, 6, 0, 0, 7, 0, 1, 0, 2, 0), (1, 0, 2, 1, 5, 6, 0, 0, 2, 3), (1, 0, 2, 0, 7, 8, 0, 0, 2, 2),
              (1, 0, 0, 0, 7, 7, 1, 0, 4, 0), (2, 6, 0, 0, 5, 5, 1, 0, 2, 0))


def _bc7(blk):
    v = int.from_bytes(blk, "little")
    if not v & 0xFF:
        return [(0, 0, 0, 0)] * 16          # reserved mode 8: transparent black
    mode = ((v & 0xFF) & -(v & 0xFF)).bit_length() - 1
    ns, pb, rb, isb, cb, ab, epb, spb, ib, ib2 = _BC7_MODES[mode]
    pos = mode + 1

    def rd(n):
        nonlocal pos
        r = (v >> pos) & ((1 << n) - 1)
        pos += n
        return r
    part = rd(pb)
    rot = rd(rb)
    isel = rd(isb)
    ne = ns * 2
    ep = [[0, 0, 0, 255] for _ in range(ne)]
    for c in range(3):
        for e in range(ne):
            ep[e][c] = rd(cb)
    if ab:
        for e in range(ne):
            ep[e][3] = rd(ab)
    nb_c, nb_a = cb, ab
    if epb:
        for e in range(ne):
            p = rd(1)
            for c in range(4 if ab else 3):
                ep[e][c] = (ep[e][c] << 1) | p
        nb_c += 1
        nb_a += 1 if ab else 0
    elif spb:
        for sub in range(ns):
            p = rd(1)
            for e in (2 * sub, 2 * sub + 1):
                for c in range(3):
                    ep[e][c] = (ep[e][c] << 1) | p
        nb_c += 1
    for e in range(ne):
        for c in range(3):
            ep[e][c] = (ep[e][c] << (8 - nb_c)) | (ep[e][c] >> (2 * nb_c - 8))
        if ab:
            ep[e][3] = (ep[e][3] << (8 - nb_a)) | (ep[e][3] >> (2 * nb_a - 8))
    if ns == 1:
        pmap, anchors = 0, (0,)
    elif ns == 2:
        pmap, anchors = _BC7_P2[part], (0, _BC7_A2[part])
    else:
        pmap, anchors = _BC7_P3[part], (0, _BC7_A3A[part], _BC7_A3B[part])
    subs = [(pmap >> (2 * i)) & 3 for i in range(16)]
    idx1 = [rd(ib - 1 if i in anchors else ib) for i in range(16)]   # anchors are pixel 0 / subset anchors
    idx2 = [rd(ib2 - 1 if i == 0 else ib2) for i in range(16)] if ib2 else None
    w1, w2 = _BC7_W[ib], _BC7_W[ib2] if ib2 else None
    out = []
    for i in range(16):
        s0 = subs[i]
        lo, hi = ep[2 * s0], ep[2 * s0 + 1]
        if idx2 is None:
            wc = wa = w1[idx1[i]]
        elif isel:
            wc, wa = w2[idx2[i]], w1[idx1[i]]
        else:
            wc, wa = w1[idx1[i]], w2[idx2[i]]
        px = [(lo[c] * (64 - wc) + hi[c] * wc + 32) >> 6 for c in range(3)]
        px.append((lo[3] * (64 - wa) + hi[3] * wa + 32) >> 6)
        if rot:
            px[3], px[rot - 1] = px[rot - 1], px[3]
        out.append(tuple(px))
    return out


# ---------------------------------------------------------------- ASTC (LDR profile, 2D)
# Khronos Data Format spec ch. 23 / ARM astcenc: block modes, integer sequence encoding (trits/quints), colour endpoint
# modes, weight infill, partition hash, void-extent blocks. HDR endpoint modes (per partition) / HDR void extents and
# illegal encodings decode to the LDR error colour (opaque magenta, spec; astcenc 4+ returns NaN -> white for whole-block
# errors). Output = top 8 bits of the UNORM16 interpolation (identical to astcenc's U8 decode).
_ASTC_ERR = (255, 0, 255, 255)
# range index -> (trits, quints, bits); levels 2,3,4,5,6,8,10,12,16,20,24,32,40,48,64,80,96,128,160,192,256
_ISE = ((0, 0, 1), (1, 0, 0), (0, 0, 2), (0, 1, 0), (1, 0, 1), (0, 0, 3), (0, 1, 1), (1, 0, 2), (0, 0, 4), (0, 1, 2),
        (1, 0, 3), (0, 0, 5), (0, 1, 3), (1, 0, 4), (0, 0, 6), (0, 1, 4), (1, 0, 5), (0, 0, 7), (0, 1, 5), (1, 0, 6), (0, 0, 8))


def _ise_bits(n, q):
    t, qu, b = _ISE[q]
    return n * b + ((n * 8 + 4) // 5 if t else (n * 7 + 2) // 3 if qu else 0)


def _trit_table():
    out = []
    for T in range(256):
        bit = lambda i: (T >> i) & 1  # noqa: E731
        if (T >> 2) & 7 == 7:
            C = ((T >> 5) & 7) << 2 | (T & 3)
            t4 = t3 = 2
        else:
            C = T & 31
            if (T >> 5) & 3 == 3:
                t4, t3 = 2, bit(7)
            else:
                t4, t3 = bit(7), (T >> 5) & 3
        if C & 3 == 3:
            t2, t1, t0 = 2, (C >> 4) & 1, ((C >> 3) & 1) << 1 | ((C >> 2) & 1 & ~(C >> 3) & 1)
        elif (C >> 2) & 3 == 3:
            t2, t1, t0 = 2, 2, C & 3
        else:
            t2, t1, t0 = (C >> 4) & 1, (C >> 2) & 3, ((C >> 1) & 1) << 1 | (C & 1 & ~(C >> 1) & 1)
        out.append((t0, t1, t2, t3, t4))
    return out


def _quint_table():
    out = []
    for Q in range(128):
        if (Q >> 1) & 3 == 3 and (Q >> 5) & 3 == 0:
            q0 = q1 = 4
            q2 = (Q & 1) << 2 | (((Q >> 4) & 1) & ~Q & 1) << 1 | (((Q >> 3) & 1) & ~Q & 1)
        else:
            if (Q >> 1) & 3 == 3:
                q2 = 4
                C = ((Q >> 3) & 3) << 3 | ((~Q >> 5) & 3) << 1 | (Q & 1)
            else:
                q2 = (Q >> 5) & 3
                C = Q & 31
            if C & 7 == 5:
                q1, q0 = 4, (C >> 3) & 3
            else:
                q1, q0 = (C >> 3) & 3, C & 7
        out.append((q0, q1, q2))
    return out


_TRITS, _QUINTS = _trit_table(), _quint_table()


def _ise_decode(v, n, q):
    """n values of range q from the low bits of int v -> list of (packed = tq << bits | bits) values."""
    t, qu, b = _ISE[q]
    mask = (1 << b) - 1
    out = []
    if t:
        for _ in range(0, n, 5):
            m0 = v & mask; v >>= b; T = v & 3; v >>= 2
            m1 = v & mask; v >>= b; T |= (v & 3) << 2; v >>= 2
            m2 = v & mask; v >>= b; T |= (v & 1) << 4; v >>= 1
            m3 = v & mask; v >>= b; T |= (v & 3) << 5; v >>= 2
            m4 = v & mask; v >>= b; T |= (v & 1) << 7; v >>= 1
            tr = _TRITS[T]
            out += [tr[0] << b | m0, tr[1] << b | m1, tr[2] << b | m2, tr[3] << b | m3, tr[4] << b | m4]
    elif qu:
        for _ in range(0, n, 3):
            m0 = v & mask; v >>= b; Q = v & 7; v >>= 3
            m1 = v & mask; v >>= b; Q |= (v & 3) << 3; v >>= 2
            m2 = v & mask; v >>= b; Q |= (v & 3) << 5; v >>= 2
            qq = _QUINTS[Q]
            out += [qq[0] << b | m0, qq[1] << b | m1, qq[2] << b | m2]
    else:
        for _ in range(n):
            out.append(v & mask)
            v >>= b
    return out[:n]


def _rep(m, b, to):
    r, s = 0, to
    while s > 0:
        s -= b
        r |= (m << s) if s >= 0 else (m >> -s)
    return r & ((1 << to) - 1)


def _unq_tables():
    """range index -> list (packed ISE value -> unquantized) for colour endpoints (0..255) and weights (0..64)."""
    cbc = {(1, 1): lambda m: 0, (1, 2): lambda m: ((m >> 1) & 1) * 0x116, (1, 3): lambda m: ((m >> 1) & 3) * 0x84 | ((m >> 1) & 3),
           (1, 4): lambda m: ((m >> 1) & 7) << 6 | ((m >> 1) & 7), (1, 5): lambda m: ((m >> 1) & 15) << 5 | ((m >> 1) & 15) >> 2,
           (1, 6): lambda m: ((m >> 1) & 31) << 4 | ((m >> 1) & 31) >> 4,
           (2, 1): lambda m: 0, (2, 2): lambda m: ((m >> 1) & 1) * 0x10C,
           (2, 3): lambda m: ((m >> 1) & 3) << 7 | ((m >> 1) & 3) << 1 | ((m >> 1) & 3) >> 1,
           (2, 4): lambda m: ((m >> 1) & 7) << 6 | ((m >> 1) & 7) >> 1, (2, 5): lambda m: ((m >> 1) & 15) << 5 | ((m >> 1) & 15) >> 3}
    cC = {(1, 1): 204, (1, 2): 93, (1, 3): 44, (1, 4): 22, (1, 5): 11, (1, 6): 5, (2, 1): 113, (2, 2): 54, (2, 3): 26, (2, 4): 13, (2, 5): 6}
    wb = {(1, 1): lambda m: 0, (1, 2): lambda m: ((m >> 1) & 1) * 0x45, (1, 3): lambda m: ((m >> 1) & 3) << 5 | ((m >> 1) & 3),
          (2, 1): lambda m: 0, (2, 2): lambda m: ((m >> 1) & 1) * 0x42}
    wC = {(1, 1): 50, (1, 2): 23, (1, 3): 11, (2, 1): 28, (2, 2): 13}
    col, wt = [], []
    for q, (t, qu, b) in enumerate(_ISE):
        kind = 1 if t else 2 if qu else 0
        levels = (3 if t else 5 if qu else 1) << b
        cl, wl = [], []
        for p in range(levels):
            D, m = p >> b, p & ((1 << b) - 1)
            if kind == 0:
                cl.append(_rep(m, b, 8))
                w = _rep(m, b, 6)
            elif b == 0:
                cl.append(0)
                w = (0, 32, 63)[D] if t else (0, 16, 32, 47, 63)[D]
            else:
                if (kind, b) in cC:
                    A = 0x1FF if m & 1 else 0
                    T = (D * cC[kind, b] + cbc[kind, b](m)) ^ A
                    cl.append((A & 0x80) | (T >> 2))
                else:
                    cl.append(0)
                if (kind, b) in wC:
                    A = 0x7F if m & 1 else 0
                    T = (D * wC[kind, b] + wb[kind, b](m)) ^ A
                    w = (A & 0x20) | (T >> 2)
                else:
                    w = 0
            wl.append(w + 1 if w > 32 else w)
        col.append(cl)
        wt.append(wl)
    return col, wt


_UNQ_C, _UNQ_W = _unq_tables()


def _astc_mode(bits):
    """block mode (11 bits) -> (grid w, grid h, dual plane, weight range index) | None (reserved)."""
    R = (bits >> 4) & 1
    H, D = (bits >> 9) & 1, (bits >> 10) & 1
    A = (bits >> 5) & 3
    if bits & 3:
        R |= (bits & 3) << 1
        B = (bits >> 7) & 3
        k = (bits >> 2) & 3
        if k == 0:
            x, y = B + 4, A + 2
        elif k == 1:
            x, y = B + 8, A + 2
        elif k == 2:
            x, y = A + 2, B + 8
        else:
            B &= 1
            x, y = (B + 2, A + 2) if bits & 0x100 else (A + 2, B + 6)
    else:
        R |= ((bits >> 2) & 3) << 1
        if (bits >> 2) & 3 == 0:
            return None
        B = (bits >> 9) & 3
        k = (bits >> 7) & 3
        if k == 0:
            x, y = 12, A + 2
        elif k == 1:
            x, y = A + 2, 12
        elif k == 2:
            x, y, D, H = A + 6, B + 6, 0, 0
        else:
            k2 = (bits >> 5) & 3
            if k2 == 0:
                x, y = 6, 10
            elif k2 == 1:
                x, y = 10, 6
            else:
                return None
    return x, y, D, R - 2 + 6 * H


def _hash52(p):
    M = 0xFFFFFFFF
    p ^= p >> 15
    p = (p - (p << 17)) & M
    p = (p + (p << 7)) & M
    p = (p + (p << 4)) & M
    p ^= p >> 5
    p = (p + (p << 16)) & M
    p ^= p >> 7
    p ^= p >> 3
    p = (p ^ (p << 6)) & M
    p ^= p >> 17
    return p


def _astc_partition(seed, x, y, count, small):
    if small:
        x, y = x << 1, y << 1
    seed += (count - 1) * 1024
    r = _hash52(seed)
    s = [(r >> k) & 15 for k in (0, 4, 8, 12, 16, 20, 24, 28, 18, 22, 26)] + [((r >> 30) | (r << 2)) & 15]
    s = [v * v for v in s]
    if seed & 1:
        sh1, sh2 = (4 if seed & 2 else 5), (6 if count == 3 else 5)
    else:
        sh1, sh2 = (6 if count == 3 else 5), (4 if seed & 2 else 5)
    sh3 = sh1 if seed & 0x10 else sh2
    s = [v >> sh for v, sh in zip(s, (sh1, sh2, sh1, sh2, sh1, sh2, sh1, sh2, sh3, sh3, sh3, sh3))]
    a = (s[0] * x + s[1] * y + (r >> 14)) & 0x3F
    b = (s[2] * x + s[3] * y + (r >> 10)) & 0x3F
    c = (s[4] * x + s[5] * y + (r >> 6)) & 0x3F if count >= 3 else 0
    d = (s[6] * x + s[7] * y + (r >> 2)) & 0x3F if count >= 4 else 0
    if a >= b and a >= c and a >= d:
        return 0
    if b >= c and b >= d:
        return 1
    return 2 if c >= d else 3


_ASTC_PCACHE = {}
_ASTC_ICACHE = {}


def _astc_ptable(seed, count, bw, bh):
    k = (seed, count, bw, bh)
    t = _ASTC_PCACHE.get(k)
    if t is None:
        small = bw * bh < 31
        t = [_astc_partition(seed, x, y, count, small) for y in range(bh) for x in range(bw)]
        if len(_ASTC_PCACHE) < 8192:
            _ASTC_PCACHE[k] = t
    return t


def _astc_infill(bw, bh, gw, gh):
    """per texel: ((index, factor) x up to 4) for the bilinear weight-grid infill (spec 'Weight Infill')."""
    k = (bw, bh, gw, gh)
    t = _ASTC_ICACHE.get(k)
    if t is None:
        ds, dt = (1024 + bw // 2) // (bw - 1), (1024 + bh // 2) // (bh - 1)
        t = []
        for y in range(bh):
            for x in range(bw):
                gs, gt = (ds * x * (gw - 1) + 32) >> 6, (dt * y * (gh - 1) + 32) >> 6
                js, fs, jt, ft = gs >> 4, gs & 15, gt >> 4, gt & 15
                v0 = js + jt * gw
                w11 = (fs * ft + 8) >> 4
                w10, w01 = ft - w11, fs - w11
                w00 = 16 - fs - ft + w11
                t.append(tuple((i, f) for i, f in ((v0, w00), (v0 + 1, w01), (v0 + gw, w10), (v0 + gw + 1, w11)) if f))
        _ASTC_ICACHE[k] = t
    return t


def _bts(a, b):
    """bit_transfer_signed: returns (a signed offset, b base)."""
    b = (b >> 1) | (a & 0x80)
    a = (a >> 1) & 0x3F
    return (a - 0x40 if a & 0x20 else a), b


def _bc(r, g, b, a):
    return (r + b) >> 1, (g + b) >> 1, b, a


def _c8(v):
    return 0 if v < 0 else 255 if v > 255 else v


def _astc_endpoints(mode, v):
    """LDR colour endpoint mode -> (e0, e1) RGBA 0..255 or None (HDR mode)."""
    if mode == 0:
        return (v[0], v[0], v[0], 255), (v[1], v[1], v[1], 255)
    if mode == 1:
        l0 = (v[0] >> 2) | (v[1] & 0xC0)
        l1 = min(l0 + (v[1] & 0x3F), 255)
        return (l0, l0, l0, 255), (l1, l1, l1, 255)
    if mode == 4:
        return (v[0], v[0], v[0], v[2]), (v[1], v[1], v[1], v[3])
    if mode == 5:
        o, l = _bts(v[1], v[0])
        oa, a = _bts(v[3], v[2])
        l1 = _c8(l + o)
        return (l, l, l, a), (l1, l1, l1, _c8(a + oa))
    if mode == 6:
        s = v[3]
        return ((v[0] * s) >> 8, (v[1] * s) >> 8, (v[2] * s) >> 8, 255), (v[0], v[1], v[2], 255)
    if mode in (8, 12):
        a0, a1 = (v[6], v[7]) if mode == 12 else (255, 255)
        if v[1] + v[3] + v[5] >= v[0] + v[2] + v[4]:
            return (v[0], v[2], v[4], a0), (v[1], v[3], v[5], a1)
        return _bc(v[1], v[3], v[5], a1), _bc(v[0], v[2], v[4], a0)
    if mode in (9, 13):
        r1, r0 = _bts(v[1], v[0])
        g1, g0 = _bts(v[3], v[2])
        b1, b0 = _bts(v[5], v[4])
        a1, a0 = _bts(v[7], v[6]) if mode == 13 else (0, 255)
        if r1 + g1 + b1 >= 0:
            return (r0, g0, b0, a0), (_c8(r0 + r1), _c8(g0 + g1), _c8(b0 + b1), _c8(a0 + a1))
        return (tuple(_c8(c) for c in _bc(r0 + r1, g0 + g1, b0 + b1, a0 + a1)), tuple(_c8(c) for c in _bc(r0, g0, b0, a0)))
    if mode == 10:
        s = v[3]
        return ((v[0] * s) >> 8, (v[1] * s) >> 8, (v[2] * s) >> 8, v[4]), (v[0], v[1], v[2], v[5])
    return None


def _astc_void(v, n):
    if v & 0x200 or (v >> 10) & 3 != 3:   # HDR void extent (not representable in LDR) / reserved bits not 11
        return [_ASTC_ERR] * n
    s0, s1, t0, t1 = (v >> 12) & 0x1FFF, (v >> 25) & 0x1FFF, (v >> 38) & 0x1FFF, (v >> 51) & 0x1FFF
    if not (s0 == s1 == t0 == t1 == 0x1FFF) and (s0 >= s1 or t0 >= t1):
        return [_ASTC_ERR] * n
    return [tuple((v >> (64 + 16 * i)) >> 8 & 0xFF for i in range(4))] * n


def _astc(blk, bw, bh):
    """One ASTC block -> bw*bh (r, g, b, a) tuples, row-major (LDR, decode to UNORM8 = top 8 bits of UNORM16)."""
    v = int.from_bytes(blk, "little")
    n = bw * bh
    if v & 0x1FF == 0x1FC:
        return _astc_void(v, n)
    md = _astc_mode(v & 0x7FF)
    if md is None:
        return [_ASTC_ERR] * n
    gw, gh, dual, wq = md
    parts = ((v >> 11) & 3) + 1
    nw = gw * gh * (dual + 1)
    wbits = _ise_bits(nw, wq)
    if gw > bw or gh > bh or nw > 64 or not 24 <= wbits <= 96 or (dual and parts == 4):
        return [_ASTC_ERR] * n
    below = 128 - wbits
    if parts == 1:
        cems = [(v >> 13) & 15]
        cbits_start = 17
    else:
        seed = (v >> 13) & 0x3FF
        lo = (v >> 23) & 0x3F
        cbits_start = 29
        if lo & 3 == 0:
            cems = [lo >> 2] * parts
        else:
            hs = 3 * parts - 4
            below -= hs
            et = (lo | (((v >> below) & ((1 << hs) - 1)) << 6)) >> 2
            base = (lo & 3) - 1
            cems = [((base + ((et >> i) & 1)) << 2) | ((et >> (parts + 2 * i)) & 3) for i in range(parts)]
    if dual:
        below -= 2
        ccs = (v >> below) & 3
    nvals = sum(((c >> 2) + 1) * 2 for c in cems)
    cbits = below - cbits_start
    if nvals > 18 or cbits < (13 * nvals + 4) // 5:
        return [_ASTC_ERR] * n
    cq = 20
    while cq > 4 and _ise_bits(nvals, cq) > cbits:
        cq -= 1
    # the sequence is read with exactly its own length: unstored trailing trit/quint bits are zero
    cvals = [_UNQ_C[cq][p] for p in _ise_decode((v >> cbits_start) & ((1 << _ise_bits(nvals, cq)) - 1), nvals, cq)]
    eps = []
    k = 0
    for c in cems:
        cnt = ((c >> 2) + 1) * 2
        e = _astc_endpoints(c, cvals[k:k + cnt])
        k += cnt
        eps.append(e)          # None: HDR mode -> its texels get the error colour (as astcenc in the LDR profile)
    rv = int(bin(v | (1 << 128))[:2:-1], 2) & ((1 << wbits) - 1)    # weights are stored bit-reversed from the top
    w = [_UNQ_W[wq][p] for p in _ise_decode(rv, nw, wq)]
    if dual:
        planes = (w[0::2], w[1::2])
    else:
        planes = (w,)
    if gw == bw and gh == bh:
        tw = planes
    else:
        inf = _astc_infill(bw, bh, gw, gh)
        tw = [[(sum(pl[i] * f for i, f in t) + 8) >> 4 for t in inf] for pl in planes]
    pt = _astc_ptable(seed, parts, bw, bh) if parts > 1 else None
    w1 = tw[0]
    w2 = tw[1] if dual else None
    out = []
    for i in range(n):
        e = eps[pt[i]] if pt else eps[0]
        if e is None:
            out.append(_ASTC_ERR)
            continue
        e0, e1 = e
        a = w1[i]
        px = []
        for c in range(4):
            ww = w2[i] if dual and c == ccs else a
            c0, c1 = e0[c] * 257, e1[c] * 257
            px.append(((c0 * (64 - ww) + c1 * ww + 32) >> 6) >> 8)
        out.append(tuple(px))
    return out


# ---------------------------------------------------------------- BC6H (BPTC float; D3D11 spec / bcdec)
# 14 modes (2-bit codes 00/01, 5-bit codes otherwise; 4 reserved 5-bit codes -> black), 1 or 2 subsets (BC7's first
# 32 two-subset partitions), delta-transformed endpoints, signed (SF16) and unsigned (UF16) unquantisation; texels are
# exact half floats (``_bc6h_half``). PNG output: each channel clamped to [0, 1] and scaled by 255 (round half up),
# alpha 255 - no tone mapping, so the 8-bit image equals what texture2ddecoder / UnityPy / AssetStudio export; values
# above 1.0 (HDR range) are clipped: ``bc6h_range`` reports the real min/max and the clipped-texel count.
# Per mode: endpoint field bit layout ("<channel><endpoint>[<shift][*bits][r = bits stored reversed]", d = 5 partition
# bits), endpoint precision and delta precisions R/G/B (extracted from bcdec.h's per-mode reads; = the D3D11 table).
_BC6_LAYOUT = (
    (0b00000, "g2<4 b2<4 b3<4 r0*10 g0*10 b0*10 r1*5 g3<4 g2*4 g1*5 b3 g3*4 b1*5 b3<1 b2*4 r2*5 b3<2 r3*5 b3<3 d"),
    (0b00001, "g2<5 g3<4 g3<5 r0*7 b3 b3<1 b2<4 g0*7 b2<5 b3<2 g2<4 b0*7 b3<3 b3<5 b3<4 r1*6 g2*4 g1*6 g3*4 b1*6 b2*4 r2*6 r3*6 d"),
    (0b00010, "r0*10 g0*10 b0*10 r1*5 r0<10 g2*4 g1*4 g0<10 b3 g3*4 b1*4 b0<10 b3<1 b2*4 r2*5 b3<2 r3*5 b3<3 d"),
    (0b00110, "r0*10 g0*10 b0*10 r1*4 r0<10 g3<4 g2*4 g1*5 g0<10 g3*4 b1*4 b0<10 b3<1 b2*4 r2*4 b3 b3<2 r3*4 g2<4 b3<3 d"),
    (0b01010, "r0*10 g0*10 b0*10 r1*4 r0<10 b2<4 g2*4 g1*4 g0<10 b3 g3*4 b1*5 b0<10 b2*4 r2*4 b3<1 b3<2 r3*4 b3<4 b3<3 d"),
    (0b01110, "r0*9 b2<4 g0*9 g2<4 b0*9 b3<4 r1*5 g3<4 g2*4 g1*5 b3 g3*4 b1*5 b3<1 b2*4 r2*5 b3<2 r3*5 b3<3 d"),
    (0b10010, "r0*8 g3<4 b2<4 g0*8 b3<2 g2<4 b0*8 b3<3 b3<4 r1*6 g2*4 g1*5 b3 g3*4 b1*5 b3<1 b2*4 r2*6 r3*6 d"),
    (0b10110, "r0*8 b3 b2<4 g0*8 g2<5 g2<4 b0*8 g3<5 b3<4 r1*5 g3<4 g2*4 g1*6 g3*4 b1*5 b3<1 b2*4 r2*5 b3<2 r3*5 b3<3 d"),
    (0b11010, "r0*8 b3<1 b2<4 g0*8 b2<5 g2<4 b0*8 b3<5 b3<4 r1*5 g3<4 g2*4 g1*5 b3 g3*4 b1*6 b2*4 r2*5 b3<2 r3*5 b3<3 d"),
    (0b11110, "r0*6 g3<4 b3 b3<1 b2<4 g0*6 g2<5 b2<5 b3<2 g2<4 b0*6 g3<5 b3<3 b3<5 b3<4 r1*6 g2*4 g1*6 g3*4 b1*6 b2*4 r2*6 r3*6 d"),
    (0b00011, "r0*10 g0*10 b0*10 r1*10 g1*10 b1*10"),
    (0b00111, "r0*10 g0*10 b0*10 r1*9 r0<10 g1*9 g0<10 b1*9 b0<10"),
    (0b01011, "r0*10 g0*10 b0*10 r1*8 r0<10*2r g1*8 g0<10*2r b1*8 b0<10*2r"),
    (0b01111, "r0*10 g0*10 b0*10 r1*4 r0<10*6r g1*4 g0<10*6r b1*4 b0<10*6r"),
)
_BC6_BITS = ((10, 5, 5, 5), (7, 6, 6, 6), (11, 5, 4, 4), (11, 4, 5, 4), (11, 4, 4, 5), (9, 5, 5, 5), (8, 6, 5, 5),
             (8, 5, 6, 5), (8, 5, 5, 6), (6, 6, 6, 6), (10, 10, 10, 10), (11, 9, 9, 9), (12, 8, 8, 8), (16, 4, 4, 4))
_BC6_MODES = {}   # mode code -> (mode index, [(channel, endpoint, shift, bits, reversed) | None for partition bits])
for _i, (_code, _lay) in enumerate(_BC6_LAYOUT):
    _f = []
    for _t in _lay.split():
        if _t == "d":
            _f.append(None)
            continue
        _rev = _t.endswith("r")
        _t = _t.rstrip("r")
        _n = int(_t.split("*")[1]) if "*" in _t else 1
        _s = int(_t.split("*")[0].split("<")[1]) if "<" in _t else 0
        _f.append(("rgb".index(_t[0]), int(_t[1]), _s, _n, _rev))
    _BC6_MODES[_code] = (_i, _f)
_BC6_ZERO = [(0, 0, 0)] * 16


def _sext(v, bits):
    return v - (1 << bits) if v & (1 << (bits - 1)) else v


def _bc6_unq(v, bits, signed):
    if not signed:
        if bits >= 15:
            return v
        if v == 0:
            return 0
        if v == (1 << bits) - 1:
            return 0xFFFF
        return ((v << 16) + 0x8000) >> bits
    if bits >= 16:
        return v
    s, v = (v < 0), abs(v)
    u = 0 if v == 0 else 0x7FFF if v >= (1 << (bits - 1)) - 1 else ((v << 15) + 0x4000) >> (bits - 1)
    return -u if s else u


def _bc6_fin(v, signed):
    if not signed:
        return (v * 31) >> 6
    v = -((-v * 31) >> 5) if v < 0 else (v * 31) >> 5
    return 0x8000 | -v if v < 0 else v


def _bc6h_half(blk, signed=False):
    """16 (r, g, b) IEEE half-float bit patterns, row-major."""
    v = int.from_bytes(blk, "little")
    code = v & 3
    pos = 2
    if code > 1:
        code |= ((v >> 2) & 7) << 2
        pos = 5
    m = _BC6_MODES.get(code)
    if m is None:
        return _BC6_ZERO                      # reserved mode: all channels zero
    mode, fields = m
    ep = [[0, 0, 0, 0] for _ in range(3)]     # [channel][w, x, y, z]
    part = 0
    for f in fields:
        if f is None:
            part = (v >> pos) & 31
            pos += 5
            continue
        c, e, s, n, rev = f
        x = (v >> pos) & ((1 << n) - 1)
        pos += n
        if rev:
            x = int(format(x, f"0{n}b")[::-1], 2)
        ep[c][e] |= x << s
    wb, *db = _BC6_BITS[mode]
    nsub = 1 if mode >= 10 else 2
    ne = 2 * nsub
    for c in range(3):
        e = ep[c]
        if signed:
            e[0] = _sext(e[0], wb)
        if mode not in (9, 10) or signed:
            for i in range(1, ne):
                e[i] = _sext(e[i], db[c])
        if mode not in (9, 10):
            for i in range(1, ne):
                e[i] = (e[i] + e[0]) & ((1 << wb) - 1)
                if signed:
                    e[i] = _sext(e[i], wb)
        for i in range(ne):
            e[i] = _bc6_unq(e[i], wb, signed)
    if nsub == 1:
        wts, ib, subs, anchors = _BC7_W[4], 4, [0] * 16, (0,)
    else:
        pmap = _BC7_P2[part]
        wts, ib, subs, anchors = _BC7_W[3], 3, [(pmap >> (2 * i)) & 3 for i in range(16)], (0, _BC7_A2[part])
    out = []
    for i in range(16):
        n = ib - 1 if i in anchors else ib
        w = wts[(v >> pos) & ((1 << n) - 1)]
        pos += n
        s = 2 * subs[i]
        out.append(tuple(_bc6_fin((ep[c][s] * (64 - w) + ep[c][s + 1] * w + 32) >> 6, signed) for c in range(3)))
    return out


_H2U8 = None


def _half_u8():
    global _H2U8
    if _H2U8 is None:
        t = bytearray(65536)
        for h in range(65536):
            f = struct.unpack("<e", h.to_bytes(2, "little"))[0]
            t[h] = 0 if not f > 0 else 255 if f >= 1 else int(f * 255 + 0.5)   # NaN / negative -> 0
        _H2U8 = bytes(t)
    return _H2U8


def _bc6h(blk, signed=False):
    t = _half_u8()
    return [(t[r], t[g], t[b], 255) for r, g, b in _bc6h_half(blk, signed)]


_H2F = None


def _half_f():
    global _H2F
    if _H2F is None:
        _H2F = struct.unpack("<65536e", b"".join(h.to_bytes(2, "little") for h in range(65536)))
    return _H2F


def bc6h_range(w, h, data, signed=False):
    """(min, max, texels outside [0, 1]) of the decoded half floats of the top mip (what the 8-bit PNG clips);
    NaN / infinity bit patterns are ignored for min / max."""
    F = _half_f()
    bw, bh = (w + 3) // 4, (h + 3) // 4
    lo, hi, clipped = float("inf"), float("-inf"), 0
    seen = {}
    for by in range(bh):
        for bx in range(bw):
            o = (by * bw + bx) * 16
            blk = bytes(data[o:o + 16])
            r = seen.get(blk)
            if r is None:
                fl = [[F[c] for c in p] for p in _bc6h_half(blk, signed)]
                fin = [x for p in fl for x in p if x == x and abs(x) != float("inf")]
                r = (min(fin, default=0.0), max(fin, default=0.0), [any(x < 0 or x > 1 for x in p) for p in fl])
                if len(seen) < 65536:
                    seen[blk] = r
            lo, hi = min(lo, r[0]), max(hi, r[1])
            if bx * 4 + 4 <= w and by * 4 + 4 <= h:
                clipped += sum(r[2])
            else:
                clipped += sum(1 for i in range(16) if r[2][i] and bx * 4 + i % 4 < w and by * 4 + i // 4 < h)
    return (lo, hi, clipped) if bw and bh else (0.0, 0.0, 0)


# ---------------------------------------------------------------- ATC (AMD/Qualcomm ATI_texture_compression)
# Colour block (8 bytes): c0 = RGB555 + method bit 15, c1 = RGB565, 2-bit indices. Method 0: c0, 5/8 c0 + 3/8 c1,
# 3/8 c0 + 5/8 c1, c1; method 1: black, c0 - c1/4 (clamped), c0, c1 (bimg / texture2ddecoder semantics, the
# decoder UnityPy and AssetStudio use). ATC RGBA explicit = 4-bit alpha block (as DXT3) + colour; ATC RGBA
# interpolated (Unity ATC_RGBA8) = BC3 alpha block + colour.
def _q(v, bits):
    v = (v << (8 - bits)) & 255
    return v | (v >> bits)


def _atc(blk, o=0):
    c0 = blk[o] | blk[o + 1] << 8
    c1 = blk[o + 2] | blk[o + 3] << 8
    b1, g1, r1 = _q(c1 & 31, 5), _q((c1 >> 5) & 63, 6), _q((c1 >> 11) & 31, 5)
    b0, g0, r0 = _q(c0 & 31, 5), _q((c0 >> 5) & 31, 5), _q((c0 >> 10) & 31, 5)
    if not c0 & 0x8000:
        pal = ((r0, g0, b0, 255), ((5 * r0 + 3 * r1) // 8, (5 * g0 + 3 * g1) // 8, (5 * b0 + 3 * b1) // 8, 255),
               ((3 * r0 + 5 * r1) // 8, (3 * g0 + 5 * g1) // 8, (3 * b0 + 5 * b1) // 8, 255), (r1, g1, b1, 255))
    else:
        pal = ((0, 0, 0, 255), (max(0, r0 - r1 // 4), max(0, g0 - g1 // 4), max(0, b0 - b1 // 4), 255),
               (r0, g0, b0, 255), (r1, g1, b1, 255))
    idx = int.from_bytes(blk[o + 4:o + 8], "little")
    return [pal[(idx >> (2 * i)) & 3] for i in range(16)]


def _atca_explicit(blk):
    bits = int.from_bytes(blk[0:8], "little")
    return _rgb_with_alpha(_atc(blk, 8), [((bits >> (4 * i)) & 15) * 17 for i in range(16)])


def _atca_interp(blk):
    return _rgb_with_alpha(_atc(blk, 8), _bc3_alpha(blk, 0))


# ---------------------------------------------------------------- PVRTC1 2bpp / 4bpp (PowerVR)
# Not block-independent: every texel blends the bilinearly upscaled low-resolution colour images A and B of the 2x2
# nearest blocks (wrapping at the edges), so whole images are decoded (``_pvrtc_image``). Blocks are stored in Morton
# (Z) order; the block grid must be a power of two on each side. Colours: A = RGB554 / ARGB3443, B = RGB555 /
# ARGB3444 (bit 15 = opaque), modulation 2 bits per texel (4bpp; punch-through mode: weight 4/8 + alpha 0) or
# 1 bit per texel / 2 bits for every other texel with H / V / HV interpolation of the rest (2bpp). Integer maths as
# PowerVR's PVRTDecompress (identical output; texture2ddecoder matches it too).
_PVR_W4 = ((2, 2, 0), (1, 3, 0), (0, 4, 0), (0, 3, 1))
_PVR_W8 = ((4, 4, 0), (3, 5, 0), (2, 6, 0), (1, 7, 0), (0, 8, 0), (0, 7, 1), (0, 6, 2), (0, 5, 3))
_L16 = 0xFFFF_FFFF_FFFF_FFFF


def _morton(x, y, mn):
    off = shift = 0
    m = 1
    while m < mn:
        off |= ((y & m) | ((x & m) << 1)) << shift
        m <<= 1
        shift += 1
    return off | (((x | y) >> shift) << (shift * 2))


def _pvr_colors(blk):
    """(A, B) packed as 16-bit lanes r | g << 16 | b << 32 | a << 48 (5-bit r/g/b, 4-bit a)."""
    ca = blk[4] | blk[5] << 8
    cb = blk[6] | blk[7] << 8
    if ca & 0x8000:
        a = (ca >> 10 & 31, ca >> 5 & 31, (ca & 0x1E) | (ca >> 4 & 1), 15)
    else:
        a = ((ca >> 7 & 0x1E) | (ca >> 11 & 1), (ca >> 3 & 0x1E) | (ca >> 7 & 1), (ca << 1 & 0x1C) | (ca >> 2 & 3), ca >> 11 & 0xE)
    if cb & 0x8000:
        b = (cb >> 10 & 31, cb >> 5 & 31, cb & 31, 15)
    else:
        b = ((cb >> 7 & 0x1E) | (cb >> 11 & 1), (cb >> 3 & 0x1E) | (cb >> 7 & 1), (cb << 1 & 0x1E) | (cb >> 3 & 1), cb >> 11 & 0xE)
    return a[0] | a[1] << 16 | a[2] << 32 | a[3] << 48, b[0] | b[1] << 16 | b[2] << 32 | b[3] << 48


def _pvr_weights(blk, two):
    """Per-texel modulation weights 0..8 (negative = interpolate later: -1 vertical, -2 horizontal, -3 both) and the
    punch-through texel set."""
    mode = blk[4] & 1
    bits = blk[0] | blk[1] << 8 | blk[2] << 16 | blk[3] << 24
    pt = 0
    if not two:
        if mode:
            wt = []
            for i in range(16):
                m = (bits >> (2 * i)) & 3
                wt.append((0, 4, 4, 8)[m])
                if m == 2:
                    pt |= 1 << i
        else:
            wt = [(0, 3, 5, 8)[(bits >> (2 * i)) & 3] for i in range(16)]
        return wt, pt
    if not mode:
        return [8 if bits >> i & 1 else 0 for i in range(32)], 0
    fill = (-1 if blk[2] & 0x10 else -2) if blk[0] & 1 else -3
    wt = [0] * 32
    for y in range(4):
        for x in range(8):
            if (x ^ y) & 1:
                wt[y * 8 + x] = fill
    k = 0
    for y in range(4):
        for x in range(8):
            if not (x ^ y) & 1:
                wt[y * 8 + x] = (0, 3, 5, 8)[(bits >> (2 * k)) & 3]
                k += 1
    wt[0] = (wt[0] + 3) & 8
    if blk[0] & 1:
        wt[20] = (wt[20] + 3) & 8
    return wt, 0


def _pvr_conv(s, two):
    """Bilinear sum (x16 for 4bpp, x32 for 2bpp) of 5554 colours -> 8-bit lanes (PVRTDecompress' expansion)."""
    rgb, a = s & 0xFFFF_FFFF_FFFF, s >> 48
    if two:
        return (((rgb >> 2) & 0x3FFF_3FFF_3FFF) + ((rgb >> 7) & 0x01FF_01FF_01FF)) | (((a >> 1) + (a >> 5)) << 48)
    return (((rgb >> 1) & 0x7FFF_7FFF_7FFF) + ((rgb >> 6) & 0x03FF_03FF_03FF)) | ((a + (a >> 4)) << 48)


def _pvrtc_image(w, h, data, two):
    kw = 8 if two else 4
    nx, ny = (w + kw - 1) // kw, (h + 3) // 4
    if nx & (nx - 1) or ny & (ny - 1):
        raise ValueError(f"PVRTC: block grid {nx}x{ny} is not a power of two on each side")
    mn = min(nx, ny)
    order = [[_morton(bx, by, mn) for bx in range(nx)] for by in range(ny)]
    cols = []
    wts = []
    for i in range(nx * ny):
        blk = data[i * 8:i * 8 + 8]
        cols.append(_pvr_colors(blk))
        wts.append(_pvr_weights(blk, two))
    WX = _PVR_W8 if two else _PVR_W4
    W, H = nx * kw, ny * 4
    out = bytearray(W * H * 8)
    for by in range(ny):
        ys = ((by - 1) % ny, by, (by + 1) % ny)
        for bx in range(nx):
            xs = ((bx - 1) % nx, bx, (bx + 1) % nx)
            nb = [[cols[order[yy][xx]] for xx in xs] for yy in ys]
            # horizontal pass per neighbour row, then vertical
            hA = [[sum(WX[x][k] * nb[r][k][0] for k in range(3)) for x in range(kw)] for r in range(3)]
            hB = [[sum(WX[x][k] * nb[r][k][1] for k in range(3)) for x in range(kw)] for r in range(3)]
            selfw, pt = wts[order[by][bx]]
            if two and min(selfw) < 0:
                selfw = list(selfw)
                nbw = [[wts[order[yy][xx]][0] for xx in xs] for yy in ys]
                for y in range(4):
                    for x in range(8):
                        i = y * 8 + x
                        f = selfw[i]
                        if f >= 0:
                            continue
                        up = nbw[1][1][i - 8] if y else nbw[0][1][i + 24]
                        dn = nbw[1][1][i + 8] if y < 3 else nbw[2][1][i - 24]
                        lf = nbw[1][1][i - 1] if x else nbw[1][0][i + 7]
                        rt = nbw[1][1][i + 1] if x < 7 else nbw[1][2][i - 7]
                        selfw[i] = (up + dn + 1) // 2 if f == -1 else (lf + rt + 1) // 2 if f == -2 else (up + dn + lf + rt + 2) // 4
            for y in range(4):
                wy = _PVR_W4[y]
                o = ((by * 4 + y) * W + bx * kw) * 8
                row = []
                for x in range(kw):
                    A = _pvr_conv(wy[0] * hA[0][x] + wy[1] * hA[1][x] + wy[2] * hA[2][x], two)
                    B = _pvr_conv(wy[0] * hB[0][x] + wy[1] * hB[1][x] + wy[2] * hB[2][x], two)
                    i = y * kw + x
                    m = selfw[i]
                    px_ = ((A * (8 - m) + B * m) >> 3) & 0x00FF_00FF_00FF_00FF
                    if pt >> i & 1:
                        px_ &= 0xFFFF_FFFF_FFFF
                    row.append(px_)
                out[o:o + kw * 8] = b"".join(v.to_bytes(8, "little") for v in row)
    img = bytes(out[0::2])
    if W == w and H == h:
        return img
    return b"".join(img[y * W * 4:y * W * 4 + w * 4] for y in range(h))


_DEC = {"bc7": _bc7, "bc1": _bc1, "bc2": _bc2, "bc3": _bc3, "bc4": _bc4, "bc5": _bc5, "etc1": _etc1, "etc2": _etc2, "etc2a1": _etc2a1,
        "etc2a8": _etc2a8, "eacr": _eacr, "eacrs": _eacrs, "eacrg": _eacrg, "eacrgs": _eacrgs, "bc6h": _bc6h,
        "bc6hs": lambda blk: _bc6h(blk, True), "atc": _atc, "atcae": _atca_explicit, "atcai": _atca_interp}
for _n in (4, 5, 6, 8, 10, 12):
    _DEC[f"astc{_n}"] = (lambda n: lambda blk: _astc(blk, n, n))(_n)


def decode_block(fmt, blk):
    """16 (bw*bh for ASTC) (r, g, b, a) tuples, row-major."""
    return _DEC[FORMATS[fmt][1]](bytes(blk))


def decode(fmt, w, h, data):
    """RGBA8 for the top mip (``data`` may hold more: mips are ignored). None for unknown formats; ValueError when
    ``data`` is shorter than ``data_size``."""
    if fmt not in FORMATS:
        return None
    bs, name = FORMATS[fmt]
    kw, kh = block_dims(fmt)
    bw, bh = (w + kw - 1) // kw, (h + kh - 1) // kh
    if len(data) < bw * bh * bs:
        raise ValueError(f"{fmt}: {len(data)} bytes < {bw * bh * bs} needed for {w}x{h}")
    if name in WHOLE_IMAGE:
        return _pvrtc_image(w, h, bytes(data[:bw * bh * bs]), name == "pvrtc2")
    dec = _DEC[name]
    W = bw * kw
    rb = kw * 4                      # bytes per block row
    out = bytearray(W * bh * kh * 4)
    cache = {}
    row = W * 4
    p = 0
    for by in range(bh):
        for bx in range(bw):
            blk = data[p:p + bs]
            p += bs
            px = cache.get(blk)
            if px is None:
                px = bytes(v for c in dec(blk) for v in c)
                if len(cache) < 65536:
                    cache[blk] = px
            base = by * kh * row + bx * rb
            for y in range(kh):
                o = base + y * row
                out[o:o + rb] = px[y * rb:y * rb + rb]
    if W == w and bh * kh == h:
        return bytes(out)
    return b"".join(bytes(out[y * row:y * row + w * 4]) for y in range(h))
