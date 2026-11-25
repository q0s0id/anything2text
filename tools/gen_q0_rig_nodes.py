"""Build tests/samples/q0/gen/rig_nodes.* (timeline_stress + a Rig asset with nodes/bindings + controls of every kind + every constraint variant) via q0dump from-json."""
import json, subprocess
G = "tests/samples/q0/gen/"
src = json.load(open(G + "timeline_stress.source.json"))
P = src["decoded"]["project"]
aff = {"a11": 1.0, "a12": 0.5, "a21": -0.25, "a22": 2.0, "tx": 3.0, "ty": 4.0}
tr = lambda r: {"tx": 1.0, "ty": 2.0, "sx": 1.5, "sy": 0.5, "rotation": r, "skew_x": 0.1, "skew_y": 0.0}
P["assets"].append({"Rig": {"asset_id": 60, "owner_q0rg_id": 1, "nodes": [
    {"node_id": 1, "name": "root", "parent": None, "rest": tr(0.0), "length": 10.0, "binding": {"instance_id": 100, "bind_offset": aff}},
    {"node_id": 2, "name": "arm", "parent": 1, "rest": tr(0.75), "length": 25.5, "binding": None},
    {"node_id": 3, "name": "hand", "parent": 2, "rest": tr(-0.5), "length": 8.0, "binding": None}],
    "controls": [{"control_id": 1, "name": "hand", "kind": "Position2D", "target_node": None, "rest_x": 1.5, "rest_y": -2.0,
                  "rest_value": 0.0, "min_value": -1.0, "max_value": 1.0, "public_in_simple": True},
                 {"control_id": 2, "name": "bend", "kind": "Slider", "target_node": None, "rest_x": 0.0, "rest_y": 0.0,
                  "rest_value": 0.25, "min_value": 0.0, "max_value": 2.5, "public_in_simple": False},
                 {"control_id": 3, "name": "spin", "kind": "Rotation", "target_node": 1, "rest_x": 0.0, "rest_y": 0.0,
                  "rest_value": 0.5, "min_value": -3.0, "max_value": 3.0, "public_in_simple": True},
                 {"control_id": 5, "name": "pole", "kind": "Position2D", "target_node": None, "rest_x": 3.0, "rest_y": 4.0,
                  "rest_value": 0.0, "min_value": 0.0, "max_value": 0.0, "public_in_simple": False},
                 {"control_id": 6, "name": "grip", "kind": "Position2D", "target_node": 2, "rest_x": 0.0, "rest_y": 0.0,
                  "rest_value": 0.0, "min_value": 0.0, "max_value": 0.0, "public_in_simple": True},
                 {"control_id": 4, "name": "show", "kind": "Toggle", "target_node": None, "rest_x": 0.0, "rest_y": 0.0,
                  "rest_value": 1.0, "min_value": 0.0, "max_value": 1.0, "public_in_simple": False}],
    "constraints": [{"RotationLimit": {"constraint_id": 1, "node_id": 2, "min_radians": -1.0, "max_radians": 1.5}},
                    {"TwoBoneIk": {"constraint_id": 2, "root_node": 1, "mid_node": 2, "tip_node": 3, "target_control": 1,
                                   "pole_control": 5, "weight": 0.75, "allow_stretch": True, "max_stretch": 1.25}},
                    {"TwoBoneIk": {"constraint_id": 3, "root_node": 1, "mid_node": 2, "tip_node": 3, "target_control": 1,
                                   "pole_control": None, "weight": 1.0, "allow_stretch": False, "max_stretch": 1.0}},
                    {"PositionLimit": {"constraint_id": 4, "node_id": 2, "min_x": -5.0, "max_x": 5.0, "min_y": -2.5, "max_y": 2.5}},
                    {"Aim": {"constraint_id": 5, "node_id": 2, "target_control": 1, "angle_offset": 0.5, "weight": 0.5}},
                    {"Transform": {"constraint_id": 6, "node_id": 2, "target_node": 1, "position_weight": 0.25, "rotation_weight": 0.75}},
                    {"Distance": {"constraint_id": 7, "node_id": 2, "target_control": 1, "min_distance": 1.0, "max_distance": 9.5, "weight": 1.0}}], "channels": [{"property": {"NodeRotation": 2}, "keys": [{"frame": 0, "value": 0.0, "easing": "Linear"},
                                                          {"frame": 4, "value": 1.25, "easing": {"Preset": {"family": "Back", "mode": "InOut"}}}]},
                 {"property": {"ControlX": 1}, "keys": [{"frame": 2, "value": -3.5, "easing": "Hold"}]}],
    "drivers": [{"driver_id": 1, "source_control": 2, "source_min": 0.0, "source_max": 2.5, "target": {"NodeTy": 3},
                 "target_min": -1.0, "target_max": 1.0}], "poses": [{"pose_id": 1, "name": "wave", "values": [{"property": {"NodeRotation": 2}, "value": 0.5}, {"property": {"ControlValue": 2}, "value": 1.75}]},
              {"pose_id": 2, "name": "rest", "values": []}], "deformers": [{"Skin": {"deformer_id": 1, "instance_id": 101, "asset_id": 50, "bind_transform": aff,
                           "bones": [{"node_id": 2, "inverse_rest_world": aff}, {"node_id": 3, "inverse_rest_world": aff}],
                           "anchors": [{"path_index": 0, "anchor_index": 0, "weights": [{"node_id": 2, "weight": 0.25}, {"node_id": 3, "weight": 0.75}]}]}}], "pose_drivers": [],
    "mirror_pairs": [], "variants": []}})
json.dump(src, open(G + "rig_nodes.source.json", "w"))
for out in ["rig_nodes.q1s", "rig_nodes.q0s"]:
    r = subprocess.run(["bin/q0dump", "from-json", G + "rig_nodes.source.json", G + out], capture_output=True, text=True)
    print(out, r.returncode, r.stderr[:300])
