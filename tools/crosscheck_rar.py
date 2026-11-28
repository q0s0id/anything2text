"""Cross-check the RAR converter against `7z l -slt` (7-Zip's RAR handler): per entry name, size, packed size,
CRC32, mtime (to the second), directory flag; stored members' bytes against `7z x`. Debian's 7z has no RAR codec,
so decoded (compressed) members are compared with libarchive (libarchive.so.13 via ctypes, when installed): it decodes
RAR 1.5 - 4.x (LZ, PPMd, filters) and RAR 5, but not RAR 3.x encryption. With --unrar PATH (RARLAB's freeware
unrar, e.g. from rarlinux-x64-*.tar.gz) every converted member is compared with `unrar x` instead.

    python3 tools/crosscheck_rar.py ARCHIVE.rar [...] [--password PW] [--unrar PATH]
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


def libarchive_entries(path):
    """{name: bytes} of the members libarchive extracts without error (None when libarchive is not installed)."""
    import ctypes
    import ctypes.util
    try:
        la = ctypes.CDLL(ctypes.util.find_library("archive") or "libarchive.so.13")
    except OSError:
        return None
    vp = ctypes.c_void_p
    la.archive_read_new.restype = vp
    for fn in ("archive_read_support_format_all", "archive_read_support_filter_all", "archive_read_free"):
        getattr(la, fn).argtypes = [vp]
    la.archive_read_open_filename.argtypes = [vp, ctypes.c_char_p, ctypes.c_size_t]
    la.archive_read_next_header.argtypes = [vp, ctypes.POINTER(vp)]
    la.archive_entry_pathname.restype = ctypes.c_char_p
    la.archive_entry_pathname.argtypes = [vp]
    la.archive_read_data.argtypes = [vp, vp, ctypes.c_size_t]
    la.archive_read_data.restype = ctypes.c_ssize_t
    a = la.archive_read_new()
    la.archive_read_support_format_all(a)
    la.archive_read_support_filter_all(a)
    out = {}
    if la.archive_read_open_filename(a, path.encode(), 65536):
        la.archive_read_free(a)
        return out
    e = vp()
    buf = ctypes.create_string_buffer(1 << 16)
    while la.archive_read_next_header(a, ctypes.byref(e)) in (0, -20):
        name = la.archive_entry_pathname(e)
        chunks, ok = [], True
        while True:
            n = la.archive_read_data(a, buf, 1 << 16)
            if n < 0:
                ok = False
                break
            if n == 0:
                break
            chunks.append(buf.raw[:n])
        if ok and name:
            out[name.decode("utf-8", "replace")] = b"".join(chunks)
    la.archive_read_free(a)
    return out


UNRAR = None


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
        if UNRAR:
            subprocess.run([UNRAR, "x", "-idq", "-y", f"-p{pw or '-'}", os.path.abspath(path), tmp + os.sep],
                           capture_output=True)
            unsupported = set()
        else:
            r = subprocess.run(["7z", "x", "-y", f"-p{pw or 'x'}", f"-o{tmp}", path], capture_output=True, text=True,
                               errors="replace")
            unsupported = {line.split(" : ", 1)[1].strip() for line in (r.stdout + r.stderr).splitlines()
                           if "Unsupported Method : " in line}  # 7-Zip builds without the RAR codec
        skipped = 0
        lib = libarchive_entries(path) if unsupported else None
        via_lib = 0
        for e in ours:
            if e.get("child") is None:
                continue
            if e["name"] in unsupported:
                if lib and e["name"] in lib:
                    via_lib += 1
                    if hashlib.sha256(lib[e["name"]]).hexdigest() != rep.children[e["child"]].source["sha256"]:
                        diffs.append(f"{e['name']}: decoded bytes differ from libarchive")
                    continue
                skipped += 1
                continue
            p = os.path.join(tmp, e["name"])
            if not os.path.isfile(p):
                diffs.append(f"{e['name']}: not extracted by {'unrar' if UNRAR else '7z'}")
                continue
            if os.path.islink(p):  # unrar recreates symlinks; the converter keeps the link target text
                continue
            os.chmod(p, 0o600)  # unrar restores archived permissions (some fixtures have none)
            h = hashlib.sha256(open(p, "rb").read()).hexdigest()
            if h != rep.children[e["child"]].source["sha256"]:
                diffs.append(f"{e['name']}: bytes differ from {'unrar' if UNRAR else '7z'} x")
    if verbose:
        print(f"{'OK  ' if not diffs else 'DIFF'} {os.path.basename(path)}: {len(ours)} entries, "
              f"{sum(1 for e in ours if e.get('child') is not None)} converted"
              + (f", {via_lib} compared with libarchive" if via_lib else "")
              + (f", {skipped} not comparable (this 7z has no RAR decoder; CRC32 / BLAKE2sp checked instead)" if skipped else ""))
        for d in diffs[:10]:
            print("    ", d)
    return not diffs


def main(argv):
    global UNRAR
    pw = None
    if "--unrar" in argv:
        i = argv.index("--unrar")
        UNRAR = os.path.abspath(argv[i + 1])
        del argv[i:i + 2]
    if "--password" in argv:
        i = argv.index("--password")
        pw = argv[i + 1]
        del argv[i:i + 2]
    ok = all([check(p, pw) for p in argv])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
