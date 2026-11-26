import gzip
import os
import struct
import subprocess
import sys

from conftest import ROOT, SAMPLES
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

A = os.path.join(SAMPLES, "aseprite")
B = os.path.join(SAMPLES, "blender")
sys.path.insert(0, os.path.join(ROOT, "tools"))
import gen_art_samples as G  # noqa: E402


def conv(*p):
    return convert_file(os.path.join(*p), Options())


def test_samples_match_generator():
    assert open(os.path.join(A, "sprite.aseprite"), "rb").read() == G.make_aseprite()
    assert open(os.path.join(B, "scene.blend"), "rb").read() == G.make_blend()


def test_aseprite_header_frames_layers():
    r = conv(A, "sprite.aseprite")
    assert r.format_id == "aseprite" and not r.errors and not r.warnings
    s = r.summary
    assert (s["canvas"], s["frames"], s["duration_ms"], s["layers"], s["cels"]) == ("16x12", 3, 470, 6, 8)
    assert r.data["header"]["file_size_ok"] and r.data["header"]["grid"]["w"] == 16
    L = r.data["layers"]
    assert [x["path"] for x in L] == ["Background", "Character", "Character/Body", "Character/Hidden", "Map", "Ref"]
    assert L[2]["blend_mode"] == "multiply" and L[2]["opacity"] == 200 and L[2]["parent"] == 1
    assert not L[3]["visible"] and not L[3]["effectively_visible"]
    assert L[4]["type"] == "tilemap" and L[4]["tileset_index"] == 0 and "reference layer" in L[5]["flags"]
    assert L[1]["user_data"] == {"text": "group data"}


def test_aseprite_cels_tags_palette_slices_tilesets():
    r = conv(A, "sprite.aseprite")
    d = r.data
    f0 = d["frames"][0]["cels"]
    assert f0[1]["user_data"]["text"] == "body cel" and f0[1]["extra"]["w"] == 8.0
    assert f0[1]["pixels"]["top_colors"] and "ascii_preview" in f0[0]["pixels"]
    assert f0[2]["type"] == "raw image" and f0[2]["opacity"] == 128
    assert f0[3]["tile_ids_used"] == [0, 1] and f0[3]["flipped_tiles"] == 1
    assert d["frames"][2]["cels"][1]["linked_frame"] == 1
    assert [(t["name"], t["loop"], t["repeat"], t["user_data"]["text"]) for t in d["tags"]] == [
        ("walk", "ping-pong", 3, "walk cycle"), ("idle", "forward", "infinite", "idle pose")]
    assert d["palette"][2] == {"index": 2, "rgba": "#F0C828FF", "name": "gold"}
    k = d["slices"][0]["keys"][0]
    assert k["center"] == {"x": 2, "y": 2, "w": 6, "h": 4} and k["pivot"] == {"x": 5, "y": 4}
    ts = d["tilesets"][0]
    assert ts["tiles"] == 2 and ts["tile_size"] == "4x4" and "tile 0 is empty" in ts["flags"] and ts["pixels"]
    assert d["color_profile"]["type"] == "sRGB" and d["sprite_user_data"]["color"] == "#010203FF"
    assert d["other_chunks"][0]["type"].startswith("unknown 0x7777")
    assert "-" in d["frame1_composite"]["ascii_preview"]
    md = render(r)
    assert "## Tags" in md and "ping-pong" in md and "Frame 1 preview" in md


def test_aseprite_indexed_old_palette():
    r = conv(A, "indexed.ase")
    assert r.format_id == "aseprite" and not r.errors
    assert r.summary["color_mode"] == "indexed" and r.summary["palette_colors"] == 4
    c = r.data["frames"][0]["cels"][0]
    assert c["pixels"]["transparent_share"] > 0.2  # index 0 = transparent index


def test_aseprite_truncated_and_preview_budget():
    data = G.make_aseprite()
    r = convert_bytes(data[:700], "x.aseprite")
    assert r.format_id == "aseprite" and r.warnings
    r = convert_bytes(data[:60], "x.aseprite")
    assert r.format_id in ("aseprite", "generic")


def _check_blend(r, psize, endian, version):
    assert r.format_id == "blend" and not r.errors and not r.warnings, (r.errors, r.warnings)
    s = r.summary
    assert (s["pointer_size"], s["endianness"], s["version"]) == (psize, endian, version)
    assert s["datablocks"]["Object"] == 4 and s["packed_files"] == 1
    assert s["scene"] == {"name": "Scene", "frame_start": 1, "frame_end": 120, "fps": 29.97, "resolution": "1920x1080"}
    d = r.data
    ob = {o["name"]: o for o in d["objects"]}
    assert ob["Cube"]["type"] == "mesh" and ob["Cube"]["data"] == "CubeMesh" and ob["Cube"]["scale"] == [2.0, 2.0, 2.0]
    assert [m["name"] for m in ob["Cube"]["modifiers"]] == ["Subdivision", "Mirror"]
    assert ob["Child"]["parent"] == "Cube" and ob["Camera"]["type"] == "camera" and ob["Cube"]["materials"] == ["Red"]
    assert d["meshes"][0]["vertices"] == 8 and d["meshes"][0]["faces"] == 6
    assert d["materials"][0]["metallic"] == 0.25
    assert d["scenes"][0]["camera"] == "Camera" and d["scenes"][0]["render_engine"] == "BLENDER_EEVEE"
    fc = d["actions"][0]["fcurves"]
    assert [(f["rna_path"], f["array_index"], f["keyframes"]) for f in fc] == [("location", 0, 3), ("rotation_euler", 2, 2)]
    assert fc[0]["keys"][1] == [60.0, 4.0]
    assert d["images"][0]["filepath"] == "//textures/tex.png" and r.children[0].format_id == "png"
    assert d["global"]["current_scene"] == "Scene"
    assert d["sdna"]["structs"] == len(G.STRUCTS)
    assert any(st["type"] == "Object" for st in d["sdna"]["struct_list"])
    assert "## Actions (F-Curves)" in render(r)


def test_blend_64le():
    _check_blend(conv(B, "scene.blend"), 8, "little", "4.5")


def test_blend_32be():
    _check_blend(conv(B, "scene_32be.blend"), 4, "big", "4.5")


def test_blend_v5_large_bhead():
    r = conv(B, "scene_v5.blend")
    _check_blend(r, 8, "little", "5.0")
    assert r.data["header"]["file_format_version"] == 1


def test_blend_gzip():
    r = conv(B, "scene_gzip.blend")
    _check_blend(r, 8, "little", "4.5")
    assert r.data["compression"]["type"] == "gzip"


def test_blend_zstd_without_decoder_kept_raw(monkeypatch):
    from a2t.formats import blend
    monkeypatch.setattr(blend, "_decompress_zstd", lambda d: (None, None))
    data = b"\x28\xb5\x2f\xfd" + b"\0" * 40
    r = convert_bytes(data, "x.blend")
    assert r.format_id == "blend" and r.data["file"].data == data and "zstd" in r.warnings[0]


def test_blend_truncated_and_no_dna():
    data = G.make_blend()
    r = convert_bytes(data[:3000], "cut.blend")
    assert r.format_id == "blend" and any("ENDB" in w or "past the end" in w for w in r.warnings)
    assert any("SDNA" in w for w in r.warnings)
    r = convert_bytes(b"BLENDER-v405", "empty.blend")
    assert r.format_id == "blend"
