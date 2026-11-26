"""Differential cross-check of the legacy binary Office converters (test-time only; the converters never use these):

* .doc  vs antiword (main text + notes) and catdoc: multiset word recall/precision of our story text;
* .xls  vs xlrd (formatting_info=True): sheet names/visibility, every cell (type + value; dates via xlrd's XF
        date detection vs our number-format kind), merged ranges;
* .ppt  vs catppt (word recall/precision) and, with --soffice, LibreOffice ppt->pptx + python-pptx per-slide text.

  tools/crosscheck_legacy_office.py [--soffice] [--json out.json] [-v] FILE_OR_DIR...
Run with the dev venv (xlrd, python-pptx): /workspace/a2t-devvenv/bin/python tools/crosscheck_legacy_office.py ...
"""
import collections
import json
import os
from collections import Counter
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from a2t.core import Options  # noqa: E402
from a2t.registry import convert_file  # noqa: E402

WORD = re.compile(r"\w+", re.U)


def words(s):
    return collections.Counter(w.lower() for w in WORD.findall(s or "") if not w.isdigit() or len(w) < 12)


def mojibake(ref_text: str, mine_text: str) -> bool:
    """The reference printed 8-bit text as cp1252/Latin-1 (e.g. Cyrillic Word 6 text as "Ïîë") while we decoded it with
    the document codepage: comparing words would only measure the reference's codepage bug."""
    lat = sum(1 for c in ref_text if "\u00c0" <= c <= "\u00ff")
    letters = sum(1 for c in ref_text if c.isalpha()) or 1
    other = sum(1 for c in mine_text if c.isalpha() and ord(c) > 0x24F)
    return lat / letters > 0.3 and other > lat * 0.5


def recall(ref: collections.Counter, mine: collections.Counter):
    tot = sum(ref.values())
    if not tot:
        return 1.0
    return sum(min(c, mine.get(w, 0)) for w, c in ref.items()) / tot


def run(argv, timeout=60):
    try:
        p = subprocess.run(argv, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as ex:
        return None, str(ex)
    return p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")[:200]


# ------------------------------------------------------------------ doc

def doc_texts(rep):
    d = rep.data.get("document") or {}
    from a2t.formats.office import iter_paras
    # every run, hidden (vanish) and tracked-deleted text included: antiword/catdoc ignore those properties
    main = "\n".join(p.get("label", "") + " " + ("".join(r.get("text", "") for r in p.get("runs", [])) or p.get("text", ""))
                     for p in iter_paras(d.get("blocks", [])))
    other = []
    for k in ("footnotes", "endnotes"):
        other += [n.get("text", "") for n in d.get(k, {}).values()]
    other += [c.get("text", "") for c in d.get("comments", [])]
    other += [h.get("text", "") for h in d.get("headers_footers", [])]
    other += [t.get("text", "") for t in d.get("textboxes", []) + d.get("header_textboxes", [])]
    return main, "\n".join(other)


def check_doc(path, rep):
    res = {}
    if rep.format_id != "doc" or not (rep.data.get("document") or {}).get("blocks") is not None:
        return {"skip": f"converter {rep.format_id}"}
    main, other = doc_texts(rep)
    mine_all = words(main + "\n" + other)
    mine_main = words(main)
    if shutil.which("antiword"):
        out, err = run(["antiword", "-w", "0", "-m", "UTF-8.txt", path])
        if out:
            out = re.sub(r"\[pic\]|\[\d+\]|\[[ivx]+\]|\[\?\]", " ", out)
            ref = words(out)
            if mojibake(out, main + other):
                res["antiword"] = {"skip": "antiword decoded the 8-bit text as Latin-1 (mojibake); not comparable"}
            elif not ref:
                res["antiword"] = {"skip": "antiword printed no words"}
            else:
                res["antiword"] = {"recall": round(recall(ref, mine_all), 4), "precision": round(recall(mine_main, ref), 4),
                               "ref_words": sum(ref.values())}
        else:
            res["antiword"] = {"skip": (err or "no output").strip()[:120]}
    if shutil.which("catdoc"):
        out, err = run(["catdoc", "-d", "utf-8", "-w", path])
        if out:
            ref = words(out)
            if mojibake(out, main + other):
                res["catdoc"] = {"skip": "catdoc decoded the 8-bit text as Latin-1 (mojibake); not comparable"}
            elif not ref:
                res["catdoc"] = {"skip": "catdoc printed no words"}
            else:
                res["catdoc"] = {"recall": round(recall(ref, mine_all), 4), "precision": round(recall(mine_main, ref), 4),
                             "ref_words": sum(ref.values())}
        else:
            res["catdoc"] = {"skip": (err or "no output").strip()[:120]}
    return res


# ------------------------------------------------------------------ xls

def check_xls(path, rep):
    try:
        import xlrd
    except ImportError:
        return {"skip": "xlrd not installed (use the dev venv)"}
    if rep.format_id != "xls":
        return {"skip": f"converter {rep.format_id}"}
    try:
        wb = xlrd.open_workbook(path, formatting_info=True, on_demand=False, logfile=open(os.devnull, "w"))
    except Exception as ex:  # noqa: BLE001
        try:
            wb = xlrd.open_workbook(path, formatting_info=False, logfile=open(os.devnull, "w"))
        except Exception as ex2:  # noqa: BLE001
            return {"skip": f"xlrd: {type(ex2).__name__}: {str(ex2)[:100]}"}
    d = rep.data.get("workbook") or {}
    ours = [s for s in d.get("sheets", []) if s.get("kind") == "worksheet"]  # xlrd skips Excel 4 macro sheets
    mism = []
    names_ref = [s.name for s in wb.sheets()]
    names_mine = [s["name"] for s in ours]
    if names_ref != names_mine:
        mism.append(f"sheet names {names_ref} vs {names_mine}")
    ncells = 0
    vis = {0: "visible", 1: "hidden", 2: "veryHidden"}
    for sh in wb.sheets():
        mine = next((s for s in ours if s["name"] == sh.name), None)
        if mine is None:
            continue
        if vis.get(sh.visibility) != mine.get("state"):
            mism.append(f"{sh.name}: visibility {vis.get(sh.visibility)} vs {mine.get('state')}")
        cells = {c["ref"]: c for c in mine.get("cells", [])}
        from a2t.formats.office import col_letters
        for r in range(sh.nrows):
            for c in range(sh.ncols):
                ct = sh.cell_type(r, c)
                if ct in (xlrd.XL_CELL_EMPTY,):
                    continue
                ref = f"{col_letters(c)}{r + 1}"
                m = cells.get(ref)
                v = sh.cell_value(r, c)
                if ct == xlrd.XL_CELL_BLANK:
                    if m is not None and m.get("value") not in (None, ""):
                        mism.append(f"{sh.name}!{ref}: xlrd blank vs {m.get('value')!r}")
                    continue
                ncells += 1
                if m is None:
                    mism.append(f"{sh.name}!{ref}: missing (xlrd {v!r})")
                    continue
                mv = m.get("value")
                if ct == xlrd.XL_CELL_TEXT:
                    ok = mv == v
                elif ct in (xlrd.XL_CELL_NUMBER, xlrd.XL_CELL_DATE) and v != v:
                    ok = mv == "nan"  # NaN is kept as the string 'nan' (JSON has no NaN)
                elif ct in (xlrd.XL_CELL_NUMBER, xlrd.XL_CELL_DATE):
                    ok = isinstance(mv, (int, float)) and not isinstance(mv, bool) and abs(float(mv) - v) <= 1e-9 * max(1, abs(v))
                    if ok and ct == xlrd.XL_CELL_DATE and m.get("kind") not in ("date", "datetime", "time"):
                        ok = False
                        mv = f"{mv} (not a date for us: {m.get('format')})"
                    elif ok and ct == xlrd.XL_CELL_NUMBER and m.get("kind") in ("date", "datetime", "time"):
                        ok = False
                        mv = f"{mv} (date for us: {m.get('format')})"
                elif ct == xlrd.XL_CELL_BOOLEAN:
                    ok = mv is bool(v) or mv == bool(v)
                elif ct == xlrd.XL_CELL_ERROR:
                    ok = m.get("type") == "e" and mv == xlrd.error_text_from_code.get(v)
                else:
                    ok = True
                if not ok:
                    mism.append(f"{sh.name}!{ref}: xlrd {v!r} ({ct}) vs {mv!r}")
        if wb.formatting_info:
            ref_m = sorted(f"{col_letters(c0)}{r0 + 1}:{col_letters(c1 - 1)}{r1}" for r0, r1, c0, c1 in sh.merged_cells)
            if ref_m != sorted(mine.get("merged", [])):
                mism.append(f"{sh.name}: merged {ref_m[:5]} vs {sorted(mine.get('merged', []))[:5]}")
    res = {"cells": ncells, "mismatches": len(mism), "examples": mism[:8]}
    nf = sum(1 for s in ours for c in s.get("cells", []) if c.get("formula"))
    if nf and "--soffice" in sys.argv and shutil.which("soffice"):
        res["formulas"] = check_xls_formulas(path, ours)
    return res


def norm_f(f):
    f = (f or "").lstrip("=").replace(" ", "").replace("_xlfn.", "").upper()
    f = re.sub(r"\b(TRUE|FALSE)\(\)", r"\1", f)  # LibreOffice writes the constants as functions
    f = re.sub(r"\[[^\]]*\]", "[N]", f)  # external book: LibreOffice renumbers, we print the file name
    f = re.sub(r"E\+0(\d\d)", r"E+\1", f)
    return re.sub(r"'([A-Z0-9_.]+)'!", r"\1!", f)


def check_xls_formulas(path, ours):
    """LibreOffice xls->xlsx, then openpyxl formula strings vs our decompiled formulas (spaces/quotes normalised)."""
    from crosscheck_office import run_soffice
    prof = os.environ.get("A2T_SOFFICE_PROFILE", "/tmp/a2t-soffice-profile")
    with tempfile.TemporaryDirectory() as t:
        rc = run_soffice([shutil.which("soffice"), "--headless", f"-env:UserInstallation=file://{prof}", "--convert-to", "xlsx", "--outdir", t, path], prof)
        out = os.path.join(t, os.path.splitext(os.path.basename(path))[0] + ".xlsx")
        if rc == "timeout" or not os.path.exists(out):
            return {"skip": f"soffice: {rc}"}
        try:
            import openpyxl
            wb = openpyxl.load_workbook(out)
        except Exception as ex:  # noqa: BLE001
            return {"skip": f"openpyxl: {type(ex).__name__}"}
        n = bad = 0
        ex = []
        for s in ours:
            if s["name"] not in wb.sheetnames:
                continue
            ws = wb[s["name"]]
            for c in s.get("cells", []):
                if not c.get("formula"):
                    continue
                v = ws[c["ref"]].value
                ref = getattr(v, "text", v)
                if not isinstance(ref, str) or not ref.startswith("=") or ref.startswith("=TABLE("):
                    continue  # data tables: LibreOffice maps them to MULTIPLE.OPERATIONS with other arguments
                n += 1
                if norm_f(ref) != norm_f(c["formula"]):
                    bad += 1
                    if len(ex) < 6:
                        ex.append(f"{s['name']}!{c['ref']}: LO {ref!r} vs ours ={c['formula']!r}")
        return {"compared": n, "mismatches": bad, "examples": ex}


# ------------------------------------------------------------------ ppt

def ppt_text(rep):
    d = rep.data.get("presentation") or {}
    slides = d.get("slides", [])
    return slides, "\n".join("\n".join(t["text"] for t in s.get("texts", [])) + "\n" + (s.get("notes") or "") for s in slides) + "\n" + (d.get("text_content") or "")


DATE_WORDS = set("""january february march april may june july august september october november december jan feb mar apr jun jul
aug sep sept oct nov dec monday tuesday wednesday thursday friday saturday sunday montag dienstag mittwoch donnerstag freitag samstag
sonntag januar februar märz mai juni juli oktober dezember vorm nachm am pm""".split())


def check_ppt(path, rep):
    if rep.format_id != "ppt":
        return {"skip": f"converter {rep.format_id}"}
    res = {}
    slides, alltext = ppt_text(rep)
    d = rep.data.get("presentation") or {}
    master = "\n".join([t["text"] for m in d.get("masters", []) for t in m.get("texts", [])] + [m.get("name") or "" for m in d.get("masters", [])]
                       + [v for hf in [*(d.get("headers_footers") or {}).values(), *(s.get("headers_footers") or {} for s in slides)]
                          for k, v in hf.items() if k != "show"])
    mine = words(alltext)
    if shutil.which("catppt"):
        out, err = run(["catppt", "-d", "utf-8", path])
        if out:
            # catppt dumps every text atom in the stream, including superseded copies from incremental saves and
            # master/layout texts: compare word *sets* so the stale duplicates do not count as misses
            ref = Counter(set(words(out)))
            mine = Counter(set(mine))
            res["catppt"] = {"recall": round(recall(ref, Counter(set(words(alltext + "\n" + master)))), 4), "precision": round(recall(mine, ref), 4),
                             "ref_words": sum(ref.values())}
        else:
            res["catppt"] = {"skip": (err or "no output").strip()[:120]}
    if "--soffice" in sys.argv and shutil.which("soffice"):
        from crosscheck_office import run_soffice
        prof = os.environ.get("A2T_SOFFICE_PROFILE", "/tmp/a2t-soffice-profile")
        with tempfile.TemporaryDirectory() as t:
            rc = run_soffice([shutil.which("soffice"), "--headless", f"-env:UserInstallation=file://{prof}", "--convert-to", "pptx", "--outdir", t, path], prof)
            out = os.path.join(t, os.path.splitext(os.path.basename(path))[0] + ".pptx")
            if rc == "timeout" or not os.path.exists(out):
                res["soffice"] = {"skip": f"soffice: {rc}"}
            else:
                try:
                    from pptx import Presentation
                    pr = Presentation(out)
                    ref_slides = []
                    for s in pr.slides:
                        txt = []
                        for shp in s.shapes:
                            txt += collect_pptx_text(shp)
                        ref_slides.append(words("\n".join(txt)))
                    bad = []
                    if len(ref_slides) != len(slides):
                        bad.append(f"slide count {len(ref_slides)} vs {len(slides)}")
                    # LibreOffice materializes the presentation-wide footer/date strings on every slide: we keep them once
                    mfw = words(" ".join(t["text"] for m in d.get("masters", []) for t in m.get("texts", [])
                                         if t.get("placeholder") in ("master_footer", "master_date", "master_header", "master_slide_number")))
                    date_fields = any("date" in " ".join(hf.get("show", [])) for hf in (d.get("headers_footers") or {}).values())
                    hfw = words(" ".join(v for hf in (d.get("headers_footers") or {}).values() for k, v in hf.items() if k != "show"))
                    for i, (rs, ms) in enumerate(zip(ref_slides, slides)):
                        mw = words("\n".join(t["text"] for t in ms.get("texts", [])))
                        own_hf = words(" ".join(v for k, v in (ms.get("headers_footers") or {}).items() if k != "show"))
                        extra = hfw + own_hf + mfw + words(str(ms.get("number")))
                        rs_r = rs
                        if date_fields:  # date/time fields are rendered by LibreOffice with the conversion day
                            rs_r = Counter({w: c for w, c in rs.items() if not (w.isdigit() or w in DATE_WORDS)})
                        rr, pp = recall(rs_r, mw + extra), recall(mw, rs)
                        if rr < 0.95 or pp < 0.95:
                            bad.append(f"slide {i + 1}: recall {rr:.2f} precision {pp:.2f}")
                    res["soffice"] = {"slides": len(ref_slides), "mismatches": len(bad), "examples": bad[:6]}
                except Exception as ex:  # noqa: BLE001
                    res["soffice"] = {"skip": f"python-pptx: {type(ex).__name__}: {ex}"[:150]}
    return res


def collect_pptx_text(shp, depth=0):
    out = []
    if depth > 20:
        return out
    if getattr(shp, "has_text_frame", False) and shp.has_text_frame:
        out.append(shp.text_frame.text)
    if getattr(shp, "has_table", False) and shp.has_table:
        for r in shp.table.rows:
            for c in r.cells:
                out.append(c.text)
    if hasattr(shp, "shapes"):
        for s in shp.shapes:
            out += collect_pptx_text(s, depth + 1)
    return out


def verdict(kind, res):
    if "skip" in res:
        return None
    if kind == "xls":
        return res["mismatches"] == 0 and res.get("formulas", {}).get("mismatches", 0) == 0
    oks = []
    if kind == "doc":  # the text extractors disagree among themselves (field codes, hidden text, headers): one agreeing reference is enough
        vals = [v for v in res.values() if "recall" in v]
        if not vals:
            return None
        return any(v["recall"] >= 0.97 and v["precision"] >= 0.97 for v in vals)
    for k, v in res.items():
        if "skip" in v:
            continue
        if "mismatches" in v:
            oks.append(v["mismatches"] == 0)
        elif kind == "ppt" and k == "catppt":  # catppt misses drawing-only text: only recall is a verdict
            oks.append(v["recall"] >= 0.97)
        else:
            oks.append(v["recall"] >= 0.97 and v["precision"] >= 0.97)
    return all(oks) if oks else None


def main(paths):
    files = []
    for p in paths:
        if os.path.isdir(p):
            files += sorted(os.path.join(p, f) for f in os.listdir(p) if f.lower().endswith((".doc", ".xls", ".ppt", ".dot", ".xlt", ".pps", ".pot")))
        else:
            files.append(p)
    out, n_ok, n_bad, n_skip = [], 0, 0, 0
    for f in files:
        kind = os.path.splitext(f)[1].lower().lstrip(".")
        kind = {"dot": "doc", "xlt": "xls", "pps": "ppt", "pot": "ppt"}.get(kind, kind)
        try:
            rep = convert_file(f, Options())
        except Exception as ex:  # noqa: BLE001
            out.append({"file": f, "error": str(ex)})
            n_bad += 1
            continue
        res = {"doc": check_doc, "xls": check_xls, "ppt": check_ppt}[kind](f, rep)
        v = verdict(kind, res)
        n_ok += v is True
        n_bad += v is False
        n_skip += v is None
        out.append({"file": os.path.basename(f), "ok": v, **res})
        if v is False or "-v" in sys.argv:
            print(json.dumps(out[-1], ensure_ascii=False))
    print(f"files {len(files)}: ok {n_ok}, mismatch {n_bad}, skipped {n_skip}")
    if "--json" in sys.argv:
        json.dump(out, open(sys.argv[sys.argv.index("--json") + 1], "w"), ensure_ascii=False, indent=1)
    return n_bad


if __name__ == "__main__":
    args = [a for i, a in enumerate(sys.argv[1:], 1) if not a.startswith("-") and sys.argv[i - 1] != "--json"]
    sys.exit(1 if main(args) else 0)
