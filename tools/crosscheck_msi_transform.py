"""Cross-check the MSI transform decoder (src/a2t/formats/msi_transform.py) against Wine's msi.dll.

    python3 tools/crosscheck_msi_transform.py [--n 20] [--seed 1] [BASE.msi ...]   (default: tests/samples/msi/sample.msi)

For every base database, random transforms are written with tools/msi_transform_encode.py (updates of random
columns, deletes, inserts with fresh keys, replaces of existing rows, a new table with _Tables/_Columns records,
2- and 3-byte string references) — once as a .mst file and once embedded in a copy of the base as a sub-storage.
Each is applied by Wine's MsiDatabaseApplyTransformW (tools/wine_msi_apply.py under the embeddable Windows Python,
WINEPREFIX / WINPY env vars, defaults /workspace/winbuild/{prefix,py/python.exe}) and every changed table is
exported as IDT; our decode + apply of the same transform must give identical rows (binary columns excluded).
Exit status 1 on any mismatch."""
from __future__ import annotations

import argparse
import os
import random
import string
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from cfbwrite import build_cfb  # noqa: E402
from msi_transform_encode import _clsid, build_transform  # noqa: E402
from a2t.cfb import open_cfb  # noqa: E402
from a2t.formats import msi as M  # noqa: E402
from a2t.formats import msi_transform as T  # noqa: E402

PREFIX = os.environ.get("WINEPREFIX", "/workspace/winbuild/prefix")
WINPY = os.environ.get("WINPY", "/workspace/winbuild/py/python.exe")
# the Windows Python is 64-bit: once wine32 is installed too, Debian's `wine` wrapper picks the 32-bit loader, which
# cannot start a win64 prefix ("could not load kernel32.dll"); use the 64-bit loader directly when it exists
WINE64 = "/usr/lib/wine/wine64"
WINE = [WINE64] if os.path.exists(WINE64) else ["wine"]


def rand_value(rng, t, key=False):
    if M._col_kind(t) == "binary":
        return None
    if not key and t & M.T_NULLABLE and rng.random() < 0.2:
        return None
    if t & M.T_STRING:
        n = max(1, min(t & 0xFF or 40, rng.randint(1, 30)))
        return "".join(rng.choice(string.ascii_letters + string.digits + " _.-") for _ in range(n)).strip() or "x"
    if (t & 0xFF) == 4:
        return rng.randint(-2**31 + 1, 2**31 - 1)
    return rng.randint(-32767, 32767)


def make_case(rng, db):
    schema, tables = db["schema"], db["tables"]
    usable = [tn for tn, cols in schema.items() if cols and tables[tn]["rows"] and not tn.startswith("_")
              and not any(M._col_kind(t) == "binary" and not t & M.T_NULLABLE for _, t in cols)]
    recs, touched = [], set()
    for tn in rng.sample(usable, min(len(usable), rng.randint(1, 4))):
        cols, rows = schema[tn], list(tables[tn]["rows"])
        keys = [c for c, t in cols if t & M.T_KEY]
        rng.shuffle(rows)
        seen = set()
        for r in rows[:rng.randint(1, 4)]:
            k = tuple(r.get(c) for c in keys)
            if k in seen:
                continue
            seen.add(k)
            op = rng.choice(["update", "update", "delete", "replace"])
            nonkey = [(c, t) for i, (c, t) in enumerate(cols) if not t & M.T_KEY and i > 0 and M._col_kind(t) != "binary"]
            if op == "update" and nonkey:
                vals = {c: r.get(c) for c in keys}
                for c, t in rng.sample(nonkey, rng.randint(1, len(nonkey))):
                    vals[c] = rand_value(rng, t)
                recs.append((tn, "update", vals))
            elif op == "replace":
                vals = {c: (r.get(c) if t & M.T_KEY else rand_value(rng, t)) for c, t in cols}
                recs.append((tn, "insert", vals))
            else:
                recs.append((tn, "delete", {c: r.get(c) for c in keys}))
        for _ in range(rng.randint(0, 3)):
            vals = {c: rand_value(rng, t, bool(t & M.T_KEY)) for c, t in cols}
            k = tuple(vals[c] for c in keys)
            if k in seen or any(tuple(r.get(c) for c in keys) == k for r in rows):
                continue
            seen.add(k)
            recs.append((tn, "insert", vals))
        touched.add(tn)
    added, cols_added = [], []
    if rng.random() < 0.6:
        nt = "Zz" + "".join(rng.choice(string.ascii_letters) for _ in range(5))
        spec = [("Id", M.T_VALID | M.T_STRING | M.T_KEY | 72), ("N2", M.T_VALID | M.T_NULLABLE | 2),
                ("N4", M.T_VALID | M.T_NULLABLE | 4), ("Txt", M.T_VALID | M.T_STRING | M.T_NULLABLE | M.T_LOCALIZABLE | 255)]
        added.append(nt)
        cols_added = [(nt, i + 1, c, t) for i, (c, t) in enumerate(spec)]
        for i in range(rng.randint(1, 5)):
            recs.append((nt, "insert", {"Id": f"row{i}", "N2": rand_value(rng, spec[1][1]), "N4": rand_value(rng, spec[2][1]),
                                        "Txt": rand_value(rng, spec[3][1])}))
        touched.add(nt)
    refsz = rng.choice([2, 2, 3])
    return recs, added, cols_added, refsz, sorted(touched)


def parse_idt(path):
    lines = open(path, "rb").read().decode("cp1252").split("\r\n")
    names = lines[0].split("\t")
    rows = []
    for ln in lines[3:]:
        if ln:
            rows.append(dict(zip(names, (idt_unescape(x) for x in ln.split("\t")))))
    return names, rows


def idt_unescape(s):  # IDT export escapes control characters
    return s.replace("\x19", "\n").replace("\x11", "\r").replace("\x10", "\t").replace("\x1b", ";")


def norm(v):
    return "" if v is None else str(v)


def run_wine(base, transform, outdir, tables):
    env = dict(os.environ, WINEPREFIX=PREFIX, WINEDEBUG="-all")
    if WINE[0] == WINE64:
        env["WINELOADER"] = WINE64
    zp = lambda p: "Z:" + os.path.abspath(p).replace("/", "\\")  # noqa: E731
    tr = transform if transform.startswith(":") else zp(transform)
    r = subprocess.run([*WINE, WINPY, os.path.join(HERE, "wine_msi_apply.py"), zp(base), tr, zp(outdir), *tables],
                       capture_output=True, text=True, env=env, timeout=300)
    return r.stdout


def compare(db, dec, outdir, tables, label):
    bad = []
    res = dec["result_rows"]
    for tn in tables:
        f = os.path.join(outdir, tn + ".idt")
        if not os.path.exists(f):
            bad.append(f"{label}: Wine exported no {tn}")
            continue
        names, wrows = parse_idt(f)
        cols = [c for c, t in (db["schema"].get(tn) or []) if M._col_kind(t) != "binary"] or \
               [c["name"] for c in dec["columns_added"] if c["table"] == tn]
        mine = sorted(tuple(norm(r.get(c)) for c in cols if c in names) for r in res.get(tn, []))
        theirs = sorted(tuple(r.get(c, "") for c in cols if c in names) for r in wrows)
        if mine != theirs:
            diff = set(mine) ^ set(theirs)
            bad.append(f"{label}: {tn} differs ({len(mine)} vs {len(theirs)} rows; e.g. {sorted(diff)[:2]})")
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("bases", nargs="*")
    a = ap.parse_args()
    bases = a.bases or [os.path.join(HERE, "..", "tests", "samples", "msi", "sample.msi")]
    rng = random.Random(a.seed)
    fails = checks = changes = 0
    from a2t.formats.msi_schema_data import SCHEMAS
    for base in bases:
        blob = open(base, "rb").read()
        cf = open_cfb(blob)
        db = M.parse_database(cf)
        rows = {tn: t["rows"] for tn, t in db["tables"].items()}
        for i in range(a.n):
            recs, added, cols_added, refsz, touched = make_case(rng, db)
            with tempfile.TemporaryDirectory() as td:
                mst = build_transform(db["schema"], recs, tables_added=added, columns_added=cols_added, refsz=refsz)
                tp = os.path.join(td, "t.mst")
                open(tp, "wb").write(mst)
                tcf = open_cfb(mst)
                dec = T.decode(M.stream_map(tcf), tcf.read, M.string_pool, db["schema"], rows, SCHEMAS)
                changes += sum(len(t["changes"]) for t in dec["tables"].values())
                out = os.path.join(td, "out")
                os.mkdir(out)
                log = run_wine(base, tp, out, touched)
                bad = [] if "apply=0" in log else [f"Wine apply failed: {log.strip()}"]
                bad += compare(db, dec, out, touched, f"{os.path.basename(base)} #{i} file")
                if i % 4 == 0 and len(blob) < 6 << 20:  # embedded copy (the test CFB writer has no DIFAT: <= ~6.8 MB)
                    tree = {}
                    for e in cf.walk():
                        if e.type == 2:
                            d = tree
                            for p in e.path[:-1]:
                                d = d.setdefault(p, {})
                            d[e.path[-1]] = cf.read(e)
                    tree["Tx1"] = build_transform(db["schema"], recs, tables_added=added, columns_added=cols_added,
                                                  refsz=refsz, as_tree=True)
                    root_clsid = _clsid((cf.entries[0].clsid or "000C1084-0000-0000-C000-000000000046").strip("{}"))
                    emb = os.path.join(td, "emb.msi")
                    open(emb, "wb").write(build_cfb(tree, root_clsid=root_clsid))
                    out2 = os.path.join(td, "out2")
                    os.mkdir(out2)
                    log = run_wine(emb, ":Tx1", out2, touched)
                    bad += [] if "apply=0" in log else [f"Wine embedded apply failed: {log.strip()}"]
                    bad += compare(db, dec, out2, touched, f"{os.path.basename(base)} #{i} embedded")
                checks += 1
                if bad:
                    fails += 1
                    print("\n".join(bad[:5]))
        print(f"{os.path.basename(base)}: {a.n} transforms checked")
    print(f"{checks - fails}/{checks} transforms identical to Wine ({changes} change records)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
