"""Build tests/samples/q0/gen/rig_tail.* = rig_nodes + non-empty rig pose_drivers (both blend modes), mirror_pairs and
variant sets (Asset + Q0rg choice targets), plus Bend and Cage deformers, via q0dump from-json (the crate's writer validates rig references)."""
import json, subprocess
G = "tests/samples/q0/gen/"
src = json.load(open(G + "rig_nodes.source.json"))
P = src["decoded"]["project"]
rig = next(a["Rig"] for a in P["assets"] if "Rig" in a)
rig["pose_drivers"] = [
    {"driver_id": 1, "source_control": 4, "pose_id": 1, "source_min": 0.0, "source_max": 1.0, "weight_min": 0.0, "weight_max": 1.0, "mode": "Override"},
    {"driver_id": 2, "source_control": 2, "pose_id": 2, "source_min": 0.5, "source_max": 2.5, "weight_min": 0.25, "weight_max": 0.75, "mode": "Additive"}]
rig["mirror_pairs"] = [
    {"left": {"ControlX": 1}, "right": {"ControlX": 5}, "multiplier": -1.0, "offset": 0.0},
    {"left": {"NodeRotation": 2}, "right": {"NodeRotation": 3}, "multiplier": -1.0, "offset": 0.125}]
P["q0rgs"].append({"frame_count": 1, "layers": [], "name": "costume", "q0rg_id": 2, "script": ""})
q0rg = next(q["q0rg_id"] for q in P["q0rgs"] if q["q0rg_id"] != rig["owner_q0rg_id"])
asset_ids = [next(iter(a.values()))["asset_id"] for a in P["assets"] if "Rig" not in a]
rig["variants"] = [
    {"variant_id": 1, "name": "outfit", "instance_id": 100, "source_control": 4,
     "choices": [{"name": "plain", "target": {"Asset": asset_ids[0]}}, {"name": "fancy", "target": {"Q0rg": q0rg}}]},
    {"variant_id": 2, "name": "hat", "instance_id": 102, "source_control": 2, "choices": [{"name": "none", "target": {"Asset": asset_ids[-1]}}]}]
# Bend + Cage deformers need targetless Position2D controls (1 'hand', 5 'pole' + two more here)
for cid, name in ((7, "c7"), (8, "c8")):
    rig["controls"].append({"control_id": cid, "name": name, "kind": "Position2D", "target_node": None, "rest_x": 0.5 * cid,
                            "rest_y": -0.25 * cid, "rest_value": 0.0, "min_value": 0.0, "max_value": 0.0, "public_in_simple": False})
import copy
pls = P["q0rgs"][0]["layers"][0]["placements"]
extra = copy.deepcopy(next(pl for pl in pls if pl["instance_id"] == 103))
extra["instance_id"] = 105  # a second vector instance for the Cage deformer
pls.append(extra)
aff2 = {"a11": 2.0, "a12": 0.0, "a21": 0.0, "a22": 0.5, "tx": -1.0, "ty": 7.5}
rig["deformers"] += [
    {"Bend": {"deformer_id": 2, "instance_id": 103, "asset_id": 50, "bind_transform": aff2, "axis_start": {"x": 0.0, "y": 0.0},
              "axis_end": {"x": 10.0, "y": 2.5}, "start_control": 1, "middle_control": 5, "end_control": 7}},
    {"Cage": {"deformer_id": 3, "instance_id": 105, "asset_id": 50, "bind_transform": aff2, "rest_min": {"x": -4.0, "y": -3.0},
              "rest_max": {"x": 4.5, "y": 3.25}, "controls": [1, 5, 7, 8]}}]
json.dump(src, open(G + "rig_tail.source.json", "w"))
for out in ["rig_tail.q1s", "rig_tail.q0s"]:
    r = subprocess.run(["bin/q0dump", "from-json", G + "rig_tail.source.json", G + out], capture_output=True, text=True)
    print(out, r.returncode, r.stderr[:400])
