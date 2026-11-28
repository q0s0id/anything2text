"""Cross-check the 7z converter against the 7z binary: for each archive, `7z x` into a temp dir and compare the
(path, sha256) multiset of extracted files with a2t's file children (sha256 of each child's source bytes).

    python3 tools/crosscheck_7z.py ARCHIVE.7z [...] [--password PW]
    python3 tools/crosscheck_7z.py --build DIR [...]   build archives of DIR with several 7z settings into a temp
                                                       dir (mx1/5/9, solid/non-solid, BCJ2, PPMd, ...) and check them
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

BUILD = {
    "mx1": ["-mx1"], "mx5": ["-mx5"], "mx9": ["-mx9"], "mx9_nonsolid": ["-mx9", "-ms=off"],
    "bcj2": ["-mx9", "-m0=BCJ2", "-m1=LZMA:d24", "-m2=LZMA:d20", "-m3=LZMA:d20", "-mb0:1", "-mb0s1:2", "-mb0s2:3"],
    "deflate": ["-m0=Deflate"], "bzip2_mt": ["-m0=BZip2", "-mmt=4"], "lzma2_mt": ["-mx7", "-mmt=4", "-ms=4m"],
    "aes_he": ["-mx5", "-pXcheck", "-mhe=on"], "ppmd": ["-m0=PPMd:o=8:mem=8m"],
}


def ours(path, pw):
    from a2t.core import Options
    from a2t.registry import convert_bytes
    data = open(path, "rb").read()
    rep = convert_bytes(data, os.path.basename(path), Options(passwords=tuple(pw)))
    got = []
    for e in rep.data.get("files", []):
        if e["type"] == "file" and e.get("child") is not None:
            got.append((e["name"].replace("\\", "/"), rep.children[e["child"]].source["sha256"]))
    return sorted(got), rep


def theirs(path, pw):
    with tempfile.TemporaryDirectory() as tmp:
        args = ["7z", "x", "-bd", "-y", f"-o{tmp}", path] + [f"-p{p}" for p in pw[:1]]
        subprocess.run(args, check=True, stdout=subprocess.DEVNULL)
        out = []
        for dp, _, fns in os.walk(tmp):
            for n in fns:
                p = os.path.join(dp, n)
                if os.path.islink(p):
                    continue
                out.append((os.path.relpath(p, tmp).replace(os.sep, "/"), hashlib.sha256(open(p, "rb").read()).hexdigest()))
        return sorted(out)


def check(path, pw):
    t = time.time()
    a, rep = ours(path, pw)
    dt = time.time() - t
    b = theirs(path, pw)
    ok = a == b
    print(f"{'OK  ' if ok else 'DIFF'} {os.path.basename(path)}: {len(a)} files (7z: {len(b)}), "
          f"{rep.summary.get('methods')}, {dt:.1f}s, warnings={len(rep.warnings)} errors={len(rep.errors)}")
    if not ok:
        sa, sb = set(a), set(b)
        for x in sorted(sa - sb)[:10]:
            print("   only a2t:", x)
        for x in sorted(sb - sa)[:10]:
            print("   only 7z: ", x)
    return ok


def main(argv):
    pw = []
    if "--password" in argv:
        i = argv.index("--password")
        pw = [argv[i + 1]]
        del argv[i:i + 2]
    good = True
    if argv and argv[0] == "--build":
        with tempfile.TemporaryDirectory() as tmp:
            for src in argv[1:]:
                for name, args in BUILD.items():
                    dst = os.path.join(tmp, f"{os.path.basename(os.path.normpath(src))}_{name}.7z")
                    subprocess.run(["7z", "a", "-bd", "-y", *args, dst, "."], cwd=src, check=True, stdout=subprocess.DEVNULL)
                    good &= check(dst, ["Xcheck"] if "-pXcheck" in args else [])
    else:
        for p in argv:
            good &= check(p, pw)
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
