"""Clean-room LZO1X decoder (a2t.lzo) + lzop converter (a2t.formats.lzop) + lzop carving. Samples from
tools/gen_lzop_samples.py (lzop 1.04 + a pure-Python stored-block writer); reference cross-check:
tools/crosscheck_lzo.py (liblzo2 via ctypes, python-lzo, lzop)."""
import ctypes.util
import hashlib
import json
import os
import random
import struct
import subprocess
import sys
import zlib

import pytest

from conftest import SAMPLES
from a2t import budget, lzo
from a2t.core import Options, jsonable
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "lzop")
TEXT = ("q0s lzop sample: anything2text lossless conversion test line.\n" * 40).encode()
END = b"\x11\x00\x00"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))


def conv(name):
    return convert_file(os.path.join(D, name), Options())


# ------------------------------------------------------------------ decoder, hand-made streams
def test_initial_literal_run():
    assert lzo.decompress(b"\x15abcd" + END, 100) == (b"abcd", 8)
    assert lzo.decompress_exact(b"\x12a" + END, 1) == b"a"


def test_overlapping_near_match():
    # 'a' (state 1), then 01LDDDSS L=1 -> length 4, distance 1: run of a
    assert lzo.decompress_exact(b"\x12a\x60\x00" + END, 5) == b"aaaaa"


def test_short_match_after_literals_and_long_literal_run():
    lit = bytes(range(256)) + bytes(22)
    s = b"\x13ab\x04\x00" + b"\x00\x00\x05" + lit + END     # 'ab' + 2-byte match dist 2 + 278-byte literal run
    assert lzo.decompress_exact(s, 4 + 278) == b"abab" + lit


def test_m3_with_length_extension_and_trailing_literals():
    # 'wxyz' then 001LLLLL L=0 + ext 1 -> 34 bytes at distance 4, S=2 -> 2 literals 'QR'
    s = b"\x15wxyz\x20\x01" + struct.pack("<H", (3 << 2) | 2) + b"QR" + END
    assert lzo.decompress_exact(s, 4 + 34 + 2) == (b"wxyz" * 10)[:38] + b"QR"


def test_m4_far_match():
    lit = bytes(random.Random(1).randbytes(20000))
    k = len(lit) - 3 - 15                               # 0000LLLL with state 0 is not available first: use first-byte 238 run + long run
    s = bytes([17 + 200]) + lit[:200] + b"\x00" + b"\x00" * ((len(lit) - 200 - 18) // 255)
    rest = (len(lit) - 200 - 18) % 255
    if rest == 0:
        pytest.skip("layout")
    s = bytes([17 + 200]) + lit[:200]
    # after a >=4 literal run the next 0..15 is a 3-byte match: start a far match (M4) instead, then literal run
    n = len(lit) - 200
    ext = n - 3 - 15
    s += b"\x00" if False else b""
    del k
    # simpler: two runs separated by a zero-literal M3 copy is not needed; encode the rest as M4 after the run
    full = bytes([17 + 200]) + lit[:200]
    # literal run 2 must follow a state-0 instruction: do a 2-byte..no; use M3 with S=0 copying 4 bytes at dist 1
    full += b"\x22" + struct.pack("<H", 0)               # 001LLLLL L=2 -> 4 bytes at distance 1, S=0
    z, r = divmod(n - 18, 255)
    full += b"\x00" + b"\x00" * z + bytes([r]) if r else b""
    if not r:
        pytest.skip("layout")
    full += lit[200:]
    expect = lit[:200] + lit[199:200] * 4 + lit[200:]
    dist = 16384 + 100
    full += bytes([0x10 | 3]) + struct.pack("<H", (dist - 16384) << 2) + END
    expect += bytes(expect[len(expect) - dist + i] for i in range(5))
    assert lzo.decompress_exact(full, len(expect)) == expect


def test_errors_are_lzo_errors():
    with pytest.raises(lzo.LzoError, match="empty"):
        lzo.decompress(b"", 10)
    with pytest.raises(lzo.LzoError, match="end-of-stream"):
        lzo.decompress(b"\x15abcd", 10)
    with pytest.raises(lzo.LzoError, match="before the start"):
        lzo.decompress(b"\x15abcd\x00\x00" + END, 10)       # state 4: 3-byte match at distance >= 2049
    with pytest.raises(lzo.LzoError, match="truncated"):
        lzo.decompress(b"\x20\x00", 10)                      # length extension never ends
    with pytest.raises(lzo.LzoOutputLimit) as e:
        lzo.decompress(b"\x12a\x60\x00" + END, 3)
    assert e.value.partial == b"a"
    with pytest.raises(lzo.LzoError, match="after the end"):
        lzo.decompress_exact(b"\x12a" + END + b"x", 1)
    with pytest.raises(lzo.LzoError, match="expected"):
        lzo.decompress_exact(b"\x12a" + END, 2)


def test_random_garbage_never_escapes_or_hangs():
    rnd = random.Random(7)
    for i in range(3000):
        b = rnd.randbytes(rnd.randrange(1, 300))
        try:
            out, used = lzo.decompress(b, 1 << 16)
            assert len(out) <= 1 << 16 and used <= len(b)
        except lzo.LzoError:
            pass


def test_zero_run_length_bomb_is_capped():
    # 001LLLLL with a 100 000-byte zero extension -> ~25 MB match: refused at max_out, not materialised
    s = b"\x12a\x20" + bytes(100000) + b"\x01\x00\x00" + END
    with pytest.raises(lzo.LzoOutputLimit):
        lzo.decompress(s, 1 << 20)


# ------------------------------------------------------------------ lzop converter
def test_notes_lzo1x_999():
    r = conv("notes.txt.lzo")
    assert r.format_id == "lzop" and not r.errors and not r.warnings and not r.unparsed
    h = r.data["header"]
    assert (h["version"], h["lib_version"], h["version_needed"], h["method"], h["level"]) == (
        "0x1040", "0x20a0", "0x0940", "LZO1X-999", 9)
    assert (h["name"], h["mode"], h["mtime"], h["os"]) == ("notes.txt", "0o100640", 1764150000, "Unix")
    assert h["header_checksum"]["ok"] and h["header_checksum"]["type"] == "adler32"
    assert r.data["payload_sha256"] == hashlib.sha256(TEXT).hexdigest()
    b, = r.data["members"][0]["blocks"]
    assert b["checksum_d_ok"] and not b["stored"] and b["uncompressed"] == len(TEXT)
    assert r.children[0].format_id in ("text", "plain_text") or r.children[0].source["name"] == "notes.txt"
    assert r.summary["inner_name"] == "notes.txt"


def test_big_multi_block_crc32():
    from gen_lzop_samples import big_data
    r = conv("big.bin.lzo")
    assert not r.errors and not r.warnings
    bl = r.data["members"][0]["blocks"]
    assert len(bl) == 3 and [b["uncompressed"] for b in bl] == [262144, 262144, 600000 - 2 * 262144]
    assert all(b["checksum_d_ok"] for b in bl) and "crc32_d" in bl[0]
    assert r.data["header"]["method"] == "LZO1X-1(15)" and r.data["header"]["level"] == 1
    assert r.data["payload_sha256"] == hashlib.sha256(big_data()).hexdigest()


def test_tzo_child_chain():
    r = conv("logo.tzo")
    assert not r.errors and r.summary["inner_name"] == "logo.tar"
    tar = r.children[0]
    assert tar.format_id == "tar" and {c.format_id for c in tar.children} >= {"png"}


def test_noname_header():
    r = conv("noname.lzo")
    h = r.data["header"]
    assert not r.errors and not r.warnings and h["name"] is None and "STDIN" in h["flag_names"]
    assert r.summary["inner_name"] == "noname" and (h["method"], h["level"]) == ("LZO1X-999", 7)
    assert r.data["payload_sha256"] == hashlib.sha256(TEXT[:900]).hexdigest()


def test_stored_blocks_extra_field_and_concat():
    r = conv("stored.lzo")
    assert not r.errors and not r.warnings
    h = r.data["header"]
    assert h["extra_field"] == {"length": 9, "hex": b"q0s-extra".hex(), "checksum_ok": True}
    assert [b["stored"] for b in r.data["members"][0]["blocks"]] == [True, True]
    assert r.data["payload_sha256"] == hashlib.sha256(TEXT[:1500]).hexdigest()
    r = conv("concat.lzo")
    assert not r.errors and not r.warnings and len(r.data["members"]) == 2
    assert r.data["payload_sha256"] == hashlib.sha256(b"first member\nsecond member\n").hexdigest()


def test_checksum_mismatches_warn():
    d = bytearray(open(os.path.join(D, "stored.lzo"), "rb").read())
    d[-10] ^= 1                                           # stored data byte: adler32 + crc32 of the data
    r = convert_bytes(bytes(d), "x.lzo")
    assert not r.errors and sum("mismatch" in w for w in r.warnings) == 2
    d = bytearray(open(os.path.join(D, "notes.txt.lzo"), "rb").read())
    d[20] ^= 0x40                                         # inside the header (flags / mode)
    r = convert_bytes(bytes(d), "x.lzo")
    assert any("header" in w and "mismatch" in w for w in r.warnings) or r.errors


def test_damaged_lzo_block_is_an_error_not_a_crash():
    d = bytearray(open(os.path.join(D, "notes.txt.lzo"), "rb").read())
    d[-8:-4] = b"\xff\xff\xff\xff"
    r = convert_bytes(bytes(d), "x.lzo")
    assert r.format_id == "lzop" and (r.errors or r.warnings) and r.unparsed


def test_budget_partial_payload(monkeypatch):
    monkeypatch.setattr(budget, "MAX_INFLATE_STREAM", 300000)
    r = conv("big.bin.lzo")
    assert r.stats["budget_exceeded"] and r.data["members"][0]["truncated"]
    assert r.children[0].source["size"] == 262144 and r.unparsed


@pytest.mark.parametrize("name", sorted(os.listdir(D)))
def test_truncations_and_bitflips_do_not_crash(name):
    d = open(os.path.join(D, name), "rb").read()
    step = max(1, len(d) // 40)
    for cut in list(range(0, 60, 3)) + list(range(60, len(d), step)):
        r = convert_bytes(d[:cut], name)
        assert not any("traceback" in str(e).lower() for e in r.errors), r.errors
        json.dumps(jsonable(r.to_json(Options()), Options()), default=str)
        render(r, Options())
        if cut >= 9 and r.format_id == "lzop" and sum(m.get("length", 0) for m in r.data.get("members", [])) != cut:
            assert r.warnings or r.errors
    rnd = random.Random(len(d))
    for _ in range(40 if len(d) < 10000 else 8):
        x = bytearray(d)
        for _ in range(rnd.randint(1, 6)):
            x[rnd.randrange(len(d))] = rnd.randrange(256)
        r = convert_bytes(bytes(x), name)
        assert not any("traceback" in str(e).lower() for e in r.errors), r.errors
        render(r, Options())


def test_carving_finds_lzop():
    d = open(os.path.join(D, "notes.txt.lzo"), "rb").read()
    rnd = random.Random(5)
    blob = rnd.randbytes(501) + d + rnd.randbytes(299)
    r = convert_bytes(blob, "dump.bin")
    c = [e for e in r.data["carved"] if e["kind"] == "lzop file"]
    assert [(e["offset"], e["length"], e["detected"]) for e in c] == [(501, len(d), "lzop")]
    assert r.children[c[0]["child"]].data["payload_sha256"] == hashlib.sha256(TEXT).hexdigest()


def test_carving_rejects_bad_header_checksum():
    from a2t.formats import binscan
    d = bytearray(open(os.path.join(D, "notes.txt.lzo"), "rb").read())
    d[12] ^= 1
    hits, _ = binscan.carve(b"\0" * 64 + bytes(d) + b"\0" * 64)
    assert not [h for h in hits if h["kind"] == "lzop file"]


def _liblzo():
    return ctypes.util.find_library("lzo2") or os.path.exists("/lib/x86_64-linux-gnu/liblzo2.so.2")


@pytest.mark.skipif(not _liblzo(), reason="liblzo2 (reference compressor) not installed")
def test_crosscheck_liblzo_lzop():
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "crosscheck_lzo.py"), "--quick", "--n", "60"],
                       capture_output=True, text=True, timeout=600)
    assert p.returncode == 0 and " 0 mismatches" in p.stdout, p.stdout[-2000:] + p.stderr[-2000:]


def test_uimage_lzo_payload_is_decoded():
    # U-Boot mkimage -C lzo wraps an lzop file; the payload child must be the lzop converter with the text inside
    body = open(os.path.join(D, "notes.txt.lzo"), "rb").read()
    hdr = bytearray(struct.pack(">IIIIIIIBBBB", 0x27051956, 0, 1700000000, len(body), 0x80008000, 0x80008000,
                                zlib.crc32(body), 5, 2, 2, 4) + b"q0s lzo kernel".ljust(32, b"\0"))
    hdr[4:8] = struct.pack(">I", zlib.crc32(bytes(hdr)))
    r = convert_bytes(bytes(hdr) + body, "kernel.uimg")
    assert r.format_id == "uimage" and r.summary["compression"] == "lzo" and not r.warnings
    ch = r.children[0]
    assert ch.format_id == "lzop" and ch.source["path"].endswith("!/data.lzo")
    assert ch.data["payload_sha256"] == hashlib.sha256(TEXT).hexdigest()
