"""Cross-check a2t's FLP decoding against PyFLP (run with a Python where pyflp works, e.g. 3.10).

usage: python tools/crosscheck_flp.py FILE.flp [...]  -> prints JSON with mismatches
"""
import json
import os
import sys
import warnings

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
warnings.simplefilter("ignore")
import pyflp  # noqa: E402

import a2t  # noqa: E402


def check(path):
    proj = pyflp.parse(path)
    r = a2t.convert_file(path)
    m = r.data["model"]
    mm = []

    def eq(what, a, b):
        if a != b:
            mm.append({"what": what, "pyflp": repr(a)[:200], "a2t": repr(b)[:200]})

    eq("tempo", proj.tempo, r.summary.get("tempo_bpm"))
    eq("version", str(proj.version), r.summary.get("fl_version"))
    eq("channel count", len(proj.channels), len(m["channels"]))
    for c, o in zip(proj.channels, m["channels"]):
        eq(f"channel {c.iid} name", c.name, o.get("name") or (o.get("plugin") or {}).get("name"))
        eq(f"channel {c.iid} iid", c.iid, o["index"])
    pats = list(proj.patterns)
    eq("pattern count", len(pats), len(m["patterns"]))
    by_index = {o["index"]: o for o in m["patterns"]}
    for p in pats:
        o = by_index.get(p.iid, {"index": None, "notes": []})
        eq(f"pattern {p.iid} index", p.iid, o["index"])
        eq(f"pattern {p.iid} name", p.name, o.get("name"))
        ours = [(n["position"], n["key_name_fl"], n["length"], n["velocity"], n["rack_channel"]) for n in o["notes"]]
        theirs = sorted((n.position, n.key, n.length, n.velocity, n.rack_channel) for n in p.notes)
        eq(f"pattern {p.iid} notes", theirs, sorted(ours))
    ins = list(proj.mixer)
    eq("insert count", len(ins), len(m["mixer"]["inserts"]))
    for a, b in zip(ins, m["mixer"]["inserts"]):
        eq(f"insert {a.iid} index", a.iid, b["index"])
        eq(f"insert {a.iid} name", a.name, b.get("name"))
        # PyFLP and a2t group slot plugin events differently (a2t: events
        # before SlotID.Index, confirmed by the Wrapper slot number), so
        # compare the set of plugins per insert instead of per slot.
        theirs = sorted((s.internal_name or "", s.name or "") for s in a if s.internal_name or s.name)
        ours = sorted((t["plugin"].get("internal_name") or "", t["plugin"].get("name") or "") for t in b["slots"] if t["plugin"])
        eq(f"insert {a.iid} plugins", theirs, ours)
    arrs = list(proj.arrangements)
    eq("arrangement count", len(arrs), len(m["arrangements"]))
    for a, b in zip(arrs, m["arrangements"]):
        eq(f"arr {a.iid} name", a.name, b.get("name"))
        tracks = list(a.tracks)
        eq(f"arr {a.iid} track count", len(tracks), len(b["tracks"]))
        items = sorted((i.position, i.length) for t in tracks for i in t)
        eq(f"arr {a.iid} playlist", items, sorted((i["position"], i["length"]) for i in b["playlist"]))
        for t, u in zip(tracks, b["tracks"]):
            eq(f"arr {a.iid} track {t.iid} name", t.name, u.get("name"))
        eq(f"arr {a.iid} timemarkers", [(t.position, t.name) for t in a.timemarkers],
           [(t["position"], t.get("name")) for t in b["time_markers"]])
    return {"file": path, "checks_failed": len(mm), "mismatches": mm}


if __name__ == "__main__":
    out = [check(p) for p in sys.argv[1:]]
    print(json.dumps(out, indent=1))
