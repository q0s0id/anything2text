#!/usr/bin/env python3
"""Write the standalone crunch samples (dev tool; deterministic) -> tests/samples/crn/

* unity_etc2a.crn   12x8 ETC2A, Unity/Daemon crunch layout, 4 mip levels
* unity_dxt1.crn    12x8 DXT1, Unity/Daemon crunch layout
* legacy_dxt5.crn   12x8 DXT5, Binomial crunch v1.04 layout
The bytes are the CRUNCH_ENCODED files of tools/gen_unity_samples.py (encoder output, see there).
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "crn")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gen_unity_samples import crn  # noqa: E402

FILES = {"unity_etc2a.crn": "u_ETC2A", "unity_dxt1.crn": "u_DXT1", "legacy_dxt5.crn": "l_DXT5"}

if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for n, k in FILES.items():
        with open(os.path.join(OUT, n), "wb") as f:
            f.write(crn(k))
    print("wrote", len(FILES), "files to", OUT)
