#!/usr/bin/env python3
"""Generate the synthetic FBX / STL / PLY / COLLADA / 3DS samples in tests/samples/model3d (stdlib only).

FBX: one scene tree written as binary 7.4 (32-bit records), binary 7.5 (64-bit records, zlib-compressed arrays),
ASCII 7.4, plus a small FBX 6.1 ASCII file (Properties60, name-based connections). The scene has a cube mesh
(normals/UV/material layers), a 1500-vertex grid with compressed arrays (exceeds the inline budget), a bone with a
skin cluster, a phong material, a texture whose Video carries an embedded PNG, a bind pose and an animation stack
with one curve (3 keys).
"""
import base64
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
M = os.path.join(ROOT, "tests", "samples", "model3d")
TICKS = 46186158000


def png(w=2, h=2, rgb=(200, 30, 30)):
    def ch(t, b):
        return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
    raw = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))
    return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b"")


# ------------------------------------------------------------------ FBX scene model: (name, [props], [children])
def I(v): return ("I", v)          # noqa: E704
def L(v): return ("L", v)          # noqa: E704
def D(v): return ("D", v)          # noqa: E704
def F(v): return ("F", v)          # noqa: E704
def S(v): return ("S", v)          # noqa: E704
def C(v): return ("C", v)          # noqa: E704
def Y(v): return ("Y", v)          # noqa: E704
def R(v): return ("R", v)          # noqa: E704
def A(t, vals, z=False): return (t, list(vals), z)   # noqa: E704


def N(name, props=(), children=()):
    return (name, list(props), list(children))


def P(name, typ, label, flags, *vals):
    out = [S(name), S(typ), S(label), S(flags)]
    for v in vals:
        out.append(v if isinstance(v, tuple) else (I(v) if isinstance(v, int) else D(v)))
    return N("P", out)


def nm(name, cls):
    return S(f"{name}\x00\x01{cls}")


def cube_geometry(z):
    v = [-1, -1, -1, 1, -1, -1, 1, 1, -1, -1, 1, -1, -1, -1, 1, 1, -1, 1, 1, 1, 1, -1, 1, 1]
    faces = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]
    pvi = [x for f in faces for x in f[:-1] + [~f[-1]]]
    fn = [(0, 0, -1), (0, 0, 1), (0, -1, 0), (1, 0, 0), (0, 1, 0), (-1, 0, 0)]
    normals = [c for n in fn for _ in range(4) for c in n]
    return N("Geometry", [L(100), nm("Cube", "Geometry"), S("Mesh")], [
        N("Properties70"),
        N("GeometryVersion", [I(124)]),
        N("Vertices", [A("d", v, z)]),
        N("PolygonVertexIndex", [A("i", pvi, z)]),
        N("Edges", [A("i", list(range(12)), z)]),
        N("LayerElementNormal", [I(0)], [N("Version", [I(101)]), N("Name", [S("")]),
                                         N("MappingInformationType", [S("ByPolygonVertex")]),
                                         N("ReferenceInformationType", [S("Direct")]), N("Normals", [A("d", normals, z)])]),
        N("LayerElementUV", [I(0)], [N("Version", [I(101)]), N("Name", [S("UVMap")]),
                                     N("MappingInformationType", [S("ByPolygonVertex")]),
                                     N("ReferenceInformationType", [S("IndexToDirect")]),
                                     N("UV", [A("d", [0, 0, 1, 0, 1, 1, 0, 1], z)]), N("UVIndex", [A("i", [0, 1, 2, 3] * 6, z)])]),
        N("LayerElementMaterial", [I(0)], [N("Version", [I(101)]), N("Name", [S("")]),
                                           N("MappingInformationType", [S("AllSame")]),
                                           N("ReferenceInformationType", [S("IndexToDirect")]), N("Materials", [A("i", [0], z)])]),
        N("Layer", [I(0)], [N("Version", [I(100)]),
                            N("LayerElement", [], [N("Type", [S("LayerElementNormal")]), N("TypedIndex", [I(0)])]),
                            N("LayerElement", [], [N("Type", [S("LayerElementUV")]), N("TypedIndex", [I(0)])])]),
    ])


def grid_geometry(z, n=50, m=30):
    v, pvi = [], []
    for j in range(m):
        for i in range(n):
            v += [i * 0.1, 0.0, j * 0.1]
    for j in range(m - 1):
        for i in range(n - 1):
            a = j * n + i
            pvi += [a, a + 1, ~(a + n)]
    return N("Geometry", [L(101), nm("Grid", "Geometry"), S("Mesh")], [
        N("Vertices", [A("d", v, z)]), N("PolygonVertexIndex", [A("i", pvi, z)])])


IDENT = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]


def scene(version, z):
    T = TICKS
    hdr = N("FBXHeaderExtension", [], [
        N("FBXHeaderVersion", [I(1003)]), N("FBXVersion", [I(version)]), N("EncryptionType", [I(0)]),
        N("CreationTimeStamp", [], [N("Version", [I(1000)]), N("Year", [I(2026)]), N("Month", [I(11)]), N("Day", [I(26)]),
                                    N("Hour", [I(10)]), N("Minute", [I(0)]), N("Second", [I(0)]), N("Millisecond", [I(0)])]),
        N("Creator", [S("a2t gen_3d_more_samples")]),
        N("SceneInfo", [nm("GlobalInfo", "SceneInfo"), S("UserData")], [
            N("Type", [S("UserData")]), N("Version", [I(100)]),
            N("MetaData", [], [N("Version", [I(100)]), N("Title", [S("cube scene")]), N("Author", [S("a2t")])]),
            N("Properties70", [], [P("Original|ApplicationVendor", "KString", "", "", S("a2t")),
                                   P("Original|ApplicationName", "KString", "", "", S("gen_3d_more_samples")),
                                   P("Original|ApplicationVersion", "KString", "", "", S("1.0"))])])])
    gs = N("GlobalSettings", [], [N("Version", [I(1000)]), N("Properties70", [], [
        P("UpAxis", "int", "Integer", "", 1), P("UpAxisSign", "int", "Integer", "", 1),
        P("FrontAxis", "int", "Integer", "", 2), P("FrontAxisSign", "int", "Integer", "", 1),
        P("CoordAxis", "int", "Integer", "", 0), P("CoordAxisSign", "int", "Integer", "", 1),
        P("UnitScaleFactor", "double", "Number", "", 100.0), P("TimeMode", "enum", "", "", 11),
        P("TimeSpanStart", "KTime", "Time", "", L(0)), P("TimeSpanStop", "KTime", "Time", "", L(2 * T))])])
    defs = N("Definitions", [], [N("Version", [I(100)]), N("Count", [I(4)]),
                                 N("ObjectType", [S("Model")], [N("Count", [I(2)]), N("PropertyTemplate", [S("FbxNode")], [N("Properties70")])]),
                                 N("ObjectType", [S("Geometry")], [N("Count", [I(2)])]),
                                 N("ObjectType", [S("Material")], [N("Count", [I(1)])]),
                                 N("ObjectType", [S("AnimationCurve")], [N("Count", [I(1)])])])
    objs = N("Objects", [], [
        cube_geometry(z), grid_geometry(z),
        N("Model", [L(200), nm("Cube", "Model"), S("Mesh")], [
            N("Version", [I(232)]),
            N("Properties70", [], [P("Lcl Translation", "Lcl Translation", "", "A", 1.0, 2.0, 3.0),
                                   P("Lcl Rotation", "Lcl Rotation", "", "A", 0.0, 45.0, 0.0),
                                   P("Lcl Scaling", "Lcl Scaling", "", "A", 2.0, 2.0, 2.0),
                                   P("RotationOrder", "enum", "", "", 0)]),
            N("Shading", [C(True)]), N("Culling", [S("CullingOff")])]),
        N("Model", [L(201), nm("Bone", "Model"), S("LimbNode")], [
            N("Version", [I(232)]), N("Properties70", [], [P("Lcl Translation", "Lcl Translation", "", "A", 0.0, 1.5, 0.0)])]),
        N("Model", [L(202), nm("GridModel", "Model"), S("Mesh")], [N("Version", [I(232)])]),
        N("NodeAttribute", [L(300), nm("Bone", "NodeAttribute"), S("LimbNode")], [N("TypeFlags", [S("Skeleton")])]),
        N("Material", [L(400), nm("Red", "Material"), S("")], [
            N("Version", [I(102)]), N("ShadingModel", [S("phong")]), N("MultiLayer", [I(0)]),
            N("Properties70", [], [P("DiffuseColor", "Color", "", "A", 0.8, 0.1, 0.1), P("Shininess", "double", "Number", "", 20.0)])]),
        N("Texture", [L(500), nm("RedTex", "Texture"), S("")], [
            N("Type", [S("TextureVideoClip")]), N("Version", [I(202)]), N("TextureName", [nm("RedTex", "Texture")]),
            N("FileName", [S("C:\\textures\\red.png")]), N("RelativeFilename", [S("red.png")])]),
        N("Video", [L(600), nm("RedTex", "Video"), S("Clip")], [
            N("Type", [S("Clip")]), N("FileName", [S("C:\\textures\\red.png")]), N("RelativeFilename", [S("red.png")]),
            N("Content", [R(png())])]),
        N("Deformer", [L(700), nm("Skin", "Deformer"), S("Skin")], [N("Version", [I(101)]), N("Link_DeformAcuracy", [D(50.0)])]),
        N("Deformer", [L(701), nm("Cluster Bone", "SubDeformer"), S("Cluster")], [
            N("Version", [I(100)]), N("Indexes", [A("i", [0, 1, 2, 3], z)]), N("Weights", [A("d", [1.0, 1.0, 0.5, 0.25], z)]),
            N("Transform", [A("d", IDENT, z)]), N("TransformLink", [A("d", IDENT, z)])]),
        N("Pose", [L(800), nm("BindPose", "Pose"), S("BindPose")], [
            N("Type", [S("BindPose")]), N("Version", [I(100)]), N("NbPoseNodes", [I(1)]),
            N("PoseNode", [], [N("Node", [L(200)]), N("Matrix", [A("d", IDENT, z)])])]),
        N("AnimationStack", [L(900), nm("Take 001", "AnimStack"), S("")], [
            N("Properties70", [], [P("LocalStop", "KTime", "Time", "", L(2 * T)), P("ReferenceStop", "KTime", "Time", "", L(2 * T))])]),
        N("AnimationLayer", [L(901), nm("BaseLayer", "AnimLayer"), S("")]),
        N("AnimationCurveNode", [L(902), nm("T", "AnimCurveNode"), S("")], [
            N("Properties70", [], [P("d|X", "Number", "", "A", 1.0), P("d|Y", "Number", "", "A", 2.0), P("d|Z", "Number", "", "A", 3.0)])]),
        N("AnimationCurve", [L(903), nm("", "AnimCurve"), S("")], [
            N("Default", [D(1.0)]), N("KeyVer", [I(4009)]), N("KeyTime", [A("l", [0, T, 2 * T], z)]),
            N("KeyValueFloat", [A("f", [1.0, 5.5, 1.0], z)]), N("KeyAttrFlags", [A("i", [0x4], z)]),
            N("KeyAttrDataFloat", [A("f", [0, 0, 0, 0], z)]), N("KeyAttrRefCount", [A("i", [3], z)])]),
    ])
    con = N("Connections", [], [
        N("C", [S("OO"), L(200), L(0)]), N("C", [S("OO"), L(201), L(200)]), N("C", [S("OO"), L(202), L(0)]),
        N("C", [S("OO"), L(100), L(200)]), N("C", [S("OO"), L(101), L(202)]), N("C", [S("OO"), L(400), L(200)]),
        N("C", [S("OO"), L(300), L(201)]), N("C", [S("OP"), L(500), L(400), S("DiffuseColor")]), N("C", [S("OO"), L(600), L(500)]),
        N("C", [S("OO"), L(700), L(100)]), N("C", [S("OO"), L(701), L(700)]), N("C", [S("OO"), L(201), L(701)]),
        N("C", [S("OO"), L(901), L(900)]), N("C", [S("OO"), L(902), L(901)]),
        N("C", [S("OP"), L(902), L(200), S("Lcl Translation")]), N("C", [S("OP"), L(903), L(902), S("d|X")])])
    takes = N("Takes", [], [N("Current", [S("Take 001")]),
                            N("Take", [S("Take 001")], [N("FileName", [S("Take_001.tak")]), N("LocalTime", [L(0), L(2 * T)]),
                                                        N("ReferenceTime", [L(0), L(2 * T)])])])
    return [hdr, N("FileId", [R(bytes(range(16)))]), N("CreationTime", [S("2026-11-26 10:00:00:000")]),
            N("Creator", [S("a2t gen_3d_more_samples")]), gs, N("Documents", [], [N("Count", [I(1)]),
            N("Document", [L(1), S("Scene"), S("Scene")], [N("RootNode", [L(0)])])]), N("References"), defs, objs, con, takes]


ACODE = {"d": "d", "f": "f", "i": "i", "l": "q", "b": "B"}


def bin_prop(p):
    t = p[0]
    if t in "YCIFDL":
        fmt = {"Y": "<h", "C": "<?", "I": "<i", "F": "<f", "D": "<d", "L": "<q"}[t]
        return t.encode() + struct.pack(fmt, p[1])
    if t in "SR":
        b = p[1].encode("utf-8") if t == "S" else p[1]
        return t.encode() + struct.pack("<I", len(b)) + b
    vals, z = p[1], p[2]
    raw = struct.pack("<%d%s" % (len(vals), ACODE[t]), *vals)
    body = zlib.compress(raw) if z else raw
    return t.encode() + struct.pack("<III", len(vals), 1 if z else 0, len(body)) + body


def bin_node(node, start, wide):
    name, props, kids = node
    pb = b"".join(bin_prop(p) for p in props)
    hdr_len = (25 if wide else 13) + len(name)
    pos = start + hdr_len + len(pb)
    kb = b""
    for k in kids:
        b = bin_node(k, pos, wide)
        kb += b
        pos += len(b)
    if kids or not props:      # SDK writes a null record after children (and for empty nodes)
        kb += bytes(25 if wide else 13)
    end = start + hdr_len + len(pb) + len(kb)
    fmt = "<QQQB" if wide else "<IIIB"
    return struct.pack(fmt, end, len(props), len(pb), len(name)) + name.encode() + pb + kb


def write_binary(version, z):
    wide = version >= 7500
    out = b"Kaydara FBX Binary  \x00\x1a\x00" + struct.pack("<I", version)
    for n in scene(version, z):
        out += bin_node(n, len(out), wide)
    out += bytes(25 if wide else 13)
    out += bytes.fromhex("fabcab09d0c8d466b176fb831cf7267e") + bytes(4)
    out += bytes((16 - len(out) % 16) % 16)
    out += struct.pack("<I", version) + bytes(120) + bytes.fromhex("f85a8c6adef5d97eece90ce3758f290b")
    return out


def ascii_val(p):
    t = p[0]
    if t == "S":
        s = p[1]
        if "\x00\x01" in s:
            a, _, b = s.partition("\x00\x01")
            s = f"{b}::{a}"
        return '"' + s.replace('"', "&quot;") + '"'
    if t == "C":
        return "T" if p[1] else "F"
    if t in "DF":
        return repr(float(p[1]))
    if t == "R":
        return '"' + base64.b64encode(p[1]).decode() + '"'
    return str(p[1])


def ascii_node(node, ind):
    name, props, kids = node
    pad = "\t" * ind
    if name == "FileId":
        return ""
    if len(props) == 1 and len(props[0]) == 3:      # array
        vals = props[0][1]
        body = ",".join(repr(float(v)) if props[0][0] in "df" else str(v) for v in vals)
        return f"{pad}{name}: *{len(vals)} {{\n{pad}\ta: {body}\n{pad}}}\n"
    if name == "Content":
        return f"{pad}{name}: , {ascii_val(props[0])}\n"
    line = f"{pad}{name}: " + ", ".join(ascii_val(p) for p in props)
    if kids or not props:
        return line + " {\n" + "".join(ascii_node(k, ind + 1) for k in kids) + pad + "}\n"
    return line + "\n"


def write_ascii(version):
    out = f"; FBX {version // 1000}.{version % 1000 // 100}.0 project file\n; generated by a2t tools/gen_3d_more_samples.py\n; ----------------------------------------------------\n\n"
    for n in scene(version, False):
        out += ascii_node(n, 0) + "\n"
    return out.encode()


FBX6 = """; FBX 6.1.0 project file
; Copyright (C) 1997-2008 Autodesk Inc. and/or its licensors.
; All rights reserved.
; ----------------------------------------------------

FBXHeaderExtension:  {
\tFBXHeaderVersion: 1003
\tFBXVersion: 6100
\tCreator: "FBX SDK/FBX Plugins build 20080212"
}
CreationTime: "2026-11-26 10:00:00:000"
Creator: "a2t gen_3d_more_samples (FBX 6.1 style)"

Definitions:  {
\tVersion: 100
\tCount: 2
\tObjectType: "Model" {
\t\tCount: 1
\t}
}

Objects:  {
\tModel: "Model::Tri", "Mesh" {
\t\tVersion: 232
\t\tProperties60:  {
\t\t\tProperty: "Lcl Translation", "Lcl Translation", "A+",0.5,0,-2
\t\t\tProperty: "Lcl Scaling", "Lcl Scaling", "A+",1,1,1
\t\t}
\t\tMultiLayer: 0
\t\tShading: Y
\t\tCulling: "CullingOff"
\t\tVertices: 0,0,0,1,0,0,1,1,0,0,1,0,0,0,1,1,
0,1,1,1,1,0,1,1
\t\tPolygonVertexIndex: 0,1,-3,0,2,-4,4,5,6,-8,0,1,5,-5,1,2,6,-6,2,3,7,-7
\t\tGeometryVersion: 124
\t}
\tGlobalSettings:  {
\t\tVersion: 1000
\t\tProperties60:  {
\t\t\tProperty: "UpAxis", "int", "",2
\t\t\tProperty: "UpAxisSign", "int", "",1
\t\t\tProperty: "UnitScaleFactor", "double", "",2.54
\t\t}
\t}
}

Connections:  {
\tConnect: "OO", "Model::Tri", "Model::Scene"
}
"""


# ------------------------------------------------------------------ STL
TET = [((0, 0, 0), (0, 1, 0), (1, 0, 0)), ((0, 0, 0), (1, 0, 0), (0, 0, 1)), ((0, 0, 0), (0, 0, 1), (0, 1, 0)),
       ((1, 0, 0), (0, 1, 0), (0, 0, 1))]


def normal(a, b, c):
    u = [b[i] - a[i] for i in range(3)]
    w = [c[i] - a[i] for i in range(3)]
    n = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]]
    ln = sum(x * x for x in n) ** 0.5 or 1
    return [x / ln for x in n]


def stl_ascii():
    out = ["solid tetra"]
    for t in TET:
        out.append("  facet normal %g %g %g" % tuple(normal(*t)))
        out.append("    outer loop")
        out += ["      vertex %g %g %g" % v for v in t]
        out.append("    endloop")
        out.append("  endfacet")
    out.append("endsolid tetra")
    out.append("solid degenerate_part")
    out.append("  facet normal 0 0 0\n    outer loop\n      vertex 5 5 5\n      vertex 5 5 5\n      vertex 6 5 5\n    endloop\n  endfacet")
    out.append("endsolid degenerate_part")
    return ("\n".join(out) + "\n").encode()


def stl_binary(header):
    tris = TET + [((2, 0, 0), (3, 0, 0), (2, 1, 0))]
    out = header.ljust(80, b"\0")[:80] + struct.pack("<I", len(tris))
    for k, t in enumerate(tris):
        n = normal(*t)
        if k == 4:
            n = [-x for x in n]                 # deliberately flipped normal
        attr = 0x8000 | (31 << 10) if k == 0 else 0   # VisCAM colour on the first facet (red)
        out += struct.pack("<12fH", *n, *t[0], *t[1], *t[2], attr)
    return out


# ------------------------------------------------------------------ PLY
PLY_V = [(0.0, 0.0, 0.0, 255, 0, 0), (1.0, 0.0, 0.0, 0, 255, 0), (1.0, 1.0, 0.0, 0, 0, 255), (0.0, 1.0, 0.0, 255, 255, 255), (0.5, 0.5, 2.0, 10, 20, 30)]
PLY_F = [[0, 1, 2, 3], [0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4]]


def ply_header(fmt):
    return ("ply\nformat %s 1.0\ncomment made by a2t gen_3d_more_samples\nobj_info pyramid with colours\n"
            "element vertex %d\nproperty float x\nproperty float y\nproperty float z\n"
            "property uchar red\nproperty uchar green\nproperty uchar blue\n"
            "element face %d\nproperty list uchar int vertex_indices\nproperty uchar flags\nend_header\n" % (fmt, len(PLY_V), len(PLY_F))).encode()


def ply(fmt):
    h = ply_header(fmt)
    if fmt == "ascii":
        body = "".join("%g %g %g %d %d %d\n" % v for v in PLY_V) + "".join("%d %s %d\n" % (len(f), " ".join(map(str, f)), k) for k, f in enumerate(PLY_F))
        return h + body.encode()
    bo = "<" if fmt == "binary_little_endian" else ">"
    body = b"".join(struct.pack(bo + "3f3B", *v) for v in PLY_V)
    body += b"".join(struct.pack(bo + "B%di" % len(f), len(f), *f) + struct.pack("B", k) for k, f in enumerate(PLY_F))
    return h + body


# ------------------------------------------------------------------ COLLADA
DAE = """<?xml version="1.0" encoding="utf-8"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
  <asset>
    <contributor><author>a2t</author><authoring_tool>gen_3d_more_samples</authoring_tool></contributor>
    <created>2026-11-26T10:00:00Z</created><modified>2026-11-26T10:00:00Z</modified>
    <unit name="centimeter" meter="0.01"/>
    <up_axis>Z_UP</up_axis>
  </asset>
  <library_images><image id="red-img" name="red"><init_from>red.png</init_from></image></library_images>
  <library_effects>
    <effect id="red-fx"><profile_COMMON>
      <technique sid="common"><phong>
        <diffuse><color>0.8 0.1 0.1 1</color></diffuse>
        <shininess><float>20</float></shininess>
      </phong></technique>
    </profile_COMMON></effect>
  </library_effects>
  <library_materials><material id="red-mat" name="Red"><instance_effect url="#red-fx"/></material></library_materials>
  <library_geometries>
    <geometry id="tri-geo" name="Tri">
      <mesh>
        <source id="tri-pos">
          <float_array id="tri-pos-arr" count="12">0 0 0 1 0 0 0 1 0 0 0 2</float_array>
          <technique_common><accessor source="#tri-pos-arr" count="4" stride="3">
            <param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/></accessor></technique_common>
        </source>
        <vertices id="tri-vtx"><input semantic="POSITION" source="#tri-pos"/></vertices>
        <triangles count="2" material="mat0"><input semantic="VERTEX" source="#tri-vtx" offset="0"/><p>0 1 2 0 2 3</p></triangles>
        <polylist count="1" material="mat0"><input semantic="VERTEX" source="#tri-vtx" offset="0"/><vcount>4</vcount><p>0 1 2 3</p></polylist>
      </mesh>
    </geometry>
  </library_geometries>
  <library_cameras><camera id="cam" name="Cam"><optics><technique_common><perspective><yfov>45</yfov><znear>0.1</znear><zfar>100</zfar></perspective></technique_common></optics></camera></library_cameras>
  <library_lights><light id="sun" name="Sun"><technique_common><directional><color>1 1 1</color></directional></technique_common></light></library_lights>
  <library_animations>
    <animation id="spin">
      <source id="spin-in"><float_array id="spin-in-arr" count="3">0 1 2.5</float_array></source>
      <source id="spin-out"><float_array id="spin-out-arr" count="3">0 90 180</float_array></source>
      <source id="spin-interp"><Name_array id="spin-interp-arr" count="3">LINEAR LINEAR LINEAR</Name_array></source>
      <sampler id="spin-s"><input semantic="INPUT" source="#spin-in"/><input semantic="OUTPUT" source="#spin-out"/><input semantic="INTERPOLATION" source="#spin-interp"/></sampler>
      <channel source="#spin-s" target="TriNode/rotZ.ANGLE"/>
    </animation>
  </library_animations>
  <library_visual_scenes>
    <visual_scene id="Scene" name="Scene">
      <node id="Root" name="Root">
        <translate sid="t">1 2 3</translate>
        <node id="TriNode" name="TriNode">
          <rotate sid="rotZ">0 0 1 0</rotate>
          <instance_geometry url="#tri-geo"><bind_material><technique_common><instance_material symbol="mat0" target="#red-mat"/></technique_common></bind_material></instance_geometry>
        </node>
        <node id="CamNode" name="CamNode"><instance_camera url="#cam"/></node>
      </node>
      <node id="SunNode" name="SunNode"><instance_light url="#sun"/></node>
    </visual_scene>
  </library_visual_scenes>
  <scene><instance_visual_scene url="#Scene"/></scene>
</COLLADA>
"""


# ------------------------------------------------------------------ 3DS
def ch(cid, body):
    return struct.pack("<HI", cid, 6 + len(body)) + body


def max3ds():
    verts = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
    faces = [(0, 1, 2, 7), (0, 2, 3, 7)]
    pa = ch(0x4110, struct.pack("<H", len(verts)) + b"".join(struct.pack("<3f", *v) for v in verts))
    fa = ch(0x4120, struct.pack("<H", len(faces)) + b"".join(struct.pack("<4H", *f) for f in faces) +
            ch(0x4130, b"Red\0" + struct.pack("<3H", 2, 0, 1)) + ch(0x4150, struct.pack("<2I", 1, 1)))
    uv = ch(0x4140, struct.pack("<H", 4) + b"".join(struct.pack("<2f", *v[:2]) for v in verts))
    mx = ch(0x4160, struct.pack("<12f", 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0))
    obj = ch(0x4000, b"Quad\0" + ch(0x4100, pa + uv + fa + mx))
    light = ch(0x4000, b"Lamp\0" + ch(0x4600, struct.pack("<3f", 0, 0, 10) + ch(0x0010, struct.pack("<3f", 1, 1, 1))))
    mat = ch(0xAFFF, ch(0xA000, b"Red\0") + ch(0xA020, ch(0x0011, bytes([204, 25, 25]))) + ch(0xA040, ch(0x0030, struct.pack("<h", 40))) +
             ch(0xA200, ch(0x0030, struct.pack("<h", 100)) + ch(0xA300, b"red.png\0")))
    edit = ch(0x3D3D, ch(0x3D3E, struct.pack("<I", 3)) + mat + ch(0x0100, struct.pack("<f", 1.0)) + obj + light)
    track = struct.pack("<HIII", 0, 0, 0, 2) + struct.pack("<IH3f", 0, 0, 0, 0, 0) + struct.pack("<IH3f", 10, 0, 1, 0, 0)
    kf = ch(0xB000, ch(0xB00A, struct.pack("<H", 5) + b"MAXSCENE\0" + struct.pack("<I", 100)) + ch(0xB008, struct.pack("<II", 0, 100)) +
            ch(0xB002, ch(0xB030, struct.pack("<h", 0)) + ch(0xB010, b"Quad\0" + struct.pack("<HHh", 0, 0, -1)) +
               ch(0xB013, struct.pack("<3f", 0, 0, 0)) + ch(0xB020, track)))
    return ch(0x4D4D, ch(0x0002, struct.pack("<I", 3)) + edit + kf)


def main():
    os.makedirs(M, exist_ok=True)
    files = {
        "cube_bin74.fbx": write_binary(7400, False),
        "cube_bin75_zlib.fbx": write_binary(7500, True),
        "cube_ascii74.fbx": write_ascii(7400),
        "tri_ascii61.fbx": FBX6.encode(),
        "tetra_ascii.stl": stl_ascii(),
        "tetra_binary.stl": stl_binary(b"binary STL written by a2t gen_3d_more_samples"),
        "tetra_binary_solid_header.stl": stl_binary(b"solid this binary STL header lies (size matches binary)"),
        "pyramid_ascii.ply": ply("ascii"),
        "pyramid_le.ply": ply("binary_little_endian"),
        "pyramid_be.ply": ply("binary_big_endian"),
        "scene.dae": DAE.encode(),
        "quad.3ds": max3ds(),
    }
    for k, v in files.items():
        with open(os.path.join(M, k), "wb") as f:
            f.write(v)
        print(k, len(v))


if __name__ == "__main__":
    main()
