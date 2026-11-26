"""Unity Mesh / Sprite decoding (a2t.formats.unity_mesh) on tests/samples/unity/tt_mesh.assets + UnityPy cross-check
(real corpus + synthetic sample) when the dev venv is present."""
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from a2t.registry import convert_file  # noqa: E402
from a2t.formats import unity_mesh as M  # noqa: E402
import gen_unity_samples as G  # noqa: E402

S = os.path.join(ROOT, "tests", "samples", "unity", "tt_mesh.assets")
DEVPY = os.environ.get("A2T_DEVVENV_PYTHON", "/workspace/a2t-devvenv/bin/python")
REAL = "/workspace/a2t-realcorpus/unity"


@pytest.fixture(scope="module")
def rep():
    r = convert_file(S)
    assert r.format_id == "unity_serialized" and not r.errors
    return r


def objs(rep):
    return {o["name"]: o for o in rep.data["objects"]}


def test_mixed_mesh_streams_formats_and_submeshes(rep):
    o = objs(rep)["mixed"]
    ex = o["extracted"]
    assert ex["kind"] == "Mesh" and ex["vertex_count"] == 6 and ex["format_table"].startswith("VertexFormat (2019+)")
    assert [s["offset"] for s in ex["streams"]] == [0, 144] and [s["stride"] for s in ex["streams"]] == [24, 16]
    assert {c["semantic"]: c["format"] for c in ex["channels"]} == {
        "position": "Float", "normal": "Float16", "color": "UNorm8", "uv0": "Float", "uv1": "UNorm16", "blend_indices": "UInt8"}
    assert ex["index_buffer"] == {"format": "UInt32", "count": 12, "bytes": 48}
    assert [(s["topology"], s["primitives"], s["base_vertex"]) for s in ex["submeshes"]] == \
        [("triangles", 2, 0), ("quads", 1, 2), ("lines", 1, 0)]
    info, attrs, fg = M.decode_arrays(o["fields"], "2020.3.1f1")
    for sem, want in G.MESH_MIXED.items():
        assert attrs[sem] == [tuple(x) for x in want], sem
    assert [f for _, _, f in fg] == [[(0, 1, 2), (0, 2, 3)], [(2, 3, 4, 5)], [(4, 5)]]
    obj = rep.children[ex["child"]]
    assert obj.format_id == "obj" and obj.summary["vertices"] == 6 and obj.summary["normals"] == 6
    csv = rep.children[ex["vertices_csv_child"]]
    assert csv.format_id == "csv"


def test_obj_text_lossless_and_topologies(rep):
    o = objs(rep)["mixed"]
    _, obj, csv = M.decode_mesh(o["fields"], "2020.3.1f1")
    lines = obj.splitlines()
    assert "v 0.5 2 -0.25" in lines and "vt 0.25 0.75" in lines and "vn -1 0.25 0" in lines
    assert "f 1/1/1 2/2/2 3/3/3" in lines and "f 3/3/3 4/4/4 5/5/5 6/6/6" in lines and "l 5/5 6/6" in lines
    head = csv.splitlines()[0].split(",")
    assert head[:4] == ["vertex", "position.x", "position.y", "position.z"] and "blend_indices.w" in head and "color.a" in head
    assert csv.splitlines()[6].endswith(",255,254,253,252")
    assert M.f32(0.1) == "0.1" and M.f32(1 / 3) == "0.33333333" and M.f32(2.0) == "2" and M.f32(5) == "5"
    assert M.f32(50.0) == "50" and M.f32(1200.0) == "1200" and M.f32(1e-5) == "1e-05" and M.f32(3e20) == "3e+20"


def test_strip_and_packed_meshes(rep):
    o = objs(rep)
    _, attrs, fg = M.decode_arrays(o["strip16"]["fields"], "2020.3.1f1")
    assert fg == [(0, "triangle_strip", [(0, 1, 2), (2, 1, 3)])]
    ex = o["packed"]["extracted"]
    assert ex["compressed_mesh"] == {"vertex_count": 3, "channels": ["position", "uv0"], "triangle_indices": 3}
    assert ex["index_source"] == "m_CompressedMesh.m_Triangles"
    _, attrs, fg = M.decode_arrays(o["packed"]["fields"], "2020.3.1f1")
    want = [x * 2.0 / 255 - 1.0 for x in G.PACKED["verts"]]
    assert [c for p in attrs["position"] for c in p] == pytest.approx(want)
    assert [c for p in attrs["uv0"] for c in p] == pytest.approx([x / 15 for x in G.PACKED["uv"]])
    assert fg[0][2] == [(0, 1, 2)]


def test_sprite_rect_pivot_settings_and_texture_ref(rep):
    ex = objs(rep)["icon"]["extracted"]
    assert ex["kind"] == "Sprite" and ex["rect"] == [0.0, 0.0, 2.0, 2.0] and ex["pivot"] == [0.5, 0.25]
    assert ex["pixels_to_units"] == 2.0 and ex["border"] == [1.0, 0.0, 1.0, 0.0]
    assert ex["texture"] == {"file_id": 0, "path_id": 5, "class": "Texture2D", "name": "icon_tex"}
    assert ex["settings"] == {"raw": 81, "packed": True, "packing_mode": "tight", "packing_rotation": "rotate_90", "mesh_type": "full_rect"}
    assert ex["physics_shape"] == {"paths": 1, "points": 3}
    assert ex["mesh"]["vertex_count"] == 4 and ex["mesh"]["submeshes"][0]["primitives"] == 2
    assert rep.children[ex["mesh"]["child"]].summary["faces"] == 2


SK = os.path.join(ROOT, "tests", "samples", "unity", "tt_skinned_mesh.assets")


def test_skinned_mesh_bones_bind_poses_and_weights():
    r = convert_file(SK)
    assert not r.errors
    ex = objs(r)["skinned"]["extracted"]
    sk = ex["skin"]
    assert [(b["index"], b["path"], b["name"]) for b in sk["bones"]] == [
        (0, "root", "root"), (1, "root/arm", "arm"), (2, "root/arm/hand", "hand")]
    assert sk["bones"][2]["bind_pose"] == [[1, 0, 0, -1], [0, 1, 0, -1], [0, 0, 1, 0], [0, 0, 0, 1]]
    assert sk["root_bone_path"] == "root" and sk["weights_source"].startswith("m_Skin")
    info, attrs, _ = M.decode_arrays(objs(r)["skinned"]["fields"], "2018.4.36f1")
    assert attrs["blend_weight"][2] == (0.25, 0.25, 0.5, 0.0) and attrs["blend_indices"][2] == (0, 1, 2, 0)
    csv = r.children[ex["vertices_csv_child"]].data["text"].splitlines()
    head = csv[0].split(",")
    assert "blend_weight.x" in head and "blend_indices.w" in head
    row = dict(zip(head, csv[2].split(",")))
    assert (row["blend_weight.x"], row["blend_weight.y"], row["blend_indices.y"]) == ("0.5", "0.5", "1")


def test_skinned_mesh_blend_shapes_json_and_csv():
    r = convert_file(SK)
    ex = objs(r)["skinned"]["extracted"]
    bs = ex["blend_shapes"]
    assert (bs["channel_count"], bs["shape_count"], bs["vertex_deltas"]) == (2, 3, 3)
    assert [(c["name"], [f["weight"] for f in c["frames"]]) for c in bs["channels"]] == [
        ("blendShape.smile", [50.0, 100.0]), ("blendShape.squash", [100.0])]
    assert bs["channels"][1]["frames"][0]["has_normals"] is True
    csv = r.children[ex["blend_shapes_csv_child"]]
    assert csv.format_id == "csv" and csv.data["header"][:4] == ["channel", "frame", "weight", "vertex"]
    assert csv.data["rows"][1][:6] == ["blendShape.smile", "1", "100", "2", "0", "0.5"]
    assert csv.data["rows"][2][4] == "-0.5" and csv.data["rows"][2][9] == "1"


def test_skin_without_avatar_or_shapes():
    v = {"m_Name": "s", "m_BindPose": [{f"e{i}{j}": float(i == j) for i in range(4) for j in range(4)}],
         "m_BoneNameHashes": [123], "m_RootBoneNameHash": 0, "m_SubMeshes": [], "m_IndexBuffer": b"",
         "m_VertexData": {"m_VertexCount": 0, "m_Channels": [], "m_DataSize": b""}}
    info, _, _ = M.decode_mesh(v, "2018.4.1f1")
    b = info["skin"]["bones"][0]
    assert b["name_hash"] == 123 and "path" not in b and b["bind_pose"][3] == [0, 0, 0, 1]
    assert "blend_shapes" not in info or not info["blend_shapes"]
    assert M.blend_shape_csv(v) is None


def test_hostile_vertex_data_is_reported_not_crashing():
    v = {"m_Name": "bad", "m_VertexData": {"m_VertexCount": 1000, "m_Channels": [{"stream": 0, "offset": 0, "format": 0, "dimension": 3}],
                                          "m_DataSize": b"\0" * 10}, "m_SubMeshes": [], "m_IndexBuffer": b""}
    with pytest.raises(ValueError):
        M.decode_mesh(v, "2020.3.1f1")
    v["m_VertexData"]["m_Channels"][0]["format"] = 99   # unknown format: channel listed, not decoded
    info, obj, _ = M.decode_mesh(v, "2020.3.1f1")
    assert info["channels"][0]["format"] == "unknown(99)" and obj is None


def test_crosscheck_with_unitypy():
    if not os.path.exists(DEVPY) or subprocess.run([DEVPY, "-c", "import UnityPy"], capture_output=True).returncode:
        pytest.skip("dev venv with UnityPy not available")
    real = {"xinzexi_2_n_tex": 2, "atlas_test": 7, "banner_1": 1}     # Mesh + Sprite objects per corpus file
    present = [f for f in real if os.path.exists(os.path.join(REAL, f))]
    files = [S, SK] + [os.path.join(REAL, f) for f in present]
    p = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_unity_mesh.py")] + files, capture_output=True, text=True, timeout=600)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    assert p.stdout.strip().splitlines()[-1] == f"OK {5 + sum(real[f] for f in present)}"
