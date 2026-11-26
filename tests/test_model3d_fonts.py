import json
import os
import struct
import subprocess
import sys
import time

from conftest import SAMPLES
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

M = os.path.join(SAMPLES, "model3d")
F = os.path.join(SAMPLES, "fonts")


def conv(*p):
    return convert_file(os.path.join(*p), Options())


def _check_scene(rep):
    assert rep.format_id == "gltf" and not rep.errors
    s = rep.summary
    assert (s["nodes"], s["meshes"], s["vertices"], s["triangles"], s["skins"], s["animations"], s["lights"]) == (6, 1, 4, 2, 1, 1, 1)
    d = rep.data
    root = d["scenes"][0]["roots"][0]
    assert root["name"] == "Root" and [c["name"] for c in root["children"]] == ["Body", "Arm"]
    assert root["children"][1]["children"][0]["name"] == "Hand"
    assert d["nodes_not_in_any_scene"] == [5]
    assert d["nodes"][1]["scale"] == [2, 2, 2] and d["nodes"][2]["matrix"][12] == 5
    p = d["meshes"][0]["primitives"][0]
    assert p["bounds"] == {"min": [0.0, 0.0, 0.0], "max": [1.0, 2.0, 3.0], "from": "computed from buffer data"}
    assert list(p["attributes"]) == ["POSITION", "TEXCOORD_0"] and p["indices"]["count"] == 6 and p["morph_targets"] == [["POSITION"]]
    m = d["materials"][0]
    assert m["pbrMetallicRoughness"]["metallicFactor"] == 0.9 and m["extensions"]["KHR_materials_emissive_strength"]["emissiveStrength"] == 3.0
    assert d["samplers"][0]["minFilter"] == "LINEAR_MIPMAP_LINEAR" and d["samplers"][0]["wrapT"] == "CLAMP_TO_EDGE"
    sk = d["skins"][0]
    assert sk["joint_names"] == ["Arm", "Hand"] and sk["inverseBindMatrices"]["matrices"][0][0] == 1.0
    a = d["animations"][0]
    assert a["channels"][0]["node_name"] == "Arm" and a["channels"][0]["path"] == "rotation"
    smp = a["samplers"][0]
    assert smp["keyframes"] == 3 and smp["times"] == [0.0, 0.5, 1.25] and a["time_range"] == [0.0, 1.25]
    assert smp["values"][1] == [0.0, 0.707107, 0.0, 0.707107]
    assert d["cameras"][0]["perspective"]["yfov"] == 0.8 and d["lights"][0]["type"] == "spot"
    assert d["images"][1]["source"].startswith("external file")
    assert [c.format_id for c in rep.children] == ["png"]
    md = render(rep)
    assert "Scene hierarchy" in md and "Arm.rotation" in md and "Red metal" in md
    json.dumps(rep.to_json(Options()))


def test_gltf_json_with_data_uris():
    rep = conv(M, "scene.gltf")
    _check_scene(rep)
    assert rep.data["buffers"][0]["source"] == "data URI" and rep.data["images"][0]["source"] == "data URI"


def test_glb_chunks_and_buffer_view_image():
    rep = conv(M, "scene.glb")
    _check_scene(rep)
    ch = rep.data["container"]["chunks"]
    assert [c["type"] for c in ch] == ["JSON", "BIN\0", "XTRA"] and len(ch[2]["raw"]) == 4
    assert rep.data["images"][0]["source"] == "bufferView 6"


def test_gltf_keyframe_budget(monkeypatch):
    from a2t.formats import model3d
    monkeypatch.setattr(model3d, "MAX_KEYFRAME_VALUES", 4)
    rep = conv(M, "scene.glb")
    smp = rep.data["animations"][0]["samplers"][0]
    assert len(smp["values"]) == 1 and smp["values_omitted"] == 2 and rep.stats.get("budget_exceeded")


def test_gltf_hostile_indices_and_truncation():
    doc = {"asset": {"version": "2.0"}, "scenes": [{"nodes": [0, 99]}], "nodes": [{"children": [0]}],
           "meshes": [{"primitives": [{"attributes": {"POSITION": 7}, "indices": "x"}]}],
           "accessors": [{"bufferView": 0, "componentType": 5126, "count": 10 ** 9, "type": "VEC3"}],
           "bufferViews": [{"buffer": 0, "byteLength": 12}], "buffers": [{"byteLength": 12, "uri": "data:,abc"}],
           "animations": [{"samplers": [{"input": 0, "output": 0}], "channels": [{"sampler": 5, "target": {"node": -1}}]}]}
    rep = convert_bytes(json.dumps(doc).encode(), "x.gltf")
    assert rep.format_id == "gltf" and not rep.errors
    assert rep.data["scenes"][0]["roots"][1]["problem"] == "bad node index"
    assert rep.data["scenes"][0]["roots"][0]["children"][0]["problem"] == "cycle or depth limit"
    render(rep)
    glb = open(os.path.join(M, "scene.glb"), "rb").read()
    rep = convert_bytes(glb[:200], "x.glb")
    assert rep.format_id == "gltf" and rep.errors


def test_obj_and_mtl():
    rep = conv(M, "cube.obj")
    assert rep.format_id == "obj" and not rep.errors
    s = rep.summary
    assert (s["vertices"], s["uvs"], s["normals"], s["faces"], s["lines"], s["objects"]) == (9, 3, 2, 4, 1, 2)
    assert s["bounds"]["min"] == [-1.0, -1.0, -1.0] and s["bounds"]["max"] == [3.0, 3.0, 3.0]
    assert rep.data["face_shapes"] == {"triangles": 2, "quads": 1, "ngons": 1}
    assert rep.data["materials_used"] == {"Red": 1, "Blue": 1} and rep.data["negative_index_refs"] == 3
    g = rep.data["groups"]
    assert [(x["object"], x["material"], x["faces"]) for x in g] == [("Cube", "Red", 2), ("Cube", "Blue", 1), ("Line", "Blue", 1)]
    assert g[0]["groups"] == ["front", "back"]
    rep = conv(M, "cube.mtl")
    assert rep.format_id == "mtl"
    red = rep.data["materials"][0]
    assert red["Kd"] == [0.8, 0.1, 0.1] and red["Ns"] == 96 and red["illum"] == 2 and red["maps"]["map_Kd"]["file"] == "red.png"
    assert rep.summary["texture_maps"] == ["blue_n.png", "red.png"]


def _check_font(rep):
    s = rep.summary
    assert (s["family"], s["style"], s["glyphs"], s["weight"], s["vendor"], s["code_points"]) == ("Tiny A2T", "Regular", 5, 700, "Q0ID", 4)
    assert s["blocks"] == ["Basic Latin", "Cyrillic"] and s["kern_pairs"] == 2
    d = rep.data
    assert d["cmap"]["unicode"]["ranges"] == ["U+0041-U+0042", "U+0410", "U+0416"]
    assert d["kern"]["subtables"][0]["listed"][0] == {"left": "A", "right": "B", "value": -80}
    assert d["post"]["italicAngle"] == -12.0 and d["OS/2"]["embedding"] == "editable"
    assert any(r["string"] == "© q0s test ✓" for r in d["name"]["records"])
    assert all(t.get("checksum_ok", True) for t in d["table_directory"])
    render(rep)


def test_ttf_and_woff():
    rep = conv(F, "tiny.ttf")
    assert rep.format_id == "font" and not rep.errors
    _check_font(rep)
    rep = conv(F, "tiny.woff")
    assert rep.format_id == "font" and not rep.errors and rep.summary["kind"] == "WOFF (TrueType)"
    _check_font(rep)
    assert "vendor name='q0s'" in rep.data["woff"]["metadata_xml"]


def test_woff2_placeholder_stream_kept_raw():
    # tiny.woff2 has a valid header + directory but a placeholder (non-Brotli) stream: reported, kept raw
    rep = conv(F, "tiny.woff2")
    assert rep.format_id == "font" and rep.summary["tables"] == 8
    tags = [t["tag"] for t in rep.data["table_directory"]]
    assert tags[:2] == ["cmap", "head"] and "kern" in tags
    assert any("Brotli" in w for w in rep.warnings) and len(rep.data["file"]) == os.path.getsize(os.path.join(F, "tiny.woff2"))
    assert rep.data["woff2"]["brotli"].startswith("undecodable")


def test_real_system_font_if_present():
    p = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    if not os.path.exists(p):
        return
    rep = convert_file(p)
    assert rep.summary["family"] == "DejaVu Sans" and rep.summary["glyphs"] > 1000 and rep.summary["code_points"] > 1000
    assert rep.summary["outlines"] == "TrueType (glyf)" and "GPOS" in rep.summary["kerning"]


def test_crosscheck_office_soffice_runner_kills_and_times_out(tmp_path, monkeypatch):
    sys.path.insert(0, os.path.join(os.path.dirname(SAMPLES), "..", "tools"))
    import crosscheck_office as C
    monkeypatch.setattr(C, "SOFFICE_TIMEOUT", 1)
    t = time.time()
    # a child that forks a grandchild (like the soffice wrapper -> soffice.bin) and sleeps forever
    rc = C.run_soffice(["sh", "-c", "sleep 300 & sleep 300"], str(tmp_path / "prof"))
    assert rc == "timeout" and time.time() - t < 20
    out = subprocess.run(["pgrep", "-f", "sleep 300"], capture_output=True, text=True).stdout.split()
    assert not out
