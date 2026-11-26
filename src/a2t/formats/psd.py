"""Adobe Photoshop PSD / PSB (large document) — layered artwork as text.

Decodes the file header, colour mode data (palette), every image resource (resolution, guides, version
info, alpha names, Exif via the TIFF IFD reader, XMP text, ICC header, JPEG thumbnail as a child, timeline /
animation descriptors), the layer and mask section (every layer record with bounds, blend mode, opacity,
flags, Unicode name, group nesting from section dividers, masks, blending ranges, every tagged block: text
layers (TySh descriptor -> the text), layer effects, smart-object / linked-file descriptors, metadata), every
channel's image data (raw / PackBits RLE / zip / zip+prediction) -> per-layer pixel stats + ASCII preview,
global mask info, global tagged blocks (Lr16/Lr32 layer info of 16/32-bit files, linked files as children)
and the merged composite image. Anything not decoded is kept raw with its offset (resources, tagged
blocks, channel bytes, coverage gaps).
"""
from __future__ import annotations

import struct
import zlib

from .. import budget
from ..core import Blob, Coverage, Report
from ..imaging import stats_and_preview
from ..markdown import esc, table
from ..registry import register

MAX_LAYERS = 20000
MAX_RESOURCES = 20000
MAX_TAGGED = 50000
MAX_DESC_DEPTH = 32
MAX_DESC_ITEMS = 100000
MAX_PREVIEW_LAYERS = 64

MODES = {0: "bitmap", 1: "grayscale", 2: "indexed", 3: "rgb", 4: "cmyk", 7: "multichannel", 8: "duotone", 9: "lab"}
BLEND = {"pass": "pass through", "norm": "normal", "diss": "dissolve", "dark": "darken", "mul ": "multiply",
         "idiv": "color burn", "lbrn": "linear burn", "dkCl": "darker color", "lite": "lighten", "scrn": "screen",
         "div ": "color dodge", "lddg": "linear dodge", "lgCl": "lighter color", "over": "overlay", "sLit": "soft light",
         "hLit": "hard light", "vLit": "vivid light", "lLit": "linear light", "pLit": "pin light", "hMix": "hard mix",
         "diff": "difference", "smud": "exclusion", "fsub": "subtract", "fdiv": "divide", "hue ": "hue",
         "sat ": "saturation", "colr": "color", "lum ": "luminosity"}
SECTION = {0: "any other type of layer", 1: "open folder", 2: "closed folder", 3: "bounding section divider (group end)"}
COMPRESSION = {0: "raw", 1: "rle (packbits)", 2: "zip", 3: "zip with prediction"}
RESOURCES = {1000: "channels/rows/cols/depth/mode (PS2.0)", 1005: "ResolutionInfo", 1006: "alpha channel names",
             1007: "DisplayInfo (obsolete)", 1008: "caption", 1010: "background color", 1011: "print flags",
             1013: "color halftoning", 1016: "color transfer", 1024: "target layer index", 1026: "layer group ids",
             1028: "IPTC-NAA record", 1032: "grid and guides", 1033: "thumbnail (PS4, BGR)", 1034: "copyright flag",
             1035: "URL", 1036: "thumbnail", 1037: "global angle", 1039: "ICC profile", 1041: "ICC untagged",
             1043: "spot halftone", 1044: "document ID seed", 1045: "unicode alpha names", 1046: "indexed color count",
             1047: "transparency index", 1049: "global altitude", 1050: "slices", 1053: "alpha identifiers",
             1054: "URL list", 1057: "version info", 1058: "EXIF data 1", 1059: "EXIF data 3", 1060: "XMP metadata",
             1061: "caption digest", 1062: "print scale", 1064: "pixel aspect ratio", 1065: "layer comps",
             1069: "layer selection ids", 1072: "layer group enabled ids", 1073: "color samplers", 1075: "timeline / onion skins",
             1076: "count information", 1077: "DisplayInfo", 1080: "count information", 1082: "print information",
             1083: "print style", 1088: "path selection state", 1092: "origin path info", 2999: "clipping path name",
             3000: "origin path info", 4000: "plug-in resource (animation)", 7000: "ImageReady variables",
             7001: "ImageReady data sets", 8000: "lightroom workflow", 10000: "print flags info"}
TAGGED = {"luni": "unicode layer name", "lsct": "section divider", "lsdk": "nested section divider", "lyid": "layer id",
          "TySh": "type tool object (text)", "tySh": "type tool (PS5)", "lfx2": "object based effects", "lrFX": "effects (old)",
          "iOpa": "fill opacity", "clbl": "blend clipping elements", "infx": "blend interior elements", "knko": "knockout",
          "lspf": "protected setting", "lclr": "sheet color", "shmd": "metadata (timeline)", "fxrp": "reference point",
          "SoLd": "placed layer (smart object)", "SoLE": "placed layer (external)", "PlLd": "placed layer (old)",
          "lnk2": "linked files", "lnkD": "linked files", "lnk3": "linked files", "lnkE": "linked files (external)",
          "vmsk": "vector mask", "vsms": "vector mask", "vogk": "vector origination", "vscg": "vector stroke content",
          "vstk": "vector stroke", "SoCo": "solid color fill", "GdFl": "gradient fill", "PtFl": "pattern fill",
          "brit": "brightness/contrast", "levl": "levels", "curv": "curves", "expA": "exposure", "vibA": "vibrance",
          "hue ": "hue/saturation (old)", "hue2": "hue/saturation", "blnc": "color balance", "blwh": "black & white",
          "phfl": "photo filter", "mixr": "channel mixer", "clrL": "color lookup", "nvrt": "invert", "post": "posterize",
          "thrs": "threshold", "grdm": "gradient map", "selc": "selective color", "Lr16": "layer info (16-bit)",
          "Lr32": "layer info (32-bit)", "Layr": "layer info", "Patt": "patterns", "Pat2": "patterns", "Pat3": "patterns",
          "Txt2": "text engine data", "FMsk": "filter mask", "Anno": "annotations", "cinf": "compositor info",
          "artb": "artboard", "artd": "artboard", "abdd": "artboard", "lmgm": "layer mask as global mask",
          "FEid": "filter effects", "FXid": "filter effects", "PxSD": "pixel source data", "CgEd": "content generator",
          "sn2P": "using aligned rendering", "lyvr": "layer version", "LMsk": "user mask", "Mt16": "merged transparency (16)",
          "Mt32": "merged transparency (32)", "Mtrn": "merged transparency", "Alph": "alpha", "SoLE ": "placed layer",
          "plLd": "placed layer", "tsly": "transparency shapes layer", "lmfx": "multiple effects", "fxrp ": "",
          "anFX": "animation effects", "pths": "unicode path name", "ffxi": "foreign effect id", "lyvr ": ""}
PSB_LONG = {"LMsk", "Lr16", "Lr32", "Layr", "Mt16", "Mt32", "Mtrn", "Alph", "FMsk", "lnk2", "FEid", "FXid", "PxSD",
            "lnkE", "pths", "cinf"}


class Rd:
    def __init__(self, b: bytes, pos: int = 0, end: int | None = None):
        self.b, self.p, self.end = b, pos, len(b) if end is None else min(end, len(b))

    def need(self, n):
        if n < 0 or self.p + n > self.end:
            raise ValueError(f"truncated at {self.p} (need {n} bytes, {self.end - self.p} left)")

    def take(self, n):
        self.need(n)
        v = self.b[self.p:self.p + n]
        self.p += n
        return v

    def u(self, fmt):
        n = struct.calcsize(">" + fmt)
        self.need(n)
        v = struct.unpack_from(">" + fmt, self.b, self.p)
        self.p += n
        return v[0] if len(v) == 1 else v

    def ustr(self):
        n = self.u("I")
        if n > 1 << 24:
            raise ValueError(f"unicode string length {n} at {self.p - 4}")
        return self.take(2 * n).decode("utf-16-be", "replace").rstrip("\0")

    def pascal(self, pad=2):
        start = self.p
        n = self.u("B")
        s = self.take(n).decode("mac_roman", "replace")
        tot = self.p - start
        self.p = min(self.end, start + ((tot + pad - 1) // pad) * pad)
        return s


# ------------------------------------------------------------------ action descriptors
def _key(r):
    n = r.u("I")
    if n > 1 << 20:
        raise ValueError(f"descriptor key length {n}")
    return r.take(n or 4).decode("latin-1")


def descriptor(r: Rd, depth=0) -> dict:
    if depth > MAX_DESC_DEPTH:
        raise ValueError("descriptor nesting too deep")
    name = r.ustr()
    cls = _key(r)
    n = r.u("I")
    if n > MAX_DESC_ITEMS:
        raise ValueError(f"descriptor item count {n}")
    out = {"$class": cls}
    if name:
        out["$name"] = name
    for _ in range(n):
        k = _key(r)
        out[k] = desc_value(r, r.take(4).decode("latin-1"), depth)
    return out


def desc_value(r: Rd, t: str, depth):
    if t in ("Objc", "GlbO"):
        return descriptor(r, depth + 1)
    if t == "VlLs":
        n = r.u("I")
        if n > MAX_DESC_ITEMS:
            raise ValueError(f"descriptor list count {n}")
        return [desc_value(r, r.take(4).decode("latin-1"), depth + 1) for _ in range(n)]
    if t == "doub":
        return r.u("d")
    if t == "UntF":
        unit = r.take(4).decode("latin-1")
        return {"unit": unit, "value": r.u("d")}
    if t == "UnFl":
        unit = r.take(4).decode("latin-1")
        n = r.u("I")
        r.need(8 * n)
        return {"unit": unit, "values": [r.u("d") for _ in range(n)]}
    if t == "TEXT":
        return r.ustr()
    if t == "enum":
        return {"type": _key(r), "enum": _key(r)}
    if t == "long":
        return r.u("i")
    if t == "comp":
        return r.u("q")
    if t == "bool":
        return bool(r.u("B"))
    if t in ("type", "GlbC"):
        return {"class_name": r.ustr(), "class": _key(r)}
    if t in ("alis", "tdta", "Pth "):
        n = r.u("I")
        off = r.p
        raw = r.take(n)
        if t == "tdta":
            return {"raw": Blob(raw, off, "raw data"), "strings": engine_strings(raw)}
        return Blob(raw, off, t)
    if t == "obj ":
        n = r.u("I")
        items = []
        for _ in range(n):
            rt = r.take(4).decode("latin-1")
            if rt == "prop":
                items.append({"prop": {"class_name": r.ustr(), "class": _key(r), "key": _key(r)}})
            elif rt == "Clss":
                items.append({"class": {"class_name": r.ustr(), "class": _key(r)}})
            elif rt == "Enmr":
                items.append({"enum": {"class_name": r.ustr(), "class": _key(r), "type": _key(r), "value": _key(r)}})
            elif rt == "rele":
                items.append({"offset": {"class_name": r.ustr(), "class": _key(r), "value": r.u("I")}})
            elif rt == "Idnt":
                items.append({"identifier": r.u("I")})
            elif rt == "indx":
                items.append({"index": r.u("I")})
            elif rt == "name":
                items.append({"name": {"class_name": r.ustr(), "class": _key(r), "value": r.ustr()}})
            else:
                raise ValueError(f"unknown reference type {rt!r}")
        return items
    raise ValueError(f"unknown descriptor value type {t!r} at {r.p - 4}")


def engine_strings(raw: bytes) -> list:
    """Text strings inside a text EngineData blob ((\\xfe\\xff UTF-16BE) literals, backslash escapes)."""
    out, i, n = [], 0, len(raw)
    while i < n and len(out) < 2000:
        j = raw.find(b"(\xfe\xff", i)
        if j < 0:
            break
        k, buf = j + 3, bytearray()
        while k < n and raw[k] != 0x29:
            if raw[k] == 0x5C and k + 1 < n:
                k += 1
            buf.append(raw[k])
            k += 1
        if len(buf) % 2:
            buf = buf[:-1]
        s = buf.decode("utf-16-be", "replace")
        if s.strip():
            out.append(s)
        i = k + 1
    return out


def find_texts(d, acc=None) -> list:
    acc = [] if acc is None else acc
    if isinstance(d, dict):
        for k, v in d.items():
            if k == "Txt " and isinstance(v, str):
                acc.append(v)
            else:
                find_texts(v, acc)
    elif isinstance(d, list):
        for v in d:
            find_texts(v, acc)
    return acc


# ------------------------------------------------------------------ pixels
def packbits(src: bytes, want: int) -> bytes:
    out, i, n = bytearray(), 0, len(src)
    while i < n and len(out) < want:
        h = src[i]
        i += 1
        if h < 128:
            out += src[i:i + h + 1]
            i += h + 1
        elif h > 128:
            if i < n:
                out += bytes([src[i]]) * (257 - h)
            i += 1
    return bytes(out[:want])


def unpredict(buf: bytearray, w: int, h: int, depth: int) -> bytes:
    bpp = max(1, depth // 8)
    if depth == 8:
        for y in range(h):
            row = y * w
            for x in range(1, w):
                buf[row + x] = (buf[row + x] + buf[row + x - 1]) & 0xFF
    elif depth == 16:
        for y in range(h):
            row = y * w * 2
            for x in range(1, w):
                p = row + 2 * x
                v = ((buf[p] << 8 | buf[p + 1]) + (buf[p - 2] << 8 | buf[p - 1])) & 0xFFFF
                buf[p], buf[p + 1] = v >> 8, v & 0xFF
    elif depth == 32:  # byte-planar delta then de-interleave per row
        rb = w * 4
        for y in range(h):
            row = y * rb
            for x in range(1, rb):
                buf[row + x] = (buf[row + x] + buf[row + x - 1]) & 0xFF
            plane = bytes(buf[row:row + rb])
            for x in range(w):
                for b in range(4):
                    buf[row + x * 4 + b] = plane[b * w + x]
    return bytes(buf[:w * h * bpp])


def _inflate(body: bytes, want: int, info: dict) -> bytes:
    try:
        out = bytes(budget.inflate(body, 15, max_out=want, floor=want))
    except zlib.error as e:  # damaged stream: keep what a streaming inflate recovers
        info["problem"] = f"zip: {e}"
        d = zlib.decompressobj()
        try:
            out = d.decompress(body, want)
        except zlib.error:
            out = b""
    if len(out) < want and "problem" not in info:
        info["problem"] = f"zip data inflated to {len(out)} of {want} bytes"
    return out


def decode_channel(comp, body: bytes, w, h, depth, psb, rep, what) -> tuple:
    """-> (plane bytes or None, info dict)."""
    rowbytes = (w * depth + 7) // 8
    want = rowbytes * h
    info = {}
    if w <= 0 or h <= 0:
        return b"", info
    if w * h > budget.MAX_DECODE_PIXELS:
        budget.note(rep, "decoded image pixels", budget.MAX_DECODE_PIXELS, pixels=w * h, where=what)
        return None, info
    if comp == 0:
        if len(body) < want:
            info["problem"] = f"raw data short: {len(body)} < {want}"
        return body[:want], info
    if comp == 1:
        cw = 4 if psb else 2
        if len(body) < h * cw:
            info["problem"] = "rle row-count table truncated"
            return None, info
        counts = struct.unpack_from(f">{h}{'I' if psb else 'H'}", body, 0)
        p, out = h * cw, bytearray()
        for c in counts:
            out += packbits(body[p:p + c], rowbytes).ljust(rowbytes, b"\0")
            p += c
        info["rle_bytes"] = p
        if p != len(body):
            info["rle_size_mismatch"] = {"declared": p, "available": len(body)}
        return bytes(out), info
    if comp in (2, 3):
        buf = bytearray(_inflate(body, want, info).ljust(want, b"\0"))
        return (unpredict(buf, w, h, depth) if comp == 3 else bytes(buf)), info
    info["problem"] = f"unknown compression {comp}"
    return None, info


def to8(plane: bytes, depth: int, n: int) -> bytes:
    if depth == 8:
        return plane[:n].ljust(n, b"\0")
    if depth == 16:
        return plane[0:2 * n:2].ljust(n, b"\0")
    if depth == 32:
        out = bytearray(n)
        for i in range(min(n, len(plane) // 4)):
            f = struct.unpack_from(">f", plane, 4 * i)[0]
            out[i] = 0 if not f == f or f <= 0 else 255 if f >= 1 else int(f ** (1 / 2.2) * 255)
        return bytes(out)
    if depth == 1:
        out = bytearray(n)
        w = n  # caller passes per-row expansion for bitmap; treat as packed bits
        for i in range(min(w, len(plane) * 8)):
            out[i] = 0 if plane[i >> 3] & (0x80 >> (i & 7)) else 255
        return bytes(out)
    return bytes(n)


def compose(mode, depth, w, h, chans: dict, palette=None) -> bytes | None:
    """chans: channel id -> plane bytes. Returns straight RGBA 8-bit."""
    n = w * h
    if depth == 1:
        if 0 not in chans:
            return None
        rb = (w + 7) // 8
        g = bytearray(n)
        pl = chans[0]
        for y in range(h):
            for x in range(w):
                b = pl[y * rb + (x >> 3)] if y * rb + (x >> 3) < len(pl) else 0
                g[y * w + x] = 0 if b & (0x80 >> (x & 7)) else 255
        r = gg = bb = bytes(g)
        a = None
    else:
        c = {k: to8(v, depth, n) for k, v in chans.items() if v is not None}
        if mode == "rgb" and all(k in c for k in (0, 1, 2)):
            r, gg, bb = c[0], c[1], c[2]
        elif mode == "cmyk" and all(k in c for k in (0, 1, 2, 3)):
            r = bytes((a * d) // 255 for a, d in zip(c[0], c[3]))  # stored inverted: 255 = no ink
            gg = bytes((a * d) // 255 for a, d in zip(c[1], c[3]))
            bb = bytes((a * d) // 255 for a, d in zip(c[2], c[3]))
        elif mode == "indexed" and 0 in c and palette:
            idx = c[0]
            r = bytes(palette[i][0] for i in idx)
            gg = bytes(palette[i][1] for i in idx)
            bb = bytes(palette[i][2] for i in idx)
        elif 0 in c:  # grayscale, duotone, multichannel, lab (L only)
            r = gg = bb = c[0]
        else:
            return None
        a = c.get(-1) or c.get(-3)
    out = bytearray(n * 4)
    out[0::4], out[1::4], out[2::4] = r[:n], gg[:n], bb[:n]
    alpha = a if depth != 1 and a else None
    out[3::4] = alpha[:n] if alpha else b"\xff" * n
    return bytes(out)


# ------------------------------------------------------------------ resources
def decode_resource(rid: int, body: bytes, rep, ctx) -> dict | None:
    r = Rd(body)
    if rid == 1005 and len(body) >= 16:
        h, hu, wu, v, vu, hu2 = struct.unpack_from(">IHHIHH", body)
        units = {1: "pixels/inch", 2: "pixels/cm"}
        return {"h_res": h / 65536, "h_res_unit": units.get(hu, hu), "width_unit": wu, "v_res": v / 65536,
                "v_res_unit": units.get(vu, vu), "height_unit": hu2}
    if rid == 1006:
        names = []
        while r.p < r.end:
            names.append(r.pascal(1))
        return {"names": names}
    if rid == 1045:
        names = []
        while r.p + 4 <= r.end:
            names.append(r.ustr())
        return {"names": names}
    if rid == 1032:
        ver, gh, gv, n = r.u("IIII")
        guides = []
        for _ in range(min(n, 100000)):
            loc, d = r.u("iB")
            guides.append({"position_px": loc / 32, "direction": "vertical" if d == 0 else "horizontal"})
        return {"version": ver, "grid_h": gh, "grid_v": gv, "guides": guides}
    if rid == 1057:
        ver, merged = r.u("IB")
        return {"version": ver, "has_real_merged_data": bool(merged), "writer": r.ustr(), "reader": r.ustr(),
                "file_version": r.u("I")}
    if rid in (1024, 1034, 1046, 1047):
        return {"value": struct.unpack_from(">H" if rid != 1034 else ">B", body)[0]}
    if rid in (1037, 1049, 1044):
        return {"value": struct.unpack_from(">i", body)[0]}
    if rid in (1026, 1069, 1072):
        fmt = "H" if rid == 1026 else "I"
        k = struct.calcsize(fmt)
        return {"ids": list(struct.unpack_from(f">{len(body) // k}{fmt}", body))}
    if rid == 1064 and len(body) >= 12:
        return {"version": struct.unpack_from(">I", body)[0], "aspect": struct.unpack_from(">d", body, 4)[0]}
    if rid == 1035:
        return {"url": body.decode("latin-1", "replace")}
    if rid == 2999 or rid == 1008:
        return {"name": r.pascal(1)}
    if rid in (1058, 1059):
        from .containers import parse_tiff_ifds
        return {"exif": parse_tiff_ifds(body)}
    if rid == 1060:
        return {"xmp": body.decode("utf-8", "replace")}
    if rid == 1039 and len(body) >= 128:
        size, cmm, ver, cls, cs, pcs = struct.unpack_from(">I4sI4s4s4s", body)
        out = {"profile_size": size, "cmm": cmm.decode("latin-1"), "version": f"{ver >> 24}.{(ver >> 20) & 15}",
               "class": cls.decode("latin-1"), "color_space": cs.decode("latin-1"), "pcs": pcs.decode("latin-1")}
        n = struct.unpack_from(">I", body, 128)[0] if len(body) >= 132 else 0
        for i in range(min(n, 200)):
            sig, off, ln = struct.unpack_from(">4sII", body, 132 + 12 * i)
            if sig == b"desc" and off + 12 <= len(body):
                t = body[off:off + 4]
                if t == b"desc":
                    m = struct.unpack_from(">I", body, off + 8)[0]
                    out["description"] = body[off + 12:off + 12 + m].rstrip(b"\0").decode("latin-1")
                elif t == b"mluc":
                    cnt, _sz = struct.unpack_from(">II", body, off + 8)
                    if cnt:
                        l2, o2 = struct.unpack_from(">II", body, off + 16 + 4)
                        out["description"] = body[off + o2:off + o2 + l2].decode("utf-16-be", "replace")
        return out
    if rid in (1033, 1036) and len(body) >= 28:
        fmt, w, h, wb, tot, csz, bpp, planes = struct.unpack_from(">IIIIIIHH", body)
        out = {"format": {0: "raw RGB", 1: "JPEG"}.get(fmt, fmt), "width": w, "height": h, "bits_per_pixel": bpp}
        if fmt == 1:
            ctx["thumbnails"].append(body[28:])
            out["jpeg_bytes"] = len(body) - 28
        return out
    if rid == 1010 and len(body) >= 10:
        sp, *v = struct.unpack_from(">H4H", body)
        return {"color_space": sp, "components": v}
    if rid == 4000 and body[:4] == b"mani":
        out = {"plugin": body[:4].decode("latin-1")}
        rr = Rd(body, 4)
        if rr.take(4) == b"IRFR":
            ln = rr.u("I")
            sub = Rd(body, rr.p, rr.p + ln)
            blocks = []
            while sub.p + 12 <= sub.end:
                sig, key, bl = sub.take(4), sub.take(4).decode("latin-1"), sub.u("I")
                bo = sub.p
                bb = sub.take(bl)
                blk = {"signature": sig.decode("latin-1"), "key": key, "length": bl}
                if key == "AnDs":
                    try:
                        dr = Rd(bb, 4)
                        blk["descriptor"] = descriptor(dr)
                    except Exception as e:  # noqa: BLE001
                        blk["problem"] = str(e)
                        blk["raw"] = Blob(bb, bo, key)
                else:
                    blk["raw"] = Blob(bb, bo, key)
                blocks.append(blk)
            out["blocks"] = blocks
        return out
    if rid in (1065, 1075, 1082, 1083, 1088, 7000, 7001, 8000, 1080, 1076) and len(body) >= 4:
        rr = Rd(body, 4)
        return {"version": struct.unpack_from(">I", body)[0], "descriptor": descriptor(rr)}
    return None


# ------------------------------------------------------------------ tagged blocks
def decode_tagged(key: str, body: bytes, layer: dict | None, rep, ctx) -> dict | None:
    r = Rd(body)
    if key == "luni":
        s = r.ustr()
        if layer is not None:
            layer["name"] = s
        return {"name": s}
    if key in ("lsct", "lsdk"):
        t = r.u("I")
        out = {"type": t, "meaning": SECTION.get(t, "?")}
        if r.end - r.p >= 8:
            r.take(4)
            bk = r.take(4).decode("latin-1")
            out["blend_mode"] = BLEND.get(bk, bk)
        if r.end - r.p >= 4:
            out["sub_type"] = {0: "normal", 1: "scene group"}.get(r.u("I"), "?")
        if layer is not None:
            layer["section"] = SECTION.get(t, t)
        return out
    if key == "lyid":
        v = r.u("I")
        if layer is not None:
            layer["layer_id"] = v
        return {"id": v}
    if key in ("iOpa", "clbl", "infx", "knko"):
        return {"value": body[0] if body else None}
    if key == "lspf":
        f = r.u("I")
        return {"flags": f, "transparency": bool(f & 1), "composite": bool(f & 2), "position": bool(f & 4)}
    if key == "lclr":
        c = r.u("H")
        return {"color": {0: "none", 1: "red", 2: "orange", 3: "yellow", 4: "green", 5: "blue", 6: "violet", 7: "gray"}.get(c, c)}
    if key == "TySh":
        ver = r.u("H")
        xf = [r.u("d") for _ in range(6)]
        tver, dver = r.u("HI")
        text = descriptor(r)
        out = {"version": ver, "transform": xf, "text_version": tver, "text": text}
        wver, wdver = r.u("HI")
        out["warp"] = descriptor(r)
        if r.end - r.p >= 32:
            out["bounds"] = [r.u("d") for _ in range(4)]
        if r.p < r.end:
            out["tail"] = Blob(body[r.p:], None, "TySh tail")
        texts = find_texts(text)
        out["texts"] = texts
        if layer is not None:
            layer.setdefault("text", []).extend(texts)
        ctx["texts"].extend(texts)
        return out
    if key in ("lfx2", "lmfx"):
        return {"version": r.u("I"), "descriptor_version": r.u("I"), "effects": descriptor(r)}
    if key in ("SoCo", "GdFl", "PtFl", "vscg", "vstk", "artb", "artd", "abdd", "PxSD", "CgEd", "vibA") or key == "blwh":
        if key == "vscg":
            r.take(4)
        r.u("I")
        return {"descriptor": descriptor(r)}
    if key == "shmd":
        n = r.u("I")
        items = []
        for _ in range(min(n, 10000)):
            sig, k = r.take(4), r.take(4).decode("latin-1")
            copy = r.u("B")
            r.take(3)
            ln = r.u("I")
            off = r.p
            raw = r.take(ln)
            it = {"key": k, "copy_on_sheet_duplication": bool(copy)}
            try:
                rr = Rd(raw, 4)
                it["descriptor"] = descriptor(rr)
            except Exception:  # noqa: BLE001
                it["raw"] = Blob(raw, off, k)
            items.append(it)
        return {"items": items}
    if key in ("SoLd", "SoLE"):
        ident, ver, dver = r.take(4).decode("latin-1"), r.u("I"), r.u("I")
        d = descriptor(r)
        if layer is not None:
            layer["smart_object"] = {k: d.get(k) for k in ("Idnt", "placed", "Trnf", "Sz  ") if k in d}
        return {"identifier": ident, "version": ver, "descriptor": d}
    if key in ("lnk2", "lnkD", "lnk3", "lnkE"):
        files = []
        while r.p + 8 <= r.end and len(files) < 10000:
            ln = r.u("Q")
            st = r.p
            sub = Rd(body, st, st + ln)
            typ = sub.take(4).decode("latin-1")
            ver = sub.u("I")
            f = {"type": typ, "version": ver, "unique_id": sub.pascal(1), "name": sub.ustr(),
                 "file_type": sub.take(4).decode("latin-1"), "creator": sub.take(4).decode("latin-1")}
            dl = sub.u("Q")
            if sub.u("B"):
                sub.u("I")
                f["descriptor"] = descriptor(sub)
            if typ == "liFD":
                data = sub.take(dl)
                f["data_length"] = dl
                ctx["linked"].append((f["name"] or f["unique_id"], data))
            r.p = st + ((ln + 3) & ~3)
            files.append(f)
        return {"files": files}
    if key in ("vmsk", "vsms"):
        ver, flags = r.u("II")
        recs = []
        while r.p + 26 <= r.end and len(recs) < 100000:
            sel = r.u("H")
            rb = r.take(24)
            if sel in (1, 2, 4, 5):
                pts = struct.unpack(">6i", rb)
                recs.append({"type": {1: "closed knot linked", 2: "closed knot unlinked", 4: "open knot linked",
                                      5: "open knot unlinked"}[sel],
                             "points_yx": [round(v / (1 << 24), 6) for v in pts]})
            elif sel in (0, 3):
                recs.append({"type": "closed subpath" if sel == 0 else "open subpath", "knots": struct.unpack_from(">H", rb)[0]})
            else:
                recs.append({"type": sel})
        return {"version": ver, "invert": bool(flags & 1), "not_link": bool(flags & 2), "disable": bool(flags & 4),
                "path_records": recs}
    return None


def vector_bounds(L: dict, ctx: dict):
    """Shape layers often have an empty pixel rect (0,0,0,0); their visible extent is the vector mask path.
    Bounds of the knot anchor points in document pixels: {left, top, right, bottom} (same as psd-tools' bbox)."""
    w, h = ctx.get("width") or 0, ctx.get("height") or 0
    xs, ys = [], []
    for b in L.get("tagged_blocks", []):
        if b.get("key") in ("vmsk", "vsms") and isinstance(b.get("decoded"), dict):
            for rec in b["decoded"].get("path_records", []):
                p = rec.get("points_yx") if isinstance(rec, dict) else None
                if p and len(p) == 6:
                    ys.append(p[2] * h)
                    xs.append(p[3] * w)
    if not xs or not w or not h:
        return None
    return {"left": round(min(xs)), "top": round(min(ys)), "right": round(max(xs)), "bottom": round(max(ys))}


def read_tagged(r: Rd, psb: bool, layer, rep, ctx, where: str, pad: int) -> list:
    blocks = []
    while r.p + 12 <= r.end and len(blocks) < MAX_TAGGED:
        start = r.p
        sig = r.b[r.p:r.p + 4]
        if sig not in (b"8BIM", b"8B64"):
            break
        r.p += 4
        key = r.take(4).decode("latin-1")
        ln = r.u("Q") if psb and key in PSB_LONG else r.u("I")
        if ln > r.end - r.p:
            rep.errors.append({"converter": "psd", "error": f"{where}: tagged block {key!r} length {ln} past end", "offset": start})
            r.p = start
            break
        body_off = r.p
        body = r.take(ln)
        if pad > 1 and ln % pad and r.end - r.p >= pad - ln % pad and r.b[r.p:r.p + pad - ln % pad].count(0) == pad - ln % pad:
            r.p += pad - ln % pad
        blk = {"offset": start, "key": key, "meaning": TAGGED.get(key, ""), "length": ln}
        if key in ("Lr16", "Lr32", "Layr"):
            blk["layer_info"] = layer_info(Rd(r.b, body_off, body_off + ln), psb, rep, ctx, raw_len=True)
        else:
            try:
                dec = decode_tagged(key, body, layer, rep, ctx)
            except Exception as e:  # noqa: BLE001
                dec, blk["problem"] = None, f"{type(e).__name__}: {e}"
            if dec is not None:
                blk["decoded"] = dec
            if dec is None or key in ("TySh", "SoLd", "lnk2", "lnkD", "lnk3", "PlLd"):
                blk["raw"] = Blob(body, body_off, key)
        blocks.append(blk)
    return blocks


# ------------------------------------------------------------------ layers
def layer_info(r: Rd, psb, rep, ctx, raw_len=False) -> dict:
    """r positioned at the layer count (raw_len) or at the length field."""
    out: dict = {}
    if not raw_len:
        ln = r.u("Q") if psb else r.u("I")
        out["length"] = ln
        r = Rd(r.b, r.p, r.p + ln)
    if r.end - r.p < 2:
        out["layers"] = []
        return out
    out["offset"] = r.p
    cnt = r.u("h")
    out["first_alpha_is_merged_transparency"] = cnt < 0
    cnt = abs(cnt)
    if cnt > MAX_LAYERS:
        budget.note(rep, "PSD layers", MAX_LAYERS, declared=cnt)
        cnt = MAX_LAYERS
    layers = []
    for i in range(cnt):
        st = r.p
        try:
            top, left, bottom, right, nch = r.u("iiiiH")
            if nch > 56:
                raise ValueError(f"layer {i}: {nch} channels")
            chans = [{"id": r.u("h"), "length": r.u("Q") if psb else r.u("I")} for _ in range(nch)]
            sig = r.take(4)
            bk = r.take(4).decode("latin-1")
            op, clip, flags, _f = r.u("BBBB")
            xl = r.u("I")
            xr = Rd(r.b, r.p, r.p + xl)
            r.p += xl
            L = {"index": i, "offset": st, "name": "", "top": top, "left": left, "bottom": bottom, "right": right,
                 "width": right - left, "height": bottom - top, "channels": chans, "blend_signature": sig.decode("latin-1"),
                 "blend_mode": BLEND.get(bk, bk), "opacity": op, "opacity_pct": round(op * 100 / 255, 1),
                 "clipping": "non-base (clipped)" if clip else "base", "flags": flags,
                 "transparency_protected": bool(flags & 1), "visible": not flags & 2, "pixel_data_irrelevant": bool(flags & 16 and flags & 8)}
            ml = xr.u("I")
            if ml:
                mo = xr.p
                mb = xr.take(ml)
                m = {"length": ml}
                if ml >= 18:
                    t, l_, b_, rr_, dc, mf = struct.unpack_from(">iiiiBB", mb)
                    m.update({"top": t, "left": l_, "bottom": b_, "right": rr_, "default_color": dc,
                              "position_relative": bool(mf & 1), "disabled": bool(mf & 2), "invert": bool(mf & 4),
                              "from_rendering": bool(mf & 8)})
                m["raw"] = Blob(mb, mo, "mask data")
                L["mask"] = m
            bl = xr.u("I")
            if bl:
                bb = xr.take(bl)
                rng = [list(struct.unpack_from(">4B", bb, k)) for k in range(0, bl - 3, 4)]
                L["blending_ranges"] = {"composite_gray": rng[:2], "channels": rng[2:]}
            L["pascal_name"] = xr.pascal(4)
            L["name"] = L["pascal_name"]
            L["tagged_blocks"] = read_tagged(xr, psb, L, rep, ctx, f"layer {i}", 1)
            vb = vector_bounds(L, ctx)
            if vb:
                L["vector_bounds"] = vb
            if xr.p < xr.end:
                L["extra_unparsed"] = Blob(r.b[xr.p:xr.end], xr.p, "layer extra data")
            layers.append(L)
        except Exception as e:  # noqa: BLE001
            rep.errors.append({"converter": "psd", "error": f"layer record {i}: {e}", "offset": st})
            out["records_unparsed"] = Blob(r.b[st:r.end], st, "layer records from here")
            r.p = r.end
            break
    # channel image data
    for L in layers:
        planes, cinfo = {}, []
        w, h = L["width"], L["height"]
        for ch in L["channels"]:
            st = r.p
            ln = ch["length"]
            if ln > r.end - r.p or ln < 2 and ln != 0:
                rep.errors.append({"converter": "psd", "error": f"layer {L['index']} channel {ch['id']}: length {ln} past end", "offset": st})
                r.p = r.end
                break
            if ln == 0:
                cinfo.append({"id": ch["id"], "length": 0})
                continue
            comp = struct.unpack_from(">H", r.b, st)[0]
            body = r.b[st + 2:st + ln]
            r.p = st + ln
            cw, chh = (w, h)
            if ch["id"] in (-2, -3) and "mask" in L and "top" in L["mask"]:
                m = L["mask"]
                cw, chh = m["right"] - m["left"], m["bottom"] - m["top"]
            ci = {"id": ch["id"], "role": {-1: "transparency", -2: "user mask", -3: "real user mask"}.get(ch["id"], f"color {ch['id']}"),
                  "offset": st, "length": ln, "compression": COMPRESSION.get(comp, comp), "raw": Blob(body, st + 2, f"layer {L['index']} ch {ch['id']}")}
            if ctx["decoded"] < budget.MAX_DECODE_PIXELS * 2:
                plane, inf = decode_channel(comp, body, cw, chh, ctx["depth"], psb, rep, f"layer {L['index']}")
                ci.update(inf)
                if plane is not None and (cw, chh) == (w, h):
                    planes[ch["id"]] = plane
                    ctx["decoded"] += w * h
            cinfo.append(ci)
        L["channel_data"] = cinfo
        if planes and w > 0 and h > 0 and len(ctx["previews"]) < MAX_PREVIEW_LAYERS:
            rgba = compose(ctx["mode"], ctx["depth"], w, h, planes, ctx["palette"])
            if rgba:
                st_ = stats_and_preview(w, h, rgba, 48)
                L["pixels"] = st_
                ctx["previews"].append(L)
    out["layers"] = layers
    if r.p < r.end:
        out["padding"] = Blob(r.b[r.p:r.end], r.p, "layer info padding")
    return out


def nest_layers(layers: list) -> list:
    """Bottom-to-top records -> top-to-bottom tree paths (group / sub / layer)."""
    path, rows = [], []
    for L in reversed(layers):
        sec = L.get("section")
        if sec in ("open folder", "closed folder"):
            rows.append((len(path), L, "group" + (" (closed)" if sec == "closed folder" else "")))
            path.append(L["name"])
        elif sec == "bounding section divider (group end)":
            if path:
                path.pop()
            L["group_end"] = True
        else:
            kind = "text" if L.get("text") else "smart object" if L.get("smart_object") else \
                "adjustment/fill" if any(b["key"] in ("SoCo", "GdFl", "PtFl", "brit", "levl", "curv", "hue2", "blnc", "blwh", "expA",
                                                       "vibA", "phfl", "mixr", "clrL", "nvrt", "post", "thrs", "grdm", "selc")
                                          for b in L.get("tagged_blocks", [])) else "pixel"
            rows.append((len(path), L, kind))
        L["group_path"] = "/".join(path[:-1] if sec in ("open folder", "closed folder") else path)
    return rows


@register
class PsdConverter:
    id = "psd"
    name = "Adobe Photoshop document (PSD/PSB)"
    extensions = (".psd", ".psb", ".pdd")
    description = ("Header, palette, every image resource (resolution, guides, version, Exif/XMP/ICC, thumbnail child, "
                   "timeline), every layer (bounds, blend, opacity, visibility, groups, masks, text, effects, smart objects, "
                   "linked files as children) with channel data decoded (raw/RLE/zip) -> stats + ASCII preview, merged image.")

    def sniff(self, head, path):
        return 1.0 if head[:4] == b"8BPS" and head[4:6] in (b"\0\1", b"\0\2") else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        cov = Coverage(len(data))
        r = Rd(data)
        if len(data) < 26:
            rep.errors.append({"converter": "psd", "error": f"header truncated: {len(data)} of 26 bytes", "offset": 0})
            rep.unparsed.append(Blob(data, 0, "truncated header"))
            return rep
        sig, ver = r.take(4), r.u("H")
        reserved = r.take(6)
        nch, h, w, depth, mode = r.u("HIIHH")
        psb = ver == 2
        cov.mark(0, 26, "header")
        mname = MODES.get(mode, f"mode {mode}")
        hdr = {"signature": sig.decode("latin-1"), "version": ver, "kind": "PSB (large document)" if psb else "PSD",
               "reserved_zero": reserved == b"\0" * 6, "channels": nch, "width": w, "height": h, "depth": depth, "color_mode": mname}
        rep.data["header"] = hdr
        rep.summary.update({"kind": hdr["kind"], "size": f"{w}x{h}", "depth": depth, "color_mode": mname, "channels": nch})
        ctx = {"width": w, "height": h, "mode": mname, "depth": depth, "palette": None, "texts": [], "thumbnails": [], "linked": [], "previews": [], "decoded": 0}
        # colour mode data
        st = r.p
        ln = r.u("I")
        cm = r.take(min(ln, r.end - r.p))
        cov.mark(st, 4 + len(cm), "color mode data")
        cmd = {"length": ln}
        if mname == "indexed" and len(cm) >= 768:
            pal = [(cm[i], cm[256 + i], cm[512 + i]) for i in range(256)]
            ctx["palette"] = pal
            cmd["palette"] = ["#%02X%02X%02X" % p for p in pal]
        elif cm:
            cmd["raw"] = Blob(cm, st + 4, "color mode data")
        rep.data["color_mode_data"] = cmd
        # image resources
        st = r.p
        res = []
        try:
            ln = r.u("I")
            rr = Rd(data, r.p, r.p + ln)
            r.p = min(len(data), r.p + ln)
            cov.mark(st, 4 + ln, "image resources")
            while rr.p + 12 <= rr.end and len(res) < MAX_RESOURCES:
                rs = rr.p
                rsig = rr.take(4).decode("latin-1")
                rid = rr.u("H")
                nm = rr.pascal(2)
                bl = rr.u("I")
                bo = rr.p
                body = rr.take(min(bl, rr.end - rr.p))
                rr.p = min(rr.end, bo + bl + (bl & 1))
                e = {"offset": rs, "signature": rsig, "id": rid,
                     "meaning": RESOURCES.get(rid, "path information" if 2000 <= rid <= 2997 else "plug-in" if 4000 <= rid <= 4999 else ""),
                     "name": nm, "length": bl}
                try:
                    dec = decode_resource(rid, body, rep, ctx)
                except Exception as ex:  # noqa: BLE001
                    dec, e["problem"] = None, f"{type(ex).__name__}: {ex}"
                if dec is not None:
                    e["decoded"] = dec
                if dec is None or rid in (1039, 1033, 1036, 1028) or 2000 <= rid <= 2997:
                    e["raw"] = Blob(body, bo, f"resource {rid}")
                res.append(e)
        except ValueError as ex:
            rep.errors.append({"converter": "psd", "error": f"image resources: {ex}", "offset": st})
        rep.data["image_resources"] = res
        # layer and mask info
        st = r.p
        lmi: dict = {}
        try:
            ln = r.u("Q") if psb else r.u("I")
            end = min(len(data), r.p + ln)
            cov.mark(st, end - st, "layer and mask info")
            if ln:
                sub = Rd(data, r.p, end)
                lmi["layer_info"] = layer_info(sub, psb, rep, ctx)
                if sub.p + 4 <= sub.end:
                    gl = sub.u("I")
                    gb = sub.take(min(gl, sub.end - sub.p))
                    g = {"length": gl}
                    if len(gb) >= 13:
                        ov, c1, c2, c3, c4, opc, kind = struct.unpack_from(">H4HHB", gb)
                        g.update({"overlay_color_space": ov, "color": [c1, c2, c3, c4], "opacity": opc,
                                  "kind": {0: "color selected", 1: "color protected", 128: "use value per layer"}.get(kind, kind)})
                    if gb:
                        g["raw"] = Blob(gb, sub.p - len(gb), "global layer mask")
                    lmi["global_mask"] = g
                    while sub.p < sub.end and data[sub.p:sub.p + 1] == b"\0" and data[sub.p:sub.p + 4] not in (b"8BIM", b"8B64"):
                        sub.p += 1
                    lmi["tagged_blocks"] = read_tagged(sub, psb, None, rep, ctx, "global", 4)
                    if sub.p < sub.end:
                        lmi["unparsed"] = Blob(data[sub.p:sub.end], sub.p, "layer and mask info tail")
            r.p = end
        except ValueError as ex:
            rep.errors.append({"converter": "psd", "error": f"layer and mask info: {ex}", "offset": st})
        rep.data["layer_and_mask_info"] = lmi
        layers = (lmi.get("layer_info") or {}).get("layers") or []
        for b in lmi.get("tagged_blocks", []):
            if b.get("layer_info", {}).get("layers"):
                layers = b["layer_info"]["layers"]
        tree = nest_layers(layers)
        # merged image
        st = r.p
        merged: dict = {"offset": st}
        if r.p + 2 <= len(data):
            comp = struct.unpack_from(">H", data, st)[0]
            body = data[st + 2:]
            cov.mark(st, len(data) - st, "merged image data")
            merged.update({"compression": COMPRESSION.get(comp, comp), "length": len(body), "raw": Blob(body, st + 2, "merged image data")})
            rowbytes = (w * depth + 7) // 8
            if w * h * max(1, nch) <= budget.MAX_DECODE_PIXELS * 4 and w and h:
                planes = {}
                if comp == 1:
                    cw = 4 if psb else 2
                    n = h * nch
                    if len(body) >= n * cw:
                        counts = struct.unpack_from(f">{n}{'I' if psb else 'H'}", body)
                        p = n * cw
                        for c in range(nch):
                            buf = bytearray()
                            for y in range(h):
                                k = counts[c * h + y]
                                buf += packbits(body[p:p + k], rowbytes).ljust(rowbytes, b"\0")
                                p += k
                            planes[c] = bytes(buf)
                        merged["rle_bytes"] = p
                        if p != len(body):
                            merged["rle_size_mismatch"] = {"declared": p, "available": len(body)}
                    else:
                        merged["problem"] = "rle row-count table truncated"
                elif comp == 0:
                    for c in range(nch):
                        planes[c] = body[c * rowbytes * h:(c + 1) * rowbytes * h]
                    if len(body) < nch * rowbytes * h:
                        merged["problem"] = f"raw data short: {len(body)} < {nch * rowbytes * h}"
                elif comp in (2, 3):
                    inf = _inflate(body, nch * rowbytes * h, merged)
                    for c in range(nch):
                        buf = bytearray(bytes(inf)[c * rowbytes * h:(c + 1) * rowbytes * h].ljust(rowbytes * h, b"\0"))
                        planes[c] = unpredict(buf, w, h, depth) if comp == 3 else bytes(buf)
                if planes:
                    ncolor = {"rgb": 3, "cmyk": 4}.get(mname, 1)
                    use = {k: v for k, v in planes.items() if k < ncolor}
                    if nch > ncolor and mname in ("rgb", "cmyk", "grayscale"):
                        use[-1] = planes[ncolor]
                        merged["alpha_from_channel"] = ncolor
                    rgba = compose(mname, depth, w, h, use, ctx["palette"])
                    if rgba:
                        merged["pixels"] = stats_and_preview(w, h, rgba)
            else:
                budget.note(rep, "decoded image pixels", budget.MAX_DECODE_PIXELS, pixels=w * h * nch, where="merged image")
        rep.data["merged_image"] = merged
        for a, b in cov.gaps():
            rep.unparsed.append(Blob(data[a:b], a, "not covered by the PSD structure"))
        # children: thumbnails and embedded linked files
        from .containers import convert_child
        for t in ctx["thumbnails"][:4]:
            rep.children.append(convert_child(t, "thumbnail.jpg", opts))
        for name, blob in ctx["linked"][:200]:
            rep.children.append(convert_child(blob, name or "linked.bin", opts))
        # summary + markdown
        rep.summary.update({"layers": sum(1 for _, L, k in tree), "groups": sum(1 for _, _, k in tree if k.startswith("group")),
                            "text_layers": sum(1 for _, _, k in tree if k == "text"), "image_resources": len(res)})
        vi = next((e["decoded"] for e in res if e["id"] == 1057 and "decoded" in e), None)
        if vi:
            rep.summary["writer"] = vi["writer"]
        if ctx["texts"]:
            rep.summary["text"] = ctx["texts"][:20]
        rep.stats["coverage"] = {"covered": cov.covered_bytes(), "size": len(data)}
        rows = []
        for depth_, L, kind in tree:
            rows.append({"layer": esc("  " * depth_ + ("▸ " if kind.startswith("group") else "") + (L["name"] or "(unnamed)")),
                         "kind": kind, "visible": L["visible"], "blend": L["blend_mode"], "opacity": L["opacity"],
                         "bounds (l,t,r,b)": f"{L['left']},{L['top']},{L['right']},{L['bottom']}" if not kind.startswith("group") else "",
                         "text": esc(" / ".join(L.get("text", []))[:200]),
                         "effects": "yes" if any(b["key"] in ("lfx2", "lrFX", "lmfx") for b in L.get("tagged_blocks", [])) else ""})
        rep.markdown_sections.append(("Layers (top to bottom)", table(rows, opts) if rows else "_no layer records (flat image)_"))
        rrows = [{"id": e["id"], "meaning": e["meaning"], "name": esc(e["name"]), "length": e["length"],
                  "decoded": esc(_brief(e.get("decoded")))} for e in res]
        rep.markdown_sections.append(("Image resources", table(rrows, opts)))
        if ctx["texts"]:
            rep.markdown_sections.append(("Text layers", "\n".join(f"- {esc(t)}" for t in ctx["texts"])))
        for L in ctx["previews"]:
            px = L["pixels"]
            rep.markdown_sections.append((f"Layer preview: {esc(L['name'])} ({L['width']}x{L['height']})",
                                          "Top colours: " + ", ".join(f"{c['rgba']} ({c['share']:.0%})" for c in px.get("top_colors", [])[:6])
                                          + f"\n\n```text\n{px.get('ascii_preview', '')}\n```"))
        if merged.get("pixels"):
            px = merged["pixels"]
            rep.markdown_sections.append(("Merged image preview", "Top colours: " + ", ".join(f"{c['rgba']} ({c['share']:.0%})" for c in px["top_colors"][:6])
                                          + f"\n\n```text\n{px['ascii_preview']}\n```"))
        return rep


def _brief(d) -> str:
    if d is None:
        return ""
    if isinstance(d, dict):
        return ", ".join(f"{k}={_brief(v) if isinstance(v, (dict, list)) else v}" for k, v in list(d.items())[:8])[:240]
    if isinstance(d, list):
        return f"[{len(d)} items]"
    return str(d)[:240]
