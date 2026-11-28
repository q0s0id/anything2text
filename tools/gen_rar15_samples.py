"""RAR 1.5-format samples for tests/test_rar2.py, built with RAR 1.55 for DOS (rar155.exe, 1995; the archive in
archive.org's "archiveutilities" collection; run headless under DOSBox) from the same synthetic files as
gen_rar2_samples.py (8.3 names, upper case). Covers the RAR 1.5 algorithm (unpack version 15: -m1 / -m3 / -m5,
solid with the archive flag only, a file larger than the 64 KB window), the RAR 1.5 cipher (-p, stored + solid)
and a RAR 1.5 archive comment. expected.json = sha256 of the originals.

    python3 tools/gen_rar15_samples.py /path/to/RAR.EXE [OUTDIR]    (default tests/samples/rar15; needs dosbox)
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
sys.path.insert(0, HERE)
from gen_rar2_samples import files as rar2_files  # noqa: E402

OUT = os.path.join(HERE, "..", "tests", "samples", "rar15")
PASSWORD = "pw15test"
COMMENT = b"anything2text RAR 1.5 archive comment\r\nsecond line\r\n"
ARCHIVES = {
    "NORMAL.RAR": ("-m3", ["TEXT.TXT", "PROG.EXE", "DATA.BIN", "SMALL.TXT"]),
    "FASTEST.RAR": ("-m1", ["TEXT.TXT", "DATA.BIN"]),
    "BEST.RAR": ("-m5", ["BIG.TXT", "IMAGE.BMP", "AUDIO.WAV"]),
    "SOLID.RAR": ("-m5 -s", ["TEXT.TXT", "IMAGE.BMP", "PROG.EXE", "SMALL.TXT", "MONO8.RAW"]),
    "ENCSOLID.RAR": (f"-m3 -s -p{PASSWORD}", ["TEXT.TXT", "SMALL.TXT", "MONO8.RAW"]),
    "ENCSTORE.RAR": (f"-m0 -p{PASSWORD}", ["SMALL.TXT", "DATA.BIN"]),
    "COMMENT.RAR": ("-m3 -zCOMMENT.TXT", ["SMALL.TXT", "DATA.BIN"]),
}


def files():
    fs = {n.upper(): b for n, b in rar2_files().items()}
    text = fs["TEXT.TXT"]
    fs["BIG.TXT"] = b"".join(text[i::7] + b"\r\n" for i in range(7)) * 2  # ~ 92 KB: matches across the 64 KB window
    return fs


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    rar = os.path.abspath(sys.argv[1])
    out = os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else OUT)
    os.makedirs(out, exist_ok=True)
    fs = files()
    with tempfile.TemporaryDirectory() as tmp:
        for n, b in {**fs, "COMMENT.TXT": COMMENT}.items():
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(b)
        shutil.copy(rar, os.path.join(tmp, "RAR.EXE"))
        with open(os.path.join(tmp, "MAKE.BAT"), "w", newline="\r\n") as f:
            for name, (args, members) in ARCHIVES.items():
                f.write(f"RAR a -y {args} {name} {' '.join(members)} > NUL\n")
            f.write("exit\n")
        env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
        subprocess.run(["dosbox", "-noconsole", "-c", f"mount c {tmp}", "-c", "c:", "-c", "MAKE.BAT", "-exit"],
                       env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
        for name in ARCHIVES:
            dst = os.path.join(out, name.lower())
            shutil.copy(os.path.join(tmp, name), dst)
            print(name.lower(), os.path.getsize(dst))
    with open(os.path.join(out, "expected.json"), "w") as f:
        json.dump({n: hashlib.sha256(b).hexdigest() for n, b in fs.items()}, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
