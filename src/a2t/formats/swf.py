"""SWF (Shockwave Flash / Adobe Flash Player movie): FWS, CWS (zlib) and ZWS (LZMA).

Decodes the header and every tag. The tags that carry content are fully decoded:
shapes become fill/line styles plus SVG paths, static text is turned back into characters
through the font code tables, edit-text fields keep their HTML and variable names, bitmaps
are decoded (lossless pixels with colour stats and an ASCII preview; embedded JPEG/PNG/GIF
handed to their converters), sounds get format and duration, AVM1 action bytecode and AVM2
ABC blocks are disassembled, sprites are parsed recursively, and the display list is replayed
frame by frame into a timeline. Anything not semantically decoded is kept as a raw blob.
"""
from __future__ import annotations

import lzma
import struct
import zlib

from .. import budget
from ..core import Blob, Report
from ..imaging import stats_and_preview
from ..markdown import esc, table
from ..registry import register
from .swf_avm import Abc, avm1_disassemble
from .swf_avm1_decompile import decompile as avm1_decompile


def _dis(code: bytes, base: int, enc: str) -> dict:
    """Disassemble AVM1 bytecode and attach the rebuilt pseudocode (raw listing kept)."""
    d = avm1_disassemble(code, base, enc)
    dc = avm1_decompile(d)
    d.update(pseudocode=dc["pseudocode"], pseudocode_unhandled=dc["unhandled"])
    return d


TAG_NAMES = {
    0: "End", 1: "ShowFrame", 2: "DefineShape", 4: "PlaceObject", 5: "RemoveObject", 6: "DefineBits", 7: "DefineButton",
    8: "JPEGTables", 9: "SetBackgroundColor", 10: "DefineFont", 11: "DefineText", 12: "DoAction", 13: "DefineFontInfo",
    14: "DefineSound", 15: "StartSound", 17: "DefineButtonSound", 18: "SoundStreamHead", 19: "SoundStreamBlock",
    20: "DefineBitsLossless", 21: "DefineBitsJPEG2", 22: "DefineShape2", 23: "DefineButtonCxform", 24: "Protect",
    26: "PlaceObject2", 28: "RemoveObject2", 32: "DefineShape3", 33: "DefineText2", 34: "DefineButton2",
    35: "DefineBitsJPEG3", 36: "DefineBitsLossless2", 37: "DefineEditText", 39: "DefineSprite", 40: "NameCharacter",
    41: "ProductInfo", 43: "FrameLabel", 45: "SoundStreamHead2", 46: "DefineMorphShape", 48: "DefineFont2",
    56: "ExportAssets", 57: "ImportAssets", 58: "EnableDebugger", 59: "DoInitAction", 60: "DefineVideoStream",
    61: "VideoFrame", 62: "DefineFontInfo2", 63: "DebugID", 64: "EnableDebugger2", 65: "ScriptLimits", 66: "SetTabIndex",
    69: "FileAttributes", 70: "PlaceObject3", 71: "ImportAssets2", 72: "DoABC (old)", 73: "DefineFontAlignZones",
    74: "CSMTextSettings", 75: "DefineFont3", 76: "SymbolClass", 77: "Metadata", 78: "DefineScalingGrid", 82: "DoABC",
    83: "DefineShape4", 84: "DefineMorphShape2", 86: "DefineSceneAndFrameLabelData", 87: "DefineBinaryData",
    88: "DefineFontName", 89: "StartSound2", 90: "DefineBitsJPEG4", 91: "DefineFont4", 93: "EnableTelemetry",
    94: "PlaceObject4",
}
SOUND_FORMATS = {0: "uncompressed (native endian)", 1: "ADPCM", 2: "MP3", 3: "uncompressed (little endian)",
                 4: "Nellymoser 16 kHz", 5: "Nellymoser 8 kHz", 6: "Nellymoser", 11: "Speex"}
SOUND_RATES = [5512.5, 11025, 22050, 44100]
VIDEO_CODECS = {2: "Sorenson H.263", 3: "Screen video", 4: "On2 VP6", 5: "On2 VP6 with alpha", 6: "Screen video v2", 7: "AVC (H.264)"}
BLEND_MODES = ["normal", "normal", "layer", "multiply", "screen", "lighten", "darken", "difference", "add", "subtract",
               "invert", "alpha", "erase", "overlay", "hardlight"]
FILTERS = ["DropShadow", "Blur", "Glow", "Bevel", "GradientGlow", "Convolution", "ColorMatrix", "GradientBevel"]
DEFINE_TAGS = {2, 6, 7, 10, 11, 14, 20, 21, 22, 32, 33, 34, 35, 36, 37, 39, 46, 48, 60, 75, 83, 84, 87, 90, 91}


class Bits:
    def __init__(self, b: bytes, p: int = 0):
        self.b, self.p, self.bit = b, p, 0

    def ub(self, n: int) -> int:
        v = 0
        for _ in range(n):
            if self.p >= len(self.b):
                raise IndexError("bit read past end")
            v = (v << 1) | ((self.b[self.p] >> (7 - self.bit)) & 1)
            self.bit += 1
            if self.bit == 8:
                self.bit, self.p = 0, self.p + 1
        return v

    def sb(self, n: int) -> int:
        v = self.ub(n)
        return v - (1 << n) if n and v >> (n - 1) else v

    def fb(self, n: int) -> float:
        return self.sb(n) / 65536.0

    def align(self) -> int:
        if self.bit:
            self.bit, self.p = 0, self.p + 1
        return self.p


class Rd:
    """Byte reader over one tag body."""

    def __init__(self, b: bytes, p: int = 0, enc: str = "utf-8"):
        self.b, self.p, self.enc = b, p, enc

    def left(self):
        return len(self.b) - self.p

    def _u(self, f, n):
        if self.p + n > len(self.b):
            raise IndexError(f"read of {n} bytes past end of tag")
        v = struct.unpack_from(f, self.b, self.p)[0]
        self.p += n
        return v

    def u8(self): return self._u("<B", 1)
    def u16(self): return self._u("<H", 2)
    def s16(self): return self._u("<h", 2)
    def u32(self): return self._u("<I", 4)
    def f32(self): return self._u("<f", 4)
    def fixed8(self): return self._u("<h", 2) / 256.0
    def fixed(self): return self._u("<i", 4) / 65536.0

    def bytes(self, n=None):
        n = self.left() if n is None else n
        v = self.b[self.p:self.p + n]
        self.p += n
        return v

    def string(self):
        e = self.b.find(b"\0", self.p)
        if e < 0:
            e = len(self.b)
        s = self.b[self.p:e].decode(self.enc, "replace")
        self.p = e + 1
        return s

    def rgb(self):
        return "#%02X%02X%02X" % tuple(self.bytes(3))

    def rgba(self):
        r, g, b, a = self.bytes(4)
        return "#%02X%02X%02X%02X" % (r, g, b, a)

    def argb(self):
        a, r, g, b = self.bytes(4)
        return "#%02X%02X%02X%02X" % (r, g, b, a)

    def bits(self):
        return Bits(self.b, self.p)

    def rect(self):
        bt = self.bits()
        n = bt.ub(5)
        x0, x1, y0, y1 = (bt.sb(n) for _ in range(4))
        self.p = bt.align()
        return {"xmin": x0 / 20, "xmax": x1 / 20, "ymin": y0 / 20, "ymax": y1 / 20}

    def matrix(self):
        bt = self.bits()
        m = {"a": 1.0, "b": 0.0, "c": 0.0, "d": 1.0}
        if bt.ub(1):
            n = bt.ub(5); m["a"], m["d"] = bt.fb(n), bt.fb(n)
        if bt.ub(1):
            n = bt.ub(5); m["b"], m["c"] = bt.fb(n), bt.fb(n)
        n = bt.ub(5)
        m["tx"], m["ty"] = bt.sb(n) / 20, bt.sb(n) / 20
        self.p = bt.align()
        return m

    def cxform(self, alpha: bool):
        bt = self.bits()
        has_add, has_mult = bt.ub(1), bt.ub(1)
        n = bt.ub(4)
        k = 4 if alpha else 3
        d = {}
        if has_mult:
            d["multiply"] = [round(bt.sb(n) / 256, 4) for _ in range(k)]
        if has_add:
            d["add"] = [bt.sb(n) for _ in range(k)]
        self.p = bt.align()
        return d


def matrix_desc(m: dict) -> dict:
    import math
    sx = math.hypot(m["a"], m["b"])
    sy = math.hypot(m["c"], m["d"])
    rot = math.degrees(math.atan2(m["b"], m["a"]))
    return {"x": m["tx"], "y": m["ty"], "scale_x": round(sx, 4), "scale_y": round(sy, 4), "rotation_deg": round(rot, 3)}


# ------------------------------------------------------------------ shapes

def read_gradient(r: Rd, shape_ver: int, focal: bool):
    bt = r.bits()
    spread, interp, n = bt.ub(2), bt.ub(2), bt.ub(4)
    r.p = bt.align()
    stops = [{"ratio": r.u8(), "color": r.rgba() if shape_ver >= 3 else r.rgb()} for _ in range(n)]
    g = {"spread": ["pad", "reflect", "repeat", "reserved"][spread], "interpolation": ["normal RGB", "linear RGB", "reserved", "reserved"][interp], "stops": stops}
    if focal:
        g["focal_point"] = r.fixed8()
    return g


def read_fill_styles(r: Rd, ver: int, morph: bool = False):
    n = r.u8()
    if n == 0xFF and ver >= 2:
        n = r.u16()
    out = []
    for _ in range(n):
        t = r.u8()
        f: dict = {"type_code": t}
        if t == 0x00:
            f["type"] = "solid"
            if morph:
                f["start_color"], f["end_color"] = r.rgba(), r.rgba()
            else:
                f["color"] = r.rgba() if ver >= 3 else r.rgb()
        elif t in (0x10, 0x12, 0x13):
            f["type"] = {0x10: "linear gradient", 0x12: "radial gradient", 0x13: "focal radial gradient"}[t]
            if morph:
                f["start_matrix"], f["end_matrix"] = r.matrix(), r.matrix()
                n2 = r.u8()
                f["stops"] = [{"start_ratio": r.u8(), "start_color": r.rgba(), "end_ratio": r.u8(), "end_color": r.rgba()} for _ in range(n2 & 0xF)]
            else:
                f["matrix"] = r.matrix()
                f["gradient"] = read_gradient(r, ver, t == 0x13)
        elif t in (0x40, 0x41, 0x42, 0x43):
            f["type"] = "bitmap " + {0x40: "repeating", 0x41: "clipped", 0x42: "repeating, no smoothing", 0x43: "clipped, no smoothing"}[t]
            f["bitmap_id"] = r.u16()
            if morph:
                f["start_matrix"], f["end_matrix"] = r.matrix(), r.matrix()
            else:
                f["matrix"] = r.matrix()
        else:
            f["type"] = f"unknown 0x{t:02x}"
            out.append(f)
            raise ValueError(f"unknown fill style type 0x{t:02x}")
        out.append(f)
    return out


def read_line_styles(r: Rd, ver: int, morph: bool = False):
    n = r.u8()
    if n == 0xFF:
        n = r.u16()
    out = []
    for _ in range(n):
        if morph and ver == 1:
            out.append({"start_width": r.u16() / 20, "end_width": r.u16() / 20, "start_color": r.rgba(), "end_color": r.rgba()})
        elif ver >= 4 or (morph and ver == 2):
            l = {"width": r.u16() / 20} if not morph else {"start_width": r.u16() / 20, "end_width": r.u16() / 20}
            bt = r.bits()
            start_cap, join, has_fill, no_h, no_v, pixel_hint = bt.ub(2), bt.ub(2), bt.ub(1), bt.ub(1), bt.ub(1), bt.ub(1)
            bt.ub(5)
            no_close, end_cap = bt.ub(1), bt.ub(2)
            r.p = bt.align()
            caps = ["round", "none", "square", "?"]
            l.update(start_cap=caps[start_cap], end_cap=caps[end_cap], join=["round", "bevel", "miter", "?"][join],
                     no_h_scale=bool(no_h), no_v_scale=bool(no_v), pixel_hinting=bool(pixel_hint), no_close=bool(no_close))
            if join == 2:
                l["miter_limit"] = r.fixed8()
            if has_fill:
                l["fill"] = read_fill_styles_single(r, ver, morph)
            elif morph:
                l["start_color"], l["end_color"] = r.rgba(), r.rgba()
            else:
                l["color"] = r.rgba()
            out.append(l)
        else:
            out.append({"width": r.u16() / 20, "color": r.rgba() if ver >= 3 else r.rgb()})
    return out


def read_fill_styles_single(r: Rd, ver, morph):
    # a FILLSTYLE without the count prefix
    saved = r.b
    t = r.b[r.p]
    fake = Rd(bytes([1]) + r.b[r.p:], 0, r.enc)
    f = read_fill_styles(fake, ver, morph)[0]
    r.p += fake.p - 1
    del saved, t
    return f


def read_shape_records(r: Rd, ver: int, fills: list, lines: list, num_fill_bits=None, num_line_bits=None, unit: float = 20):
    """Return list of paths: {fill0, fill1, line, d (SVG, px), edges}, plus new style tables."""
    bt = r.bits()
    if num_fill_bits is None:
        num_fill_bits, num_line_bits = bt.ub(4), bt.ub(4)
    x = y = 0
    f0 = f1 = ln = 0
    style_tables = [{"fills": fills, "lines": lines}]
    paths = []
    cur = None
    counts = {"moves": 0, "lines": 0, "curves": 0, "style_changes": 0}

    def start():
        nonlocal cur
        cur = {"table": len(style_tables) - 1, "fill0": f0, "fill1": f1, "line": ln, "d": [f"M{x / unit:g} {y / unit:g}"], "edges": 0}
        paths.append(cur)

    while True:
        if bt.ub(1) == 0:
            flags = bt.ub(5)
            if flags == 0:
                break
            counts["style_changes"] += 1
            if flags & 1:
                n = bt.ub(5)
                x, y = bt.sb(n), bt.sb(n)
                counts["moves"] += 1
            if flags & 2:
                f0 = bt.ub(num_fill_bits)
            if flags & 4:
                f1 = bt.ub(num_fill_bits)
            if flags & 8:
                ln = bt.ub(num_line_bits)
            if flags & 16 and ver >= 2:
                r.p = bt.align()
                nf = read_fill_styles(r, ver)
                nl = read_line_styles(r, ver)
                style_tables.append({"fills": nf, "lines": nl})
                bt = r.bits()
                num_fill_bits, num_line_bits = bt.ub(4), bt.ub(4)
            start()
        else:
            if cur is None:
                start()
            straight = bt.ub(1)
            n = bt.ub(4) + 2
            if straight:
                if bt.ub(1):
                    dx, dy = bt.sb(n), bt.sb(n)
                elif bt.ub(1):
                    dx, dy = 0, bt.sb(n)
                else:
                    dx, dy = bt.sb(n), 0
                x, y = x + dx, y + dy
                cur["d"].append(f"L{x / unit:g} {y / unit:g}")
                counts["lines"] += 1
            else:
                cdx, cdy, adx, ady = bt.sb(n), bt.sb(n), bt.sb(n), bt.sb(n)
                cx, cy = x + cdx, y + cdy
                x, y = cx + adx, cy + ady
                cur["d"].append(f"Q{cx / unit:g} {cy / unit:g} {x / unit:g} {y / unit:g}")
                counts["curves"] += 1
            cur["edges"] += 1
    r.p = bt.align()
    out = []
    for pth in paths:
        if pth["edges"]:
            out.append({**pth, "d": " ".join(pth["d"])})
    return out, style_tables, counts


def decode_shape(code: int, r: Rd) -> dict:
    ver = {2: 1, 22: 2, 32: 3, 83: 4}[code]
    d: dict = {"id": r.u16(), "shape_version": ver, "bounds": r.rect()}
    if ver == 4:
        d["edge_bounds"] = r.rect()
        f = r.u8()
        d.update(uses_fill_winding_rule=bool(f & 4), uses_non_scaling_strokes=bool(f & 2), uses_scaling_strokes=bool(f & 1))
    fills = read_fill_styles(r, ver)
    lines = read_line_styles(r, ver)
    paths, tables, counts = read_shape_records(r, ver, fills, lines)
    d["fill_styles"] = fills
    d["line_styles"] = lines
    if len(tables) > 1:
        d["extra_style_tables"] = tables[1:]
    d["edge_counts"] = counts
    d["paths"] = paths
    d["svg"] = shape_svg(d, tables)
    return d


def _style_color(st):
    if not st:
        return None
    if "color" in st:
        return st["color"]
    if "gradient" in st:
        return st["gradient"]["stops"][0]["color"] if st["gradient"]["stops"] else None
    return None


def shape_svg(d: dict, tables) -> str:
    b = d["bounds"]
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{b["xmin"]:g} {b["ymin"]:g} {b["xmax"] - b["xmin"]:g} {b["ymax"] - b["ymin"]:g}">']
    for p in d["paths"]:
        t = tables[p["table"]]
        fill_idx = p["fill1"] or p["fill0"]
        fill = _style_color(t["fills"][fill_idx - 1]) if fill_idx and fill_idx <= len(t["fills"]) else None
        line = t["lines"][p["line"] - 1] if p["line"] and p["line"] <= len(t["lines"]) else None
        attrs = [f'd="{p["d"]}"', f'fill="{fill[:7]}"' if fill else 'fill="none"']
        if fill and len(fill) == 9 and fill[7:] != "FF":
            attrs.append(f'fill-opacity="{int(fill[7:], 16) / 255:.3g}"')
        if line:
            attrs.append(f'stroke="{(line.get("color") or "#000000")[:7]}" stroke-width="{line.get("width", 1):g}"')
        parts.append(f"<path {' '.join(attrs)}/>")
    parts.append("</svg>")
    return "".join(parts)


# ------------------------------------------------------------------ bitmaps

def decode_lossless(code: int, r: Rd) -> dict:
    cid, fmt, w, h = r.u16(), r.u8(), r.u16(), r.u16()
    alpha = code == 36
    d = {"id": cid, "format": {3: "8-bit colormapped", 4: "15-bit RGB", 5: "32-bit ARGB" if alpha else "24-bit RGB (XRGB)"}.get(fmt, fmt), "width": w, "height": h}
    ncol = r.u8() + 1 if fmt == 3 else 0
    comp = r.bytes()
    # a valid bitmap inflates to palette + padded rows; cap there (+ slack) so a zlib bomb stops early
    expect = ncol * (4 if alpha else 3) + h * (((w + 3) & ~3) if fmt == 3 else ((w * 2 + 3) & ~3) if fmt == 4 else w * 4)
    try:
        raw = budget.inflate(comp, 15, max_out=max(expect, 1 << 20) + (1 << 20), strict=True)
    except zlib.error as e:
        d["error"] = f"zlib: {e}"
        return d
    if raw.truncated:
        d["budget_exceeded"] = {"what": "inflated bitmap bytes", "limit": raw.cap, "expected": expect}
        d["decompressed_bytes"] = len(raw)
        d["note"] = "zlib data inflates beyond the bitmap size: stopped (budget); tag bytes kept raw"
        return d
    if w * h > budget.MAX_DECODE_PIXELS:
        d["budget_exceeded"] = {"what": "decoded bitmap pixels", "limit": budget.MAX_DECODE_PIXELS, "pixels": w * h}
        d["decompressed_bytes"] = len(raw)
        return d
    out = bytearray(w * h * 4)
    try:
        if fmt == 3:
            cs = 4 if alpha else 3
            pal = raw[:ncol * cs]
            stride = (w + 3) & ~3
            px = raw[ncol * cs:]
            for yy in range(h):
                for xx in range(w):
                    i = px[yy * stride + xx]
                    c = pal[i * cs:i * cs + cs] if i < ncol else b"\0\0\0\0"
                    o = (yy * w + xx) * 4
                    out[o:o + 3] = c[:3]
                    out[o + 3] = c[3] if alpha else 255
            d["palette_colors"] = ncol
        elif fmt == 5:
            for i in range(w * h):
                a, rr, g, b = raw[i * 4:i * 4 + 4]
                if not alpha:
                    a = 255
                if alpha and a and a < 255:  # premultiplied
                    rr, g, b = (min(255, c * 255 // a) for c in (rr, g, b))
                out[i * 4:i * 4 + 4] = bytes((rr, g, b, a))
        elif fmt == 4:
            stride = (w * 2 + 3) & ~3
            for yy in range(h):
                for xx in range(w):
                    v = struct.unpack_from(">H", raw, yy * stride + xx * 2)[0]
                    o = (yy * w + xx) * 4
                    out[o:o + 4] = bytes(((v >> 10 & 31) * 255 // 31, (v >> 5 & 31) * 255 // 31, (v & 31) * 255 // 31, 255))
        d["image"] = stats_and_preview(w, h, bytes(out))
    except (IndexError, struct.error) as e:
        d["error"] = f"pixel data too short: {e}"
    d["decompressed_bytes"] = len(raw)
    return d


def half_float(v: int) -> float:
    return struct.unpack("<e", struct.pack("<H", v))[0]


def sniff_image(b: bytes) -> str:
    if b[:2] == b"\xff\xd8" or b[:4] == b"\xff\xd9\xff\xd8":
        return "jpeg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if b[:3] == b"GIF":
        return "gif"
    return "unknown"


# ------------------------------------------------------------------ text & fonts

def read_glyph_shapes(r: Rd, base: int, offs: list, end: int, unit: float) -> list:
    """Glyph outlines (SHAPE records without styles) as SVG path strings; "" for empty glyphs, None on error."""
    out = []
    for i, o in enumerate(offs):
        try:
            r.p = base + o
            paths, _, _ = read_shape_records(r, 1, [], [], unit=unit)
            out.append(" ".join(p["d"] for p in paths))
        except Exception:
            out.append(None)
    return out


def build_glyphs(d: dict) -> None:
    """Merge outlines, code table and metrics into d["glyphs"] (one record per glyph)."""
    paths = d.get("glyph_paths")
    if not paths:
        return
    codes, adv, bounds = d.get("code_table") or [], d.get("advances") or [], d.get("glyph_bounds") or []
    gl = []
    for i, pth in enumerate(paths):
        g = {"index": i}
        if i < len(codes):
            g["code"] = codes[i]
            g["char"] = chr(codes[i]) if codes[i] >= 32 else f"\\x{codes[i]:02x}"
        if i < len(adv):
            g["advance"] = adv[i]
        if i < len(bounds):
            g["bounds"] = bounds[i]
        g["path"] = pth
        gl.append(g)
    d["glyphs"] = gl
    d["glyph_units"] = {"em_square": 1024, "note": "path coordinates in EM units (1024 per EM; DefineFont3 stored 20x finer, divided by 20), y down, baseline y=0; advances/ascent/descent/kerning/bounds in the same EM units"}


def decode_font2(code: int, r: Rd) -> dict:
    cid = r.u16()
    fl = r.u8()
    d = {"id": cid, "font_version": 3 if code == 75 else 2,
         "flags": [n for bit, n in ((0x80, "has_layout"), (0x40, "shift_jis"), (0x20, "small_text"), (0x10, "ansi"),
                                    (0x08, "wide_offsets"), (0x04, "wide_codes"), (0x02, "italic"), (0x01, "bold")) if fl & bit]}
    d["language"] = r.u8()
    nl = r.u8()
    d["name"] = r.bytes(nl).rstrip(b"\0").decode(r.enc, "replace")
    n = r.u16()
    d["glyph_count"] = n
    wide_off = fl & 0x08
    base = r.p
    offs = [r.u32() if wide_off else r.u16() for _ in range(n)]
    if n or (not fl & 0x80 and r.left() == (4 if wide_off else 2)):
        code_off = r.u32() if wide_off else r.u16()
        r.p = base + code_off
    after_codes = None
    codes = [r.u16() if fl & 0x04 else r.u8() for _ in range(n)]
    after_codes = r.p
    d["characters"] = "".join(chr(c) if c >= 32 else f"\\x{c:02x}" for c in codes)
    d["code_table"] = codes
    if fl & 0x80 and r.left() >= 6:
        sc = 20 if code == 75 else 1  # metrics are in EM units (1024/EM; DefineFont3 stores 20480/EM)
        d["ascent"], d["descent"], d["leading"] = r.u16() / sc, r.u16() / sc, r.s16() / sc
        d["advances"] = [r.s16() / sc for _ in range(n)]
        d["glyph_bounds"] = [{k: v * 20 / sc for k, v in r.rect().items()} for _ in range(n)]
        if r.left() >= 2:
            k = r.u16()
            d["kerning"] = [{"left": r.u16() if fl & 4 else r.u8(), "right": r.u16() if fl & 4 else r.u8(), "adjust": r.s16() / sc} for _ in range(k)]
    if n and offs:
        d["glyph_paths"] = read_glyph_shapes(r, base, offs, len(r.b), 20 if code == 75 else 1)
        build_glyphs(d)
    return d


def decode_text(code: int, r: Rd, fonts: dict) -> dict:
    d = {"id": r.u16(), "bounds": r.rect(), "matrix": r.matrix()}
    gb, ab = r.u8(), r.u8()
    font = color = None
    x = y = height = 0
    records = []
    while r.left():
        flags = r.u8()
        if flags == 0:
            break
        rec: dict = {}
        if flags & 0x08:
            font = r.u16(); rec["font_id"] = font
        if flags & 0x04:
            color = r.rgba() if code == 33 else r.rgb(); rec["color"] = color
        if flags & 0x01:
            x = r.s16() / 20; rec["x"] = x
        if flags & 0x02:
            y = r.s16() / 20; rec["y"] = y
        if flags & 0x08:
            height = r.u16() / 20; rec["height"] = height
        n = r.u8()
        bt = r.bits()
        glyphs = [(bt.ub(gb), bt.sb(ab)) for _ in range(n)]
        r.p = bt.align()
        table_ = fonts.get(font, {}).get("code_table")
        rec["glyph_indices"] = [g for g, _ in glyphs]
        rec["advances"] = [a / 20 for _, a in glyphs]
        if table_:
            rec["text"] = "".join(chr(table_[g]) if g < len(table_) else "\ufffd" for g, _ in glyphs)
        rec.setdefault("font_id", font)
        rec.setdefault("color", color)
        rec.setdefault("height", height)
        records.append(rec)
    d["records"] = records
    if any("text" in t for t in records):
        d["text"] = "\n".join(t.get("text", "?" * len(t["glyph_indices"])) for t in records)
    return d


def decode_edit_text(r: Rd) -> dict:
    d = {"id": r.u16(), "bounds": r.rect()}
    f = r.u8() << 8
    f |= r.u8()
    names = ["has_text", "word_wrap", "multiline", "password", "read_only", "has_text_color", "has_max_length", "has_font",
             "has_font_class", "auto_size", "has_layout", "no_select", "border", "was_static", "html", "use_outlines"]
    fl = {n: bool(f >> (15 - i) & 1) for i, n in enumerate(names)}
    d["flags"] = [n for n, v in fl.items() if v and not n.startswith("has_")]
    if fl["has_font"]:
        d["font_id"] = r.u16()
    if fl["has_font_class"]:
        d["font_class"] = r.string()
    if fl["has_font"] or fl["has_font_class"]:
        d["font_height"] = r.u16() / 20
    if fl["has_text_color"]:
        d["color"] = r.rgba()
    if fl["has_max_length"]:
        d["max_length"] = r.u16()
    if fl["has_layout"]:
        d["align"] = ["left", "right", "center", "justify"][r.u8() & 3]
        d["left_margin"], d["right_margin"], d["indent"] = r.u16() / 20, r.u16() / 20, r.u16() / 20
        d["leading"] = r.s16() / 20
    d["variable_name"] = r.string()
    if fl["has_text"]:
        d["initial_text"] = r.string()
    return d


# ------------------------------------------------------------------ display list

def read_filters(r: Rd) -> list:
    out = []
    for _ in range(r.u8()):
        t = r.u8()
        f: dict = {"type": FILTERS[t] if t < len(FILTERS) else t}
        if t == 0:
            f.update(color=r.rgba(), blur_x=r.fixed(), blur_y=r.fixed(), angle_rad=round(r.fixed(), 5), distance=r.fixed(), strength=r.fixed8())
            fl = r.u8(); f.update(inner=bool(fl & 0x80), knockout=bool(fl & 0x40), passes=fl & 0x1F)
        elif t == 1:
            f.update(blur_x=r.fixed(), blur_y=r.fixed(), passes=r.u8() >> 3)
        elif t == 2:
            f.update(color=r.rgba(), blur_x=r.fixed(), blur_y=r.fixed(), strength=r.fixed8())
            fl = r.u8(); f.update(inner=bool(fl & 0x80), knockout=bool(fl & 0x40), passes=fl & 0x1F)
        elif t == 3:
            f.update(shadow_color=r.rgba(), highlight_color=r.rgba(), blur_x=r.fixed(), blur_y=r.fixed(), angle_rad=round(r.fixed(), 5), distance=r.fixed(), strength=r.fixed8())
            fl = r.u8(); f.update(inner=bool(fl & 0x80), knockout=bool(fl & 0x40), on_top=bool(fl & 0x10), passes=fl & 0x0F)
        elif t in (4, 7):
            n = r.u8()
            cols = [r.rgba() for _ in range(n)]
            ratios = [r.u8() for _ in range(n)]
            f["stops"] = [{"color": c, "ratio": q} for c, q in zip(cols, ratios)]
            f.update(blur_x=r.fixed(), blur_y=r.fixed(), angle_rad=round(r.fixed(), 5), distance=r.fixed(), strength=r.fixed8())
            fl = r.u8(); f.update(inner=bool(fl & 0x80), knockout=bool(fl & 0x40), on_top=bool(fl & 0x10), passes=fl & 0x0F)
        elif t == 5:
            mx, my = r.u8(), r.u8()
            f.update(matrix_x=mx, matrix_y=my, divisor=r.f32(), bias=r.f32(), matrix=[round(r.f32(), 5) for _ in range(mx * my)], default_color=r.rgba())
            fl = r.u8(); f.update(clamp=bool(fl & 2), preserve_alpha=bool(fl & 1))
        elif t == 6:
            f["matrix"] = [round(r.f32(), 5) for _ in range(20)]
        else:
            raise ValueError(f"unknown filter type {t}")
        out.append(f)
    return out


CLIP_EVENTS = ["keyUp", "keyDown", "mouseUp", "mouseDown", "mouseMove", "unload", "enterFrame", "load",
               "dragOver", "rollOut", "rollOver", "releaseOutside", "release", "press", "initialize", "data",
               "", "", "", "", "", "construct", "keyPress", "dragOut"]


def clip_event_names(v: int, n_bits: int) -> list:
    if n_bits == 16:
        v <<= 16
    return [CLIP_EVENTS[i] for i in range(24) if v >> (31 - i) & 1 and CLIP_EVENTS[i]]


def read_clip_actions(r: Rd, version: int, enc: str) -> list:
    r.u16()
    nb = 32 if version >= 6 else 16
    (r.u32() if nb == 32 else r.u16())
    out = []
    while r.left():
        ev = r.u32() if nb == 32 else r.u16()
        if ev == 0:
            break
        size = r.u32()
        start = r.p
        rec = {"events": clip_event_names(ev, nb)}
        if nb == 32 and ev & (1 << 9):  # ClipEventKeyPress bit (bit 22 from MSB)
            rec["key_code"] = r.u8()
        code = r.b[r.p:start + size]
        r.p = start + size
        rec["actions"] = _dis(code, 0, enc)
        out.append(rec)
    return out


def decode_place(code: int, r: Rd, version: int) -> dict:
    if code == 4:
        d = {"character_id": r.u16(), "depth": r.u16(), "matrix": r.matrix()}
        if r.left():
            d["color_transform"] = r.cxform(False)
        return d
    f = r.u8()
    f2 = r.u8() if code in (70, 94) else 0
    d = {"depth": r.u16(), "move": bool(f & 1)}
    if f2 & 0x08 or (f2 & 0x10 and f & 0x02):
        d["class_name"] = r.string()
    if f & 0x02:
        d["character_id"] = r.u16()
    if f & 0x04:
        d["matrix"] = r.matrix()
    if f & 0x08:
        d["color_transform"] = r.cxform(True)
    if f & 0x10:
        d["ratio"] = r.u16()
    if f & 0x20:
        d["instance_name"] = r.string()
    if f & 0x40:
        d["clip_depth"] = r.u16()
    if f2 & 0x01:
        d["filters"] = read_filters(r)
    if f2 & 0x02:
        bm = r.u8(); d["blend_mode"] = BLEND_MODES[bm] if bm < len(BLEND_MODES) else bm
    if f2 & 0x04:
        d["cache_as_bitmap"] = bool(r.u8())
    if f2 & 0x20:
        d["visible"] = bool(r.u8())
    if f2 & 0x40:
        d["background_color"] = r.rgba()
    if f & 0x80:
        d["clip_actions"] = read_clip_actions(r, version, r.enc)
    if code == 94 and r.left():
        d["amf_data"] = Blob(r.bytes(), None, "PlaceObject4 AMF data")
    return d


def decode_button(code: int, r: Rd, version: int) -> dict:
    d = {"id": r.u16()}
    if code == 34:
        d["track_as_menu"] = bool(r.u8() & 1)
        action_off = r.u16()
        act_start = r.p - 2 + action_off if action_off else None
    recs = []
    while r.left():
        f = r.u8()
        if f == 0:
            break
        rec = {"states": [n for bit, n in ((1, "up"), (2, "over"), (4, "down"), (8, "hit")) if f & bit], "character_id": r.u16(), "depth": r.u16(), "matrix": r.matrix()}
        if code == 34:
            rec["color_transform"] = r.cxform(True)
            if f & 0x10:
                rec["filters"] = read_filters(r)
            if f & 0x20:
                rec["blend_mode"] = BLEND_MODES[min(r.u8(), len(BLEND_MODES) - 1)]
        recs.append(rec)
    d["records"] = recs
    if code == 7:
        d["actions"] = _dis(r.bytes(), 0, r.enc)
    elif act_start:
        r.p = act_start
        conds = []
        while r.left() >= 4:
            start = r.p
            size, cond = r.u16(), r.u16()
            end = start + size if size else len(r.b)
            names = ["idle_to_over_down", "out_down_to_idle", "out_down_to_over_down", "over_down_to_out_down", "over_down_to_over_up",
                     "over_up_to_over_down", "over_up_to_idle", "idle_to_over_up"]
            c = {"conditions": [n for i, n in enumerate(names) if cond >> (15 - i) & 1]}
            key = (cond >> 1) & 0x7F
            if key:
                c["key_press"] = key
            if cond & 1:
                c["conditions"].append("over_down_to_idle")
            c["actions"] = _dis(r.b[r.p:end], 0, r.enc)
            conds.append(c)
            r.p = end
            if not size:
                break
        d["cond_actions"] = conds
    return d


# ------------------------------------------------------------------ tag walker

class SwfParser:
    def __init__(self, data: bytes, version: int, rep: Report, opts, path: str):
        self.data, self.version, self.rep, self.opts, self.path = data, version, rep, opts, path
        self.enc = "utf-8" if version >= 6 else "cp1252"
        self.chars: dict[int, dict] = {}
        self.fonts: dict[int, dict] = {}
        self.exports: dict[int, str] = {}
        self.classes: dict[int, str] = {}
        self.scripts: list = []
        self.abcs: list = []
        self.texts: list = []
        self.misc: dict = {}
        self.jpeg_tables = None
        self.child_count = 0

    def tags(self, start: int, end: int, where: str):
        p = start
        out = []
        while p + 2 <= end:
            off = p
            hdr = struct.unpack_from("<H", self.data, p)[0]
            p += 2
            code, ln = hdr >> 6, hdr & 0x3F
            long_ = ln == 0x3F
            if long_:
                if p + 4 > end:
                    self.rep.warn(f"{where}: truncated long tag header at {off}")
                    break
                ln = struct.unpack_from("<I", self.data, p)[0]
                p += 4
            body = self.data[p:p + ln]
            if p + ln > end:
                self.rep.warn(f"{where}: tag {TAG_NAMES.get(code, code)} at {off} declares {ln} bytes but only {end - p} remain")
            t = {"offset": off, "code": code, "name": TAG_NAMES.get(code, f"Unknown_{code}"), "length": ln}
            if long_ and ln < 0x3F:
                t["long_header"] = True
            p += ln
            try:
                self.decode(t, code, body, p - ln, where)
            except Exception as e:  # keep going; raw bytes preserved
                t["decode_error"] = f"{type(e).__name__}: {e}"
                t["raw"] = Blob(body, p - ln, t["name"])
                self.rep.warn(f"{where}: {t['name']} at {off}: {t['decode_error']}")
            out.append(t)
            if code == 0:
                break
        if p < end:
            self.rep.unparsed.append(Blob(self.data[p:end], p, f"{where}: bytes after End tag"))
        return out

    def decode(self, t: dict, code: int, body: bytes, base: int, where: str):
        r = Rd(body, 0, self.enc)
        if code in (0, 1):
            return
        if code == 9:
            t["color"] = r.rgb()
        elif code == 69:
            f = r.u32()
            t["flags"] = [n for bit, n in ((0x40, "use_direct_blit"), (0x20, "use_gpu"), (0x10, "has_metadata"), (0x08, "actionscript3"),
                                             (0x02, "suppress_cross_domain_caching"), (0x04, "swf_relative_urls"), (0x01, "use_network")) if f & bit]
        elif code == 77:
            t["xml"] = r.string()
        elif code == 43:
            t["label"] = r.string()
            if r.left():
                t["named_anchor"] = bool(r.u8())
        elif code in (12, 59):
            if code == 59:
                t["sprite_id"] = r.u16()
            dis = _dis(body[r.p:], base + r.p, self.enc)
            t["actions"] = dis
            self.scripts.append({"where": where, "tag": t["name"], "offset": t["offset"], **({"sprite_id": t["sprite_id"]} if code == 59 else {}), "pseudocode": dis["pseudocode"], "unhandled": dis["pseudocode_unhandled"], "listing": dis["listing"]})
        elif code in (72, 82):
            if code == 82:
                t["flags"] = r.u32()
                t["lazy_initialize"] = bool(t["flags"] & 1)
                t["abc_name"] = r.string()
            abc_bytes = body[r.p:]
            try:
                a = Abc(abc_bytes).to_json()
                t["abc"] = {"classes": len(a["classes"]), "methods": len(a["methods"]), "abc_version": a["abc_version"]}
                if a["consumed_bytes"] < a["size"]:
                    self.rep.unparsed.append(Blob(abc_bytes[a["consumed_bytes"]:], base + r.p + a["consumed_bytes"], "bytes after ABC"))
                self.abcs.append({"name": t.get("abc_name"), "offset": t["offset"], **a})
            except Exception as e:
                t["abc_error"] = f"{type(e).__name__}: {e}"
                t["raw"] = Blob(abc_bytes, base + r.p, "ABC (undecoded)")
                self.rep.warn(f"ABC block at {t['offset']}: {t['abc_error']}")
        elif code in (56, 76, 57, 71):
            if code in (57, 71):
                t["url"] = r.string()
                if code == 71:
                    r.u8(); r.u8()
            n = r.u16()
            items = [{"id": r.u16(), "name": r.string()} for _ in range(n)]
            t["symbols"] = items
            for it in items:
                (self.classes if code == 76 else self.exports)[it["id"]] = it["name"]
        elif code in (2, 22, 32, 83):
            s = decode_shape(code, r)
            t.update(id=s["id"], bounds=s["bounds"], paths=len(s["paths"]))
            self.define(s["id"], "shape", s)
        elif code in (46, 84):
            d = {"id": r.u16(), "start_bounds": r.rect(), "end_bounds": r.rect()}
            if code == 84:
                d["start_edge_bounds"], d["end_edge_bounds"] = r.rect(), r.rect()
                f = r.u8(); d.update(uses_non_scaling_strokes=bool(f & 2), uses_scaling_strokes=bool(f & 1))
            off = r.u32(); end_edges_at = r.p + off
            d["fill_styles"] = read_fill_styles(r, 3, morph=True)
            d["line_styles"] = read_line_styles(r, 1 if code == 46 else 2, morph=True)
            sp, _, sc = read_shape_records(r, 3, d["fill_styles"], d["line_styles"])
            r.p = end_edges_at
            ep, _, ec = read_shape_records(r, 3, d["fill_styles"], d["line_styles"])
            d.update(start_paths=sp, end_paths=ep, start_edge_counts=sc, end_edge_counts=ec)
            t.update(id=d["id"])
            self.define(d["id"], "morph shape", d)
        elif code in (20, 36):
            d = decode_lossless(code, r)
            if d.get("budget_exceeded"):
                bx = dict(d["budget_exceeded"])
                budget.note(self.rep, bx.pop("what"), bx.pop("limit"), bitmap_id=d["id"], **bx)
            t.update(id=d["id"], width=d["width"], height=d["height"])
            self.define(d["id"], "bitmap", d)
        elif code in (6, 21, 35, 90):
            cid = r.u16()
            d = {"id": cid}
            if code in (35, 90):
                alpha_off = r.u32()
                if code == 90:
                    d["deblock"] = r.fixed8()
                img = r.bytes(alpha_off)
                alpha = r.bytes()
                if alpha:
                    try:
                        ab = budget.inflate(alpha, 15, strict=True)
                        d["alpha_bytes"] = len(ab)
                        if ab.truncated:
                            d["alpha_truncated"] = True
                            d["alpha_raw"] = Blob(alpha, None, "alpha (not fully inflated: budget)")
                            budget.note(self.rep, "inflated JPEG alpha bytes", ab.cap, bitmap_id=cid)
                    except zlib.error:
                        d["alpha_raw"] = Blob(alpha, None, "alpha (undecoded)")
            else:
                img = r.bytes()
            if code == 6 and self.jpeg_tables:
                d["uses_jpeg_tables"] = True
                img_full = self.jpeg_tables.rstrip(b"\xff\xd9") + img.lstrip(b"\xff\xd8") if img.startswith(b"\xff\xd8") else self.jpeg_tables + img
            else:
                img_full = img
            if img_full[:4] == b"\xff\xd9\xff\xd8":
                img_full = img_full[4:]
            d["image_type"] = sniff_image(img_full)
            d["image_bytes"] = len(img)
            d["image_child"] = self.child(img_full, f"bitmap_{cid}.{d['image_type'] if d['image_type'] != 'unknown' else 'bin'}")
            t.update(id=cid, image_type=d["image_type"])
            self.define(cid, "bitmap", d)
        elif code == 8:
            self.jpeg_tables = body
            t["bytes"] = len(body)
        elif code in (10,):
            cid = r.u16()
            first = struct.unpack_from("<H", body, 2)[0] if len(body) >= 4 else 0
            d = {"id": cid, "glyph_count": first // 2}
            if first >= 2 and first % 2 == 0:
                base = r.p
                offs = [r.u16() for _ in range(first // 2)]
                d["glyph_paths"] = read_glyph_shapes(r, base, offs, len(body), 1)
                build_glyphs(d)
            t.update(id=cid)
            self.fonts[cid] = d
            self.define(cid, "font", d)
        elif code in (13, 62):
            fid = r.u16(); nl = r.u8(); name = r.bytes(nl).decode(self.enc, "replace"); fl = r.u8()
            if code == 62:
                lang = r.u8()
            wide = fl & 1 or code == 62
            codes = []
            while r.left() >= (2 if wide else 1):
                codes.append(r.u16() if wide else r.u8())
            f = self.fonts.setdefault(fid, {"id": fid})
            f.update(name=name, code_table=codes, characters="".join(chr(c) for c in codes if c >= 32),
                     bold=bool(fl & 2), italic=bool(fl & 4), small_text=bool(fl & 0x20))
            if f.get("glyph_paths") and len(codes) == len(f["glyph_paths"]):
                build_glyphs(f)
            t.update(font_id=fid, font_name=name)
        elif code in (48, 75):
            d = decode_font2(code, r)
            t.update(id=d["id"], font=d["name"], glyphs=d["glyph_count"])
            self.fonts[d["id"]] = d
            self.define(d["id"], "font", d)
        elif code == 91:
            cid = r.u16(); fl = r.u8(); name = r.string()
            d = {"id": cid, "name": name, "italic": bool(fl & 2), "bold": bool(fl & 1), "has_font_data": bool(fl & 4), "cff_bytes": r.left()}
            if r.left():
                fd = r.bytes()
                # FontData is an OpenType CFF font (OTTO); bare CFF tables also occur -> font converters as a child
                ext = "otf" if fd[:4] in (b"OTTO", b"\0\1\0\0", b"true") else "cff" if fd[:1] in (b"\x01", b"\x02") else "bin"
                d["font_child"] = self.child(fd, f"font_{cid}.{ext}")
            t.update(id=cid, font=name)
            self.define(cid, "font (CFF)", d)
        elif code == 88:
            fid = r.u16(); t.update(font_id=fid, font_name=r.string(), copyright=r.string())
            self.fonts.setdefault(fid, {"id": fid})["display_name"] = t["font_name"]
        elif code == 73:
            t["font_id"] = r.u16(); t["csm_table_hint"] = ["thin", "medium", "thick", "?"][r.u8() >> 6 & 3]
            zones = []
            while r.left() >= 1:
                n = r.u8()
                zd = [(half_float(r.u16()), half_float(r.u16())) for _ in range(n)]
                fl = r.u8()
                zones.append({"zones": [{"alignment": a, "range": b} for a, b in zd], "x": bool(fl & 1), "y": bool(fl & 2)})
            t["glyph_zones"] = zones
            if t["font_id"] in self.fonts:
                self.fonts[t["font_id"]]["align_zones"] = len(zones)
        elif code == 74:
            t["text_id"] = r.u16(); f = r.u8()
            t.update(use_flash_type=["normal", "advanced"][f >> 6 & 1], grid_fit=["none", "pixel", "subpixel", "?"][f >> 3 & 3], thickness=r.f32(), sharpness=r.f32())
            if r.left():
                r.u8()  # reserved
        elif code in (11, 33):
            d = decode_text(code, r, self.fonts)
            t.update(id=d["id"], text=d.get("text"))
            self.define(d["id"], "static text", d)
            if d.get("text"):
                self.texts.append({"id": d["id"], "kind": "static", "text": d["text"]})
        elif code == 37:
            d = decode_edit_text(r)
            t.update(id=d["id"], variable=d["variable_name"], text=d.get("initial_text"))
            self.define(d["id"], "edit text", d)
            self.texts.append({"id": d["id"], "kind": "edit", "variable": d["variable_name"], "text": d.get("initial_text"), "html": "html" in d["flags"]})
        elif code == 14:
            cid = r.u16(); f = r.u8()
            fmt, rate, bits16, stereo = f >> 4, f >> 2 & 3, f >> 1 & 1, f & 1
            n = r.u32()
            d = {"id": cid, "format": SOUND_FORMATS.get(fmt, fmt), "rate_hz": SOUND_RATES[rate], "bits": 16 if bits16 else 8,
                 "channels": 2 if stereo else 1, "sample_count": n, "duration_s": round(n / SOUND_RATES[rate], 4), "data_bytes": r.left()}
            if fmt == 2 and r.left() >= 2:
                d["mp3_seek_samples"] = r.s16()
                d["mp3_child"] = self.child(r.bytes(), f"sound_{cid}.mp3")
            elif fmt in (0, 3) and r.left():
                pcm = r.bytes()
                if fmt == 3 or bits16 == 0:
                    from .containers import pcm_stats
                    d["pcm"] = pcm_stats({"format_tag": 1, "channels": d["channels"], "bits_per_sample": d["bits"], "block_align": d["channels"] * d["bits"] // 8}, pcm)
            t.update(id=cid, format=d["format"], duration_s=d["duration_s"])
            self.define(cid, "sound", d)
        elif code in (15, 89):
            if code == 15:
                t["sound_id"] = r.u16()
            else:
                t["class_name"] = r.string()
            f = r.u8()
            t["info"] = {"sync_stop": bool(f & 0x20), "sync_no_multiple": bool(f & 0x10)}
            if f & 1:
                t["info"]["in_point"] = r.u32()
            if f & 2:
                t["info"]["out_point"] = r.u32()
            if f & 4:
                t["info"]["loops"] = r.u16()
            if f & 8:
                t["info"]["envelope"] = [{"pos44": r.u32(), "left": r.u16(), "right": r.u16()} for _ in range(r.u8())]
        elif code in (18, 45):
            f1, f2, n = r.u8(), r.u8(), r.u16()
            t.update(playback_rate_hz=SOUND_RATES[f1 >> 2 & 3], playback_channels=2 if f1 & 1 else 1,
                     stream_format=SOUND_FORMATS.get(f2 >> 4, f2 >> 4), stream_rate_hz=SOUND_RATES[f2 >> 2 & 3],
                     stream_bits=16 if f2 & 2 else 8, stream_channels=2 if f2 & 1 else 1, samples_per_frame=n)
            if f2 >> 4 == 2 and r.left() >= 2:
                t["latency_seek"] = r.s16()
            self.misc.setdefault("stream_sound", []).append({k: v for k, v in t.items() if k not in ("offset", "code", "length")})
        elif code == 19:
            t["bytes"] = len(body)
            self.misc["stream_blocks"] = self.misc.get("stream_blocks", 0) + 1
            self.misc["stream_bytes"] = self.misc.get("stream_bytes", 0) + len(body)
        elif code == 60:
            cid, nf, w, h, f, codec = struct.unpack_from("<HHHHBB", body)
            r.p = 10
            d = {"id": cid, "frames": nf, "width": w, "height": h, "deblocking": f >> 1 & 7, "smoothing": bool(f & 1), "codec": VIDEO_CODECS.get(codec, codec), "codec_id": codec}
            t.update(d)
            self.define(cid, "video", d)
        elif code == 61:
            t["stream_id"], t["frame"] = r.u16(), r.u16(); t["bytes"] = r.left()
            if not hasattr(self, "video_frames"):
                self.video_frames = {}
            self.video_frames.setdefault(t["stream_id"], []).append((t["frame"], body[4:], base + 4))
            v = self.chars.get(t["stream_id"])
            if v:
                v["data"]["frame_bytes"] = v["data"].get("frame_bytes", 0) + r.left()
                v["data"]["frames_present"] = v["data"].get("frames_present", 0) + 1
        elif code in (4, 26, 70, 94):
            t.update(decode_place(code, r, self.version))
        elif code == 5:
            t["character_id"], t["depth"] = r.u16(), r.u16()
        elif code == 28:
            t["depth"] = r.u16()
        elif code in (7, 34):
            d = decode_button(code, r, self.version)
            t.update(id=d["id"], records=len(d["records"]))
            self.define(d["id"], "button", d)
            for c in d.get("cond_actions", []) + ([{"actions": d["actions"], "conditions": ["release"]}] if "actions" in d else []):
                self.scripts.append({"where": where, "tag": t["name"], "offset": t["offset"], "button_id": d["id"], "conditions": c["conditions"], "pseudocode": c["actions"]["pseudocode"], "unhandled": c["actions"]["pseudocode_unhandled"], "listing": c["actions"]["listing"]})
        elif code == 17:
            t["button_id"] = r.u16()
            t["sounds"] = []
            for state in ("over_up_to_idle", "idle_to_over_up", "over_up_to_over_down", "over_down_to_over_up"):
                if r.left() < 2:
                    break
                sid = r.u16()
                if sid:
                    f = r.u8()
                    info = {"state": state, "sound_id": sid}
                    if f & 1: info["in_point"] = r.u32()
                    if f & 2: info["out_point"] = r.u32()
                    if f & 4: info["loops"] = r.u16()
                    if f & 8: info["envelope_points"] = len([(r.u32(), r.u16(), r.u16()) for _ in range(r.u8())])
                    t["sounds"].append(info)
        elif code == 23:
            t["button_id"] = r.u16(); t["color_transform"] = r.cxform(False)
        elif code == 39:
            cid, nf = r.u16(), r.u16()
            tags = self.tags(base + 4, base + len(body), f"sprite {cid}")
            d = {"id": cid, "frame_count": nf, "tags": tags, "timeline": timeline(tags, self)}
            t.update(id=cid, frame_count=nf, tag_count=len(tags))
            self.define(cid, "sprite", d)
        elif code == 87:
            cid = r.u16(); r.u32()
            d = {"id": cid, "bytes": r.left()}
            d["child"] = self.child(r.bytes(), f"binary_{cid}.bin")
            t.update(id=cid)
            self.define(cid, "binary data", d)
        elif code == 78:
            t["character_id"] = r.u16(); t["splitter"] = r.rect()
        elif code == 86:
            def eu32():
                v, sh = 0, 0
                while True:
                    c = r.u8(); v |= (c & 0x7F) << sh; sh += 7
                    if not c & 0x80 or sh > 28:
                        return v
            t["scenes"] = [{"frame_offset": eu32(), "name": r.string()} for _ in range(eu32())]
            t["frame_labels"] = [{"frame": eu32(), "label": r.string()} for _ in range(eu32())]
            self.misc["scenes"] = t["scenes"]
            self.misc["frame_labels"] = t["frame_labels"]
        elif code == 41:
            pid, ed, mj, mn = r.u32(), r.u32(), r.u8(), r.u8()
            blo, bhi, dlo, dhi = r.u32(), r.u32(), r.u32(), r.u32()
            import datetime
            ms = dhi << 32 | dlo
            t.update(product={0: "unknown", 1: "Macromedia Flex for J2EE", 2: "Macromedia Flex for .NET", 3: "Adobe Flex"}.get(pid, pid),
                     edition={0: "Developer", 1: "Full commercial", 2: "Non-commercial", 3: "Trial", 4: "Educational", 5: "Not for resale"}.get(ed, ed),
                     version=f"{mj}.{mn}.{bhi << 32 | blo}",
                     compiled=datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if 0 < ms < 4e12 else ms)
            self.misc["product_info"] = {k: t[k] for k in ("product", "edition", "version", "compiled")}
        elif code == 63:
            t["uuid"] = r.bytes().hex()
        elif code in (24, 58, 64):
            if code == 64:
                r.u16()
            t["password_md5"] = r.string() if r.left() else None
            self.misc.setdefault("protection", []).append(t["name"])
        elif code == 65:
            t["max_recursion_depth"], t["script_timeout_s"] = r.u16(), r.u16()
        elif code == 66:
            t["depth"], t["tab_index"] = r.u16(), r.u16()
        elif code == 93:
            r.u16(); t["password_hash"] = r.bytes().hex() or None
        elif code == 40:
            t["id"] = r.u16(); t["name_arg"] = r.string()
        else:
            t["raw"] = Blob(body, base, t["name"])
            return
        if r.p < len(body) and code not in (2, 22, 32, 83, 20, 36, 6, 21, 35, 90, 10, 39, 87, 12, 59, 72, 82, 7, 34, 14, 19, 61, 8):
            t["unread_tail"] = Blob(body[r.p:], base + r.p, f"{t['name']} tail")

    def define(self, cid: int, kind: str, d: dict):
        if cid in self.chars:
            self.rep.warn(f"character id {cid} defined twice")
        self.chars[cid] = {"kind": kind, "data": d}

    def child(self, b: bytes, name: str):
        from .containers import convert_child
        c = convert_child(b, f"{self.path}!/{name}", self.opts)
        self.rep.children.append(c)
        self.child_count += 1
        return {"child_index": len(self.rep.children) - 1, "format": c.format_id, "summary": c.summary}


def swf_video_to_flv(codec: int, frames: list, fps: float) -> tuple[bytes, list]:
    """VideoFrame payloads of one DefineVideoStream -> video-only FLV (TODO #2), plus per-frame info.

    Payload bytes are copied unchanged; FLV adds the 1-byte VideoTagHeader (frame type | codec id) and,
    for VP6 / VP6 alpha, the 1-byte FLV size-adjustment field (0) that SWF packets do not carry.
    Frame type: H.263 picture-type bits / VP6 frame-mode bit; Screen video: first frame key, rest inter
    (assumed: the SWF packet has no frame-type flag)."""
    from .fla import h263_picture_header
    out = bytearray(b"FLV\x01\x01" + struct.pack(">I", 9) + b"\0\0\0\0")
    info = []
    for i, (num, data, off) in enumerate(frames):
        key = i == 0
        if codec == 2:
            h = h263_picture_header(data)
            key = bool(h) and h["picture_type"] == "I (key)"
        elif codec in (4, 5) and data:
            key = not data[0 if codec == 4 else 3] & 0x80 if len(data) > 3 else key
        body = bytes([(1 if key else 2) << 4 | codec]) + (b"\0" if codec in (4, 5) else b"") + data
        ts = round(num * 1000 / fps) if fps else 0
        out += bytes([9]) + len(body).to_bytes(3, "big") + (ts & 0xFFFFFF).to_bytes(3, "big") + bytes([ts >> 24 & 0xFF]) + b"\0\0\0"
        out += body + struct.pack(">I", 11 + len(body))
        info.append({"frame": num, "offset": off, "size": len(data), "key": key})
    return bytes(out), info


def swf_video_children(P: "SwfParser", fps: float) -> None:
    for sid, frames in sorted(getattr(P, "video_frames", {}).items()):
        ch = P.chars.get(sid)
        if not ch or ch["kind"] != "video":
            continue
        codec = ch["data"].get("codec_id")
        if codec not in (2, 3, 4, 5, 6):
            ch["data"]["flv_child"] = f"not re-wrapped (codec {codec})"
            continue
        flv, info = swf_video_to_flv(codec, frames, fps)
        ch["data"]["keyframes"] = sum(1 for x in info if x["key"])
        ch["data"]["flv_child"] = P.child(flv, f"video_{sid}.flv")


def timeline(tags: list, parser: SwfParser) -> list:
    frames = []
    cur = {"frame": 1, "labels": [], "events": []}
    display: dict[int, dict] = {}

    def charname(cid):
        if cid is None:
            return None
        nm = parser.exports.get(cid) or parser.classes.get(cid)
        k = parser.chars.get(cid, {}).get("kind", "?")
        return f"#{cid} {k}" + (f" '{nm}'" if nm else "")

    for t in tags:
        c = t["code"]
        if "decode_error" in t and c != 1:
            cur["events"].append(f"undecodable {t['name']} tag at {t['offset']} ({t['decode_error']})")
            continue
        if c == 1:
            cur["display_list"] = [{"depth": d, **v} for d, v in sorted(display.items())]
            frames.append(cur)
            cur = {"frame": cur["frame"] + 1, "labels": [], "events": []}
        elif c == 43:
            cur["labels"].append(t["label"])
        elif c in (4, 26, 70, 94):
            d = t["depth"]
            prev = display.get(d)
            if "character_id" in t and (not t.get("move") or prev is None or c == 4):
                display[d] = {"character": charname(t["character_id"])}
                verb = "place"
            elif "character_id" in t:
                display[d] = {"character": charname(t["character_id"])}
                verb = "replace"
            else:
                verb = "modify"
                display.setdefault(d, {"character": None})
            ent = display[d]
            if t.get("instance_name"):
                ent["name"] = t["instance_name"]
            if "matrix" in t:
                ent["transform"] = matrix_desc(t["matrix"])
            for k in ("color_transform", "ratio", "clip_depth", "blend_mode", "filters", "visible", "class_name"):
                if k in t:
                    ent[k] = t[k] if k != "filters" else [f["type"] for f in t[k]]
            cur["events"].append(f"{verb} depth {d}: {ent.get('character')}" + (f" as '{ent['name']}'" if ent.get("name") else "")
                                 + (f" at ({ent['transform']['x']:g}, {ent['transform']['y']:g})" if "transform" in ent else "")
                                 + (" with clip actions" if t.get("clip_actions") else ""))
        elif c in (5, 28):
            display.pop(t["depth"], None)
            cur["events"].append(f"remove depth {t['depth']}")
        elif c in (12,):
            cur["events"].append(f"frame script ({t['actions']['action_count']} actions)")
        elif c in (15, 89):
            cur["events"].append(f"start sound {charname(t.get('sound_id')) or t.get('class_name')}" + (" (stop)" if t["info"].get("sync_stop") else ""))
        elif c == 61:
            cur["events"].append(f"video frame {t['frame']} of #{t['stream_id']}")
        elif c == 19:
            cur["events"].append("stream sound block")
    if cur["events"] or cur["labels"]:
        cur["display_list"] = [{"depth": d, **v} for d, v in sorted(display.items())]
        cur["note"] = "no ShowFrame after these tags"
        frames.append(cur)
    return frames


@register
class SwfConverter:
    id = "swf"
    name = "SWF (Flash Player movie)"
    extensions = (".swf", ".spl")
    description = "Header, every tag, shapes as SVG, text recovered via font tables, bitmaps decoded, sounds, AVM1/AVM2 disassembly, frame-by-frame display list."

    def sniff(self, head, path):
        if head[:3] in (b"FWS", b"CWS", b"ZWS") and len(head) >= 8 and 1 <= head[3] <= 60:
            return 0.95
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        sig, ver = data[:3].decode("latin-1"), data[3]
        flen = struct.unpack_from("<I", data, 4)[0]
        hdr = {"signature": sig, "compression": {"FWS": "none", "CWS": "zlib", "ZWS": "LZMA"}[sig], "version": ver, "declared_uncompressed_length": flen}
        if sig == "FWS":
            body = data
        elif sig == "CWS":
            d = zlib.decompressobj()
            full_cap = max(flen, 1 << 20) * 2 + (64 << 20)
            cap = min(full_cap, budget.inflate_cap())
            out, pos, good = bytearray(), 8, 8
            try:
                while pos < len(data) and len(out) < cap and not d.eof:
                    good = pos
                    out += d.decompress(data[pos:pos + 4096], cap - len(out))
                    pos += 4096
                    while d.unconsumed_tail and len(out) < cap:
                        out += d.decompress(d.unconsumed_tail, cap - len(out))
            except zlib.error as e:
                # keep everything inflated before the damage; the corrupt rest stays as raw bytes
                done = len(out)
                rep.errors.append({"converter": "swf", "error": f"zlib stream damaged after {done} inflated bytes: {e}"})
                rep.warn(f"zlib error: {e}; using the {done} bytes inflated so far")
                rep.unparsed.append(Blob(data[good:], good, "zlib stream from the damaged 4 KiB block on"))
            budget.charge(len(out))
            if len(out) >= cap and not d.eof and cap < full_cap:
                budget.note(rep, "inflated SWF body bytes", cap, declared=flen, kept="zlib stream after the cut as raw bytes")
                rep.unparsed.append(Blob(data[good:], good, "zlib stream not inflated (budget) from this 4 KiB block on"))
            body = data[:8] + bytes(out)
            del out
            if d.unused_data:
                rep.unparsed.append(Blob(d.unused_data, len(data) - len(d.unused_data), "bytes after zlib stream"))
            if not d.eof:
                rep.warn("zlib stream is truncated")
        else:
            clen = struct.unpack_from("<I", data, 8)[0]
            props = data[12:17]
            hdr["lzma_compressed_length"] = clen
            filt = lzma._decode_filter_properties(lzma.FILTER_LZMA1, props)
            dec = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[filt])
            try:
                lcap = min(max(flen - 8, 0), budget.inflate_cap())
                body = data[:8] + dec.decompress(data[17:17 + clen], max_length=lcap)
                budget.charge(len(body) - 8)
                if lcap < flen - 8 and len(body) - 8 >= lcap and not dec.eof:
                    budget.note(rep, "inflated SWF body bytes", lcap, declared=flen, kept="LZMA stream raw")
                    rep.unparsed.append(Blob(data[17:17 + clen], 17, "LZMA stream (not fully decompressed: budget)"))
            except lzma.LZMAError as e:
                rep.warn(f"LZMA: {e}")
                body = data[:8]
        if len(body) != flen:
            rep.warn(f"header says {flen} uncompressed bytes, got {len(body)}")
        r = Rd(body, 8)
        try:
            hdr["frame_size_px"] = r.rect()
            hdr["width"] = hdr["frame_size_px"]["xmax"] - hdr["frame_size_px"]["xmin"]
            hdr["height"] = hdr["frame_size_px"]["ymax"] - hdr["frame_size_px"]["ymin"]
            hdr["frame_rate"] = r.fixed8() if False else body[r.p + 1] + body[r.p] / 256
            hdr["frame_count"] = struct.unpack_from("<H", body, r.p + 2)[0]
            start = r.p + 4
        except (IndexError, struct.error, ValueError) as e:
            rep.errors.append({"converter": "swf", "error": f"SWF header damaged ({type(e).__name__}: {e}); no tags decoded, remaining bytes kept raw"})
            hdr.setdefault("frame_size_px", {"xmin": 0, "xmax": 0, "ymin": 0, "ymax": 0})
            hdr.update({"width": 0, "height": 0, "frame_rate": 0.0, "frame_count": 0})
            rep.unparsed.append(Blob(body[8:], 8, "SWF body after damaged header"))
            start = len(body)
        P = SwfParser(body, ver, rep, opts, path)
        tags = P.tags(start, len(body), "root")
        swf_video_children(P, hdr["frame_rate"])
        tl = timeline(tags, P)
        lib = []
        for cid, ch in sorted(P.chars.items()):
            item = {"id": cid, "kind": ch["kind"], "export_name": P.exports.get(cid), "class": P.classes.get(cid)}
            d = ch["data"]
            for k in ("bounds", "width", "height", "frame_count", "format", "duration_s", "name", "text", "initial_text", "variable_name", "image_type", "codec", "frames", "glyph_count"):
                if k in d and d[k] not in (None, ""):
                    item[k] = d[k]
            lib.append(item)
        bg = next((t["color"] for t in tags if t["code"] == 9 and "color" in t), None)
        fa = next((t["flags"] for t in tags if t["code"] == 69), [])
        rep.data = {"header": hdr, "file_attributes": fa, "background": bg,
                    "metadata_xml": next((t["xml"] for t in tags if t["code"] == 77), None),
                    "characters": {str(k): v for k, v in sorted(P.chars.items())},
                    "fonts": {str(k): {kk: vv for kk, vv in v.items() if kk not in ("code_table", "advances", "glyphs", "glyph_paths", "glyph_bounds")} for k, v in P.fonts.items()},
                    "exports": {str(k): v for k, v in P.exports.items()}, "symbol_classes": {str(k): v for k, v in P.classes.items()},
                    "texts": P.texts, "avm1_scripts": P.scripts, "abc": P.abcs, "timeline": tl, "misc": P.misc, "tags": tags}
        from collections import Counter
        tc = Counter(t["name"] for t in tags)
        kinds = Counter(c["kind"] for c in P.chars.values())
        rep.summary = {
            "version": f"SWF {ver} ({hdr['compression']} compressed)" if sig != "FWS" else f"SWF {ver} (uncompressed)",
            "stage": f"{hdr['width']:g}×{hdr['height']:g} px @ {hdr['frame_rate']:g} fps, {hdr['frame_count']} frames",
            "background": bg,
            "actionscript": "AS3 (AVM2)" if "actionscript3" in fa or P.abcs else ("AS1/2 (AVM1)" if P.scripts else "none"),
            "characters": dict(kinds),
            "tags": sum(tc.values()),
            "texts": len(P.texts),
            "avm1_scripts": len(P.scripts),
            "as3_classes": sum(len(a["classes"]) for a in P.abcs),
            "embedded_children": P.child_count,
        }
        if hdr["frame_count"] != len([f for f in tl if "note" not in f]):
            rep.warn(f"header declares {hdr['frame_count']} frames, {len([f for f in tl if 'note' not in f])} ShowFrame tags found")
        self._md(rep, P, tags, tl, lib, opts)
        return rep

    def _md(self, rep, P, tags, tl, lib, opts):
        S = rep.markdown_sections
        S.append(("Library (characters)", table(lib, opts)))
        if P.texts:
            S.append(("Text", "\n".join(f"- #{t['id']} ({t['kind']}{', var ' + repr(t['variable']) if t.get('variable') else ''}): `{esc((t.get('text') or '').replace(chr(10), ' ⏎ ').replace(chr(13), ' ⏎ '))}`" for t in P.texts)))
        fsec = _fonts_md(P.fonts)
        if fsec:
            S.append(("Fonts (glyph outlines)", fsec))
        S.append(("Timeline (root)", _timeline_md(tl)))
        for cid, ch in sorted(P.chars.items()):
            if ch["kind"] == "sprite":
                S.append((f"Sprite #{cid}" + (f" '{P.exports.get(cid) or P.classes.get(cid)}'" if P.exports.get(cid) or P.classes.get(cid) else "") + f" — {ch['data']['frame_count']} frames", _timeline_md(ch["data"]["timeline"])))
        for cid, ch in sorted(P.chars.items()):
            if ch["kind"] == "shape":
                d = ch["data"]
                fills = ", ".join(f.get("color") or f.get("type") for f in d["fill_styles"]) or "none"
                lines = ", ".join(f"{l.get('width', '?')}px {l.get('color', '')}" for l in d["line_styles"]) or "none"
                S.append((f"Shape #{cid}", f"bounds {d['bounds']}, fills: {fills}; lines: {lines}; edges {d['edge_counts']}\n\n```svg\n{d['svg']}\n```"))
            elif ch["kind"] == "bitmap" and ch["data"].get("image", {}).get("ascii_preview"):
                im = ch["data"]["image"]
                S.append((f"Bitmap #{cid} ({ch['data']['width']}×{ch['data']['height']}, {ch['data']['format']})",
                          "Top colours: " + ", ".join(f"{c['rgba']} ({c['share']:.0%})" for c in im["top_colors"][:5]) + f"\n\n```text\n{im["ascii_preview"]}\n```"))
        for s in P.scripts:
            title = f"AVM1 {s['tag']} @{s['offset']} ({s['where']}" + (f", sprite {s['sprite_id']}" if "sprite_id" in s else "") + (f", button {s['button_id']} on {', '.join(s['conditions'])}" if "button_id" in s else "") + ")"
            S.append((title, _script_md(s)))
        for t in _walk_tags(tags):
            for ca in t.get("clip_actions", []) or []:
                S.append((f"Clip actions on depth {t['depth']} ({', '.join(ca['events'])})", _script_md(ca["actions"])))
        for a in P.abcs:
            lines = [f"ABC {a['abc_version']}, {len(a['classes'])} classes, {len(a['methods'])} methods, {len(a['constant_pool']['strings'])} strings"]
            for c in a["classes"]:
                lines.append(f"\n### class {c['name']} extends {c['super']}" + (f" implements {', '.join(c['interfaces'])}" if c["interfaces"] else "") + (f" [{', '.join(c['flags'])}]" if c["flags"] else ""))
                lines.append(f"- constructor {c['constructor']}")
                for tr in c["static_traits"] + c["instance_traits"]:
                    st = "static " if tr in c["static_traits"] else ""
                    if "signature" in tr:
                        lines.append(f"- {st}{tr['kind']} {tr['signature']}")
                    else:
                        lines.append(f"- {st}{tr['kind']} {tr['name']}" + (f": {tr['type']}" if "type" in tr else "") + (f" = {tr['default']!r}" if "default" in tr else ""))
            dcs = a.get("decompile") or {}
            if dcs:
                lines[0] += f"; pseudocode for {dcs['complete']}/{dcs['bodies']} method bodies with nothing unhandled"
            code = []
            for m in a["methods"]:
                if m.get("code"):
                    code.append(f"// method#{m['index']} {m['owner'] or ''}  {m['signature']}  (stack {m['max_stack']}, locals {m['local_count']})")
                    code.extend("    " + x for x in m["code"])
            body = "\n".join(lines)
            pcs = []
            for m in a["methods"]:
                if m.get("pseudocode") is None:
                    continue
                un = m.get("unhandled") or []
                pcs.append(f"#### method#{m['index']} {esc(m['owner'] or '')} — `{esc(m['signature'])}`" + (f" (partial — {len(un)} unhandled: " + "; ".join(un[:3]) + (" …" if len(un) > 3 else "") + ")" if un else "") + f"\n\n```actionscript\n{m['pseudocode']}\n```")
            if pcs:
                body += "\n\n### Methods (pseudocode)\n\n" + "\n\n".join(pcs)
            S.append((f"ActionScript 3 — {a.get('name') or 'DoABC'} @{a['offset']}", body + ("\n\nDisassembly:\n\n```text\n" + "\n".join(code) + "\n```" if code else "")))
        S.append(("Tags", table([{k: (esc(str(v))[:120] if not isinstance(v, (int, float)) else v) for k, v in t.items() if k in ("offset", "name", "length", "id", "depth", "character_id", "instance_name", "name_arg", "label", "text", "font", "font_name", "color", "frame_count", "format")} for t in tags], opts)))
        rep._md_skip_full = True


def _script_md(s: dict) -> str:
    """Pseudocode first (with a note when parts could not be rebuilt), then the raw disassembly."""
    un = s.get("unhandled", s.get("pseudocode_unhandled")) or []
    pc = s.get("pseudocode")
    head = ""
    if pc is not None:
        head = "Pseudocode" + (f" (partial — {len(un)} unhandled: " + "; ".join(un[:5]) + (" …" if len(un) > 5 else "") + ")" if un else "") + f":\n\n```actionscript\n{pc}\n```\n\nDisassembly:\n\n"
    return head + f"```text\n{s['listing']}\n```"


def _fonts_md(fonts: dict, budget: int = 3000) -> str:
    """Compact glyph-outline summary: metrics line per font + first glyph paths up to `budget` chars (full paths: JSON fonts' glyphs[].path)."""
    out = []
    for fid, f in sorted(fonts.items()):
        gl = f.get("glyphs")
        if not gl:
            continue
        has = [g for g in gl if g.get("path")]
        head = f"**Font #{fid} `{esc(str(f.get('name') or f.get('display_name') or ''))}`** — {len(gl)} glyphs ({len(has)} with outlines), EM 1024"
        if "ascent" in f:
            head += f", ascent {f['ascent']:g}, descent {f['descent']:g}, leading {f['leading']:g}"
        if f.get("kerning"):
            head += f", {len(f['kerning'])} kerning pairs"
        lines, used, shown = [], 0, 0
        for g in has:
            ch = g.get("char", "?")
            ln = f"{g['index']:4d} U+{g['code']:04X} {ch!r} adv={g.get('advance', '?')}  {g['path']}" if "code" in g else f"{g['index']:4d} adv={g.get('advance', '?')}  {g['path']}"
            if used + len(ln) > budget and shown:
                break
            lines.append(ln)
            used += len(ln)
            shown += 1
        if shown < len(has):
            lines.append(f"... {len(has) - shown} more glyph paths omitted (full outlines in JSON: fonts/characters -> glyphs[].path)")
        out.append(head + "\n\n```text\n" + "\n".join(lines) + "\n```")
    return "\n\n".join(out)


def _walk_tags(tags):
    for t in tags:
        yield t


def _timeline_md(tl: list) -> str:
    rows = []
    for f in tl:
        rows.append(f"- **frame {f['frame']}**" + (f" [label: {', '.join(f['labels'])}]" if f["labels"] else "") + (f" _{f['note']}_" if f.get("note") else "")
                    + ("".join(f"\n  - {esc(e)}" for e in f["events"]) if f["events"] else " (no changes)"))
    return "\n".join(rows) or "_empty_"
