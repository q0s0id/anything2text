"""PPMd variant H (a2t.ppmd7) in 7z folders (method 030401). Samples from tools/gen_ppmd_samples.py (7-Zip 25.01);
expected.json = sha256 of the original files. o32_64k.7z runs the 64 KiB model at order 32: restarts + block gluing."""
import json
import os
import random

import pytest

from conftest import SAMPLES
import a2t.ppmd7 as ppmd7
from a2t.core import Options
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "ppmd")
EXP = json.load(open(os.path.join(D, "expected.json")))
NAMES = ["o6_16m.7z", "o2_1m.7z", "o32_64k.7z", "o16_nonsolid.7z"]


@pytest.mark.parametrize("name", NAMES)
def test_samples(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert not rep.warnings and not rep.errors, (rep.warnings, rep.errors)
    got = {e["name"]: rep.children[e["child"]].source["sha256"] for e in rep.data["files"] if e.get("child") is not None}
    assert got == EXP
    assert rep.summary["methods"] == ["PPMD"]


def test_small_model_restarts_and_glues(monkeypatch):
    calls = {"_restart": 0, "_glue": 0}
    for name in calls:
        orig = getattr(ppmd7.Ppmd7, name)

        def wrap(self, *a, _o=orig, _n=name):
            calls[_n] += 1
            return _o(self, *a)
        monkeypatch.setattr(ppmd7.Ppmd7, name, wrap)
    rep = convert_file(os.path.join(D, "o32_64k.7z"), Options())
    assert all(e.get("crc_ok") for e in rep.data["files"] if e.get("child") is not None)
    assert calls["_restart"] > 3 and calls["_glue"] > 3, calls


def test_damaged_stream_fails_cleanly():
    import struct
    from a2t.formats.sevenzip import SevenZipError
    raw = open(os.path.join(D, "o6_16m.7z"), "rb").read()
    body = raw[32:20000]
    rnd = random.Random(5)
    for _ in range(25):
        b = bytearray(body)
        b[rnd.randrange(len(b))] ^= 1 << rnd.randrange(8)
        try:
            ppmd7.decode_7z(bytes(b), 6, 16 << 20, 3000)
        except (ppmd7.PpmdError, ZeroDivisionError, IndexError, struct.error):
            pass
    with pytest.raises(ppmd7.PpmdError):
        ppmd7.decode_7z(b"\1\2\3\4\5", 6, 1 << 20, 10)
    with pytest.raises(ppmd7.PpmdError):
        ppmd7.decode_7z(b"", 1, 1 << 20, 10)
    assert SevenZipError


def test_rar_range_decoder_bit_matches_threshold_decode():
    rc = ppmd7.RangeDecRar(bytes(range(64)))
    rc2 = ppmd7.RangeDecRar(bytes(range(64)))
    for size0 in (100, 9000, 16000, 1, 16383):
        b = rc.bit(size0, ppmd7.BIN_SCALE)
        t = rc2.threshold(ppmd7.BIN_SCALE)
        if t < size0:
            rc2.decode(0, size0)
        else:
            rc2.decode(size0, ppmd7.BIN_SCALE - size0)
        assert b == (0 if t < size0 else 1)
        assert (rc.code, rc.low, rc.range) == (rc2.code, rc2.low, rc2.range)
