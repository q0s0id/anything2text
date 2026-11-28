"""PPMd variant I (ZIP method 98) samples for tests/test_ppmd8.py, built with 7-Zip 25.01 (``-tzip -mm=PPMd``) from
synthetic files: word soup text, a mostly-periodic binary block, a short repetitive file and a 120 KB text with many
distinct words. The two ``o16_*`` archives use the smallest model memory ZIP can express (1 MB) at order 16, so
the model runs out of memory several times: ``a=0`` restarts it, ``a=1`` cuts the context tree off (CutOff +
text-area expansion + block gluing).

    python3 tools/gen_ppmd8_samples.py [OUTDIR]    (default tests/samples/ppmd8)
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
OUT = os.path.join(HERE, "..", "tests", "samples", "ppmd8")
SMALL = ["words.txt", "mixed.bin", "small.txt", "empty.txt"]
CONFIGS = {
    "default.zip": (["-mm=PPMd"], SMALL),
    "o2_1m.zip": (["-mm=PPMd:o=2:mem=1m"], SMALL),
    "o16_restart.zip": (["-mm=PPMd:o=16:mem=1m:a=0"], ["many_words.txt"]),
    "o16_cutoff.zip": (["-mm=PPMd:o=16:mem=1m:a=1"], ["many_words.txt"]),
}


def files():
    rnd = random.Random(7)
    words = ["archive", "model", "context", "escape", "symbol", "order", "q0s", "anything2text", "range", "coder",
             "frequency", "the", "of", "and", "a", "PPMd", "variant", "I", "\n", "2026", "-", "text"]
    text = " ".join(rnd.choice(words) + rnd.choice(["", "s", "ed", "1", ","]) for _ in range(7000)).encode()
    binary = bytes(rnd.getrandbits(8) if rnd.random() < 0.3 else (i * 7) & 0xFF for i in range(30000))
    r = random.Random(3)
    syl = ["ka", "to", "ri", "men", "zu", "pla", "qo", "ex", "in", "or", "ul", "sta", "vi", "ne", "ro", "da"]
    vocab = ["".join(r.choice(syl) for _ in range(r.randint(1, 4))) for _ in range(5000)]
    many = " ".join(r.choice(vocab) for _ in range(60000)).encode()[:120000]
    return {"words.txt": text, "mixed.bin": binary, "small.txt": b"hello hello hello world\n" * 50, "empty.txt": b"",
            "many_words.txt": many}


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
        for name, (args, names) in CONFIGS.items():
            dst = os.path.join(out, name)
            if os.path.exists(dst):
                os.remove(dst)
            subprocess.run(["7z", "a", "-bd", "-tzip", *args, dst, *names], cwd=tmp, check=True,
                           stdout=subprocess.DEVNULL)
            print(name, os.path.getsize(dst))
    with open(os.path.join(out, "expected.json"), "w") as f:
        json.dump(exp, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
