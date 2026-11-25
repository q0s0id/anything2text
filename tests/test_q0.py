import glob
import json
import os
import subprocess

import pytest

from a2t import Options, convert_file
from a2t.formats.q0 import find_bridge, open_container
from a2t.markdown import render
from conftest import SAMPLES

D = os.path.join(SAMPLES, "q0")
ALL = sorted(glob.glob(os.path.join(D, "*.q?s")) + glob.glob(os.path.join(D, "gen", "*.q?s")))
BRIDGE = find_bridge()
needs_bridge = pytest.mark.skipif(BRIDGE is None, reason="q0dump not built (tools/build_q0dump.sh)")


def test_q0s_v1_native_complete():
    rep = convert_file(os.path.join(D, "one_sprite.q0s"))
    n = rep.data["native"]
    assert n["kind"] == "q0s_v1_movie" and n["fps"] == 24 and n["frame_count"] == 2
    assert n["background"] == {"r": 20, "g": 26, "b": 38, "a": 255}
    assert n["bitmaps"][0]["rgba"].data == bytes.fromhex("ff0000ff00ff00ff0000ffffffffffff")
    assert n["frames"][0]["placements"] == [{"frame": 0, "bitmap_id": 1, "x": 32, "y": 24, "scale_x": 1.0, "scale_y": 1.0}]
    assert rep.stats["coverage_bytes"] == "61/61" and not rep.unparsed


def test_q1s_v1_native_complete():
    rep = convert_file(os.path.join(D, "one_scene.q1s"), Options(use_bridge=False))
    n = rep.data["native"]
    assert n["meta"] == {"name": "demo", "fps": 24, "stage_width": 320, "stage_height": 180, "entry_scene_id": 1}
    assert n["scenes"][0]["layers"][0]["placements"][0]["x"] == 32
    assert rep.stats["coverage_bytes"] == "93/93"


def test_corrupted_is_reported_not_crashed():
    rep = convert_file(os.path.join(D, "corrupted.q1s"))
    assert rep.format_id == "q1s" and rep.errors and rep.unparsed[0].data == b"Q1S"


@pytest.mark.parametrize("path", [p for p in ALL if "corrupted" not in p], ids=os.path.basename)
def test_native_container_and_header(path):
    rep = convert_file(path, Options(use_bridge=False))
    assert not rep.errors, rep.errors
    n = rep.data["native"]
    if n["kind"] == "project_v2_container":
        c = n["container"]
        if c.get("packed"):
            assert c["inflate_ok"] and c["trailing_after_deflate"] == 0
        assert n["body_header"]["unknown_flag_bits"] == 0
        assert n["body_header"]["fps"] > 0
        if n.get("decoded_v2", {}).get("complete"):  # fully native body: no raw rest, no bridge warning
            assert "body_rest" not in n and "## Project" in render(rep)
        else:
            assert rep.warnings  # tells the user the rest is raw


@needs_bridge
@pytest.mark.parametrize("path", [p for p in ALL if "corrupted" not in p], ids=os.path.basename)
def test_exact_decode_matches_native_header(path):
    rep = convert_file(path)
    assert not rep.errors, rep.errors
    if rep.data["native"]["kind"] == "q0s_v1_movie":
        return  # fully native; the bridge is not needed
    ex = rep.data["exact"]
    n = rep.data["native"]
    if ex["kind"] == "project_v2":
        meta = ex["project"]["meta"]
        h = n["body_header"]
        assert (meta["name"], meta["fps"], meta["stage_width"], meta["stage_height"], meta["entry_q0rg_id"]) == \
               (h["name"], h["fps"], h["stage_width"], h["stage_height"], h["entry_q0rg_id"])
        assert len(ex["project"]["assets"]) == h["asset_count"]
        assert len(ex["project"]["q0rgs"]) == h["q0rg_count"]
        md = render(rep)
        assert "## Project" in md and "## Library assets" in md or h["asset_count"] == 0
    elif ex["kind"] == "q1s_v1_project":
        assert ex["meta"]["name"] == n["meta"]["name"]


@needs_bridge
@pytest.mark.parametrize("name", ["gen/raster_layer.q1s", "gen/three_d_cube.q1s", "gen/shape_tween.q0s",
                                  "gen/drop_shadow_fx_packed.q1s", "hello_v20.q0s", "marquee_v14.q1s"])
def test_json_is_lossless_roundtrip(name, tmp_path):
    """The exact JSON rebuilds a file that decodes to the same JSON."""
    src = os.path.join(D, name)
    rep = convert_file(src)
    dump = tmp_path / "d.json"
    dump.write_text(json.dumps({"decoded": rep.data["exact"]}))
    out = tmp_path / ("re" + os.path.splitext(name)[1])
    subprocess.run([BRIDGE, "from-json", str(dump), str(out)], check=True)
    rep2 = convert_file(str(out))
    a, b = rep.data["exact"]["project"], rep2.data["exact"]["project"]
    if not a["runtime"]["scenes"]:
        # Current writers always store the implicit scene table (see q0s-format
        # tests' with_scene_table); older files leave it implicit.
        b["runtime"]["scenes"] = []
    assert a == b


@needs_bridge
def test_feature_specific_content():
    r = convert_file(os.path.join(D, "gen", "raster_layer.q1s"))
    assert r.summary["asset_kinds"] == {"Raster": 2}
    assert r.data["native"]["container"]["body_version"] == 49
    t = convert_file(os.path.join(D, "gen", "three_d_cube.q0s"))
    assert "Model" in t.summary["asset_kinds"]
    s = convert_file(os.path.join(D, "gen", "shape_tween.q1s"))
    tweens = [p["tween"] for q in s.data["exact"]["project"]["q0rgs"] for l in q["layers"] for p in l["placements"]]
    assert any(isinstance(x, dict) and "Shape" in json.dumps(x) for x in tweens)
    c = convert_file(os.path.join(D, "gen", "camera_track.q1s"))
    cam = c.data["exact"]["project"]["runtime"]["camera"]
    assert cam["enabled"] and cam["keys"][1]["state"]["zoom"] == 1.75


def test_container_layouts():
    for name, layout, bv in [("hello_v42.q0s", "q0s v42 packed", 32), ("hello_packed.q1s", "q1s packed container (900)", 32),
                             ("hello_unpacked.q1s", "q1s unpacked", 32), ("hello_v20.q0s", "q0s unpacked vector", 21)]:
        data = open(os.path.join(D, name), "rb").read()
        info = open_container(data)
        assert info["layout"] == layout and info["body_version"] == bv
