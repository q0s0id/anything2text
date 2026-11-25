"""FLA <-> SWF twin cross-check over corpora: scenes, frame labels, frame scripts, instance names/positions.

usage: crosscheck_fla_swf.py [fla_dir=/workspace/fla-corpus] [swf_dir=/workspace/swf-corpus] [-v]
Pairs files by stem; exit 1 if any twin disagrees.
"""
import glob, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from a2t.registry import convert_file
from a2t.formats.fla_swf_crosscheck import crosscheck

args = [a for a in sys.argv[1:] if not a.startswith("-")]
verbose = "-v" in sys.argv
fdir = args[0] if args else "/workspace/fla-corpus"
sdir = args[1] if len(args) > 1 else "/workspace/swf-corpus"
bad = n = 0
for f in sorted(glob.glob(os.path.join(fdir, "*.fla"))):
    twin = os.path.join(sdir, os.path.basename(f)[:-4] + ".swf")
    if not os.path.exists(twin):
        continue
    n += 1
    r = crosscheck(convert_file(f).data, convert_file(twin).data)
    fails = [c for c in r["checks"] if not c["ok"]]
    bad += bool(fails)
    print(("OK  " if r["ok"] else "FAIL"), os.path.basename(f), r["fla_kind"], f"{len(r['checks'])} checks")
    for c in (r["checks"] if verbose else fails):
        print("   ", "ok" if c["ok"] else "MISMATCH", c["check"], "" if c["ok"] and not verbose else f"fla={str(c['fla'])[:150]} swf={str(c['swf'])[:150]}")
print(f"twins={n} disagreeing={bad}")
sys.exit(1 if bad else 0)
