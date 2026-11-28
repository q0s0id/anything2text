"""Inno Setup installers (src/a2t/formats/innosetup.py via the PE converter). Samples: tools/gen_inno_samples.py
(synthetic, built from Inno Setup's record layouts); real Inno Setup 5.5.3 - 6.4.3 setups were cross-checked with
tools/crosscheck_inno.py against innoextract."""
import hashlib
import os
import random
import struct
import zlib

import pytest

from conftest import SAMPLES
from a2t.formats import innosetup as I
from a2t.markdown import render
from a2t.registry import convert_bytes


def load(name):
    with open(os.path.join(SAMPLES, "exe", name), "rb") as f:
        return f.read()


@pytest.mark.parametrize("name,version,unicode,comp,hashalg", [
    ("inno_643_lzma2.exe", "6.4.3", True, "lzma2", "sha256"),
    ("inno_550_zlib_ansi.exe", "5.5.0", False, "zlib", "sha1"),
])
def test_inno_samples(name, version, unicode, comp, hashalg):
    b = load(name)
    r = convert_bytes(b, name)
    assert r.format_id == "pe" and not r.warnings, r.warnings
    n = r.data["inno_setup"]
    assert n["setup_data_version"] == version and n["unicode"] is unicode
    assert n["setup_ldr"]["crc_ok"] and n["setup_e32"]["crc_ok"] and n["setup_e32"]["size_ok"]
    assert r.summary["overlay_bytes"] == 0 and "overlay" not in r.data
    h = n["header"]
    assert (h["app_name"], h["app_version"], h["app_publisher"], h["default_dir_name"]) == \
        ("A2T Inno Sample", "1.2.3", "q0s", "{autopf}\\A2TInno")
    assert h["compression"] == comp and h["license_text"] == "MIT-like test license\r\n"
    assert h["compiled_code"]["bytes"] == 64 and "header_block_unparsed" not in n
    assert [x["name"] for x in n["languages"]] == ["en", "ru"] and n["languages"][1]["language_name"] == "Русский"
    assert n["languages"][1]["messages"]["texts"][1] == "Вас приветствует Мастер установки"
    assert all(x["messages"]["crc_ok"] for x in n["languages"])
    assert [(m["language"], m["value"]) for m in n["custom_messages"]] == [("en", "Hello"), ("ru", "Привет от q0s")]
    assert [t["type"] for t in n["types"]] == ["default_full", "default_custom"]
    assert n["components"][0]["options"] == ["Fixed"] and n["tasks"][0]["options"] == ["Unchecked"]
    assert [f["destination"] for f in n["files"]] == ["{app}\\readme.txt", "{app}\\docs\\readme_copy.txt",
                                                     "{app}\\sub\\data.bin", "{app}\\prog.bin"]
    assert [f["location"] for f in n["files"]] == [0, 0, 1, 2] and n["files"][3]["options"] == ["IgnoreVersion"]
    assert all(f["checksum_ok"] for f in n["files"]) and all(hashalg in e for e in n["data_entries"])
    assert "CallInstructionOptimized" in n["data_entries"][2]["flags"]
    ch = {c.source.get("inno_destination"): c for c in r.children if c.source.get("inno_destination")}
    assert set(ch) == {"{app}\\readme.txt", "{app}\\sub\\data.bin", "{app}\\prog.bin"}  # shared location -> one child
    assert ch["{app}\\sub\\data.bin"].source["sha256"] == hashlib.sha256(bytes(range(256)) * 40).hexdigest()
    prog = r.children[n["files"][3]["data_child"]]
    assert prog.source["size"] == 1056
    reg = n["registry_entries"]
    assert [(x["root"], x["value_name"], x["value_type"], x["value_data"]) for x in reg] == \
        [("HKCU", "Path", "string", "{app}"), ("HKCU", "Runs", "dword", "7")]
    assert n["ini_entries"][0]["options"] == ["CreateKeyIfDoesntExist", "HasValue"]
    assert n["run_entries"][0]["options"] == ["PostInstall", "SkipIfSilent"] and n["uninstall_run_entries"][0]["run_once_id"] == "bye"
    assert n["icons"][0]["comment"] == "the sample program" and n["directories"][0]["options"] == ["UninsAlwaysUninstall"]
    assert len(n["wizard_images"]) == (1 if unicode else 2) and n["wizard_images"][0]["detected"] == "bmp"
    assert (len(n["embedded_dlls"]) == 1) is (not unicode)
    assert r.summary["inno_setup_installer"]["files"] == 4
    md = render(r)
    for s in ("## Inno Setup installer", "## Inno Setup [Files]", "Привет от q0s", "## Inno Setup [Registry]", "{app}\\prog.bin"):
        assert s in md


def test_inno_call_filter_roundtrip():
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
    import gen_inno_samples as G
    rnd = random.Random(5)
    for n in (5, 100, 70000, 200000):
        b = bytes(rnd.choice((0xE8, 0xE9, 0x00, 0xFF, 0x12, rnd.randrange(256))) for _ in range(n))
        assert I.unfilter_calls(G.encode_calls(b), True, block=0) == b
    # files are transformed in 64 KiB buffers: a CALL in the last 4 bytes of a buffer is left alone
    b = bytearray(0x10000 + 16)
    b[0xFFFD] = 0xE8
    assert I.unfilter_calls(bytes(b), True) == bytes(b)


def test_inno_damaged():
    b = load("inno_643_lzma2.exe")
    ldr = I.find_loader(b)
    s0 = ldr["setup0_offset"]
    # flipped byte inside block 1 -> chunk CRC warning, still a PE report
    bad = bytearray(b)
    bad[s0 + 64 + 9 + 4 + 50] ^= 0xFF
    r = convert_bytes(bytes(bad), "bad.exe")
    assert r.format_id == "pe" and any("chunk CRC32 mismatches" in w for w in r.warnings)
    # broken loader table CRC
    bad = bytearray(b)
    bad[ldr["offset"] + 40] ^= 1
    r = convert_bytes(bytes(bad), "bad.exe")
    assert any("offset table CRC32 mismatch" in w for w in r.warnings)
    # truncated in the middle of setup-0 / setup.e32
    for cut in (s0 + 30, s0 + 200, ldr["exe_offset"] + 20, len(b) - 3):
        r = convert_bytes(b[:cut], "cut.exe")
        assert r.format_id == "pe" and r.warnings
    # unknown setup data version: loader + ID reported, records not decoded
    bad = bytearray(b)
    bad[s0:s0 + 64] = b"Inno Setup Setup Data (9.9.9)".ljust(64, b"\0")
    r = convert_bytes(bytes(bad), "new.exe")
    assert r.data["inno_setup"]["setup_data_version"] == "9.9.9" and "files" not in r.data["inno_setup"]
    assert any("outside the decoded range" in w for w in r.warnings)
    # fuzz: random cuts and byte flips never raise
    rnd = random.Random(7)
    for _ in range(40):
        x = bytearray(b[:rnd.randrange(ldr["setup1_offset"] + 8, len(b) + 1)])
        for _ in range(rnd.randrange(1, 6)):
            p = rnd.randrange(ldr["setup1_offset"], len(x))
            x[p] = rnd.randrange(256)
        convert_bytes(bytes(x), "fuzz.exe")


def test_inno_loader_table_revision2():
    body = b"rDlPtS\xcd\xe6\xd7{\x0b*" + struct.pack("<IqqIiqqI", 2, 1000, 900, 50, 0, 800, 600, 0)
    t = I.parse_loader(body + struct.pack("<I", zlib.crc32(body)), 0)
    assert t["revision"] == 2 and t["crc_ok"] and (t["setup0_offset"], t["setup1_offset"], t["exe_offset"]) == (800, 600, 900)
    assert t["size"] == 64
