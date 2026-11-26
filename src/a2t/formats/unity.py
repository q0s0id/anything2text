"""Unity SerializedFile (.assets, sharedassets*.assets, level*, CAB-* inside UnityFS bundles); stdlib only.

* header (v9..v22+ incl. 64-bit sizes), metadata: Unity version, platform, types (class ID, stripped flag, script
  index, script/old type hashes, v23 type-tree hash/size), **embedded type trees** (blob format v10/v12+ with local
  string buffer + the engine's common-strings table; legacy recursive format), type dependencies, objects table
  (path IDs incl. big IDs, byte offsets/sizes, type index, class ID), script types, externals, ref types, user info.
* objects: with a type tree every field is decoded generically (primitives, aligned strings, vectors/maps/pairs,
  TypelessData, alignment flags); without one, TextAsset and the leading ``m_Name`` are read by hand and the
  object bytes stay raw.  Every object's bytes are kept raw when not fully consumed.
* extraction: TextAsset -> child (text/bytes), Texture2D -> header fields + first mip as PNG child for
  Alpha8/R8/RGB24/RGBA32/ARGB32/BGRA32/RGB565/ARGB4444/RGBA4444/R16 + block-compressed DXT1/DXT3/DXT5/BC4/BC5/BC7/ETC/ETC2/EAC
  and ASTC LDR (4x4..12x12), BC6H (clamped to 8-bit, HDR range reported), ATC RGB4/RGBA8, PVRTC 2/4bpp
  via ``a2t.texdecode``, crunched DXT1/DXT5/ETC_RGB4/ETC2_RGBA8 via ``a2t.crunch`` (Unity >= 2017.3 / ETC: Unity
  crunch layout, older DXT crunched: legacy Binomial layout) (else raw data child), resolving ``m_StreamData``
  against .resS siblings (bundle nodes or files next to the .assets); AudioClip -> resource (FSB5 etc.) child from
  ``m_Resource`` (.resource) or inline ``m_AudioData``; Mesh / Sprite (``m_RD``) -> vertex channels, indices,
  submeshes, bounds as JSON + OBJ / vertex CSV children via ``unity_mesh`` (+ skinning: bone weights, bones with
  bind poses and Avatar-resolved names, blend shapes + blend-shape delta CSV child); Sprite rect / pivot / texture
  reference + PNG crop of its texture / SpriteAtlas page (``unity_sprite``); SpriteAtlas render-data summary.
"""
from __future__ import annotations

import contextvars
import os
import re
import struct

from .. import budget, crunch, texdecode
from . import unity_mesh, unity_sprite
from ..core import Blob, Report, partial_convert as _partial
from ..markdown import esc
from ..registry import register
from .unity_tables import CLASS_IDS_TEXT, COMMON_STRINGS

CLASS_IDS = {int(k): v for k, v in (t.split(":", 1) for t in CLASS_IDS_TEXT.split())}
_COMMON = {}
_p = 0
for _s in COMMON_STRINGS.split("\0")[:-1]:
    _COMMON[_p] = _s
    _p += len(_s.encode()) + 1

TEXTURE_FORMATS = {1: "Alpha8", 2: "ARGB4444", 3: "RGB24", 4: "RGBA32", 5: "ARGB32", 6: "ARGBFloat", 7: "RGB565",
                   8: "BGR24", 9: "R16", 10: "DXT1", 11: "DXT3", 12: "DXT5", 13: "RGBA4444", 14: "BGRA32", 15: "RHalf",
                   16: "RGHalf", 17: "RGBAHalf", 18: "RFloat", 19: "RGFloat", 20: "RGBAFloat", 21: "YUY2",
                   22: "RGB9e5Float", 23: "RGBFloat", 24: "BC6H", 25: "BC7", 26: "BC4", 27: "BC5", 28: "DXT1Crunched",
                   29: "DXT5Crunched", 30: "PVRTC_RGB2", 31: "PVRTC_RGBA2", 32: "PVRTC_RGB4", 33: "PVRTC_RGBA4",
                   34: "ETC_RGB4", 35: "ATC_RGB4", 36: "ATC_RGBA8", 41: "EAC_R", 42: "EAC_R_SIGNED", 43: "EAC_RG",
                   44: "EAC_RG_SIGNED", 45: "ETC2_RGB", 46: "ETC2_RGBA1", 47: "ETC2_RGBA8", 62: "RG16", 63: "R8",
                   64: "ETC_RGB4Crunched", 65: "ETC2_RGBA8Crunched", 72: "RG32", 73: "RGB48", 74: "RGBA64"}
for _i, _n in enumerate(("4x4", "5x5", "6x6", "8x8", "10x10", "12x12")):
    TEXTURE_FORMATS[48 + _i] = "ASTC_RGB_" + _n
    TEXTURE_FORMATS[54 + _i] = "ASTC_RGBA_" + _n
    TEXTURE_FORMATS[66 + _i] = "ASTC_HDR_" + _n
AUDIO_FORMATS = {0: "PCM", 1: "Vorbis", 2: "ADPCM", 3: "MP3", 4: "VAG", 5: "HEVAG", 6: "XMA", 7: "AAC", 8: "GCADPCM",
                 9: "ATRAC9"}

MAX_OBJECTS = 200_000
IGNORE_TYPE_TREES = False  # testing aid: decode as if the file had no type trees (exercises the layout heuristics)
MAX_NODES = 100_000
MAX_DECODED_VALUES = 4_000_000
INLINE_ARRAY = 4096  # primitive arrays longer than this are kept as raw bytes (+count)

# name -> bytes of sibling files (UnityFS nodes) so m_StreamData / m_Resource can be resolved
SIBLINGS: contextvars.ContextVar = contextvars.ContextVar("unity_siblings", default=None)
# path_id -> (w, h, RGBA bottom-up) | None for textures used by Sprites / SpriteAtlases of the file being converted
_SPRITE_TEX: contextvars.ContextVar = contextvars.ContextVar("unity_sprite_tex", default=None)
# bone name hash (CRC32 of the transform path) -> path, from the Avatars' m_TOS of the file being converted
_BONE_NAMES: contextvars.ContextVar = contextvars.ContextVar("unity_bone_names", default=None)


def _avatar_names(decoded):
    names = {}
    for o, v in decoded:
        if o["class"] == "Avatar" and isinstance(v, dict) and isinstance(v.get("m_TOS"), dict):
            for kv in v["m_TOS"].get("$map", []):
                if isinstance(kv, list) and len(kv) == 2 and isinstance(kv[0], int) and isinstance(kv[1], str):
                    names.setdefault(kv[0], kv[1])
    return names


def _remember(o, w, h, rgba):
    keep = _SPRITE_TEX.get()
    if keep is not None and o.get("path_id") in keep and rgba:
        keep[o["path_id"]] = (w, h, rgba)


class _R:
    __slots__ = ("d", "p", "e", "end")

    def __init__(self, d, p=0, e="<", end=None):
        self.d, self.p, self.e, self.end = d, p, e, len(d) if end is None else end

    def take(self, n):
        if n < 0 or self.p + n > self.end:
            raise ValueError(f"read of {n} bytes at {self.p} past end {self.end}")
        b = self.d[self.p:self.p + n]
        self.p += n
        return b

    def un(self, f):
        s = struct.calcsize(self.e + f)
        v = struct.unpack_from(self.e + f, self.take(s))
        return v[0] if len(v) == 1 else v

    def align(self, n=4):
        self.p = min((self.p + n - 1) & ~(n - 1), self.end)

    def cstr(self):
        z = self.d.find(b"\0", self.p, self.end)
        if z < 0:
            raise ValueError("unterminated string")
        s = self.d[self.p:z].decode("utf-8", "replace")
        self.p = z + 1
        return s


def _cz(data, pos):
    e = data.find(b"\0", pos)
    if e < 0:
        raise ValueError("unterminated string")
    return data[pos:e].decode("utf-8", "replace"), e + 1


def parse_serialized_header(data, full=True):
    md, fs, ver, doff = struct.unpack_from(">4I", data, 0)
    if ver < 9 or ver > 50:
        return None
    endian = data[16]
    pos = 20
    if ver >= 22:
        md, fs, doff, _unk = struct.unpack_from(">IQQQ", data, 20)
        pos = 48
    if not (0 < doff <= fs and (fs <= len(data) + 16 or not full) and endian in (0, 1)):
        return None
    e = ">" if endian else "<"
    uver, pos = _cz(data, pos)
    if not re.match(r"\d+\.\d", uver):
        return None
    plat, = struct.unpack_from(e + "I", data, pos)
    pos += 4
    tt = None
    if ver >= 13:
        tt = bool(data[pos])
        pos += 1
    ntypes, = struct.unpack_from(e + "I", data, pos)
    return {"version": ver, "metadata_size": md, "file_size": fs, "data_offset": doff, "big_endian": bool(endian),
            "unity_version": uver, "target_platform": plat, "type_tree_enabled": tt, "type_count": ntypes}


# ------------------------------------------------------------------------------------- type trees
def _blob_tree(r, ver):
    out = {}
    if ver >= 23:
        magic = r.take(4)
        out["blob_magic"] = magic.decode("latin-1")
        out["blob_format_version"] = r.un("i")
    n, sbs = r.un("i"), r.un("i")
    if not (0 <= n <= MAX_NODES) or sbs < 0:
        raise ValueError(f"implausible type tree: {n} nodes, {sbs} string bytes")
    fmt = "hBBIIiii" + ("Q" if ver >= 19 else "")
    sz = struct.calcsize("<" + fmt)
    raw = r.take(sz * n)
    sb = r.take(sbs)
    out["string_buffer"] = sb.decode("utf-8", "replace").split("\0")[:-1]

    def sget(v):
        if v & 0x80000000:
            o = v & 0x7FFFFFFF
            return _COMMON.get(o, f"<common {o}>"), "common"
        z = sb.find(b"\0", v)
        return sb[v:z if z >= 0 else len(sb)].decode("utf-8", "replace"), "local"
    nodes = []
    for t in struct.iter_unpack(r.e + fmt, raw):
        typ, ts = sget(t[3])
        name, ns = sget(t[4])
        nd = {"level": t[1], "type": typ, "name": name, "byte_size": t[5], "index": t[6], "meta_flag": t[7],
              "type_flags": t[2], "version": t[0]}
        if ts == "common" or ns == "common":
            nd["strings"] = f"{ts}/{ns}"
        if ver >= 19:
            nd["ref_type_hash"] = t[8]
        nodes.append(nd)
    out["nodes"] = nodes
    return out


def _legacy_tree(r, ver, level=0, nodes=None):
    nodes = [] if nodes is None else nodes
    if level > budget.MAX_TREE_DEPTH or len(nodes) > MAX_NODES:
        raise ValueError("legacy type tree too deep / large")
    nd = {"level": level, "type": r.cstr(), "name": r.cstr(), "byte_size": r.un("i")}
    if ver == 2:
        nd["variable_count"] = r.un("i")
    if ver != 3:
        nd["index"] = r.un("i")
    nd["type_flags"] = r.un("i")
    nd["version"] = r.un("i")
    if ver != 3:
        nd["meta_flag"] = r.un("i")
    nodes.append(nd)
    for _ in range(r.un("i")):
        _legacy_tree(r, ver, level + 1, nodes)
    return nodes


def build_tree(nodes):
    """Flat pre-order node list (with levels) -> nested {'node', 'children'}."""
    if not nodes:
        return None
    root = {"n": nodes[0], "c": []}
    stack = [root]
    for nd in nodes[1:]:
        lv = nd["level"]
        while len(stack) > 1 and stack[-1]["n"]["level"] >= lv:
            stack.pop()
        t = {"n": nd, "c": []}
        stack[-1]["c"].append(t)
        stack.append(t)
    return root


def _serialized_type(r, ver, tt_enabled, is_ref):
    t = {"class_id": r.un("i")}
    t["class"] = CLASS_IDS.get(t["class_id"], f"class_{t['class_id']}")
    if ver >= 16:
        t["is_stripped"] = bool(r.un("B"))
    if ver >= 17:
        t["script_type_index"] = r.un("h")
    if ver >= 13:
        if (is_ref and t.get("script_type_index", -1) >= 0) or (ver < 16 and t["class_id"] < 0) or (ver >= 16 and t["class_id"] == 114):
            t["script_id"] = r.take(16).hex()
        t["old_type_hash"] = r.take(16).hex()
    if tt_enabled:
        tts = None
        if ver >= 23:
            t["type_tree_content_hash"] = r.take(16).hex()
            tts = t["type_tree_serialized_size"] = r.un("i")
        if ver >= 12 or ver == 10:
            if ver < 23 or tts:
                t["type_tree"] = _blob_tree(r, ver)
        else:
            t["type_tree"] = {"nodes": _legacy_tree(r, ver)}
        if ver >= 21:
            if is_ref:
                t["ref_class_name"], t["ref_namespace"], t["ref_assembly"] = r.cstr(), r.cstr(), r.cstr()
            else:
                n = r.un("i")
                if not 0 <= n <= 1_000_000:
                    raise ValueError("implausible type dependency count")
                t["type_dependencies"] = list(r.un(f"{n}i")) if n > 1 else ([r.un("i")] if n == 1 else [])
    return t


def parse_serialized(data):
    """Parse header + metadata of a SerializedFile. Returns a dict (raises on damage)."""
    md, fs, ver, doff = struct.unpack_from(">4I", data, 0)
    hdr = {"metadata_size": md, "file_size": fs, "version": ver, "data_offset": doff}
    r = _R(data, 16, ">")
    if ver >= 9:
        endian = r.un("B")
        hdr["reserved"] = r.take(3).hex()
        if ver >= 22:
            hdr["metadata_size"], hdr["file_size"], hdr["data_offset"], hdr["unknown"] = r.un("IQQQ")
    else:
        r.p = fs - md
        endian = r.un("B")
    hdr["big_endian"] = bool(endian)
    r.e = ">" if endian else "<"
    meta_start = r.p
    if ver >= 7:
        hdr["unity_version"] = r.cstr()
    if ver >= 8:
        hdr["target_platform"] = r.un("i")
    tt = True
    if ver >= 13:
        tt = bool(r.un("B"))
    hdr["type_tree_enabled"] = tt
    nt = r.un("i")
    if not 0 <= nt <= 100_000:
        raise ValueError(f"implausible type count {nt}")
    types = [_serialized_type(r, ver, tt, False) for _ in range(nt)]
    big = 0
    if 7 <= ver < 14:
        big = hdr["big_id_enabled"] = r.un("i")
    no = r.un("i")
    if not 0 <= no <= 10_000_000:
        raise ValueError(f"implausible object count {no}")
    objects = []
    doff = hdr["data_offset"]
    for _ in range(min(no, MAX_OBJECTS)):
        o = {}
        if big:
            o["path_id"] = r.un("q")
        elif ver < 14:
            o["path_id"] = r.un("i")
        else:
            r.align()
            o["path_id"] = r.un("q")
        o["byte_start"] = (r.un("q") if ver >= 22 else r.un("I")) + doff
        o["byte_size"] = r.un("I")
        o["type_id"] = r.un("i")
        if ver < 16:
            o["class_id"] = r.un("H")
        else:
            ti = o["type_id"]
            o["class_id"] = types[ti]["class_id"] if 0 <= ti < len(types) else None
        if ver < 11:
            o["is_destroyed"] = r.un("H")
        if 11 <= ver < 17:
            o["script_type_index"] = r.un("h")
        if ver in (15, 16):
            o["stripped"] = r.un("B")
        o["class"] = CLASS_IDS.get(o["class_id"], f"class_{o['class_id']}")
        objects.append(o)
    scripts = []
    if ver >= 11:
        for _ in range(min(r.un("i"), MAX_OBJECTS)):
            fi = r.un("i")
            if ver < 14:
                li = r.un("i")
            else:
                r.align()
                li = r.un("q")
            scripts.append({"file_index": fi, "path_id": li})
    externals = []
    for _ in range(min(r.un("i"), MAX_OBJECTS)):
        x = {}
        if ver >= 6:
            x["temp_empty"] = r.cstr()
        if ver >= 5:
            g = r.take(16)
            x["guid"] = g.hex()
            x["type"] = r.un("i")
        x["path"] = r.cstr()
        externals.append(x)
    ref_types = []
    if ver >= 20:
        nr = r.un("i")
        if not 0 <= nr <= 100_000:
            raise ValueError("implausible ref type count")
        ref_types = [_serialized_type(r, ver, tt, True) for _ in range(nr)]
    user_info = r.cstr() if ver >= 5 and r.p < r.end else None
    return {"header": hdr, "types": types, "objects": objects, "object_count": no, "scripts": scripts,
            "externals": externals, "ref_types": ref_types, "user_information": user_info,
            "metadata_range": [meta_start, r.p]}


# ----------------------------------------------------------------------------- type-tree reader
_PRIM = {"SInt8": "b", "UInt8": "B", "char": "B", "short": "h", "SInt16": "h", "unsigned short": "H", "UInt16": "H",
         "int": "i", "SInt32": "i", "unsigned int": "I", "UInt32": "I", "Type*": "I", "long long": "q", "SInt64": "q",
         "unsigned long long": "Q", "UInt64": "Q", "FileSize": "Q", "float": "f", "double": "d", "bool": "?"}


class _Ctx:
    __slots__ = ("count", "notes")

    def __init__(self):
        self.count = 0
        self.notes = []


def _aligned(nd):
    return bool((nd.get("meta_flag") or 0) & 0x4000)


def _string(r):
    n = r.un("i")
    b = r.take(n)
    r.align()
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return Blob(b, None, "non-UTF-8 string")


def read_value(t, r, ctx, depth=0):
    nd = t["n"]
    typ = nd["type"]
    ctx.count += 1
    if ctx.count > MAX_DECODED_VALUES or depth > budget.MAX_TREE_DEPTH:
        raise ValueError("type-tree value budget exceeded")
    align = _aligned(nd)
    f = _PRIM.get(typ)
    if f:
        v = r.un(f)
    elif typ == "string":
        v = _string(r)
        align = False  # already aligned
    elif typ == "TypelessData":
        n = r.un("i")
        v = Blob(r.take(n), r.p - n, nd["name"])
    elif typ == "pair" and len(t["c"]) == 2:
        v = [read_value(t["c"][0], r, ctx, depth + 1), read_value(t["c"][1], r, ctx, depth + 1)]
    elif t["c"] and t["c"][0]["n"]["type"] == "Array" and len(t["c"][0]["c"]) >= 2:
        arr = t["c"][0]
        if _aligned(arr["n"]):
            align = True
        n = r.un("i")
        if n < 0 or n > r.end - r.p:
            raise ValueError(f"implausible array length {n} at {r.p}")
        sub = arr["c"][1]
        sf = _PRIM.get(sub["n"]["type"])
        if sf and not sub["c"]:
            sz = struct.calcsize(sf)
            raw = r.take(n * sz)
            if sf in ("B", "b") and n > 64 or n > INLINE_ARRAY:
                v = {"count": n, "element": sub["n"]["type"], "bytes": Blob(raw, r.p - len(raw), nd["name"])}
            else:
                v = list(struct.unpack(f"{r.e}{n}{sf}", raw))
            if _aligned(sub["n"]):
                r.align()
        else:
            v = [read_value(sub, r, ctx, depth + 1) for _ in range(n)]
        if typ == "map":
            v = {"$map": v}
    else:
        v = {}
        for c in t["c"]:
            v[c["n"]["name"]] = read_value(c, r, ctx, depth + 1)
    if align:
        r.align()
    return v


def tree_lines(nodes, limit=400):
    out = []
    for nd in nodes[:limit]:
        flag = " (aligned)" if _aligned(nd) else ""
        out.append("  " * nd["level"] + f"{nd['type']} {nd['name']} [{nd['byte_size']}]{flag}")
    if len(nodes) > limit:
        out.append(f"... {len(nodes) - limit} more nodes")
    return "\n".join(out)


# -------------------------------------------------------------------------------- extraction
def _resolve(src, path):
    if not src:
        return None, "no source"
    base = src.replace("\\", "/").rsplit("/", 1)[-1]
    sib = SIBLINGS.get()
    if sib:
        for k, v in sib.items():
            if k == src or k.rsplit("/", 1)[-1] == base:
                return v, f"bundle node {k}"
    try:
        d = os.path.dirname(path)
        for cand in (os.path.join(d, base), os.path.join(d, src)):
            if os.path.isfile(cand) and os.path.getsize(cand) <= (1 << 31):
                with open(cand, "rb") as fh:
                    return fh.read(), f"file {cand}"
    except (OSError, ValueError):
        pass
    return None, f"resource {src!r} not found next to the file"


def _to_rgba(fmt, w, h, raw, big):
    n = w * h
    if fmt in (1, 63):  # Alpha8 / R8
        px = raw[:n]
        return b"".join(bytes((255, 255, 255, a)) for a in px) if fmt == 1 else b"".join(bytes((v, v, v, 255)) for v in px)
    if fmt == 3:
        s = raw[:n * 3]
        out = bytearray(n * 4)
        out[0::4], out[1::4], out[2::4], out[3::4] = s[0::3], s[1::3], s[2::3], b"\xff" * n
        return bytes(out)
    if fmt == 4:
        return bytes(raw[:n * 4])
    if fmt in (5, 14):
        s = raw[:n * 4]
        out = bytearray(n * 4)
        if fmt == 5:  # ARGB
            out[3::4], out[0::4], out[1::4], out[2::4] = s[0::4], s[1::4], s[2::4], s[3::4]
        else:  # BGRA
            out[2::4], out[1::4], out[0::4], out[3::4] = s[0::4], s[1::4], s[2::4], s[3::4]
        return bytes(out)
    if fmt in (7, 2, 13, 9):
        vals = struct.unpack(("<" if not big else ">") + f"{n}H", raw[:n * 2])
        out = bytearray()
        for v in vals:
            if fmt == 7:
                out += bytes((((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31, 255))
            elif fmt == 9:
                out += bytes((v >> 8, v >> 8, v >> 8, 255))
            else:
                a, b_, c, d = (v >> 12) & 15, (v >> 8) & 15, (v >> 4) & 15, v & 15
                if fmt == 2:  # ARGB4444
                    out += bytes((b_ * 17, c * 17, d * 17, a * 17))
                else:  # RGBA4444
                    out += bytes((a * 17, b_ * 17, c * 17, d * 17))
        return bytes(out)
    return None


# pure-Python block decoding costs ~10-30 us per 4x4 block: 2048x2048 (262k blocks) is the largest decoded
MAX_BLOCK_DECODE_PIXELS = 2048 * 2048
_BPP = {1: 1, 63: 1, 3: 3, 4: 4, 5: 4, 14: 4, 7: 2, 2: 2, 13: 2, 9: 2}


def _flip(rgba, w, h):
    s = w * 4
    return b"".join(rgba[(h - 1 - y) * s:(h - y) * s] for y in range(h))

_CRUNCHED = (28, 29, 64, 65)   # DXT1Crunched, DXT5Crunched, ETC_RGB4Crunched, ETC2_RGBA8Crunched


def _uver_tuple(uver):
    m = re.match(r"(\d+)\.(\d+)", str(uver or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def _crunched(rep, info, v, raw, uver, label, data_path, opts):
    """Crunched texture: CRN header -> info; first mip transcoded (a2t.crunch) to DXT/ETC blocks, decoded to PNG.
    Layout like UnityPy: Unity >= 2017.3 and every ETC crunched texture use the Unity crunch variant, older DXT
    crunched ones Binomial's legacy crunch (falls back to the other layout when the chosen one does not decode)."""
    from .containers import convert_child
    from ..imaging import encode_png_rgba
    out = None
    hdr = crunch.header(raw)
    if hdr is None:
        info["raw_data"] = "kept raw (CRN header unreadable)"
    else:
        info["crunch"] = {k: hdr[k] for k in ("format", "width", "height", "levels", "faces", "header_crc_ok",
                                               "userdata0", "userdata1", "data_size")}
        uv = _uver_tuple(uver)
        want = "unity" if v.get("m_TextureFormat") in (64, 65) or uv is None or uv >= (2017, 3) else "legacy"
        cw, ch_ = hdr["width"], hdr["height"]
        if cw * ch_ > MAX_BLOCK_DECODE_PIXELS:
            info["raw_data"] = f"kept raw ({cw}x{ch_} exceeds the block-decoder limit of {MAX_BLOCK_DECODE_PIXELS} pixels)"
        else:
            res = err = None
            for var in (want, "legacy" if want == "unity" else "unity"):
                try:
                    res = crunch.unpack_level(raw, legacy=var == "legacy")
                    info["crunch"]["variant"] = var + ("" if var == want else " (fallback)")
                    break
                except crunch.CrunchError as ex:
                    err = err or str(ex)
            if res is None:
                info["raw_data"] = f"kept raw (crunch: {err})"
            else:
                bfmt, cw, ch_, blocks = res
                rgba = texdecode.decode(bfmt, cw, ch_, blocks)
                png = encode_png_rgba(cw, ch_, _flip(rgba, cw, ch_))
                ch = convert_child(png, f"{data_path}!/{label}.png", opts)
                info.update(child=len(rep.children), detected=ch.format_id,
                            png=f"first mip: crunch -> {bfmt} -> RGBA (pure-Python), flipped to top-down")
                rep.children.append(ch)
                out = (cw, ch_, rgba)
    if not isinstance(v.get("image data"), Blob) or not v["image data"].data:
        rep.unparsed.append(Blob(raw, None, f"{label}: crunched texture data ({TEXTURE_FORMATS.get(v.get('m_TextureFormat'))})"))
    return out



def _extract(rep, o, v, data_path, big, opts, uver=""):
    from .containers import convert_child
    from ..imaging import encode_png_rgba
    cls = o["class"]
    name = v.get("m_Name") if isinstance(v, dict) else None
    label = name if isinstance(name, str) and name else \
        (os.path.splitext(os.path.basename(o["container_path"]))[0] if o.get("container_path") else f"{cls}_{o['path_id']}")
    info = {}
    if cls == "TextAsset" and isinstance(v, dict) and "m_Script" in v:
        s = v["m_Script"]
        body = s.encode("utf-8") if isinstance(s, str) else s.data
        ch = convert_child(body, f"{data_path}!/{label}.txt" if isinstance(s, str) else f"{data_path}!/{label}.bytes", opts)
        info = {"kind": "TextAsset", "length": len(body), "child": len(rep.children), "detected": ch.format_id}
        rep.children.append(ch)
    elif cls == "Texture2D" and isinstance(v, dict):
        w, h, fmt = v.get("m_Width"), v.get("m_Height"), v.get("m_TextureFormat")
        info = {"kind": "Texture2D", "width": w, "height": h, "format": TEXTURE_FORMATS.get(fmt, fmt),
                "mips": v.get("m_MipCount", v.get("m_MipMap")), "complete_image_size": v.get("m_CompleteImageSize")}
        raw = v.get("image data")
        raw = raw.data if isinstance(raw, Blob) else b""
        sd = v.get("m_StreamData")
        if not raw and isinstance(sd, dict) and sd.get("size"):
            res, how = _resolve(sd.get("path"), data_path)
            info["stream"] = {"path": sd.get("path"), "offset": sd.get("offset"), "size": sd.get("size"), "resolved": how}
            if res is not None:
                raw = res[sd["offset"]:sd["offset"] + sd["size"]]
        if raw and isinstance(w, int) and isinstance(h, int) and 0 < w * h <= budget.MAX_DECODE_PIXELS and fmt in _BPP \
                and len(raw) >= w * h * _BPP[fmt]:
            rgba = _to_rgba(fmt, w, h, raw, big)
            _remember(o, w, h, rgba)
            png = encode_png_rgba(w, h, _flip(rgba, w, h))
            ch = convert_child(png, f"{data_path}!/{label}.png", opts)
            info.update(child=len(rep.children), detected=ch.format_id, png="first mip, flipped to top-down")
            rep.children.append(ch)
            if len(raw) > w * h * _BPP[fmt] and not isinstance(v.get("image data"), Blob):
                rep.unparsed.append(Blob(raw, None, f"{label}: full texture data incl. mips (streamed)"))
        elif raw and fmt in _CRUNCHED and raw[:2] == b"Hx":
            res = _crunched(rep, info, v, raw, uver, label, data_path, opts)
            if res:
                _remember(o, *res)
        elif raw and isinstance(w, int) and isinstance(h, int) and w > 0 and h > 0 and TEXTURE_FORMATS.get(fmt) in texdecode.FORMATS \
                and len(raw) >= texdecode.data_size(TEXTURE_FORMATS[fmt], w, h) and w * h <= MAX_BLOCK_DECODE_PIXELS:
            fname = TEXTURE_FORMATS[fmt]
            try:
                rgba = texdecode.decode(fname, w, h, raw)
            except ValueError as ex:      # e.g. PVRTC with a non-power-of-two block grid
                rgba = None
                info["raw_data"] = f"kept raw ({ex})"
            if rgba is not None:
                _remember(o, w, h, rgba)
                png = encode_png_rgba(w, h, _flip(rgba, w, h))
                ch = convert_child(png, f"{data_path}!/{label}.png", opts)
                info.update(child=len(rep.children), detected=ch.format_id,
                            png=f"first mip decoded from {fname} (pure-Python block decoder), flipped to top-down")
                rep.children.append(ch)
                if fname == "BC6H":
                    info["hdr"] = {"png": "half-float RGB clamped to [0, 1] x 255 (no tone mapping; like UnityPy / "
                                          "AssetStudio); exact values are in the raw block data"}
                    if w * h <= 1024 * 1024:     # second pure-Python pass over the blocks
                        lo, hi, clipped = texdecode.bc6h_range(w, h, raw)
                        info["hdr"].update(min=lo, max=hi, texels_outside_0_1=clipped)
            if not isinstance(v.get("image data"), Blob) or not v["image data"].data:
                rep.unparsed.append(Blob(raw, None, f"{label}: {fname} texture data incl. mips (streamed)"))
        elif raw:
            info["raw_data"] = "kept raw (format not decoded to PNG)"
            if TEXTURE_FORMATS.get(fmt) in texdecode.FORMATS and isinstance(w, int) and isinstance(h, int) and w * h > MAX_BLOCK_DECODE_PIXELS:
                info["raw_data"] = f"kept raw ({w}x{h} exceeds the block-decoder limit of {MAX_BLOCK_DECODE_PIXELS} pixels)"
            if not isinstance(v.get("image data"), Blob) or not v["image data"].data:
                rep.unparsed.append(Blob(raw, None, f"{label}: texture data ({TEXTURE_FORMATS.get(fmt, fmt)})"))
    elif cls == "Mesh" and isinstance(v, dict) and ("m_VertexData" in v or "m_CompressedMesh" in v or "m_Vertices" in v):
        sd, stream = v.get("m_StreamData"), None
        info = {"kind": "Mesh"}
        if isinstance(sd, dict) and sd.get("size"):
            res, how = _resolve(sd.get("path"), data_path)
            info["stream"] = {"path": sd.get("path"), "offset": sd.get("offset"), "size": sd.get("size"), "resolved": how}
            if res is not None:
                stream = res[sd["offset"]:sd["offset"] + sd["size"]]
                rep.unparsed.append(Blob(stream, None, f"{label}: vertex data (streamed from {sd.get('path')})"))
        m, obj, csv = unity_mesh.decode_mesh(v, uver, ">" if big else "<", stream, bone_names=_BONE_NAMES.get())
        info.update(m)
        _mesh_children(rep, info, label, obj, csv, data_path, opts)
        bcsv = unity_mesh.blend_shape_csv(v)
        if bcsv:
            ch = convert_child(bcsv.encode(), f"{data_path}!/{label}.blendshapes.csv", opts)
            info["blend_shapes_csv_child"] = len(rep.children)
            rep.children.append(ch)
    elif cls == "Sprite" and isinstance(v, dict):
        info = {"kind": "Sprite"}
        info.update(unity_mesh.sprite_info(v))
        rd = v.get("m_RD")
        if isinstance(rd, dict) and ("m_VertexData" in rd or "vertices" in rd):
            rdv = dict(rd)
            if "vertices" in rd and isinstance(rd["vertices"], list):   # Unity < 5.6: SpriteVertex list
                rdv["m_Vertices"] = [x.get("pos") for x in rd["vertices"] if isinstance(x, dict)]
                if rd["vertices"] and isinstance(rd["vertices"][0], dict) and isinstance(rd["vertices"][0].get("uv"), dict):
                    rdv["m_UV"] = [x.get("uv") for x in rd["vertices"]]
            rdv["m_Name"] = label
            m, obj, csv = unity_mesh.decode_mesh(rdv, uver, ">" if big else "<", None, kind="Sprite")
            info["mesh"] = m
            _mesh_children(rep, info["mesh"], label, obj, csv, data_path, opts)
    elif cls == "AudioClip" and isinstance(v, dict):
        info = {"kind": "AudioClip", "channels": v.get("m_Channels"), "frequency": v.get("m_Frequency"),
                "bits": v.get("m_BitsPerSample"), "length_s": v.get("m_Length"),
                "compression": AUDIO_FORMATS.get(v.get("m_CompressionFormat"), v.get("m_CompressionFormat"))}
        body = None
        res = v.get("m_Resource")
        if isinstance(res, dict) and res.get("m_Size"):
            src, how = _resolve(res.get("m_Source"), data_path)
            info["resource"] = {"source": res.get("m_Source"), "offset": res.get("m_Offset"), "size": res.get("m_Size"), "resolved": how}
            if src is not None:
                body = src[res["m_Offset"]:res["m_Offset"] + res["m_Size"]]
        ad = v.get("m_AudioData")
        if body is None and ad is not None:
            body = ad.data if isinstance(ad, Blob) else ad["bytes"].data if isinstance(ad, dict) and "bytes" in ad else bytes(ad) if isinstance(ad, list) else None
        if body:
            ext = ".fsb" if body[:4] == b"FSB5" else ".bin"
            ch = convert_child(body, f"{data_path}!/{label}{ext}", opts)
            info.update(child=len(rep.children), detected=ch.format_id, data_magic=body[:4].hex())
            rep.children.append(ch)
    return info


def _mesh_children(rep, info, label, obj, csv, data_path, opts):
    from .containers import convert_child
    if obj:
        ch = convert_child(obj.encode(), f"{data_path}!/{label}.obj", opts)
        info.update(child=len(rep.children), detected=ch.format_id)
        rep.children.append(ch)
    if csv:
        ch = convert_child(csv.encode(), f"{data_path}!/{label}.vertices.csv", opts)
        info["vertices_csv_child"] = len(rep.children)
        rep.children.append(ch)


def _al4(x):
    return (x + 3) & ~3


def _heur_texture(body, e, name_end):
    """Texture2D without a type tree (5.3+ layouts): m_StreamData + image data located from the end of the object,
    width/height/format found among the header ints by their relation to the image size."""
    n = len(body)
    sp = None
    for p in range(n - 4, max(name_end, n - 2048) - 1, -4):
        L, = struct.unpack_from(e + "i", body, p)
        if 0 <= L <= 1024 and _al4(p + 4 + L) == n and p - 12 >= name_end:
            path = body[p + 4:p + 4 + L]
            if all(32 <= c < 127 for c in path):
                sp = p
                break
    if sp is None:
        return None
    for back, fmt in ((12, "QI"), (8, "II")):  # StreamingInfo.offset is UInt64 since 2020.1, UInt32 before
        if sp - back >= name_end:
            r = _heur_texture_at(body, e, name_end, sp, back, fmt)
            if r:
                return r
    return None


def _heur_texture_at(body, e, name_end, sp, back, fmt):
    s_off, s_size = struct.unpack_from(e + fmt, body, sp - back)
    img_end = sp - back
    q = None
    if s_size:  # streamed: Unity leaves "image data" empty
        if img_end - 4 >= name_end and struct.unpack_from(e + "i", body, img_end - 4)[0] == 0:
            q = img_end - 4
    else:
        for c in range(name_end, img_end - 3, 4):
            cnt, = struct.unpack_from(e + "i", body, c)
            if 0 < cnt and _al4(c + 4 + cnt) == img_end:
                q = c
                break
    if q is None:
        return None
    cnt, = struct.unpack_from(e + "i", body, q)
    ints = list(struct.unpack_from(e + f"{(q - name_end) // 4}i", body, name_end))
    want = cnt or s_size
    for i in range(len(ints) - 4):
        w, h, cs = ints[i], ints[i + 1], ints[i + 2]
        if 1 <= w <= 16384 and 1 <= h <= 16384 and cs > 0 and (cs == want or want % cs == 0):
            for j in (i + 3, i + 4):
                if j + 1 < len(ints) and ints[j] in TEXTURE_FORMATS and 1 <= ints[j + 1] <= 16 \
                        and (ints[j] not in _BPP or cs >= w * h * _BPP[ints[j]]):
                    return {"m_Width": w, "m_Height": h, "m_CompleteImageSize": cs, "m_TextureFormat": ints[j], "m_MipCount": ints[j + 1],
                            "image data": Blob(body[q + 4:q + 4 + cnt], None, "image data"),
                            "m_StreamData": {"offset": s_off, "size": s_size, "path": body[sp + 4:sp + 4 + struct.unpack_from(e + "i", body, sp)[0]].decode("latin-1")},
                            "$heuristic": "no type tree: fields located by layout (StreamData/image data from the end)"}
    return None


def _heur_audio(body, e, name_end):
    """AudioClip without a type tree (Unity 5+): format fields after m_Name, m_Resource + compression at the end."""
    n = len(body)
    if n - name_end < 44:
        return None
    lt, ch, fr, bits = struct.unpack_from(e + "4i", body, name_end)
    ln, = struct.unpack_from(e + "f", body, name_end + 16)
    if not (1 <= ch <= 16 and 1000 <= fr <= 384000 and 0 <= lt <= 2):
        return None
    comp, = struct.unpack_from(e + "i", body, n - 4)
    off, size = struct.unpack_from(e + "QQ", body, n - 20)
    for p in range(n - 24, name_end + 20 - 1, -4):
        L, = struct.unpack_from(e + "i", body, p)
        if 0 <= L <= 1024 and _al4(p + 4 + L) == n - 20:
            src = body[p + 4:p + 4 + L]
            if all(32 <= c < 127 for c in src):
                return {"m_LoadType": lt, "m_Channels": ch, "m_Frequency": fr, "m_BitsPerSample": bits, "m_Length": ln,
                        "m_Resource": {"m_Source": src.decode("latin-1"), "m_Offset": off, "m_Size": size},
                        "m_CompressionFormat": comp,
                        "$heuristic": "no type tree: Unity 5+ AudioClip layout (format fields after m_Name, m_Resource at the end)"}
    return None


def _hand_decode(o, body, e, uver=""):
    """No type tree: read what is version-stable (leading m_Name of named objects; TextAsset m_Script)."""
    r = _R(body, 0, e)
    v = {}
    try:
        n = r.un("i")
        if 0 <= n <= min(1024, len(body) - 4):
            nm = r.take(n)
            if all(32 <= c < 127 or c >= 0x80 for c in nm):
                r.align()
                v["m_Name"] = nm.decode("utf-8", "replace")
                if o["class"] == "TextAsset":
                    v["m_Script"] = _string(r)
                elif o["class"] == "Texture2D":
                    h = _heur_texture(body, e, r.p)
                    if h:
                        v.update(h)
                elif o["class"] == "AudioClip" and re.match(r"([5-9]|\d{2,})\.", uver or ""):
                    h = _heur_audio(body, e, r.p)
                    if h:
                        v.update(h)
                return v, r.p
    except (ValueError, struct.error):
        pass
    return v, 0


def _pid(ref):
    return ref.get("m_PathID") if isinstance(ref, dict) and ref.get("m_FileID") == 0 and ref.get("m_PathID") else None


def _sprite_textures(decoded):
    """Same-file Texture2D path IDs referenced by Sprite render data / SpriteAtlas entries (decoded RGBA kept for them)."""
    out = set()
    for o, v in decoded:
        if not isinstance(v, dict):
            continue
        if o["class"] == "Sprite" and isinstance(v.get("m_RD"), dict):
            out.update(p for p in (_pid(v["m_RD"].get("texture")), _pid(v["m_RD"].get("alphaTexture"))) if p)
        elif o["class"] == "SpriteAtlas" and isinstance(v.get("m_RenderDataMap"), dict):
            for kv in v["m_RenderDataMap"].get("$map", []):
                if isinstance(kv, list) and len(kv) == 2 and isinstance(kv[1], dict):
                    out.update(p for p in (_pid(kv[1].get("texture")), _pid(kv[1].get("alphaTexture"))) if p)
    return out


def _sprite_images(rep, decoded, texcache, data_path, big, opts, uver):
    """Sprite -> PNG child cropped from its (atlas) texture (``unity_sprite``); SpriteAtlas -> packed sprite summary."""
    from .containers import convert_child
    from ..imaging import encode_png_rgba
    atlases, by_name = {}, {}
    for o, v in decoded:
        if o["class"] == "SpriteAtlas" and isinstance(v, dict):
            atlases[o["path_id"]] = v
            if isinstance(v.get("m_Name"), str):
                by_name.setdefault(v["m_Name"], o["path_id"])
            m = v.get("m_RenderDataMap")
            entries = m.get("$map", []) if isinstance(m, dict) else []
            info = o.setdefault("extracted", {"kind": "SpriteAtlas", "path_id": o["path_id"], "name": o.get("name")})
            info.update(tag=v.get("m_Tag"), is_variant=v.get("m_IsVariant"),
                        packed_sprites=len(v.get("m_PackedSprites") or []) if isinstance(v.get("m_PackedSprites"), list) else None,
                        sprite_names=v.get("m_PackedSpriteNamesToIndex") if isinstance(v.get("m_PackedSpriteNamesToIndex"), list) else None,
                        render_data=len(entries),
                        textures=sorted({p for kv in entries if isinstance(kv, list) and len(kv) == 2 and isinstance(kv[1], dict)
                                         for p in [_pid(kv[1].get("texture"))] if p}))
    texcache = texcache or {}
    for o, v in decoded:
        if o["class"] != "Sprite" or not isinstance(v, dict) or not isinstance(o.get("extracted"), dict):
            continue
        info = o["extracted"]
        try:
            rd, src = v.get("m_RD") if isinstance(v.get("m_RD"), dict) else {}, "m_RD"
            apid = _pid(v.get("m_SpriteAtlas"))
            if apid is None and isinstance(v.get("m_AtlasTags"), list) and v["m_AtlasTags"]:
                apid = by_name.get(v["m_AtlasTags"][0])
            if apid in atlases:
                ent = unity_sprite.atlas_entry(atlases[apid], v.get("m_RenderDataKey"))
                if ent is not None:
                    rd, src = ent, f"SpriteAtlas {atlases[apid].get('m_Name')!r} (path_id {apid})"
            tex = rd.get("texture") if isinstance(rd, dict) else None
            tpid = _pid(tex)
            if tpid is None:
                ext = isinstance(tex, dict) and tex.get("m_FileID")
                info["image_note"] = (f"not cropped: texture is in external file #{tex.get('m_FileID')}" if ext
                                      else "not cropped: no texture reference (atlas not in this file?)")
                continue
            t = texcache.get(tpid)
            if t is None:
                info["image_note"] = f"not cropped: texture path_id {tpid} not decoded / not in this file"
                continue
            mesh = None
            s = rd.get("settingsRaw")
            if isinstance(s, int) and not s >> 1 & 1 and not s >> 6 & 1 and isinstance(v.get("m_RD"), dict):
                try:
                    _, attrs, fg = unity_mesh.decode_arrays(v["m_RD"], uver, ">" if big else "<")
                    tris = [f for _, topo, fl in fg if topo == "triangles" for f in fl]
                    if attrs.get("uv0") and tris:
                        mesh = (attrs["uv0"], tris)
                except (ValueError, struct.error, KeyError, TypeError):
                    mesh = None
            w, h, rgba, notes = unity_sprite.sprite_image(t, rd, texcache.get(_pid(rd.get("alphaTexture"))), mesh)
            if not w or not h:
                info["image_note"] = "not cropped: empty texture rect"
                continue
            label = info.get("name") or f"Sprite_{o['path_id']}"
            ch = convert_child(encode_png_rgba(w, h, rgba), f"{data_path}!/{label}.sprite.png", opts)
            info["image"] = {"child": len(rep.children), "detected": ch.format_id, "size": [w, h], "texture_path_id": tpid,
                             "render_data": src, **notes}
            rep.children.append(ch)
        except Exception as ex:  # noqa: BLE001 - one bad sprite must not lose the rest
            info["image_note"] = f"not cropped: {type(ex).__name__}: {ex}"



@register
class UnitySerializedConverter:
    id = "unity_serialized"
    name = "Unity serialized file (.assets / CAB)"
    extensions = (".assets", ".sharedassets")
    description = ("SerializedFile header, types + embedded type trees, object table; every object decoded via its type "
                   "tree; TextAsset/Texture2D/AudioClip extracted as children.")

    def sniff(self, head, path):
        try:
            return 0.9 if len(head) >= 48 and parse_serialized_header(head, full=False) else 0.0
        except (struct.error, ValueError):
            return 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        sf = parse_serialized(data)
        h = sf["header"]
        big = h["big_endian"]
        e = ">" if big else "<"
        ver = h["version"]
        trees = {}
        for i, t in enumerate(sf["types"]):
            tt = t.get("type_tree")
            if tt and tt.get("nodes") and not IGNORE_TYPE_TREES:
                trees[i] = build_tree(tt["nodes"])
        objs = sf["objects"]
        covered = [(0, sf["metadata_range"][1])]
        counts = {}
        extracted = []
        decoded_n = 0
        decoded = []
        for o in objs:
            counts[o["class"]] = counts.get(o["class"], 0) + 1
            a, n = o["byte_start"], o["byte_size"]
            if a + n > len(data):
                o["error"] = "object outside the file"
                continue
            body = data[a:a + n]
            covered.append((a, a + n))
            tkey = o["type_id"] if ver >= 16 else next((i for i, t in enumerate(sf["types"]) if t["class_id"] == o["type_id"]), None)
            tree = trees.get(tkey)
            v, used = None, 0
            if tree:
                r = _R(data, a, e, a + n)
                try:
                    v = read_value(tree, r, _Ctx())
                    used = r.p - a
                    decoded_n += 1
                except (ValueError, struct.error) as ex:
                    o["decode_error"] = f"{type(ex).__name__}: {ex}"
                    used = 0
                    v = None
            else:
                v, used = _hand_decode(o, body, e, h.get("unity_version") or "")
            o["fields"] = v
            if isinstance(v, dict) and isinstance(v.get("m_Name"), str):
                o["name"] = v["m_Name"]
            if used < n:
                o["undecoded_bytes"] = n - used
                o["raw"] = Blob(body if used == 0 else body[used:], a + used,
                                "object bytes (no type tree)" if not tree and used == 0 else "object bytes not consumed")
            decoded.append((o, v))
        container = {}
        for o, v in decoded:  # AssetBundle m_Container: asset path -> PPtr (labels the objects)
            if o["class"] == "AssetBundle" and isinstance(v, dict) and isinstance(v.get("m_Container"), dict):
                for kv in v["m_Container"].get("$map", []):
                    try:
                        if isinstance(kv[0], str) and kv[1]["asset"]["m_FileID"] == 0:
                            container.setdefault(kv[1]["asset"]["m_PathID"], kv[0])
                    except (KeyError, TypeError, IndexError):
                        pass
        tok = _SPRITE_TEX.set({pid: None for pid in _sprite_textures(decoded)})
        tok_b = _BONE_NAMES.set(_avatar_names(decoded))
        try:
            for o, v in decoded:
                if o["path_id"] in container:
                    o["container_path"] = container[o["path_id"]]
                try:
                    info = _extract(rep, o, v, path, big, opts, h.get("unity_version") or "") if isinstance(v, dict) else {}
                except Exception as ex:  # noqa: BLE001
                    info = {"error": f"{type(ex).__name__}: {ex}"}
                if info:
                    info.update(path_id=o["path_id"], name=o.get("name"))
                    if o.get("container_path"):
                        info["container_path"] = o["container_path"]
                    o["extracted"] = info
                    extracted.append(info)
            texcache = _SPRITE_TEX.get()
        finally:
            _SPRITE_TEX.reset(tok)
            _BONE_NAMES.reset(tok_b)
        _sprite_images(rep, decoded, texcache, path, big, opts, h.get("unity_version") or "")
        names = {o["path_id"]: (o["class"], o.get("name")) for o in objs}
        for info in extracted:   # same-file PPtrs (sprite -> texture / atlas) get the target's class + name
            for k in ("texture", "alpha_texture", "sprite_atlas"):
                ref = info.get(k)
                if isinstance(ref, dict) and ref.get("file_id") == 0 and ref.get("path_id") in names:
                    ref["class"], ref["name"] = names[ref["path_id"]]
        covered.sort()
        pos = 0
        for a, b in covered:
            if a > pos and data[pos:a].strip(b"\0"):
                rep.unparsed.append(Blob(data[pos:a], pos, "bytes between objects"))
            pos = max(pos, b)
        if pos < len(data) and data[pos:].strip(b"\0"):
            rep.unparsed.append(Blob(data[pos:], pos, "trailing bytes"))
        if sf["object_count"] > len(objs):
            budget.note(rep, "Unity objects", MAX_OBJECTS)
        rep.data = sf
        rep.summary = {"unity_version": h.get("unity_version"), "serialized_version": ver,
                       "target_platform": h.get("target_platform"), "type_tree_enabled": h.get("type_tree_enabled"),
                       "type_count": len(sf["types"]), "objects": sf["object_count"], "objects_by_class": counts,
                       "objects_decoded_via_type_tree": decoded_n, "extracted": len(extracted),
                       "externals": [x["path"] for x in sf["externals"]], "container_paths": len(container)}
        if not trees and objs:
            rep.warn("no embedded type trees (release build): object bytes kept raw; m_Name, TextAsset and Texture2D/AudioClip "
                     "key fields (layout heuristics, marked $heuristic) decoded")
        rows = [{"path_id": o["path_id"], "class": o["class"], "class_id": o["class_id"], "offset": o["byte_start"],
                 "size": o["byte_size"], "name": o.get("name", ""), "container_path": o.get("container_path", ""),
                 "extracted": (o.get("extracted") or {}).get("detected", "")} for o in objs]
        cols = ["path_id", "class", "class_id", "offset", "size", "name", "container_path", "extracted"]
        rep.markdown_sections.append(("Objects", "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n" + "\n".join(
            "| " + " | ".join(esc(str(r_[c])) for c in cols) + " |" for r_ in rows[:2000])))
        for i, t in enumerate(sf["types"]):
            if t.get("type_tree", {}).get("nodes"):
                rep.markdown_sections.append((f"Type tree {i}: {t['class']} ({t['class_id']})",
                                              "```\n" + tree_lines(t["type_tree"]["nodes"]) + "\n```"))
