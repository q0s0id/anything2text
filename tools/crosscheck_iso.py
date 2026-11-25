#!/usr/bin/env python3
"""Dev-only cross-check of the ISO 9660 converter against pycdlib (NOT a runtime dependency).

Usage: <venv-with-pycdlib>/bin/python tools/crosscheck_iso.py [images...] (default tests/samples/iso/*.iso).
Compares the file list (path, size, content sha256) of the Rock Ridge (or plain ISO 9660) view and of the
Joliet view and of the UDF view (bridge discs), plus directory paths and symlink targets.
"""
import glob
import hashlib
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pycdlib  # noqa: E402

from a2t.formats import iso9660  # noqa: E402


def theirs(path, kind):
    iso = pycdlib.PyCdlib()
    iso.open(path)
    files, dirs, links = {}, set(), {}
    kw = {"rr": "rr_path", "joliet": "joliet_path", "iso": "iso_path", "udf": "udf_path"}[kind]
    for root, ds, fs in iso.walk(**{kw: "/"}):
        for d in ds:
            dirs.add((root.rstrip("/") + "/" + d))
        for f in fs:
            p = root.rstrip("/") + "/" + f
            rec = iso.get_record(**{kw: p})
            if kind == "rr" and rec.is_symlink():
                links[p] = rec.rock_ridge.symlink_path().decode()
                continue
            b = io.BytesIO()
            iso.get_file_from_iso_fp(b, **{kw: p})
            name = p if kind != "iso" else p.split(";")[0].rstrip(".")
            files[name] = (len(b.getvalue()), hashlib.sha256(b.getvalue()).hexdigest())
    rr = iso.has_rock_ridge()
    jol = iso.has_joliet()
    iso.close()
    return files, dirs, links, rr, jol


def main():
    imgs = sys.argv[1:] or sorted(glob.glob(os.path.join(ROOT, "tests", "samples", "iso", "*.iso")))
    problems = []
    for p in imgs:
        d = open(p, "rb").read()
        r = iso9660.parse_iso(d)
        img = r["_img"]
        mine = {}
        for f in r["files"]:
            body = b"".join(img.extent(lba, size, "") for lba, size in f["extents"])
            if "symlink" not in (f.get("rock_ridge") or {}):
                mine[f["path"]] = (len(body), hashlib.sha256(body).hexdigest())
        mlinks = {f["path"]: f["rock_ridge"]["symlink"] for f in r["files"] if "symlink" in (f.get("rock_ridge") or {})}
        has_rr = r["rock_ridge"] is not None
        tf, td, tl, rr, jol = theirs(p, "rr" if has_rr else "iso")
        if has_rr != bool(rr):
            problems.append(f"{p}: rock ridge detection differs")
        if mine != tf:
            problems.append(f"{p}: files differ: only ours {sorted(set(mine) - set(tf))} only pycdlib {sorted(set(tf) - set(mine))} "
                            f"changed {[k for k in mine if k in tf and mine[k] != tf[k]]}")
        if mlinks != tl:
            problems.append(f"{p}: symlinks differ {mlinks} vs {tl}")
        mdirs = {x["path"] for x in r["dirs"] if x["path"] != "/"}
        if mdirs != td:
            problems.append(f"{p}: dirs differ: only ours {sorted(mdirs - td)} only pycdlib {sorted(td - mdirs)}")
        if jol:
            jf, jd, _l, _r, _j = theirs(p, "joliet")
            mj = {}
            for f in r["joliet"]["files"]:
                body = b"".join(img.extent(lba, size, "") for lba, size in f["extents"])
                mj[f["path"]] = (len(body), hashlib.sha256(body).hexdigest())
            if mj != jf:
                problems.append(f"{p}: joliet files differ: {sorted(set(mj) ^ set(jf))}")
        if r["udf"]:
            from a2t.formats import udf
            u = udf.parse_udf(d)
            mu = {f["path"]: (len(c := f["_content"]()), hashlib.sha256(c).hexdigest()) for f in u["files"]}
            uf, ud, _l, _r, _j = theirs(p, "udf")
            if mu != uf:
                problems.append(f"{p}: UDF files differ: {mu} vs {uf}")
            if {x["path"] for x in u["dirs"] if x["path"] != "/"} != ud:
                problems.append(f"{p}: UDF dirs differ")
        print(f"{os.path.basename(p)}: {len(mine)} files, {len(mdirs)} dirs, rr={has_rr} joliet={bool(jol)}")
    print("\n".join(problems) or "all equal")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
