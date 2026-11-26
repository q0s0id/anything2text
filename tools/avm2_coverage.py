"""AVM2 (+ AVM1 DoAction) decompile coverage over SWF dirs: bodies / complete, unhandled reasons, construct counts.
usage: python tools/avm2_coverage.py [--show REASON] DIR..."""
import collections, os, re, sys, zlib
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from a2t.formats.swf_avm import Abc
from a2t.formats.swf_avm2_decompile import decompile_method
from a2t.formats.swf import _dis


def abcs(data, avm1=None):
    if data[:3] == b"CWS":
        data = data[:8] + zlib.decompressobj().decompress(data[8:], 64 << 20)
    elif data[:3] != b"FWS":
        return
    nb = data[8] >> 3; p = 8 + (5 + 4 * nb + 7) // 8 + 4
    while p + 2 <= len(data):
        h = int.from_bytes(data[p:p + 2], "little"); p += 2
        code, ln = h >> 6, h & 63
        if ln == 63:
            ln = int.from_bytes(data[p:p + 4], "little"); p += 4
        body = data[p:p + ln]; p += ln
        if code in (12, 59) and avm1 is not None:
            avm1.append(body[2:] if code == 59 else body)
        if code == 82:
            q = 4; q = body.index(b"\0", q) + 1; yield body[q:]
        elif code == 72:
            yield body
        if code == 0:
            break


def main(argv):
    show = None
    if argv[:1] == ["--show"]:
        show, argv = argv[1], argv[2:]
    tot = ok = t1 = ok1 = 0; kw1 = collections.Counter(); why = collections.Counter(); kw = collections.Counter()
    for d in argv:
        for root, _, fs in os.walk(d):
            for f in sorted(fs):
                if not f.lower().endswith(".swf"):
                    continue
                path = os.path.join(root, f)
                try:
                    a1 = []
                    blobs = list(abcs(open(path, "rb").read(), a1))
                except Exception:
                    continue
                for b in a1:
                    try:
                        dis = _dis(b, 0, "utf-8")
                    except Exception:
                        continue
                    t1 += 1; ok1 += not dis["pseudocode_unhandled"]
                    for k in ("else if (", "switch ("):
                        kw1[k] += dis["pseudocode"].count(k)
                for b in blobs:
                    try:
                        a = Abc(b)
                    except Exception:
                        continue
                    for body in a.bodies:
                        r = decompile_method(a, body["method"], body)
                        tot += 1; ok += not r["unhandled"]
                        for u in r["unhandled"]:
                            u2 = re.sub(r"\d+", "N", u); why[u2] += 1
                            if show and show in u2:
                                print("==", path, body["method"]); print(r["pseudocode"])
                        for k in ("switch (", "for (", "for each (", "else if (", "with ("):
                            kw[k] += r["pseudocode"].count(k)
    print(f"bodies {tot} complete {ok}")
    for k, n in why.most_common(30):
        print(f"  {n:5d} {k}")
    print("constructs:", dict(kw))
    print(f"AVM1 DoAction/DoInitAction scripts {t1} complete {ok1}; constructs: {dict(kw1)}")


if __name__ == "__main__":
    main(sys.argv[1:])
