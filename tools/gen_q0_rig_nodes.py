"""Build tests/samples/q0/gen/rig_nodes.* (timeline_stress + a Rig asset with nodes/bindings + controls of every kind) via q0dump from-json."""
import json, subprocess
G = "tests/samples/q0/gen/"
src = json.load(open(G + "timeline_stress.source.json"))
P = src["decoded"]["project"]
aff = {"a11": 1.0, "a12": 0.5, "a21": -0.25, "a22": 2.0, "tx": 3.0, "ty": 4.0}
tr = lambda r: {"tx": 1.0, "ty": 2.0, "sx": 1.5, "sy": 0.5, "rotation": r, "skew_x": 0.1, "skew_y": 0.0}
P["assets"].append({"Rig": {"asset_id": 60, "owner_q0rg_id": 1, "nodes": [
    {"node_id": 1, "name": "root", "parent": None, "rest": tr(0.0), "length": 10.0, "binding": {"instance_id": 100, "bind_offset": aff}},
    {"node_id": 2, "name": "arm", "parent": 1, "rest": tr(0.75), "length": 25.5, "binding": None}],
    "controls": [{"control_id": 1, "name": "hand", "kind": "Position2D", "target_node": 2, "rest_x": 1.5, "rest_y": -2.0,
                  "rest_value": 0.0, "min_value": -1.0, "max_value": 1.0, "public_in_simple": True},
                 {"control_id": 2, "name": "bend", "kind": "Slider", "target_node": None, "rest_x": 0.0, "rest_y": 0.0,
                  "rest_value": 0.25, "min_value": 0.0, "max_value": 2.5, "public_in_simple": False},
                 {"control_id": 3, "name": "spin", "kind": "Rotation", "target_node": 1, "rest_x": 0.0, "rest_y": 0.0,
                  "rest_value": 0.5, "min_value": -3.0, "max_value": 3.0, "public_in_simple": True},
                 {"control_id": 4, "name": "show", "kind": "Toggle", "target_node": None, "rest_x": 0.0, "rest_y": 0.0,
                  "rest_value": 1.0, "min_value": 0.0, "max_value": 1.0, "public_in_simple": False}],
    "constraints": [], "channels": [], "drivers": [], "poses": [], "deformers": [], "pose_drivers": [],
    "mirror_pairs": [], "variants": []}})
json.dump(src, open(G + "rig_nodes.source.json", "w"))
for out in ["rig_nodes.q1s", "rig_nodes.q0s"]:
    r = subprocess.run(["bin/q0dump", "from-json", G + "rig_nodes.source.json", G + out], capture_output=True, text=True)
    print(out, r.returncode, r.stderr[:300])
