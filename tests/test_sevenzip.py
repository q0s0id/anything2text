"""7-Zip (.7z) converter (a2t.formats.sevenzip). Samples from tools/gen_7z_samples.py (7-Zip 25.01); expected.json
holds the (path, size, sha256) list `7z x` produced for each. Reference cross-check: tools/crosscheck_7z.py."""
import json
import os
import random
import shutil
import struct
import subprocess
import zlib

import pytest

from conftest import SAMPLES
from a2t.core import Options, jsonable
from a2t.formats import sevenzip
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "sevenzip")
PW = "q0s-Secret"
EXPECTED = json.load(open(os.path.join(D, "expected.json")))


def conv(name, pw=(PW,)):
    return convert_file(os.path.join(D, name), Options(passwords=pw))


def listing(rep):
    out = []
    for e in rep.data["files"]:
        if e["type"] == "file" and e.get("child") is not None:
            src = rep.children[e["child"]].source
            out.append([e["name"], src["size"], src["sha256"]])
    return sorted(out)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_sample_matches_7z_extraction(name):
    rep = conv(name)
    assert rep.format_id == "7z"
    assert not rep.errors and not rep.warnings, (rep.errors, rep.warnings)
    assert listing(rep) == EXPECTED[name]
    assert all(e.get("crc_ok", True) for e in rep.data["files"])
    s = rep.summary
    assert s["files"] == 7 and s["directories"] == 5
    names = {e["name"]: e for e in rep.data["files"]}
    assert names["emptydir"]["type"] == "directory" and names["empty.txt"]["type"] == "file"
    assert names["readme.txt"]["mtime"] == "2025-11-28T09:00:00Z"
    md = render(rep, Options())
    assert "## Files" in md and "data/deep/nested/note.md" in md
    json.dumps(jsonable(rep.to_json(Options()), Options()), default=str)


def test_methods_and_coder_graph():
    assert conv("bcj2.7z").summary["methods"] == ["LZMA:64k + LZMA:64k + LZMA:96k + BCJ2"]
    f = conv("bcj2.7z").data["folders"][0]
    assert [c["method"] for c in f["coders"]][-1] == "BCJ2" and len(f["pack_streams"]) == 4
    assert f["coders"][3]["streams_in"] == 4
    assert conv("arm64.7z").summary["methods"] == ["LZMA2:1m + ARM64"] or "ARM64" in conv("arm64.7z").summary["methods"][0]
    assert "Delta" in conv("delta4.7z").summary["methods"][0]
    assert conv("delta4.7z").data["folders"][0]["coders"][-1]["props"] == {"distance": 4} or \
        {"distance": 4} in [c.get("props") for c in conv("delta4.7z").data["folders"][0]["coders"]]
    assert conv("deflate_nonsolid.7z").summary["solid"] is False
    assert conv("lzma2_solid.7z").summary["solid"] is True
    plain = conv("copy_plain_header.7z")
    assert plain.summary["header_packed"] is False and plain.summary["methods"] == ["Copy"]
    assert conv("lzma.7z").data["encoded_header"][0]["crc_ok"] is True


def test_times_and_attributes():
    rep = conv("times_attrs.7z")
    e = {x["name"]: x for x in rep.data["files"]}["readme.txt"]
    assert e["ctime"] and e["atime"] and e["mtime"] == "2025-11-28T09:00:00Z"
    assert "unix_mode" in e["attributes"] and "ARCHIVE" in e["attributes"]["flags"]
    d = {x["name"]: x for x in rep.data["files"]}["emptydir"]
    assert "DIRECTORY" in d["attributes"]["flags"]


def test_ppmd_decoded():
    rep = conv("ppmd.7z")
    assert rep.data["folders"][0]["coders"][0]["method"] == "PPMD"
    assert "error" not in rep.data["folders"][0]
    ok = [e["crc_ok"] for e in rep.data["files"] if "crc_ok" in e]
    assert len(ok) == 6 and all(ok)


def test_folder_that_fails_keeps_packed_bytes(monkeypatch):
    import a2t.ppmd7

    def broken(*a, **k):
        raise a2t.ppmd7.PpmdError("simulated")
    monkeypatch.setattr(a2t.ppmd7, "decode_7z", broken)
    rep = conv("ppmd.7z")
    assert "PPMd data error" in rep.data["folders"][0]["error"]
    undecoded = [e for e in rep.data["files"] if e.get("decoded") is False]
    assert len(undecoded) == 6
    assert any("not decoded" in (b.label or "") for b in rep.unparsed)
    # the packed bytes are kept: their total equals the folder's packed size
    assert sum(len(b.data) for b in rep.unparsed) == rep.data["folders"][0]["packed_size"]


def test_aes_password_states():
    rep = conv("aes_data.7z", ())
    assert rep.summary["password"] == "not given" and rep.summary["files"] == 7
    assert any("--password" in w for w in rep.warnings)
    rep = conv("aes_data.7z", ("wrong-one",))
    assert rep.summary["password"] == "wrong"
    assert any("wrong password" in e["error"] for e in rep.errors)
    rep = conv("aes_data.7z", ("a", "b", PW))
    assert rep.summary["password"] == "ok" and listing(rep) == EXPECTED["aes_data.7z"]
    assert rep.data["folders"][0]["coders"][0]["props"]["key_rounds"] == "2^19"


def test_aes_encrypted_header():
    rep = conv("aes_header.7z", ())
    assert rep.summary == {"container": "7z", "version": "0.4", "header_encrypted": True, "password": "not given"}
    assert rep.unparsed and not rep.errors
    rep = conv("aes_header.7z", ("nope",))
    assert rep.summary["password"] == "wrong" and rep.errors
    rep = conv("aes_header.7z", ("nope", PW))
    assert rep.summary["header_encrypted"] is True and rep.summary["password"] == "ok"
    assert listing(rep) == EXPECTED["aes_header.7z"]
    js = json.dumps(jsonable(rep.to_json(Options()), Options()), default=str)
    assert PW not in js and PW not in render(rep, Options())


def test_sniff_without_extension_and_carving():
    data = open(os.path.join(D, "lzma.7z"), "rb").read()
    assert convert_bytes(data, "noext", Options()).format_id == "7z"
    rep = convert_bytes(b"\0" * 1000 + b"JUNK" * 100 + data + b"\xff" * 300, "blob.bin", Options())
    kids = [c for c in rep.children if c.format_id == "7z"]
    assert kids and listing(kids[0]) == EXPECTED["lzma.7z"]


def test_truncated_and_trailing():
    data = open(os.path.join(D, "lzma2_solid.7z"), "rb").read()
    for cut in (10, 40, 5000, len(data) - 5):
        rep = convert_bytes(data[:cut], "t.7z", Options())
        assert rep.errors and rep.unparsed
    rep = convert_bytes(data + b"TRAILER", "t.7z", Options())
    assert any("after the 7z header" in w for w in rep.warnings)
    assert rep.unparsed[-1].data == b"TRAILER"
    assert listing(rep) == EXPECTED["lzma2_solid.7z"]


def test_crc_mismatch_detected():
    data = bytearray(open(os.path.join(D, "copy_plain_header.7z"), "rb").read())
    data[32 + 100] ^= 0x55  # inside the stored data of the first file stream
    rep = convert_bytes(bytes(data), "c.7z", Options())
    assert rep.summary.get("crc_failures") == 1
    assert sum(1 for e in rep.data["files"] if e.get("crc_ok") is False) == 1


def test_empty_archive():
    sh = struct.pack("<QQI", 0, 0, 0)
    data = sevenzip.SIG + b"\x00\x04" + struct.pack("<I", zlib.crc32(sh)) + sh
    rep = convert_bytes(data, "e.7z", Options())
    assert rep.format_id == "7z" and rep.data["empty_archive"] is True and not rep.errors and not rep.warnings


def test_number_encoding():
    for v in (0, 1, 0x7F, 0x80, 0x3FFF, 0x4000, 0x1FFFFF, 1 << 40, (1 << 64) - 1):
        n = 0
        while n < 8 and v >= (1 << (7 * (n + 1))):
            n += 1
        if n == 8:
            enc = b"\xff" + v.to_bytes(8, "little")
        else:
            hi = v >> (8 * n)
            first = (0xFF << (8 - n)) & 0xFF | hi
            enc = bytes((first,)) + (v & ((1 << (8 * n)) - 1)).to_bytes(n, "little")
        assert sevenzip._R(enc).num() == v, v


def test_fuzz_no_exceptions():
    rnd = random.Random(7)
    for name in ("bcj2.7z", "aes_header.7z", "deflate_nonsolid.7z", "times_attrs.7z"):
        data = open(os.path.join(D, name), "rb").read()
        for _ in range(25):
            b = bytearray(data)
            for _ in range(rnd.randrange(1, 5)):
                b[rnd.randrange(len(b))] = rnd.randrange(256)
            convert_bytes(bytes(b), "f.7z", Options(passwords=(PW,)))


@pytest.mark.skipif(not shutil.which("7z"), reason="7z binary not installed")
def test_crosscheck_tool_on_fresh_archive(tmp_path):
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_bytes(b"hello 7z\n" * 100)
    (src / "sub" / "b.bin").write_bytes(bytes(range(256)) * 50)
    out = tmp_path / "x.7z"
    subprocess.run(["7z", "a", "-bd", "-mx9", str(out), "."], cwd=src, check=True, stdout=subprocess.DEVNULL)
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
    import crosscheck_7z
    assert crosscheck_7z.check(str(out), []) is True


def test_multi_volume(tmp_path):
    data = open(os.path.join(D, "lzma2_solid.7z"), "rb").read()
    step = 12000
    for k, p in enumerate(range(0, len(data), step), 1):
        (tmp_path / f"v.7z.{k:03d}").write_bytes(data[p:p + step])
    rep = convert_file(str(tmp_path / "v.7z.001"), Options())
    assert rep.format_id == "7z" and not rep.errors
    assert [v["name"] for v in rep.data["volumes"]] == ["v.7z.001", "v.7z.002", "v.7z.003"]
    assert listing(rep) == EXPECTED["lzma2_solid.7z"]
    os.remove(tmp_path / "v.7z.003")
    rep = convert_file(str(tmp_path / "v.7z.001"), Options())
    assert rep.errors and "multi-volume" in rep.errors[0]["error"]
