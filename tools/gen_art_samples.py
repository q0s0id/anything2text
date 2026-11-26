#!/usr/bin/env python3
"""Synthetic samples for the Aseprite and Blender converters (stdlib only).

Aseprite: written to the documented chunk layout (aseprite/docs/ase-file-specs.md).
Blender: Blender is not installed on the box, so this writes a *minimal valid SDNA file*: a real DNA1 block
(NAME/TYPE/TLEN/STRC) with a subset of Blender's structs using Blender's DNA field names, BHead blocks with old
pointers, ID datablocks (OB/ME/MA/SC/CA/LA/AC/IM/GR/NT/WO), ListBase-linked modifiers + F-Curves, a packed PNG.
Real .blend files still need a cross-check (see PROGRESS.md).
Usage: gen_art_samples.py [outdir]  (default tests/samples)
"""
import gzip
import os
import struct
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ------------------------------------------------------------------ aseprite
def s_(t):
    b = t.encode()
    return struct.pack("<H", len(b)) + b


def chunk(t, body):
    return struct.pack("<IH", 6 + len(body), t) + body


def frame(dur, chunks):
    body = b"".join(chunks)
    return struct.pack("<IHHHHI", 16 + len(body), 0xF1FA, len(chunks), dur, 0, len(chunks)) + body


def layer(name, flags=1, ltype=0, level=0, blend=0, op=255, tileset=None):
    b = struct.pack("<HHHHHHB3x", flags, ltype, level, 0, 0, blend, op) + s_(name)
    if ltype == 2:
        b += struct.pack("<I", tileset)
    return chunk(0x2004, b)


def cel(li, x, y, op, ctype, payload, z=0):
    return chunk(0x2005, struct.pack("<HhhBHh5x", li, x, y, op, ctype, z) + payload)


def ase_header(nframes, w, h, depth, ncolors, tindex=0):
    return struct.pack("<HHHHHIH8xB3xHBBhhHH", 0xA5E0, nframes, w, h, depth, 1, 100, tindex, ncolors, 1, 1, 0, 0, 16, 16) + b"\0" * 84


def user_data(text=None, color=None):
    f = (1 if text is not None else 0) | (2 if color else 0)
    b = struct.pack("<I", f)
    if text is not None:
        b += s_(text)
    if color:
        b += bytes(color)
    return chunk(0x2020, b)


def make_aseprite():
    W, H = 16, 12
    pal = [(0, 0, 0, 0), (20, 20, 20, 255), (240, 200, 40, 255), (40, 120, 220, 255)]
    pal_chunk = chunk(0x2019, struct.pack("<III8x", len(pal), 0, len(pal) - 1) + b"".join(
        struct.pack("<H", 1 if i == 2 else 0) + bytes(c) + (s_("gold") if i == 2 else b"") for i, c in enumerate(pal)))
    bg = bytes((30, 30, 60, 255)) * (W * H)
    sq = b"".join(bytes((240, 200, 40, 255)) if 1 <= x <= 6 and 1 <= y <= 6 else bytes(4) for y in range(8) for x in range(8))
    sq2 = b"".join(bytes((40, 120, 220, 255)) if (x + y) % 2 else bytes(4) for y in range(4) for x in range(4))
    tiles = bytes(4 * 4 * 4) + bytes((255, 0, 0, 255)) * 16  # 2 tiles 4x4, tile 0 empty
    tilemap = struct.pack("<4I", 1, 0, 1 | 0x20000000, 1)
    f0 = [
        chunk(0x2007, struct.pack("<HHi8x", 1, 0, 0)),
        pal_chunk,
        user_data("sprite note", (1, 2, 3, 255)),
        chunk(0x2023, struct.pack("<IIIHHh14x", 0, 2 | 4, 2, 4, 4, 1) + s_("tiles") + struct.pack("<I", len(zlib.compress(tiles))) + zlib.compress(tiles)),
        layer("Background", flags=1 | 8),
        layer("Character", ltype=1, flags=1),
        user_data("group data"),
        layer("Body", level=1, blend=1, op=200),
        layer("Hidden", level=1, flags=0),
        layer("Map", ltype=2, tileset=0),
        layer("Ref", flags=1 | 64),
        cel(0, 0, 0, 255, 2, struct.pack("<HH", W, H) + zlib.compress(bg)),
        cel(2, 3, 2, 255, 2, struct.pack("<HH", 8, 8) + zlib.compress(sq)),
        user_data("body cel"),
        chunk(0x2006, struct.pack("<Iiiii16x", 1, 3 << 16, 2 << 16, 8 << 16, 8 << 16)),
        cel(3, 0, 0, 128, 0, struct.pack("<HH", 4, 4) + sq2),
        cel(4, 0, 0, 255, 3, struct.pack("<HHHIIII10x", 2, 2, 32, 0x1FFFFFFF, 0x80000000, 0x40000000, 0x20000000) + zlib.compress(tilemap)),
        chunk(0x2018, struct.pack("<H8x", 2) + struct.pack("<HHBH6x3sx", 0, 1, 2, 3, b"\xff\0\0") + s_("walk")
              + struct.pack("<HHBH6x3sx", 2, 2, 0, 0, b"\0\xff\0") + s_("idle")),
        user_data("walk cycle"),
        user_data("idle pose"),
        chunk(0x2022, struct.pack("<III", 1, 3, 0) + s_("button") + struct.pack("<IiiII", 0, 1, 1, 10, 8) + struct.pack("<iiII", 2, 2, 6, 4) + struct.pack("<ii", 5, 4)),
        chunk(0x7777, b"future-chunk"),
    ]
    f1 = [cel(0, 0, 0, 255, 1, struct.pack("<H", 0)), cel(2, 5, 2, 255, 2, struct.pack("<HH", 8, 8) + zlib.compress(sq))]
    f2 = [cel(0, 0, 0, 255, 1, struct.pack("<H", 0)), cel(2, 7, 3, 255, 1, struct.pack("<H", 1))]
    body = frame(100, f0) + frame(120, f1) + frame(250, f2)
    hdr = ase_header(3, W, H, 32, len(pal))
    return struct.pack("<I", 4 + len(hdr) + len(body)) + hdr + body


def make_ase_indexed():
    W, H = 8, 8
    old_pal = chunk(0x0004, struct.pack("<HBB", 1, 0, 4) + bytes((0, 0, 0, 255, 255, 255, 255, 0, 0, 0, 0, 255)))
    px = bytes(((x + y) % 4) for y in range(H) for x in range(W))
    f0 = [old_pal, layer("Pixels"), cel(0, 0, 0, 255, 2, struct.pack("<HH", W, H) + zlib.compress(px))]
    body = frame(80, f0) + frame(80, [cel(0, 1, 0, 255, 1, struct.pack("<H", 0))])
    hdr = ase_header(2, W, H, 8, 4, tindex=0)
    return struct.pack("<I", 4 + len(hdr) + len(body)) + hdr + body


# ------------------------------------------------------------------ blender
# struct name -> [(type, field name)]; field names follow Blender's DNA (makesdna) spelling
STRUCTS = [
    ("ListBase", [("void", "*first"), ("void", "*last")]),
    ("ID", [("void", "*next"), ("void", "*prev"), ("ID", "*newid"), ("Library", "*lib"), ("char", "name[66]"), ("short", "flag"),
            ("int", "tag"), ("int", "us")]),
    ("Library", [("ID", "id"), ("char", "filepath[1024]")]),
    ("FileGlobal", [("char", "subvstr[4]"), ("short", "subversion"), ("short", "minversion"), ("short", "minsubversion"),
                    ("short", "displaymode"), ("Scene", "*curscene"), ("int", "fileflags"), ("int", "globalf"),
                    ("uint64_t", "build_commit_timestamp"), ("char", "build_hash[16]"), ("char", "filename[1024]")]),
    ("ModifierData", [("ModifierData", "*next"), ("ModifierData", "*prev"), ("int", "type"), ("int", "mode"), ("char", "name[64]")]),
    ("SubsurfModifierData", [("ModifierData", "modifier"), ("short", "subdivType"), ("short", "levels"), ("short", "renderLevels"), ("short", "flags")]),
    ("MirrorModifierData", [("ModifierData", "modifier"), ("short", "axis"), ("short", "flag"), ("float", "tolerance"), ("Object", "*mirror_ob")]),
    ("Object", [("ID", "id"), ("AnimData", "*adt"), ("short", "type"), ("short", "partype"), ("Object", "*parent"), ("void", "*data"),
                ("Material", "**mat"), ("short", "totcol"), ("short", "rotmode"), ("float", "loc[3]"), ("float", "rot[3]"),
                ("float", "size[3]"), ("float", "quat[4]"), ("ListBase", "modifiers"), ("void", "(*func)()")]),
    ("Mesh", [("ID", "id"), ("Material", "**mat"), ("int", "totvert"), ("int", "totedge"), ("int", "totpoly"), ("int", "totloop"),
              ("int", "totface"), ("short", "totcol"), ("short", "pad")]),
    ("Material", [("ID", "id"), ("float", "r"), ("float", "g"), ("float", "b"), ("float", "a"), ("float", "metallic"),
                  ("float", "roughness"), ("bNodeTree", "*nodetree"), ("char", "use_nodes"), ("char", "pad[7]")]),
    ("RenderData", [("int", "cfra"), ("int", "sfra"), ("int", "efra"), ("short", "frs_sec"), ("short", "size"), ("float", "frs_sec_base"),
                    ("int", "xsch"), ("int", "ysch"), ("char", "engine[32]")]),
    ("Scene", [("ID", "id"), ("Object", "*camera"), ("World", "*world"), ("RenderData", "r")]),
    ("Camera", [("ID", "id"), ("char", "type"), ("char", "pad[3]"), ("float", "lens"), ("float", "ortho_scale"), ("float", "clip_start"),
                ("float", "clip_end"), ("float", "sensor_x")]),
    ("Light", [("ID", "id"), ("short", "type"), ("short", "flag"), ("float", "r"), ("float", "g"), ("float", "b"), ("float", "energy")]),
    ("BezTriple", [("float", "vec[3][3]"), ("float", "tilt"), ("char", "ipo"), ("char", "pad[3]")]),
    ("FCurve", [("FCurve", "*next"), ("FCurve", "*prev"), ("bActionGroup", "*grp"), ("BezTriple", "*bezt"), ("char", "*rna_path"),
                ("int", "array_index"), ("int", "totvert")]),
    ("bAction", [("ID", "id"), ("ListBase", "curves"), ("ListBase", "groups"), ("int", "flag"), ("int", "idroot")]),
    ("PackedFile", [("int", "size"), ("int", "seek"), ("void", "*data")]),
    ("ImagePackedFile", [("ImagePackedFile", "*next"), ("ImagePackedFile", "*prev"), ("PackedFile", "*packedfile"),
                         ("char", "filepath[1024]")]),
    ("Image", [("ID", "id"), ("char", "filepath[1024]"), ("PackedFile", "*packedfile"), ("ListBase", "packedfiles"), ("short", "source"),
               ("short", "type")]),
    ("Collection", [("ID", "id"), ("ListBase", "gobject")]),
    ("bNodeTree", [("ID", "id"), ("char", "idname[64]")]),
    ("World", [("ID", "id"), ("float", "horr"), ("float", "horg"), ("float", "horb")]),
]
BASIC = {"char": 1, "uchar": 1, "short": 2, "ushort": 2, "int": 4, "float": 4, "double": 8, "uint64_t": 8, "void": 0}
FMT = {"char": "b", "short": "h", "int": "i", "float": "f", "uint64_t": "Q", "double": "d"}


class BlendWriter:
    def __init__(self, psize=8, end="<", large=False):
        self.psize, self.end, self.large = psize, end, large
        self.types = list(BASIC) + ["AnimData", "bActionGroup"] + [n for n, _ in STRUCTS]
        self.types = list(dict.fromkeys(self.types))
        self.sizes = {t: BASIC.get(t, 0) for t in self.types}
        self.layout = {}
        for name, fields in STRUCTS:
            off, lay = 0, {}
            for t, fn in fields:
                import re
                dims = [int(x) for x in re.findall(r"\[(\d+)\]", fn)]
                n = 1
                for d in dims:
                    n *= d
                sz = psize * n if "*" in fn else self.sizes[t] * n
                clean = re.match(r"[\*\(]*(\w+)", fn).group(1)
                lay[clean] = (t, fn, off, n)
                off += sz
            self.sizes[name] = off
            self.layout[name] = lay
        self.blocks = []
        self.next_ptr = 0x10000

    def ptr(self):
        self.next_ptr += 0x100
        return self.next_ptr

    def struct(self, name, **vals):
        buf = bytearray(self.sizes[name])
        self._fill(buf, 0, name, vals)
        return buf

    def _fill(self, buf, base, name, vals):
        for k, v in vals.items():
            t, fn, off, n = self.layout[name][k]
            p = base + off
            if "*" in fn:
                struct.pack_into(self.end + ("Q" if self.psize == 8 else "I"), buf, p, v)
            elif t in self.layout:
                self._fill(buf, p, t, v)
            elif t == "char" and isinstance(v, str):
                b = v.encode()[:n - 1]
                buf[p:p + len(b)] = b
            else:
                vs = v if isinstance(v, (list, tuple)) else [v]
                struct.pack_into(self.end + "%d%s" % (len(vs), FMT[t]), buf, p, *vs)

    def add(self, code, sname, payload, old=None, nr=1):
        old = old if old is not None else self.ptr()
        si = [n for n, _ in STRUCTS].index(sname) if sname else 0
        self.blocks.append((code, bytes(payload), old, si, nr))
        return old

    def sdna(self):
        names = []
        for _, fields in STRUCTS:
            for _, fn in fields:
                if fn not in names:
                    names.append(fn)
        e = self.end

        def pad(b):
            return b + b"\0" * (-len(b) % 4)
        out = b"SDNANAME" + struct.pack(e + "i", len(names)) + b"".join(n.encode() + b"\0" for n in names)
        out = pad(out) + b"TYPE" + struct.pack(e + "i", len(self.types)) + b"".join(t.encode() + b"\0" for t in self.types)
        out = pad(out) + b"TLEN" + struct.pack(e + "%dh" % len(self.types), *[self.sizes[t] for t in self.types])
        out = pad(out) + b"STRC" + struct.pack(e + "i", len(STRUCTS))
        for name, fields in STRUCTS:
            out += struct.pack(e + "hh", self.types.index(name), len(fields))
            for t, fn in fields:
                out += struct.pack(e + "hh", self.types.index(t), names.index(fn))
        return out

    def bytes(self):
        e = self.end
        if self.large:
            out = b"BLENDER17-01" + (b"v" if e == "<" else b"V") + b"0500"
        else:
            out = b"BLENDER" + (b"-" if self.psize == 8 else b"_") + (b"v" if e == "<" else b"V") + b"405"
        blocks = self.blocks + [("DNA1", self.sdna(), 0, 0, 1)]
        for code, payload, old, si, nr in blocks:
            c = code.encode().ljust(4, b"\0")
            if self.large:
                out += struct.pack(e + "4siQqq", c, si, old, len(payload), nr)
            else:
                out += struct.pack(e + "4si", c, len(payload)) + struct.pack(e + ("Q" if self.psize == 8 else "I"), old) + struct.pack(e + "ii", si, nr)
            out += payload
        return out + b"ENDB" + b"\0" * (16 if not self.large else 28)


def make_blend(psize=8, end="<", large=False):
    W = BlendWriter(psize, end, large)
    P = {k: W.ptr() for k in ("ob_cube", "ob_cam", "ob_lamp", "ob_child", "me", "ma", "sc", "ca", "la", "ac", "im", "gr", "nt", "wo",
                              "mod1", "mod2", "fc1", "fc2", "bz1", "bz2", "path1", "path2", "pf", "pfdata", "ipf", "matarr", "obmat")}

    def idv(code, name):
        return {"name": code + name}
    W.add("GLOB", "FileGlobal", W.struct("FileGlobal", subversion=3, minversion=300, curscene=P["sc"], build_hash="deadbeefcafe",
                                         filename="/tmp/synthetic.blend"))
    W.add("SC", "Scene", W.struct("Scene", id=idv("SC", "Scene"), camera=P["ob_cam"], world=P["wo"],
                                  r={"cfra": 1, "sfra": 1, "efra": 120, "frs_sec": 30, "size": 50, "frs_sec_base": 1.001,
                                     "xsch": 1920, "ysch": 1080, "engine": "BLENDER_EEVEE"}), P["sc"])
    W.add("OB", "Object", W.struct("Object", id=idv("OB", "Cube"), type=1, data=P["me"], loc=[1.0, 2.0, 3.0], rot=[0.0, 0.0, 1.5],
                                   size=[2.0, 2.0, 2.0], rotmode=1, mat=P["obmat"], totcol=1,
                                   modifiers={"first": P["mod1"], "last": P["mod2"]}), P["ob_cube"])
    W.add("DATA", None, struct.pack(end + ("Q" if psize == 8 else "I"), P["ma"]), P["obmat"])
    W.add("DATA", "SubsurfModifierData", W.struct("SubsurfModifierData", modifier={"next": P["mod2"], "type": 1, "mode": 3, "name": "Subdivision"}, levels=2), P["mod1"])
    W.add("DATA", "MirrorModifierData", W.struct("MirrorModifierData", modifier={"prev": P["mod1"], "type": 5, "mode": 1, "name": "Mirror"}), P["mod2"])
    W.add("OB", "Object", W.struct("Object", id=idv("OB", "Child"), type=0, parent=P["ob_cube"], loc=[0.0, 0.0, 1.0], size=[1.0, 1.0, 1.0]), P["ob_child"])
    W.add("OB", "Object", W.struct("Object", id=idv("OB", "Camera"), type=11, data=P["ca"], loc=[7.0, -7.0, 5.0], size=[1.0, 1.0, 1.0]), P["ob_cam"])
    W.add("OB", "Object", W.struct("Object", id=idv("OB", "Light"), type=10, data=P["la"], size=[1.0, 1.0, 1.0]), P["ob_lamp"])
    W.add("ME", "Mesh", W.struct("Mesh", id=idv("ME", "CubeMesh"), totvert=8, totedge=12, totpoly=6, totloop=24, mat=P["matarr"], totcol=1), P["me"])
    W.add("DATA", None, struct.pack(end + ("Q" if psize == 8 else "I"), P["ma"]), P["matarr"])
    W.add("MA", "Material", W.struct("Material", id=idv("MA", "Red"), r=0.8, g=0.1, b=0.1, a=1.0, metallic=0.25, roughness=0.5,
                                     use_nodes=1, nodetree=P["nt"]), P["ma"])
    W.add("CA", "Camera", W.struct("Camera", id=idv("CA", "Cam"), type=0, lens=50.0, ortho_scale=6.0, clip_start=0.1, clip_end=100.0, sensor_x=36.0), P["ca"])
    W.add("LA", "Light", W.struct("Light", id=idv("LA", "Sun"), type=1, r=1.0, g=0.9, b=0.8, energy=3.0), P["la"])
    W.add("AC", "bAction", W.struct("bAction", id=idv("AC", "CubeAction"), curves={"first": P["fc1"], "last": P["fc2"]}), P["ac"])
    W.add("DATA", "FCurve", W.struct("FCurve", next=P["fc2"], bezt=P["bz1"], rna_path=P["path1"], array_index=0, totvert=3), P["fc1"])
    W.add("DATA", "FCurve", W.struct("FCurve", prev=P["fc1"], bezt=P["bz2"], rna_path=P["path2"], array_index=2, totvert=2), P["fc2"])
    W.add("DATA", None, b"location\0", P["path1"])
    W.add("DATA", None, b"rotation_euler\0", P["path2"])
    bz = lambda f, v: W.struct("BezTriple", vec=[f - 1, v, 0, f, v, 0, f + 1, v, 0])
    W.add("DATA", "BezTriple", b"".join(bz(f, v) for f, v in ((1, 0.0), (60, 4.0), (120, 0.0))), P["bz1"], 3)
    W.add("DATA", "BezTriple", b"".join(bz(f, v) for f, v in ((1, 0.0), (120, 6.283))), P["bz2"], 2)
    png = _tiny_png()
    W.add("IM", "Image", W.struct("Image", id=idv("IM", "tex.png"), filepath="//textures/tex.png", source=1,
                                  packedfiles={"first": P["ipf"], "last": P["ipf"]}), P["im"])
    W.add("DATA", "ImagePackedFile", W.struct("ImagePackedFile", packedfile=P["pf"], filepath="//textures/tex.png"), P["ipf"])
    W.add("DATA", "PackedFile", W.struct("PackedFile", size=len(png), data=P["pfdata"]), P["pf"])
    W.add("DATA", None, png, P["pfdata"])
    W.add("GR", "Collection", W.struct("Collection", id=idv("GR", "Props")), P["gr"])
    W.add("NT", "bNodeTree", W.struct("bNodeTree", id=idv("NT", "Shader Nodetree"), idname="ShaderNodeTree"), P["nt"])
    W.add("WO", "World", W.struct("World", id=idv("WO", "World"), horr=0.05, horg=0.05, horb=0.05), P["wo"])
    W.add("REND", None, b"\0" * 72)
    W.add("TEST", None, b"\0" * 16)
    return W.bytes()


def _tiny_png():
    raw = b"".join(b"\0" + bytes((255, 0, 0, 255)) * 2 for _ in range(2))

    def ch(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b"")


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "tests", "samples")
    a, b = os.path.join(out, "aseprite"), os.path.join(out, "blender")
    os.makedirs(a, exist_ok=True)
    os.makedirs(b, exist_ok=True)
    files = {os.path.join(a, "sprite.aseprite"): make_aseprite(), os.path.join(a, "indexed.ase"): make_ase_indexed(),
             os.path.join(b, "scene.blend"): make_blend(),
             os.path.join(b, "scene_32be.blend"): make_blend(4, ">"),
             os.path.join(b, "scene_v5.blend"): make_blend(8, "<", True),
             os.path.join(b, "scene_gzip.blend"): gzip.compress(make_blend(), mtime=0)}
    for p, d in files.items():
        with open(p, "wb") as f:
            f.write(d)
        print(p, len(d))


if __name__ == "__main__":
    main()
