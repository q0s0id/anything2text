"""Run every binary FLA in /workspace/fla-corpus; report crashes, timeline alignment, sounds, SWF twin checks."""
import glob, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from a2t.registry import convert_file
corpus = sys.argv[1] if len(sys.argv) > 1 else "/workspace/fla-corpus"
swfdir = sys.argv[2] if len(sys.argv) > 2 else "/workspace/swf-corpus"
crash = ok = sus = snd = 0
for f in sorted(glob.glob(os.path.join(corpus, "*.fla"))):
    if open(f, "rb").read(2) != b"\xd0\xcf":
        continue
    try:
        r = convert_file(f)
    except Exception as e:
        crash += 1; print("CRASH", f, e); continue
    st = r.data.get("streams", [])
    for s in st:
        for l in s.get("timeline") or []:
            for k in l["keyframes"]:
                ok += k["alignment"] == "ok"; sus += k["alignment"] != "ok"
        snd += "sound" in s
    twin = os.path.join(swfdir, os.path.basename(f)[:-4] + ".swf")
    if os.path.exists(twin):
        sw = convert_file(twin)
        pages = [s for s in st if s["kind"] == "page"]
        fc = sum(max([l["frame_count"] for l in p.get("timeline") or []] or [0]) for p in pages)
        nscr = sum(1 for s in st for l in s.get("timeline") or [] for k in l["keyframes"] if k.get("script"))
        print("TWIN", os.path.basename(f), "fla_frames", fc, "| swf", sw.summary.get("stage"), "| fla_scripts", nscr, "swf_avm1", sw.summary.get("avm1_scripts"))
print(f"crashes={crash} keyframes_ok={ok} suspect={sus} sounds={snd}")
