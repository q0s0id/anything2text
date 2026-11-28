"""Clean-room LZX decoder (a2t.lzx) + LZX cabinet folders. Streams come from the in-repo test encoder
(tools/lzx_encode.py), whose output is verified against libmspack's cabextract by tools/crosscheck_lzx.py (also run
here when cabextract is installed)."""
import os
import random
import shutil
import struct
import subprocess
import sys

import pytest

from conftest import SAMPLES
from a2t import lzx
from a2t.core import Options
from a2t.formats import firmware as FW
from a2t.registry import convert_bytes, convert_file

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import lzx_encode as E  # noqa: E402

TEXT = b"".join(f"LZX test line {i}: the quick brown fox jumps over the lazy dog.\n".encode() for i in range(1500))
RND = bytes(random.Random(3).getrandbits(8) for _ in range(40000))


def x86(n=60000, seed=5):
    r = random.Random(seed)
    b = bytearray()
    while len(b) < n:
        b += bytes([0x55, 0xE8]) + r.randrange(-30000, 30000).to_bytes(4, "little", signed=True) + b"\x90" * r.randrange(4)
    return bytes(b[:n])


@pytest.mark.parametrize("cfg", [
    dict(window_bits=15),
    dict(window_bits=16, kinds=("aligned",)),
    dict(window_bits=17, kinds=("verbatim", "aligned", "uncompressed"), block_size=50001),
    dict(window_bits=21, kinds=("uncompressed",), block_size=32769),
    dict(window_bits=18, kinds=("aligned", "verbatim"), block_size=7000, e8_size=1 << 20),
])
@pytest.mark.parametrize("data", [TEXT, RND, x86(), b"x", b"ab" * 40000 + b"c"], ids=["text", "random", "x86", "one", "runs"])
def test_roundtrip(cfg, data):
    comp, _, _ = E.encode(data, **cfg)
    assert lzx.decompress(comp, len(data), cfg["window_bits"]) == data


def test_e8_translation_is_undone():
    data = x86()
    comp, _, _ = E.encode(data, 16, e8_size=1 << 22)
    plain, _, _ = E.encode(data, 16)
    assert comp != plain  # the encoder really translated calls
    assert lzx.decompress(comp, len(data), 16) == data


def test_chm_style_resets():
    data = TEXT * 2
    comp, resets, frames = E.encode(data, 16, block_size=2 * E.FRAME, reset_interval=2)
    assert len(resets) > 1
    assert lzx.decompress(comp, len(data), 16, reset_interval_frames=2) == data
    # each reset span decodes on its own (fresh state), as CHM readers do
    k = 1
    a = resets[k]
    b = resets[k + 1] if k + 1 < len(resets) else len(comp)
    span = data[2 * E.FRAME:4 * E.FRAME]
    assert lzx.decompress(comp[a:b], len(span), 16) == span


def test_frame_offsets_checked():
    data = TEXT
    comp, _, frames = E.encode(data, 16)
    fo = [0] + frames
    assert lzx.decompress(comp, len(data), 16, frame_offsets=fo) == data
    with pytest.raises(lzx.LzxError, match="reset table"):
        lzx.decompress(comp, len(data), 16, frame_offsets=[0, fo[1] + 2])


def test_last_match_may_run_past_the_declared_end():
    data = b"abc" * 30000
    comp, _, _ = E.encode(data, 16)
    assert lzx.decompress(comp, 1000, 16) == data[:1000]


def test_errors():
    with pytest.raises(lzx.LzxError, match="window"):
        lzx.decompress(b"\0" * 8, 10, 14)
    with pytest.raises(lzx.LzxError):
        lzx.decompress(b"", 10, 16)
    # block type 0 is invalid: header bit 0, type 000
    with pytest.raises(lzx.LzxError, match="block type"):
        lzx.decompress(b"\0\0\0\0\0\0", 10, 16)
    comp, _, _ = E.encode(TEXT, 16)
    with pytest.raises(lzx.LzxError):
        lzx.decompress(comp[:len(comp) // 2], len(TEXT), 16)


def test_fuzz_only_lzx_errors():
    comp, _, _ = E.encode(TEXT[:20000], 16, kinds=("verbatim", "aligned", "uncompressed"), block_size=6000)
    r = random.Random(11)
    for _ in range(250):
        b = bytearray(comp)
        for _ in range(r.randrange(1, 6)):
            b[r.randrange(len(b))] = r.getrandbits(8)
        if r.random() < 0.3:
            b = b[:r.randrange(len(b))]
        try:
            out = lzx.decompress(bytes(b), 20000, 16)
            assert len(out) == 20000
        except lzx.LzxError:
            pass


def test_cab_lzx_sample():
    r = convert_file(os.path.join(SAMPLES, "chm", "sample_lzx.cab"), Options())
    assert r.format_id == "cab" and not r.warnings and not r.errors
    assert r.summary["compression"] == ["LZX"]
    f = r.data["folders"][0]
    assert f["lzx_window_bits"] == 17 and f["uncompressed_bytes"] == r.summary["total_bytes"]
    names = [x["name"] for x in r.data["files"]]
    assert names == ["readme.txt", "code.bin", "small.txt"]
    assert "LZX cabinet sample line 1499" in str(r.children[0].to_json(Options()))
    assert not r.unparsed
    assert f["checksums"] == {"verified": 4, "mismatched": 0, "absent": 0}


def test_cab_lzx_damaged_folder_kept_raw():
    d = bytearray(open(os.path.join(SAMPLES, "chm", "sample_lzx.cab"), "rb").read())
    h, folders, files, cfd = FW.cab_parse(bytes(d))
    p = folders[0]["data_offset"] + 8
    d[p + 40:p + 80] = b"\xff" * 40
    r = convert_bytes(bytes(d), "x.cab")
    assert r.format_id == "cab" and any("LZX" in w for w in r.warnings)
    assert r.unparsed
    assert r.data["folders"][0]["checksums"]["mismatched"] == 1
    assert any("checksum mismatch" in w and "first in block 0" in w for w in r.warnings)


def test_cab_checksum_function():
    assert FW.cab_checksum(b"") == 0
    assert FW.cab_checksum(b"\x01\x02\x03") == 0x010203  # tail bytes: first byte highest
    assert FW.cab_checksum(b"\x01\0\0\0\x02") == 1 ^ 2
    assert FW.cab_checksum(b"\x78\x56\x34\x12", 0xFFFFFFFF) == 0x12345678 ^ 0xFFFFFFFF
    assert FW.cab_checksum(b"\x10\x20\x30\x40\x50") == E.csum(b"\x10\x20\x30\x40\x50")


def test_cab_lzx_multiple_files_roundtrip():
    files = [("a.txt", TEXT), ("b.bin", RND[:5000]), ("c.exe", x86(40000))]
    c = E.cab(files, window_bits=19, kinds=("aligned", "uncompressed"), block_size=20000, e8_size=1 << 20)
    h, folders, fl, cfd = FW.cab_parse(c)
    body = FW.cab_folder_data(c, folders[0], cfd, 1 << 24)
    assert body == b"".join(b for _, b in files)


@pytest.mark.skipif(not shutil.which(os.environ.get("CABEXTRACT", "cabextract")), reason="cabextract not installed")
def test_crosscheck_cabextract():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "crosscheck_lzx.py"),
                        os.path.join(SAMPLES, "chm", "sample_lzx.cab")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-2000:]
