"""Build tests/samples/q0/gen/timeline_stress.* (q0rg placements with every fx/tween/easing kind,
layer metadata, vector appearances with gradients, audio clips) via `bin/q0dump from-json`.
Base: `q0dump dump camera_track.q0s` + a Vector asset (id 50) from paths_stress.source.json."""
import copy, json, subprocess, sys
G = "tests/samples/q0/gen/"
ct = json.loads(subprocess.run(["bin/q0dump", "dump", G + "camera_track.q0s"], capture_output=True, check=True).stdout)
ps = json.load(open(G + "paths_stress.source.json"))["decoded"]["project"]
v = copy.deepcopy(next(a for a in ps["assets"] if "Vector" in a)); v["Vector"]["asset_id"] = 50; v["Vector"]["fill"] = {"r": 255, "g": 0, "b": 0, "a": 255}; v["Vector"]["stroke"] = None
src = ct; P = src["decoded"]["project"]; P["assets"].append(v); vec = 50
path = {"closed": True, "anchors": [{"point": {"x": 0.0, "y": 0.0}, "in_handle": None, "out_handle": {"x": 1.5, "y": 2.0}},
                                    {"point": {"x": 10.0, "y": 3.25}, "in_handle": {"x": 9.0, "y": 1.0}, "out_handle": None},
                                    {"point": {"x": 4.0, "y": 12.0}, "in_handle": None, "out_handle": None}]}
aff = {"a11": 1.5, "a12": 0.25, "a21": -0.5, "a22": 2.0, "tx": 3.0, "ty": -4.0}
P["asset_appearances"] = {str(vec): {"material": {"SoftHalo": {"radius": 4.5, "opacity": 0.75}}, "erase_mask": [path],
    "material_source": [path, path], "clip_mask": [path], "field_transform": aff,
    "fill_gradient": {"kind": "Radial", "stops": [{"position": 0.0, "color": {"r": 1, "g": 2, "b": 3, "a": 4}},
                                                  {"position": 1.0, "color": {"r": 200, "g": 100, "b": 50, "a": 255}}], "transform": aff}}}
q = P["q0rgs"][0]; lay = q["layers"][0]
base = copy.deepcopy(lay["placements"][0])
fxs = [{"opacity": 0.5, "blend_mode": "Screen", "blur": {"radius_x": 2.0, "radius_y": 3.0, "quality": 2},
        "glow": {"color": {"r": 9, "g": 8, "b": 7, "a": 6}, "radius_x": 1.0, "radius_y": 5.0, "strength": 2.5, "quality": 1},
        "shadow": {"color": {"r": 1, "g": 1, "b": 1, "a": 128}, "blur_radius": 3.0, "offset_x": 2.0, "offset_y": -2.0, "strength": 1.25, "quality": 4},
        "audio_gain": 0.8, "audio_muted": True,
        "q0rg_playback": {"mode": "Manual", "speed_percent": 250, "placement_relative": True, "first_frame": 1, "last_frame": 3, "single_frame": 2},
        "tint": {"color": {"r": 10, "g": 20, "b": 30, "a": 255}, "amount": 0.3}, "outline": {"width": 2.5, "color": {"r": 0, "g": 0, "b": 255, "a": 255}},
        "three": {"z": 5.0, "tilt_x": 10.0, "tilt_y": -20.0, "clip": 1, "clip_time": 0.5, "clip_speed": 2.0, "clip_loop": True, "lit": True}},
       {"blend_mode": "Overlay", "q0rg_playback": {"mode": "PlayReversedOnce", "speed_percent": 100, "placement_relative": False,
                                                   "first_frame": 0, "last_frame": None, "single_frame": 0}}]
tweens = [{"Eased": {"to_frame": 1, "easing": {"Preset": {"family": "Back", "mode": "InOut"}}}},
          {"Eased": {"to_frame": 2, "easing": {"CubicBezier": {"x1": 0.1, "y1": 0.2, "x2": 0.3, "y2": 0.9}}}},
          {"Shape": {"to_frame": 3, "easing": "Hold"}}, {"Linear": {"to_frame": 4}}, "None"]
pls = []
for i, tw in enumerate(tweens):
    pl = copy.deepcopy(base); pl["frame"] = i; pl["tween"] = tw; pl["instance_id"] = 100 + i
    if i < 2: pl["fx"].update(fxs[i])
    pl["pivot"] = {"x": 1.0, "y": 2.0} if i == 0 else None
    pl["target"] = {"Asset": vec} if i % 2 else base["target"]
    pl["transform"].update({"skew_x": 0.1, "skew_y": -0.2, "rotation": 1.0})
    pls.append(pl)
lay["placements"] = pls; lay["explicit_keyframes"] = [0, 1, 2, 3, 4]
q["layers"] += [{"layer_id": 78, "name": "mask", "placements": [], "explicit_keyframes": [], "timeline_frame_count": None},
                {"layer_id": 77, "name": "folder", "placements": [], "explicit_keyframes": [], "timeline_frame_count": 3}]
def lmv(**k):
    d = {"kind": "Normal", "parent_folder_id": None, "mask_layer_id": None, "collapsed": False, "hidden": False, "locked": False,
         "mask_preview": False, "raster": False, "fx": {"filters": copy.deepcopy(base["fx"]), "outline": None}}
    d.update(k); return d
f = copy.deepcopy(base["fx"]); f.update({"opacity": 0.4, "blend_mode": "Add"})
qid = q["q0rg_id"]
P["layer_metadata"] = [[{"q0rg_id": qid, "layer_id": 77}, lmv(kind="Folder", collapsed=True, hidden=True, locked=True)],
    [{"q0rg_id": qid, "layer_id": 78}, lmv(kind="Mask", parent_folder_id=77, mask_preview=True, fx={"filters": f, "outline": {"width": 3.0, "color": {"r": 5, "g": 6, "b": 7, "a": 8}}})],
    [{"q0rg_id": qid, "layer_id": lay["layer_id"]}, lmv(mask_layer_id=78, parent_folder_id=77)]]
AUDIO_CLIPS = [{"q0rg_id": qid, "layer_id": lay["layer_id"], "start_frame": 2, "asset_id": vec, "gain": 0.5, "muted": True,
                     "source_offset_samples": 123456789012, "duration_frames": 7, "pan": -0.25, "fade_in_ms": 100, "fade_out_ms": 250},
                    {"q0rg_id": qid, "layer_id": lay["layer_id"], "start_frame": 0, "asset_id": vec, "gain": 1.0, "muted": False,
                     "source_offset_samples": 0, "duration_frames": None, "pan": 0.0, "fade_in_ms": 0, "fade_out_ms": 0}]
R = P["runtime"]
R["project_graph"] = {"nodes": [{"node_id": 1, "parent_node_id": None, "alias": "intro", "kind": "Movie", "source": {"External": "intro.q1s"}},
                                {"node_id": 2, "parent_node_id": 1, "alias": "lib", "kind": "Q0lang", "source": {"Embedded": [1, 2, 3, 250]}}]}
R["frame_scripts"] = [{"q0rg_id": qid, "layer_id": lay["layer_id"], "frame": 1, "source": "gostop!"}]
R["instance_names"] = [[{"q0rg_id": qid, "instance_id": 100}, "hero"], [{"q0rg_id": qid, "instance_id": 101}, "sidekick"]]
R["frame_labels"] = [[{"q0rg_id": qid, "frame": 0}, "start"], [{"q0rg_id": qid, "frame": 3}, "end"]]
R["library_folders"] = ["art", "art/props"]
R["library_item_folders"] = [[{"Asset": vec}, "art/props"], [{"Q0rg": qid}, "art"]]
R["camera"]["enabled"] = True
R["camera"]["keys"] = [{"frame": 0, "state": {"center_x": 1.0, "center_y": 2.0, "zoom": 1.5, "rotation": 0.25}, "tween": {"Eased": {"to_frame": 4, "easing": {"Preset": {"family": "Sine", "mode": "Out"}}}}},
                       {"frame": 4, "state": {"center_x": 3.0, "center_y": 4.0, "zoom": 1.0, "rotation": 0.0}, "tween": {"Linear": {"to_frame": 6}}},
                       {"frame": 6, "state": {"center_x": 3.0, "center_y": 4.0, "zoom": 2.0, "rotation": 0.0}, "tween": "None"}]
json.dump(src, open(G + "timeline_stress.source.json", "w"))
for out in ["timeline_stress.q1s", "timeline_stress.q0s"]:
    r = subprocess.run(["bin/q0dump", "from-json", G + "timeline_stress.source.json", G + out], capture_output=True, text=True)
    print(out, r.returncode, r.stderr[:400]); 
