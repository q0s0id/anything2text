"""RAR 2.0-format samples for tests/test_rar2.py, built with RAR 2.90 for Win32 (the last 2.x console rar, from
wrar290.exe on rarlab.com; run under Wine) from the same synthetic files as gen_rar4_samples.py (reused here; the
24-bit BMP and x86 code just go through LZ, RAR 2.x has no filters). Covers the RAR 2.0 LZ algorithm (normal,
fastest, solid, 64 KB dictionary), multimedia (audio) blocks (-mm / -mmf, 8-bit mono and 16-bit stereo), the RAR 2.0
cipher (-p, stored and solid) and an embedded RAR 2.x archive comment (-z). expected.json = sha256 of the originals.

    python3 tools/gen_rar2_samples.py /path/to/Rar.exe [OUTDIR]    (default tests/samples/rar2; needs wine)
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from gen_rar4_samples import files as rar4_files  # noqa: E402

OUT = os.path.join(HERE, "..", "tests", "samples", "rar2")
PASSWORD = "pw2test"
COMMENT = b"anything2text RAR 2.x archive comment\r\nsecond line\r\n"
ARCHIVES = {
    "normal.rar": (["-m3"], ["text.txt", "prog.exe", "data.bin", "small.txt"]),
    "fastest.rar": (["-m1"], ["text.txt", "data.bin"]),
    "solid_d64.rar": (["-m5", "-s", "-md64"], ["text.txt", "image.bmp", "prog.exe", "small.txt"]),
    "audio.rar": (["-m5", "-mm"], ["audio.wav", "mono8.raw", "small.txt"]),
    "audio_forced_solid.rar": (["-m3", "-mmf", "-s"], ["mono8.raw", "audio.wav", "small.txt"]),
    "encrypted_solid.rar": (["-m3", "-s", f"-p{PASSWORD}"], ["text.txt", "small.txt", "mono8.raw"]),
    "encrypted_stored.rar": (["-m0", f"-p{PASSWORD}"], ["small.txt", "data.bin"]),
    "comment.rar": (["-m3", "-zcomment.txt"], ["small.txt", "data.bin"]),
}


def files():
    fs = rar4_files()
    fs["mono8.raw"] = bytes((128 + int(90 * math.sin(i / 7) + 20 * math.sin(i / 3.1))) & 255 for i in range(12000))
    return fs


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    rar = os.path.abspath(sys.argv[1])
    out = os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else OUT)
    os.makedirs(out, exist_ok=True)
    fs = files()
    env = dict(os.environ, WINEDEBUG="-all")
    with tempfile.TemporaryDirectory() as tmp:
        for n, b in {**fs, "comment.txt": COMMENT}.items():
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(b)
            os.utime(os.path.join(tmp, n), (1764320400, 1764320400))
        for name, (args, members) in ARCHIVES.items():
            dst = os.path.join(out, name)
            if os.path.exists(dst):
                os.remove(dst)
            subprocess.run(["wine", rar, "a", "-y", "-idq", *args, name, *members], cwd=tmp, check=True, env=env,
                           stdout=subprocess.DEVNULL)
            shutil.move(os.path.join(tmp, name), dst)
            print(name, os.path.getsize(dst))
    with open(os.path.join(out, "expected.json"), "w") as f:
        json.dump({n: hashlib.sha256(b).hexdigest() for n, b in fs.items()}, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
