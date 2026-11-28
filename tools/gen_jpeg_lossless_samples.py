"""Lossless JPEG (SOF3) samples in tests/samples/jpeg_lossless from a libjpeg-turbo 3.x build (cjpeg -lossless):
2 – 16-bit precision, predictors 1 – 7, point transforms, restart intervals, subsampled RGB, a cut file; plus
expected.json with the SHA-256 of djpeg -pnm's sample data (8-bit or big-endian 16-bit, as the PNM body), which
tests/test_jpeg_lossless.py compares a2t's full-precision samples against.
Usage: python tools/gen_jpeg_lossless_samples.py [libjpeg-turbo-3 bin dir]"""
import hashlib
import json
import os
import subprocess
import sys

BIN = sys.argv[1] if len(sys.argv) > 1 else "/workspace/a2t-scratch/ljt32/bin"
OUT = os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "jpeg_lossless")
os.makedirs(OUT, exist_ok=True)


def pnm(w, h, nc, prec, seed):
    maxv = (1 << prec) - 1
    vals = []
    for y in range(h):
        for x in range(w):
            base = [x * maxv // max(1, w - 1), y * maxv // max(1, h - 1), ((x // 4 ^ y // 4) & 1) * maxv]
            for c in range(nc):
                vals.append((base[c] + (x * 7 + y * 13 + c * 5 + seed) % (maxv // 16 + 1)) % (maxv + 1))
    head = f"P{5 if nc == 1 else 6}\n{w} {h}\n{maxv}\n".encode()
    return head + (bytes(vals) if maxv < 256 else b"".join(v.to_bytes(2, "big") for v in vals))


def body(pnm_bytes):
    p, fields = 0, 0
    while fields < 4:
        while pnm_bytes[p:p + 1].isspace():
            p += 1
        while not pnm_bytes[p:p + 1].isspace():
            p += 1
        fields += 1
    return pnm_bytes[p + 1:]


SAMPLES = [  # name, w, h, components, precision, cjpeg options
    ("gray_8bit_psv1.jpg", 33, 21, 1, 8, ["-lossless", "1"]),
    ("gray_12bit_psv6_restart.jpg", 29, 17, 1, 12, ["-lossless", "6", "-restart", "2"]),
    ("gray_16bit_psv7.jpg", 31, 19, 1, 16, ["-lossless", "7"]),
    ("gray_4bit_psv4_pt1.jpg", 23, 15, 1, 4, ["-lossless", "4,1"]),
    ("rgb_8bit_psv5.jpg", 27, 18, 3, 8, ["-lossless", "5", "-rgb"]),
    ("rgb_10bit_psv2_pt2.jpg", 21, 13, 3, 10, ["-lossless", "2,2", "-rgb"]),
    ("rgb_16bit_psv3_restart.jpg", 19, 11, 3, 16, ["-lossless", "3", "-rgb", "-restart", "1"]),
    ("rgb_8bit_sample2x2.jpg", 25, 15, 3, 8, ["-lossless", "1", "-sample", "2x2"]),
]
expected = {}
for i, (name, w, h, nc, prec, opts) in enumerate(SAMPLES):
    data = subprocess.run([f"{BIN}/cjpeg", *opts, "-precision", str(prec)], input=pnm(w, h, nc, prec, i),
                          capture_output=True, check=True).stdout
    open(os.path.join(OUT, name), "wb").write(data)
    ref = subprocess.run([f"{BIN}/djpeg", "-pnm"], input=data, capture_output=True, check=True).stdout
    expected[name] = hashlib.sha256(body(ref)).hexdigest()
    if name == "gray_12bit_psv6_restart.jpg":  # a cut download: the rest is mid-grey, as libjpeg decodes it
        cut = data[:len(data) * 3 // 5]
        open(os.path.join(OUT, "cut_" + name), "wb").write(cut)
        r = subprocess.run([f"{BIN}/djpeg", "-pnm"], input=cut, capture_output=True)
        expected["cut_" + name] = hashlib.sha256(body(r.stdout)).hexdigest()
json.dump(expected, open(os.path.join(OUT, "expected.json"), "w"), indent=1, sort_keys=True)
print(sorted(expected))
