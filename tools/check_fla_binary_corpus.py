"""Run every binary FLA in /workspace/fla-corpus; report crashes, timeline alignment, sounds, SWF twin checks,
and the exact object-end check (every CPicFrame must end exactly at the next class/null tag).

usage: check_fla_binary_corpus.py [fla_dir] [swf_dir] [-v]
"""
import glob, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from a2t.registry import convert_file
from a2t.cfb import open_cfb
from a2t.formats.fla import stream_kind
from a2t.formats.fla_timeline import object_end_checks
from a2t.vendor.fla_decoder import decoder

args = [a for a in sys.argv[1:] if not a.startswith("-")]
verbose = "-v" in sys.argv
corpus = args[0] if len(args) > 0 else "/workspace/fla-corpus"
swfdir = args[1] if len(args) > 1 else "/workspace/swf-corpus"
crash = ok = sus = snd = 0
tail_n = tail_b = tail_raw = tail_str = 0
ex_ok = ex_bad = objs = bad_ends = resync_n = resync_b = root_bad = 0
for f in sorted(glob.glob(os.path.join(corpus, "*.fla"))):
    raw = open(f, "rb").read()
    if raw[:2] != b"\xd0\xcf":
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
    # exact object-end check, straight on the stream bytes
    cf = open_cfb(raw)
    for e in cf.walk():
        if e.type != 2 or stream_kind(e.name)[0] not in ("page", "symbol"):
            continue
        b = cf.read(e)
        if not b:
            continue
        try:
            dec = decoder.decode_symbol_stream(b)
        except Exception as ex:
            print("DECODE-ERROR", os.path.basename(f), e.name, ex); continue
        chk = object_end_checks(dec["body"], b, dec["class_map"])
        objs += chk["objects"]; bad_ends += len(chk["bad_ends"])
        resync_n += len(chk["resyncs"]); resync_b += chk["resync_bytes"]
        tail_n += len(chk["tails"]); tail_b += chk["tail_bytes"]
        tail_raw += chk["tail_raw_bytes"]; tail_str += chk["tail_string_bytes"]
        root_bad += not chk["root_ends_at_stream_end"]
        for fr in chk["frames"]:
            if fr["exact"]:
                ex_ok += 1
            else:
                ex_bad += 1
                print("NOT-EXACT", os.path.basename(f), e.name, fr)
        for be in chk["bad_ends"]:
            print("BAD-END", os.path.basename(f), e.name, be)
        if not chk["root_ends_at_stream_end"]:
            print("ROOT-SHORT", os.path.basename(f), e.name, dec["body"].get("_span"), len(b))
        if verbose:
            for rs in chk["resyncs"]:
                print("RESYNC", os.path.basename(f), e.name, rs)
    twin = os.path.join(swfdir, os.path.basename(f)[:-4] + ".swf")
    if os.path.exists(twin):
        sw = convert_file(twin)
        pages = [s for s in st if s["kind"] == "page"]
        fc = sum(max([l["frame_count"] for l in p.get("timeline") or []] or [0]) for p in pages)
        nscr = sum(1 for s in st for l in s.get("timeline") or [] for k in l["keyframes"] if k.get("script"))
        print("TWIN", os.path.basename(f), "fla_frames", fc, "| swf", sw.summary.get("stage"), "| fla_scripts", nscr, "swf_avm1", sw.summary.get("avm1_scripts"))
print(f"crashes={crash} keyframes_ok={ok} suspect={sus} sounds={snd}")
print(f"exact: frames_exact={ex_ok} frames_not_exact={ex_bad} objects={objs} objects_not_ending_at_tag={bad_ends} "
      f"roots_not_ending_at_stream_end={root_bad} resyncs={resync_n} resync_bytes={resync_b}")
print(f"tails: n={tail_n} bytes={tail_b} (decoded strings={tail_str}, raw fields={tail_raw}, unparsed={resync_b})")
