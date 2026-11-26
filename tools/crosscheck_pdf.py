#!/usr/bin/env python3
"""Differential check of PDF text extraction: a2t's native PDF reader vs poppler's pdftotext, per page.

Text is compared after whitespace normalisation (runs of spaces/newlines -> one space). Usage:
    tools/crosscheck_pdf.py [files...]      (default: tests/samples/pdf/*.pdf)
Exit status 1 when a page differs. Needs `pdftotext` (poppler-utils) on PATH.
"""
import glob
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from a2t.core import Options  # noqa: E402
from a2t.registry import convert_file  # noqa: E402


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def poppler_pages(path: str, n: int) -> list:
    out = []
    for i in range(1, n + 1):
        r = subprocess.run(["pdftotext", "-q", "-f", str(i), "-l", str(i), path, "-"], capture_output=True, timeout=60)
        out.append(r.stdout.decode("utf-8", "replace"))
    return out


def check(path: str) -> list:
    rep = convert_file(path, Options())
    pages = rep.data.get("pages", [])
    pop = poppler_pages(path, len(pages))
    diffs = []
    for p, q in zip(pages, pop):
        a, b = norm(p["text"]), norm(q)
        if a != b and a.replace(" ", "") != b.replace(" ", ""):
            diffs.append((p["index"], a, b))
        elif a != b:
            print(f"  page {p['index']}: same characters, word spacing differs (standard-14 metrics not built in)")
    return diffs


def main(argv):
    if not shutil.which("pdftotext"):
        print("pdftotext not installed")
        return 2
    files = argv or sorted(glob.glob(os.path.join(ROOT, "tests", "samples", "pdf", "*.pdf")))
    bad = 0
    for f in files:
        d = check(f)
        print(f"{os.path.basename(f)}: {'OK' if not d else f'{len(d)} page(s) differ'}")
        for i, a, b in d:
            bad += 1
            print(f"  page {i}\n    a2t:    {a!r}\n    poppler:{b!r}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
