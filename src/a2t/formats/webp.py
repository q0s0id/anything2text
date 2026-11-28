"""WebP: RIFF WEBP chunk structure, VP8X / ICCP / EXIF / XMP / ANIM / ANMF / ALPH, pure-Python VP8 (lossy, a2t.vp8)
and VP8L (lossless: transforms, colour cache, meta Huffman codes) decoders plus ALPH alpha planes (raw / VP8L,
unfiltered) -> pixel stats, ASCII preview, PNG child; animations also composited onto the canvas (blend / dispose, as
libwebp's WebPAnimDecoder) -> one canvas PNG per frame; pixel-exact with libwebp's default RGBA output."""
from __future__ import annotations

import struct

from ..core import Blob, Report
from ..imaging import encode_png_rgba, stats_and_preview
from ..registry import register
from .. import budget
from .containers import convert_child, parse_tiff_ifds

VP8X_FLAGS = {0x20: "icc", 0x10: "alpha", 0x08: "exif", 0x04: "xmp", 0x02: "animation"}
MAX_VP8L_DECODE_PIXELS = 4_000_000  # pure Python: keep wall time sane
MAX_ANIM_FRAMES = 400
MAX_ANIM_PIXELS = 12_000_000  # summed frame-rectangle pixels decoded per animation


class VP8LError(ValueError):
    pass


class _Bits:
    def __init__(self, data: bytes, pos: int = 0):
        self.d = data + b"\0\0\0\0\0\0"
        self.n = len(data) * 8
        self.p = pos * 8

    def read(self, n: int) -> int:
        if n == 0:
            return 0
        if self.p + n > self.n:
            raise VP8LError("bitstream truncated")
        b = self.p >> 3
        v = (int.from_bytes(self.d[b:b + 4], "little") >> (self.p & 7)) & ((1 << n) - 1)
        self.p += n
        return v

    def peek(self, n: int) -> int:
        b = self.p >> 3
        return (int.from_bytes(self.d[b:b + 4], "little") >> (self.p & 7)) & ((1 << n) - 1)


class _Huff:
    __slots__ = ("table", "bits", "single")

    def __init__(self, lengths: list[int]):
        syms = [(l, s) for s, l in enumerate(lengths) if l]
        self.single = None
        if not syms:
            raise VP8LError("empty Huffman code")
        if len(syms) == 1:
            self.single = syms[0][1]
            self.bits = 0
            self.table = None
            return
        maxl = max(l for l, _ in syms)
        if maxl > 15:
            raise VP8LError("Huffman code length > 15")
        syms.sort()
        table = [None] * (1 << maxl)
        code, prev_l, kraft = 0, syms[0][0], 0
        for l, s in syms:
            code <<= (l - prev_l)
            prev_l = l
            kraft += 1 << (maxl - l)
            r = int(format(code, f"0{l}b")[::-1], 2)
            for k in range(1 << (maxl - l)):
                table[r | (k << l)] = (s, l)
            code += 1
        if kraft != 1 << maxl:
            raise VP8LError("Huffman code is not complete")
        self.table, self.bits = table, maxl

    def read(self, br: _Bits) -> int:
        if self.single is not None:
            return self.single
        e = self.table[br.peek(self.bits)]
        if br.p + e[1] > br.n:
            raise VP8LError("bitstream truncated")
        br.p += e[1]
        return e[0]


CL_ORDER = (17, 18, 0, 1, 2, 3, 4, 5, 16, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15)
DIST_MAP = ((0, 1), (1, 0), (1, 1), (-1, 1), (0, 2), (2, 0), (1, 2), (-1, 2), (2, 1), (-2, 1), (2, 2), (-2, 2), (0, 3),
            (3, 0), (1, 3), (-1, 3), (3, 1), (-3, 1), (2, 3), (-2, 3), (3, 2), (-3, 2), (0, 4), (4, 0), (1, 4), (-1, 4),
            (4, 1), (-4, 1), (3, 3), (-3, 3), (2, 4), (-2, 4), (4, 2), (-4, 2), (0, 5), (3, 4), (-3, 4), (4, 3), (-4, 3),
            (5, 0), (1, 5), (-1, 5), (5, 1), (-5, 1), (2, 5), (-2, 5), (5, 2), (-5, 2), (4, 4), (-4, 4), (3, 5), (-3, 5),
            (5, 3), (-5, 3), (0, 6), (6, 0), (1, 6), (-1, 6), (6, 1), (-6, 1), (2, 6), (-2, 6), (6, 2), (-6, 2), (4, 5),
            (-4, 5), (5, 4), (-5, 4), (3, 6), (-3, 6), (6, 3), (-6, 3), (0, 7), (7, 0), (1, 7), (-1, 7), (5, 5), (-5, 5),
            (7, 1), (-7, 1), (4, 6), (-4, 6), (6, 4), (-6, 4), (2, 7), (-2, 7), (7, 2), (-7, 2), (3, 7), (-3, 7), (7, 3),
            (-7, 3), (5, 6), (-5, 6), (6, 5), (-6, 5), (8, 0), (4, 7), (-4, 7), (7, 4), (-7, 4), (8, 1), (8, 2), (6, 6),
            (-6, 6), (8, 3), (5, 7), (-5, 7), (7, 5), (-7, 5), (8, 4), (6, 7), (-6, 7), (7, 6), (-7, 6), (8, 5), (7, 7),
            (-7, 7), (8, 6), (8, 7))
assert len(DIST_MAP) == 120


def _read_code(br: _Bits, alphabet: int) -> _Huff:
    lengths = [0] * alphabet
    if br.read(1):
        n = br.read(1) + 1
        s0 = br.read(8 if br.read(1) else 1)
        if s0 >= alphabet:
            raise VP8LError("simple code symbol out of range")
        lengths[s0] = 1
        if n == 2:
            s1 = br.read(8)
            if s1 >= alphabet:
                raise VP8LError("simple code symbol out of range")
            lengths[s1] = 1
        return _Huff(lengths)
    ncl = br.read(4) + 4
    cl = [0] * 19
    for i in range(ncl):
        cl[CL_ORDER[i]] = br.read(3)
    clh = _Huff(cl)
    if br.read(1):
        nb = 2 + 2 * br.read(3)
        max_sym = 2 + br.read(nb)
        if max_sym > alphabet:
            raise VP8LError("max_symbol > alphabet size")
    else:
        max_sym = alphabet
    sym, prev = 0, 8
    while sym < alphabet:
        if max_sym == 0:
            break
        max_sym -= 1
        c = clh.read(br)
        if c < 16:
            lengths[sym] = c
            sym += 1
            if c:
                prev = c
        else:
            rep, val = ((3 + br.read(2), prev) if c == 16 else (3 + br.read(3), 0) if c == 17 else (11 + br.read(7), 0))
            if sym + rep > alphabet:
                raise VP8LError("code length repeat overruns alphabet")
            for _ in range(rep):
                lengths[sym] = val
                sym += 1
    return _Huff(lengths)


def _prefix(br: _Bits, s: int) -> int:
    if s < 4:
        return s + 1
    extra = (s - 2) >> 1
    return ((2 + (s & 1)) << extra) + br.read(extra) + 1


def _div(a: int, bits: int) -> int:
    return (a + (1 << bits) - 1) >> bits


def _decode_image(br: _Bits, w: int, h: int, top: bool, info: dict | None = None) -> list[int]:
    cc_bits = 0
    if br.read(1):
        cc_bits = br.read(4)
        if not 1 <= cc_bits <= 11:
            raise VP8LError(f"invalid colour cache bits {cc_bits}")
    meta, mbits, mw, ngroups = None, 0, 0, 1
    if top and br.read(1):
        mbits = br.read(3) + 2
        mw = _div(w, mbits)
        meta = [(p >> 8) & 0xFFFF for p in _decode_image(br, mw, _div(h, mbits), False)]
        ngroups = max(meta) + 1
    if info is not None:
        info.update({"color_cache_bits": cc_bits, "meta_prefix_bits": mbits or None, "huffman_groups": ngroups})
    cc_size = (1 << cc_bits) if cc_bits else 0
    groups = []
    for _ in range(ngroups):
        groups.append([_read_code(br, a) for a in (256 + 24 + cc_size, 256, 256, 256, 40)])
    cache = [0] * cc_size
    cshift = 32 - cc_bits
    n = w * h
    px = [0] * n
    pos = 0
    g = groups[0]
    while pos < n:
        if meta is not None:
            y, x = divmod(pos, w)
            g = groups[meta[(y >> mbits) * mw + (x >> mbits)]]
        s = g[0].read(br)
        if s < 256:
            r = g[1].read(br)
            b = g[2].read(br)
            a = g[3].read(br)
            v = (a << 24) | (r << 16) | (s << 8) | b
            px[pos] = v
            pos += 1
            if cc_size:
                cache[((0x1E35A7BD * v) & 0xFFFFFFFF) >> cshift] = v
        elif s < 280:
            length = _prefix(br, s - 256)
            dc = _prefix(br, g[4].read(br))
            if dc > 120:
                dist = dc - 120
            else:
                dx, dy = DIST_MAP[dc - 1]
                dist = max(1, dx + dy * w)
            if dist > pos or pos + length > n:
                raise VP8LError(f"backward reference out of range at pixel {pos}")
            for _ in range(length):
                v = px[pos - dist]
                px[pos] = v
                pos += 1
                if cc_size:
                    cache[((0x1E35A7BD * v) & 0xFFFFFFFF) >> cshift] = v
        else:
            i = s - 280
            if i >= cc_size:
                raise VP8LError("colour cache index out of range")
            v = cache[i]
            px[pos] = v
            pos += 1
            cache[((0x1E35A7BD * v) & 0xFFFFFFFF) >> cshift] = v
    return px


def _add(a: int, b: int) -> int:
    return ((((a & 0xFF00FF00) + (b & 0xFF00FF00)) & 0xFF00FF00) | (((a & 0x00FF00FF) + (b & 0x00FF00FF)) & 0x00FF00FF))


def _avg(a: int, b: int) -> int:
    return (((a ^ b) & 0xFEFEFEFE) >> 1) + (a & b)


def _ch(v):
    return (v >> 24, (v >> 16) & 255, (v >> 8) & 255, v & 255)


def _pack(c):
    return (c[0] << 24) | (c[1] << 16) | (c[2] << 8) | c[3]


def _clamp(v):
    return 0 if v < 0 else 255 if v > 255 else v


def _predict(mode, L, T, TR, TL):
    if mode == 0:
        return 0xFF000000
    if mode == 1:
        return L
    if mode == 2:
        return T
    if mode == 3:
        return TR
    if mode == 4:
        return TL
    if mode == 5:
        return _avg(_avg(L, TR), T)
    if mode == 6:
        return _avg(L, TL)
    if mode == 7:
        return _avg(L, T)
    if mode == 8:
        return _avg(TL, T)
    if mode == 9:
        return _avg(T, TR)
    if mode == 10:
        return _avg(_avg(L, TL), _avg(T, TR))
    l, t, tl = _ch(L), _ch(T), _ch(TL)
    if mode == 11:
        pl = sum(abs(t[i] - tl[i]) for i in range(4))
        pt = sum(abs(l[i] - tl[i]) for i in range(4))
        return L if pl < pt else T
    if mode == 12:
        return _pack([_clamp(l[i] + t[i] - tl[i]) for i in range(4)])
    if mode == 13:
        a = _ch(_avg(L, T))
        return _pack([_clamp(a[i] + int((a[i] - tl[i]) / 2)) for i in range(4)])
    return 0xFF000000  # modes 14/15: behave like libwebp (black)


def _s8(v):
    return v - 256 if v > 127 else v


def decode_vp8l(data: bytes) -> tuple[int, int, bool, list[int], dict]:
    """Decode a VP8L bitstream (chunk payload). Returns (w, h, alpha_hint, argb pixels, info)."""
    if len(data) < 5 or data[0] != 0x2F:
        raise VP8LError("missing VP8L signature 0x2f")
    br = _Bits(data, 1)
    w, h, alpha, ver = br.read(14) + 1, br.read(14) + 1, br.read(1), br.read(3)
    if ver != 0:
        raise VP8LError(f"VP8L version {ver} != 0")
    px, info = _vp8l_stream(br, w, h)
    info["version"] = ver
    return w, h, bool(alpha), px, info


def _vp8l_stream(br: _Bits, w: int, h: int) -> tuple[list[int], dict]:
    """Transforms + entropy-coded image of a VP8L stream after its header (also the ALPH lossless payload)."""
    if w * h > MAX_VP8L_DECODE_PIXELS:
        raise VP8LError(f"{w}x{h} exceeds the pure-Python decode budget ({MAX_VP8L_DECODE_PIXELS} pixels)")
    xs = w
    transforms, seen = [], set()
    while br.read(1):
        t = br.read(2)
        if t in seen:
            raise VP8LError(f"transform {t} used twice")
        seen.add(t)
        if t in (0, 1):
            bits = br.read(3) + 2
            sub = _decode_image(br, _div(xs, bits), _div(h, bits), False)
            transforms.append((t, xs, bits, sub))
        elif t == 2:
            transforms.append((t, xs, 0, None))
        else:
            ncol = br.read(8) + 1
            pal = _decode_image(br, ncol, 1, False)
            for i in range(1, ncol):
                pal[i] = _add(pal[i], pal[i - 1])
            wb = 0 if ncol > 16 else 1 if ncol > 4 else 2 if ncol > 2 else 3
            transforms.append((t, xs, wb, pal))
            xs = _div(xs, wb)
    info: dict = {}
    px = _decode_image(br, xs, h, True, info)
    names = {0: "predictor", 1: "color", 2: "subtract_green", 3: "color_indexing"}
    info["transforms"] = [{"type": names[t[0]], **({"size_bits": t[2]} if t[0] in (0, 1) else {}),
                           **({"palette_size": len(t[3]), "pack_bits": t[2]} if t[0] == 3 else {})} for t in transforms]
    for t, tw, bits, sub in reversed(transforms):
        if t == 2:
            px = [(v & 0xFF00FF00) | ((((v >> 16) & 255) + ((v >> 8) & 255)) & 255) << 16 | (((v & 255) + ((v >> 8) & 255)) & 255)
                  for v in px]
        elif t == 1:
            bw = _div(tw, bits)
            out = px[:]
            for y in range(h):
                for x in range(tw):
                    e = sub[(y >> bits) * bw + (x >> bits)]
                    g2r, g2b, r2b = _s8(e & 255), _s8((e >> 8) & 255), _s8((e >> 16) & 255)
                    v = px[y * tw + x]
                    g = _s8((v >> 8) & 255)
                    r = (((v >> 16) & 255) + ((g2r * g) >> 5)) & 255
                    b = ((v & 255) + ((g2b * g) >> 5)) & 255
                    b = (b + ((r2b * _s8(r)) >> 5)) & 255
                    out[y * tw + x] = (v & 0xFF00FF00) | (r << 16) | b
            px = out
        elif t == 0:
            bw = _div(tw, bits)
            for y in range(h):
                for x in range(tw):
                    i = y * tw + x
                    if y == 0:
                        p = 0xFF000000 if x == 0 else px[i - 1]
                    elif x == 0:
                        p = px[i - tw]
                    else:
                        mode = (sub[(y >> bits) * bw + (x >> bits)] >> 8) & 15
                        p = _predict(mode, px[i - 1], px[i - tw], px[i - tw + 1], px[i - tw - 1])
                    px[i] = _add(px[i], p)
        else:
            pal, wb = sub, bits
            full = transforms[transforms.index((t, tw, bits, sub))][1]
            np_ = len(pal)
            if wb == 0:
                px = [pal[(v >> 8) & 255] if ((v >> 8) & 255) < np_ else 0 for v in px]
            else:
                per, bpp = 1 << wb, 8 >> wb
                mask = (1 << bpp) - 1
                cw = _div(full, wb)
                out = []
                for y in range(h):
                    row = px[y * cw:(y + 1) * cw]
                    for x in range(full):
                        idx = ((row[x >> wb] >> 8) >> ((x & (per - 1)) * bpp)) & mask
                        out.append(pal[idx] if idx < np_ else 0)
                px = out
    return px, info



ALPH_FILTERS = ("none", "horizontal", "vertical", "gradient")


def decode_alpha(body: bytes, w: int, h: int) -> tuple[bytes, dict]:
    """ALPH chunk -> w*h alpha bytes (raw or headerless VP8L green channel, then libwebp's unfiltering)."""
    if not body:
        raise VP8LError("empty ALPH chunk")
    comp, filt = body[0] & 3, (body[0] >> 2) & 3
    info: dict = {}
    if comp == 0:
        a = bytearray(body[1:1 + w * h])
        if len(a) < w * h:
            raise VP8LError(f"raw alpha plane has {len(a)} of {w * h} bytes")
    elif comp == 1:
        px, info = _vp8l_stream(_Bits(body, 1), w, h)
        a = bytearray((v >> 8) & 255 for v in px)
    else:
        raise VP8LError(f"reserved alpha compression {comp}")
    if filt:
        prev = None
        for y in range(h):
            o = y * w
            if prev is None or filt == 1:
                pred = 0 if prev is None else a[prev]
                for i in range(o, o + w):
                    pred = a[i] = (a[i] + pred) & 255
            elif filt == 2:
                for i in range(w):
                    a[o + i] = (a[o + i] + a[prev + i]) & 255
            else:
                left = top_left = a[prev]
                for i in range(w):
                    top = a[prev + i]
                    g = left + top - top_left
                    left = a[o + i] = (a[o + i] + (g if 0 <= g <= 255 else 0 if g < 0 else 255)) & 255
                    top_left = top
            prev = o
    return bytes(a), info


def argb_to_rgba(px: list[int]) -> bytes:
    out = bytearray(len(px) * 4)
    for i, v in enumerate(px):
        out[i * 4:i * 4 + 4] = ((v >> 16) & 255, (v >> 8) & 255, v & 255, v >> 24)
    return bytes(out)


def vp8_header(b: bytes) -> dict:
    if len(b) < 10:
        return {"error": "VP8 chunk shorter than a frame header"}
    bits = b[0] | (b[1] << 8) | (b[2] << 16)
    d = {"keyframe": not (bits & 1), "version": (bits >> 1) & 7, "show_frame": bool((bits >> 4) & 1),
         "first_partition_size": (bits >> 5) & 0x7FFFF}
    if d["keyframe"]:
        d["start_code_ok"] = b[3:6] == b"\x9d\x01\x2a"
        w, h = struct.unpack_from("<HH", b, 6)
        d.update({"width": w & 0x3FFF, "horizontal_scale": w >> 14, "height": h & 0x3FFF, "vertical_scale": h >> 14})
    d["pixels_decoded"] = False
    return d


def vp8l_header(b: bytes) -> dict:
    if len(b) < 5 or b[0] != 0x2F:
        return {"error": "missing VP8L signature 0x2f"}
    v = int.from_bytes(b[1:5], "little")
    return {"width": (v & 0x3FFF) + 1, "height": ((v >> 14) & 0x3FFF) + 1, "alpha_is_used": bool((v >> 28) & 1),
            "version": v >> 29}


def alph_header(b: bytes) -> dict:
    if not b:
        return {"error": "empty ALPH chunk"}
    h = b[0]
    return {"compression": {0: "none", 1: "lossless (VP8L)"}.get(h & 3, f"reserved {h & 3}"),
            "filtering": ("none", "horizontal", "vertical", "gradient")[(h >> 2) & 3],
            "preprocessing": {0: "none", 1: "level reduction"}.get((h >> 4) & 3, f"reserved {(h >> 4) & 3}"),
            "reserved_bits": h >> 6, "data_size": len(b) - 1}


def _u24(b, o):
    return b[o] | (b[o + 1] << 8) | (b[o + 2] << 16)


@register
class WebPConverter:
    id = "webp"
    name = "WebP image"
    extensions = (".webp",)
    description = ("RIFF WEBP: VP8X flags/canvas, ICCP, EXIF (TIFF IFDs), XMP text, ANIM/ANMF animation timeline, "
                   "pure-Python VP8 lossy + VP8L lossless + ALPH alpha decode -> stats, ASCII preview, PNG child; "
                   "animation frames composited (blend / dispose) into canvas PNGs.")

    def sniff(self, head, path):
        return 0.95 if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else 0.0

    def _chunks(self, data, start, end, rep, where):
        out, p = [], start
        while p + 8 <= end:
            cid = data[p:p + 4].decode("latin-1")
            ln = struct.unpack_from("<I", data, p + 4)[0]
            if p + 8 + ln > end:
                rep.warn(f"{where}: chunk {cid!r} at {p} declares {ln} bytes, only {end - p - 8} left")
                ln = max(0, end - p - 8)
            out.append((cid, p, data[p + 8:p + 8 + ln]))
            p += 8 + ln + (ln & 1)
        if p < end and data[p:end].strip(b"\0"):
            rep.unparsed.append(Blob(data[p:end], p, f"{where}: trailing bytes"))
        return out

    def _bitstream(self, cid, off, body, rep, path, opts, label, decode=True, alph=None):
        c = {"id": cid, "offset": off, "length": len(body)}
        if cid == "VP8 ":
            c["vp8"] = vp8_header(body)
            if decode and "error" not in c["vp8"]:
                from ..vp8 import VP8Error, decode_vp8
                try:
                    w, h, rgb, info = decode_vp8(body)
                    alpha = None
                    if alph is not None:
                        try:
                            alpha, ainfo = decode_alpha(alph, w, h)
                            c["alpha_decoded"] = True
                            if ainfo.get("transforms") is not None:
                                c["alpha_vp8l"] = ainfo
                        except Exception as e:  # keep the colour planes
                            c["alpha_decoded"] = False
                            rep.warn(f"{label}: ALPH decode failed ({type(e).__name__}: {e}); image left opaque")
                    rgba = bytearray(4 * w * h)
                    rgba[0::4], rgba[1::4], rgba[2::4] = rgb[0::3], rgb[1::3], rgb[2::3]
                    rgba[3::4] = alpha if alpha is not None else b"\xff" * (w * h)
                    rgba = bytes(rgba)
                    c["vp8"].update(info)
                    c["vp8"]["pixels_decoded"] = True
                    c["vp8"].pop("pixels_note", None)
                    if info.get("truncated"):
                        rep.warn(f"{label}: VP8 partition data ran out (truncated stream; libwebp refuses it)")
                    c["image"] = stats_and_preview(w, h, rgba)
                    c["image"]["png_child"] = len(rep.children)
                    rep.children.append(convert_child(encode_png_rgba(w, h, rgba), f"{path}!/{label}.png", opts))
                    c["_rgba"] = (w, h, rgba)
                except VP8Error as e:
                    c["vp8"]["pixels_note"] = f"VP8 decode failed: {e}"
                    rep.warn(f"{label}: VP8 decode failed: {e}")
                except Exception as e:  # malformed input must not kill the report
                    c["vp8"]["pixels_note"] = f"VP8 decode failed ({type(e).__name__}: {e})"
                    rep.warn(f"{label}: VP8 decode failed ({type(e).__name__}: {e})")
        elif cid == "VP8L":
            c["vp8l"] = vp8l_header(body)
            if decode:
                try:
                    w, h, _, px, info = decode_vp8l(body)
                    rgba = argb_to_rgba(px)
                    c["vp8l"].update(info)
                    c["vp8l"]["pixels_decoded"] = True
                    c["image"] = stats_and_preview(w, h, rgba)
                    c["image"]["png_child"] = len(rep.children)
                    rep.children.append(convert_child(encode_png_rgba(w, h, rgba), f"{path}!/{label}.png", opts))
                    c["_rgba"] = (w, h, rgba)
                except VP8LError as e:
                    c["vp8l"]["pixels_decoded"] = False
                    rep.warn(f"{label}: VP8L decode failed: {e}")
                except Exception as e:  # malformed input must not kill the report
                    c["vp8l"]["pixels_decoded"] = False
                    rep.warn(f"{label}: VP8L decode failed ({type(e).__name__}: {e})")
        elif cid == "ALPH":
            c["alph"] = alph_header(body)
        c["data"] = Blob(body, off + 8, f"{cid.strip()} bitstream")
        return c

    @staticmethod
    def _composite(frames, cw, ch, rep, path, opts):
        """Render the animation like libwebp's WebPAnimDecoder (transparent canvas, ANMF blend / dispose, key-frame
        shortcut, non-premultiplied alpha blending) -> one PNG child per displayed canvas."""
        if cw * ch > MAX_VP8L_DECODE_PIXELS or cw * ch * len(frames) > 64 * MAX_VP8L_DECODE_PIXELS // 16:
            rep.warn(f"animation canvas {cw}x{ch} x {len(frames)} frames over the compositing budget; frames left uncomposited")
            return
        stride = 4 * cw
        cur, disposed = bytearray(stride * ch), bytearray(stride * ch)
        prev, prev_key = None, False
        dirty = None
        for f in frames:
            px = f.get("_px")
            if f.get("not_decoded"):
                return  # decode budget: already warned
            if not px or (px[0], px[1]) != (f["width"], f["height"]) or f["x"] + f["width"] > cw or f["y"] + f["height"] > ch:
                rep.warn(f"frame {f['index']}: not decoded or outside the canvas; compositing stopped there")
                return
            fw, fh, rgba, has_a = px
            x0, y0 = f["x"], f["y"]
            blend = f["blend"] == "alpha_blend"
            full = (fw, fh) == (cw, ch)
            if prev is None:
                key = True
            elif (not has_a or not blend) and full:
                key = True
            else:
                key = prev["dispose"] == "background" and ((prev["width"], prev["height"]) == (cw, ch) or prev_key)
            if key:
                if not full and dirty and dirty[2] > 0 and dirty[3] > 0:
                    dx, dy, dw, dh = dirty
                    for yy in range(dy, dy + dh):
                        cur[yy * stride + 4 * dx:yy * stride + 4 * (dx + dw)] = bytes(4 * dw)
                dirty = [x0, y0, fw, fh]
            else:
                if prev["dispose"] == "background":
                    for yy in range(prev["y"], prev["y"] + prev["height"]):
                        cur[yy * stride + 4 * prev["x"]:yy * stride + 4 * (prev["x"] + prev["width"])] = bytes(4 * prev["width"])
                if blend:
                    for yy in range(y0, y0 + fh):
                        o = yy * stride + 4 * x0
                        disposed[o:o + 4 * fw] = cur[o:o + 4 * fw]
                mx, my = max(dirty[0] + dirty[2], x0 + fw), max(dirty[1] + dirty[3], y0 + fh)
                dirty[0], dirty[1] = min(dirty[0], x0), min(dirty[1], y0)
                dirty[2], dirty[3] = mx - dirty[0], my - dirty[1]
            for yy in range(fh):
                o = (y0 + yy) * stride + 4 * x0
                cur[o:o + 4 * fw] = rgba[4 * fw * yy:4 * fw * (yy + 1)]
            if blend and not key:
                pmx, pmy = prev["x"] + prev["width"], prev["y"] + prev["height"]
                for yy in range(y0, y0 + fh):
                    if prev["dispose"] == "none" or yy < prev["y"] or yy >= pmy or x0 >= pmx or x0 + fw <= prev["x"]:
                        spans = [(x0, x0 + fw)]
                    else:
                        spans = ([(x0, prev["x"])] if x0 < prev["x"] else []) + ([(pmx, x0 + fw)] if x0 + fw > pmx else [])
                    for a, b in spans:
                        for o in range(yy * stride + 4 * a, yy * stride + 4 * b, 4):
                            sa = cur[o + 3]
                            if sa == 255:
                                continue
                            if sa == 0:
                                cur[o:o + 4] = disposed[o:o + 4]
                                continue
                            da = (disposed[o + 3] * (256 - sa)) >> 8
                            ba = sa + da
                            scale = (1 << 24) // ba
                            cur[o] = ((cur[o] * sa + disposed[o] * da) * scale >> 24) & 255
                            cur[o + 1] = ((cur[o + 1] * sa + disposed[o + 1] * da) * scale >> 24) & 255
                            cur[o + 2] = ((cur[o + 2] * sa + disposed[o + 2] * da) * scale >> 24) & 255
                            cur[o + 3] = ba & 255
            canvas = bytes(cur)
            f["canvas_png_child"] = len(rep.children)
            rep.children.append(convert_child(encode_png_rgba(cw, ch, canvas), f"{path}!/frame{f['index']}_canvas.png", opts))
            prev, prev_key = f, key

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            rep.errors.append({"converter": self.id, "error": "not a RIFF WEBP file"})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        size = struct.unpack_from("<I", data, 4)[0]
        end = min(len(data), 8 + size)
        if 8 + size != len(data):
            rep.warn(f"RIFF size says {8 + size} bytes, file has {len(data)}")
            if 8 + size < len(data) and data[8 + size:].strip(b"\0"):
                rep.unparsed.append(Blob(data[8 + size:], 8 + size, "bytes after the RIFF chunk"))
        chunks, vp8x, anim, frames, exif, xmp, icc, image = [], None, None, [], None, None, None, None
        frame_px = 0  # frame pixels decoded so far (animation budget)
        kind, pend = None, None
        for cid, off, body in self._chunks(data, 12, end, rep, "RIFF WEBP"):
            alph, pend = pend, (body if cid == "ALPH" else None)  # ALPH precedes its VP8 chunk
            if cid == "VP8X":
                c = {"id": cid, "offset": off, "length": len(body)}
                if len(body) >= 10:
                    vp8x = {"flags": body[0], "flag_names": [n for b, n in VP8X_FLAGS.items() if body[0] & b],
                            "reserved_bits": (body[0] & 0xC1, body[1:4].hex()),
                            "canvas_width": 1 + _u24(body, 4), "canvas_height": 1 + _u24(body, 7)}
                    c["vp8x"] = vp8x
                else:
                    rep.warn("VP8X chunk shorter than 10 bytes")
                chunks.append(c)
            elif cid == "ICCP":
                icc = {"offset": off + 8, "size": len(body)}
                if len(body) >= 128:
                    icc.update({"declared_size": struct.unpack_from(">I", body)[0], "cmm": body[4:8].decode("latin-1"),
                                "version": f"{body[8]}.{body[9] >> 4}", "device_class": body[12:16].decode("latin-1"),
                                "color_space": body[16:20].decode("latin-1"), "pcs": body[20:24].decode("latin-1")})
                    try:
                        tags = {}
                        n = struct.unpack_from(">I", body, 128)[0]
                        for i in range(min(n, 200)):
                            sig, to, tl = struct.unpack_from(">4sII", body, 132 + 12 * i)
                            tags[sig.decode("latin-1")] = tl
                            if sig == b"desc" and body[to:to + 4] == b"desc":
                                icc["description"] = body[to + 12:to + 12 + struct.unpack_from(">I", body, to + 8)[0]].split(b"\0")[0].decode("latin-1")
                            elif sig == b"desc" and body[to:to + 4] == b"mluc":
                                nrec, = struct.unpack_from(">I", body, to + 8)
                                if nrec:
                                    sl, so = struct.unpack_from(">II", body, to + 20)
                                    icc["description"] = body[to + so:to + so + sl].decode("utf-16-be", "replace")
                        icc["tags"] = tags
                    except struct.error:
                        rep.warn("ICC profile tag table truncated")
                chunks.append({"id": cid, "offset": off, "length": len(body), "data": Blob(body, off + 8, "ICC profile")})
            elif cid == "EXIF":
                t = body[6:] if body[:6] == b"Exif\0\0" else body
                try:
                    exif = parse_tiff_ifds(t)
                except Exception as e:
                    exif = {}
                    rep.warn(f"EXIF chunk could not be parsed: {e}")
                chunks.append({"id": cid, "offset": off, "length": len(body), "exif_tags": len(exif),
                               "data": Blob(body, off + 8, "Exif (TIFF) block")})
            elif cid == "XMP ":
                xmp = body.decode("utf-8", "replace")
                chunks.append({"id": cid, "offset": off, "length": len(body)})
            elif cid == "ANIM":
                if len(body) >= 6:
                    b, g, r, a = body[:4]
                    lc = struct.unpack_from("<H", body, 4)[0]
                    anim = {"background_rgba": f"#{r:02X}{g:02X}{b:02X}{a:02X}", "loop_count": lc or "infinite"}
                chunks.append({"id": cid, "offset": off, "length": len(body), "anim": anim})
            elif cid == "ANMF":
                if len(body) < 16:
                    rep.warn(f"ANMF at {off} shorter than 16 bytes")
                    chunks.append({"id": cid, "offset": off, "length": len(body), "data": Blob(body, off + 8)})
                    continue
                fl = body[15]
                f = {"index": len(frames), "offset": off, "x": 2 * _u24(body, 0), "y": 2 * _u24(body, 3),
                     "width": 1 + _u24(body, 6), "height": 1 + _u24(body, 9), "duration_ms": _u24(body, 12),
                     "blend": "no_blend" if fl & 2 else "alpha_blend", "dispose": "background" if fl & 1 else "none",
                     "reserved_bits": fl >> 2}
                subs, alph = [], None
                dec = len(frames) < MAX_ANIM_FRAMES and frame_px + f["width"] * f["height"] <= MAX_ANIM_PIXELS
                if dec:
                    frame_px += f["width"] * f["height"]
                elif not any(fr.get("not_decoded") for fr in frames):
                    rep.warn(f"animation decode budget ({MAX_ANIM_FRAMES} frames / {MAX_ANIM_PIXELS // 1_000_000} MP of "
                             f"frame pixels) reached at frame {len(frames)}: later frames are listed, their bitstreams kept")
                if not dec:
                    f["not_decoded"] = True
                for sid, soff, sb in self._chunks(data, off + 24, off + 8 + len(body), rep, f"ANMF {len(frames)}"):
                    subs.append(self._bitstream(sid, soff, sb, rep, path, opts, f"frame{len(frames)}",
                                                decode=dec, alph=alph))
                    alph = sb if sid == "ALPH" else None
                    if sid in ("VP8 ", "VP8L"):
                        f["codec"] = "lossy" if sid == "VP8 " else "lossless"
                        px = subs[-1].pop("_rgba", None)
                        if px and "_px" not in f:
                            has_a = (sid == "VP8 " and len(subs) > 1 and subs[-2]["id"] == "ALPH") or \
                                (sid == "VP8L" and subs[-1]["vp8l"].get("alpha_is_used"))
                            f["_px"] = (*px, bool(has_a))
                f["chunks"] = subs
                frames.append(f)
                chunks.append({"id": cid, "offset": off, "length": len(body), "frame": f["index"]})
            elif cid in ("VP8 ", "VP8L", "ALPH"):
                c = self._bitstream(cid, off, body, rep, path, opts, "image", decode=image is None, alph=alph)
                c.pop("_rgba", None)
                if cid != "ALPH":
                    kind = kind or ("lossy" if cid == "VP8 " else "lossless")
                    image = image or c
                chunks.append(c)
            else:
                chunks.append({"id": cid, "offset": off, "length": len(body), "data": Blob(body, off + 8, f"{cid} chunk (unknown)")})
        if vp8x:
            if "animation" in vp8x["flag_names"] and not frames:
                rep.warn("VP8X animation flag set but no ANMF frames")
            for flag, have in (("icc", icc), ("exif", exif is not None), ("xmp", xmp is not None)):
                if flag in vp8x["flag_names"] and not have:
                    rep.warn(f"VP8X {flag} flag set but chunk missing")
        if frames and not vp8x:
            rep.warn("ANMF frames without a VP8X header")
        if frames and vp8x:
            self._composite(frames, vp8x["canvas_width"], vp8x["canvas_height"], rep, path, opts)
        for f in frames:
            f.pop("_px", None)
        if not image and not frames:
            rep.warn("no VP8 / VP8L image data")
        variant = "animated" if frames else ("extended " if vp8x else "simple ") + (kind or "unknown")
        w = vp8x["canvas_width"] if vp8x else (image or {}).get("vp8", (image or {}).get("vp8l", {})).get("width")
        h = vp8x["canvas_height"] if vp8x else (image or {}).get("vp8", (image or {}).get("vp8l", {})).get("height")
        rep.summary = {"variant": variant, "size": f"{w}x{h}" if w else None,
                       "alpha": bool((vp8x and "alpha" in vp8x["flag_names"]) or any(c["id"] == "ALPH" for c in chunks)
                                     or (image or {}).get("vp8l", {}).get("alpha_is_used")),
                       "pixels_decoded": bool((image or {}).get("vp8l", (image or {}).get("vp8", {})).get("pixels_decoded"))}
        if frames:
            rep.summary.update({"frames": len(frames), "duration_ms": sum(f["duration_ms"] for f in frames),
                                "loop_count": (anim or {}).get("loop_count")})
        if exif:
            rep.summary["exif_tags"] = len(exif)
        if icc:
            rep.summary["icc"] = icc.get("description") or icc.get("color_space")
        if xmp is not None:
            rep.summary["xmp"] = True
        rep.data = {"vp8x": vp8x, "chunks": chunks, "image": (image or {}).get("image"), "anim": anim, "frames": frames,
                    "exif": exif, "icc": icc, "xmp": xmp}
        return rep
