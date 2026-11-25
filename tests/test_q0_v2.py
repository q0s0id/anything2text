"""Differential test: native q0_v2 port vs `bin/q0dump dump` (the real crate).

Every v2+ sample under tests/samples/q0/** is decoded both ways; each key the
port claims (meta, every decoded asset entry, asset_names when the asset table
is complete) must be identical after f32 normalisation. Keys not yet ported
are skipped and listed, not failed.
"""
import glob
import json
import math
import os
import struct
import subprocess

import pytest

from a2t.formats.q0 import find_bridge, open_container
from a2t.formats import q0_v2
from conftest import SAMPLES

D = os.path.join(SAMPLES, "q0")
ALL = sorted(glob.glob(os.path.join(D, "**", "*.q?s"), recursive=True))
BRIDGE = find_bridge()
V2 = []
for _p in ALL:
    try:
        _i = open_container(open(_p, "rb").read())
    except Exception:
        continue
    if _i.get("body_version", 0) >= 2 and _i.get("header_version") != 1:
        V2.append(_p)


def norm(v):
    """serde_json prints f32 shortest; compare as f32 bit patterns."""
    if isinstance(v, float):
        return struct.unpack("<I", struct.pack("<f", v))[0] if math.isfinite(v) else repr(v)
    if isinstance(v, dict):
        return {k: norm(x) for k, x in v.items()}
    if isinstance(v, list):
        return [norm(x) for x in v]
    return v


def native(path):
    info = open_container(open(path, "rb").read())
    return q0_v2.parse_body(info["body"], info["body_version"])


def exact(path):
    out = subprocess.run([BRIDGE, "dump", path], capture_output=True, check=True)
    d = json.loads(out.stdout)["decoded"]
    assert d["kind"] == "project_v2"
    return d["project"]


UNORDERED = {"layer_metadata", "instance_names", "frame_labels", "library_item_folders", "layer_parents"}  # HashMap serialized as pairs (serde_support::pairs): order is arbitrary


def canon(key, value):
    if key in UNORDERED:
        return sorted(value, key=lambda x: json.dumps(x, sort_keys=True))
    if key == "runtime":
        return {k: canon(k, v) for k, v in value.items()}
    return value


def canon_project(p):
    return {k: canon(k, norm(v)) for k, v in p.items()}


def compare(path):
    n, e = native(path), exact(path)
    np_ = n["project"]
    same, diff, skipped = [], [], sorted(set(e) - set(n["complete_keys"]))
    for k in n["complete_keys"]:
        if k == "assets":
            continue
        (same if canon(k, norm(np_[k])) == canon(k, norm(e[k])) else diff).append(k)
    for k in n.get("runtime_complete", []):
        rk = "runtime." + k
        (same if canon(k, norm(np_["runtime"][k])) == canon(k, norm(e["runtime"][k])) else diff).append(rk)
    if "camera" in np_.get("runtime", {}) and "camera" not in n["runtime_complete"]:
        # v48+: frame_count is filled by read_camera_lengths after the unported sections
        ec = {k: v for k, v in e["runtime"]["camera"].items() if k != "frame_count"}
        (same if norm(np_["runtime"]["camera"]) == norm(ec) else diff).append("runtime.camera-sans-frame_count")
    for i, a in enumerate(np_["assets"]):
        (same if norm(a) == norm(e["assets"][i]) else diff).append(f"assets[{i}]")
    if "assets" not in n["complete_keys"]:
        skipped.append(f"assets[{len(np_['assets'])}:{len(e['assets'])}]")
    return n, e, same, diff, skipped


def test_v2_samples_found():
    assert len(V2) >= 30


@pytest.mark.skipif(BRIDGE is None, reason="q0dump not built (tools/build_q0dump.sh)")
@pytest.mark.parametrize("path", V2, ids=lambda p: os.path.relpath(p, D))
def test_differential_vs_q0dump(path):
    n, e, same, diff, skipped = compare(path)
    assert not diff, f"differs: {diff}"
    assert "meta" in same
    assert n["assets_decoded"] <= len(e["assets"])
    if n["stopped_at"] is None:  # fully decoded: whole-project equality
        assert "rest" not in n
        assert canon_project(n["project"]) == canon_project(e)
        print(os.path.basename(path), "WHOLE PROJECT identical")
        return
    # the stop point is a real section boundary: rest + decoded prefix == body
    assert len(n["rest"]) == len(open_container(open(path, "rb").read())["body"]) - n["stopped_at"]["body_offset"]
    print(os.path.basename(path), "identical:", same, "skipped:", skipped)


@pytest.mark.skipif(BRIDGE is None, reason="q0dump not built (tools/build_q0dump.sh)")
def test_differential_summary(capsys):
    total = ok = whole = 0
    keys: dict = {}
    for p in V2:
        n, e, same, diff, skipped = compare(p)
        whole += n["stopped_at"] is None and canon_project(n["project"]) == canon_project(e)
        total += len(e["assets"])
        ok += sum(1 for s in same if s.startswith("assets["))
        for k in list(e) + ["runtime." + r for r in e["runtime"]]:
            t = keys.setdefault(k, [0, 0])
            t[1] += 1
            t[0] += k in same or (k == "assets" and "assets" in n["complete_keys"] and not diff)
    with capsys.disabled():
        print(f"\nq0_v2 differential: {ok}/{total} assets identical; whole project identical {whole}/{len(V2)}")
        print("per key:", ", ".join(f"{k} {a}/{b}" for k, (a, b) in sorted(keys.items())))
    assert ok > 0


def test_packed_helpers_match_crate_arithmetic():
    assert q0_v2.packed_value(320) == 8.0
    assert q0_v2.packed_value(1) == q0_v2.f32(1 / 40)
    # nudge moves by whole f32 ulps and keeps the sign
    base = q0_v2.packed_value(4)
    assert q0_v2.f32_bits(q0_v2.nudged(4, 3)) == q0_v2.f32_bits(base) + 3
    with pytest.raises(q0_v2.V2Error):
        q0_v2.nudged(0, 1)
    with pytest.raises(q0_v2.V2Error):
        q0_v2.nudged(4, (1 << 10) + 1)
    assert q0_v2.quadratic_handle(0.0, 3.0) == 2.0


def test_zigzag_varint():
    c = q0_v2.Cursor(bytes([0x00, 0x01, 0x02, 0x03, 0xFE, 0xFF, 0xFF, 0xFF, 0x0F]))
    assert [c.read_zigzag() for _ in range(5)] == [0, -1, 1, -2, 2147483647]
    with pytest.raises(q0_v2.V2Error):
        q0_v2.Cursor(bytes([0xFF, 0xFF, 0xFF, 0xFF, 0x1F])).read_varint()


def test_invalid_asset_kind_and_flags():
    hdr = (0).to_bytes(2, "little") + (1).to_bytes(2, "little") + b"\0\0" + b"\0\0" + b"\x18\0\x10\0\x10\0\x01\0" + b"\xff" * 4
    with pytest.raises(q0_v2.V2Error, match="invalid asset kind 9"):
        q0_v2.parse_body(hdr + b"\x01\x00\x09\x00\x00", 51)
    with pytest.raises(q0_v2.V2Error, match="unsupported flags"):
        q0_v2.parse_body(b"\x02\x00" + hdr[2:], 51)


def test_samples_exercise_every_packed_handle_mode():
    q0_v2.PACKED_TRACE = seen = set()
    try:
        for p in V2:
            info = open_container(open(p, "rb").read())
            q0_v2.parse_body(info["body"], info["body_version"])
    finally:
        q0_v2.PACKED_TRACE = None
    assert {(h >> 3) & 3 for h in seen if h & 1} == {0, 1, 2, 3}
    assert {(h >> 5) & 3 for h in seen if h & 2} >= {0, 1, 2}
    assert any(not h & 4 for h in seen) and any(h & 0x80 for h in seen)


@pytest.mark.parametrize("path", V2, ids=lambda p: os.path.relpath(p, D))
def test_converter_attaches_native_v2_without_bridge(path):
    from a2t import Options, convert_file
    from a2t.markdown import render

    rep = convert_file(path, Options(use_bridge=False))
    assert not rep.errors, rep.errors
    n = rep.data["native"]
    d = n["decoded_v2"]
    info = open_container(open(path, "rb").read())
    body = info["body"]
    if d["stopped_at"] is None:  # fully native: no raw tail, whole file covered, no bridge warning
        assert "body_rest" not in n and d.get("complete")
        assert rep.stats["coverage_bytes"] == f"{len(open(path, 'rb').read())}/{len(open(path, 'rb').read())}"
        assert not any("q0dump helper not available" in w for w in rep.warnings)
        assert render(rep)
        return
    stop = d["stopped_at"]["body_offset"]
    # the raw tail is exactly the undecoded remainder of the body, at the right offset
    assert n["body_rest"].data == body[stop:]
    assert n["body_rest"].offset == stop + (0 if info.get("packed") else 6)
    assert rep.stats["native_v2_assets"] == f"{d['assets_decoded']}/{d['asset_count']}"
    q0v = [a for a in d["project"]["assets"] if "Q0v" in a]
    assert len(rep.children) == len(q0v)
    assert render(rep)


def test_rig_pose_drivers_mirror_pairs_variants_native():
    # tools/gen_q0_rig_tail.py: read_rig_asset tail (pose drivers, mirror pairs, variant sets) — no bridge needed
    p = os.path.join(SAMPLES, "q0", "gen", "rig_tail.q1s")
    proj = native(p)["project"]
    rig = next(a["Rig"] for a in proj["assets"] if "Rig" in a)
    assert [d["mode"] for d in rig["pose_drivers"]] == ["Override", "Additive"]
    assert rig["pose_drivers"][1]["weight_min"] == 0.25
    assert rig["mirror_pairs"][1] == {"left": {"NodeRotation": 2}, "right": {"NodeRotation": 3}, "multiplier": -1.0, "offset": 0.125}
    assert rig["variants"][0]["choices"] == [{"name": "plain", "target": {"Asset": 1}}, {"name": "fancy", "target": {"Q0rg": 2}}]
    assert rig["variants"][1]["instance_id"] == 102
    kinds = [next(iter(d)) for d in rig["deformers"]]
    assert kinds == ["Skin", "Bend", "Cage"]
    assert rig["deformers"][1]["Bend"]["axis_end"] == {"x": 10.0, "y": 2.5}
    assert rig["deformers"][2]["Cage"]["controls"] == [1, 5, 7, 8]
