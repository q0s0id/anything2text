"""RAR 5 samples for tests/test_rar5_samples.py, built with RARLAB's RAR 7.x (default RAR 5 format) from the same
synthetic files as gen_rar2_samples.py plus ARM-like code (BL instructions) and a file longer than a small
dictionary. Covers the RAR 5 LZ algorithm at -m1 / -m3 / -m5, the filters RAR's encoder picks (DELTA for audio /
image; E8 forced with -mce+, 5-channel DELTA with -mc5d+; the ARM filter was not chosen for arm.bin), solid archives, a 128 KB dictionary with a 600 KB file, AES-256 (-p, -hp),
BLAKE2sp hashes (-htb), a recovery record and quick-open data. expected.json = sha256 of the original files. rar
is not shipped with a2t: download rarlinux-x64-712.tar.gz from rarlab.com (trial) and pass the rar binary.

    python3 tools/gen_rar5_samples.py /path/to/rar [OUTDIR]    (default tests/samples/rar5)
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from gen_rar2_samples import files as rar2_files  # noqa: E402

OUT = os.path.join(HERE, "..", "tests", "samples", "rar5")
PASSWORD = "pw5test"
ALL = ["audio.wav", "image.bmp", "prog.exe", "arm.bin", "text.txt", "data.bin", "small.txt", "mono8.raw"]
ARCHIVES = {
    "normal.rar": (["-m3"], ALL),
    "fastest.rar": (["-m1"], ["text.txt", "data.bin", "prog.exe"]),
    "solid_best.rar": (["-m5", "-s"], ALL),
    "dict128k.rar": (["-m5", "-md128k"], ["long.txt", "small.txt"]),
    "aes.rar": (["-m3", "-s", f"-p{PASSWORD}"], ["text.txt", "small.txt", "prog.exe"]),
    "aes_headers.rar": (["-m3", f"-hp{PASSWORD}", "-htb"], ["text.txt", "audio.wav"]),
    "x86.rar": (["-m5", "-mce+"], ["prog.exe", "arm.bin"]),
    "delta5.rar": (["-m5", "-mc5d+"], ["data.bin", "mono8.raw"]),
    "blake2_rr_qo.rar": (["-m3", "-htb", "-rr5%", "-qo+"], ["image.bmp", "small.txt"]),
}


def files():
    fs = rar2_files()
    rnd = random.Random(55)
    arm = bytearray()
    for i in range(6000):  # ARM code: BL <imm24> every few words, other words random-ish
        if rnd.random() < 0.3:
            arm += struct.pack("<I", 0xEB000000 | ((0x1000 - i) & 0xFFFFFF))
        else:
            arm += struct.pack("<I", rnd.choice((0xE1A00000, 0xE3A00001, 0xE5900000 | rnd.randrange(4096), 0xE12FFF1E)))
    fs["arm.bin"] = bytes(arm)
    words = fs["text.txt"].split()
    fs["long.txt"] = b" ".join(words[rnd.randrange(len(words))] for _ in range(100000))  # ~ 600 KB > 128 KB dictionary
    return fs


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
            subprocess.run([rar, "a", "-ma5", "-idq", "-y", "-cfg-", *args, dst, *members], cwd=tmp, check=True)
            print(name, os.path.getsize(dst))
    with open(os.path.join(out, "expected.json"), "w") as f:
        json.dump({n: hashlib.sha256(b).hexdigest() for n, b in fs.items()}, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
