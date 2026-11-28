"""7-Zip samples for tests/test_sevenzip.py, built with the 7z command-line tool (7-Zip 25.01 used) from a small
synthetic tree (text, JSON, CSV, an empty file, an empty directory, a nested directory and a pseudo-x86 blob with
E8 / E9 / 0F 8x branches so BCJ / BCJ2 have real work), all with fixed mtimes.

    python3 tools/gen_7z_samples.py [OUTDIR]     (default tests/samples/sevenzip)

Writes one archive per variant (see VARIANTS) plus expected.json: per archive, the sorted (path, size, sha256)
list as listed by `7z x` into a temp dir, so tests can compare without the 7z binary.
Encrypted samples use the password 'q0s-Secret' (salt / IV are random, so those archives differ per run).
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "tests", "samples", "sevenzip")
PASSWORD = "q0s-Secret"
MTIME = 1764320400  # 2025-11-28 09:00:00 UTC

VARIANTS = {
    "lzma2_solid.7z": ["-m0=LZMA2:d1m", "-ms=on"],
    "lzma.7z": ["-m0=LZMA:d1m"],
    "copy_plain_header.7z": ["-mx0", "-mhc=off"],
    "deflate_nonsolid.7z": ["-m0=Deflate", "-ms=off"],
    "bzip2.7z": ["-m0=BZip2"],
    "ppmd.7z": ["-m0=PPMd"],
    "bcj_lzma2.7z": ["-mf=BCJ", "-m0=LZMA2:d1m"],
    "bcj2.7z": ["-m0=BCJ2", "-m1=LZMA:d1m", "-m2=LZMA:d64k", "-m3=LZMA:d64k", "-mb0:1", "-mb0s1:2", "-mb0s2:3"],
    "arm64.7z": ["-mf=ARM64", "-m0=LZMA2:d1m"],
    "arm.7z": ["-mf=ARM", "-m0=LZMA2:d1m"],
    "delta4.7z": ["-mf=Delta:4", "-m0=LZMA2:d1m"],
    "times_attrs.7z": ["-m0=LZMA2:d1m", "-mtc=on", "-mta=on"],
    "aes_data.7z": ["-m0=LZMA2:d1m", f"-p{PASSWORD}"],
    "aes_header.7z": ["-m0=LZMA2:d1m", f"-p{PASSWORD}", "-mhe=on"],
}


def pseudo_x86(n: int, seed: int) -> bytes:
    rnd = random.Random(seed)
    out = bytearray()
    while len(out) < n:
        r = rnd.random()
        if r < 0.15:
            out += b"\xe8" + rnd.randrange(-4000, 4000).to_bytes(4, "little", signed=True)
        elif r < 0.2:
            out += b"\xe9" + rnd.randrange(-4000, 4000).to_bytes(4, "little", signed=True)
        elif r < 0.25:
            out += bytes((0x0F, 0x80 | rnd.randrange(16))) + rnd.randrange(-900, 900).to_bytes(4, "little", signed=True)
        elif r < 0.3:  # ARM64 BL / ADRP-like words
            out += (0x94000000 | rnd.randrange(1 << 20)).to_bytes(4, "little")
            out += (0x90000000 | rnd.randrange(32) | (rnd.randrange(4) << 29) | (rnd.randrange(1 << 14) << 5)).to_bytes(4, "little")
        else:
            out += bytes(rnd.choice((0x48, 0x89, 0x8b, 0x55, 0xc3, 0x90, 0x00, 0x83, 0xec, 0x5d, 0x0f))
                         for _ in range(rnd.randrange(1, 9)))
    return bytes(out[:n])


def make_tree(root: str):
    files = {
        "readme.txt": ("anything2text 7z sample\n" + "The quick brown fox jumps over the lazy dog.\n" * 40).encode(),
        "data/config.json": json.dumps({"name": "q0s", "formats": ["7z", "zip"], "n": list(range(30))}, indent=2).encode(),
        "data/table.csv": "".join(f"{i},{i * i},row{i}\n" for i in range(200)).encode(),
        "data/deep/nested/note.md": "# Nested\n\n- one\n- two\n".encode(),
        "empty.txt": b"",
        "bin/code.bin": pseudo_x86(48000, 7),
        "bin/wave.raw": bytes((i * 7 + (i >> 2)) & 0xFF for i in range(20000)),
    }
    for rel, body in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(body)
    os.makedirs(os.path.join(root, "emptydir"), exist_ok=True)
    for dp, dns, fns in os.walk(root, topdown=False):
        for n in fns + dns:
            os.utime(os.path.join(dp, n), (MTIME, MTIME))


def listing(tree: str) -> list:
    out = []
    for dp, dns, fns in os.walk(tree):
        for n in fns:
            p = os.path.join(dp, n)
            body = open(p, "rb").read()
            out.append([os.path.relpath(p, tree).replace(os.sep, "/"), len(body), hashlib.sha256(body).hexdigest()])
    return sorted(out)


def main():
    out = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else OUT)
    os.makedirs(out, exist_ok=True)
    expected = {}
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "src")
        make_tree(src)
        for name, args in VARIANTS.items():
            dst = os.path.join(out, name)
            if os.path.exists(dst):
                os.remove(dst)
            subprocess.run(["7z", "a", "-bd", "-y", *args, dst, "."], cwd=src, check=True, stdout=subprocess.DEVNULL)
            ex = os.path.join(tmp, "x_" + name)
            pw = [f"-p{PASSWORD}"] if "-p" + PASSWORD in args else []
            subprocess.run(["7z", "x", "-bd", "-y", *pw, f"-o{ex}", dst], check=True, stdout=subprocess.DEVNULL)
            expected[name] = listing(ex)
            shutil.rmtree(ex)
            print(name, os.path.getsize(dst))
    with open(os.path.join(out, "expected.json"), "w") as f:
        json.dump(expected, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
