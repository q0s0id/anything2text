"""Cross-check the CHM reader (src/a2t/formats/chm.py) against chmlib's extract_chmLib: every file a2t decodes must
be byte-identical to chmlib's extraction.

  EXTRACT_CHMLIB=/path/to/extract_chmLib python tools/crosscheck_chm.py file.chm [...]"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from a2t.formats import chm as C  # noqa: E402

TOOL = os.environ.get("EXTRACT_CHMLIB", "extract_chmLib")


def files_of(d):
    h = C.itsf_header(d)
    info, entries = C.directory(d, h, print)
    by = {e["name"]: e for e in entries}
    s1, s1info, damaged = C.section1(d, h, by, print, 1 << 31)
    out = {}
    for e in entries:
        if e["name"].endswith("/") or not e["name"].startswith("/"):
            continue
        if e["section"] == 0:
            a = h["content_offset"] + e["offset"]
            out[e["name"]] = d[a:a + e["length"]]
        elif s1 is not None:
            out[e["name"]] = s1[e["offset"]:e["offset"] + e["length"]]
    return out, s1info


def main():
    bad = 0
    for path in sys.argv[1:]:
        d = open(path, "rb").read()
        ours, info = files_of(d)
        with tempfile.TemporaryDirectory() as td:
            subprocess.run([TOOL, path, td], capture_output=True)
            n = 0
            for name, b in ours.items():
                rp = os.path.join(td, name.lstrip("/"))
                if not os.path.isfile(rp):
                    continue  # chmlib skips some internal names
                n += 1
                if open(rp, "rb").read() != b:
                    bad += 1
                    print("BAD", path, name)
            print(f"{path}: {n} files compared, {len(ours)} decoded, section1={info.get('decoded_bytes')}")
    print("mismatches:", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
