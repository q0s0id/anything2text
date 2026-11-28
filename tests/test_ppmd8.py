"""PPMd variant I rev.1 (a2t.ppmd8) in ZIP entries (method 98). Samples from tools/gen_ppmd8_samples.py (7-Zip 25.01);
expected.json = sha256 of the original files. The o16_* archives run the 1 MB model at order 16 until it runs out
of memory: restore method 0 restarts the model, method 1 cuts the context tree off."""
import json
import os
import random
import struct

import pytest

from conftest import SAMPLES
import a2t.ppmd8 as ppmd8
from a2t.core import Options
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "ppmd8")
EXP = json.load(open(os.path.join(D, "expected.json")))
NAMES = ["default.zip", "o2_1m.zip", "o16_restart.zip", "o16_cutoff.zip"]


def _entry(zpath, name):
    import zipfile
    z = zipfile.ZipFile(zpath)
    i = z.getinfo(name)
    with open(zpath, "rb") as f:
        f.seek(i.header_offset)
        h = f.read(30)
        n, e = struct.unpack_from("<HH", h, 26)
        f.seek(i.header_offset + 30 + n + e)
        return f.read(i.compress_size), i


@pytest.mark.parametrize("name", NAMES)
def test_samples(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert not rep.warnings and not rep.errors, (rep.warnings, rep.errors)
    got = {e["name"]: rep.children[e["child"]].source["sha256"] for e in rep.data["entries"]}
    assert got and all(EXP[n] == h for n, h in got.items())
    assert any(e["method"] == "ppmd" for e in rep.data["entries"])


@pytest.mark.parametrize("name,restore", [("o16_restart.zip", 0), ("o16_cutoff.zip", 1)])
def test_out_of_memory_paths(monkeypatch, name, restore):
    calls = {"_restore_model": 0, "_restart": 0, "_cut_off": 0, "_expand_text_area": 0, "_glue": 0}
    for fn in calls:
        orig = getattr(ppmd8.Ppmd8, fn)

        def wrap(self, *a, _o=orig, _n=fn):
            calls[_n] += 1
            return _o(self, *a)
        monkeypatch.setattr(ppmd8.Ppmd8, fn, wrap)
    raw, info = _entry(os.path.join(D, name), "many_words.txt")
    assert ppmd8.parse_zip_props(raw) == (16, 1 << 20, restore)
    out = ppmd8.decode_zip(raw, info.file_size)
    import hashlib
    assert hashlib.sha256(out).hexdigest() == EXP["many_words.txt"]
    assert calls["_restore_model"] >= 2 and calls["_glue"] >= 2, calls
    if restore == 0:
        assert calls["_restart"] > 2 and calls["_cut_off"] == 0, calls
    else:
        assert calls["_restart"] == 1 and calls["_cut_off"] > 1000 and calls["_expand_text_area"] >= 2, calls


def test_damaged_and_unsupported_streams_fail_cleanly():
    raw, info = _entry(os.path.join(D, "default.zip"), "words.txt")
    rnd = random.Random(5)
    for _ in range(25):
        b = bytearray(raw[:6000])
        b[rnd.randrange(2, len(b))] ^= 1 << rnd.randrange(8)
        try:
            ppmd8.decode_zip(bytes(b), 8000)
        except (ppmd8.PpmdError, ZeroDivisionError, IndexError, struct.error):
            pass
    with pytest.raises(ppmd8.PpmdError):
        ppmd8.decode_zip(b"\x05", 10)
    with pytest.raises(ppmd8.PpmdError, match="freeze"):
        ppmd8.decode_zip(bytes([0x05, 0x20]) + raw[2:], 10)          # restore method 2
    with pytest.raises(ppmd8.PpmdError, match="order"):
        ppmd8.decode_zip(bytes([0x00, 0x00]) + raw[2:], 10)          # order 1
    with pytest.raises(ppmd8.PpmdError, match="refused"):
        ppmd8.decode_zip(bytes([0xF5, 0x0F]) + raw[2:], 10, max_mem=16 << 20)
    # unknown size (streamed entry): stops at the end mark
    out = ppmd8.decode_zip(raw, 1 << 20, stop_at_end=True)
    assert len(out) == info.file_size


def test_tables():
    assert ppmd8.NS2INDX[:8] == [0, 1, 2, 3, 4, 5, 6, 6] and ppmd8.NS2INDX[259] < 64
    assert len(ppmd8.NS2INDX) == 260
