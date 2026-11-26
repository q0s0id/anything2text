"""Blender .blend files, stdlib only, driven by the file's own SDNA.

File header (pointer size, endianness, version; the classic 12-byte header and the Blender 5.x
``BLENDER17-01v0500`` header with 64-bit BHead lengths), the BHead block list (code, length, old pointer, SDNA
index, count), the DNA1 block decoded into names / types / type lengths / structs with computed field offsets, then
a structural summary: datablocks by ID code with names, objects (type, parent, loc/rot/scale, modifiers), meshes
(vertex/edge/face/loop counts), materials, scenes (frame range, fps, render size, camera), cameras, lights,
actions (F-Curve RNA paths + keyframe counts), images (filepath, packed files -> child reports), collections, node
trees, worlds, textures, brushes. Every block is kept as a raw blob (budgeted), so nothing is lost.
gzip-compressed files are inflated; zstd (Blender 3.0+, multi-frame + seek table) is decoded by the pure-Python
``a2t.zstd`` (budgeted); undecodable streams are reported and kept raw.
"""
from __future__ import annotations

import gzip
import io
import re
import struct
import zlib

from .. import budget
from ..core import Blob, Report
from ..markdown import table
from ..registry import register

MAX_BLOCKS = 2_000_000
MAX_RAW_BLOCK_BYTES = 64 << 20   # all block payloads kept as blobs (beyond: summary only + note)
MAX_LIST_WALK = 10000
MAX_STRUCT_DEPTH = 8
OB_TYPES = {0: "empty", 1: "mesh", 2: "curve", 3: "surface", 4: "text", 5: "metaball", 10: "light", 11: "camera",
            12: "speaker", 13: "light probe", 22: "grease pencil (legacy)", 25: "lattice", 26: "armature",
            27: "grease pencil", 28: "curves", 29: "point cloud", 30: "volume", 31: "grease pencil v3"}
ID_CODES = {"OB": "Object", "ME": "Mesh", "MA": "Material", "SC": "Scene", "CA": "Camera", "LA": "Light", "AC": "Action",
            "IM": "Image", "TE": "Texture", "WO": "World", "NT": "Node tree", "GR": "Collection", "BR": "Brush",
            "LI": "Library", "WM": "Window manager", "SR": "Screen", "SN": "Screen", "WS": "Workspace", "CU": "Curve", "AR": "Armature",
            "TX": "Text", "SO": "Sound", "MC": "Movie clip", "LS": "Line style", "PA": "Particle settings", "PL": "Palette",
            "PC": "Paint curve", "GD": "Grease pencil", "GP": "Grease pencil", "CF": "Cache file", "LP": "Light probe",
            "SPK": "Speaker", "SK": "Speaker", "KE": "Shape key", "MB": "Metaball", "LT": "Lattice", "VF": "Font",
            "VO": "Volume", "PT": "Point cloud", "CV": "Curves", "MSK": "Mask", "MS": "Mask", "IP": "Ipo"}
LA_TYPES = {0: "point", 1: "sun", 2: "spot", 3: "hemi", 4: "area"}
BASIC = {"char": "b", "uchar": "B", "short": "h", "ushort": "H", "int": "i", "uint": "I", "long": "i", "ulong": "I",
         "float": "f", "double": "d", "int64_t": "q", "uint64_t": "Q", "int8_t": "b", "uint8_t": "B", "int16_t": "h",
         "uint16_t": "H", "int32_t": "i", "uint32_t": "I", "bool": "?"}
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def _decompress_zstd(data):
    """-> Inflated (pure-Python a2t.zstd, budgeted); raises ZstdError on damaged data."""
    return budget.decompress_zstd(data)


class SDNA:
    def __init__(self, raw, end, psize, rep):
        self.end, self.psize = end, psize
        self.names, self.types, self.tlen, self.structs = [], [], [], []
        p = 0

        def i32():
            nonlocal p
            v = struct.unpack_from(end + "i", raw, p)[0]
            p += 4
            return v

        def strs(n):
            nonlocal p
            out = []
            for _ in range(n):
                q = raw.index(b"\0", p)
                out.append(raw[p:q].decode("latin-1"))
                p = q + 1
            return out

        def align():
            nonlocal p
            p = (p + 3) & ~3

        if raw[:8] != b"SDNANAME":
            raise ValueError("DNA1 block does not start with SDNANAME")
        p = 8
        n = i32()
        if not 0 <= n < 1_000_000:
            raise ValueError("bad name count")
        self.names = strs(n)
        align()
        if raw[p:p + 4] != b"TYPE":
            raise ValueError("TYPE marker missing")
        p += 4
        n = i32()
        if not 0 <= n < 1_000_000:
            raise ValueError("bad type count")
        self.types = strs(n)
        align()
        if raw[p:p + 4] != b"TLEN":
            raise ValueError("TLEN marker missing")
        p += 4
        self.tlen = list(struct.unpack_from(end + "%dh" % n, raw, p))
        p += 2 * n
        align()
        if raw[p:p + 4] != b"STRC":
            raise ValueError("STRC marker missing")
        p += 4
        n = i32()
        if not 0 <= n < 1_000_000:
            raise ValueError("bad struct count")
        for _ in range(n):
            t, nf = struct.unpack_from(end + "hh", raw, p)
            p += 4
            fl = struct.unpack_from(end + "%dh" % (2 * nf), raw, p)
            p += 4 * nf
            self.structs.append((t, [(fl[2 * i], fl[2 * i + 1]) for i in range(nf)]))
        self.by_type = {self.types[t]: i for i, (t, _) in enumerate(self.structs) if 0 <= t < len(self.types)}
        self._layout = {}

    @staticmethod
    def clean(name):
        m = re.match(r"[\s\*\(]*([A-Za-z0-9_]+)", name)
        return m.group(1) if m else name

    def layout(self, si):
        """-> {clean_name: (type, full_name, offset, size, is_ptr, dims)}, struct size."""
        if si in self._layout:
            return self._layout[si]
        t, fields = self.structs[si]
        out, off = {}, 0
        for ft, fn in fields:
            tname = self.types[ft] if 0 <= ft < len(self.types) else "?"
            name = self.names[fn] if 0 <= fn < len(self.names) else "?"
            dims = [int(x) for x in re.findall(r"\[(\d+)\]", name)]
            count = 1
            for d in dims:
                count *= d
            is_ptr = "*" in name
            if "(*" in name:  # function pointer, possibly array of them
                size = self.psize * count
            elif is_ptr:
                size = self.psize * count
            else:
                size = (self.tlen[ft] if 0 <= ft < len(self.tlen) else 0) * count
            out[self.clean(name)] = (tname, name, off, size, is_ptr, dims)
            off += size
        res = (out, off)
        self._layout[si] = res
        return res


class Reader:
    def __init__(self, data, blocks, sdna, end, psize, rep):
        self.data, self.blocks, self.sdna, self.end, self.psize, self.rep = data, blocks, sdna, end, psize, rep
        self.by_ptr = {}
        for b in blocks:
            if b["old"]:
                self.by_ptr.setdefault(b["old"], b)

    def block_at(self, ptr):
        return self.by_ptr.get(ptr)

    def field(self, base, si, name, default=None):
        """Read field ``name`` of struct ``si`` at file offset ``base``."""
        if si is None:
            return default
        lay, _ = self.sdna.layout(si)
        f = lay.get(name)
        if not f:
            return default
        tname, full, off, size, is_ptr, dims = f
        p = base + off
        if p + size > len(self.data):
            return default
        if is_ptr:
            fmt = "Q" if self.psize == 8 else "I"
            n = max(1, size // self.psize)
            v = struct.unpack_from(self.end + "%d%s" % (n, fmt), self.data, p)
            return v[0] if n == 1 else list(v)
        if tname in ("char", "uchar") and dims:
            raw = self.data[p:p + size]
            return raw.split(b"\0", 1)[0].decode("utf-8", "replace")
        if tname in BASIC:
            c = BASIC[tname]
            n = size // struct.calcsize(c) if struct.calcsize(c) else 0
            if n <= 0:
                return default
            v = struct.unpack_from(self.end + "%d%s" % (n, c), self.data, p)
            v = [round(x, 6) if isinstance(x, float) else x for x in v]
            return v[0] if n == 1 and not dims else v
        sub = self.sdna.by_type.get(tname)
        if sub is not None:
            return ("struct", p, sub)
        return default

    def sub(self, base, si, name):
        v = self.field(base, si, name)
        if isinstance(v, tuple) and v[0] == "struct":
            return v[1], v[2]
        return None, None

    def first(self, base, si, names, default=None):
        for n in names:
            v = self.field(base, si, n)
            if v is not None:
                return v
        return default

    def cstring_at(self, ptr, limit=4096):
        b = self.block_at(ptr)
        if not b:
            return None
        raw = self.data[b["data_off"]:b["data_off"] + min(b["len"], limit)]
        return raw.split(b"\0", 1)[0].decode("utf-8", "replace")

    def walk_list(self, base, si, lbname, item_type=None):
        """Follow a ListBase field: yields (block, struct_index) for each element."""
        lb, lbsi = self.sub(base, si, lbname)
        if lb is None:
            return
        ptr = self.field(lb, lbsi, "first")
        seen = set()
        while ptr and ptr not in seen and len(seen) < MAX_LIST_WALK:
            seen.add(ptr)
            b = self.block_at(ptr)
            if not b:
                self.rep.warn(f"{lbname}: dangling pointer {ptr:#x}")
                return
            esi = b["sdna"] if item_type is None else self.sdna.by_type.get(item_type, b["sdna"])
            yield b, esi
            ptr = self.field(b["data_off"], esi, "next")
            if ptr is None and esi is not None:  # e.g. SubsurfModifierData { ModifierData modifier; ... }
                lay, _ = self.sdna.layout(esi)
                first = next(iter(lay), None)
                o2, s2 = self.sub(b["data_off"], esi, first) if first else (None, None)
                ptr = self.field(o2, s2, "next") if o2 is not None else None

    def id_name(self, b):
        off, si = self.sub(b["data_off"], b["sdna"], "id")
        if off is None:
            return None
        v = self.field(off, si, "name")
        return v if isinstance(v, str) else None


@register
class BlendConverter:
    id = "blend"
    name = "Blender .blend file"
    extensions = (".blend", ".blend1", ".blend2")
    description = ("Header (pointer size, endianness, version), BHead block list, SDNA (structs/fields/types), datablocks by "
                   "ID code, objects (type/parent/transforms/modifiers), meshes, materials, scenes (frames/fps/resolution), "
                   "cameras/lights, actions (F-Curve paths + keyframes), images (+ packed files as children); gzip "
                   "inflated, zstd decoded (pure Python).")

    def sniff(self, head, path):
        if head[:7] == b"BLENDER":
            return 1.0
        low = path.lower()
        if low.endswith((".blend", ".blend1")) and (head[:2] == b"\x1f\x8b" or head[:4] == ZSTD_MAGIC):
            return 0.9
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        raw_in = data
        if data[:2] == b"\x1f\x8b":
            try:
                out = budget.inflate(data, wbits=31)
                if out.budget_hit:
                    budget.note(rep, "blend gzip", out.cap, kept="compressed file")
                rep.data["compression"] = {"type": "gzip", "compressed_bytes": len(data), "decompressed_bytes": len(out)}
                data = bytes(out)
            except zlib.error as e:
                rep.errors.append({"converter": self.id, "error": f"gzip: {e}"})
                rep.data["file"] = Blob(raw_in, 0, "compressed .blend")
                return rep
        elif data[:4] == ZSTD_MAGIC:
            from .. import zstd as _z
            try:
                out = _decompress_zstd(data)
            except _z.ZstdError as e:
                rep.errors.append({"converter": self.id, "error": f"zstd: {e}"})
                rep.data["file"] = Blob(raw_in, 0, "zstd-compressed .blend (undecodable)")
                return rep
            if out.budget_hit:
                budget.note(rep, "blend zstd", out.cap, kept="compressed file")
            comp = {"type": "zstd", "compressed_bytes": len(data), "decompressed_bytes": len(out), "decoder": "a2t.zstd (pure Python)"}
            try:
                fr = _z.frames(data)
                comp["frames"] = sum(1 for f in fr if f["type"] == "zstd")
                st = next((f["seek_table"] for f in fr if "seek_table" in f), None)
                if st:
                    comp["seek_table"] = {"frames": st["frames"], "checksums": st["checksums"]}
            except _z.ZstdError:
                pass
            rep.data["compression"] = comp
            data = bytes(out)
        if raw_in is not data:
            rep.data["compressed_file"] = Blob(raw_in, 0, "original compressed bytes")
        try:
            self._convert(data, rep, opts)
        except (struct.error, ValueError, IndexError) as e:
            rep.errors.append({"converter": self.id, "error": f"{type(e).__name__}: {e}"})
            if "file" not in rep.data:
                rep.data["file"] = Blob(data, 0, "decompressed .blend" if raw_in is not data else ".blend")
        return rep

    # ------------------------------------------------------------------ parse
    def _convert(self, data, rep, opts):
        if data[:7] != b"BLENDER":
            raise ValueError("no BLENDER magic")
        if data[7:9].isdigit() and data[9:10] == b"-":  # Blender 5.x: BLENDER17-01v0500
            hsize = int(data[7:9])
            fmtver = int(data[10:12])
            end = "<" if data[12:13] == b"v" else ">"
            ver = data[13:hsize].decode("ascii", "replace")
            psize, large = 8, True
            hdr = {"header_size": hsize, "file_format_version": fmtver, "pointer_size": 8,
                   "endianness": "little" if end == "<" else "big", "version": ver,
                   "version_str": f"{int(ver[:2])}.{int(ver[2:])}" if ver.isdigit() and len(ver) == 4 else ver}
        else:
            hsize = 12
            psize = 8 if data[7:8] == b"-" else 4
            end = "<" if data[8:9] == b"v" else ">"
            ver = data[9:12].decode("ascii", "replace")
            large = False
            hdr = {"header_size": 12, "pointer_size": psize, "endianness": "little" if end == "<" else "big", "version": ver,
                   "version_str": f"{int(ver) // 100}.{int(ver) % 100}" if ver.isdigit() else ver}
        rep.data["header"] = hdr
        blocks = []
        p = hsize
        bh_size = 32 if large else 16 + psize
        sdna = None
        endb = False
        while p + 4 <= len(data):
            code = data[p:p + 4]
            if code == b"ENDB":
                endb = True
                p += 4 if len(data) - p < bh_size else bh_size
                break
            if p + bh_size > len(data):
                rep.warn(f"truncated BHead at {p}")
                break
            if large:
                c, sn, old, ln, nr = struct.unpack_from(end + "4siQqq", data, p)
            else:
                c, ln = struct.unpack_from(end + "4si", data, p)
                old = struct.unpack_from(end + ("Q" if psize == 8 else "I"), data, p + 8)[0]
                sn, nr = struct.unpack_from(end + "ii", data, p + 8 + psize)
            if ln < 0 or p + bh_size + ln > len(data):
                rep.warn(f"block {c!r} at {p}: length {ln} runs past the end of the file")
                break
            cs = c.rstrip(b"\0").decode("latin-1", "replace")
            blocks.append({"index": len(blocks), "code": cs, "offset": p, "len": ln, "old": old, "sdna": sn, "nr": nr,
                           "data_off": p + bh_size})
            if c == b"DNA1":
                try:
                    sdna = SDNA(data[p + bh_size:p + bh_size + ln], end, psize, rep)
                except (ValueError, struct.error, IndexError) as e:
                    rep.errors.append({"converter": self.id, "error": f"SDNA decode failed: {e}"})
            p += bh_size + ln
            if len(blocks) >= MAX_BLOCKS:
                budget.note(rep, "blend blocks", MAX_BLOCKS)
                break
        if not endb:
            rep.warn("no ENDB block (truncated file?)")
        if p < len(data):
            rep.unparsed.append(Blob(data[p:], p, "bytes after ENDB / unparsed"))
        hdr["blocks"] = len(blocks)
        rep.data["sdna"] = None
        S = {"version": hdr["version_str"], "pointer_size": psize, "endianness": hdr["endianness"], "blocks": len(blocks)}
        if sdna:
            for b in blocks:
                if not 0 <= b["sdna"] < len(sdna.structs):
                    b["sdna"] = None
            def _t(i, lst):
                return lst[i] if 0 <= i < len(lst) else f"<bad index {i}>"
            rep.data["sdna"] = {"names": len(sdna.names), "types": len(sdna.types), "structs": len(sdna.structs),
                                "struct_list": [{"type": _t(t, sdna.types), "size": _t(t, sdna.tlen), "fields": [
                                    f"{_t(ft, sdna.types)} {_t(fn, sdna.names)}" for ft, fn in fl]} for t, fl in sdna.structs]}
            for b in blocks:
                if b["sdna"] is not None and not 0 <= sdna.structs[b["sdna"]][0] < len(sdna.types):
                    b["sdna"] = None
                if b["sdna"] == 0 and b["code"] in ("DATA", "REND", "TEST", "USER"):
                    b["struct"] = "(raw data / struct 0)"
                elif b["sdna"] is not None:
                    st = sdna.types[sdna.structs[b["sdna"]][0]]
                    b["struct"] = st
                    if b["sdna"] and sdna.tlen[sdna.structs[b["sdna"]][0]] * max(b["nr"], 0) > b["len"] and b["code"] != "DNA1":
                        rep.warn(f"block {b['index']} {b['code']}: {b['nr']} x {st} larger than block ({b['len']} bytes)")
            try:
                self._summarise(data, blocks, sdna, end, psize, rep, opts, S)
            except (TypeError, ValueError, KeyError, IndexError, AttributeError, struct.error, RecursionError) as e:
                rep.warn(f"SDNA-driven summary stopped ({type(e).__name__}: {e}); blocks kept raw")
        else:
            rep.warn("no SDNA (DNA1 block) decoded: blocks listed but not interpreted")
        kept = 0
        for b in blocks:
            if kept + b["len"] <= MAX_RAW_BLOCK_BYTES:
                b["raw"] = Blob(data[b["data_off"]:b["data_off"] + b["len"]], b["data_off"], f"{b['code']} block {b['index']}")
                kept += b["len"]
        if kept < sum(b["len"] for b in blocks):
            budget.note(rep, "blend raw block payloads", MAX_RAW_BLOCK_BYTES, kept="first blocks only; full file blob below")
            rep.data["file"] = Blob(data, 0, "full .blend")
        rep.data["blocks"] = [{k: (hex(v) if k == "old" else v) for k, v in b.items() if k != "data_off"} for b in blocks]
        rep.summary.update(S)
        self._md(rep, opts)

    def _summarise(self, data, blocks, sdna, end, psize, rep, opts, S):
        R = Reader(data, blocks, sdna, end, psize, rep)
        ids = {}
        ptr_name = {}
        for b in blocks:
            if len(b["code"]) == 2 and b["sdna"] is not None:
                name = R.id_name(b)
                if name is None:
                    continue
                ids.setdefault(b["code"], []).append({"name": name[2:], "code": b["code"], "struct": b.get("struct"), "block": b["index"]})
                b["id_name"] = name
                ptr_name[b["old"]] = name[2:]
        rep.data["datablocks"] = {f"{k} ({ID_CODES.get(k, '?')})": [x["name"] for x in v] for k, v in sorted(ids.items())}
        S["datablocks"] = {ID_CODES.get(k, k): len(v) for k, v in sorted(ids.items())}
        G = next((b for b in blocks if b["code"] == "GLOB" and b["sdna"] is not None), None)
        if G:
            g = {"filename": R.field(G["data_off"], G["sdna"], "filename"),
                 "subversion": R.field(G["data_off"], G["sdna"], "subversion"),
                 "minversion": R.field(G["data_off"], G["sdna"], "minversion"),
                 "build_hash": R.field(G["data_off"], G["sdna"], "build_hash")}
            rep.data["global"] = {k: v for k, v in g.items() if v is not None}
            cs = R.field(G["data_off"], G["sdna"], "curscene")
            if cs:
                rep.data["global"]["current_scene"] = ptr_name.get(cs)
        objs, meshes, mats, scenes, cams, lights, acts, imgs = [], [], [], [], [], [], [], []
        for b in blocks:
            si, o = b["sdna"], b["data_off"]
            if si is None or "id_name" not in b:
                continue
            try:
                self._datablock(R, b, si, o, sdna, end, psize, ptr_name, rep, opts, objs, meshes, mats, scenes, cams, lights, acts, imgs)
            except (TypeError, ValueError, KeyError, IndexError, AttributeError, struct.error) as e:
                rep.warn(f"block {b['index']} {b['code']} {b['id_name'][2:]!r}: not interpreted ({type(e).__name__}: {e}); kept raw")
        self._finish(R, rep, ids, objs, meshes, mats, scenes, cams, lights, acts, imgs, S)

    def _datablock(self, R, b, si, o, sdna, end, psize, ptr_name, rep, opts, objs, meshes, mats, scenes, cams, lights, acts, imgs):
        data = R.data
        if True:
            c = b["code"]
            nm = str(b["id_name"])[2:]
            if c == "OB":
                ot = R.field(o, si, "type")
                par = R.field(o, si, "parent")
                ob = {"name": nm, "type": OB_TYPES.get(ot, ot), "data": ptr_name.get(R.field(o, si, "data")),
                      "parent": ptr_name.get(par) if par else None,
                      "location": R.field(o, si, "loc"), "rotation_euler": R.field(o, si, "rot"),
                      "rotation_mode": R.field(o, si, "rotmode"), "scale": R.first(o, si, ("size", "scale"))}
                mods = []
                for mb, msi in R.walk_list(o, si, "modifiers"):
                    mo, msi2 = R.sub(mb["data_off"], msi, "modifier")
                    if mo is None:
                        mo, msi2 = mb["data_off"], sdna.by_type.get("ModifierData")
                    mods.append({"name": R.field(mo, msi2, "name"), "type_code": R.field(mo, msi2, "type"),
                                 "struct": mb.get("struct"), "show_viewport": bool((R.field(mo, msi2, "mode") or 0) & 1),
                                 "show_render": bool((R.field(mo, msi2, "mode") or 0) & 2)})
                if mods:
                    ob["modifiers"] = mods
                mp = R.field(o, si, "mat")
                if isinstance(mp, int) and mp:
                    mb = R.block_at(mp)
                    if mb:
                        n = max(0, min(R.field(o, si, "totcol") or 0, mb["len"] // psize))
                        ob["materials"] = [ptr_name.get(x) for x in struct.unpack_from(end + ("Q" if psize == 8 else "I") * n, data, mb["data_off"])]
                objs.append(ob)
            elif c == "ME":
                m = {"name": nm,
                     "vertices": R.first(o, si, ("totvert", "verts_num")),
                     "edges": R.first(o, si, ("totedge", "edges_num")),
                     "faces": R.first(o, si, ("totpoly", "faces_num")),
                     "loops": R.first(o, si, ("totloop", "corners_num")),
                     "legacy_tessfaces": R.field(o, si, "totface")}
                mp = R.field(o, si, "mat")
                if isinstance(mp, int) and mp and R.block_at(mp):
                    mb = R.block_at(mp)
                    n = max(0, min(R.field(o, si, "totcol") or 0, mb["len"] // psize))
                    m["materials"] = [ptr_name.get(x) for x in struct.unpack_from(end + ("Q" if psize == 8 else "I") * n, data, mb["data_off"])]
                meshes.append({k: v for k, v in m.items() if v is not None})
            elif c == "MA":
                mats.append({"name": nm, "color": [R.field(o, si, k) for k in ("r", "g", "b", "a")],
                             "metallic": R.field(o, si, "metallic"), "roughness": R.field(o, si, "roughness"),
                             "use_nodes": R.field(o, si, "use_nodes"), "node_tree": bool(R.field(o, si, "nodetree"))})
            elif c == "SC":
                ro, rsi = R.sub(o, si, "r")
                sc = {"name": nm, "camera": ptr_name.get(R.field(o, si, "camera")), "world": ptr_name.get(R.field(o, si, "world"))}
                if ro is not None:
                    fps, base = R.field(ro, rsi, "frs_sec"), R.field(ro, rsi, "frs_sec_base")
                    sc.update({"frame_start": R.field(ro, rsi, "sfra"), "frame_end": R.field(ro, rsi, "efra"),
                               "frame_current": R.field(ro, rsi, "cfra"),
                               "fps": round(fps / base, 3) if fps and base else fps,
                               "resolution": f"{R.field(ro, rsi, 'xsch')}x{R.field(ro, rsi, 'ysch')}",
                               "resolution_percent": R.field(ro, rsi, "size"),
                               "render_engine": R.field(ro, rsi, "engine")})
                scenes.append({k: v for k, v in sc.items() if v is not None})
            elif c == "CA":
                cams.append({"name": nm, "type": {0: "perspective", 1: "orthographic", 2: "panoramic"}.get(R.field(o, si, "type"), R.field(o, si, "type")),
                             "lens_mm": R.field(o, si, "lens"), "ortho_scale": R.field(o, si, "ortho_scale"),
                             "clip": [R.field(o, si, "clip_start"), R.field(o, si, "clip_end")],
                             "sensor_x": R.field(o, si, "sensor_x")})
            elif c == "LA":
                lights.append({"name": nm, "type": LA_TYPES.get(R.field(o, si, "type"), R.field(o, si, "type")),
                               "color": [R.field(o, si, k) for k in ("r", "g", "b")], "energy": R.field(o, si, "energy")})
            elif c == "AC":
                def _fc(fo, fsi):
                    f = {"rna_path": R.cstring_at(R.field(fo, fsi, "rna_path") or 0),
                         "array_index": R.field(fo, fsi, "array_index"),
                         "keyframes": R.field(fo, fsi, "totvert")}
                    keys = self._keys(R, fo, fsi)
                    if keys:
                        f["keys"] = keys
                    return f
                fcs = [_fc(fb["data_off"], fsi) for fb, fsi in R.walk_list(o, si, "curves", "FCurve")]
                ac = {"name": nm, "fcurves": fcs, "fcurve_count": len(fcs)}
                if R.field(o, si, "layer_array") or R.field(o, si, "slot_array"):
                    ac.update(self._layered(R, o, si, _fc))
                    if ac.get("channelbags"):
                        # the legacy ``curves`` list Blender 4.4+ also writes holds only the first slot's F-Curves
                        ac["legacy_fcurve_count"] = len(fcs)
                        ac["fcurves"] = [dict(f, slot=cb.get("slot")) for cb in ac["channelbags"] for f in cb["fcurves"]]
                        ac["fcurve_count"] = len(ac["fcurves"])
                acts.append(ac)
            elif c == "IM":
                im = {"name": nm, "filepath": R.first(o, si, ("filepath", "name")), "source": R.field(o, si, "source"),
                      "packed": []}
                pfs = []
                pf = R.field(o, si, "packedfile")
                if pf:
                    pfs.append((pf, None))
                for pb, psi in R.walk_list(o, si, "packedfiles", "ImagePackedFile"):
                    pfs.append((R.field(pb["data_off"], psi, "packedfile"), R.field(pb["data_off"], psi, "filepath")))
                for pptr, fp in pfs:
                    self._packed(R, pptr, fp or im["filepath"] or nm, im, rep, opts)
                imgs.append(im)
    def _finish(self, R, rep, ids, objs, meshes, mats, scenes, cams, lights, acts, imgs, S):
        rep.data.update({"objects": objs, "meshes": meshes, "materials": mats, "scenes": scenes, "cameras": cams,
                         "lights": lights, "actions": acts, "images": imgs})
        for code, key in (("GR", "collections"), ("NT", "node_trees"), ("WO", "worlds"), ("TE", "textures"), ("BR", "brushes")):
            if code in ids:
                rep.data[key] = [x["name"] for x in ids[code]]
        if scenes:
            S["scene"] = {k: scenes[0].get(k) for k in ("name", "frame_start", "frame_end", "fps", "resolution")}
        S.update({"objects": len(objs), "meshes": len(meshes), "actions": len(acts), "images": len(imgs),
                  "packed_files": sum(len(i["packed"]) for i in imgs)})

    @staticmethod
    def _ptrs(R, ptr, n, limit=4096):
        """Array of ``n`` pointers stored in the block at ``ptr``."""
        b = R.block_at(ptr) if ptr else None
        if not b or not isinstance(n, int) or n <= 0:
            return []
        n = min(n, b["len"] // R.psize, limit)
        return list(struct.unpack_from(R.end + ("Q" if R.psize == 8 else "I") * n, R.data, b["data_off"]))

    def _layered(self, R, o, si, fc):
        """Blender 4.4+ layered action: slots, layers/strips, channelbags (F-Curves per slot)."""
        by = R.sdna.by_type
        out = {"layered_action": True}
        slots, handle_name = [], {}
        ssi = by.get("ActionSlot")
        for p in self._ptrs(R, R.field(o, si, "slot_array"), R.field(o, si, "slot_array_num")):
            b = R.block_at(p)
            if not b or ssi is None:
                continue
            ident = R.field(b["data_off"], ssi, "name") or R.field(b["data_off"], ssi, "identifier")
            h = R.field(b["data_off"], ssi, "handle")
            sl = {"identifier": ident, "id_type": ID_CODES.get((ident or "")[:2], (ident or "")[:2]) if ident else None,
                  "display_name": ident[2:] if ident else None, "handle": h}
            slots.append(sl)
            handle_name[h] = ident
        out["slots"] = slots
        layers = []
        lsi, stsi = by.get("ActionLayer"), by.get("ActionStrip")
        for p in self._ptrs(R, R.field(o, si, "layer_array"), R.field(o, si, "layer_array_num")):
            b = R.block_at(p)
            if not b or lsi is None:
                continue
            lo = b["data_off"]
            strips = []
            for sp in self._ptrs(R, R.field(lo, lsi, "strip_array"), R.field(lo, lsi, "strip_array_num")):
                sb = R.block_at(sp)
                if sb and stsi is not None:
                    so = sb["data_off"]
                    strips.append({"type": {0: "keyframe"}.get(R.field(so, stsi, "strip_type"), R.field(so, stsi, "strip_type")),
                                   "data_index": R.field(so, stsi, "data_index"),
                                   "frame_start": R.field(so, stsi, "frame_start"), "frame_end": R.field(so, stsi, "frame_end"),
                                   "frame_offset": R.field(so, stsi, "frame_offset")})
            layers.append({"name": R.field(lo, lsi, "name"), "influence": R.field(lo, lsi, "influence"),
                           "mix_mode": R.field(lo, lsi, "layer_mix_mode"), "strips": strips})
        out["layers"] = layers
        bags = []
        kdsi = by.get("ActionStripKeyframeData")
        cbsi = by.get("ActionChannelBag") or by.get("ActionChannelbag")
        fsi = by.get("FCurve")
        for kd_i, p in enumerate(self._ptrs(R, R.field(o, si, "strip_keyframe_data_array"), R.field(o, si, "strip_keyframe_data_array_num"))):
            b = R.block_at(p)
            if not b or kdsi is None or cbsi is None:
                continue
            for cp in self._ptrs(R, R.field(b["data_off"], kdsi, "channelbag_array"), R.field(b["data_off"], kdsi, "channelbag_array_num")):
                cb = R.block_at(cp)
                if not cb:
                    continue
                co = cb["data_off"]
                h = R.field(co, cbsi, "slot_handle")
                fl = []
                for fp in self._ptrs(R, R.field(co, cbsi, "fcurve_array"), R.field(co, cbsi, "fcurve_array_num")):
                    fbk = R.block_at(fp)
                    if fbk and fsi is not None:
                        fl.append(fc(fbk["data_off"], fsi))
                bags.append({"strip_data": kd_i, "slot_handle": h, "slot": handle_name.get(h), "fcurves": fl})
        out["channelbags"] = bags
        return out

    def _keys(self, R, fo, fsi):
        bp = R.field(fo, fsi, "bezt")
        n = R.field(fo, fsi, "totvert") or 0
        bb = R.block_at(bp) if bp else None
        si = R.sdna.by_type.get("BezTriple")
        if not bb or si is None:
            return None
        lay, sz = R.sdna.layout(si)
        out = []
        for i in range(min(n, 64, bb["len"] // max(sz, 1))):
            v = R.field(bb["data_off"] + i * sz, si, "vec")
            if isinstance(v, list) and len(v) >= 6:
                out.append([v[3], v[4]])
        return out

    def _packed(self, R, pptr, name, im, rep, opts):
        pb = R.block_at(pptr) if pptr else None
        si = R.sdna.by_type.get("PackedFile")
        if not pb or si is None:
            return
        size = R.field(pb["data_off"], si, "size")
        dptr = R.field(pb["data_off"], si, "data")
        db = R.block_at(dptr) if dptr else None
        rec = {"name": name, "size": size, "found": bool(db)}
        if db and size is not None:
            raw = R.data[db["data_off"]:db["data_off"] + min(size, db["len"])]
            from .containers import convert_child
            base = name.replace("\\", "/").rsplit("/", 1)[-1] or "packed"
            rep.children.append(convert_child(raw, base, opts))
            rec["child_format"] = rep.children[-1].format_id
        im["packed"].append(rec)

    def _md(self, rep, opts):
        d = rep.data
        for key, title in (("objects", "Objects"), ("meshes", "Meshes"), ("materials", "Materials"), ("scenes", "Scenes"),
                           ("cameras", "Cameras"), ("lights", "Lights"), ("images", "Images")):
            if d.get(key):
                rows = [{k: (", ".join(f"{m['name']}" for m in v) if k == "modifiers" else v) for k, v in x.items()} for x in d[key]]
                rep.markdown_sections.append((title, table(rows, opts)))
        if d.get("actions"):
            rows = [{"action": a["name"], "rna_path": f["rna_path"], "index": f["array_index"], "keyframes": f["keyframes"]}
                    for a in d["actions"] for f in a["fcurves"]]
            rep.markdown_sections.append(("Actions (F-Curves)", table(rows, opts)))
        from collections import Counter
        cnt = Counter(b["code"] for b in d.get("blocks", []))
        rep.markdown_sections.append(("Block codes", table([{"code": k, "blocks": v} for k, v in cnt.most_common()], opts)))
