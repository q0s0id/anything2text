"""Split ZIP samples for tests/test_zip_split.py: split.z01 / split.z02 / split.zip (Info-ZIP zip -s 64k; three
incompressible files so that entries start in the first, second and last parts and cross part boundaries, plus text
files) and raw.zip.001 - .003 (7-Zip -v20k: one archive cut into pieces). expected.json = sha256 of the originals.

    python3 tools/gen_zipsplit_samples.py [OUTDIR]    (default tests/samples/zipsplit; needs Info-ZIP zip and 7z)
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
OUT = os.path.join(HERE, "..", "tests", "samples", "zipsplit")


def files():
    rnd = random.Random(2026)
    words = [b"split", b"zip", b"part", b"volume", b"anything2text", b"entry", b"offset", b"disk"]
    return {"r1.bin": bytes(rnd.randrange(256) for _ in range(50000)),
            "r2.bin": bytes(rnd.randrange(256) for _ in range(60000)),
            "r3.bin": bytes(rnd.randrange(256) for _ in range(30000)),
            "words.txt": b" ".join(rnd.choice(words) for _ in range(20000)),
            "tail.txt": b"the last entry, in the last part\n"}


def main():
    out = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else OUT)
    os.makedirs(out, exist_ok=True)
    fs = files()
    with tempfile.TemporaryDirectory() as tmp:
        for n, b in fs.items():
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(b)
            os.utime(os.path.join(tmp, n), (1764320400, 1764320400))
        subprocess.run(["zip", "-q", "-X", "-s", "64k", "split.zip", "words.txt", "r1.bin", "r2.bin", "r3.bin", "tail.txt"], cwd=tmp, check=True)
        subprocess.run(["7z", "a", "-tzip", "-v20k", "raw.zip", "words.txt", "r3.bin", "tail.txt"], cwd=tmp, check=True,
                       stdout=subprocess.DEVNULL)
        for n in sorted(os.listdir(tmp)):
            if n.startswith(("split.", "raw.zip.")):
                shutil.copy(os.path.join(tmp, n), os.path.join(out, n))
                print(n, os.path.getsize(os.path.join(out, n)))
    with open(os.path.join(out, "expected.json"), "w") as f:
        json.dump({n: hashlib.sha256(b).hexdigest() for n, b in fs.items()}, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
