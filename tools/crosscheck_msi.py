"""Cross-check the MSI reader (src/a2t/formats/msi.py) against msitools' msidump (libmsi): every table's column
names, IDT column types and rows must match, and every stream msidump exports must equal ours.

  MSIDUMP=/path/to/msidump python tools/crosscheck_msi.py file.msi [...]   (msidump needs msiinfo on PATH)"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from a2t.cfb import open_cfb  # noqa: E402
from a2t.formats import msi as M  # noqa: E402

TOOL = os.environ.get("MSIDUMP", "msidump")


def idt_unescape(s):
    return s.replace("\x19", "\n").replace("\x11", "\r").replace("\x10", "\t").replace("\x1b", ";")


def compare(path):
    bad = 0
    cf = open_cfb(open(path, "rb").read())
    db = M.parse_database(cf)
    with tempfile.TemporaryDirectory() as td:
        subprocess.run([TOOL, "-d", td, "-t", "-s", os.path.abspath(path)], capture_output=True, check=True, cwd=td)
        for fn in sorted(os.listdir(td)):
            if not fn.endswith(".idt") or fn.startswith("_SummaryInformation") or fn == "_ForceCodepage.idt":
                continue
            raw = open(os.path.join(td, fn), "rb").read()
            enc = M._codec(db["codepage"])
            lines = raw.decode(enc, "replace").split("\r\n")
            names, types, keyline = lines[0].split("\t"), lines[1].split("\t"), lines[2].split("\t")
            tn = keyline[0]
            t = db["tables"].get(tn)
            if t is None:
                print("BAD missing table", tn)
                bad += 1
                continue
            ours_names = [c["name"] for c in t["columns"]]
            ours_types = [c["type"] for c in t["columns"]]
            if ours_names != names or ours_types != types:
                print("BAD columns", tn, ours_names, names, ours_types, types)
                bad += 1
            # msidump writes CR/LF inside values unescaped: re-join physical lines until a row has every field
            rows, cur = [], None
            for ln in lines[3:]:
                cur = ln if cur is None else cur + "\r\n" + ln
                if cur.count("\t") >= len(names) - 1:
                    rows.append(cur)
                    cur = None
            theirs = sorted(tuple(idt_unescape(v) for v in r.split("\t")) for r in rows if r)
            mine = []
            for r in t["rows"]:
                row = []
                for c in t["columns"]:
                    v = r[c["name"]]
                    if isinstance(v, dict):  # binary column: msidump writes the exported file name
                        v = v["stream"].split(".", 1)[1] + ".ibd" if v.get("present") else ""
                    row.append("" if v is None else str(v))
                mine.append(tuple(row))
            mine.sort()
            if [tuple(x for x, c in zip(r, t["columns"]) if c["kind"] != "binary") for r in mine] != \
                    [tuple(x for x, c in zip(r, t["columns"]) if c["kind"] != "binary") for r in theirs]:
                bad += 1
                print("BAD rows", tn, len(mine), len(theirs))
                for a, b in zip(mine, theirs):
                    if a != b:
                        print("   ours  ", a[:6])
                        print("   theirs", b[:6])
                        break
        sd = os.path.join(td, "_Streams")
        for fn in sorted(os.listdir(sd)) if os.path.isdir(sd) else []:
            e = db["streams"].get(fn) or db["streams"].get("\x05" + fn)
            if e is None:
                if fn == "SummaryInformation":
                    continue
                print("BAD missing stream", fn)
                bad += 1
            elif cf.read(e) != open(os.path.join(sd, fn), "rb").read():
                print("BAD stream", fn)
                bad += 1
    print(f"{path}: {len(db['tables'])} tables, {sum(len(t['rows']) for t in db['tables'].values())} rows, mismatches {bad}")
    return bad


def main():
    bad = sum(compare(p) for p in sys.argv[1:])
    print("mismatches:", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
