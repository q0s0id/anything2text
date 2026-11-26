"""Generate the synthetic glTF/GLB/OBJ/MTL and TTF/WOFF/WOFF2 samples in tests/samples/{model3d,fonts} (stdlib only)."""
import base64
import json
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
M = os.path.join(ROOT, "tests", "samples", "model3d")
F = os.path.join(ROOT, "tests", "samples", "fonts")


def png(w=2, h=2, rgb=(200, 30, 30)):
    def ch(t, b):
        return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
    raw = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))
    return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b"")


def scene(embed_image_in_buffer):
    pos = [(0, 0, 0), (1, 0, 0), (0, 2, 0), (0, 0, 3)]
    idx = [0, 1, 2, 0, 2, 3]
    times = [0.0, 0.5, 1.25]
    rots = [(0, 0, 0, 1), (0, 0.7071068, 0, 0.7071068), (0, 1, 0, 0)]
    ibm = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    b = bytearray()
    views, accs = [], []

    def add(blob, **acc):
        while len(b) % 4:
            b.append(0)
        views.append({"buffer": 0, "byteOffset": len(b), "byteLength": len(blob)})
        b.extend(blob)
        if acc:
            accs.append(dict(bufferView=len(views) - 1, **acc))
        return len(views) - 1

    add(b"".join(struct.pack("<3f", *p) for p in pos), componentType=5126, count=4, type="VEC3")  # no min/max: computed
    add(struct.pack("<6H", *idx), componentType=5123, count=6, type="SCALAR")
    add(struct.pack("<3f", *times), componentType=5126, count=3, type="SCALAR", min=[0.0], max=[1.25])
    add(b"".join(struct.pack("<4f", *r) for r in rots), componentType=5126, count=3, type="VEC4")
    add(struct.pack("<16f", *ibm), componentType=5126, count=1, type="MAT4")
    add(b"".join(struct.pack("<2f", u, v) for u, v in [(0, 0), (1, 0), (0, 1), (1, 1)]), componentType=5126, count=4, type="VEC2")
    pngb = png()
    images = []
    if embed_image_in_buffer:
        vi = add(pngb)
        images.append({"name": "red", "bufferView": vi, "mimeType": "image/png"})
    else:
        images.append({"name": "red", "uri": "data:image/png;base64," + base64.b64encode(pngb).decode()})
    images.append({"name": "external", "uri": "textures/wood.jpg"})
    doc = {
        "asset": {"version": "2.0", "generator": "a2t gen_3d_font_samples"},
        "extensionsUsed": ["KHR_lights_punctual", "KHR_materials_emissive_strength"],
        "scene": 0,
        "scenes": [{"name": "Main", "nodes": [0, 4]}],
        "nodes": [{"name": "Root", "children": [1, 2], "translation": [0, 1, 0]},
                  {"name": "Body", "mesh": 0, "skin": 0, "rotation": [0, 0, 0, 1], "scale": [2, 2, 2]},
                  {"name": "Arm", "children": [3], "matrix": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 5, 0, 0, 1]},
                  {"name": "Hand"},
                  {"name": "Cam", "camera": 0, "extensions": {"KHR_lights_punctual": {"light": 0}}},
                  {"name": "Orphan"}],
        "meshes": [{"name": "Tetra", "primitives": [{"attributes": {"POSITION": 0, "TEXCOORD_0": 5}, "indices": 1, "material": 0, "mode": 4,
                                                     "targets": [{"POSITION": 0}]}], "weights": [0.5]}],
        "materials": [{"name": "Red metal", "pbrMetallicRoughness": {"baseColorFactor": [1, 0.1, 0.1, 1], "metallicFactor": 0.9,
                                                                      "roughnessFactor": 0.25, "baseColorTexture": {"index": 0, "texCoord": 0}},
                       "emissiveFactor": [0.1, 0, 0], "alphaMode": "MASK", "alphaCutoff": 0.4, "doubleSided": True,
                       "extensions": {"KHR_materials_emissive_strength": {"emissiveStrength": 3.0}}}],
        "textures": [{"sampler": 0, "source": 0}, {"source": 1}],
        "samplers": [{"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 33071}],
        "images": images,
        "skins": [{"name": "Rig", "joints": [2, 3], "skeleton": 2, "inverseBindMatrices": 4}],
        "animations": [{"name": "Spin", "channels": [{"sampler": 0, "target": {"node": 2, "path": "rotation"}}],
                        "samplers": [{"input": 2, "output": 3, "interpolation": "LINEAR"}]}],
        "cameras": [{"type": "perspective", "perspective": {"yfov": 0.8, "znear": 0.1, "zfar": 100, "aspectRatio": 1.5}}],
        "extensions": {"KHR_lights_punctual": {"lights": [{"type": "spot", "color": [1, 1, 0.9], "intensity": 20,
                                                            "spot": {"innerConeAngle": 0.2, "outerConeAngle": 0.6}}]}},
        "accessors": accs, "bufferViews": views,
    }
    return doc, bytes(b)


def main():
    os.makedirs(M, exist_ok=True)
    os.makedirs(F, exist_ok=True)
    doc, b = scene(False)
    doc["buffers"] = [{"byteLength": len(b), "uri": "data:application/octet-stream;base64," + base64.b64encode(b).decode()}]
    open(os.path.join(M, "scene.gltf"), "w").write(json.dumps(doc, indent=1))
    doc, b = scene(True)
    doc["buffers"] = [{"byteLength": len(b)}]
    j = json.dumps(doc).encode()
    j += b" " * (-len(j) % 4)
    b += b"\0" * (-len(b) % 4)
    body = struct.pack("<I4s", len(j), b"JSON") + j + struct.pack("<I4s", len(b), b"BIN\0") + b + struct.pack("<I4s", 4, b"XTRA") + b"abcd"
    open(os.path.join(M, "scene.glb"), "wb").write(struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body)
    open(os.path.join(M, "cube.obj"), "w").write("""# cube
mtllib cube.mtl
o Cube
v -1 -1 -1
v 1 -1 -1
v 1 1 -1
v -1 1 -1
v -1 -1 1
v 1 -1 1
v 1 1 1
v -1 1 2.5
vt 0 0
vt 1 0
vt 1 1
vn 0 0 -1
vn 0 0 1
g front back
usemtl Red
s 1
f 1/1/1 2/2/1 3/3/1 4/1/1
f 5//2 6//2 7//2
usemtl Blue
f 5 6 7 8 1
o Line
v 3 3 3
l 8 9
f -1 -2 -3
""")
    open(os.path.join(M, "cube.mtl"), "w").write("""# mtl
newmtl Red
Ka 0.1 0.1 0.1
Kd 0.8 0.1 0.1
Ks 0.5 0.5 0.5
Ns 96
d 1.0
illum 2
map_Kd -s 1 1 1 red.png
newmtl Blue
Kd 0 0 1
bump -bm 0.5 blue_n.png
""")
    ttf = tiny_font()
    open(os.path.join(F, "tiny.ttf"), "wb").write(ttf)
    open(os.path.join(F, "tiny.woff"), "wb").write(woff(ttf))
    open(os.path.join(F, "tiny.woff2"), "wb").write(woff2_stub(ttf))


def _sfnt(tables, ver=b"\0\1\0\0"):
    tags = sorted(tables)
    n = len(tags)
    off = 12 + 16 * n
    dirs, body = b"", b""
    for t in tags:
        d = tables[t]
        cs = zsum(d)
        dirs += struct.pack(">4sIII", t.encode(), cs, off + len(body), len(d))
        body += d + b"\0" * (-len(d) % 4)
    return ver + struct.pack(">HHHH", n, 16 * 4, 4, n * 16 - 64) + dirs + body


def zsum(b):
    b = b + b"\0" * (-len(b) % 4)
    return sum(struct.unpack(">%dI" % (len(b) // 4), b)) & 0xFFFFFFFF


def tiny_font():
    head = struct.pack(">IIIIHHqqhhhhHHhhh", 0x10000, 0x18000, 0, 0x5F0F3CF5, 3, 1000, 0, 0, -50, -200, 950, 800, 0, 8, 2, 0, 0)
    maxp = struct.pack(">IH", 0x5000, 5)
    hhea = struct.pack(">I3hH3h3h4hhH", 0x10000, 800, -200, 90, 1000, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 5)
    strs = [(1, "Tiny A2T"), (2, "Regular"), (4, "Tiny A2T Regular"), (5, "Version 1.500"), (6, "TinyA2T-Regular"), (0, "© q0s test ✓")]
    recs, pool = b"", b""
    for nid, s in strs:
        e = s.encode("utf-16-be")
        recs += struct.pack(">6H", 3, 1, 0x409, nid, len(e), len(pool))
        pool += e
    name = struct.pack(">HHH", 0, len(strs), 6 + 12 * len(strs)) + recs + pool
    os2 = struct.pack(">HhHHH", 4, 500, 700, 5, 8) + b"\0" * 22 + bytes(10) + struct.pack(">4I", 3, 0, 0, 0) + b"Q0ID" + \
        struct.pack(">HHH", 32, 0x41, 0x0416) + struct.pack(">hhhHH", 800, -200, 90, 1000, 200) + struct.pack(">2I", 1, 0) + struct.pack(">hhHHH", 500, 700, 0, 32, 0)
    # cmap fmt 4: A-B -> 1..2, Cyrillic А (0x410) -> 3, Ж(0x416) -> 4
    segs = [(0x41, 0x42, 1 - 0x41), (0x410, 0x410, 3 - 0x410), (0x416, 0x416, 4 - 0x416), (0xFFFF, 0xFFFF, 1)]
    n = len(segs)
    f4 = struct.pack(">7H", 4, 0, 0, n * 2, 8, 2, 0) + struct.pack(">%dH" % n, *[s[1] for s in segs]) + b"\0\0" + \
        struct.pack(">%dH" % n, *[s[0] for s in segs]) + struct.pack(">%dh" % n, *[s[2] for s in segs]) + struct.pack(">%dH" % n, *[0] * n)
    f4 = f4[:2] + struct.pack(">H", len(f4)) + f4[4:]
    cmap = struct.pack(">HHHHI", 0, 1, 3, 1, 12) + f4
    kern = struct.pack(">HH", 0, 1) + struct.pack(">HHH", 0, 14 + 12, 1) + struct.pack(">4H", 2, 12, 1, 0) + struct.pack(">HHh", 1, 2, -80) + struct.pack(">HHh", 3, 4, -25)
    names = [b"A", b"B", b"Acyr", b"Zhe"]
    post = struct.pack(">IihhIIIII", 0x20000, -12 << 16, -100, 50, 0, 0, 0, 0, 0) + struct.pack(">H5H", 5, 0, 258, 259, 260, 261) + b"".join(bytes([len(x)]) + x for x in names)
    return _sfnt({"head": head, "maxp": maxp, "hhea": hhea, "name": name, "OS/2": os2, "cmap": cmap, "kern": kern, "post": post})


def woff(ttf):
    ver, n = struct.unpack_from(">4sH", ttf, 0)
    ents, body = [], b""
    off = 44 + 20 * n
    for i in range(n):
        tag, cs, o, ln = struct.unpack_from(">4sIII", ttf, 12 + 16 * i)
        d = ttf[o:o + ln]
        c = zlib.compress(d)
        if len(c) >= len(d):
            c = d
        ents.append(struct.pack(">4s4I", tag, off + len(body), len(c), ln, cs))
        body += c + b"\0" * (-len(c) % 4)
    meta = zlib.compress(b"<?xml version='1.0'?><metadata version='1.0'><vendor name='q0s'/></metadata>")
    mo = 44 + 20 * n + len(body)
    total = mo + len(meta)
    hdr = struct.pack(">4s4sIHHIHHIIIII", b"wOFF", ver, total, n, 0, len(ttf), 1, 0, mo, len(meta), 80, 0, 0)
    return hdr + b"".join(ents) + body + meta


def woff2_stub(ttf):
    """Valid WOFF2 header + table directory; the Brotli stream is a placeholder (no encoder in the stdlib)."""
    tags = ["cmap", "head", "hhea", "maxp", "name", "OS/2", "post", "kern"]
    known = ["cmap", "head", "hhea", "hmtx", "maxp", "name", "OS/2", "post"]
    dirs = b""
    for t in tags:
        if t in known:
            dirs += bytes([known.index(t)])
        else:
            dirs += bytes([19])  # kern index 19
        dirs += bytes([0x81, 0x00])  # UIntBase128 128
    stream = b"\x0b\x00\x80BROTLI-PLACEHOLDER"
    total = 48 + len(dirs) + len(stream)
    hdr = struct.pack(">4s4sIHHII HH IIIII".replace(" ", ""), b"wOF2", b"\0\1\0\0", total, len(tags), 0, len(ttf), len(stream), 1, 0, 0, 0, 0, 0, 0)
    return hdr + dirs + stream


if __name__ == "__main__":
    main()
