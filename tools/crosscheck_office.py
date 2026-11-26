"""Cross-check the stdlib Office converter against python-docx / openpyxl / python-pptx (if importable, e.g.
/workspace/a2t-devvenv) and LibreOffice (soffice --convert-to txt/csv). Test-time only; the converter never uses them.

  /workspace/a2t-devvenv/bin/python tools/crosscheck_office.py FILE...
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from a2t.formats import office as O  # noqa: E402
from a2t.registry import convert_file  # noqa: E402


def ours(path):
    rep = convert_file(path)
    return rep, rep.data.get("document", {})


def check_docx(path, d):
    import docx
    ref = [p.text for p in docx.Document(path).paragraphs]
    mine = [p["text"] for p in d["blocks"] if p.get("type") == "paragraph"]
    # python-docx skips sdt/ins content and drops deleted text; compare the paragraphs both see
    missing = [t for t in ref if t.strip() and t not in mine and not any(all(w in m for w in t.split()) for m in mine)]  # python-docx drops w:ins runs
    return not missing, f"{len(ref)} python-docx paragraphs, {len(missing)} not found" + (f": {missing[:3]}" if missing else "")


def check_xlsx(path, d):
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    bad = 0
    n = 0
    for sh in d["sheets"]:
        if sh.get("kind") != "worksheet":
            continue
        ws = wb[sh["name"]]
        for c in sh["cells"]:
            v = ws[c["ref"]].value
            if v is None and c.get("value") in (None, ""):
                continue
            n += 1
            mine = c.get("value")
            if hasattr(v, "isoformat"):
                ok = c.get("display", "").replace(" 00:00:00", "")[:10] == v.isoformat()[:10]
            elif isinstance(v, float) or isinstance(mine, float):
                ok = mine is not None and abs(float(v) - float(mine)) < 1e-9
            else:
                ok = str(v) == str(mine) or (isinstance(v, bool) and v == mine)
            bad += not ok
    return bad == 0, f"{n} openpyxl cells compared, {bad} differ"


def check_pptx(path, d):
    import pptx
    pr = pptx.Presentation(path)
    ref = [(s.shapes.title.text if s.shapes.title is not None else None) for s in pr.slides]
    mine = [s.get("title") for s in d["slides"]]
    return ref == mine, f"python-pptx titles {ref} vs ours {mine}"


SOFFICE_TIMEOUT = int(os.environ.get("A2T_SOFFICE_TIMEOUT", "60"))


def _kill_profile_procs(prof):
    """Kill any soffice.bin still using our profile (the soffice wrapper can leave an orphaned soffice.bin)."""
    try:
        pids = os.listdir("/proc")
    except OSError:
        return
    for pid in pids:
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            cmd = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")
        except OSError:
            continue
        if any(b"soffice" in c for c in cmd[:1]) and any(c == f"-env:UserInstallation=file://{prof}".encode() for c in cmd):
            try:
                os.kill(int(pid), signal.SIGKILL)
            except OSError:
                pass


def run_soffice(argv, prof):
    """Run soffice under coreutils `timeout` (hard cap) in its own process group, then always clean up:
    kill the whole group, kill any soffice.bin left on this profile, and drop the stale profile lock."""
    to = shutil.which("timeout")
    full = ([to, "-k", "5", str(SOFFICE_TIMEOUT)] if to else []) + argv
    proc = subprocess.Popen(full, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    rc = None
    try:
        rc = proc.wait(timeout=SOFFICE_TIMEOUT + 15)
    except subprocess.TimeoutExpired:
        rc = "timeout"
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        _kill_profile_procs(prof)
        try:
            os.unlink(os.path.join(prof, "user", ".lock"))
        except OSError:
            pass
    return "timeout" if rc in ("timeout", 124, 137) else rc


def check_soffice(path, d, kind):
    exe = shutil.which("soffice")
    if not exe or kind not in ("docx", "odt") or "--soffice" not in sys.argv:
        return None, "skipped (pass --soffice)"
    prof = os.environ.get("A2T_SOFFICE_PROFILE", "/tmp/a2t-soffice-profile")  # a reused profile avoids slow first-run setup
    with tempfile.TemporaryDirectory() as t:
        rc = run_soffice([exe, "--headless", f"-env:UserInstallation=file://{prof}", "--convert-to", "txt:Text (encoded):UTF8", "--outdir", t, path], prof)
        if rc == "timeout":
            return None, f"soffice timed out after {SOFFICE_TIMEOUT}s (killed)"
        out = os.path.join(t, os.path.splitext(os.path.basename(path))[0] + ".txt")
        if not os.path.exists(out):
            return None, "soffice produced nothing"
        ref = [l.strip() for l in open(out, encoding="utf-8-sig").read().splitlines() if l.strip()]
    mine = " ".join(p["text"] for p in O.iter_paras(d["blocks"]))
    missing = [l for l in ref if not all(w in mine for w in l.split()[:4])]
    return len(missing) <= len(ref) // 5, f"{len(ref)} soffice lines, {len(missing)} not matched" + (f": {missing[:3]}" if missing else "")


def main(paths):
    fails = 0
    for p in paths:
        rep, d = ours(p)
        k = rep.format_id
        res = []
        fn = {"docx": check_docx, "xlsx": check_xlsx, "pptx": check_pptx}.get(k)
        if fn:
            try:
                res.append((fn.__name__,) + fn(p, d))
            except ImportError as e:
                res.append((fn.__name__, None, f"skipped ({e})"))
            except Exception as e:  # noqa: BLE001  the reference library could not read the file
                res.append((fn.__name__, None, f"reference reader failed: {type(e).__name__}: {e}"))
        res.append(("soffice",) + check_soffice(p, d, k))
        for name, ok, msg in res:
            print(f"{'OK  ' if ok else 'SKIP' if ok is None else 'FAIL'} {os.path.basename(p)} {name}: {msg}")
            fails += ok is False
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main([a for a in sys.argv[1:] if a != "--soffice"]))
