#!/usr/bin/env python3
"""Fuzz harness: mutate every sample under tests/samples and run the converter registry.

Mutations (deterministic per seed): truncation at several points, random bit flips, zeroed ranges,
inflated length fields (0xFFFFFFFF / 0x7FFFFFFF / 0x10000 written over aligned 1/2/4-byte words).

Outcome classes per run:
  escaped   - exception escaped a2t.registry.convert_bytes            (always a bug)
  internal  - converter raised, registry fell back to generic (rep.errors with a traceback) (bug: want partial result)
  hang      - exceeded the time limit                                (bug)
  render    - Report -> Markdown/JSON rendering raised               (bug)
Usage: tools/fuzz_samples.py [--seeds N] [--limit-s 10] [--ext .mid,.flp] [--json out.json] [-v]

--structured: use the structure-aware mutators of tools/structfuzz.py instead (q0v/qvs, q0s/q1s, FLP,
MIDI, FLA): framing stays valid (lengths, CRCs, re-deflated bodies, re-zipped XFL) while lengths, counts,
varints, offsets, dimensions and CFB ids get hostile values. The process address space is capped
(--mem-mb, default 3072) so a runaway allocation shows up as a MemoryError instead of the OOM killer.
"""
from __future__ import annotations
import argparse, collections, json, os, random, signal, struct, sys, time, traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
SAMPLES = os.path.join(ROOT, "tests", "samples")


class Timeout(BaseException):
    pass


def _alarm(signum, frame):
    raise Timeout()


def mutations(data: bytes, seed: int, n_random: int = 3):
    """Yield (label, bytes). Deterministic for (data, seed)."""
    rng = random.Random(seed * 1000003 + len(data))
    n = len(data)
    if n == 0:
        return
    pts = sorted({0, 1, 4, 8, n // 4, n // 2, (3 * n) // 4, n - 1, max(0, n - 16)} - {n})
    if seed == 0:
        for p in pts:
            yield f"trunc@{p}", data[:p]
    for i in range(n_random):
        b = bytearray(data)
        for _ in range(rng.choice([1, 2, 8, 32])):
            b[rng.randrange(n)] ^= 1 << rng.randrange(8)
        yield f"bitflip#{seed}.{i}", bytes(b)
    for i in range(n_random):
        b = bytearray(data)
        s = rng.randrange(n)
        ln = min(n - s, rng.choice([1, 4, 16, 64, 512]))
        b[s:s + ln] = bytes(ln)
        yield f"zero@{s}+{ln}#{seed}.{i}", bytes(b)
    # headers are where length fields live: bias towards the first 256 bytes
    for i in range(n_random * 2):
        b = bytearray(data)
        size = rng.choice([1, 2, 4, 4, 8])
        hi = min(n - size, 256 if rng.random() < 0.7 else n - size)
        if hi < 0:
            continue
        pos = rng.randrange(hi + 1)
        big = rng.choice([0xFFFFFFFF, 0x7FFFFFFF, 0x10000, 0x80000000, 0xFFFFFFFFFFFFFFFF])
        b[pos:pos + size] = (big & ((1 << (8 * size)) - 1)).to_bytes(size, rng.choice(["little", "big"]))
        yield f"biglen@{pos}/{size}#{seed}.{i}", bytes(b)


def run_one(data: bytes, name: str, limit_s: float):
    from a2t import registry
    from a2t import markdown
    old = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, limit_s)
    try:
        rep = registry.convert_bytes(data, name)
        errs = []

        def walk(r):
            errs.extend(e for e in r.errors if "traceback" in e)
            for c in r.children:
                walk(c)
        walk(rep)
        try:
            markdown.render(rep)
            json.dumps(rep.to_json(), default=str)
        except Timeout:
            return "hang", "render timeout"
        except Exception as e:
            return "render", f"{type(e).__name__}: {e}"
        if errs:
            e = errs[0]
            last = e["traceback"].strip().splitlines()
            return "internal", f'{e["converter"]}: {e["error"][:100]} @ {last[-3].strip()[:90] if len(last) > 2 else ""}'
        return "ok", ""
    except Timeout:
        return "hang", ""
    except Exception as e:
        tb = traceback.extract_tb(e.__traceback__)[-1]
        return "escaped", f"{type(e).__name__}: {str(e)[:100]} @ {os.path.basename(tb.filename)}:{tb.lineno}"
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def samples(exts=None, roots=None):
    out = []
    for base in roots or [SAMPLES]:
      for root, _, files in os.walk(base):
        for fn in sorted(files):
            p = os.path.join(root, fn)
            if exts and os.path.splitext(fn)[1].lower() not in exts:
                continue
            out.append(p)
    return sorted(set(out))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=2)
    ap.add_argument("--limit-s", type=float, default=10.0)
    ap.add_argument("--ext", default="")
    ap.add_argument("--max-size", type=int, default=3_000_000)
    ap.add_argument("--dir", action="append", help="extra sample directory (repeatable); replaces tests/samples when given")
    ap.add_argument("--every", type=int, default=1, help="only every Nth file (for big corpora)")
    ap.add_argument("--structured", action="store_true", help="structure-aware mutators (tools/structfuzz.py)")
    ap.add_argument("--mem-mb", type=int, default=3072, help="RLIMIT_AS in --structured mode (0 = none)")
    ap.add_argument("--json")
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    exts = {e if e.startswith(".") else "." + e for e in a.ext.split(",") if e} or None
    gen = mutations
    if a.structured:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import structfuzz
        exts = exts or set(structfuzz.MUTATORS)
        gen = lambda d, seed, _p=None: structfuzz.structured_mutations(d, os.path.splitext(_p)[1].lower(), seed)
        if a.mem_mb:
            import resource
            lim = a.mem_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (lim, lim))
    slow = []
    by_ext = collections.defaultdict(collections.Counter)
    classes = collections.defaultdict(collections.Counter)  # ext -> signature -> count
    examples = {}
    t0 = time.time()
    for p in samples(exts, a.dir)[:: a.every]:
        data = open(p, "rb").read()
        if len(data) > a.max_size:
            continue
        ext = os.path.splitext(p)[1].lower() or "(none)"
        for seed in range(a.seeds):
            for label, m in (gen(data, seed, p) if a.structured else gen(data, seed)):
                t = time.time()
                kind, detail = run_one(m, os.path.basename(p), a.limit_s)
                dt = time.time() - t
                if dt > 2:
                    slow.append((dt, os.path.relpath(p, ROOT), label, kind))
                by_ext[ext]["runs"] += 1
                if kind != "ok":
                    by_ext[ext][kind] += 1
                    sig = f"{kind}: {detail}" if kind != "hang" else f"hang"
                    classes[ext][sig] += 1
                    examples.setdefault((ext, sig), (os.path.relpath(p, ROOT), label, seed))
                    if a.v:
                        print(f"[{kind}] {os.path.relpath(p, ROOT)} {label} {detail}", flush=True)
    print(f"{'ext':10} {'runs':>6} {'escaped':>8} {'internal':>9} {'hang':>5} {'render':>7}")
    tot = collections.Counter()
    for ext in sorted(by_ext):
        c = by_ext[ext]
        tot.update(c)
        print(f"{ext:10} {c['runs']:6} {c['escaped']:8} {c['internal']:9} {c['hang']:5} {c['render']:7}")
    print(f"{'TOTAL':10} {tot['runs']:6} {tot['escaped']:8} {tot['internal']:9} {tot['hang']:5} {tot['render']:7}   ({time.time()-t0:.0f}s)")
    print("\nCrash classes:")
    for ext in sorted(classes):
        for sig, n in classes[ext].most_common():
            ex = examples[(ext, sig)]
            print(f"  {ext:8} x{n:<4} {sig}\n           e.g. {ex[0]} {ex[1]}")
    if slow:
        print(f"\nSlowest runs (> 2 s, {len(slow)} total):")
        for dt, rel, label, kind in sorted(slow, reverse=True)[:15]:
            print(f"  {dt:6.1f}s {kind:8} {rel} {label}")
    if a.json:
        json.dump({"by_ext": {k: dict(v) for k, v in by_ext.items()},
                   "classes": {k: dict(v) for k, v in classes.items()},
                   "slow": [list(x) for x in sorted(slow, reverse=True)]}, open(a.json, "w"), indent=1)
    return 1 if (tot["escaped"] + tot["internal"] + tot["hang"] + tot["render"]) else 0


if __name__ == "__main__":
    sys.exit(main())
