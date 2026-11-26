"""Unknown-binary analysis (carving, entropy map, hints, strings) and the .dat/.bin family converters."""
import gzip
import json
import os
import struct
import sys
import zlib

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from a2t.core import Options  # noqa: E402
from a2t.formats import binscan  # noqa: E402
from a2t.markdown import render  # noqa: E402
from a2t.registry import convert_bytes, convert_file  # noqa: E402
import gen_bin_samples as G  # noqa: E402

S = os.path.join(ROOT, "tests", "samples", "bindat")


def conv(name):
    return convert_file(os.path.join(S, name))


def test_samples_are_reproducible():
    for name, fn in [("carve_mix.bin", None), ("NTUSER.DAT", G.hive_file), ("data.win", G.gamemaker), ("game.pck", lambda: G.pck(2)),
                     ("boot.img", lambda: G.bootimg(2)), ("kernel.uimg", G.uimage), ("bundle.unity3d", G.unityfs)]:
        if fn:
            assert open(os.path.join(S, name), "rb").read() == fn(), name


def test_carve_mix_finds_every_payload_with_exact_lengths():
    data = open(os.path.join(S, "carve_mix.bin"), "rb").read()
    hits, st = binscan.carve(data)
    kinds = [h["kind"] for h in hits]
    for k in ("PNG image", "zlib stream", "gzip stream", "ELF executable", "bzip2 stream", "xz stream", "Zstandard frame",
              "RIFF container", "SQLite database", "PDF document"):
        assert k in kinds, k
    assert all(h["length_source"] == "header" for h in hits)
    png = next(h for h in hits if h["kind"] == "PNG image")
    assert data[png["end"] - 8:png["end"] - 4] == b"IEND"
    pdf = next(h for h in hits if h["kind"] == "PDF document")
    assert data[pdf["offset"]:pdf["end"]] == G.PDF
    gz = next(h for h in hits if h["kind"] == "gzip stream")
    assert gzip.decompress(data[gz["offset"]:gz["end"]]) == b"gzip member text\n" * 30


def test_carved_report_is_lossless_children_plus_gaps():
    data = open(os.path.join(S, "carve_mix.bin"), "rb").read()
    rep = convert_bytes(data, "carve_mix.bin")
    assert rep.format_id == "generic"
    carved = rep.data["carved"]
    det = {c["kind"]: c["detected"] for c in carved}
    assert det["PNG image"] == "png" and det["ELF executable"] == "elf" and det["SQLite database"] == "sqlite"
    assert det["PDF document"] == "pdf"
    # gaps + carved payloads tile the file exactly
    spans = sorted([(b.offset, b.offset + len(b)) for b in rep.unparsed if b.label.startswith("gap")] +
                   [(c["offset"], c["offset"] + c["length"]) for c in carved])
    pos = 0
    for a, b in spans:
        assert a == pos
        pos = b
    assert pos == len(data)
    zl = next(c for c in carved if c["kind"] == "zlib stream")
    assert rep.children[zl["child"]].data["text"] == "zlib payload line\n" * 40
    json.dumps(rep.to_json(Options(blob_mode="summary")))


def test_false_positives_are_rejected():
    junk = b"MZ" + bytes(100) + b"BZh9" + b"\x78\x9c\x00\x00" + b"PK\x03\x04" + bytes(40) + b"\x89PNG\r\n\x1a\n" + bytes(30) + b"RIFF\xff"
    hits, st = binscan.carve(b"\x01" + junk)
    assert hits == [] and st["rejected"] >= 5


def test_carve_budget_on_many_candidates():
    data = b"\x01" + b"\x78\x9cXX" * 10000
    hits, st = binscan.carve(data)
    assert hits == [] and "zlib stream" in st["capped_signatures"]


def test_entropy_map_classes_and_merging():
    import random
    r = random.Random(3)
    data = bytes(8192) + b"hello text block. " * 500 + bytes(r.getrandbits(8) for _ in range(16384))
    em = binscan.entropy_map(data)
    classes = [x["class"] for x in em["runs"]]
    assert classes[0] == "zero" and "text" in classes and classes[-1] == "compressed/encrypted"
    assert sum(x["length"] for x in em["runs"]) == len(data)


def test_record_size_endianness_offset_table():
    rep = conv("records.dat")
    h = rep.data["structure_hints"]
    assert h["record_size_guess"] == 24
    assert h["endianness_guess"]["guess"] == "little"
    tab = bytes(64) + b"".join(struct.pack(">I", 100 + 16 * i) for i in range(40)) + bytes(1000)
    t = binscan.structure_hints(tab)["offset_tables"]
    assert any(x["type"] == "u32be" and x["entries"] >= 38 for x in t)


def test_strings_ascii_utf16le_utf16be_with_offsets():
    data = b"\x01\x02" + "LittleEnd".encode("utf-16-le") + b"\x03" + b"\x00" + "BigEndian".encode("utf-16-be") + b"\x05ascii run here\x06"
    out, total = binscan.strings(data)
    enc = {s["encoding"]: s for s in out}
    assert enc["utf-16le"]["text"] == "LittleEnd" and enc["utf-16le"]["offset"] == 2
    assert enc["utf-16be"]["text"] == "BigEndian"
    assert enc["ascii"]["text"] == "ascii run here"


def test_media_and_com_hints():
    import math
    pcm = b"".join(struct.pack("<h", int(8000 * math.sin(i / 20))) for i in range(8192))
    assert any(m["kind"] == "raw 16-bit PCM?" for m in binscan.media_hints(pcm))
    assert any(m["kind"].startswith("raw texture") and m["width"] == 64 for m in binscan.media_hints(bytes(range(256)) * 64))
    assert any("COM" in m["kind"] for m in binscan.media_hints(b"\xb4\x09\xba\x08\x01\xcd\x21\xcd\x20$", "HELLO.COM"))


def test_regf_tree_and_values():
    rep = conv("NTUSER.DAT")
    assert rep.format_id == "regf" and not rep.errors
    assert rep.summary["checksum_ok"] and rep.summary["keys"] == 6 and rep.summary["values"] == 10
    root = rep.data["root"]
    names = [k["name"] for k in root["subkeys"]]
    assert names == ["Console", "Environment", "Software"]  # ri -> li lists
    q0e = root["subkeys"][2]["subkeys"][0]["subkeys"][0]
    assert q0e["name"] == "q0editor" and q0e["class_name"] == "Q0Class"
    v = {x["name"]: x for x in q0e["values"]}
    assert v["Theme"]["data"] == "dark.q7s" and v["Path"]["type"] == "REG_EXPAND_SZ"
    assert v["Recent"]["data"] == ["a.q1s", "b.q1s"] and v["Width"]["data"] == 1920
    assert v["BE"]["data"] == 0x01020304 and v["Big64"]["data"] == 1 << 40
    assert v["Huge"]["data"].data == bytes(i & 255 for i in range(20000))  # big data (db) segments joined
    assert v["(default)"]["data"] == "default value"
    assert any(b"deleted key remnant" in b.data for b in rep.unparsed)
    assert "q0editor" in render(rep)


def test_regf_damaged_is_partial():
    data = bytearray(open(os.path.join(S, "NTUSER.DAT"), "rb").read())
    struct.pack_into("<I", data, 36, 0x7FFFFF)  # root cell outside
    rep = convert_bytes(bytes(data), "NTUSER.DAT")
    assert rep.format_id == "regf" and rep.errors and not rep.summary["checksum_ok"]


@pytest.mark.parametrize("name,ver", [("archive.rpa", "3.0"), ("archive2.rpa", "2.0")])
def test_renpy_rpa(name, ver):
    rep = conv(name)
    assert rep.format_id == "renpy_rpa" and not rep.errors and rep.summary["version"] == ver
    m = {x["name"]: x for x in rep.data["members"]}
    assert rep.children[m["script.rpy"]["child"]].data["text"].startswith("label start:")
    assert rep.children[m["images/bg.png"]["child"]].format_id == "png"
    assert rep.children[m["audio/x.txt"]["child"]].data["text"] == "prefix-split member body"


def test_rpa_refuses_pickle_globals():
    import pickle
    evil = zlib.compress(pickle.dumps({"a": [(1, 2, b"")], "x": os.system}, protocol=2))
    data = b"RPA-2.0 %016x\n" % 25 + evil
    rep = convert_bytes(data, "evil.rpa")
    assert rep.errors and "refused" in rep.errors[0]["error"]


@pytest.mark.parametrize("name,fmt", [("game.pck", 2), ("game_v1.pck", 1)])
def test_godot_pck(name, fmt):
    rep = conv(name)
    assert rep.format_id == "godot_pck" and rep.summary["pack_format"] == fmt and rep.summary["files"] == 3
    f = rep.data["files"]
    assert [x["path"] for x in f] == ["res://project.godot", "res://icon.png", "res://scenes/main.tscn"]
    assert all(x["md5_ok"] for x in f)
    assert rep.children[1].format_id == "png"


def test_gamemaker_data_win():
    rep = conv("data.win")
    assert rep.format_id == "gamemaker_win" and not rep.errors
    assert rep.summary["game"] == "q0game" and rep.summary["filename"] == "q0game.win"
    assert rep.data["gen8"]["window"] == [1280, 720] and rep.data["gen8"]["game_id"] == 4242
    assert [s["text"] for s in rep.data["strings"]] == ["q0game", "q0game.win", "Default", "obj_player", "Hello GameMaker"]
    assert rep.children[0].format_id == "png"


def test_android_boot_images():
    rep = conv("boot.img")
    assert rep.format_id == "android_bootimg" and rep.summary["header_version"] == 2
    assert rep.data["header"]["name"] == "q0board" and rep.summary["os_version"]["patch_level"] == "2026-11"
    assert rep.summary["sections"]["kernel"] == "compressed" and rep.data["header"]["dtb_size"] == 64
    r3 = conv("boot_v3.img")
    assert r3.summary["header_version"] == 3 and r3.summary["cmdline"] == "console=ttyS0 q0=boot3"


def test_uimage():
    rep = conv("kernel.uimg")
    assert rep.summary == {"name": "q0 Linux", "os": "Linux", "arch": "ARM", "type": "kernel", "compression": "gzip",
                           "header_crc_ok": True, "data_crc_ok": True}
    assert rep.children[0].format_id == "compressed"
    m = conv("multi.uimg")
    assert m.summary["type"] == "multi-file" and len(m.children) == 2


def test_unityfs_bundle_and_serialized():
    rep = conv("bundle.unity3d")
    assert rep.format_id == "unityfs" and not rep.errors
    assert rep.summary["nodes"] == ["CAB-0123456789abcdef", "CAB-0123456789abcdef.resS"]
    assert [b["compression"] for b in rep.data["blocks"]] == [0, 2]
    cab = rep.children[0]
    assert cab.format_id == "unity_serialized" and cab.summary["unity_version"] == "2021.3.16f1"
    assert rep.children[1].data["text"].startswith("resS raw stream")
    s = conv("level0.assets")
    assert s.format_id == "unity_serialized" and s.summary["serialized_version"] == 17
