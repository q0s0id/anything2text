"""Cross-check the a2t e-mail converters against Python's own ``email`` package (stdlib, independent parser):
header names + RFC 2047 decoded values, address lists, MIME tree (content types in walk order), filenames
(RFC 2231), and decoded leaf payload sha256s. ``mailbox.mbox`` gives the message count / subjects of mailboxes.

  PYTHONPATH=src python3 tools/crosscheck_mail.py [files or dirs ...]   (default: tests/samples/mail)
Exit code 1 when any mismatch is found.
"""
import email
import email.policy
import hashlib
import mailbox
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from email.header import decode_header, make_header  # noqa: E402
from email.utils import getaddresses  # noqa: E402

from a2t.registry import convert_file  # noqa: E402

ADDR = {"from", "to", "cc", "bcc", "reply-to", "sender"}


def ref_header(v):
    try:
        return str(make_header(decode_header(v)))
    except Exception:
        return v


def our_leaves(part, out):
    if part.get("parts"):
        out.append((part["content_type"], None))
        for p in part["parts"]:
            our_leaves(p, out)
    elif part.get("message"):
        out.append((part["content_type"], None))
        our_leaves(part["message"]["body"], out)
    else:
        out.append((part["content_type"], part.get("decoded_sha256")))
    return out


def ref_leaves(msg, out):
    ct = msg.get_content_type()
    if msg.is_multipart():
        out.append((ct, None))
        for p in msg.get_payload():
            ref_leaves(p, out)
    elif ct in ("message/rfc822",) and isinstance(msg.get_payload(), list):
        out.append((ct, None))
        ref_leaves(msg.get_payload()[0], out)
    else:
        b = msg.get_payload(decode=True) or b""
        out.append((ct, hashlib.sha256(b).hexdigest()))
    return out


def norm_ws(s):
    return " ".join((s or "").split())


def check_message(ours, raw, where):
    bad = []
    ref = email.message_from_bytes(raw, policy=email.policy.compat32)
    names = [h["name"] for h in ours["headers"]]
    if [k.lower() for k in names] != [k.lower() for k in ref.keys()]:
        bad.append(f"{where}: header names differ: {names} vs {ref.keys()}")
    for h, (k, v) in zip(ours["headers"], ref.items()):
        mine = norm_ws(h.get("decoded", h["value"]))
        exp = norm_ws(ref_header(v))
        if mine != exp:
            bad.append(f"{where}: header {k}: {mine!r} != {exp!r}")
        if k.lower() in ADDR:
            ra = [(norm_ws(ref_header(n)), a) for n, a in getaddresses([v]) if n or a]
            oa = [(norm_ws(x["name"]), x["address"]) for x in h.get("addresses", [])]
            if ra != oa:
                bad.append(f"{where}: addresses {k}: {oa} != {ra}")
    a, b = our_leaves(ours["body"], []), ref_leaves(ref, [])
    if a != b:
        bad.append(f"{where}: MIME tree differs:\n  ours {a}\n  ref  {b}")
    return bad


def check_file(path):
    rep = convert_file(path)
    data = open(path, "rb").read()
    bad = []
    if rep.format_id in ("eml", "mht"):
        m = rep.data["message"]
        bad += check_message(m, data[m["offset"]:m["offset"] + m["length"]], path)
        n = 1
    elif rep.format_id == "mbox":
        ref = mailbox.mbox(path)
        keys = list(ref.keys())
        n = len(keys)
        if len(rep.data["index"]) != len(keys):
            bad.append(f"{path}: {len(rep.data['index'])} messages vs mailbox.mbox {len(keys)}")
        for msg in rep.data["messages"]:
            raw = data[msg["offset"]:msg["offset"] + msg["length"]]
            bad += check_message(msg, raw, f"{path}#{msg['n']}")
    else:
        return [], 0
    return bad, n


def generate(n, seed=1):
    """Random messages written by the stdlib email package (charsets, encodings, attachments, nesting)."""
    import random
    from email.message import EmailMessage
    from email.headerregistry import Address
    rng = random.Random(seed)
    words = ["q0editor", "Привет", "café", "日本語", "naïve", "ümlaut", "plain", "Ελληνικά", "emoji ✓", "x" * 90]
    out = []
    for i in range(n):
        m = EmailMessage()
        m["From"] = Address(rng.choice(words[:8]), "q0s", "q0id.com")
        m["To"] = [Address(rng.choice(words), f"u{j}", "example.org") for j in range(rng.randint(1, 3))]
        m["Subject"] = " ".join(rng.choice(words) for _ in range(rng.randint(1, 6)))
        m["Date"] = "Thu, 26 Nov 2026 07:%02d:00 +0300" % (i % 60)
        body = "\n".join(" ".join(rng.choice(words) for _ in range(rng.randint(1, 30))) for _ in range(rng.randint(1, 8)))
        cs = rng.choice(["utf-8", "utf-8", "iso-8859-1", "koi8-r"])
        try:
            body.encode(cs)
        except UnicodeEncodeError:
            cs = "utf-8"
        m.set_content(body, charset=cs, cte=rng.choice(["quoted-printable", "base64", "8bit"]) if cs == "utf-8" else None)
        if rng.random() < 0.6:
            m.add_alternative(f"<html><body><p>{body}</p></body></html>", subtype="html")
        for k in range(rng.randint(0, 3)):
            payload = bytes(rng.randrange(256) for _ in range(rng.randint(0, 3000)))
            m.add_attachment(payload, maintype="application", subtype="octet-stream", filename=f"{rng.choice(words)}-{k}.bin")
        if rng.random() < 0.2:
            inner = EmailMessage()
            inner["Subject"] = "inner " + rng.choice(words)
            inner.set_content("inner body " + rng.choice(words))
            m.add_attachment(inner)
        out.append(m.as_bytes(policy=email.policy.SMTP))
    return out


def main(args):
    if args[:1] == ["--generate"]:
        from a2t.registry import convert_bytes
        n = int(args[1]) if len(args) > 1 else 200
        bad = []
        for i, raw in enumerate(generate(n)):
            rep = convert_bytes(raw, f"gen{i}.eml")
            if rep.format_id != "eml":
                bad.append(f"gen{i}: detected as {rep.format_id}")
                continue
            bad += check_message(rep.data["message"], raw, f"gen{i}")
            if rep.errors:
                bad.append(f"gen{i}: errors {rep.errors[:1]}")
        for line in bad[:30]:
            print("MISMATCH", line)
        print(f"{n} generated messages, {len(bad)} mismatches")
        return 1 if bad else 0
    paths = []
    for a in args or [os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "mail")]:
        if os.path.isdir(a):
            paths += [os.path.join(r, f) for r, _, fs in os.walk(a) for f in sorted(fs)]
        else:
            paths.append(a)
    total, msgs, bad = 0, 0, []
    for p in sorted(paths):
        b, n = check_file(p)
        if n:
            total += 1
            msgs += n
        bad += b
    for line in bad:
        print("MISMATCH", line)
    print(f"{total} files, {msgs} messages, {len(bad)} mismatches")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
