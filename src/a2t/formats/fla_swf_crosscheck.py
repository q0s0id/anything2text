"""FLA <-> SWF twin cross-check (TODO #3c): scenes, frame labels, frame scripts, placed instance
names/positions of an .fla (binary OLE2 or XFL zip) against the .swf Flash compiled from it.

Both sides are normalised to one model (absolute 0-based frame numbers over all scenes):

    {"scenes": [{"name", "start", "frames"}], "labels": {(frame, text)}, "script_frames": {frame},
     "instances": {(frame, name): (x, y)}, "layers": [names], "total_frames": n}

SWF has no layer names (layers are flattened into depths), so layer names are reported but not
compared.  Binary-FLA frame labels (`frame_250`) are compared like XFL ones; scene *names* of binary
FLAs are not decoded yet, only counts and frame totals.  Comparison is on the main timeline only.
"""
from __future__ import annotations

import re

from .xfl_model import num

POS_TOL = 0.06


def _s(v) -> str:
    """XFL attribute values are YAML-ish typed (False, 2, 2.1): compare as text like the SWF label."""
    if v is False:
        return "false"
    if v is True:
        return "true"
    if isinstance(v, float) and v == int(v):
        v = int(v)
    return str(v)


def _xy(m):
    if not isinstance(m, dict):
        return None
    d = m.get("decomposed") or {}
    x = d.get("x", m.get("tx", 0.0))
    y = d.get("y", m.get("ty", 0.0))
    return float(x), float(y)


def normalize_fla(data: dict) -> dict:
    m = {"kind": None, "scenes": [], "labels": set(), "script_frames": set(), "instances": {}, "layers": [],
         "total_frames": 0}
    scenes = data.get("scenes") or []
    if scenes and "timeline" in scenes[0]:  # XFL
        m["kind"] = "xfl"
        start = 0
        for sc in scenes:
            tl = sc.get("timeline") or {}
            n = max([num(sc.get("frames") or 0)] +
                    [num(f.get("index", 0)) + num(f.get("duration", 1), 1) for l in tl.get("layers", []) for f in l.get("frames", [])])
            m["scenes"].append({"name": sc.get("name"), "start": start, "frames": n})
            for l in tl.get("layers", []):
                m["layers"].append(l.get("name"))
                for f in l.get("frames", []):
                    a = start + num(f.get("index", 0))
                    if f.get("name") not in (None, "") and f.get("labelType", "name") == "name":
                        m["labels"].add((a, _s(f["name"])))
                    if f.get("actionscript"):
                        m["script_frames"].add(a)
                    for e in f.get("elements") or []:
                        if isinstance(e, dict) and e.get("name") not in (None, ""):
                            m["instances"][(a, _s(e["name"]))] = _xy(e.get("matrix"))
            start += n
        m["total_frames"] = start
        return m
    m["kind"] = "binary"
    start = 0
    for s in data.get("streams") or []:
        if s.get("kind") != "page":
            continue
        tl = s.get("timeline") or []
        n = max([l.get("frame_count", 0) for l in tl] or [0])
        m["scenes"].append({"name": None, "start": start, "frames": n})
        for l in tl:
            m["layers"].append(l.get("name"))
            for kf in l["keyframes"]:
                if kf.get("alignment") != "ok":
                    continue
                a = start + kf["start_frame"]
                if kf.get("label"):
                    m["labels"].add((a, kf["label"]))
                if kf.get("script"):
                    m["script_frames"].add(a)
        # instances: summary rows carry (layer, keyframe index); map the index to the layer's keyframe start
        starts = {l.get("name"): [k["start_frame"] for k in l["keyframes"]] for l in tl}
        for i in s.get("instances") or []:
            nm = i.get("instance_name")
            ks = starts.get(i.get("layer")) or []
            if nm and 0 < i.get("keyframe", 0) <= len(ks) and "x" in i:
                m["instances"][(start + ks[i["keyframe"] - 1], nm)] = (float(i["x"]), float(i["y"]))
        start += n
    m["total_frames"] = start
    return m


def normalize_swf(data: dict) -> dict:
    tl = data.get("timeline") or []
    scenes = (data.get("misc") or {}).get("scenes") or []
    m = {"kind": "swf", "labels": set(), "script_frames": set(), "instances": {}, "total_frames": len(tl),
         "scenes": [], "layers": None}
    n = len(tl)
    for i, sc in enumerate(scenes):
        nxt = scenes[i + 1]["frame_offset"] if i + 1 < len(scenes) else n
        m["scenes"].append({"name": sc["name"], "start": sc["frame_offset"], "frames": nxt - sc["frame_offset"]})
    placed: dict = {}
    for fr in tl:
        a = fr["frame"] - 1
        for lab in fr.get("labels") or []:
            m["labels"].add((a, lab if isinstance(lab, str) else lab.get("name", str(lab))))
        if any(str(e).startswith("frame script") for e in fr.get("events") or []):
            m["script_frames"].add(a)
        for d in fr.get("display_list") or []:
            if d.get("name"):
                t = d.get("transform") or {}
                placed[(a, d["name"])] = (float(t.get("x", 0.0)), float(t.get("y", 0.0)))
    m["display"] = placed
    m["as3_frame_methods"] = set()
    for abc in data.get("abc") or []:
        for st in (abc.get("constant_pool") or {}).get("strings", []):
            mm = re.fullmatch(r"frame(\d+)", st)
            if mm:
                m["as3_frame_methods"].add(int(mm.group(1)) - 1)
    m["avm2"] = bool(data.get("abc"))
    return m


def _chk(name, ok, fla, swf, note=None):
    c = {"check": name, "ok": bool(ok), "fla": fla, "swf": swf}
    if note:
        c["note"] = note
    return c


def crosscheck(fla_data: dict, swf_data: dict) -> dict:
    f, s = normalize_fla(fla_data), normalize_swf(swf_data)
    checks = [_chk("total_frames", f["total_frames"] == s["total_frames"], f["total_frames"], s["total_frames"])]
    if s["scenes"]:
        names_known = f["kind"] == "xfl"
        checks.append(_chk("scene_count", len(f["scenes"]) == len(s["scenes"]), len(f["scenes"]), len(s["scenes"])))
        if names_known:
            checks.append(_chk("scene_names", [x["name"] for x in f["scenes"]] == [x["name"] for x in s["scenes"]],
                               [x["name"] for x in f["scenes"]], [x["name"] for x in s["scenes"]]))
        checks.append(_chk("scene_frame_ranges", [(x["start"], x["frames"]) for x in f["scenes"]] ==
                           [(x["start"], x["frames"]) for x in s["scenes"]],
                           [(x["start"], x["frames"]) for x in f["scenes"]], [(x["start"], x["frames"]) for x in s["scenes"]]))
    # no scene tag (AS2 publishes none): scene boundaries are not in the SWF, only the frame total is checked
    fl, sl = sorted(f["labels"]), sorted(s["labels"])
    checks.append(_chk("frame_labels", fl == sl, fl, sl))
    fs_, ss_ = sorted(f["script_frames"]), sorted(s["script_frames"])
    if s["avm2"] and not ss_:
        # AS3 frame scripts are compiled into DoABC methods `frameN` (N = 1-based frame) of the timeline class
        fm = sorted(s["as3_frame_methods"])
        checks.append(_chk("script_frames_as3", set(fs_) <= set(fm), fs_, fm,
                           "AS3: every FLA frame script has a frameN method in the SWF's ABC (subset test)"))
    else:
        checks.append(_chk("script_frames", fs_ == ss_, fs_, ss_))
    fn, sn = sorted({n for _, n in f["instances"]}), sorted({n for (_, n) in s["display"]})
    checks.append(_chk("instance_names", fn == sn, fn, sn,
                       "names placed anywhere on the main timeline; FLA side = named instances of keyframes"))
    missing = [k for k in f["instances"] if k not in s["display"]
               and not any(n == k[1] and fr <= k[0] for (fr, n) in s["display"])]
    checks.append(_chk("instances_present_at_keyframe", not missing, missing, [],
                       "each named FLA instance exists in the SWF display list at/before its keyframe"))
    bad = []
    for (a, n), xy in f["instances"].items():
        if xy is None:
            continue
        sx = s["display"].get((a, n))
        if sx is None:  # persists from an earlier PlaceObject: use the latest earlier placement
            earlier = [fr for (fr, nm) in s["display"] if nm == n and fr <= a]
            sx = s["display"][(max(earlier), n)] if earlier else None
        if sx is not None and (abs(sx[0] - xy[0]) > POS_TOL or abs(sx[1] - xy[1]) > POS_TOL):
            bad.append({"frame": a, "name": n, "fla": xy, "swf": sx})
    checks.append(_chk("instance_positions", not bad, bad, [], f"tolerance {POS_TOL} px"))
    return {"fla_kind": f["kind"], "ok": all(c["ok"] for c in checks), "checks": checks,
            "fla_layer_names": f["layers"], "note": "SWF has no layer names; not compared"}
