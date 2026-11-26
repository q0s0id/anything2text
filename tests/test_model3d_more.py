"""FBX (binary 7.4 / 7.5 + zlib arrays / ASCII 7.4 / ASCII 6.1), STL, PLY, COLLADA, 3DS (tools/gen_3d_more_samples.py)."""
import json
import os
import struct
import sys
import zlib

import pytest

from conftest import ROOT, SAMPLES
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick

M = os.path.join(SAMPLES, "model3d")
sys.path.insert(0, os.path.join(ROOT, "tools"))
import gen_3d_more_samples as G  # noqa: E402


def conv(name):
    rep = convert_file(os.path.join(M, name), Options())
    md = render(rep)
    json.dumps(rep.to_json(Options()))
    return rep, md


def obj(rep, kind, name):
    return next(o for o in rep.data["objects"] if o["kind"] == kind and o["name"] == name)


def _check_fbx_scene(rep, md):
    assert rep.format_id == "fbx" and not rep.errors, rep.errors
    s = rep.summary
    assert (s["models"], s["meshes"], s["vertices"], s["polygons"], s["materials"], s["textures"], s["embedded_media"]) == (3, 2, 1508, 1427, 1, 1, 1)
    assert (s["up_axis"], s["unit"], s["frame_rate"], s["time_span_seconds"]) == ("+Y", "meter", 24.0, [0.0, 2.0])
    assert s["creator"] == "a2t gen_3d_more_samples" and s["created"] == "2026-11-26 10:00:00.000"
    assert s["application"] == "gen_3d_more_samples 1.0" and s["connections"] == 16
    d = rep.data
    gs = d["global_settings"]
    assert gs["front_axis"] == "+Z" and gs["coord_axis"] == "+X" and gs["time_mode"] == "cinema 24"
    assert d["definitions"]["object_types"]["Model"] == {"count": 2, "templates": ["FbxNode"]}
    roots = d["scene"]["roots"]
    assert [r["name"] for r in roots] == ["Cube", "GridModel"]
    cube = roots[0]
    assert cube["T"] == [1.0, 2.0, 3.0] and cube["R"] == [0.0, 45.0, 0.0] and cube["S"] == [2.0, 2.0, 2.0]
    assert cube["attached"] == ["Geometry:Mesh:Cube", "Material::Red"]
    assert cube["children"][0]["name"] == "Bone" and cube["children"][0]["attached"] == ["NodeAttribute:LimbNode:Bone"]
    g = obj(rep, "Geometry", "Cube")["geometry"]
    assert (g["vertices"], g["polygons"], g["face_sizes"], g["edges"]) == (8, 6, {"quads": 6}, 12)
    assert g["bounds"] == {"min": [-1.0, -1.0, -1.0], "max": [1.0, 1.0, 1.0], "size": [2.0, 2.0, 2.0]}
    le = {e["type"]: e for e in g["layer_elements"]}
    assert le["Normal"]["count"] == 24 and le["Normal"]["MappingInformationType"] == "ByPolygonVertex"
    assert le["UV"]["Name"] == "UVMap" and le["UV"]["count"] == 4 and le["UV"]["index_count"] == 24 and g["uv_sets"] == ["UVMap"]
    assert le["Material"]["material_indices_used"] == [0]
    assert g["layers"][0]["elements"][1] == {"type": "LayerElementUV", "typed_index": 0}
    grid = obj(rep, "Geometry", "Grid")["geometry"]
    assert (grid["vertices"], grid["polygons"], grid["face_sizes"]) == (1500, 1421, {"triangles": 1421})
    assert grid["bounds"]["max"] == [4.9, 0.0, 2.9]
    m = obj(rep, "Material", "Red")
    assert m["shading_model"] == "phong" and m["values"] == {"DiffuseColor": [0.8, 0.1, 0.1], "Shininess": 20.0}
    v = obj(rep, "Video", "RedTex")
    assert v["embedded_content"]["converted_as"] == "png" and [c.format_id for c in rep.children] == ["png"]
    assert obj(rep, "Texture", "RedTex")["RelativeFilename"] == "red.png"
    cl = obj(rep, "Deformer", "Cluster Bone")["cluster"]
    assert cl["indexes"] == 4 and cl["weight_range"] == [0.25, 1.0] and cl["transform"][0] == 1.0
    assert d["skins"] == [{"skin": "Skin", "geometry": ["Cube"], "clusters": [{"cluster": "Cluster Bone", "bone": "Bone", "vertices": 4}]}]
    assert obj(rep, "Pose", "BindPose")["pose"]["nodes"][0]["node"] == 200
    c = obj(rep, "AnimationCurve", "")["curve"]
    assert c["times_seconds"] == [0.0, 1.0, 2.0] and c["values"] == [1.0, 5.5, 1.0] and c["interpolation"] == ["linear"]
    st = d["animation"][0]
    assert st["name"] == "Take 001" and st["seconds"]["LocalStop"] == 2.0
    cn = st["layers"][0]["curve_nodes"][0]
    assert cn["targets"] == [{"object": "Model::Cube", "property": "Lcl Translation"}]
    assert cn["curves"][0]["channel"] == "d|X" and cn["curves"][0]["keys"] == 3 and cn["default_values"]["d|Y"] == 2.0
    assert {"from": "Texture::RedTex", "to": "Material::Red", "property": "DiffuseColor"} in d["material_links"]
    assert d["takes"]["takes"][0]["LocalTime_seconds"] == [0.0, 2.0]
    for sec in ("Scene hierarchy", "Geometry", "Materials", "Textures and media", "Animation", "Skinning"):
        assert f"## {sec}" in md
    assert "Lcl Translation" in md and "Cluster Bone" in md
    return d


def _node(d, *path):
    nodes = d["nodes"]
    n = None
    for name in path:
        n = next(x for x in nodes if x["name"] == name)
        nodes = n.get("children", [])
    return n


def test_fbx_binary_74():
    rep, md = conv("cube_bin74.fbx")
    d = _check_fbx_scene(rep, md)
    c = d["container"]
    assert c["kind"] == "binary" and c["version"] == 7400 and c["record_width"] == "32-bit"
    assert c["footer"]["standard_closing_magic"] and c["footer"]["version_repeat_at"] > 0
    assert not rep.unparsed
    # typed node tree: scalars, strings in Class::Name form, raw bytes, inline arrays, budget summaries
    geo = next(x for x in _node(d, "Objects")["children"] if x["name"] == "Geometry")
    assert geo["types"] == "LSS" and geo["props"] == [100, "Geometry::Cube", "Mesh"]
    verts = next(x for x in geo["children"] if x["name"] == "Vertices")
    assert verts["types"] == "d" and verts["props"][0][:3] == [-1.0, -1.0, -1.0] and len(verts["props"][0]) == 24
    gridv = next(x for x in _node(d, "Objects")["children"] if x["name"] == "Geometry" and x["props"][1] == "Geometry::Grid")
    big = next(x for x in gridv["children"] if x["name"] == "Vertices")["props"][0]
    assert big["count"] == 4500 and big["encoding"] == "raw" and big["stored_bytes"] == 36000 and big["max"] == 4.9
    assert _node(d, "FileId")["props"][0].data == bytes(range(16))
    model = next(x for x in _node(d, "Objects")["children"] if x["name"] == "Model")
    assert next(x for x in model["children"] if x["name"] == "Shading")["props"] == [True]
    assert rep.stats["arrays_summarised"] == 2


def test_fbx_binary_75_zlib_matches_74():
    rep, md = conv("cube_bin75_zlib.fbx")
    d = _check_fbx_scene(rep, md)
    assert d["container"]["record_width"] == "64-bit" and d["container"]["version"] == 7500
    gridv = next(x for x in _node(d, "Objects")["children"] if x["name"] == "Geometry" and x["props"][1] == "Geometry::Grid")
    big = next(x for x in gridv["children"] if x["name"] == "Vertices")["props"][0]
    assert big["encoding"] == "zlib" and big["stored_bytes"] < 36000 and len(zlib.decompress(big["raw"].data)) == 36000
    r74, _ = conv("cube_bin74.fbx")
    strip = lambda x: {k: v for k, v in x.items() if k not in ("container",)}  # noqa: E731
    a, b = json.dumps(strip(r74.to_json(Options())["data"]), sort_keys=True), json.dumps(strip(rep.to_json(Options())["data"]), sort_keys=True)
    assert json.loads(a)["objects"] == json.loads(b)["objects"] and json.loads(a)["scene"] == json.loads(b)["scene"]


def test_fbx_ascii_74_same_semantics():
    rep, md = conv("cube_ascii74.fbx")
    d = _check_fbx_scene(rep, md)
    assert d["container"]["kind"] == "ascii" and d["container"]["version"] == 7400 and len(d["text"]) > 1000
    rb, _ = conv("cube_bin74.fbx")
    for k in ("scene", "animation", "skins", "material_links", "takes"):
        assert d[k] == rb.data[k], k
    ga, gb = obj(rep, "Geometry", "Cube"), obj(rb, "Geometry", "Cube")
    assert ga["geometry"] == gb["geometry"]
    big = next(x for x in next(x for x in _node(d, "Objects")["children"] if x["name"] == "Geometry" and x["props"][1] == "Geometry::Grid")["children"]
               if x["name"] == "Vertices")["props"][0]
    assert big["count"] == 4500 and big["raw"] == "values are in the FBX text blob"


def test_fbx_ascii_61_properties60_and_named_connections():
    rep, md = conv("tri_ascii61.fbx")
    assert rep.format_id == "fbx" and not rep.errors and not rep.warnings
    s = rep.summary
    assert (s["version"], s["up_axis"], s["unit"], s["models"], s["vertices"], s["polygons"]) == (6100, "+Z", "inch", 1, 8, 6)
    root = rep.data["scene"]
    assert root["root"] == "Model::Scene" and root["roots"][0]["id"] == "Model::Tri" and root["roots"][0]["T"] == [0.5, 0, -2]
    g = obj(rep, "Model", "Tri")["geometry"]
    assert g["face_sizes"] == {"triangles": 2, "quads": 4}      # multi-line FBX 6 list joined
    assert obj(rep, "Model", "Tri")["model"]["Shading"] == "Y"


def test_fbx_sniffing():
    b74 = open(os.path.join(M, "cube_bin74.fbx"), "rb").read()
    assert pick(b74, "noext").id == "fbx"
    asc = open(os.path.join(M, "cube_ascii74.fbx"), "rb").read()
    assert pick(asc, "scene.txt").id == "fbx"
    assert pick(b"; just a comment\nhello\n", "a.txt").id != "fbx"
    assert pick(b"Kaydara is a name in a text file\n", "a.txt").id != "fbx"


def test_fbx_c_property_letters_and_c_arrays():
    # hand-build a tiny file: one node with C='T' (0x54) and a 'c' byte array (both seen in real exporters)
    body = b"C" + b"T" + b"c" + struct.pack("<III", 3, 0, 3) + b"\x01\x02\x03"
    name = b"Odd"
    rec = struct.pack("<IIIB", 27 + 13 + len(name) + len(body), 2, len(body), len(name)) + name + body
    f = b"Kaydara FBX Binary  \x00\x1a\x00" + struct.pack("<I", 7400) + rec + bytes(13)
    rep = convert_bytes(f, "odd.fbx")
    assert rep.format_id == "fbx" and not rep.errors
    n = rep.data["nodes"][0]
    assert n["types"] == "Cc" and n["props"] == ["T", [1, 2, 3]]


def _fbx_with_props(body, nprops):
    name = b"X"
    rec = struct.pack("<IIIB", 27 + 13 + 1 + len(body), nprops, len(body), 1) + name + body
    return b"Kaydara FBX Binary  \x00\x1a\x00" + struct.pack("<I", 7400) + rec + bytes(13)


def test_fbx_hostile_inputs():
    # zlib bomb in an array: declared 1e9 doubles -> budget, stored bytes kept
    bomb = zlib.compress(bytes(4 << 20))
    rep = convert_bytes(_fbx_with_props(b"d" + struct.pack("<III", 10 ** 9, 1, len(bomb)) + bomb, 1), "bomb.fbx")
    a = rep.data["nodes"][0]["props"][0]
    assert a["problem"] == "not decoded (budget)" and len(a["raw"]) == len(bomb) and rep.stats.get("budget_exceeded")
    # array declaring more elements than the inflated data holds
    small = zlib.compress(struct.pack("<3d", 1, 2, 3))
    rep = convert_bytes(_fbx_with_props(b"d" + struct.pack("<III", 5, 1, len(small)) + small, 1), "short.fbx")
    a = rep.data["nodes"][0]["props"][0]
    assert a["problem"].startswith("decoded 24 bytes") and a["decoded"] == 3
    # broken zlib, unknown type code, string past the node, bad end offset, truncated file
    rep = convert_bytes(_fbx_with_props(b"d" + struct.pack("<III", 2, 1, 4) + b"xxxx", 1), "z.fbx")
    assert rep.format_id == "fbx" and any("zlib" in e["error"] for e in rep.errors)
    rep = convert_bytes(_fbx_with_props(b"Q1234", 1), "q.fbx")
    assert any("unknown property type" in e["error"] for e in rep.errors) and rep.unparsed
    rep = convert_bytes(_fbx_with_props(b"S" + struct.pack("<I", 999) + b"ab", 1), "s.fbx")
    assert any("runs past" in e["error"] for e in rep.errors)
    full = open(os.path.join(M, "cube_bin75_zlib.fbx"), "rb").read()
    for cut in (20, 27, 40, 500, len(full) // 2, len(full) - 200):
        rep = convert_bytes(full[:cut], "cut.fbx")
        assert rep.format_id == "fbx" and (rep.errors or rep.warnings)
        render(rep)
    bad = bytearray(full)
    struct.pack_into("<Q", bad, 27, 2 ** 62)
    rep = convert_bytes(bytes(bad), "bad.fbx")
    assert any("beyond file size" in e["error"] for e in rep.errors)


def test_fbx_ascii_hostile():
    deep = b"; FBX 7.4.0 project file\n" + b"A: {\n" * 200 + b"}\n" * 200
    rep = convert_bytes(deep, "deep.fbx")
    assert rep.format_id == "fbx" and any("nesting deeper" in e["error"] for e in rep.errors)
    rep = convert_bytes(b"; FBX 7.4.0 project file\nObjects: {\n Model: 1, \"Model::X\", \"Mesh\" {\n Vertices: *9 {\n a: 1,2\n", "trunc.fbx")
    assert rep.format_id == "fbx" and rep.warnings
    render(rep)
    rep = convert_bytes(b"; FBX 7.4.0 project file\n} } ?? \"unterminated\n@@@\n", "junk.fbx")
    assert rep.format_id == "fbx"
    render(rep)


def test_fbx_inline_budget(monkeypatch):
    from a2t.formats import fbx
    monkeypatch.setattr(fbx, "MAX_INLINE_TOTAL", 10)
    monkeypatch.setattr(fbx, "MAX_KEY_VALUES", 2)
    rep, _ = conv("cube_bin74.fbx")
    assert any("FBX array values inlined" in w for w in rep.warnings)
    c = obj(rep, "AnimationCurve", "")["curve"]
    assert c["times_seconds"] == [0.0, 1.0] and c["keys_omitted"] == 1


def test_fbx_animation_curve_and_ticks():
    from a2t.formats.fbx import TICKS, secs
    assert secs(TICKS * 3) == 3.0 and secs(TICKS // 2) == 0.5 and secs(None) is None


# ------------------------------------------------------------------ STL
def test_stl_ascii_solids_degenerate_topology():
    rep, md = conv("tetra_ascii.stl")
    assert rep.format_id == "stl" and not rep.errors
    s = rep.summary
    assert (s["encoding"], s["triangles"], s["degenerate_triangles"], s["unique_vertices"]) == ("ascii", 5, 1, 6)
    assert s["solids"] == ["tetra", "degenerate_part"] and s["closed"] is False
    d = rep.data
    assert d["solids"][0]["facets"] == 4 and d["solids"][0]["endsolid"] == "tetra" and d["normals"]["zero"] == 1
    assert d["bounds"]["max"] == [6.0, 5.0, 5.0] and len(d["text"]) == os.path.getsize(os.path.join(M, "tetra_ascii.stl"))
    assert "Triangles (first 5 of 5)" in md


def test_stl_binary_and_solid_header():
    for name in ("tetra_binary.stl", "tetra_binary_solid_header.stl"):
        rep, md = conv(name)
        assert rep.format_id == "stl" and not rep.errors
        d = rep.data
        assert d["encoding"] == "binary" and d["triangles"] == 5 and d["declared_triangles"] == 5
        assert d["normals"]["opposite_to_winding"] == 1 and d["unique_vertices"] == 7
        assert d["attribute_bytes"]["nonzero"] == 1 and d["attribute_bytes"]["rgb555_colored_triangles (bit 15 set, VisCAM/SolidView)"] == 1
        assert d["triangles_listed"][0]["attribute"] == 0xFC00 and d["surface_area"] == 2.866025
        assert any("against the vertex winding" in w for w in rep.warnings)
    assert "header starts with 'solid'" in d["note"] and d["header_text"].startswith("solid this binary")
    assert pick(open(os.path.join(M, "tetra_binary_solid_header.stl"), "rb").read(), "noext").id == "stl"


def test_stl_closed_mesh_volume_and_budget(monkeypatch):
    tris = G.TET
    b = b"x" * 80 + struct.pack("<I", 4) + b"".join(struct.pack("<12fH", 0, 0, 0, *a, *bb, *c, 0) for a, bb, c in tris)
    rep = convert_bytes(b, "t.stl")
    assert rep.data["topology"]["closed"] is True and rep.data["signed_volume"] == 0.166667
    from a2t.formats import mesh3d
    monkeypatch.setattr(mesh3d, "MAX_LIST_TRIS", 2)
    rep = convert_bytes(b, "t.stl")
    assert len(rep.data["triangles_listed"]) == 2 and len(rep.data["triangle_records"]) == 200


def test_stl_hostile_and_sniffing():
    rep = convert_bytes(b"x" * 80 + struct.pack("<I", 0xFFFFFFFF) + bytes(120), "huge.stl")
    assert rep.format_id == "stl" and rep.data["triangles"] == 2 and any("declares" in w for w in rep.warnings)
    assert convert_bytes(b"solid x\n facet normal 0 0 1\n  outer loop\n   vertex 0 0 0\n", "t.stl").warnings
    assert convert_bytes(b"\0" * 30, "t.stl").errors
    # plain text that happens to start with "solid" is not STL
    assert pick(b"solid arguments are needed here\nand some more prose\n", "notes.txt").id != "stl"
    assert pick(b"solid x\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\n", "noext").id == "stl"


# ------------------------------------------------------------------ PLY
@pytest.mark.parametrize("name,fmt", [("pyramid_ascii.ply", "ascii"), ("pyramid_le.ply", "binary_little_endian"), ("pyramid_be.ply", "binary_big_endian")])
def test_ply_three_encodings(name, fmt):
    rep, md = conv(name)
    assert rep.format_id == "ply" and not rep.errors and not rep.unparsed
    s = rep.summary
    assert s["format"] == fmt and s["vertices"] == 5 and s["faces"] == 5
    assert s["face_sizes"] == {"triangles": 4, "quads": 1} and s["triangles_after_fan_triangulation"] == 6
    assert s["colors"] == ["red", "green", "blue"] and s["normals"] is False
    assert s["bounds"] == {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 2.0], "size": [1.0, 1.0, 2.0]}
    assert s["comments"] == ["made by a2t gen_3d_more_samples"] and s["obj_info"] == ["pyramid with colours"]
    v, f = rep.data["elements"]
    assert v["rows"][4] == [0.5, 0.5, 2.0, 10, 20, 30] and f["rows"][0] == [[0, 1, 2, 3], 0]
    assert f["properties"][0] == {"name": "vertex_indices", "list": True, "count_type": "uchar", "type": "int"}
    assert f["columns"]["vertex_indices"]["list_sizes"] == {3: 4, 4: 1}
    assert "## Elements" in md and "list<uchar,int> vertex_indices" in md


def test_ply_budget_and_hostile(monkeypatch):
    from a2t.formats import mesh3d
    monkeypatch.setattr(mesh3d, "MAX_INLINE_VALUES", 5)
    rep, _ = conv("pyramid_le.ply")
    v = rep.data["elements"][0]
    assert "rows" not in v and v["raw"].offset is not None and v["columns"]["z"] == {"min": 0.0, "max": 2.0}
    monkeypatch.undo()
    h = b"ply\nformat binary_little_endian 1.0\nelement vertex 1000000000000\nproperty float x\nend_header\n" + bytes(12)
    rep = convert_bytes(h, "h.ply")
    assert rep.format_id == "ply" and rep.errors and rep.data["elements"][0]["decoded"] == 3
    h = b"ply\nformat binary_big_endian 1.0\nelement face 2\nproperty list uchar int vertex_indices\nend_header\n\xff\0\0\0\1"
    rep = convert_bytes(h, "l.ply")
    assert rep.errors and rep.format_id == "ply"
    rep = convert_bytes(b"ply\nformat ascii 1.0\nelement vertex 2\nproperty int x\nend_header\n1\n2.5\n", "f.ply")
    assert rep.data["elements"][0]["rows"] == [[1], [2.5]] and any("non-integer" in w for w in rep.warnings)
    rep = convert_bytes(b"ply\nformat ascii 1.0\nelement vertex 2\nproperty weird x\n", "n.ply")
    assert rep.errors
    rep = convert_bytes(b"ply\nformat foo 1.0\nend_header\n", "n.ply")
    assert any("unknown PLY format" in e["error"] for e in rep.errors)


# ------------------------------------------------------------------ COLLADA / 3DS
def test_collada_scene():
    rep, md = conv("scene.dae")
    assert rep.format_id == "collada" and not rep.errors
    s = rep.summary
    assert (s["version"], s["authoring_tool"], s["up_axis"], s["unit"]) == ("1.4.1", "gen_3d_more_samples", "Z_UP", {"name": "centimeter", "meter": "0.01"})
    assert (s["geometries"], s["positions"], s["primitives"], s["materials"], s["cameras"], s["lights"], s["scene_nodes"], s["animation_channels"]) == (1, 4, 3, 1, 1, 1, 4, 1)
    d = rep.data
    g = d["geometries"][0]
    assert g["bounds"]["max"] == [1.0, 1.0, 2.0] and [p["type"] for p in g["primitives"]] == ["triangles", "polylist"]
    assert g["primitives"][1]["polygon_sizes"] == {"4": 1}
    assert d["effects"][0]["shading"] == "phong" and d["effects"][0]["values"]["diffuse"] == [0.8, 0.1, 0.1, 1.0]
    root = d["visual_scenes"][0]["nodes"][0]
    tri = root["children"][0]
    assert root["transforms"] == [{"translate": [1.0, 2.0, 3.0], "sid": "t"}]
    assert tri["instances"][0] == {"type": "geometry", "url": "tri-geo", "materials": {"mat0": "red-mat"}}
    a = d["animations"][0]
    assert a["target"] == "TriNode/rotZ.ANGLE" and a["keyframes"] == 3 and a["time_range"] == [0.0, 2.5] and a["interpolations"] == ["LINEAR"]
    assert d["scene"] == {"instance_visual_scene": "Scene"}
    assert "## Scene hierarchy" in md and "TriNode" in md


def test_collada_decimal_comma_and_hostile():
    dae = open(os.path.join(M, "scene.dae"), "rb").read().replace(b"0 0 0 1 0 0 0 1 0 0 0 2", b"0,5 0 0 1 0 0 0 1 0 0 0 2")
    rep = convert_bytes(dae, "c.dae")
    assert rep.data["geometries"][0]["bounds"]["min"][0] == 0.0 and any("decimal comma" in w for w in rep.warnings)
    bomb = b'<?xml version="1.0"?><!DOCTYPE c [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]><COLLADA version="1.4.1"><asset><up_axis>&b;</up_axis></asset></COLLADA>'
    rep = convert_bytes(bomb, "b.dae")
    assert rep.format_id == "collada" and any("DOCTYPE" in w for w in rep.warnings)
    rep = convert_bytes(dae[: len(dae) // 2], "half.dae")
    assert rep.format_id == "collada" and rep.errors and len(rep.data["text"]) == len(dae) // 2
    assert pick(dae, "scene.xml").id == "collada"
    assert pick(b'<?xml version="1.0"?><root/>', "a.xml").id != "collada"


def test_3ds_chunks():
    rep, md = conv("quad.3ds")
    assert rep.format_id == "3ds" and not rep.errors and not rep.unparsed
    s = rep.summary
    assert (s["version"], s["mesh_version"], s["master_scale"], s["meshes"], s["vertices"], s["faces"], s["lights"], s["materials"], s["keyframer_nodes"]) == (3, 3, 1.0, 1, 4, 2, 1, 1, 1)
    q = rep.data["objects"][0]
    assert q["name"] == "Quad" and q["uvs"] == 4 and q["face_materials"] == {"Red": 2} and q["bounds"]["max"] == [1.0, 1.0, 0.0]
    assert q["matrix"][0] == 1.0
    m = rep.data["materials"][0]
    assert m == {"name": "Red", "diffuse": [204, 25, 25], "shininess": 40, "maps": {"texmap": "red.png"}}
    k = rep.data["keyframer_nodes"][0]
    assert k["name"] == "Quad" and k["parent"] == -1 and k["pos_keys"] == 2
    assert rep.data["chunks"][0]["name"] == "MAIN3DS" and "## Objects" in md


def test_3ds_hostile():
    data = open(os.path.join(M, "quad.3ds"), "rb").read()
    bad = bytearray(data)
    struct.pack_into("<I", bad, 8, 0xFFFFFF)      # version chunk length way past the parent
    rep = convert_bytes(bytes(bad), "b.3ds")
    assert rep.format_id == "3ds" and rep.errors
    for cut in (7, 30, len(data) // 2, len(data) - 3):
        rep = convert_bytes(data[:cut], "c.3ds")
        render(rep)
    assert pick(b"MM hello == world, plain text\n" * 3, "a.txt").id != "3ds"


def test_generator_is_deterministic(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "M", str(tmp_path))
    G.main()
    for f in os.listdir(tmp_path):
        assert open(os.path.join(tmp_path, f), "rb").read() == open(os.path.join(M, f), "rb").read(), f


def test_crosscheck_against_reference_libraries():
    """numpy-stl / trimesh / plyfile / pycollada in the dev venv (skipped when that interpreter is absent)."""
    import subprocess
    py = os.environ.get("A2T_DEVVENV_PY", "/workspace/a2t-devvenv/bin/python")
    if not os.path.exists(py) or subprocess.run([py, "-c", "import stl, trimesh, plyfile, collada"], capture_output=True).returncode:
        pytest.skip("dev venv with numpy-stl/trimesh/plyfile/pycollada not available")
    files = [os.path.join(M, f) for f in sorted(os.listdir(M)) if f.endswith((".stl", ".ply", ".dae"))]
    r = subprocess.run([py, os.path.join(ROOT, "tools", "crosscheck_3d_more.py"), *files], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count("\nOK ") + r.stdout.startswith("OK ") == len(files)
