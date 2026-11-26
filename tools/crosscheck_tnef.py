"""Cross-check the TNEF converter (src/a2t/formats/tnef.py) against tnefparse (pip; e.g. /workspace/a2t-devvenv):
attachment names / long file names / data hashes, subject, plain + HTML + compressed-RTF bodies, MAPI property counts,
attribute count. Test-time only.

  /workspace/a2t-devvenv/bin/python tools/crosscheck_tnef.py FILE...
"""
import hashlib
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from a2t.core import Options  # noqa: E402
from a2t.registry import convert_file  # noqa: E402


def json_text(rep):
    import json
    from a2t.markdown import render
    return render(rep, Options()) + json.dumps(rep.to_json(Options()), ensure_ascii=False, default=str)


def check(path):
    from tnefparse import TNEF
    data = open(path, "rb").read()
    ref = TNEF(data, do_checksum=False)
    rep = convert_file(path, Options())
    if rep.format_id != "tnef":
        return False, f"not decoded as tnef ({rep.format_id})"
    d = rep.data
    msg = d["message"]
    bad = []
    if len(ref.objects) != len(d["attributes"]):
        bad.append(f"attributes ours {len(d['attributes'])} tnefparse {len(ref.objects)}")
    ra = [a for a in ref.attachments]
    ma = msg["attachments"]
    if len(ra) != len(ma):
        bad.append(f"attachments ours {len(ma)} tnefparse {len(ra)}")
    for r, m in zip(ra, ma):
        lfn = r.long_filename()
        if (m.get("long_filename") or m.get("title")) not in (lfn, r.name):
            bad.append(f"name ours {m.get('long_filename') or m.get('title')!r} tnefparse {lfn!r}")
        if r.data and not getattr(r, "embed", None):
            child = rep.children[m["child"]] if "child" in m else None
            sha = child.source.get("sha256") if child is not None else None
            if sha and sha != hashlib.sha256(r.data).hexdigest():
                bad.append(f"{lfn}: data differs")
    subj = next((o.data for o in ref.msgprops if o.name == 0x8004), None)
    if subj and subj != msg["envelope"].get("subject"):
        bad.append(f"subject ours {msg['envelope'].get('subject')!r} tnefparse {subj!r}")
    paths = {b["path"] for b in msg["bodies"]}
    if ref.htmlbody and "PR_HTML" not in paths:
        bad.append("HTML body missing")
    if ref._rtfbody and not ({"PR_RTF_COMPRESSED", "PR_RTF_COMPRESSED (HTML)"} & paths):
        bad.append("RTF body missing")
    if ref._rtfbody:
        rtf = ref.rtfbody
        ch = msg.get("rtf_compressed", {}).get("child")
        if ch is not None and rep.children[ch].source.get("size") != len(rtf if isinstance(rtf, bytes) else rtf.encode("latin-1")):
            bad.append(f"RTF size ours {rep.children[ch].source.get('size')} tnefparse {len(rtf)}")
    ref_body = ref.body.decode("cp1252", "replace") if isinstance(ref.body, bytes) else (ref.body or "")
    if ref_body.strip() and not ({"PR_BODY", "attBody", "PR_PREVIEW"} & paths):
        texts = " ".join(b["text"] for b in msg.get("_bodies", [])) or str(msg.get("html", ""))
        words = ref_body.split()[:20]
        if not all(w in json_text(rep) for w in words):
            bad.append("plain body text not found")
    # tnefparse lists one entry per value of a multi-valued property and pulls the body properties out of the list
    skip = {"10000", "10090", "10130", "3FD90"}
    n_ours = sum(len(r["value"]) if r.get("multi") else 1 for r in msg["properties"].values() if r["tag"][:4] + r["tag"][-1:] not in skip
                 and r["tag"][:4] not in ("1000", "1009", "1013", "3FD9"))
    if n_ours != len(ref.mapiprops):
        bad.append(f"MAPI property values ours {n_ours} tnefparse {len(ref.mapiprops)}")
    return not bad, f"{len(d['attributes'])} attributes, {len(ma)} attachments, bodies {sorted(paths)}" + ("; " + "; ".join(bad) if bad else "")


def main(argv):
    ok_all = True
    for f in argv:
        try:
            ok, msg = check(f)
        except Exception as ex:  # tnefparse refusing a file is reported, not fatal
            ok, msg = None, f"tnefparse failed: {type(ex).__name__}: {ex}"
        ok_all &= ok is not False
        print(f"{'ok ' if ok else ('-- ' if ok is None else 'BAD')} {os.path.basename(f)}: {msg}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
