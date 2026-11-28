"""Cross-check the WIM converter against wimlib-imagex (apt: wimtools).

For every WIM given (default: tests/samples/wim/*.wim) compares with `wimlib-imagex info` (image count, names,
compression, chunk size, part, boot index, GUID) and, per image, `wimlib-imagex dir --detailed` (every path:
short name, attributes, security descriptor bytes, creation / write / access time to the second, reparse tag +
reparse stream hash, hard-link group, every data stream name + SHA-1 + size). With --random N it also captures N
random trees (mixed text / repetitive / random / x86-like files, nested dirs, duplicates, empty files, symlinks) with
random compression (none / XPRESS / LZX), chunk sizes and solid mode, and checks them the same way (all blobs must
decode and match their SHA-1). Exit status 1 on any difference."""
import argparse
import glob
import os
import random
import re
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from a2t.core import Options  # noqa: E402
from a2t.registry import convert_file  # noqa: E402


def wl(*a):
    return subprocess.run(["wimlib-imagex", *a], check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="surrogateescape").stdout


def ref_info(w):
    out = wl("info", w)
    g = dict(re.findall(r"^([A-Za-z ]+):\s*(.*)$", out.split("Available Images:")[0], re.M))
    names = re.findall(r"^Name:\s*(.*)$", out, re.M)
    return {"guid": g["GUID"].strip()[2:], "images": int(g["Image Count"]), "compression": g["Compression"].strip(),
            "chunk": int(g["Chunk Size"].split()[0]), "part": g["Part Number"].strip(),
            "boot_index": int(g["Boot Index"]), "names": [n.strip() for n in names]}


def ref_dir(w, idx):
    out = wl("dir", w, str(idx), "--detailed")
    ents = {}
    for block in out.split("-" * 76)[1:]:
        m = re.search(r'^Full Path\s+= "(.*)"$', block, re.M)
        if not m:
            continue
        e = {"short": re.search(r'^Short Name\s+= "(.*)"$', block, re.M).group(1),
             "attr": int(re.search(r"^Attributes\s+= (0x[0-9a-f]+)", block, re.M).group(1), 16)}
        sd = re.search(r"^Security Descriptor = ([0-9a-f]+)", block, re.M)
        e["sd"] = sd.group(1) if sd else None
        for k, lab in (("ctime", "Creation Time"), ("mtime", "Last Write Time"), ("atime", "Last Access Time")):
            e[k] = re.search(rf"^{lab}\s+= (.*)$", block, re.M).group(1).strip()
        rt = re.search(r"^Reparse Tag\s+= (0x[0-9a-f]+)", block, re.M)
        e["reparse_tag"] = int(rt.group(1), 16) if rt else None
        lg = int(re.search(r"^Link Group ID\s+= (0x[0-9a-f]+)", block, re.M).group(1), 16)
        e["link_group"] = lg
        streams = {}
        for sm in re.finditer(r'^\t(Unnamed data stream|Named data stream "(.*)"|Reparse point stream):\n'
                              r'Hash\s+= 0x([0-9a-f]+)\nUncompressed size = (\d+)', block, re.M):
            kind = "reparse" if sm.group(1).startswith("Reparse") else (sm.group(2) or "")
            if int(sm.group(3), 16):
                streams[kind] = (sm.group(3), int(sm.group(4)))
        e["streams"] = streams
        ents[m.group(1)] = e
    return ents


def ctime_str(iso):
    t = time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S")
    return time.strftime("%a %b ", t) + f"{t.tm_mday:2d}" + time.strftime(" %H:%M:%S %Y UTC", t)


def compare(w, verbose=False):
    diffs = []
    r = convert_file(w, Options())
    if r.format_id != "wim":
        return [f"converter {r.format_id}"]
    info = ref_info(w)
    h = r.data["header"]
    s = r.summary
    mine = {"guid": h["guid"], "images": s["images"], "compression": h["compression"], "chunk": h["chunk_size"],
            "part": s["part"], "boot_index": s["boot_index"], "names": [n or "" for n in s["image_names"]]}
    for k in info:
        if str(info[k]).lower() != str(mine[k]).lower():
            diffs.append(f"info {k}: wimlib {info[k]!r} vs a2t {mine[k]!r}")
    lzms = "LZMS" in s["compression"]
    if s["blobs_sha1_mismatched"] or (s["blobs_not_decoded"] and not lzms):
        diffs.append(f"blobs: {s['blobs_sha1_mismatched']} mismatched, {s['blobs_not_decoded']} not decoded")
    nfiles = 0
    for img in r.data["images"]:
        if "files" not in img:
            if not lzms:
                diffs.append(f"image {img['index']}: {img.get('problem')}")
            continue
        ref = ref_dir(w, img["index"])
        sds = img["security_descriptors"]
        got = {}
        for f in img["files"]:
            st = {}
            for x in f["streams"]:
                st[x["name"]] = (x["sha1"], x["size"])
            if "reparse" in f and f["reparse"].get("sha1"):
                st["reparse"] = (f["reparse"]["sha1"], f["reparse"].get("data_size"))
            got[f["path"]] = {"short": f.get("short_name", ""), "attr": int(f["attributes"], 16),
                              "sd": sds[f["security_id"]]["hex"] if 0 <= f["security_id"] < len(sds) else None,
                              "ctime": ctime_str(f["created"]), "mtime": ctime_str(f["modified"]),
                              "atime": ctime_str(f["accessed"]),
                              "reparse_tag": int(f["reparse"]["tag_value"], 16) if "reparse" in f else None,
                              "link_group": int(f.get("hard_link_group", "0x0"), 16), "streams": st}
        if set(ref) != set(got):
            diffs.append(f"image {img['index']} paths: only wimlib {sorted(set(ref) - set(got))[:5]}, "
                         f"only a2t {sorted(set(got) - set(ref))[:5]}")
        for p in sorted(set(ref) & set(got)):
            for k in ref[p]:
                if ref[p][k] != got[p][k]:
                    diffs.append(f"image {img['index']} {p} {k}: wimlib {ref[p][k]!r} vs a2t {got[p][k]!r}")
        nfiles += len(got)
    if verbose:
        print(f"{os.path.basename(w)}: {s['images']} image(s), {nfiles} entries, {s['blobs']} blobs, "
              f"{s['compression']}, {'OK' if not diffs else 'DIFF'}")
    return diffs


def random_tree(d, rnd):
    words = [rnd.randbytes(rnd.randint(1, 12)) for _ in range(rnd.randint(5, 200))]
    paths = [d]
    files = []
    for i in range(rnd.randint(1, 25)):
        if rnd.random() < 0.25:
            p = os.path.join(rnd.choice(paths), f"dir{i}")
            os.makedirs(p, exist_ok=True)
            paths.append(p)
            continue
        kind = rnd.choice(["text", "rep", "rand", "x86", "empty", "dup", "link"])
        p = os.path.join(rnd.choice(paths), f"f{i}_{kind}" + rnd.choice(["", ".txt", ".bin", "_ü"]))
        n = rnd.choice([0, 1, 7, 100, 4096, 32767, 32768, 32769, 70000, 200000])
        if kind == "link" and files:
            os.symlink(os.path.relpath(rnd.choice(files), os.path.dirname(p)), p)
            continue
        if kind == "dup" and files:
            with open(rnd.choice(files), "rb") as f:
                b = f.read()
        elif kind == "text":
            b = (" ".join(rnd.choice(["alpha", "beta", "q0s", "wim", "chunk"]) for _ in range(n // 5))).encode()
        elif kind == "rep":
            b = b"".join(rnd.choice(words) for _ in range(n // 4 + 1))[:n]
        elif kind == "rand":
            b = rnd.randbytes(n)
        elif kind == "x86":
            b = bytearray()
            while len(b) < n:
                b += b"\xe8" + rnd.randbytes(4) + rnd.choice(words)
            b = bytes(b[:n])
        else:
            b = b""
        with open(p, "wb") as f:
            f.write(b)
        files.append(p)


def random_wims(n, seed, verbose):
    rnd = random.Random(seed)
    bad = 0
    with tempfile.TemporaryDirectory() as t:
        for i in range(n):
            src = os.path.join(t, f"src{i}")
            os.makedirs(src)
            random_tree(src, rnd)
            w = os.path.join(t, f"r{i}.wim")
            comp = rnd.choice(["none", "xpress", "lzx"])
            args = ["capture", src, w, f"random {i}", f"--compress={comp}"]
            if comp == "xpress":
                args.append(f"--chunk-size={rnd.choice([4096, 8192, 16384, 32768, 65536])}")
            elif comp == "lzx":
                args.append(f"--chunk-size={rnd.choice([32768, 65536, 131072, 262144, 2097152])}")
            if comp != "none" and rnd.random() < 0.3:
                args += ["--solid", f"--solid-compress={comp}",
                         f"--solid-chunk-size={rnd.choice([32768, 65536, 131072]) if comp == 'lzx' else 65536}"]
            if rnd.random() < 0.3:
                args.append("--check")
            wl(*args)
            if rnd.random() < 0.3:
                src2 = os.path.join(t, f"src{i}b")
                os.makedirs(src2)
                random_tree(src2, rnd)
                wl("append", src2, w, f"random {i} b", *args[4:])
            d = compare(w)
            if d:
                bad += 1
                print(f"random WIM {i} ({' '.join(args[3:])}): {len(d)} difference(s)")
                for x in d[:10]:
                    print("   ", x)
            elif verbose:
                print(f"random WIM {i} ({' '.join(args[4:])}): OK")
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("wims", nargs="*")
    ap.add_argument("--random", type=int, default=0)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    wims = a.wims or sorted(glob.glob(os.path.join(ROOT, "tests", "samples", "wim", "*.wim")))
    bad = 0
    for w in wims:
        d = compare(w, verbose=True)
        for x in d[:20]:
            print("   ", x)
        bad += bool(d)
    if a.random:
        rb = random_wims(a.random, a.seed, a.verbose)
        print(f"random WIMs: {a.random - rb} of {a.random} identical to wimlib")
        bad += rb
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
