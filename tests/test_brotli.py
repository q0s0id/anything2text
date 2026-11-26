"""Pure-Python Brotli (a2t.brotli): vectors made by tools/gen_brotli_samples.py with the reference encoder, the
google/brotli reference test vectors, budget/robustness, and the .br / WOFF2 / browser-cache wiring."""
import hashlib
import json
import os
import random
import subprocess
import sys

import pytest

from conftest import SAMPLES
from a2t import brotli as B
from a2t import brotli_dict as BD
from a2t import budget
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "brotli")
R = os.path.join(D, "reference")
EXP = json.load(open(os.path.join(D, "expected.json")))
REXP = json.load(open(os.path.join(R, "expected.json")))
DEVPY = os.environ.get("A2T_DEVVENV_PYTHON", "/workspace/a2t-devvenv/bin/python")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _rd(*p):
    return open(os.path.join(*p), "rb").read()


@pytest.mark.parametrize("name", sorted(EXP))
def test_vectors_match_reference_encoder(name):
    out = B.decompress(_rd(D, name))
    assert len(out) == EXP[name]["size"] and hashlib.sha256(out).hexdigest() == EXP[name]["sha256"]


@pytest.mark.parametrize("name", sorted(REXP))
def test_google_reference_vectors(name):
    out = B.decompress(_rd(R, name))
    assert len(out) == REXP[name]["size"] and hashlib.sha256(out).hexdigest() == REXP[name]["sha256"]


def test_static_dictionary_and_tables_checked():
    import zlib
    d = BD.dictionary()
    assert len(d) == 122784 and zlib.crc32(d) == 0x5136CB04 and d[:8] == b"timedown"
    ser = b"".join(p + b"\0" + bytes([k]) + s + b"\0" for p, k, s in BD.TRANSFORMS)
    assert len(BD.TRANSFORMS) == 121 and len(ser) == 648 and zlib.crc32(ser) == 0x3D965F81
    assert [zlib.crc32(t) for t in (BD.LUT0, BD.LUT1, BD.LUT2)] == [0x8E91EFB7, 0xD01A32F4, 0x0DD7A0D6]
    assert B.DOFFSET[25] == 122784


def test_transforms():
    assert B._transform(b"hello", 0) == b"hello"
    assert B._transform(b"hello", 9) == b"Hello"           # FermentFirst
    assert B._transform(b"hello", 44) == b"HELLO"          # FermentAll
    assert B._transform(b"hello", 3) == b"ello"            # OmitFirst1
    assert B._transform(b"hello", 12) == b"hell"           # OmitLast1
    assert B._transform("привет".encode(), 9) == "Привет".encode()   # 2-byte UTF-8: second byte ^ 32
    assert B._transform("привет".encode(), 44)[:2] == "П".encode()


def test_info_metadata_and_uncompressed_blocks():
    out, used, info = B.decompress_ex(_rd(D, "meta_uncompressed.br"))
    assert out.startswith(b"stored verbatim") and used == len(_rd(D, "meta_uncompressed.br"))
    assert info["metadata"] == [b"q0s-meta"] and info["meta_blocks"] == {"compressed": 0, "uncompressed": 1, "metadata": 1, "empty_last": 1}
    assert B.window_bits(_rd(D, "skew_q9_lgwin24.br")) == 24 and B.window_bits(_rd(D, "signed_q11_lgwin10.br")) == 10
    assert B.decompress_ex(_rd(D, "cyrillic_q11.br"))[2]["dictionary_refs"] > 0


def test_output_budget_and_budget_wrapper():
    with pytest.raises(B.BrotliBudgetError) as ei:
        B.decompress(_rd(D, "rle_q11.br"), max_output=1000)
    assert ei.value.partial == b"\x07" * 1000
    r = budget.decompress_brotli(_rd(D, "rle_q11.br"), max_out=5000)
    assert r.truncated and len(r) == 5000 and not r.budget_hit
    r = budget.decompress_brotli(_rd(D, "text_q5.br") + b"TRAILER")
    assert r.eof and r.unused_data == b"TRAILER" and len(r) == EXP["text_q5.br"]["size"]


def test_damaged_streams_raise_brotli_error():
    blob = _rd(D, "text_q11.br")
    with pytest.raises(B.BrotliError, match="truncated"):
        B.decompress(blob[:len(blob) // 2])
    with pytest.raises(B.BrotliError):
        B.decompress(b"")
    with pytest.raises(B.BrotliError, match="large-window"):
        B.decompress(bytes([0x11, 0x00]))


def test_fuzz_only_brotli_errors():
    rnd = random.Random(7932)
    bases = [_rd(D, n) for n in ("text_q11.br", "html_q11_text.br", "cyrillic_q11.br", "text_q1.br", "meta_uncompressed.br")]
    for _ in range(400):
        b = bytearray(rnd.choice(bases))
        for _ in range(rnd.randint(1, 4)):
            b[rnd.randrange(len(b))] = rnd.randrange(256)
        if rnd.random() < 0.3:
            b = b[:rnd.randrange(len(b))]
        try:
            B.decompress(bytes(b), max_output=1 << 20)
        except B.BrotliError:
            pass
    for _ in range(400):
        try:
            B.decompress(bytes(rnd.getrandbits(8) for _ in range(rnd.randrange(1, 200))), max_output=1 << 20)
        except B.BrotliError:
            pass


def test_br_converter_and_tar_br():
    r = convert_file(os.path.join(D, "html_q11_text.br"))
    assert r.format_id == "compressed" and r.summary["container"] == "brotli" and not r.errors
    assert r.summary["decompressed_bytes"] == EXP["html_q11_text.br"]["size"] and r.data["window_bits"] == 22
    assert r.summary["inner_name"] == "html_q11_text" and r.children[0].format_id in ("html", "text")
    t = convert_file(os.path.join(D, "tar_in.tar.br"))
    assert t.summary["inner_format"] == "tar" and t.children[0].children
    bad = convert_bytes(b"\xff\xff\xff\xff", "junk.br")
    assert bad.errors or bad.format_id != "compressed"
    # gzip named .br still opens as gzip
    import gzip
    g = convert_bytes(gzip.compress(b"abc", mtime=0), "x.br")
    assert g.data["container"] == "gzip"


def test_br_budget_partial():
    old = budget.MAX_INFLATE_STREAM
    budget.MAX_INFLATE_STREAM = 50000
    try:
        r = convert_file(os.path.join(D, "rle_q11.br"))
    finally:
        budget.MAX_INFLATE_STREAM = old
    assert r.data["truncated"] and r.summary["decompressed_bytes"] == 50000 and r.stats.get("budget_exceeded")


def test_real_woff2_tables_decoded():
    r = convert_file(os.path.join(D, "tiny_real.woff2"))
    assert r.format_id == "font" and not r.errors and isinstance(r.data["woff2"]["brotli"], dict)
    assert not any("Brotli" in w for w in r.warnings)
    ttf = convert_file(os.path.join(SAMPLES, "fonts", "tiny.ttf"))
    for k in ("family", "glyphs", "unitsPerEm", "code_points", "kern_pairs", "blocks", "vendor"):
        assert r.summary.get(k) == ttf.summary[k], k


def test_simple_cache_br_body_decoded():
    r = convert_file(os.path.join(D, "simple_cache_br_0"))
    assert r.format_id == "chromium_simple_cache" and not r.errors
    assert r.summary["content_encoding"] == "br" and r.data["content_decoding"][0]["decoded_bytes"] == 375
    body = r.children[0]
    assert body.source["size"] == 375 and "brotli-compressed stylesheet" in json.dumps(body.data, default=str)


def test_firefox_cache2_br_body_decoded():
    r = convert_bytes(_rd(D, "cache2_br"), "cache2/entries/0123456789ABCDEF0123456789ABCDEF01234567")
    assert r.format_id == "firefox_cache2" and not r.errors
    assert r.data["content_decoding"][0]["content_encoding"] == "br"
    assert r.children[0].format_id == "html" and r.children[0].source["size"] == len(b"<html><body>brotli cached q0id page</body></html>")


def test_decode_content_chain_and_errors():
    from a2t.formats.browser import decode_content
    import zlib
    raw = b"payload " * 50
    br = _rd(D, "text_q5.br")
    out, info = decode_content(zlib.compress(raw), "deflate")
    assert out == raw and info["decoded_bytes"] == len(raw)
    out, info = decode_content(zlib.compress(raw)[2:-4], "deflate")   # raw deflate as some servers send
    assert out == raw
    out, info = decode_content(br, "identity, br")
    assert len(out) == EXP["text_q5.br"]["size"]
    out, info = decode_content(b"nope", "br")
    assert out is None and info["error"].startswith("br:")
    out, info = decode_content(b"x", "compress")
    assert out is None and "unsupported" in info["error"]


def test_crosscheck_with_brotli_package():
    if not os.path.exists(DEVPY) or subprocess.run([DEVPY, "-c", "import brotli"], capture_output=True).returncode:
        pytest.skip("dev venv with the brotli package not available")
    code = r"""
import sys, random, hashlib, json, glob, os
sys.path.insert(0, sys.argv[1])
import brotli
from a2t import brotli as B
rnd = random.Random(11)
files = sorted(glob.glob(os.path.join(sys.argv[1], 'a2t', '**', '*.py'), recursive=True))
n = 0
for i, f in enumerate(files[::3][:40]):
    d = open(f, 'rb').read()[:120000]
    if i % 4 == 0:
        d = bytes(rnd.getrandbits(8) for _ in range(rnd.randrange(0, 3000))) + d
    q = rnd.choice([0, 1, 3, 5, 7, 9, 10, 11]); lg = rnd.choice([10, 14, 16, 18, 22, 24])
    mode = rnd.choice([brotli.MODE_GENERIC, brotli.MODE_TEXT, brotli.MODE_FONT])
    c = brotli.compress(d, quality=q, lgwin=lg, mode=mode)
    assert B.decompress(c) == d, (f, q, lg, mode)
    n += 1
print(n)
"""
    p = subprocess.run([DEVPY, "-c", code, os.path.join(ROOT, "src")], capture_output=True, text=True, timeout=600)
    assert p.returncode == 0, p.stderr[-2000:]
    assert int(p.stdout.strip()) >= 20
