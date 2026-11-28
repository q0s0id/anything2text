"""12-bit DCT JPEG samples in tests/samples/jpeg12 from a libjpeg-turbo 3.x build (cjpeg -precision 12): extended
sequential 4:2:0, progressive 4:2:2 with restarts, arithmetic grayscale, optimized 4:4:4, progressive 1x2 plus a cut
copy of it (block smoothing on 12-bit samples); expected.json holds the SHA-256 of djpeg -pnm's 16-bit sample data
(SIMD off), which tests/test_jpeg12.py compares a2t's full-precision samples against.
Usage: python tools/gen_jpeg12_samples.py [libjpeg-turbo-3 bin dir]"""
import hashlib
import json
import os
import subprocess
import sys

BIN = sys.argv[1] if len(sys.argv) > 1 else "/workspace/a2t-scratch/ljt32/bin"
OUT = os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "jpeg12")
ENV = dict(os.environ, JSIMD_FORCENONE="1")
os.makedirs(OUT, exist_ok=True)


def pnm(w, h, nc, seed):
    vals = []
    for y in range(h):
        for x in range(w):
            base = [x * 4095 // max(1, w - 1), y * 4095 // max(1, h - 1), ((x // 5 ^ y // 5) & 1) * 3000]
            vals.extend((base[c] + (x * 97 + y * 61 + c * 13 + seed * 7) % 400) % 4096 for c in range(nc))
    return f"P{5 if nc == 1 else 6}\n{w} {h}\n4095\n".encode() + b"".join(v.to_bytes(2, "big") for v in vals)


def body(b):
    p = fields = 0
    while fields < 4:
        while b[p:p + 1].isspace():
            p += 1
        while not b[p:p + 1].isspace():
            p += 1
        fields += 1
    return b[p + 1:]


SAMPLES = [  # name, w, h, components, cjpeg options
    ("rgb_420.jpg", 45, 29, 3, ["-quality", "85", "-sample", "2x2"]),
    ("rgb_422_progressive_restart.jpg", 37, 23, 3, ["-quality", "75", "-sample", "2x1", "-progressive", "-restart", "3B"]),
    ("gray_arithmetic.jpg", 33, 21, 1, ["-quality", "90", "-arithmetic"]),
    ("rgb_444_optimized.jpg", 30, 20, 3, ["-quality", "95", "-sample", "1x1", "-optimize"]),
    ("rgb_12_progressive.jpg", 41, 34, 3, ["-quality", "100", "-sample", "1x2", "-progressive"]),
]
expected = {}
for i, (name, w, h, nc, opts) in enumerate(SAMPLES):
    data = subprocess.run([f"{BIN}/cjpeg", "-precision", "12", *opts], input=pnm(w, h, nc, i), capture_output=True,
                          check=True).stdout
    open(os.path.join(OUT, name), "wb").write(data)
    ref = subprocess.run([f"{BIN}/djpeg", "-pnm"], input=data, capture_output=True, check=True, env=ENV).stdout
    expected[name] = hashlib.sha256(body(ref)).hexdigest()
    if name == "rgb_12_progressive.jpg":
        cut = data[:len(data) * 7 // 10]
        open(os.path.join(OUT, "cut_" + name), "wb").write(cut)
        r = subprocess.run([f"{BIN}/djpeg", "-pnm"], input=cut, capture_output=True, env=ENV)
        expected["cut_" + name] = hashlib.sha256(body(r.stdout)).hexdigest()
json.dump(expected, open(os.path.join(OUT, "expected.json"), "w"), indent=1, sort_keys=True)
print(sorted(expected))
