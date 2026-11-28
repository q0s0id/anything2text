"""Cross-check the NSIS decoder (a2t.formats.nsis, via the PE converter) against 7-Zip's NSIS handler.

    python3 tools/crosscheck_nsis.py [FILE.exe | DIR ...]    (default: tests/samples/exe/nsis_*.exe)

Reference (only *called*): 7-Zip (``7z``; 7-Zip 25.01 from Debian's 7zip package used here) -> ``7z x -aou``
extracts every installed file (and rebuilds the uninstaller) with NSIS-script-relative paths ($INSTDIR\\ stripped,
$PLUGINSDIR/..., user variables as $_N_). Our report must give exactly the same multiset of (path, sha256) for its
File / WriteUninstaller children: same target paths (normalised the 7-Zip way), same bytes. Also checks that the
CRC32 verified and that no warnings were raised. tools/gen_nsis_samples.py --all DIR builds the 18 makensis
variants (zlib / bzip2 / lzma x solid / non-solid x x86-ansi / x86-unicode / amd64-unicode) used during development;
a real Notepad++ 8.7.1 installer (NSIS 3 Unicode, LZMA solid, 286 File instructions) was checked the same way.
Exit status 1 on any mismatch."""
from __future__ import annotations

import collections
import glob
import hashlib
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from a2t.core import Options  # noqa: E402
from a2t.registry import convert_bytes  # noqa: E402


def norm(p: str) -> str:
    p = p.replace("\\", "/")
    if p.startswith("$INSTDIR/"):
        p = p[9:]
    return p


def ours(path):
    data = open(path, "rb").read()
    rep = convert_bytes(data, os.path.basename(path), Options())
    ns = rep.data.get("nsis") if isinstance(rep.data, dict) else None
    if ns is None:
        return None, rep
    got = collections.Counter()
    seen = set()
    for f in ns["files"] + ns["uninstallers"]:
        if "child" not in f or (f["target_path"], f["data_offset"]) in seen:
            continue  # 7-Zip lists one item per (path, data) pair
        seen.add((f["target_path"], f["data_offset"]))
        ch = rep.children[f["child"]]
        b = ch.source.get("sha256")
        got[(norm(f["target_path"]), b)] += 1
    return (ns, got), rep


def reference(path):
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["7z", "x", "-aou", "-y", f"-o{d}", path], check=True, capture_output=True)
        out = collections.Counter()
        for root, _dirs, files in os.walk(d):
            for n in files:
                full = os.path.join(root, n)
                rel = os.path.relpath(full, d).replace(os.sep, "/")
                if rel.startswith("[NSIS]"):
                    continue
                base, ext = os.path.splitext(rel)
                import re
                m = re.match(r"^(.*)_(\d+)$", base)  # -aou renames duplicates to name_1.ext
                if m and os.path.exists(os.path.join(d, m.group(1) + ext)):
                    rel = m.group(1) + ext
                blob = open(full, "rb").read()
                if rel.endswith(".nsis"):  # 7-Zip could not rebuild the uninstaller: raw uninstaller data block
                    out[(rel, "nsis-data", len(blob), blob[4:20] == b"\xef\xbe\xad\xdeNullsoftInst")] += 1
                    continue
                out[(rel, hashlib.sha256(blob).hexdigest())] += 1
        return out


def main(argv):
    paths = []
    for a in argv or [os.path.join(HERE, "..", "tests", "samples", "exe", "nsis_*.exe")]:
        paths += sorted(glob.glob(os.path.join(a, "*.exe"))) if os.path.isdir(a) else sorted(glob.glob(a))
    bad = 0
    for p in paths:
        r, rep = ours(p)
        if r is None:
            print(f"FAIL {p}: no NSIS data decoded; warnings {rep.warnings[:3]}")
            bad += 1
            continue
        ns, got = r
        ref = reference(p)
        sub = [ln for ln in subprocess.run(["7z", "l", p], capture_output=True, text=True).stdout.splitlines() if ln.startswith("SubType")]
        note = ""
        if sub and "BadCmd" in sub[0]:
            # 7-Zip stops interpreting the script at an instruction it does not model (System::Call plug-in
            # sequence) and then does not rebuild the uninstaller; ours is verified by the uninstaller's own CRC32
            un = {norm(u["target_path"]) for u in ns["uninstallers"] if "child" in u
                  and ((rep.children[u["child"]].data.get("nsis") or {}).get("crc32") or {}).get("ok")}
            if {k for k in set(got) ^ set(ref)} and all(k[0] in un and not ref[k] for k in set(got) ^ set(ref)):
                got = collections.Counter({k: v for k, v in got.items() if k[0] not in un})
                note = f" [7z: {sub[0].split('= ', 1)[1]}, uninstaller not rebuilt by 7z; ours verified by its own CRC32]"
        for k in [k for k in ref if k[1] == "nsis-data"]:
            # 7-Zip wrote "<uninstaller>.nsis" = the uninstaller's data block without the patched stub; ours is the
            # rebuilt exe: accept when our uninstaller's own CRC32 verified and our exe = installer stub + that block
            u = next((u for u in ns["uninstallers"] if norm(u["target_path"]) + ".nsis" == k[0] and "child" in u), None)
            uc = rep.children[u["child"]] if u else None
            if (u and k[3] and ((uc.data.get("nsis") or {}).get("crc32") or {}).get("ok")
                    and u["size"] - k[2] == ns["firstheader"]["offset"]):
                del ref[k]
                got = collections.Counter({g: v for g, v in got.items() if g[0] != norm(u["target_path"])})
                note += " [7z: uninstaller only as raw .nsis data block; ours = stub + same-size block, CRC32 ok]"
        ok = got == ref and (ns.get("crc32") or {}).get("ok", True) and not rep.warnings
        print(f"{'ok  ' if ok else 'FAIL'} {os.path.basename(p)}: {ns['version_guess']}, {ns['compression']['method']}"
              f"{' solid' if ns['compression']['solid'] else ''}, {sum(got.values())} files (7z {sum(ref.values())}), "
              f"{ns['entry_count']} instructions, CRC {(ns.get('crc32') or {}).get('ok')}{note}")
        if not ok:
            bad += 1
            for k in sorted(set(got) | set(ref)):
                if got[k] != ref[k]:
                    print(f"     {k[0]} {k[1][:12]}: ours {got[k]} 7z {ref[k]}")
            if rep.warnings:
                print("     warnings:", rep.warnings[:5])
    print(f"{len(paths) - bad}/{len(paths)} identical")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
