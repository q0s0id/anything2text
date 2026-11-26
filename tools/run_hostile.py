#!/usr/bin/env python3
"""Run every hostile file (tools/gen_hostile.py output) through a2t in a subprocess with an address-space
limit and a wall-clock timeout; report time, peak RSS, output size, budget notes and failures.

  tools/run_hostile.py [DIR=out-hostile] [--timeout 120] [--mem-mb 4096] [--json out.json]

Failure classes: timeout, oom/killed, traceback (converter exception reached the registry fallback),
escaped (exception out of convert/render)."""
from __future__ import annotations
import argparse, json, os, resource, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def child(path):
    sys.path.insert(0, os.path.join(ROOT, "src"))
    from a2t import registry, markdown
    out = {"file": os.path.basename(path)}
    t0 = time.time()
    try:
        rep = registry.convert_file(path)
        out["convert_s"] = round(time.time() - t0, 2)
        md = markdown.render(rep)
        js = json.dumps(rep.to_json(), default=str)
        out["md_bytes"], out["json_bytes"] = len(md), len(js)
        tb, notes, warns, errs, n = [], [], 0, 0, 0
        stack = [rep]
        while stack:
            r = stack.pop()
            n += 1
            tb += [f'{e.get("converter")}: {e.get("error")}' for e in r.errors if "traceback" in e]
            notes += [b["what"] for b in r.stats.get("budget_exceeded", [])]
            warns += len(r.warnings)
            errs += len(r.errors)
            stack.extend(r.children)
        out.update(format=rep.format_id, reports=n, tracebacks=tb[:5], n_tracebacks=len(tb), budget=sorted(set(notes)),
                   warnings=warns, errors=errs)
    except BaseException as e:  # noqa
        out["escaped"] = f"{type(e).__name__}: {str(e)[:200]}"
    out["total_s"] = round(time.time() - t0, 2)
    out["maxrss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
    print("@@RESULT" + json.dumps(out))


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--child":
        lim = int(sys.argv[3]) << 20
        resource.setrlimit(resource.RLIMIT_AS, (lim, lim))
        sys.setrecursionlimit(10000) if False else None
        child(sys.argv[2])
        return 0
    ap = argparse.ArgumentParser()
    ap.add_argument("dir", nargs="?", default=os.path.join(ROOT, "out-hostile"))
    ap.add_argument("--timeout", type=float, default=120)
    ap.add_argument("--mem-mb", type=int, default=4096)
    ap.add_argument("--only", default="")
    ap.add_argument("--json")
    a = ap.parse_args()
    res = []
    bad = 0
    for fn in sorted(os.listdir(a.dir)):
        if a.only and not any(x in fn for x in a.only.split(",")):
            continue
        p = os.path.join(a.dir, fn)
        t0 = time.time()
        try:
            cp = subprocess.run([sys.executable, __file__, "--child", p, str(a.mem_mb)], capture_output=True, text=True, timeout=a.timeout)
            line = next((l for l in cp.stdout.splitlines() if l.startswith("@@RESULT")), None)
            r = json.loads(line[8:]) if line else {"file": fn, "killed": f"rc={cp.returncode} {cp.stderr.strip().splitlines()[-1][:200] if cp.stderr.strip() else ''}"}
        except subprocess.TimeoutExpired:
            r = {"file": fn, "timeout": a.timeout}
        r["wall_s"] = round(time.time() - t0, 1)
        r["case"] = fn.split("__")[0]
        fail = r.get("timeout") or r.get("killed") or r.get("escaped") or r.get("n_tracebacks")
        bad += bool(fail)
        res.append(r)
        status = "FAIL" if fail else "ok  "
        detail = r.get("escaped") or r.get("killed") or (f"timeout {a.timeout}s" if r.get("timeout") else "") or "; ".join(r.get("tracebacks", []))
        print(f"{status} {r['case']:32} {r.get('format', '?'):10} {r['wall_s']:6.1f}s rss={r.get('maxrss_mb', '?'):>5}MB json={r.get('json_bytes', 0)/1e6:8.1f}MB "
              f"budget={','.join(r.get('budget', [])) or '-'} {detail[:160]}", flush=True)
    print(f"\n{len(res)} files, {bad} failing")
    if a.json:
        json.dump(res, open(a.json, "w"), indent=1)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
