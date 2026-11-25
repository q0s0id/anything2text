import json
import os
import subprocess
import sys

from conftest import ROOT, SAMPLES

from a2t.cli import main, truncate_md
from a2t.core import Options
from a2t.html import render_html, summary_view
from a2t.registry import convert_file

MID = os.path.join(SAMPLES, "midi", "format1_full.mid")


def run(*args):
    env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "src"))
    return subprocess.run([sys.executable, "-m", "a2t", *args], capture_output=True, text=True, env=env)


def test_list_formats_and_verbose():
    r = run("--list-formats")
    assert r.returncode == 0
    assert "midi" in r.stdout and ".mid" in r.stdout and "tempo map" in r.stdout


def test_exit_codes():
    assert run("convert", "/nonexistent/x.bin").returncode == 2
    assert run("convert", MID, "-c", "nope").returncode == 2
    assert run().returncode == 2
    assert run("convert", MID).returncode == 0


def test_summary_only(tmp_path):
    assert main(["convert", MID, "-f", "both", "--summary-only", "-o", str(tmp_path)]) == 0
    j = json.loads((tmp_path / "format1_full.mid.json").read_text())
    assert j["format"]["id"] == "midi" and j["summary"] and j["data"] == {} and j["unparsed"] == []
    md = (tmp_path / "format1_full.mid.md").read_text()
    assert "Summary" in md and "Full detail" not in md


def test_max_md_bytes(tmp_path):
    assert main(["convert", MID, "-f", "both", "--max-md-bytes", "500", "-o", str(tmp_path)]) == 0
    md = (tmp_path / "format1_full.mid.md").read_text()
    assert "TRUNCATED" in md and len(md.encode()) < 800
    full = json.loads((tmp_path / "format1_full.mid.json").read_text())
    assert full["data"]  # JSON complete
    assert truncate_md("short", 500) == "short"
    t = truncate_md("é" * 1000, 101)
    assert "TRUNCATED" in t  # no broken UTF-8


def test_html_format_and_all(tmp_path):
    assert main(["convert", MID, "-f", "all", "-o", str(tmp_path)]) == 0
    names = sorted(os.listdir(tmp_path))
    assert names == ["format1_full.mid.html", "format1_full.mid.json", "format1_full.mid.md"]


def test_progress_flag(tmp_path):
    r = run("convert", os.path.join(SAMPLES, "midi"), "-o", str(tmp_path), "--progress")
    assert "[1/" in r.stderr
    r = run("convert", os.path.join(SAMPLES, "midi"), "-o", str(tmp_path))
    assert "[1/" not in r.stderr  # stderr not a TTY


def test_html_renderer():
    rep = convert_file(MID, Options())
    h = render_html(rep)
    assert h.startswith("<!DOCTYPE html>") and "<details" in h and "Complete JSON" in h
    assert "http://" not in h and "https://" not in h and "<link" not in h and "src=" not in h
    assert "midi" in h
    rep.summary["evil"] = "<script>alert(1)</script>"
    assert "<script>alert(1)" not in render_html(rep)
    s = summary_view(rep)
    assert s.data == {} and rep.data  # original untouched
