"""RAR 4 (RAR 2.9 format) samples for tests/test_rar.py, built with RARLAB's RAR 6.x (the last version that can
write the RAR 4 format: `-ma4`; RAR 7 dropped it) from synthetic files: 16-bit stereo audio (WAV), a 24-bit BMP,
x86-like code with E8 / E9 calls, word-soup text, repeating binary. Covers the RAR VM standard filters RAR's encoder
picks (Audio, RGB, Delta, E8 / E8E9), PPMd text compression (-mct+), solid archives and -hp header encryption.
expected.json = sha256 of the original files. rar is not shipped with a2t: download rarlinux-x64-624.tar.gz from
rarlab.com (trial) and pass the rar binary.

    python3 tools/gen_rar4_samples.py /path/to/rar [OUTDIR]    (default tests/samples/rar4)
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "tests", "samples", "rar4")
PASSWORD = "pw4test"
ARCHIVES = {
    "normal.rar": (["-m3"], ["audio.wav", "image.bmp", "prog.exe", "text.txt", "data.bin", "small.txt"]),
    "solid.rar": (["-m5", "-s"], ["audio.wav", "image.bmp", "prog.exe", "text.txt", "data.bin", "small.txt"]),
    "ppm_text.rar": (["-m5", "-mct+"], ["text.txt", "small.txt"]),
    "rgb.rar": (["-m5", "-mcc+"], ["image.bmp"]),
    "x86.rar": (["-m5", "-mce+"], ["prog.exe"]),
    "fastest.rar": (["-m1"], ["text.txt", "data.bin"]),
    "headers_encrypted.rar": (["-m5", "-s", f"-hp{PASSWORD}"], ["text.txt", "small.txt", "image.bmp"]),
}


def files():
    rnd = random.Random(4)
    pcm = bytearray()
    for i in range(8000):
        left = int(12000 * math.sin(i * 2 * math.pi * 440 / 44100) + rnd.randint(-200, 200))
        right = int(9000 * math.sin(i * 2 * math.pi * 660 / 44100) + rnd.randint(-200, 200))
        pcm += struct.pack("<hh", left, right)
    wav = (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 2, 44100, 176400, 4, 16)
           + b"data" + struct.pack("<I", len(pcm)) + pcm)
    w, h = 96, 64
    row = (w * 3 + 3) & ~3
    pix = bytearray()
    for y in range(h):
        r = bytearray()
        for x in range(w):
            r += bytes(((x * 255 // w + rnd.randint(0, 6)) & 255, (y * 255 // h) & 255, ((x + y) * 2 + rnd.randint(0, 3)) & 255))
        pix += r + bytes(row - len(r))
    bmp = (b"BM" + struct.pack("<IHHI", 54 + len(pix), 0, 0, 54)
           + struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(pix), 2835, 2835, 0, 0) + pix)
    code = bytearray()
    while len(code) < 30000:
        k = rnd.random()
        if k < 0.08:
            code += b"\xe8" + struct.pack("<i", rnd.randint(-50000, 50000))
        elif k < 0.11:
            code += b"\xe9" + struct.pack("<i", rnd.randint(-5000, 5000))
        else:
            code += bytes([rnd.choice([0x55, 0x89, 0xE5, 0x83, 0xEC, 0x8B, 0x45, 0x08, 0xC3, 0x90, 0x31, 0xC0, 0x50, 0x53])])
    exe = b"MZ" + bytes(126) + b"PE\0\0" + bytes(200) + code
    words = "the quick brown fox jumps over a lazy dog archive context model q0s anything2text rar".split()
    text = " ".join(rnd.choice(words) for _ in range(8000)).encode()
    blk = bytes(rnd.getrandbits(8) for _ in range(4000))
    data = blk * 3 + bytes(rnd.getrandbits(8) for _ in range(2000))
    return {"audio.wav": wav, "image.bmp": bmp, "prog.exe": exe, "text.txt": text, "data.bin": data,
            "small.txt": b"hello rar\n"}


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    rar = os.path.abspath(sys.argv[1])
    out = os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else OUT)
    os.makedirs(out, exist_ok=True)
    fs = files()
    with tempfile.TemporaryDirectory() as tmp:
        for n, b in fs.items():
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(b)
            os.utime(os.path.join(tmp, n), (1764320400, 1764320400))
        for name, (args, members) in ARCHIVES.items():
            dst = os.path.join(out, name)
            if os.path.exists(dst):
                os.remove(dst)
            subprocess.run([rar, "a", "-ma4", "-idq", "-tsm-", "-tsc-", "-tsa-", *args, dst, *members], cwd=tmp, check=True)
            print(name, os.path.getsize(dst))
    with open(os.path.join(out, "expected.json"), "w") as f:
        json.dump({n: hashlib.sha256(b).hexdigest() for n, b in fs.items()}, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
