"""cpio / Microsoft Cabinet / device tree / SquashFS converters, LZ4 frames, and the binscan carving signatures for
them (+ lzma-alone) - samples from tools/gen_carve_more_samples.py."""
import json
import lzma
import os
import struct
import subprocess

import pytest

from conftest import SAMPLES
from a2t import lz4frame
from a2t.core import Options, jsonable
from a2t.formats import binscan, firmware as FW
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

B = os.path.join(SAMPLES, "bindat")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEVPY = "/workspace/a2t-devvenv/bin/python"
TEXT = ("q0s firmware sample: anything2text carving test.\n" * 40).encode()


def conv(name):
    return convert_file(os.path.join(B, name), Options())


@pytest.mark.parametrize("name,variant", [("sample_newc.cpio", "newc"), ("sample_crc.cpio", "crc"), ("sample_odc.cpio", "odc")])
def test_cpio_variants(name, variant):
    r = conv(name)
    assert r.format_id == "cpio" and not r.errors and not r.warnings
    assert r.data["variant"] == variant and r.data["trailer"]
    ms = {m["name"]: m for m in r.data["members"]}
    assert list(ms) == ["etc", "etc/motd", "etc/logo.png", "etc/link", "bin/empty"]
    assert ms["etc"]["type"] == "directory" and ms["etc"]["permissions"] == "0o755"
    assert ms["etc/link"]["type"] == "symlink" and ms["etc/link"]["link_target"] == "motd"
    assert ms["etc/motd"]["size"] == len(TEXT) and ms["etc/motd"]["mtime_utc"] == "2025-11-26T09:40:00Z"
    assert r.children[ms["etc/logo.png"]["child"]].format_id == "png"
    if variant == "crc":
        assert ms["etc/motd"]["check_ok"] is True
    assert r.summary["files"] == 3 and r.summary["directories"] == 1
    render(r, Options())


def test_cpio_crc_mismatch_and_truncation():
    d = bytearray(open(os.path.join(B, "sample_crc.cpio"), "rb").read())
    i = d.find(b"q0s firmware")
    d[i] ^= 1
    r = convert_bytes(bytes(d), "x.cpio")
    assert any("crc mismatch" in w for w in r.warnings)
    r = convert_bytes(bytes(d[:700]), "x.cpio")
    assert any("TRAILER" in w for w in r.warnings) and r.format_id == "cpio"


def test_cab_stored_and_mszip():
    r = conv("sample.cab")
    assert r.format_id == "cab" and not r.errors and not r.warnings
    h = r.data["header"]
    assert h["version"] == "1.3" and h["folders"] == 2 and h["files"] == 4 and h["setID"] == 0x5132
    fo = r.data["folders"]
    assert [f["compression"] for f in fo] == ["none", "MSZIP"] and fo[1]["data_blocks"] == 3
    files = {f["name"]: f for f in r.data["files"]}
    assert files["data\\tail.txt"]["attributes"] == ["archive"] and files["data\\big.txt"]["size"] == 70000
    assert files["logo.png"]["detected"] == "png" and files["readme.txt"]["datetime"] == "2026-11-26T14:02:00"
    # the 70000-byte file spans three MSZIP blocks (window carried across blocks)
    h2, folders, fl, cfd = FW.cab_parse(open(os.path.join(B, "sample.cab"), "rb").read())
    big = FW.cab_folder_data(open(os.path.join(B, "sample.cab"), "rb").read(), folders[1], cfd, 1 << 24)
    want = b"".join(b"MSZIP window test line %05d / q0s\n" % i for i in range(2000))[:70000]
    assert big[:70000] == want and big[70000:].decode() == "Ünïcode tail ✓"
    render(r, Options())


def test_cab_damaged_folder_kept_raw():
    d = bytearray(open(os.path.join(B, "sample.cab"), "rb").read())
    i = d.find(b"CK")
    d[i + 2:i + 40] = bytes(38)
    r = convert_bytes(bytes(d), "x.cab")
    assert r.format_id == "cab" and any("MSZIP" in w for w in r.warnings)
    assert r.unparsed and "logo.png" in [f["name"] for f in r.data["files"] if "child" in f]


def test_dtb_tree_and_dts():
    r = conv("board.dtb")
    assert r.format_id == "dtb" and not r.errors and not r.warnings
    assert r.summary["model"] == "q0s Test Board" and r.summary["compatible"] == ["q0s,test-board", "q0s,generic"]
    assert r.data["memory_reservations"] == [{"address": "0x9f000000", "size": "0x100000"}]
    t = r.data["tree"]
    assert t["properties"]["#address-cells"] == ["0x1"]
    ser = t["children"][2]["children"][0]
    assert ser["name"] == "serial@1000" and ser["properties"]["reg"] == ["0x1000", "0x100"]
    assert ser["properties"]["mac"] == {"bytes": "02005e1000"} and ser["properties"]["dma-coherent"] is True
    dts = r.data["dts"]
    assert '/memreserve/ 0x9f000000 0x100000;' in dts and 'bootargs = "console=ttyS0,115200 root=/dev/mmcblk0p2";' in dts
    assert "mac = [02 00 5e 10 00];" in dts and "reg = <0x80000000 0x10000000>;" in dts
    assert "```dts" in render(r, Options())


def test_squashfs_superblock():
    r = conv("rootfs.squashfs")
    assert r.format_id == "squashfs" and not r.errors
    sb = r.data["superblock"]
    assert sb["version"] == "4.0" and sb["compression"] == "xz" and sb["block_size"] == 131072 and sb["inodes"] == 7
    assert sb["flags"] == ["duplicates", "exportable"] and sb["tables"]["fragment"] == 470 and sb["bytes_used"] == 496
    assert sb["tables"]["export"] is None and sb["tables"]["xattr_id"] is None
    assert r.data["padding_after_bytes_used"] == 4096 - 496
    # random bytes where the tables should be: warnings (no crash), raw image kept (full decoding: test_squashfs.py)
    assert r.data["tree"] == [] and r.warnings and len(r.unparsed[0]) == 496


def test_lz4_frame_file():
    r = conv("sample.lz4")
    assert r.format_id == "compressed" and r.data["container"] == "lz4" and not r.errors and not r.warnings
    f = r.data["frames"][0]
    assert f["content_checksum_ok"] is True and f["content_size"] == r.summary["decompressed_bytes"]
    data = open(os.path.join(B, "sample.lz4"), "rb").read()
    out = lz4frame.decompress(data)[0]
    assert out.startswith(TEXT) and out[len(TEXT):].startswith(b"\x89PNG")
    with pytest.raises(lz4frame.Lz4FrameError):
        lz4frame.decompress(data[:6] + bytes([data[6] ^ 0xFF]) + data[7:])   # header checksum
    assert lz4frame.xxh32(b"") == 0x02CC5D05 and lz4frame.xxh32(b"abc") == 0x32D153FF


def test_carve_more_finds_every_payload():
    r = conv("carve_more.bin")
    c = r.data["carved"]
    assert [e["kind"] for e in c] == ["Microsoft Cabinet", "cpio archive (odc)", "LZMA (lzma-alone) stream", "LZ4 frame",
                                      "Flattened device tree", "cpio archive (newc)", "SquashFS image"]
    assert all(e["length_source"] == "header" for e in c)
    assert [e["detected"] for e in c] == ["cab", "cpio", "compressed", "compressed", "dtb", "cpio", "squashfs"]
    blob = open(os.path.join(B, "carve_more.bin"), "rb").read()
    assert blob[c[0]["offset"]:c[0]["offset"] + c[0]["length"]] == open(os.path.join(B, "sample.cab"), "rb").read()
    lz = next(e for e in c if e["kind"].startswith("LZMA"))
    assert lz["decompressed_size"] == len(TEXT) * 3 and lz["size_in_header"] is None
    inner = r.children[lz["child"]]
    assert inner.data["container"] == "lzma"
    assert c[1]["members"] == 5 and c[1]["trailer"] is True
    render(r, Options())


def test_carving_rejects_noise():
    import random
    rnd = random.Random(5)
    noise = bytearray(rnd.getrandbits(8) for _ in range(200000))
    for m in (b"hsqs", b"070701", b"070707", b"MSCF\0\0\0\0", b"\x5d\0\0\x80\0", b"\x04\x22\x4d\x18", b"\xd0\x0d\xfe\xed"):
        for k in range(20):
            p = rnd.randrange(len(noise) - 200)
            noise[p:p + len(m)] = m
    hits, st = binscan.carve(bytes(noise))
    assert hits == []


@pytest.mark.parametrize("name", ["sample_newc.cpio", "sample_odc.cpio", "sample.cab", "board.dtb", "rootfs.squashfs", "sample.lz4"])
def test_truncations_and_bitflips_do_not_crash(name):
    d = open(os.path.join(B, name), "rb").read()
    for cut in list(range(0, min(len(d), 200), 7)) + list(range(200, len(d), max(1, len(d) // 40))):
        r = convert_bytes(d[:cut], name)
        json.dumps(jsonable(r.to_json(Options()), Options()), default=str)
        render(r, Options())
    import random
    rnd = random.Random(len(d))
    for _ in range(40):
        x = bytearray(d)
        for _ in range(4):
            x[rnd.randrange(len(x))] ^= 1 << rnd.randrange(8)
        render(convert_bytes(bytes(x), name), Options())


@pytest.mark.skipif(not os.path.exists(DEVPY), reason="dev venv not present")
def test_crosscheck_firmware_tool():
    r = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_firmware.py"), "--n", "12"], capture_output=True, text=True, timeout=300)
    if "No module named" in r.stderr:
        pytest.skip("cabarchive / fdt / lz4 not installed in the dev venv")
    assert r.returncode == 0 and r.stdout.strip().endswith("payloads") and "OK" in r.stdout, r.stdout + r.stderr
