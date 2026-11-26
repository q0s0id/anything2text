"""Unity SerializedFile: object table, type trees (common + local strings), generic field decoding, TextAsset /
Texture2D / AudioClip extraction (inline, .resS / .resource siblings, inside UnityFS), no-type-tree and big-endian
files; UnityPy cross-check when the dev venv is present."""
import json
import os
import struct
import subprocess
import sys
import zlib

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from a2t.core import Options  # noqa: E402
from a2t.markdown import render  # noqa: E402
from a2t.registry import convert_bytes, convert_file  # noqa: E402
import gen_unity_samples as G  # noqa: E402

S = os.path.join(ROOT, "tests", "samples", "unity")
DEVPY = os.environ.get("A2T_DEVVENV_PYTHON", "/workspace/a2t-devvenv/bin/python")


def conv(name):
    return convert_file(os.path.join(S, name))


def png_pixels(png):
    # decode our own 8-bit RGBA filter-0 PNG
    pos, idat, w = 8, b"", 0
    while pos < len(png):
        n, = struct.unpack_from(">I", png, pos)
        t = png[pos + 4:pos + 8]
        if t == b"IHDR":
            w, h = struct.unpack_from(">II", png, pos + 8)
        if t == b"IDAT":
            idat += png[pos + 8:pos + 8 + n]
        pos += 12 + n
    raw = zlib.decompress(idat)
    s = w * 4 + 1
    return [raw[y * s + 1:(y + 1) * s] for y in range(len(raw) // s)]


def test_samples_reproducible():
    for n, f in G.FILES.items():
        assert open(os.path.join(S, n), "rb").read() == f(), n


def test_v22_object_table_and_type_trees():
    r = conv("tt_v22.assets")
    assert r.format_id == "unity_serialized" and not r.errors, r.errors
    h = r.data["header"]
    assert h["version"] == 22 and h["unity_version"] == "2021.3.16f1" and h["data_offset"] % 16 == 0
    objs = r.data["objects"]
    assert [o["path_id"] for o in objs] == [1, 2, 3, 4, -9000000000]
    assert [o["class"] for o in objs] == ["TextAsset", "Texture2D", "Texture2D", "AudioClip", "GameObject"]
    assert all(o["byte_start"] >= h["data_offset"] and "raw" not in o for o in objs)
    tt = r.data["types"][0]["type_tree"]
    assert [n["name"] for n in tt["nodes"]][:3] == ["Base", "m_Name", "Array"] and tt["nodes"][0]["strings"] == "common/common"
    assert "GLTextureSettings" in r.data["types"][1]["type_tree"]["string_buffer"]  # local string
    assert r.data["ref_types"][0]["ref_class_name"] == "MyRef"
    assert r.data["externals"][0]["path"] == "library/unity default resources"
    go = objs[4]["fields"]
    assert go["m_Component"] == [[4, {"m_FileID": 0, "m_PathID": 5}], [114, {"m_FileID": 0, "m_PathID": -7}]]
    assert go["m_Name"] == "Player" and go["m_Floats"] == [1.0, -2.5, 0.25] and go["m_Map"] == {"$map": [["hp", 10], ["mp", 3]]}
    assert r.summary["objects_decoded_via_type_tree"] == 5 and r.summary["extracted"] == 4
    md = render(r)
    assert "Type tree 1: Texture2D (28)" in md and "| 3 | Texture2D | 28 |" in md


def test_v22_extraction_children():
    r = conv("tt_v22.assets")
    kids = {os.path.basename(c.source["path"]): c for c in r.children}
    assert set(kids) == {"readme.txt", "red_green.png", "streamed_rgb.png", "jump.fsb"}
    assert "юникод" in json.dumps(kids["readme.txt"].to_json(), ensure_ascii=False)
    tex = r.data["objects"][1]["extracted"]
    assert tex["format"] == "RGBA32" and tex["width"] == 2 and tex["detected"] == "png"
    st = r.data["objects"][2]["extracted"]
    assert st["stream"]["offset"] == 16 and st["stream"]["resolved"].startswith("file ")
    au = r.data["objects"][3]["extracted"]
    assert au["compression"] == "Vorbis" and au["data_magic"] == b"FSB5".hex() and au["resource"]["size"] == len(G.FSB)


def test_texture_png_pixels_are_flipped_top_down():
    from a2t.formats import unity as U
    rgba = U._to_rgba(4, 2, 2, G.RGBA, False)
    from a2t.imaging import encode_png_rgba
    rows = png_pixels(encode_png_rgba(2, 2, U._flip(rgba, 2, 2)))
    assert rows[0] == G.RGBA[8:16] and rows[1] == G.RGBA[:8]
    rows = png_pixels(encode_png_rgba(3, 2, U._flip(U._to_rgba(3, 3, 2, G.RGB, False), 3, 2)))
    assert rows[1][:4] == bytes(G.RGB[0:3]) + b"\xff"
    assert U._to_rgba(14, 1, 1, b"\x01\x02\x03\x04", False) == b"\x03\x02\x01\x04"
    assert U._to_rgba(5, 1, 1, b"\x04\x01\x02\x03", False) == b"\x01\x02\x03\x04"
    assert U._to_rgba(1, 1, 1, b"\x80", False) == b"\xff\xff\xff\x80"


def test_bundle_resolves_sibling_nodes():
    r = conv("tt_bundle.unity3d")
    assert r.format_id == "unityfs" and not r.errors
    cab = r.children[0]
    assert cab.format_id == "unity_serialized"
    st = cab.data["objects"][2]["extracted"]
    assert st["stream"]["resolved"] == "bundle node tt_v22.assets.resS" and st["detected"] == "png"
    assert cab.data["objects"][3]["extracted"]["resource"]["resolved"] == "bundle node tt_v22.resource"


def test_no_type_tree_and_big_endian_v15():
    r = conv("notree_v17.assets")
    assert not r.errors and r.data["header"]["type_tree_enabled"] is False
    ta, tex, au = r.data["objects"]
    assert ta["fields"] == {"m_Name": "config", "m_Script": '{"lives": 3}'} and r.children[0].format_id == "json"
    assert tex["name"] == "raw_tex" and tex["raw"].data and tex["undecoded_bytes"] > 0  # object bytes still kept raw
    assert tex["fields"]["$heuristic"] and tex["extracted"]["format"] == "RGBA32" and r.children[1].format_id == "png"
    assert au["fields"]["m_Frequency"] == 44100 and au["fields"]["m_Resource"]["m_Source"] == "notree.resource"
    assert "not found" in au["extracted"]["resource"]["resolved"]
    assert any("no embedded type trees" in w for w in r.warnings)
    b = conv("tt_v15_be.assets")
    assert not b.errors and b.data["header"]["big_endian"] and b.data["objects"][0]["fields"]["m_Script"] == "big endian text asset"
    assert b.data["objects"][0]["script_type_index"] == -1 and b.data["objects"][0]["stripped"] == 0


def test_damaged_serialized_file_is_partial():
    full = G.v22()
    r = convert_bytes(full[:len(full) - 40], "x.assets")  # last object cut off
    assert r.format_id == "unity_serialized" and r.data["objects"][-1]["error"] == "object outside the file"
    d = bytearray(full)
    d[d.find(b"m_Script") - 300:d.find(b"m_Script") - 280] = b"\xff" * 20  # node table garbage
    r = convert_bytes(bytes(d), "x.assets")
    assert r.format_id == "unity_serialized" and (r.errors or r.data)
    for cut in (60, 300, 1000, 4200):
        r = convert_bytes(G.v22()[:cut], "x.assets")
        assert r.format_id in ("unity_serialized", "generic")


def test_unitypy_crosscheck():
    if not os.path.exists(DEVPY):
        pytest.skip("dev venv not present")
    if subprocess.run([DEVPY, "-c", "import UnityPy"], capture_output=True).returncode:
        pytest.skip("UnityPy not installed in the dev venv")
    files = [os.path.join(S, n) for n in ("tt_v22.assets", "tt_v15_be.assets", "notree_v17.assets", "tt_bundle.unity3d")]
    real = "/workspace/a2t-realcorpus/unity"
    if os.path.isdir(real):
        files += [os.path.join(real, n) for n in sorted(os.listdir(real)) if not n.endswith("_mesh")]
    out = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_unity.py")] + files, capture_output=True, text=True, timeout=600)
    res = json.loads(out.stdout)
    assert all(not v["mismatches"] for v in res.values()), {k: v["mismatches"][:2] for k, v in res.items() if v["mismatches"]}
    assert sum(v["objects"] for v in res.values()) >= 13


def test_layout_heuristics_match_type_tree_decoding():
    from a2t.formats import unity as U
    from a2t.core import Blob
    files = [os.path.join(S, "tt_v22.assets"), os.path.join(S, "tt_bundle.unity3d")]
    real = "/workspace/a2t-realcorpus/unity"
    if os.path.isdir(real):
        files += [os.path.join(real, n) for n in ("banner_1", "atlas_test", "char_118_yuki.ab") if os.path.exists(os.path.join(real, n))]

    def objs(p):
        out = {}

        def walk(r):
            if r.format_id == "unity_serialized":
                for o in r.data["objects"]:
                    if o["class"] in ("Texture2D", "AudioClip"):
                        out[(r.source.get("path"), o["path_id"])] = o
            for c in r.children:
                walk(c)
        walk(convert_file(p))
        return out
    n = 0
    try:
        for p in files:
            U.IGNORE_TYPE_TREES = False
            a = objs(p)
            U.IGNORE_TYPE_TREES = True
            b = objs(p)
            for k, o in a.items():
                fb = b[k]["fields"]
                assert "$heuristic" in fb, k
                for f, v in fb.items():
                    if not f.startswith("$"):
                        va = o["fields"][f]
                        assert (va.data if isinstance(va, Blob) else va) == (v.data if isinstance(v, Blob) else v), (k, f)
                n += 1
    finally:
        U.IGNORE_TYPE_TREES = False
    assert n >= 4


def test_fsb5_pcm16_and_real_vorbis_banks():
    r = conv("pcm16.fsb")
    assert r.format_id == "fsb5" and not r.errors
    s0, s1 = r.data["samples"]
    assert (s0["name"], s0["frequency"], s0["channels"], s0["num_samples"]) == ("jump", 44100, 1, 20)
    assert s0["chunks"][0]["type"] == "loop" and (s0["chunks"][0]["loop_start"], s0["chunks"][0]["loop_end"]) == (2, 19)
    assert (s1["name"], s1["frequency"], s1["channels"], s1["num_samples"]) == ("land", 22050, 2, 8)
    assert [c.format_id for c in r.children] == ["riff", "riff"] and "22050 Hz" in r.children[1].summary["audio"]
    real = "/workspace/a2t-realcorpus/unity/char_118_yuki.ab"
    if not os.path.exists(real):
        return
    cab = convert_file(real).children[0]
    n = 0
    for o in cab.data["objects"]:
        if o["class"] == "AudioClip":
            f, ch = o["fields"], cab.children[o["extracted"]["child"]]
            smp = ch.data["samples"][0]
            assert ch.format_id == "fsb5" and ch.data["header"]["codec"] == "VORBIS"
            assert smp["frequency"] == f["m_Frequency"] and smp["channels"] == f["m_Channels"]
            assert abs(smp["num_samples"] - f["m_Length"] * f["m_Frequency"]) <= 2
            n += 1
    assert n == 35
