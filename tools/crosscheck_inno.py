"""Cross-check the Inno Setup decoder (a2t.formats.innosetup, via the PE converter) against innoextract.

    python3 tools/crosscheck_inno.py [--innoextract BIN] FILE.exe ...   (default: tests/samples/exe/inno_*.exe)

Reference (only *called*): innoextract (1.9 from Debian handles setup data up to 6.1.0; a 1.10-dev build from
git master handles 6.3 / 6.4.0.1; neither knows 6.4.2+ or 6.5+). Checks, per installer:

* the [Files] destinations: ``innoextract -l`` lists every file entry with a data location; ours must list the
  same multiset of paths (normalised the innoextract way: ``{app}\\x`` -> ``app/x``);
* the bytes: ``innoextract -e --collisions=rename-all`` extracts every such entry; the multiset of their SHA-256
  must equal the multiset over our [Files] entries of their location child's SHA-256;
* every stored file checksum (SHA-256 / SHA-1 / MD5) verified, setup.e32 CRC verified, no warnings except the
  documented 5.5.7/5.6.0 ID ambiguity note.

When innoextract cannot read the installer (newer data version) only the self-checks run. Exit status 1 on any
mismatch."""
from __future__ import annotations

import collections
import glob
import hashlib
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from a2t.core import Options  # noqa: E402
from a2t.registry import convert_bytes  # noqa: E402

OK_WARN = re.compile(r"known ambiguity of this ID")


def norm(p: str) -> str:
    p = p.replace("\\", "/")
    p = re.sub(r"\{([^{}:]+)\}", r"\1", p)
    return p


def ours(path):
    data = open(path, "rb").read()
    rep = convert_bytes(data, os.path.basename(path), Options())
    ino = rep.data.get("inno_setup") if isinstance(rep.data, dict) else None
    if not ino or "files" not in ino:
        return None, rep
    paths, shas = collections.Counter(), collections.Counter()
    for f in ino["files"]:
        if f["location"] < 0:
            continue
        paths[norm(f["destination"])] += 1
        if "data_child" in f:
            shas[rep.children[f["data_child"]].source.get("sha256")] += 1
    return (ino, paths, shas), rep


def reference(path, exe):
    r = subprocess.run([exe, "-l", "-q", "--color=0", path], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    paths = collections.Counter()
    for line in r.stdout.splitlines():
        if not re.match(r'\s*- "', line):
            continue
        for q in re.findall(r'"((?:[^"\\]|\\.)*)"', line):  # one line per location, all its destinations
            if not q.endswith("/"):  # [Dirs] entries
                paths[q] += 1
    shas = collections.Counter()
    with tempfile.TemporaryDirectory() as d:
        subprocess.run([exe, "-e", "-q", "--collisions=rename-all", "-d", d, path], check=True, capture_output=True)
        for root, _dirs, files in os.walk(d):
            for n in files:
                shas[hashlib.sha256(open(os.path.join(root, n), "rb").read()).hexdigest()] += 1
    return paths, shas


def main(argv):
    exe = "innoextract"
    if argv[:1] == ["--innoextract"]:
        exe, argv = argv[1], argv[2:]
    files = []
    for a in argv or [os.path.join(HERE, "..", "tests", "samples", "exe")]:
        files += sorted(glob.glob(os.path.join(a, "inno_*.exe"))) if os.path.isdir(a) else [a]
    bad = 0
    for p in files:
        got, rep = ours(p)
        name = os.path.basename(p)
        if got is None:
            print(f"FAIL {name}: not decoded as Inno Setup ({rep.warnings[:3]})")
            bad += 1
            continue
        ino, paths, shas = got
        probs = []
        locs = ino.get("data_entries", [])
        if any(e.get("checksum_ok") is not True for e in locs):
            probs.append(f"{sum(e.get('checksum_ok') is not True for e in locs)} file checksum(s) not verified")
        if ino.get("setup_e32") and not ino["setup_e32"].get("crc_ok"):
            probs.append("setup.e32 CRC not verified")
        w = [x for x in rep.warnings if "Inno" in x and not OK_WARN.search(x)]
        if w:
            probs.append(f"warnings: {w[:3]}")
        ref = reference(p, exe)
        if ref is None:
            note = "innoextract cannot read it: self-checks only"
        else:
            rp, rs = ref
            if rp != paths:
                probs.append(f"paths differ: only ours {list((paths - rp).items())[:5]}, only innoextract {list((rp - paths).items())[:5]}")
            if rs != shas:
                probs.append(f"contents differ: {sum((shas - rs).values())} only ours, {sum((rs - shas).values())} only innoextract")
            note = f"{sum(rp.values())} files identical to innoextract"
        if probs:
            bad += 1
            print(f"FAIL {name} ({ino['setup_data_version_id']}): " + "; ".join(probs))
        else:
            print(f"ok   {name} ({ino['setup_data_version_id']}): {len(locs)} locations, checksums verified; {note}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
