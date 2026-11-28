"""Password-protected ZIP samples for tests/test_zip_encrypted.py, built with the 7z command-line tool (7-Zip 25.01):
ZipCrypto and WinZip AES-128 / AES-256 entries with stored / Deflate / BZip2 / LZMA data, plus a ZipCrypto archive
from a streamed (data-descriptor) writer. Password: 'q0s-Secret'.

    python3 tools/gen_zip_encrypted_samples.py [OUTDIR]     (default tests/samples/zip_encrypted)

expected.json: per archive, the sorted (path, size, sha256) list `7z x` produced.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "tests", "samples", "zip_encrypted")
PASSWORD = "q0s-Secret"
MTIME = 1764320400

VARIANTS = {
    "zipcrypto_deflate.zip": ["-mem=ZipCrypto", "-mm=Deflate"],
    "zipcrypto_store.zip": ["-mem=ZipCrypto", "-mx0"],
    "aes256_deflate.zip": ["-mem=AES256", "-mm=Deflate"],
    "aes128_bzip2.zip": ["-mem=AES128", "-mm=BZip2"],
    "aes256_lzma.zip": ["-mem=AES256", "-mm=LZMA"],
}


def make_tree(root):
    files = {
        "readme.txt": ("encrypted zip sample\n" + "Pack my box with five dozen liquor jugs.\n" * 30).encode(),
        "data/values.csv": "".join(f"{i};{i * 3}\n" for i in range(150)).encode(),
        "data/info.json": json.dumps({"tool": "anything2text", "encrypted": True}).encode(),
        "tiny.txt": b"hi",
        "empty.txt": b"",
    }
    for rel, body in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(body)
    for dp, dns, fns in os.walk(root, topdown=False):
        for n in fns + dns:
            os.utime(os.path.join(dp, n), (MTIME, MTIME))


def listing(tree):
    out = []
    for dp, _, fns in os.walk(tree):
        for n in fns:
            p = os.path.join(dp, n)
            b = open(p, "rb").read()
            out.append([os.path.relpath(p, tree).replace(os.sep, "/"), len(b), hashlib.sha256(b).hexdigest()])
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
            subprocess.run(["7z", "a", "-tzip", "-bd", "-y", f"-p{PASSWORD}", *args, dst, "."], cwd=src, check=True,
                           stdout=subprocess.DEVNULL)
            ex = os.path.join(tmp, "x_" + name)
            subprocess.run(["7z", "x", "-bd", "-y", f"-p{PASSWORD}", f"-o{ex}", dst], check=True, stdout=subprocess.DEVNULL)
            expected[name] = listing(ex)
            shutil.rmtree(ex)
            print(name, os.path.getsize(dst))
    with open(os.path.join(out, "expected.json"), "w") as f:
        json.dump(expected, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
