"""Pure-Python zstd (a2t.zstd): vectors made by tools/gen_zstd_samples.py with the reference zstandard module."""
import hashlib
import io
import json
import os
import random
import struct
import tarfile
import zlib

import pytest

from conftest import SAMPLES
from a2t import zstd as Z
from a2t.registry import convert_bytes

D = os.path.join(SAMPLES, "zstd")
EXP = json.load(open(os.path.join(D, "expected.json")))


@pytest.mark.parametrize("name", sorted(EXP))
def test_vectors_match_reference(name):
    out = Z.decompress(open(os.path.join(D, name), "rb").read())
    assert len(out) == EXP[name]["size"] and hashlib.sha256(out).hexdigest() == EXP[name]["sha256"]


def test_xxh64_known_values():
    assert Z.xxh64(b"") == 0xEF46DB3751D8E999
    assert Z.xxh64(b"a") == 0xD24EC4F1A98C6E5B
    assert Z.xxh64(b"abc") == 0x44BC2CF5AD770999
    assert Z.xxh64(b"Nobody inspects the spammish repetition") == 0xFBCEA83C8A378BF1


def test_checksum_mismatch_detected():
    blob = bytearray(open(os.path.join(D, "text_l19_ck.zst"), "rb").read())
    blob[-1] ^= 1
    with pytest.raises(Z.ZstdError, match="checksum"):
        Z.decompress(bytes(blob))
    assert len(Z.decompress(bytes(blob), verify_checksum=False)) == EXP["text_l19_ck.zst"]["size"]


def test_seek_table_and_frames():
    fr = Z.frames(open(os.path.join(D, "blender_seekable.zst"), "rb").read())
    assert [f["type"] for f in fr] == ["zstd", "zstd", "zstd", "skippable"]
    st = fr[-1]["seek_table"]
    assert st["frames"] == 3 and [e["decompressed"] for e in st["entries"]] == [60000, 70000, 5000]


def test_output_budget():
    with pytest.raises(Z.ZstdBudgetError) as ei:
        Z.decompress(open(os.path.join(D, "rle.zst"), "rb").read(), max_output=1000)
    assert ei.value.partial == b"\x07" * 1000


def test_fuzz_only_zstd_errors():
    rnd = random.Random(5)
    base = open(os.path.join(D, "text_l19_ck.zst"), "rb").read()
    for _ in range(150):
        b = bytearray(base)
        for _ in range(rnd.randint(1, 4)):
            b[rnd.randrange(len(b))] = rnd.randrange(256)
        if rnd.random() < 0.3:
            b = b[:rnd.randrange(len(b))]
        try:
            Z.decompress(bytes(b), max_output=1 << 22)
        except Z.ZstdError:
            pass


def test_zst_converter_and_tar_zst():
    txt = open(os.path.join(D, "text_l1.zst"), "rb").read()
    r = convert_bytes(txt, "notes.txt.zst")
    assert r.summary["container"] == "zstd" and r.summary["decompressed_bytes"] == EXP["text_l1.zst"]["size"]
    assert r.summary["inner_name"] == "notes.txt"
    # tar.zst: store a tar inside a single raw zstd block (frame built by hand)
    bio = io.BytesIO()
    with tarfile.open(fileobj=bio, mode="w") as t:
        ti = tarfile.TarInfo("a.txt"); ti.size = 3
        t.addfile(ti, io.BytesIO(b"hi\n"))
    tar = bio.getvalue()
    frame = Z.MAGIC_BYTES + bytes([0xA0]) + struct.pack("<I", len(tar)) + struct.pack("<I", (len(tar) << 3) | 1)[:3] + tar
    r = convert_bytes(frame, "x.tar.zst")
    assert r.summary["inner_format"] == "tar"


def test_zip_method_93():
    payload = open(os.path.join(D, "text_l1.zst"), "rb").read()
    plain = Z.decompress(payload)
    name = b"t.txt"
    crc = zlib.crc32(plain) & 0xFFFFFFFF
    lh = struct.pack("<IHHHHHIIIHH", 0x04034B50, 63, 0, 93, 0, 0, crc, len(payload), len(plain), len(name), 0) + name
    cd = struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 63, 63, 0, 93, 0, 0, crc, len(payload), len(plain), len(name),
                     0, 0, 0, 0, 0, 0) + name
    body = lh + payload
    eocd = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, 1, 1, len(cd), len(body), 0)
    r = convert_bytes(body + cd + eocd, "z.zip")
    txt = json.dumps(r.to_json() if hasattr(r, "to_json") else r.summary, default=str)
    assert "unsupported compression" not in txt
    assert r.children and r.children[0].format_id and "93" not in str(r.warnings)
    assert any(str(EXP["text_l1.zst"]["size"]) in json.dumps(c.summary, default=str) or c.data for c in r.children)
