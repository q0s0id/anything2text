"""SquashFS 4 filesystem decoding (a2t.formats.squashfs_fs + the squashfs converter) - samples from
tools/gen_squashfs_samples.py (mksquashfs 4.6.1); reference cross-check: tools/crosscheck_squashfs.py."""
import json
import os
import random
import struct

import pytest

from conftest import SAMPLES
from a2t import budget
from a2t.core import Options, jsonable
from a2t.formats import squashfs_fs
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "squashfs")
TEXT = ("q0s squashfs sample: anything2text filesystem test.\n" * 30).encode()
BIG = bytes((i * 7 + i // 4096) & 0xFF for i in range(4096 * 3 + 1000))


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def tree(r):
    return {t["path"]: t for t in r.data["tree"]}


def body(r, t):
    ch = r.children[t["child"]]
    return ch


def test_full_gzip_tree():
    r = conv("full_gzip.squashfs")
    assert r.format_id == "squashfs" and not r.errors and not r.warnings and not r.unparsed
    assert r.data["compressor_options"] == {"compression_level": 6, "window_size": 15, "strategies": []}
    assert r.data["id_table"] == [0, 6, 20, 1000, 100, 65534]
    assert r.data["export_table"] == {"entries": 726, "consistent": True} and r.data["xattr_ids"] == 2
    t = tree(r)
    assert len(t) == 727 and r.summary["by_type"] == {"directory": 12, "file": 708, "symlink": 2, "fifo": 1, "socket": 1,
                                                      "char device": 2, "block device": 1}
    assert t["/"]["mode_string"] == "drwxr-xr-x" and t["/"]["nlink"] == 9
    m = t["/etc/motd"]
    assert (m["mode"], m["uid"], m["gid"], m["size"], m["mtime_utc"], m["nlink"]) == ("0o100644", 1000, 100, len(TEXT),
                                                                                     "2025-11-26T09:40:00Z", 2)
    assert m["inode_type"] == "extended file"
    assert m["xattrs"] == {"security.selinux": "system_u:object_r:etc_t:s0", "user.comment": "message of the day"}
    assert t["/etc/motd.link"]["hard_link_to"] == "/etc/motd" and t["/etc/motd.link"]["child"] == m["child"]
    assert t["/dev"]["xattrs"] == {"user.dir": "devices"} and t["/dev"]["inode_type"] == "extended directory"
    assert t["/etc/init.d/rcS"]["mode_string"] == "-rwsr-xr-x" and t["/var/empty"]["mode_string"] == "drwxrwxrwt"
    assert t["/etc/localtime"]["link_target"] == "/usr/share/zoneinfo/Europe/Warsaw"
    assert t["/bin/sh"]["link_target"] == "busybox" and t["/bin/sh"]["size"] == 7
    assert t["/dev/null"]["device"] == {"major": 1, "minor": 3} and t["/dev/null"]["type"] == "char device"
    assert t["/dev/sda"]["device"] == {"major": 8, "minor": 0} and t["/dev/sda"]["gid"] == 6
    assert t["/dev/ttyS300"]["device"] == {"major": 4, "minor": 300}       # minor > 255 (new_decode_dev split)
    assert t["/dev/initctl"]["type"] == "fifo" and t["/dev/log"]["type"] == "socket"
    assert t["/nobody"]["uid"] == 65534 and t["/var/empty/zero"]["size"] == 0 and "child" not in t["/var/empty/zero"]
    assert t["/many"]["directory_index_entries"] >= 1 and sum(p.startswith("/many/") for p in t) == 700
    assert t["/usr/share/doc/sparse.img"]["sparse_blocks"] == 2
    assert r.children[t["/usr/share/doc/logo.png"]["child"]].format_id == "png"
    md = render(r, Options())
    assert "## File tree" in md and "/usr/share/doc/big.bin" in md


def test_file_bytes_through_children(monkeypatch):
    from a2t.formats import firmware
    got = {}
    orig = firmware.convert_child

    def spy(data, name, opts):
        got[name.split("!", 1)[1]] = bytes(data)
        return orig(data, name, opts)
    monkeypatch.setattr(firmware, "convert_child", spy)
    r = conv("full_gzip.squashfs")
    assert got["/etc/motd"] == TEXT and got["/usr/share/doc/big.bin"] == BIG
    assert got["/usr/share/doc/sparse.img"] == b"head" + bytes(4096 * 3) + b"tail"
    assert got["/bin/busybox"] == b"busybox stub\n" and got["/many/entry_0300.txt"] == b"300\n"
    assert "/etc/motd.link" not in got            # hard link: converted once
    assert r.summary["files_extracted"] == len(got) == 13


@pytest.mark.parametrize("name,comp,opts", [
    ("small_xz.squashfs", "xz", {"dictionary_size": 4096, "filters": ["x86"]}),
    ("small_lzma.squashfs", "lzma", None),
    ("small_lz4.squashfs", "lz4", {"version": 1, "flags": ["hc"]}),
    ("small_zstd.squashfs", "zstd", {"compression_level": 19}),
    ("small_lzo.squashfs", "lzo", None),
    ("small_lzo999.squashfs", "lzo", {"algorithm": "lzo1x_999", "compression_level": 9}),
    ("lzo_uncompressed.squashfs", "lzo", None)])
def test_compressors(name, comp, opts):
    r = conv(name)
    assert r.summary["compression"] == comp and not r.warnings and not r.errors and not r.unparsed
    assert r.data.get("compressor_options") == opts
    t = tree(r)
    assert len(t) == 26 and r.summary["files_extracted"] == 6
    assert r.children[t["/usr/share/doc/logo.png"]["child"]].format_id == "png"
    assert r.children[t["/usr/share/doc/big.bin"]["child"]].source["size"] == len(BIG)
    assert t["/dev/ttyS300"]["device"] == {"major": 4, "minor": 300}


@pytest.mark.parametrize("name", ["small_lzo.squashfs", "small_lzo999.squashfs"])
def test_lzo_compressed_files_are_exact(name):
    import hashlib
    r = conv(name)
    t = tree(r)
    assert r.children[t["/usr/share/doc/big.bin"]["child"]].source["sha256"] == hashlib.sha256(BIG).hexdigest()
    assert r.children[t["/etc/motd"]["child"]].source["sha256"] == hashlib.sha256(TEXT).hexdigest()


def test_lzo_damaged_block_is_a_problem_not_a_crash():
    d = bytearray(open(os.path.join(D, "small_lzo.squashfs"), "rb").read())
    inot = struct.unpack_from("<Q", d, 64)[0]
    h = struct.unpack_from("<H", d, inot)[0]
    assert not h & 0x8000                                  # compressed inode metadata block
    d[inot + 2:inot + 2 + (h & 0x7FFF)] = b"\xff" * (h & 0x7FFF)
    r = convert_bytes(bytes(d), "x.squashfs")
    assert not r.errors and r.warnings and any("inode" in w or "metadata" in w for w in r.warnings)


def test_carving_finds_and_decodes_image():
    img = open(os.path.join(D, "small_zstd.squashfs"), "rb").read()
    rnd = random.Random(3)
    used = struct.unpack_from("<Q", img, 40)[0]
    blob = bytes(rnd.getrandbits(8) for _ in range(777)) + img + bytes(rnd.getrandbits(8) for _ in range(333))
    r = convert_bytes(blob, "firmware.bin")
    c = r.data["carved"]
    assert [(e["kind"], e["offset"], e["length"], e["detected"]) for e in c] == [("SquashFS image", 777, used, "squashfs")]
    ch = r.children[c[0]["child"]]
    assert ch.summary["entries"] == 26 and ch.summary["files_extracted"] == 6 and not ch.warnings


def test_mode_string():
    assert squashfs_fs.mode_string("file", 0o4755) == "-rwsr-xr-x"
    assert squashfs_fs.mode_string("directory", 0o1777) == "drwxrwxrwt"
    assert squashfs_fs.mode_string("file", 0o2644) == "-rw-r-Sr--"


def test_corrupt_directory_and_inode_give_warnings():
    d = bytearray(open(os.path.join(D, "lzo_uncompressed.squashfs"), "rb").read())   # uncompressed tables: easy to poke
    inot, dirt = struct.unpack_from("<QQ", d, 64)
    bad = bytearray(d)
    bad[dirt + 2:dirt + 14] = b"\xff" * 12            # first directory header: count 2^32 (> 256)
    r = convert_bytes(bytes(bad), "x.squashfs")
    assert not r.errors and any("directory" in w for w in r.warnings) and r.unparsed
    bad = bytearray(d)
    bad[inot + 2] = 99                                  # first inode: unknown type
    r = convert_bytes(bytes(bad), "x.squashfs")
    assert not r.errors and any("unknown inode type 99" in w for w in r.warnings)
    assert any(t.get("problem") for t in r.data["tree"])


def test_budget_limits_file_extraction(monkeypatch):
    monkeypatch.setattr(budget, "MAX_INFLATE_STREAM", 5000)
    monkeypatch.setattr(budget, "MAX_INFLATE_EXPECTED", 5000)
    r = conv("small_xz.squashfs")
    t = tree(r)
    assert "child" not in t["/usr/share/doc/big.bin"] and "budget" in t["/usr/share/doc/big.bin"]["problem"]
    assert r.stats["budget_exceeded"] and "child" in t["/usr/share/doc/logo.png"]


@pytest.mark.parametrize("name", sorted(os.listdir(D)))
def test_truncations_and_bitflips_do_not_crash(name):
    d = open(os.path.join(D, name), "rb").read()
    used = struct.unpack_from("<Q", d, 40)[0]
    for cut in list(range(0, 200, 13)) + list(range(200, used + 1, max(1, used // 25))):
        r = convert_bytes(d[:cut], name)
        assert not any("crash" in str(e).lower() or "traceback" in str(e).lower() for e in r.errors)
        json.dumps(jsonable(r.to_json(Options()), Options()), default=str)
        render(r, Options())
        if cut >= 96 and cut < used:
            assert r.warnings
    rnd = random.Random(len(d))
    for _ in range(40):
        x = bytearray(d)
        for _ in range(rnd.randint(1, 6)):
            x[rnd.randrange(used)] = rnd.randrange(256)
        r = convert_bytes(bytes(x), name)
        assert not any("crash" in str(e).lower() or "traceback" in str(e).lower() for e in r.errors)
        render(r, Options())


DEVPY = "/workspace/a2t-devvenv/bin/python"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.mark.skipif(not (os.path.exists(DEVPY) and os.path.exists("/workspace/sqfs-tools/usr/bin/mksquashfs")),
                    reason="dev venv (PySquashfsImage) / squashfs-tools not on this box")
def test_crosscheck_unsquashfs_pysquashfsimage():
    import subprocess
    p = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_squashfs.py"), "--n", "8"], capture_output=True, text=True,
                       timeout=300)
    assert p.returncode == 0 and "OK:" in p.stdout, p.stdout[-2000:] + p.stderr[-2000:]
