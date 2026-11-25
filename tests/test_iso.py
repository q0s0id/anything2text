import os
import random
import struct

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import iso9660
from a2t.markdown import render
from a2t.registry import convert_bytes, pick

D = os.path.join(SAMPLES, "iso")


def load(n):
    with open(os.path.join(D, n), "rb") as f:
        return f.read()


def files_of(rep):
    return {f["path"]: f for f in rep.data["files"]}


def test_plain_iso_tree_and_children():
    rep = convert_bytes(load("plain.iso"), "plain.iso")
    assert rep.format_id == "iso9660" and not rep.errors and not rep.warnings
    s = rep.summary
    assert (s["volume_id"], s["system_id"], s["publisher_id"], s["application_id"]) == ("A2T_PLAIN", "LINUX", "ANYTHING2TEXT", "GEN_ISO_SAMPLE")
    assert s["files"] == 3 and s["directories"] == 3 and s["extensions"] == [] and s["image_bytes_expected"] == len(load("plain.iso"))
    f = files_of(rep)
    assert set(f) == {"/README.TXT", "/DOCS/DATA.JSO", "/DOCS/SUB/DEEP.TXT"}
    assert f["/DOCS/DATA.JSO"]["detected"] == "json" and f["/README.TXT"]["iso_name"] == "README.TXT;1"
    child = rep.children[f["/README.TXT"]["child"]]
    assert child.source["path"].endswith("!/README.TXT") and child.source["size"] == 18
    pt = rep.data["path_tables"]
    assert [x["name"] for x in pt["type_l_path_table"]] == ["/", "DOCS", "SUB"]
    assert [(x["extent"], x["parent"]) for x in pt["type_l_path_table"]] == [(x["extent"], x["parent"]) for x in pt["type_m_path_table"]]
    vds = [v["type_name"] for v in rep.data["volume_descriptors"]]
    assert vds == ["primary", "terminator"]
    assert all(not u.data.strip(b"\0") for u in rep.unparsed)  # everything else explained
    md = render(rep, Options())
    assert "/DOCS/SUB/DEEP.TXT" in md and "Volume descriptors" in md


def test_rich_iso_rock_ridge_joliet_eltorito():
    rep = convert_bytes(load("rich.iso"), "rich.iso")
    assert rep.format_id == "iso9660" and not rep.errors and not rep.warnings
    assert rep.summary["extensions"] == ["Rock Ridge", "Joliet level 3", "El Torito"]
    f = files_of(rep)
    long = f["/a very long file name for rock ridge.txt"]
    assert long["joliet_path"] == "/a very long file name for joliet.txt" and long["mode"] == "100444" and long["iso_name"].startswith("LONGNAME")
    assert f["/link.txt"]["symlink"] == "a very long file name for rock ridge.txt" and f["/link.txt"]["mode"].startswith("120")
    deep = "/level1/level2/level3/level4/level5/level6/level7/level8/level9/bottom.txt"
    assert deep in f and f[deep]["joliet_path"] == deep  # RR relocation (CL/RE) followed
    assert {"times"} <= set(long) and "modified" in long["times"]
    det = {p: x.get("detected") for p, x in f.items()}
    assert det["/media/icon.png"] == "png" and det["/media/tune.mid"] == "midi" and det["/archive.zip"] == "zip" and det["/config.json"] == "json"
    z = rep.children[f["/archive.zip"]["child"]]
    assert z.children and z.children[0].source["path"].endswith("archive.zip!/inner/readme.txt")
    assert rep.data["rock_ridge"]["extensions"][0]["id"] == "RRIP_1991A"
    bt = rep.data["el_torito"]
    assert bt["validation"]["checksum_ok"] and bt["validation"]["key_ok"] and bt["validation"]["platform"] == "80x86"
    e = bt["entries"][0]
    assert e["bootable"] and e["media"] == "no emulation" and e["sector_count"] == 4 and e["file"] == "/boot.img"
    assert f["/boot.cat"]["el_torito_boot_catalog"]
    jd = {x["path"] for x in rep.data["joliet"]["directories"]}
    assert "/level1/level2/level3/level4/level5/level6/level7/level8/level9" in jd
    assert all(not u.data.strip(b"\0") for u in rep.unparsed)


def test_multi_extent_file_joined():
    d = bytearray(load("plain.iso"))
    r = iso9660.parse_iso(bytes(d))
    sub = next(x for x in r["dirs"] if x["path"] == "/DOCS/SUB")
    deep = next(x for x in r["files"] if x["path"] == "/DOCS/SUB/DEEP.TXT")
    readme = next(x for x in r["files"] if x["path"] == "/README.TXT")
    p = deep["record_offset"]
    ln = d[p]
    rec = bytearray(d[p:p + ln])
    second = bytearray(rec)
    struct.pack_into("<I", second, 2, readme["extent"]); struct.pack_into(">I", second, 6, readme["extent"])
    struct.pack_into("<I", second, 10, 18); struct.pack_into(">I", second, 14, 18)
    d[p + 25] |= 0x80  # first part: multi-extent flag
    d[p + ln:p + 2 * ln] = second
    assert p + 2 * ln < sub["extent"] * 2048 + 2048
    rep = convert_bytes(bytes(d), "x.iso")
    f = files_of(rep)["/DOCS/SUB/DEEP.TXT"]
    assert f["multi_extent"] and f["size"] == 10 + 18 and len(f["extents"]) == 2
    assert rep.children[f["child"]].source["size"] == 28


def test_raw_2352_sector_image():
    cooked = load("plain.iso")
    sync = b"\x00" + b"\xff" * 10 + b"\x00"
    raw = b"".join(sync + bytes([0, 2, i % 75, 1]) + cooked[i * 2048:(i + 1) * 2048] + bytes(288) for i in range(len(cooked) // 2048))
    assert pick(raw, "game.bin").id == "iso9660"
    rep = convert_bytes(raw, "game.bin")
    assert rep.format_id == "iso9660" and rep.summary["raw_sector_mode"] == 1 and rep.summary["files"] == 3
    assert any("raw 2352-byte" in w for w in rep.warnings)


def test_udf_bridge_decoded():
    rep = convert_bytes(load("udf_bridge.iso"), "u.iso")
    assert rep.format_id == "iso9660" and not rep.warnings and rep.summary["extensions"] == ["UDF"]
    u = rep.data["udf"]
    assert [x["id"] for x in u["recognition_sequence"]] in (["BEA01", "NSR02", "TEA01"], ["BEA01", "NSR03", "TEA01"]) and u["anchor"]["sector"] == 256
    assert u["logical_volume"]["domain_id"] == "*OSTA UDF Compliant" and u["file_set"]["file_set_id"] == "A2T_UDF"
    assert all(x["checksum_ok"] and x["crc_ok"] for x in u["descriptors"])
    f = u["files"][0]
    assert f["path"] == "/hello.txt" and f["size"] == 16 and f["iso9660_path"] == "/HELLO.TXT" and f["permissions"] == "r--r--r--"
    assert files_of(rep)["/HELLO.TXT"]["size"] == 16 and len(rep.children) == 1  # converted once
    assert all(not x.data.strip(b"\0") for x in rep.unparsed)


def pure_udf():
    d = bytearray(load("udf_bridge.iso"))
    seq = [bytes(d[k * 2048:(k + 1) * 2048]) for k in (18, 19, 20)]
    for i, k in enumerate((16, 17, 18)):
        d[k * 2048:(k + 1) * 2048] = seq[i]
    d[19 * 2048:21 * 2048] = bytes(4096)
    return bytes(d)


def test_udf_only_image():
    d = pure_udf()
    assert pick(d, "movie.iso").id == "udf"
    rep = convert_bytes(d, "movie.iso")
    assert rep.format_id == "udf" and not rep.errors and not rep.warnings
    assert rep.summary["volume_id"] == "A2T_UDF" and rep.summary["files"] == 1 and rep.summary["partitions"] == 1
    assert rep.children[0].source["path"] == "movie.iso!/hello.txt" and rep.children[0].source["size"] == 16
    # damage: broken anchor -> error with raw bytes; corrupted descriptors -> warnings, no crash
    bad = bytearray(d)
    bad[256 * 2048:256 * 2048 + 16] = bytes(16)
    bad[-2048:] = bytes(2048)
    r = convert_bytes(bytes(bad), "movie.iso")
    assert r.format_id == "udf" and r.errors and r.data["raw"].data == bytes(bad)
    rnd = random.Random(3)
    for _ in range(80):
        b = bytearray(d)
        for _ in range(rnd.randint(1, 12)):
            b[rnd.randrange(32 * 2048, len(b))] = rnd.randrange(256)
        r = convert_bytes(bytes(b), "movie.iso")
        assert r.format_id == "udf"
        r.to_json(Options(blob_mode="summary"))


def test_truncation_corruption_and_detection():
    d = load("rich.iso")
    for cut in (16 * 2048 + 10, 17 * 2048, 20 * 2048, len(d) // 2, len(d) - 2048):
        rep = convert_bytes(d[:cut], "x.iso")
        assert rep.format_id == "iso9660"
        if rep.errors:
            assert rep.data["raw"].data == d[:cut]
        else:
            assert any("truncated" in w or "past the end" in w or "terminator" in w for w in rep.warnings)
    rnd = random.Random(5)
    for _ in range(60):
        b = bytearray(d)
        for _ in range(rnd.randint(1, 20)):
            i = rnd.randrange(16 * 2048, 30 * 2048)
            b[i] = rnd.randrange(256)
        rep = convert_bytes(bytes(b), "x.iso")
        assert rep.format_id == "iso9660"
        rep.to_json(Options(blob_mode="summary"))
    assert pick(load("plain.iso"), "noext").id == "iso9660"
    assert pick(bytes(40000), "disk.img").id != "iso9660"
    assert pick(b"CD001" * 10, "x.iso").id != "iso9660"
