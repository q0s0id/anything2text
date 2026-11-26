"""Cross-check a2t's FLP decoding against PyFLP (dev-only).

PyFLP 2.x does not work on Python >= 3.12, so the PyFLP half (tools/pyflp_dump.py) runs in a separate interpreter
(env PYFLP_PYTHON, else /workspace/venv310/bin/python, else the current one) and a2t runs in the current one.

Checks per file
  events  : same number of events; same id, size and exact bytes for every event (PyFLP re-serialises every event, so a
            match also proves a2t's offsets/sizes), same header format/channel count/PPQ
  model   : (when PyFLP can build its models) tempo, version, channels, patterns + notes, mixer inserts + plugins,
            arrangements, playlist items, time markers
Files PyFLP rejects (corrupted headers) are listed with both verdicts; a2t must report an error/warning, never crash.

usage: python tools/crosscheck_flp.py [FILE_OR_DIR ...]   (default: tests/samples/flp)   -> JSON summary, exit 1 on mismatch
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import a2t  # noqa: E402

EXTS = (".flp", ".fst", ".fsc")


def pyflp_python():
    for cand in (os.environ.get("PYFLP_PYTHON"), "/workspace/venv310/bin/python", "/workspace/venv311/bin/python", sys.executable):
        if cand and os.path.exists(cand):
            return cand


def collect(args):
    files = []
    for a in args or [os.path.join(ROOT, "tests", "samples", "flp")]:
        if os.path.isdir(a):
            for r, _, fs in os.walk(a):
                files += [os.path.join(r, f) for f in fs if f.lower().endswith(EXTS)]
        else:
            files.append(a)
    return sorted(files)


def run_pyflp(files):
    res = []
    for i in range(0, len(files), 25):
        p = subprocess.run([pyflp_python(), os.path.join(ROOT, "tools", "pyflp_dump.py"), *files[i:i + 25]],
                           capture_output=True, text=True)
        if p.returncode:
            raise SystemExit("pyflp_dump failed: " + p.stderr[-500:])
        res += json.loads(p.stdout)
    return res


def compare(ref: dict, path: str) -> dict:
    mm = []
    superset = []

    def eq(what, theirs, ours):
        if theirs != ours:
            mm.append({"what": what, "pyflp": repr(theirs)[:200], "a2t": repr(ours)[:200]})

    data = open(path, "rb").read()
    rep = a2t.convert_file(path)
    if "error" in ref:
        return {"file": path, "pyflp_rejects": ref["error"], "a2t_errors": [e.get("error") for e in rep.errors][:2],
                "a2t_warnings": rep.warnings[:2], "a2t_flagged": bool(rep.errors or rep.warnings),
                "mismatches": [] if (rep.errors or rep.warnings) else [{"what": "damaged file not flagged by a2t"}]}
    evs = rep.data["events"]
    eq("event count", len(ref["events"]), len(evs))
    offs = [e["offset"] for e in evs] + [len(data)]
    bad = 0
    normalised = 0
    for k, (e, (rid, rhex, cls)) in enumerate(zip(evs, ref["events"])):
        raw = data[offs[k]:offs[k + 1]]
        if cls == "BoolEvent" and e["id"] == rid and len(raw) == len(rhex) // 2 and raw[:-1].hex() == rhex[:-2] and bool(raw[-1]) == bool(int(rhex[-2:], 16)):
            normalised += 1  # PyFLP re-serialises booleans as 0/1; the file byte (e.g. 0x03) is kept by a2t
            continue
        if e["id"] != rid or raw.hex() != rhex:
            bad += 1
            if bad <= 5:
                mm.append({"what": f"event {k} @{e['offset']}", "pyflp": f"id {rid} {rhex[:40]}", "a2t": f"id {e['id']} {raw.hex()[:40]}"})
    h = rep.data["header"]
    eq("header", (ref["header"]["format"], ref["header"]["channel_count"], ref["header"]["ppq"]), (h["format"], h["channel_count"], h["ppq"]))
    if "model" in ref:
        r, m = ref["model"], rep.data["model"]
        eq("tempo", r["tempo"], rep.summary.get("tempo_bpm"))
        eq("version", r["version"], rep.summary.get("fl_version"))
        eq("channel count", len(r["channels"]), len(m["channels"]))
        for (iid, name), o in zip(r["channels"], m["channels"]):
            eq(f"channel {iid} iid", iid, o["index"])
            eq(f"channel {iid} name", name, o.get("name") or (o.get("plugin") or {}).get("name"))
        eq("pattern count", len(r["patterns"]), len(m["patterns"]))
        by_index = {o["index"]: o for o in m["patterns"]}
        for p in r["patterns"]:
            o = by_index.get(p["iid"], {"index": None, "notes": []})
            eq(f"pattern {p['iid']} name", p["name"], o.get("name"))
            ours = sorted([n["position"], n["key_name_fl"], n["length"], n["velocity"], n["rack_channel"]] for n in o["notes"])
            eq(f"pattern {p['iid']} notes", p["notes"], ours)
        eq("insert count", len(r["inserts"]), len(m["mixer"]["inserts"]))
        for a, b in zip(r["inserts"], m["mixer"]["inserts"]):
            eq(f"insert {a['iid']} index", a["iid"], b["index"])
            eq(f"insert {a['iid']} name", a["name"], b.get("name"))
            ours = sorted([t["plugin"].get("internal_name") or "", t["plugin"].get("name") or ""] for t in b["slots"] if t["plugin"])
            if ours != a["plugins"] and all(x in ours for x in a["plugins"]):
                # PyFLP drops plugins whose slot-index event it cannot attribute (verified against the raw events:
                # the extra plugins are real, with their own 201 InternalName + 98 slot index)
                superset.append({"insert": a["iid"], "a2t_extra": [x for x in ours if x not in a["plugins"]]})
            else:
                eq(f"insert {a['iid']} plugins", a["plugins"], ours)
        eq("arrangement count", len(r["arrangements"]), len(m["arrangements"]))
        for a, b in zip(r["arrangements"], m["arrangements"]):
            eq(f"arr {a['iid']} name", a["name"], b.get("name"))
            eq(f"arr {a['iid']} track count", len(a["tracks"]), len(b["tracks"]))
            eq(f"arr {a['iid']} playlist", a["items"], sorted([i["position"], i["length"]] for i in b["playlist"]))
            for (tid, tname), u in zip(a["tracks"], b["tracks"]):
                eq(f"arr {a['iid']} track {tid} name", tname, u.get("name"))
            eq(f"arr {a['iid']} timemarkers", a["timemarkers"], [[t["position"], t.get("name")] for t in b["time_markers"]])
    return {"file": path, "events": len(evs), "model_compared": "model" in ref, "bool_events_normalised_by_pyflp": normalised,
            "a2t_superset_of_pyflp": superset, "mismatches": mm}


def main(args):
    files = collect(args)
    refs = run_pyflp(files)
    results = [compare(r, f) for r, f in zip(refs, files)]
    bad = [r for r in results if r["mismatches"]]
    summary = {"files": len(results), "with_model": sum(1 for r in results if r.get("model_compared")),
               "events_compared": sum(r.get("events", 0) for r in results),
               "pyflp_rejected": sum(1 for r in results if "pyflp_rejects" in r), "files_with_mismatch": len(bad),
               "bool_bytes_normalised_by_pyflp": sum(r.get("bool_events_normalised_by_pyflp", 0) for r in results),
               "inserts_where_pyflp_drops_plugins": sum(len(r.get("a2t_superset_of_pyflp", [])) for r in results)}
    print(json.dumps({"summary": summary, "mismatches": bad}, indent=1, default=str))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
