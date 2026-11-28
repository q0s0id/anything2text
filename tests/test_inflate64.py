"""Deflate64 (a2t.inflate64) in ZIP (method 9) and 7z (040109). Samples from tools/gen_deflate64_samples.py
(7-Zip 25.01) exercise distances > 32 KiB; length code 285 (16 extra bits) is covered by a hand-built stream. expected.json = sha256 of the original files."""
import json
import os
import random
import zlib

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.inflate64 import Inflate64Error, inflate64
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "deflate64")
EXP = json.load(open(os.path.join(D, "expected.json")))


@pytest.mark.parametrize("name", ["d64.zip", "d64.7z"])
def test_samples(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert not rep.warnings and not rep.errors, (rep.warnings, rep.errors)
    key = "entries" if name.endswith(".zip") else "files"
    got = {e["name"]: rep.children[e["child"]].source["sha256"] for e in rep.data[key] if e.get("child") is not None}
    assert got == EXP
    if name.endswith(".zip"):
        assert {e["method"] for e in rep.data["entries"]} == {"deflate64"}
    else:
        assert rep.summary["methods"] == ["Deflate64"]


def test_plain_deflate_streams_without_code_285():
    rnd = random.Random(2)
    for level, strategy in ((0, zlib.Z_DEFAULT_STRATEGY), (6, zlib.Z_HUFFMAN_ONLY), (1, zlib.Z_FIXED)):
        d = bytes(rnd.randrange(8) for _ in range(50000))
        c = zlib.compressobj(level, zlib.DEFLATED, -15, 9, strategy)
        assert inflate64(c.compress(d) + c.flush()) == d


def test_damaged_streams_raise_cleanly():
    raw = open(os.path.join(D, "d64.zip"), "rb").read()
    rnd = random.Random(9)
    for _ in range(60):
        b = bytearray(raw[60:2000])
        b[rnd.randrange(len(b))] ^= 1 << rnd.randrange(8)
        try:
            inflate64(bytes(b), 200000)
        except Inflate64Error:
            pass
    with pytest.raises(Inflate64Error):
        inflate64(b"\x07")  # reserved block type


def _fixed_block(items):
    """Hand-build one final fixed-Huffman block. items: ('lit', byte) | ('len', code, extra, nbits) | ('dist', code,
    extra, nbits) | ('end',)."""
    bits = []

    def put(v, n, msb=False):
        bits.extend(((v >> (n - 1 - i)) & 1) for i in range(n)) if msb else bits.extend(((v >> i) & 1) for i in range(n))

    put(1, 1)
    put(1, 2)
    for it in items:
        if it[0] == "lit":
            b = it[1]
            put(0x30 + b, 8, True) if b < 144 else put(0x190 + b - 144, 9, True)
        elif it[0] == "end":
            put(0, 7, True)
        elif it[0] == "len":
            code = it[1]
            put(code - 256, 7, True) if code < 280 else put(0xC0 + code - 280, 8, True)
            put(it[2], it[3])
        else:
            put(it[1], 5, True)
            put(it[2], it[3])
    bits += [0] * (-len(bits) % 8)
    return bytes(sum(bits[i + k] << k for k in range(8)) for i in range(0, len(bits), 8))


def test_length_code_285_has_16_extra_bits():
    # 'A', then a match of length 3 + 997 = 1000 at distance 1, then 'B'
    s = _fixed_block([("lit", 65), ("len", 285, 997, 16), ("dist", 0, 0, 0), ("lit", 66), ("end",)])
    assert inflate64(s) == b"A" * 1001 + b"B"
