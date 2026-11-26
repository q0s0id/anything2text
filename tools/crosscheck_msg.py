"""Cross-check the .msg converter and the LZFu decompressor (dev-only; run with the devvenv python):

  /workspace/a2t-devvenv/bin/python tools/crosscheck_msg.py [--generate N]

* decompress_rtf vs compressed_rtf.decompress on our own compressor output, on compressed_rtf.compress output
  (random RTF-ish texts) and on the samples' PR_RTF_COMPRESSED streams;
* extract_msg vs a2t on every tests/samples/msg/*.msg (subject, sender, body, html, recipients, attachments).
"""
import glob
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.path.insert(0, HERE)
import compressed_rtf  # noqa: E402
import extract_msg  # noqa: E402

from a2t.core import Options  # noqa: E402
from a2t.formats.mail import decompress_rtf  # noqa: E402
from a2t.registry import convert_bytes  # noqa: E402
from gen_msg_samples import lzfu_compress  # noqa: E402

bad = 0


def check(cond, what):
    global bad
    if not cond:
        bad += 1
        print("MISMATCH:", what)


def rand_rtf(rng):
    words = ["{\\rtf1", "\\ansi", "\\par", "\\b", "hello", "world", "q0editor", "\\'e9", "{\\*\\htmltag64 <p>}", "}", " ", "\r\n",
             "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "\\pard\\plain\\f0\\fs20"]
    return "".join(rng.choice(words) for _ in range(rng.randint(0, 600))).encode("latin-1") + bytes(rng.randrange(256) for _ in range(rng.randint(0, 40)))


def main(n):
    rng = random.Random(7)
    for i in range(n):
        raw = rand_rtf(rng)
        for label, comp in (("ours", lzfu_compress(raw)), ("compressed_rtf", compressed_rtf.compress(raw, compressed=True))):
            got, info = decompress_rtf(comp)
            check(got == raw and info.get("crc_ok") is not False, f"lzfu #{i} {label}")
            check(compressed_rtf.decompress(comp) == raw, f"compressed_rtf.decompress #{i} {label}")
        mela = compressed_rtf.compress(raw, compressed=False)
        check(decompress_rtf(mela)[0] == raw, f"mela #{i}")
    print(f"lzfu: {n} random texts x 3 encodings")
    for p in sorted(glob.glob(os.path.join(HERE, "..", "tests", "samples", "msg", "*.msg"))):
        data = open(p, "rb").read()
        rep = convert_bytes(data, p, Options())
        if rep.format_id != "msg":
            print(os.path.basename(p), "->", rep.format_id, "(not a message; skipped)")
            continue
        m = extract_msg.openMsg(p, errorBehavior=extract_msg.enums.ErrorBehavior.ATTACH_NOT_IMPLEMENTED)
        msg = rep.data["message"]
        env = msg["envelope"]
        check(env.get("subject") == m.subject, f"{p} subject {env.get('subject')!r} != {m.subject!r}")
        ours_body = msg["properties"].get("1000001F", msg["properties"].get("1000001E", {})).get("value")
        check((ours_body or None) == (m.body or None) or (ours_body or "").rstrip("\0") == (m.body or "").rstrip("\0"), f"{p} body")
        theirs_html = m.htmlBody
        ours_html = msg["properties"].get("10130102", {}).get("value")
        if theirs_html and isinstance(ours_html, bytes):
            check(ours_html == theirs_html, f"{p} html")
        if m.compressedRtf:
            check(decompress_rtf(m.compressedRtf)[0] == compressed_rtf.decompress(m.compressedRtf), f"{p} rtf")
        check(sorted(r.email for r in m.recipients) == sorted(r["email"] for r in msg["recipients"]), f"{p} recipients")
        check(m.sender is None or (m.sender in ", ".join(env.get("from", [])) or env.get("from", [""])[0].startswith(m.sender.split(" <")[0])), f"{p} sender {m.sender!r} vs {env.get('from')}")
        names = []
        for a in m.attachments:
            nm = getattr(a, "longFilename", None) or getattr(a, "shortFilename", None) or getattr(a, "displayName", None) or getattr(a, "name", None)
            names.append(nm)
            if isinstance(getattr(a, "data", None), bytes):
                ours = next((x for x in msg["attachments"] if x.get("filename") == nm), None)
                check(ours is not None and ours.get("bytes") == len(a.data), f"{p} attachment {nm}")
        check(len(m.attachments) == len(msg["attachments"]), f"{p} attachment count {len(m.attachments)} vs {len(msg['attachments'])}")
        print(os.path.basename(p), "ok" if not bad else "", names)
        m.close()
    print("mismatches:", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    n = int(sys.argv[sys.argv.index("--generate") + 1]) if "--generate" in sys.argv else 30
    sys.exit(main(n))
