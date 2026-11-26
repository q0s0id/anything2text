"""Cross-check the a2t RTF converter against independent dev-only libraries (/workspace/a2t-devvenv):
striprtf (plain text, word sets), oletools.rtfobj (embedded OLE objects: class, Package file name, payload
sha256), RTFDE (Outlook HTML de-encapsulation, compared as normalised text) — on the samples and on
``--generate N`` random documents (unicode via \\u, cp1251 \\'hh, groups, tables) checked character-exactly
against striprtf.

  /workspace/a2t-devvenv/bin/python tools/crosscheck_rtf.py [--generate N] [files or dirs]
"""
import hashlib
import os
import random
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from a2t.registry import convert_bytes  # noqa: E402


def our_words(rep):
    d = rep.data
    parts = [b["text"] for b in d["blocks"] if b["type"] == "paragraph"]
    parts += [c for b in d["blocks"] if b["type"] == "table" for r in b["rows"] for c in r]
    parts += [f["text"] for f in d["footnotes"]] + [h["text"] for h in d["headers_footers"]]
    parts += [b.get("list", {}).get("bullet", "") for b in d["blocks"] if b.get("list")]
    return words(" ".join(parts))


def words(t):
    return {w for w in re.split(r"[\s|,.;:()\[\]{}!?\"'*]+", t) if w and not re.fullmatch(r"[0-9a-fA-F]{16,}", w)}


def check_text(data, rep, where):
    from striprtf.striprtf import rtf_to_text
    ref = words(rtf_to_text(data.decode("latin-1"), errors="ignore"))
    mine = our_words(rep)
    only_ref = {w for w in ref - mine if not w.startswith("HYPERLINK") and "\ufffd" not in w and len(w) > 1
                and not re.search("[\ud800-\udfff]", w)}  # striprtf leaves surrogate pairs unjoined
    only_ref -= {"https", "//q0id", "com/", "q0id", "com", "|"}
    return [f"{where}: words only in striprtf: {sorted(only_ref)[:12]}"] if only_ref else []


def check_objects(data, rep, where):
    from oletools.rtfobj import RtfObjParser
    p = RtfObjParser(data)
    p.parse()
    ref = [o for o in p.objects if o.is_ole]
    mine = rep.data["objects"]
    bad = []
    if len(ref) != len(mine):
        return [f"{where}: {len(mine)} objects vs rtfobj {len(ref)}"]
    for o, r in zip(mine, ref):
        ole = o.get("ole1", {})
        if ole.get("class_name") != (r.class_name.decode("latin-1").rstrip("\0") if isinstance(r.class_name, bytes) else r.class_name):
            bad.append(f"{where}: class {ole.get('class_name')} vs {r.class_name}")
        if r.is_package:
            if ole.get("package", {}).get("label") != r.filename:
                bad.append(f"{where}: package name {ole.get('package', {}).get('label')} vs {r.filename}")
            child = rep.children[o["child"]] if "child" in o else None
            if child is None or child.source["sha256"] != hashlib.sha256(r.olepkgdata).hexdigest():
                bad.append(f"{where}: package payload differs")
    return bad


def norm_html_text(h):
    h = re.sub(r"<[^>]*>", " ", h)
    import html as H
    return " ".join(H.unescape(h).split())


def check_html(data, rep, where):
    if "html_encapsulated" not in rep.data:
        return []
    from RTFDE.deencapsulate import DeEncapsulator
    d = DeEncapsulator(data)
    d.deencapsulate()
    ref = d.html.decode("utf-8", "replace") if isinstance(d.html, bytes) else d.html
    a, b = norm_html_text(rep.data["html_encapsulated"]["html"]), norm_html_text(ref)
    return [] if a == b else [f"{where}: de-encapsulated HTML text differs:\n  ours {a[:300]}\n  ref  {b[:300]}"]


def generate(n, seed=7):
    rng = random.Random(seed)
    alphabet = "abcdefghijklmnopqrstuvwxyz q0ABC" + "привет" + "日本語éü—"  # striprtf: BMP only, no per-font charsets
    out = []
    for _ in range(n):
        paras = []
        for _ in range(rng.randint(1, 8)):
            s = []
            for ch in "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 60))):
                o = ord(ch)
                if ch in "éü" and rng.random() < 0.5:
                    s.append("\\'%02x" % ch.encode("cp1252")[0])
                elif o > 0xFFFF:
                    hi, lo = 0xD800 + ((o - 0x10000) >> 10), 0xDC00 + ((o - 0x10000) & 0x3FF)
                    s.append("\\u%d?\\u%d?" % (hi - 65536, lo - 65536))
                elif o > 127:
                    s.append("\\u%d?" % (o if o < 32768 else o - 65536))
                else:
                    s.append(ch if rng.random() < 0.9 else "{\\b %s}" % ch)
            paras.append("".join(s))
        body = "\\par\n".join(paras)
        out.append(("{\\rtf1\\ansi\\ansicpg1252\\deff0{\\fonttbl{\\f0 Arial;}{\\f1\\fcharset204 Arial Cyr;}}\n" + body + "\\par\n}").encode("latin-1"))
    return out


def main(args):
    from striprtf.striprtf import rtf_to_text
    bad, n = [], 0
    if args[:1] == ["--generate"]:
        for i, data in enumerate(generate(int(args[1]) if len(args) > 1 else 100)):
            rep = convert_bytes(data, f"gen{i}.rtf")
            mine = "\n".join(b["text"] for b in rep.data["blocks"] if b["type"] == "paragraph")
            ref = "\n".join(l.strip() for l in rtf_to_text(data.decode("latin-1")).split("\n") if l.strip())
            if mine != ref:
                bad.append(f"gen{i}: text differs\n  ours {mine[:200]!r}\n  ref  {ref[:200]!r}")
            n += 1
        args = args[2:]
    paths = []
    for a in args or ([] if n else [os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "rtf")]):
        paths += [os.path.join(a, f) for f in sorted(os.listdir(a)) if f.endswith(".rtf")] if os.path.isdir(a) else [a]
    for p in paths:
        data = open(p, "rb").read()
        rep = convert_bytes(data, p)
        bad += check_text(data, rep, p) if "html_encapsulated" not in rep.data else []
        bad += check_objects(data, rep, p)
        bad += check_html(data, rep, p)
        n += 1
    for x in bad[:30]:
        print("MISMATCH", x)
    print(f"{n} documents, {len(bad)} mismatches")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
