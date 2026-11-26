#!/usr/bin/env python3
"""Cross-check the Unity SerializedFile decoder against UnityPy (dev venv only).

  /workspace/a2t-devvenv/bin/python tools/crosscheck_unity.py FILE...   -> JSON {file: {objects, mismatches}}
Compares the object table (path IDs, class IDs, byte offsets/sizes, types, externals) and every type-tree
decoded field (UnityPy read_typetree) with our report.
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def norm(v):
    from a2t.core import Blob
    if isinstance(v, Blob):
        return v.data.hex()
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).hex()
    if isinstance(v, dict):
        if "$map" in v and len(v) == 1:
            return [norm(x) for x in v["$map"]]
        if set(v) == {"count", "element", "bytes"}:
            return norm(v["bytes"])
        return {k: norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        if v and all(isinstance(x, int) and 0 <= x < 256 for x in v) and False:
            return bytes(v).hex()
        return [norm(x) for x in v]
    if isinstance(v, float):
        return round(v, 6)
    return v


def diff(a, b, p="", out=None):
    out = [] if out is None else out
    if len(out) >= 5:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in list(a) + [k for k in b if k not in a]:
            if k not in a or k not in b:
                out.append(f"{p}.{k}: only in {'ours' if k in a else 'theirs'}")
            else:
                diff(a[k], b[k], f"{p}.{k}", out)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            diff(x, y, f"{p}[{i}]", out)
    elif isinstance(a, str) and isinstance(b, list) and all(isinstance(x, int) and 0 <= x < 256 for x in b) and bytes(b).hex() == a:
        pass
    elif a != b:
        out.append(f"{p}: ours {str(a)[:120]} theirs {str(b)[:120]} ({type(a).__name__}/{type(b).__name__})")
    return out


def check(path):
    import UnityPy
    from a2t.registry import convert_bytes
    data = open(path, "rb").read()
    rep = convert_bytes(data, path)
    sers = []

    def walk(r):
        if r.format_id == "unity_serialized":
            sers.append(r)
        for c in r.children:
            walk(c)
    walk(rep)
    env = UnityPy.load(path)
    theirs = []
    for f in env.files.values():
        fs = [f] if hasattr(f, "objects") else [x for x in getattr(f, "files", {}).values() if hasattr(x, "objects")]
        theirs += fs
    mism, n = [], 0
    if len(theirs) != len(sers):
        mism.append(f"serialized files: ours {len(sers)} theirs {len(theirs)}")
    for ours, th in zip(sers, theirs):
        objs = {o["path_id"]: o for o in ours.data["objects"]}
        if [x.path for x in th.externals] != [x["path"] for x in ours.data["externals"]]:
            mism.append("externals differ")
        for pid, ob in th.objects.items():
            n += 1
            o = objs.get(pid)
            if o is None:
                mism.append(f"path id {pid} missing")
                continue
            for k, tv in (("class_id", ob.class_id), ("byte_start", ob.byte_start), ("byte_size", ob.byte_size)):
                if o[k] != tv:
                    mism.append(f"{pid} {k}: ours {o[k]} theirs {tv}")
            try:
                tt = ob.read_typetree()
            except Exception as e:  # noqa: BLE001
                tt = f"ERR {e}"
            if o.get("fields") is not None and ours.data["header"]["type_tree_enabled"]:
                a, b = norm(o["fields"]), norm(tt)
                d = diff(a, b) if a != b else []
                if d:
                    mism.append({"path_id": pid, "class": o["class"], "diffs": d})
    return {"objects": n, "mismatches": mism}


if __name__ == "__main__":
    print(json.dumps({p: check(p) for p in sys.argv[1:]}, indent=1, default=str))
