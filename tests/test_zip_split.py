"""Split / spanned ZIP (Info-ZIP zip -s): opening the last part (name.zip) reads name.z01, name.z02 from the same
directory; central-directory and local-header offsets are per part; opening name.z01 reads the whole set too, and later
pieces (.z02, .zip.002, ...) get a short report pointing to the set. Sample: tests/samples/zipsplit
(tools/gen_zipsplit_samples.py); 7-Zip 25.01 extracts the same bytes."""
import json
import os
import shutil

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "zipsplit")
EXP = json.load(open(os.path.join(D, "expected.json")))


def test_split_zip_joined():
    rep = convert_file(os.path.join(D, "split.zip"), Options())
    assert rep.format_id == "zip" and not rep.warnings, rep.warnings
    assert rep.summary["split_parts"] == 3 and [p["name"] for p in rep.data["parts"]] == \
        ["split.z01", "split.z02", "split.zip (this file)"]
    got = {e["name"]: rep.children[e["child"]].source["sha256"] for e in rep.data["entries"]}
    assert got == EXP
    assert {e["name"]: e["part"] for e in rep.data["entries"]} == \
        {"words.txt": 1, "r1.bin": 1, "r2.bin": 1, "r3.bin": 2, "tail.txt": 3}
    render(rep, Options())


def test_split_zip_missing_part(tmp_path):
    shutil.copy(os.path.join(D, "split.zip"), tmp_path / "split.zip")
    shutil.copy(os.path.join(D, "split.z01"), tmp_path / "split.z01")
    rep = convert_file(str(tmp_path / "split.zip"), Options())
    assert rep.format_id == "zip" and not rep.errors
    assert any("split.z02 not found" in w for w in rep.warnings)
    exp_ok = {n for n in EXP if n not in ("r2.bin", "r3.bin")}  # r2 runs into the missing part, r3 is in it
    assert {e["name"] for e in rep.data["entries"] if "child" in e and not e.get("warnings")} == exp_ok
    bad = {e["name"]: e["warnings"] for e in rep.data["entries"] if e.get("warnings")}
    assert set(bad) == {"r2.bin", "r3.bin"} and all("CRC-32 mismatch" in w for w in bad.values())


def test_split_zip_first_part_alone(tmp_path):
    shutil.copy(os.path.join(D, "split.z01"), tmp_path / "first.zip")
    rep = convert_file(str(tmp_path / "first.zip"), Options())  # spanning marker, then local headers, no end record
    assert rep.format_id == "zip" and not rep.errors
    assert rep.data["entries"][0]["name"] == "words.txt"



def test_bogus_disk_number_without_parts_read_as_is(tmp_path):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.txt", b"hello")
    b = bytearray(buf.getvalue())
    i = b.rfind(b"PK\x05\x06")
    b[i + 4] = 1  # "number of this disk" = 1, but there is no .z01
    (tmp_path / "x.zip").write_bytes(bytes(b))
    rep = convert_file(str(tmp_path / "x.zip"), Options())
    assert rep.format_id == "zip" and "parts" not in rep.data
    assert rep.children[rep.data["entries"][0]["child"]].source["size"] == 5


def test_raw_split_joined_from_first_piece():
    rep = convert_file(os.path.join(D, "raw.zip.001"), Options())
    assert rep.format_id == "zip" and not rep.warnings, rep.warnings
    assert [p["name"] for p in rep.data["parts"]] == ["raw.zip.001 (this file)", "raw.zip.002", "raw.zip.003"]
    got = {e["name"]: rep.children[e["child"]].source["sha256"] for e in rep.data["entries"]}
    assert got == {n: EXP[n] for n in ("words.txt", "r3.bin", "tail.txt")}


def test_raw_split_missing_piece(tmp_path):
    shutil.copy(os.path.join(D, "raw.zip.001"), tmp_path / "raw.zip.001")
    shutil.copy(os.path.join(D, "raw.zip.003"), tmp_path / "raw.zip.003")
    rep = convert_file(str(tmp_path / "raw.zip.001"), Options())  # .002 missing: first piece alone, local scan
    assert rep.format_id == "zip" and not rep.errors and "parts" not in rep.data
    assert rep.data["entries"] and rep.data["entries"][0]["name"] in EXP


def test_open_from_first_part_reads_whole_set():
    rep = convert_file(os.path.join(D, "split.z01"), Options())
    assert rep.format_id == "zip" and not rep.warnings, rep.warnings
    assert rep.data["opened_from_part"] == "split.z01" and rep.summary["split_parts"] == 3
    assert [p["name"] for p in rep.data["parts"]] == ["split.z01 (this file)", "split.z02", "split.zip"]
    got = {e["name"]: rep.children[e["child"]].source["sha256"] for e in rep.data["entries"]}
    assert got == EXP


@pytest.mark.parametrize("name,num,target,first", [("split.z02", 2, "split.zip", "r3.bin"),
                                                   ("raw.zip.002", 2, "raw.zip.001", "tail.txt"),
                                                   ("raw.zip.003", 3, "raw.zip.001", None)])
def test_later_pieces_point_to_the_set(name, num, target, first):
    rep = convert_file(os.path.join(D, name), Options())
    assert rep.format_id == "zip" and not rep.warnings, rep.warnings
    s = rep.summary
    assert s["kind"] == "ZIP split part" and s["part"] == num and s["parts"] == 3 and s["whole_archive_in"] == target
    assert rep.data["raw"].data == open(os.path.join(D, name), "rb").read()  # bytes kept
    ents = rep.data["entries"]
    assert ents and s["entries_touching_part"] == len(ents)
    size = os.path.getsize(os.path.join(D, name))
    assert all(0 <= e["offset_in_part"] < size and 0 < e["bytes_in_part"] <= size for e in ents)
    assert not ents[0]["starts_in_this_part"]  # every sample piece begins inside an entry's data
    starting = [e["name"] for e in ents if e["starts_in_this_part"]]
    assert (starting[0] if starting else None) == first


def test_later_piece_without_its_set(tmp_path):
    shutil.copy(os.path.join(D, "raw.zip.002"), tmp_path / "raw.zip.002")
    rep = convert_file(str(tmp_path / "raw.zip.002"), Options())
    assert rep.format_id != "zip" or rep.summary.get("kind") != "ZIP split part"  # no first piece: not claimed
