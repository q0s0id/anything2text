"""PyFLP side of the FLP cross-check. Needs an interpreter where PyFLP 2.x works (Python <= 3.11, e.g. a venv with
`pip install pyflp==2.2.1`). Prints JSON for each FILE: PyFLP's own event stream (id + exact serialised bytes, so it also
proves PyFLP's round-trip), and, when PyFLP can build its models, the semantic values tools/crosscheck_flp.py compares.

usage: python pyflp_dump.py FILE [...]
"""
import json
import sys
import warnings

warnings.simplefilter("ignore")
import pyflp  # noqa: E402
import pyflp as _pf  # noqa: E402


def events_only(path):
    """Run PyFLP's real event parser but capture the EventTree instead of building the Project models."""
    cap = {}
    orig = _pf.Project

    def grab(tree, **kw):
        cap["tree"], cap["kw"] = tree, kw
        return orig(tree, **kw)

    _pf.Project = grab
    try:
        try:
            pyflp.parse(path)
        except Exception as e:  # models may not exist (channel/score presets) - the events still do
            cap["model_error"] = f"{type(e).__name__}: {e}"
    finally:
        _pf.Project = orig
    return cap


def dump(path):
    out = {"file": path}
    try:
        cap = events_only(path)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    if "tree" not in cap:
        out["error"] = cap.get("model_error", "no event tree")
        return out
    out["events"] = [[int(e.id), bytes(e).hex(), type(e).__name__] for e in cap["tree"]]
    out["header"] = {"format": int(cap["kw"]["format"]), "channel_count": cap["kw"]["channel_count"], "ppq": cap["kw"]["ppq"]}
    if "model_error" in cap:
        out["model_error"] = cap["model_error"]
        return out
    try:
        p = pyflp.parse(path)
        m = {"tempo": p.tempo, "version": str(p.version), "channels": [(c.iid, c.name) for c in p.channels]}
        m["patterns"] = [{"iid": q.iid, "name": q.name,
                          "notes": sorted([n.position, n.key, n.length, n.velocity, n.rack_channel] for n in q.notes)} for q in p.patterns]
        m["inserts"] = []
        for a in p.mixer:
            m["inserts"].append({"iid": a.iid, "name": a.name,
                                 "plugins": sorted([s.internal_name or "", s.name or ""] for s in a if s.internal_name or s.name)})
        m["arrangements"] = []
        for a in p.arrangements:
            tracks = list(a.tracks)
            m["arrangements"].append({"iid": a.iid, "name": a.name, "tracks": [(t.iid, t.name) for t in tracks],
                                      "items": sorted([i.position, i.length] for t in tracks for i in t),
                                      "timemarkers": [[t.position, t.name] for t in a.timemarkers]})
        out["model"] = m
    except Exception as e:  # PyFLP model layer failed (presets / odd files): events are still compared
        out["model_error"] = f"{type(e).__name__}: {e}"
    return out


if __name__ == "__main__":
    print(json.dumps([dump(p) for p in sys.argv[1:]], default=str))
