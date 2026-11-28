"""Windows Installer databases (a2t.formats.msi). Sample built by msitools' msibuild (tools/gen_msi_samples.py, embedded
LZX cabinet from tools/lzx_encode.py); reference cross-check tools/crosscheck_msi.py (msidump: every table, column type,
row and stream — also run on the real 7-Zip 24.08 and PuTTY 0.85 MSIs, 0 mismatches)."""
import os
import random
import shutil
import struct
import subprocess
import sys

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import msi as M
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = os.path.join(SAMPLES, "msi", "sample.msi")
DATA = open(P, "rb").read()


def test_sample_summary_and_properties():
    r = convert_file(P, Options())
    assert r.format_id == "msi" and not r.warnings and not r.errors
    s = r.summary
    assert s["product"] == "q0s Sample Product" and s["version"] == "1.2.3" and s["manufacturer"] == "q0s"
    assert s["product_code"] == "{11111111-2222-3333-4444-555555555555}" and s["tables"] == 10
    assert s["files"] == 2 and s["features"] == 1 and s["custom_actions"] == 2 and s["cabinets"] == 1
    assert s["template"] == "Intel;1049" and s["signed"] is False
    assert r.data["properties"]["Greeting"] == "Hello, world"


def test_tables_and_types():
    r = convert_file(P, Options())
    t = r.data["tables"]
    f = t["File"]
    assert [c["name"] for c in f["columns"]] == ["File", "Component_", "FileName", "FileSize", "Version", "Language",
                                                  "Attributes", "Sequence"]
    assert [c["type"] for c in f["columns"]] == ["s72", "s72", "l255", "i4", "S72", "S20", "I2", "i4"]
    assert f["keys"] == ["File"]
    assert t["CustomAction"]["rows"][1] == {"Action": "RunHelper", "Type": 3074, "Source": "config.ini", "Target": "--install -q"}
    assert t["Registry"]["rows"][0]["Key"] == "Software\\q0s\\Sample"
    assert t["Component"]["rows"][0]["Condition"] is None


def test_install_paths_and_cabinet_children():
    r = convert_file(P, Options())
    files = {f["file"]: f for f in r.data["files"]}
    assert files["readme.txt"]["path"] == "[ProgramFilesFolder]\\q0s Sample\\docs\\readme.txt"
    assert files["config.ini"]["path"] == "[ProgramFilesFolder]\\q0s Sample\\config.ini"
    cab = r.children[r.data["cabinets"][0]["child"]]
    assert cab.format_id == "cab" and cab.summary["compression"] == ["LZX"]
    member = cab.children[files["readme.txt"]["cabinet_child"]]
    assert member.source["msi_target_path"].endswith("docs\\readme.txt")
    assert "converts installers too" in str(member.to_json(Options()))
    logo = r.children[r.data["binary_streams"][0]["child"]]
    assert logo.format_id == "png"
    md = render(r, Options())
    assert "[ProgramFilesFolder]\\q0s Sample\\docs\\readme.txt" in md and "## CustomAction" in md


def test_stream_names():
    assert M.decode_name(M.encode_name("_StringPool", True)) == ("_StringPool", True)
    assert M.encode_name("_StringPool", True) == "\u4840\u3f3f\u4577\u446c\u3e6a\u44b2\u482f"
    for s in ("Binary.Logo", "data.cab", "a", "x_y.z9", "with space"):
        assert M.decode_name(M.encode_name(s)) == (s, False)
    assert M.decode_name("\x05SummaryInformation") == ("\x05SummaryInformation", False)


def _pool(cp, entries, long_refs=False):
    w = [cp & 0xFFFF, (cp >> 16) | (0x8000 if long_refs else 0)]
    for e in entries:
        w += list(e)
    return struct.pack(f"<{len(w)}H", *w)


def test_string_pool_codepage_long_and_empty():
    cyr = "\u041f\u0440\u0438\u0432\u0435\u0442".encode("cp1251")
    big = b"x" * 70000
    # long string: (0, high word) then (low word, refcount)
    pool = _pool(1251, [(len(cyr), 1), (0, 0), (0, 70000 >> 16), (70000 & 0xFFFF, 1)], long_refs=True)
    strings, cp, refsz, warns = M.string_pool(pool, cyr + big)
    assert cp == 1251 and refsz == 3 and not warns
    assert strings[1] == "\u041f\u0440\u0438\u0432\u0435\u0442" and strings[2] == "" and len(strings[3]) == 70000
    s2, cp2, r2, w2 = M.string_pool(_pool(65001, [(3, 1)]), "\u00e9t".encode() + b"zz")
    assert s2[1] == "\u00e9t" and r2 == 2 and w2  # 2 unused bytes reported


def test_integer_columns():
    cols = [("A", M.T_VALID | 2 | M.T_NULLABLE), ("B", M.T_VALID | 4 | M.T_NULLABLE)]
    raw = struct.pack("<HHH", 0, 0x8000 + 5, 0x8000 - 3) + struct.pack("<III", 0, 0x80000000 + 7, 0x80000000 - 9)
    rows, rest = M.read_columns(raw, 2, cols, [None])
    assert rows == [(None, None), (5, 7), (-3, -9)] and rest == 0


def test_detected_without_extension_via_cfb():
    assert convert_bytes(DATA, "noext").format_id == "msi"


def test_damaged_inputs_do_not_crash():
    rnd = random.Random(13)
    for _ in range(80):
        b = bytearray(DATA)
        for _ in range(rnd.randrange(1, 10)):
            b[rnd.randrange(512, len(b))] = rnd.getrandbits(8)
        r = convert_bytes(bytes(b), "f.msi")
        assert r is not None
    for cut in (600, 2048, 4096, 6000):
        assert convert_bytes(DATA[:cut], "t.msi") is not None


@pytest.mark.skipif(not shutil.which(os.environ.get("MSIDUMP", "msidump")), reason="msitools not installed")
def test_crosscheck_msidump():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "crosscheck_msi.py"), P], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-2000:]
