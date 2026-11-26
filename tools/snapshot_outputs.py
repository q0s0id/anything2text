#!/usr/bin/env python3
"""Snapshot JSON + Markdown output hashes of every sample (byte-identity check for budget changes).

  tools/snapshot_outputs.py --out before.json [--dir D ...] [--max-size N]
  tools/snapshot_outputs.py --out after.json && tools/snapshot_outputs.py --diff before.json after.json

Volatile fields (stats.elapsed_ms, source.mtime) are removed before hashing."""
from __future__ import annotations
import argparse, hashlib, json, os, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def _strip(rep):
    rep.stats.pop("elapsed_ms", None)
    rep.source.pop("mtime", None)
    for c in rep.children:
        _strip(c)


def snap(path, bridge=True):
    from a2t import registry, markdown
    from a2t.core import Options
    rep = registry.convert_file(path, Options(use_bridge=bridge))
    _strip(rep)
    j = json.dumps(rep.to_json(), sort_keys=True, default=str).encode()
    md = markdown.render(rep).encode()
    return {"json": hashlib.sha256(j).hexdigest(), "md": hashlib.sha256(md).hexdigest(), "json_len": len(j), "md_len": len(md)}


def files(dirs, max_size):
    out = []
    for d in dirs:
        for root, ds, fs in os.walk(d):
            ds.sort()
            if "hostile" in root.split(os.sep):
                continue
            for f in sorted(fs):
                p = os.path.join(root, f)
                if os.path.getsize(p) <= max_size:
                    out.append(p)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--dir", action="append")
    ap.add_argument("--max-size", type=int, default=60_000_000)
    ap.add_argument("--diff", nargs=2)
    ap.add_argument("--no-bridge", action="store_true", help="native decoders only (the q0dump bridge output order of HashMap-backed"
                    " fields such as layer_metadata varies between runs)")
    a = ap.parse_args()
    if a.diff:
        x, y = (json.load(open(p)) for p in a.diff)
        bad = [k for k in sorted(set(x) | set(y)) if x.get(k) != y.get(k)]
        for k in bad:
            print("DIFF", k, x.get(k), y.get(k))
        print(f"{len(x)} vs {len(y)} files, {len(bad)} differ")
        return 1 if bad else 0
    dirs = a.dir or [os.path.join(ROOT, "tests", "samples")]
    res = {}
    t0 = time.time()
    for p in files(dirs, a.max_size):
        try:
            res[p] = snap(p, not a.no_bridge)
        except Exception as e:
            res[p] = {"error": f"{type(e).__name__}: {e}"}
    json.dump(res, open(a.out, "w"), indent=0, sort_keys=True)
    print(f"{len(res)} files in {time.time()-t0:.0f}s -> {a.out}")


if __name__ == "__main__":
    sys.exit(main())
