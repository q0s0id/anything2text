#!/usr/bin/env python3
"""Real-world PDF corpus run: a2t text vs poppler pdftotext (and optionally pypdf), triage report (dev tool).

Every PDF is converted by a2t in its own subprocess (timeout -> "hang", exception -> "crash"); the page texts are
compared with `pdftotext` after whitespace normalisation using
  * chars: multiset overlap of non-space characters (2*common / (len a + len b)),
  * nospace_equal: identical after removing all whitespace,
  * words: multiset overlap of whitespace-separated words (catches spacing errors).
A file whose difference disappears when the annotation appearance texts a2t reports per annotation are added to its
page text is counted as "annots" (poppler prints appearance streams inline). Files are listed worst first. Usage:
    tools/crosscheck_pdf_corpus.py [-j N] [--timeout S] [--json out.json] [--pypdf] files-or-dirs...
Corpus files are not part of the repo (pdf.js test/pdfs, py-pdf/sample-files, arXiv, ... in a scratch directory).
"""
import argparse
import collections
import concurrent.futures as cf
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

WORKER = r"""
import json, sys, time, traceback
sys.path.insert(0, %r)
sys.setrecursionlimit(10000)
from a2t.core import Options
from a2t.registry import convert_file
t = time.time()
try:
    rep = convert_file(sys.argv[1], Options(blob_mode="summary"))
    d = rep.data if isinstance(rep.data, dict) else {}
    pages = d.get("pages") or []
    out = {"ok": True, "format": rep.format_id, "errors": [str(e) for e in rep.errors][:20],
           "pages": [p.get("text", "") if isinstance(p, dict) else "" for p in pages],
           "annots": [" ".join(str(a.get("appearance_text") or "") for a in (p.get("annotations") or [])
                               if isinstance(a, dict)) if isinstance(p, dict) else "" for p in pages],
           "warnings": [str(w) for w in (getattr(rep, "warnings", None) or [])][:50]}
except BaseException as e:
    out = {"ok": False, "error": "".join(traceback.format_exception(e))[-3000:]}
out["secs"] = time.time() - t
sys.stdout.write(json.dumps(out))
""" % os.path.join(ROOT, "src")


def norm(s):
    return re.sub(r"\s+", " ", s or "").strip()


def bag_sim(a, b):
    ca, cb = collections.Counter(a), collections.Counter(b)
    n = sum(ca.values()) + sum(cb.values())
    return 1.0 if n == 0 else 2 * sum((ca & cb).values()) / n


def run_a2t(path, timeout):
    try:
        r = subprocess.run([sys.executable, "-c", WORKER, path], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "TIMEOUT", "secs": timeout}
    try:
        return json.loads(r.stdout.decode("utf-8", "replace"))
    except Exception:
        return {"ok": False, "error": "worker died: rc=%s %s" % (r.returncode, r.stderr.decode("utf-8", "replace")[-2000:])}


def run_poppler(path):
    try:
        r = subprocess.run(["pdftotext", "-q", "-enc", "UTF-8", path, "-"], capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return None
    if r.returncode != 0 and not r.stdout:
        return None
    pages = r.stdout.decode("utf-8", "replace").split("\f")
    if pages and not pages[-1].strip():
        pages = pages[:-1]
    return pages


def run_pypdf(path):
    code = ("import sys, json\nfrom pypdf import PdfReader\nr = PdfReader(sys.argv[1])\n"
            "print(json.dumps([p.extract_text() or '' for p in r.pages]))")
    try:
        r = subprocess.run([sys.executable, "-c", code, path], capture_output=True, timeout=120)
        return json.loads(r.stdout)
    except Exception:
        return None


def check(path, timeout, use_pypdf):
    a = run_a2t(path, timeout)
    res = {"file": path, "secs": round(a.get("secs", 0), 2)}
    if not a.get("ok"):
        res["status"] = "hang" if a.get("error") == "TIMEOUT" else "crash"
        res["error"] = a.get("error")
        return res
    p = run_poppler(path)
    at = norm("\n".join(a["pages"]))
    res["format"] = a.get("format")
    res["errors"] = a.get("errors")
    res["a2t_pages"] = len(a["pages"])
    res["a2t_chars"] = len(at)
    if p is None:
        res["status"] = "no-reference"
        return res
    pt = norm("\n".join(p))
    res["poppler_pages"] = len(p)
    res["poppler_chars"] = len(pt)
    an, pn = at.replace(" ", ""), pt.replace(" ", "")
    res["nospace_equal"] = an == pn
    res["chars"] = round(bag_sim(an, pn), 4)
    res["words"] = round(bag_sim(at.split(), pt.split()), 4)
    res["fffd"] = at.count("\ufffd")
    if use_pypdf:
        q = run_pypdf(path)
        if q is not None:
            res["pypdf_chars"] = round(bag_sim(an, norm("\n".join(q)).replace(" ", "")), 4)
    worst = []
    for i, (x, y) in enumerate(zip(a["pages"], p)):
        x, y = norm(x), norm(y)
        if x.replace(" ", "") != y.replace(" ", ""):
            worst.append((round(bag_sim(x.replace(" ", ""), y.replace(" ", "")), 3), i + 1, x[:300], y[:300]))
    worst.sort()
    res["page_diffs"] = worst[:3]
    res["status"] = "equal" if at == pt else ("spacing" if res["nospace_equal"] else "differs")
    if res["status"] == "differs" and any(a.get("annots") or []):
        # poppler prints annotation appearance streams with the page text; a2t reports them per annotation
        aa = norm("\n".join(x + " " + y for x, y in zip(a["pages"], a["annots"]))).replace(" ", "")
        res["chars_with_annots"] = round(bag_sim(aa, pn), 4)
        if res["chars_with_annots"] >= 0.98 > res["chars"]:
            res["status"] = "annots"
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("-j", type=int, default=4)
    ap.add_argument("--timeout", type=float, default=60)
    ap.add_argument("--json")
    ap.add_argument("--pypdf", action="store_true")
    args = ap.parse_args()
    files = []
    for p in args.paths:
        if os.path.isdir(p):
            for dp, _, fs in os.walk(p):
                files += [os.path.join(dp, f) for f in fs if f.lower().endswith(".pdf")]
        else:
            files.append(p)
    files.sort()
    results = []
    t0 = time.time()
    with cf.ThreadPoolExecutor(args.j) as ex:
        for r in ex.map(lambda f: check(f, args.timeout, args.pypdf), files):
            results.append(r)
    order = {"crash": 0, "hang": 1, "differs": 2, "annots": 3, "spacing": 4, "no-reference": 5, "equal": 6}
    results.sort(key=lambda r: (order[r["status"]], r.get("chars", 1), r.get("words", 1)))
    cnt = collections.Counter(r["status"] for r in results)
    for r in results:
        if r["status"] in ("crash", "hang"):
            print(f"{r['status'].upper():8} {r['file']}: {(r.get('error') or '').strip().splitlines()[-1][:200]}")
        elif r["status"] == "differs":
            print(f"DIFFERS  {r['file']}: chars={r['chars']} words={r['words']} fffd={r['fffd']} "
                  f"a2t={r['a2t_chars']} poppler={r['poppler_chars']} pages {r['a2t_pages']}/{r['poppler_pages']}")
    print(f"\n{len(files)} files in {time.time() - t0:.0f}s: " + ", ".join(f"{k}={v}" for k, v in sorted(cnt.items())))
    if args.json:
        with open(args.json, "w") as f:
            json.dump(results, f, ensure_ascii=False, indent=1)
    return 1 if cnt["crash"] or cnt["hang"] else 0


if __name__ == "__main__":
    sys.exit(main())
