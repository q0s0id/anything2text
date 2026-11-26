"""Cross-check the .xlsb converter (src/a2t/formats/xlsb.py) against pyxlsb (cell values) and LibreOffice
(soffice --convert-to xlsx, then openpyxl for formulas + cached values, merged ranges, hyperlinks, comments,
defined names). Test-time only; the converter never uses them.

  /workspace/a2t-devvenv/bin/python tools/crosscheck_xlsb.py [--password PW] [--no-soffice] FILE...

pyxlsb reports every number as float, booleans as bool, errors as hex strings, strings as str; formulas are
not decoded by pyxlsb (cached values only). LibreOffice rewrites some formula text (function name case, _xlfn.
prefixes, whole-column refs, structured references as A1 ranges), so formula mismatches are listed for review.
"""
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from a2t.core import Options  # noqa: E402
from a2t.registry import convert_file  # noqa: E402

ERRS = {"0x0": "#NULL!", "0x7": "#DIV/0!", "0xf": "#VALUE!", "0x17": "#REF!", "0x1d": "#NAME?", "0x24": "#NUM!", "0x2a": "#N/A"}


def ours(path, password=None):
    opts = Options()
    if password:
        opts.passwords = (password,)
    rep = convert_file(path, opts)
    return rep, rep.data.get("document", {})


def same_value(mine, ref):
    if ref is None:
        return mine in (None, "")
    if isinstance(ref, bool) or isinstance(mine, bool):
        return mine == ref
    if isinstance(ref, (int, float)) and isinstance(mine, (int, float)):
        return abs(float(ref) - float(mine)) <= 1e-9 * max(1.0, abs(float(ref)))
    if hasattr(ref, "isoformat"):
        return True  # compared via display below
    return str(mine) == str(ref)


def short_cells(path, sh):
    """Positions of cells pyxlsb cannot read: short records (types 12-18), inline/rich strings (6, 62)."""
    import zipfile
    from a2t.formats.xlsb import records
    try:
        b = zipfile.ZipFile(path).read(sh["part"])
    except (KeyError, zipfile.BadZipFile, TypeError):
        return set()
    out, row, col = set(), 0, -1
    for t, dd, _ in records(b):
        if t == 0:
            row, col = int.from_bytes(dd[:4], "little"), -1
        elif 1 <= t <= 11 or t == 62:
            col = int.from_bytes(dd[:4], "little")
            if t in (6, 62):  # BrtCellSt / BrtCellRString: not read by pyxlsb either
                out.add((row, col))
        elif 12 <= t <= 18:
            col += 1
            out.add((row, col))
    return out


def check_pyxlsb(path, d):
    import pyxlsb
    n = bad = 0
    skipped_short = [0]
    diffs = []
    with pyxlsb.open_workbook(path) as wb:
        for sh in d["sheets"]:
            if sh.get("kind") != "worksheet":
                continue
            ref = {}
            with wb.get_sheet(sh["name"]) as ws:
                for row in ws.rows(sparse=True):
                    for c in row:
                        if c.v is not None:
                            ref[(c.r, c.c)] = c.v
            from a2t.formats.office import parse_ref
            mine = {parse_ref(c["ref"]): c for c in sh["cells"] if c.get("value") not in (None,)}
            for k in short_cells(path, sh):  # pyxlsb does not know the undocumented short cell records 12-18
                mine.pop(k, None)
                skipped_short[0] += 1
            for k in set(ref) | set(mine):
                rv, mc = ref.get(k), mine.get(k)
                mv = mc.get("value") if mc else None
                if isinstance(rv, str) and rv.startswith("0x") and mc and mc.get("type") == "e":
                    rv = ERRS.get(rv, rv)
                n += 1
                if not same_value(mv, rv):
                    bad += 1
                    diffs.append((sh["name"], k, mv, rv))
    sk = f", {skipped_short[0]} short/inline-string cells skipped (pyxlsb ignores those records)" if skipped_short[0] else ""
    return bad == 0, f"pyxlsb: {n} cells compared, {bad} differ{sk}" + (f": {diffs[:5]}" if diffs else "")


def norm_formula(f):
    import re
    f = (f or "").lstrip("=").replace("_xlfn.", "").replace("_xlws.", "").replace(" ", "")
    return re.sub(r"\$?([A-Z]{1,3})\$?1:\$?\1?\$?1048576", r"\1:\1", f).upper()


def check_soffice(path, d, tmp):
    import openpyxl
    from a2t.formats.office import parse_ref
    r = subprocess.run(["soffice", "--headless", "--convert-to", "xlsx", "--outdir", tmp, path], capture_output=True, timeout=180)
    out = os.path.join(tmp, os.path.splitext(os.path.basename(path))[0] + ".xlsx")
    if not os.path.exists(out):
        return None, "LibreOffice could not convert: " + r.stderr.decode(errors="replace")[-200:]
    wbf = openpyxl.load_workbook(out)
    wbv = openpyxl.load_workbook(out, data_only=True)
    nf = badf = nv = badv = 0
    msgs = []
    for sh in d["sheets"]:
        if sh.get("kind") != "worksheet" or sh["name"] not in wbf.sheetnames:
            continue
        wf, wv = wbf[sh["name"]], wbv[sh["name"]]
        for c in sh["cells"]:
            fr = wf[c["ref"]].value
            if isinstance(fr, str) and fr.startswith("=") and c.get("type") in ("s", "inlineStr") and c.get("value") == fr:
                pass  # LibreOffice turns text cells that start with "=" into formulas
            elif isinstance(fr, str) and fr.startswith("=") and not c.get("formula") and c.get("type") in ("b", "e"):
                pass  # LibreOffice writes literal booleans/errors as =TRUE() / =#N/A
            elif isinstance(fr, str) and fr.startswith("="):
                nf += 1
                if norm_formula(fr) != norm_formula(c.get("formula")) and not c.get("array_from"):
                    badf += 1
                    msgs.append(f"{sh['name']}!{c['ref']}: ours ={c.get('formula')} LO {fr}")
            elif c.get("formula") and not c.get("array_from") and fr is not None and type(fr).__name__ == "ArrayFormula":
                nf += 1
                if norm_formula(fr.text) != norm_formula(c["formula"]):
                    badf += 1
                    msgs.append(f"{sh['name']}!{c['ref']}: ours {{={c['formula']}}} LO {{{fr.text}}}")
            v = wv[c["ref"]].value
            if v is None and c.get("value") in (None, ""):
                continue
            nv += 1
            if hasattr(v, "total_seconds"):
                ok = isinstance(c.get("value"), (int, float)) and abs(v.total_seconds() / 86400 - c["value"]) < 1e-5
            elif hasattr(v, "isoformat"):
                ok = (c.get("display") or "")[:10] == v.isoformat()[:10] or (c.get("display") or "")[-8:] == v.isoformat()[-8:]
            else:
                ok = same_value(c.get("value"), v)
            if not ok:
                badv += 1
                msgs.append(f"{sh['name']}!{c['ref']}: value ours {c.get('value')!r} LO {v!r}")
        lo_merged = sorted(str(m) for m in wf.merged_cells.ranges)
        if sorted(sh.get("merged", [])) != lo_merged:
            msgs.append(f"{sh['name']}: merged ours {sh.get('merged')} LO {lo_merged}")
            badv += 1
        lo_comments = sorted(c.coordinate for row in wf.iter_rows() for c in row if c.comment)
        my_comments = sorted(c["ref"] for c in sh.get("comments", []))
        if lo_comments != my_comments:
            msgs.append(f"{sh['name']}: comments ours {my_comments} LO {lo_comments}")
            badv += 1
        lo_links = sorted(c.coordinate for row in wf.iter_rows() for c in row if c.hyperlink)
        my_links = sorted(h["ref"] for h in sh.get("hyperlinks", []))
        if lo_links != my_links:
            msgs.append(f"{sh['name']}: hyperlinks ours {my_links} LO {lo_links}")
            badv += 1
    return badf == 0 and badv == 0, f"LibreOffice: {nf} formulas ({badf} differ), {nv} values ({badv} differ)" + ("".join("\n    " + m for m in msgs[:12]))


def main(argv):
    password = None
    soffice = shutil.which("soffice") is not None
    files = []
    it = iter(argv)
    for a in it:
        if a == "--password":
            password = next(it)
        elif a == "--no-soffice":
            soffice = False
        else:
            files.append(a)
    ok_all = True
    with tempfile.TemporaryDirectory() as tmp:
        for f in files:
            rep, d = ours(f, password)
            if rep.format_id != "xlsb":
                print(f"{f}: not decoded as xlsb ({rep.format_id}) {rep.warnings[:2]}")
                ok_all = False
                continue
            res = []
            if not rep.source.get("encrypted_container"):
                try:
                    res.append(check_pyxlsb(f, d))
                except Exception as ex:  # reference library failure is reported, not fatal
                    res.append((None, f"pyxlsb failed: {ex}"))
                if soffice:
                    res.append(check_soffice(f, d, tmp))
            cells = sum(len(s.get("cells", [])) for s in d["sheets"])
            fl = sum(1 for s in d["sheets"] for c in s.get("cells", []) if c.get("formula"))
            ok = all(r[0] is not False for r in res)
            ok_all &= ok
            print(f"{'ok ' if ok else 'BAD'} {os.path.basename(f)}: {cells} cells, {fl} formulas, {d.get('formulas_not_decompiled', 0)} not decompiled; "
                  + "; ".join(r[1] for r in res))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
