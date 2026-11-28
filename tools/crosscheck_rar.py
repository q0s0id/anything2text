"""Cross-check the RAR converter against `7z l -slt` (7-Zip's RAR handler): per entry name, size, packed size,
CRC32, mtime (to the second), directory flag; stored members' bytes against `7z x`.

    python3 tools/crosscheck_rar.py ARCHIVE.rar [...] [--password PW]
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))


def seven_list(path, pw):
    r = subprocess.run(["7z", "l", "-slt", f"-p{pw or 'x'}", path], capture_output=True, text=True, errors="replace",
                       env=dict(os.environ, TZ="UTC"))  # 7-Zip prints RAR 5 / extended times in local time
    items, cur, started = [], None, False
    for line in r.stdout.splitlines():
        if line.startswith("----------"):
            started = True
            continue
        if not started:
            continue
        if not line.strip():
            if cur:
                items.append(cur)
            cur = None
            continue
        if " = " in line:
            k, v = line.split(" = ", 1)
            cur = cur or {}
            cur[k] = v
        elif line.endswith(" ="):
            cur = cur or {}
            cur[line[:-2]] = ""
    if cur:
        items.append(cur)
    return items


def check(path, pw=None, verbose=True):
    from a2t.core import Options
    from a2t.registry import convert_bytes
    rep = convert_bytes(open(path, "rb").read(), os.path.basename(path), Options(passwords=(pw,) if pw else ()))
    ours = [e for e in rep.data.get("entries", []) if not e.get("service")]
    theirs = seven_list(path, pw)
    diffs = []
    if len(ours) != len(theirs):
        diffs.append(f"entry count {len(ours)} vs 7z {len(theirs)}")
    for a, b in zip(ours, theirs):
        name = b.get("Path", "")
        if a["name"] != name:
            diffs.append(f"name {a['name']!r} vs {name!r}")
            continue
        if b.get("Size") and a.get("size") is not None and str(a["size"]) != b["Size"]:
            diffs.append(f"{name}: size {a['size']} vs {b['Size']}")
        if b.get("Packed Size") and str(a.get("packed_size")) != b["Packed Size"]:
            diffs.append(f"{name}: packed {a.get('packed_size')} vs {b['Packed Size']}")
        if b.get("CRC") and a.get("crc32") and a["crc32"].upper() != b["CRC"] and not a.get("crc_is_mac") \
                and not (a.get("encryption") or {}).get("uses_mac_checksums"):
            diffs.append(f"{name}: crc {a['crc32']} vs {b['CRC']}")
        if b.get("Modified") and a.get("mtime"):
            if a["mtime"][:19].replace("T", " ") != b["Modified"][:19]:
                diffs.append(f"{name}: mtime {a['mtime']} vs {b['Modified']}")
        if (b.get("Folder") == "+") != bool(a.get("directory")):
            diffs.append(f"{name}: directory flag differs")
    # stored member bytes
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run(["7z", "x", "-y", f"-p{pw or 'x'}", f"-o{tmp}", path], capture_output=True, text=True,
                           errors="replace")
        unsupported = {line.split(" : ", 1)[1].strip() for line in (r.stdout + r.stderr).splitlines()
                       if "Unsupported Method : " in line}  # 7-Zip builds without the RAR codec
        skipped = 0
        for e in ours:
            if e.get("child") is None:
                continue
            if e["name"] in unsupported:
                skipped += 1
                continue
            p = os.path.join(tmp, e["name"])
            if not os.path.isfile(p):
                diffs.append(f"{e['name']}: not extracted by 7z")
                continue
            h = hashlib.sha256(open(p, "rb").read()).hexdigest()
            if h != rep.children[e["child"]].source["sha256"]:
                diffs.append(f"{e['name']}: stored bytes differ from 7z x")
    if verbose:
        print(f"{'OK  ' if not diffs else 'DIFF'} {os.path.basename(path)}: {len(ours)} entries, "
              f"{sum(1 for e in ours if e.get('child') is not None)} converted"
              + (f", {skipped} not comparable (this 7z has no RAR decoder; CRC32 / BLAKE2sp checked instead)" if skipped else ""))
        for d in diffs[:10]:
            print("    ", d)
    return not diffs


def main(argv):
    pw = None
    if "--password" in argv:
        i = argv.index("--password")
        pw = argv[i + 1]
        del argv[i:i + 2]
    ok = all([check(p, pw) for p in argv])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
