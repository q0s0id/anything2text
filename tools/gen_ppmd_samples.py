"""PPMd (variant H) samples for tests/test_ppmd7.py, built with 7-Zip 25.01 (7z method PPMd) from synthetic files:
word soup text, a mostly-periodic binary block and a short repetitive file. ``o32_64k.7z`` uses the smallest model
memory (64 KiB) at order 32, so the model restarts many times and the sub-allocator glues free blocks.

    python3 tools/gen_ppmd_samples.py [OUTDIR]    (default tests/samples/ppmd)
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
OUT = os.path.join(HERE, "..", "tests", "samples", "ppmd")
CONFIGS = {
    "o6_16m.7z": ["-m0=PPMd:o=6:mem=16m"],
    "o2_1m.7z": ["-m0=PPMd:o=2:mem=1m"],
    "o32_64k.7z": ["-m0=PPMd:o=32:mem=64k"],
    "o16_nonsolid.7z": ["-m0=PPMd:o=16:mem=4m", "-ms=off"],
}


def files():
    rnd = random.Random(7)
    words = ["archive", "model", "context", "escape", "symbol", "order", "q0s", "anything2text", "range", "coder",
             "frequency", "the", "of", "and", "a", "PPMd", "variant", "H", "\n", "2026", "-", "text"]
    text = " ".join(rnd.choice(words) + rnd.choice(["", "s", "ed", "1", ","]) for _ in range(7000)).encode()
    binary = bytes(rnd.getrandbits(8) if rnd.random() < 0.3 else (i * 7) & 0xFF for i in range(30000))
    return {"words.txt": text, "mixed.bin": binary, "small.txt": b"hello hello hello world\n" * 50}


def main():
    out = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else OUT)
    os.makedirs(out, exist_ok=True)
    fs = files()
    exp = {n: hashlib.sha256(b).hexdigest() for n, b in fs.items()}
    with tempfile.TemporaryDirectory() as tmp:
        for n, b in fs.items():
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(b)
            os.utime(os.path.join(tmp, n), (1764320400, 1764320400))
        for name, args in CONFIGS.items():
            dst = os.path.join(out, name)
            if os.path.exists(dst):
                os.remove(dst)
            subprocess.run(["7z", "a", "-bd", *args, dst, *fs], cwd=tmp, check=True, stdout=subprocess.DEVNULL)
            print(name, os.path.getsize(dst))
    with open(os.path.join(out, "expected.json"), "w") as f:
        json.dump(exp, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
