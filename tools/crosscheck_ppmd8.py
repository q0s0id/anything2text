"""Cross-check a2t.ppmd8 (ZIP method 98, PPMd variant I rev.1) against 7-Zip: every file under DIR (default: this
repo's src/a2t/formats plus /bin/ls) is packed by ``7z a -tzip -mm=PPMd:...`` with several orders / memory sizes /
restore methods, then each method-98 entry is decoded with a2t.ppmd8 and checked against the size and CRC-32 7-Zip computed
from the original.

    python3 tools/crosscheck_ppmd8.py [DIR ...]
"""
from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from a2t import ppmd8  # noqa: E402

CONFIGS = ["o=3:mem=1m:a=0", "o=8:mem=2m:a=1", "o=12:mem=1m:a=1", "o=16:mem=1m:a=0", "o=6:mem=16m:a=0"]


def entry_data(path, info):
    with open(path, "rb") as f:
        f.seek(info.header_offset)
        n, e = struct.unpack_from("<HH", f.read(30), 26)
        f.seek(info.header_offset + 30 + n + e)
        return f.read(info.compress_size)


def main():
    dirs = sys.argv[1:] or [os.path.join(HERE, "..", "src", "a2t", "formats"), "/bin/ls"]
    srcs = []
    for d in dirs:
        if os.path.isfile(d):
            srcs.append(os.path.abspath(d))
            continue
        for root, _, names in os.walk(d):
            srcs += [os.path.join(root, n) for n in sorted(names) if os.path.isfile(os.path.join(root, n))]
    bad = total = 0
    with tempfile.TemporaryDirectory() as tmp:
        for cfg in CONFIGS:
            zp = os.path.join(tmp, "t.zip")
            if os.path.exists(zp):
                os.remove(zp)
            subprocess.run(["7z", "a", "-bd", "-tzip", f"-mm=PPMd:{cfg}", zp, *srcs], check=True,
                           stdout=subprocess.DEVNULL)
            z = zipfile.ZipFile(zp)
            t = time.time()
            n = size = 0
            for info in z.infolist():
                if info.compress_type != 98:
                    continue
                total += 1
                n += 1
                size += info.file_size
                try:
                    out = ppmd8.decode_zip(entry_data(zp, info), info.file_size)
                    ok = (zipfile.crc32(out) & 0xFFFFFFFF) == info.CRC and len(out) == info.file_size
                except ppmd8.PpmdError as ex:
                    ok = False
                    print("  error", info.filename, ex)
                if not ok:
                    bad += 1
                    print("  MISMATCH", cfg, info.filename)
            print(f"{cfg}: {n} entries, {size} bytes, {time.time() - t:.1f} s")
    print(f"{total - bad} / {total} identical")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
