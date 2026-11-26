"""Generate tests/samples/brotli/ (dev venv only: the ``brotli`` + ``fontTools`` packages are never runtime deps):

    /workspace/a2t-devvenv/bin/python tools/gen_brotli_samples.py [--fetch-reference]

* ``*.br`` + ``expected.json``: streams made by the reference encoder (pip ``brotli``) over text / UTF-8 Cyrillic /
  binary / random data at qualities 0..11, windows 10..24 bits and the GENERIC / TEXT / FONT modes (covers
  uncompressed meta-blocks, block switches, every context mode, dictionary words + transforms, NPOSTFIX/NDIRECT);
  ``meta_uncompressed.br`` is built by hand (metadata meta-block + uncompressed meta-block + empty last block).
* ``tiny_real.woff2``: tests/samples/fonts/tiny.ttf compressed by fontTools (real WOFF2 Brotli stream).
* ``tar_in.tar.br``: a tar inside a Brotli stream.
* ``simple_cache_br_0``: Chromium Simple Cache entry whose body has ``content-encoding: br``;
  ``cache2_br`` a Firefox cache2 entry with a Brotli body (response-head says ``Content-Encoding: br``).
* ``reference/``: small vectors from google/brotli tests/testdata (MIT licence, see reference/README) — fetched
  with ``--fetch-reference``; their expected sizes / SHA-256 are in ``reference/expected.json``.
"""
import hashlib
import io
import json
import os
import random
import struct
import sys
import tarfile
import urllib.request
import zlib

import brotli

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gen_browser_samples as GB  # noqa: E402

OUT = os.path.join(HERE, "..", "tests", "samples", "brotli")
REF = ["10x10y", "64x", "backward65536", "cp1251-utf16le", "cp852-utf8", "monkey", "quickfox", "quickfox_repeated",
       "ukkonooa", "x", "xyzzy", "zeros", "zerosukkanooa"]
REF_EXTRA = [f"empty.compressed.{i:02d}" for i in range(17)] + ["empty.compressed"] + [f"x.compressed.{i:02d}" for i in range(4)]
RAW = "https://raw.githubusercontent.com/google/brotli/master/tests/testdata/"


class BitWriter:
    def __init__(self):
        self.v, self.n = 0, 0

    def put(self, val, bits):
        self.v |= val << self.n
        self.n += bits

    def align(self):
        self.n = (self.n + 7) & ~7

    def bytes(self):
        return self.v.to_bytes((self.n + 7) // 8, "little")


def meta_uncompressed():
    """WBITS=16 | metadata block "q0s-meta" | uncompressed block | ISLAST+ISLASTEMPTY."""
    md = b"q0s-meta"
    payload = b"stored verbatim by an uncompressed meta-block\n"
    w = BitWriter()
    w.put(0, 1)                                     # WBITS 16
    w.put(0, 1); w.put(3, 2); w.put(0, 1)           # not last, MNIBBLES=0 (metadata), reserved
    w.put(1, 2); w.put(len(md) - 1, 8); w.align()   # MSKIPBYTES=1, MSKIPLEN-1
    out = w.bytes() + md
    w = BitWriter()
    w.put(0, 1); w.put(0, 2)                        # not last, MNIBBLES=4
    w.put(len(payload) - 1, 16); w.put(1, 1); w.align()  # MLEN-1, ISUNCOMPRESSED
    out += w.bytes() + payload
    w = BitWriter()
    w.put(1, 1); w.put(1, 1)                        # ISLAST, ISLASTEMPTY
    return out + w.bytes(), payload


def inputs():
    rnd = random.Random(7932)
    text = b"".join(b"line %d: the quick brown fox jumps over the lazy dog, said the q0s editor (%d)\n" % (i, i * 7 % 13)
                    for i in range(900))
    cyr = ("Привет, мир! Это тестовый текст для проверки словаря Brotli. " * 40 + "Hello World. The Time Of Day. ").encode()
    html = (b"<!DOCTYPE html><html><head><title>q0id</title><meta charset=\"utf-8\"></head><body>"
            + b"".join(b"<div class=\"item\"><a href=\"/item/%d\">Item %d</a> - the description of this page</div>\n" % (i, i) for i in range(300))
            + b"</body></html>")
    signed = b"".join(struct.pack("<h", int(3000 * __import__("math").sin(i / 9))) for i in range(12000))
    rnd_bytes = bytes(rnd.getrandbits(8) for _ in range(30000))
    skew = bytes(rnd.choice(b"aaaabbbccd\x00\x01\xff") for _ in range(60000))
    return {"text": text, "cyrillic": cyr, "html": html, "signed": signed, "random": rnd_bytes, "skew": skew}


def cases():
    I = inputs()
    c = {}
    for q in (0, 1, 2, 5, 9, 11):
        c[f"text_q{q}.br"] = (brotli.compress(I["text"], quality=q), I["text"])
    c["html_q11_text.br"] = (brotli.compress(I["html"], quality=11, mode=brotli.MODE_TEXT), I["html"])
    c["cyrillic_q11.br"] = (brotli.compress(I["cyrillic"], quality=11, mode=brotli.MODE_TEXT), I["cyrillic"])
    c["signed_q11_lgwin10.br"] = (brotli.compress(I["signed"], quality=11, lgwin=10), I["signed"])
    c["random_q5.br"] = (brotli.compress(I["random"], quality=5), I["random"])
    c["skew_q9_lgwin24.br"] = (brotli.compress(I["skew"], quality=9, lgwin=24), I["skew"])
    c["skew_q11_font.br"] = (brotli.compress(I["skew"], quality=11, mode=brotli.MODE_FONT, lgblock=16), I["skew"])
    c["rle_q11.br"] = (brotli.compress(b"\x07" * 200000, quality=11), b"\x07" * 200000)
    c["empty.br"] = (brotli.compress(b""), b"")
    c["meta_uncompressed.br"] = meta_uncompressed()
    bio = io.BytesIO()
    with tarfile.open(fileobj=bio, mode="w", format=tarfile.USTAR_FORMAT) as t:
        ti = tarfile.TarInfo("readme.txt"); ti.size = 12; ti.mtime = 0
        t.addfile(ti, io.BytesIO(b"hello q0s!\n\n"))
    c["tar_in.tar.br"] = (brotli.compress(bio.getvalue(), quality=6), bio.getvalue())
    return c


def woff2():
    from fontTools.ttLib import TTFont
    f = TTFont(os.path.join(HERE, "..", "tests", "samples", "fonts", "tiny.ttf"))
    f.flavor = "woff2"
    bio = io.BytesIO()
    f.save(bio, reorderTables=False)
    return bio.getvalue()


CSS = b"body { color: #ff8800 } /* the brotli-compressed stylesheet of q0id.com */\n" * 5


def simple_cache_br():
    key = b"1/0/_dk_https://q0id.com https://q0id.com https://q0id.com/br.css"
    hdr = struct.pack("<QIII", 0xFCFB6D1BA7725C30, 5, len(key), zlib.crc32(key)) + bytes(4)
    body = brotli.compress(CSS, quality=11, mode=brotli.MODE_TEXT)
    heads = GB.http_pickle("HTTP/1.1 200 OK", ["Content-Type:text/css", "content-encoding:br"], [GB.T0, GB.T0 + 5000, GB.T0 + 5000], extra_flags=6)
    eof1 = struct.pack("<QIII", 0xF4FA6F45970D41D8, 1, zlib.crc32(body), len(body)) + bytes(4)
    eof0 = struct.pack("<QIII", 0xF4FA6F45970D41D8, 3, zlib.crc32(heads), len(heads)) + bytes(4)
    return hdr + key + body + eof1 + heads + hashlib.sha256(key).digest() + eof0


def cache2_br():
    content = brotli.compress(b"<html><body>brotli cached q0id page</body></html>", quality=9)
    key = b"a,:https://q0id.com/br.html"
    meta = struct.pack(">I", 0xDEADBEEF) + struct.pack(">H", 0x1234)
    meta += struct.pack(">8I", 3, 2, 1732600000, 1732500000, 777, 0xFFFFFFFF, len(key), 0) + key + b"\0"
    meta += b"request-method\0GET\0response-head\0HTTP/2 200 \r\ncontent-type: text/html\r\ncontent-encoding: br\r\n\0"
    return content + meta + struct.pack(">I", len(content))


def fetch_reference():
    d = os.path.join(OUT, "reference")
    os.makedirs(d, exist_ok=True)
    exp = {}
    names = [(n + ".compressed", n) for n in REF] + [(n, n.split(".compressed")[0]) for n in REF_EXTRA]
    for comp, plain in names:
        blob = urllib.request.urlopen(RAW + comp).read()
        orig = urllib.request.urlopen(RAW + plain).read()
        assert brotli.decompress(blob) == orig, comp
        open(os.path.join(d, comp), "wb").write(blob)
        exp[comp] = {"size": len(orig), "sha256": hashlib.sha256(orig).hexdigest()}
    json.dump(exp, open(os.path.join(d, "expected.json"), "w"), indent=1, sort_keys=True)
    open(os.path.join(d, "README"), "w").write(
        "Brotli reference test vectors from https://github.com/google/brotli/tree/master/tests/testdata\n"
        "Copyright (c) 2009, 2010, 2013-2016 by the Brotli Authors. MIT License (see the brotli repository LICENSE).\n"
        "Fetched by tools/gen_brotli_samples.py --fetch-reference; expected.json holds size + SHA-256 of the originals.\n")


def main():
    os.makedirs(OUT, exist_ok=True)
    exp = {}
    for name, (blob, plain) in cases().items():
        if name != "meta_uncompressed.br":
            assert brotli.decompress(blob) == plain, name
        else:
            assert brotli.decompress(blob) == plain, name  # the reference decoder accepts the hand-built stream
        open(os.path.join(OUT, name), "wb").write(blob)
        exp[name] = {"size": len(plain), "sha256": hashlib.sha256(plain).hexdigest()}
    json.dump(exp, open(os.path.join(OUT, "expected.json"), "w"), indent=1, sort_keys=True)
    open(os.path.join(OUT, "tiny_real.woff2"), "wb").write(woff2())
    open(os.path.join(OUT, "simple_cache_br_0"), "wb").write(simple_cache_br())
    open(os.path.join(OUT, "cache2_br"), "wb").write(cache2_br())
    if "--fetch-reference" in sys.argv:
        fetch_reference()
    print("wrote", len(exp), "streams + woff2 + cache entries")


if __name__ == "__main__":
    main()
