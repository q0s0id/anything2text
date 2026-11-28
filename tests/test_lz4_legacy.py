"""LZ4 legacy frames (magic 02 21 4C 18: `lz4 -l`, Linux kernel / initramfs). Samples made by the reference lz4 CLI
(tools/gen_lz4_legacy_samples.py); payloads are compared with the generator's source text."""
import hashlib
import os
import random
import struct
import sys

from conftest import SAMPLES
from a2t import lz4frame
from a2t.core import Options
from a2t.registry import convert_bytes, convert_file

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import gen_lz4_legacy_samples as G  # noqa: E402

B = os.path.join(SAMPLES, "bindat")
SMALL = open(os.path.join(B, "legacy_small.lz4"), "rb").read()
BIG = open(os.path.join(B, "legacy_big.lz4"), "rb").read()


def test_decoder_matches_reference_cli():
    out, info, used, trunc = lz4frame.decompress_legacy(SMALL)
    assert out == G.small_text() and used == len(SMALL) and not trunc and info["blocks"] == 1
    out, info, used, trunc = lz4frame.decompress_legacy(BIG)
    assert out == G.big_text() and info["blocks"] == 2 and info["short_blocks"] == [1]
    assert lz4frame.walk_legacy(BIG) == (len(BIG), {"legacy": True, "blocks": 2, "frames": 1, "block_max_size": 8 << 20})


def test_converter_small():
    r = convert_file(os.path.join(B, "legacy_small.lz4"), Options())
    assert r.format_id == "compressed" and r.data["container"] == "lz4-legacy" and not r.warnings and not r.errors
    ch = r.children[0] if r.children else None
    txt = str(r.to_json(Options()))
    assert "line 699: anything2text keeps every byte" in txt
    assert ch is None or ch.source["path"].endswith("legacy_small")


def test_converter_big_two_blocks():
    r = convert_file(os.path.join(B, "legacy_big.lz4"), Options())
    assert r.data["container"] == "lz4-legacy" and r.data["frames"][0]["blocks"] == 2 and not r.warnings
    assert "marker for MiB 8" in str(r.to_json(Options()))


def test_concatenated_frames_and_kernel_size_word():
    d = SMALL + SMALL[:0] + lz4frame.LEGACY_MAGIC + SMALL[4:]
    out, info, used, _ = lz4frame.decompress_legacy(d)
    assert out == G.small_text() * 2 and info["frames"] == 2 and used == len(d)
    k = d + struct.pack("<I", len(out))  # arch/*/boot: lz4 legacy + LE32 uncompressed size
    r = convert_bytes(k, "initramfs.lz4")
    assert r.data["trailing_size_word"] == len(out) and not r.warnings and not r.unparsed
    r = convert_bytes(d + struct.pack("<I", 12345), "x.lz4")
    assert any("trailing size word" in w for w in r.warnings)


def test_trailing_garbage_and_truncation():
    r = convert_bytes(SMALL + b"GARBAGE-TAIL!", "g.lz4")
    assert r.data["container"] == "lz4-legacy" and any("after the LZ4 legacy stream" in w for w in r.warnings)
    assert r.unparsed and r.unparsed[0].data == b"GARBAGE-TAIL!"
    r = convert_bytes(SMALL[:len(SMALL) // 2], "t.lz4")  # the only block is cut: nothing decodable
    assert r.errors or r.warnings


def test_sniff_needs_plausible_first_block():
    assert convert_bytes(SMALL, "noext").format_id == "compressed"
    assert convert_bytes(lz4frame.LEGACY_MAGIC + b"\xff\xff\xff\xff" + bytes(40), "noext").format_id != "compressed"


def test_carving_finds_legacy_stream():
    rnd = random.Random(4)
    blob = rnd.randbytes(1000) + SMALL + rnd.randbytes(500)
    r = convert_bytes(blob, "fw.bin")
    c = [e for e in r.data["carved"] if e["kind"] == "LZ4 legacy frame"]
    assert [(e["offset"], e["length"]) for e in c] == [(1000, len(SMALL))]
    child = r.children[c[0]["child"]]
    assert "line 699" in str(child.to_json(Options()))


def test_fuzz():
    rnd = random.Random(8)
    for _ in range(150):
        b = bytearray(SMALL)
        for _ in range(rnd.randrange(1, 6)):
            b[rnd.randrange(4, len(b))] = rnd.getrandbits(8)
        try:
            lz4frame.decompress_legacy(bytes(b), max_out=1 << 20)
        except lz4frame.Lz4FrameError:
            pass
        assert convert_bytes(bytes(b), "f.lz4") is not None
