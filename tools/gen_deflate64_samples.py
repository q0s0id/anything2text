"""Deflate64 samples for tests/test_inflate64.py, built with 7-Zip 25.01 (ZIP method 9 and 7z method Deflate64) from
synthetic files: a 40 KiB random block repeated (distances > 32 KiB, the Deflate64-only distance codes 30 / 31), a
long run and ordinary text. 7-Zip's encoder does not emit length code 285 here; tests/test_inflate64.py covers it with
a hand-built stream.

    python3 tools/gen_deflate64_samples.py [OUTDIR]    (default tests/samples/deflate64)
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "tests", "samples", "deflate64")


def main():
    out = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else OUT)
    os.makedirs(out, exist_ok=True)
    rnd = random.Random(64)
    block = bytes(rnd.randrange(256) for _ in range(40960))
    files = {
        "far.bin": block + b"--sep--" + block,
        "run.bin": b"A" * 70000 + b"B" + b"A" * 3000,
        "text.txt": "".join(rnd.choice(["deflate64 ", "q0s ", "window ", "sixty-four\n"]) for _ in range(6000)).encode(),
    }
    exp = {}
    with tempfile.TemporaryDirectory() as tmp:
        for n, b in files.items():
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(b)
            os.utime(os.path.join(tmp, n), (1764320400, 1764320400))
            exp[n] = hashlib.sha256(b).hexdigest()
        for name, args in (("d64.zip", ["-tzip", "-mm=Deflate64", "-mx9"]), ("d64.7z", ["-m0=Deflate64", "-mx9"])):
            dst = os.path.join(out, name)
            if os.path.exists(dst):
                os.remove(dst)
            subprocess.run(["7z", "a", "-bd", *args, dst, *files], cwd=tmp, check=True, stdout=subprocess.DEVNULL)
            print(name, os.path.getsize(dst))
    with open(os.path.join(out, "expected.json"), "w") as f:
        json.dump(exp, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
