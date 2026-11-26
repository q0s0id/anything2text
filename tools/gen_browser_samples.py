#!/usr/bin/env python3
"""Generate browser profile/cache samples (dev tool; deterministic) -> tests/samples/browser/

* sessionstore.jsonlz4      mozLz4 with literals + back-references (overlapping match)
* search.json.mozlz4        mozLz4, literal-only block
* Local State, Preferences  Chrome JSON without extension
* chromium_cache/index      blockfile index v3.0 (table_len 256, 2 used buckets)
* chromium_cache/data_1     256-byte entry block file with 2 EntryStores (URLs)
* chromium_cache/data_0     rankings block file (36-byte blocks)
* chromium_cache/data_2     1K block file holding the two HttpResponseInfo pickles (stream 0)
* chromium_cache/f_000005   external body file (PNG) referenced by entry 1 stream 1
* simple_cache/0123456789abcdef_0  Simple Cache entry v5 (key, body stream, header stream, EOFs with key SHA-256)
* cache2/entries/<SHA1>     Firefox cache2 entry (gzip content + metadata incl. response-head)
"""
import gzip
import hashlib
import json
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "browser")


def lz4_literals(data):
    n = len(data)
    out = bytes([min(n, 15) << 4])
    if n >= 15:
        r = n - 15
        while r >= 255:
            out += b"\xff"
            r -= 255
        out += bytes([r])
    return out + data


def lz4_seq(lit, off, mlen):
    ml = mlen - 4
    tok = (min(len(lit), 15) << 4) | min(ml, 15)
    out = bytes([tok])
    if len(lit) >= 15:
        r = len(lit) - 15
        while r >= 255:
            out += b"\xff"
            r -= 255
        out += bytes([r])
    out += lit + struct.pack("<H", off)
    if ml >= 15:
        r = ml - 15
        while r >= 255:
            out += b"\xff"
            r -= 255
        out += bytes([r])
    return out


def session():
    head = b'{"version":["sessionrestore",1],"windows":[{"tabs":[{"url":"https://q0id.com/"},'
    # second tab repeats '{"url":"https://q0id.com/' (26 bytes back... compute) + 'editor"}'
    rep = b'{"url":"https://q0id.com/'
    off = len(head) - head.rfind(rep)
    tail = b'editor"},{"title":"' + b"=" * 3 + b'"}]}]}'
    blk = lz4_seq(head, off, len(rep)) + lz4_seq(tail[:19] + b"=", 1, 4) + lz4_literals(tail[20 + 2 - 0:])
    out = head + rep + tail[:19] + b"=" + b"====" + tail[22:]
    return b"mozLz40\0" + struct.pack("<I", len(out)) + blk, out


def search():
    js = json.dumps({"version": 6, "engines": [{"_name": "DuckDuckGo", "_loadPath": "[app]ddg"}],
                     "metaData": {"current": "DuckDuckGo"}}).encode()
    return b"mozLz40\0" + struct.pack("<I", len(js)) + lz4_literals(js)


def ca(file_type, file_no, start, blocks=1):
    return 0x80000000 | (file_type << 28) | ((blocks - 1) << 24) | (file_no << 16) | start


T0 = 13_350_000_000_000_000  # Chromium base::Time (µs since 1601) ~ 2024


def index():
    table_len = 256
    h = struct.pack("<IIiiiiIiiiQq", 0xC103CAC3, 0x30000, 2, 0, 1, 0, 0, table_len, 0, 0, T0, 4096) + bytes(200)
    lru = struct.pack("<2ii5i5I5IIii7i", 0, 0, 1, 2, 0, 0, 0, 0, ca(1, 0, 0), 0, 0, 0, 0, ca(1, 0, 1), 0, 0, 0, 0, 0, 0, 0, *([0] * 7))
    tab = [0] * table_len
    tab[17] = ca(2, 1, 0)
    tab[200] = ca(2, 1, 1)
    return h + lru + struct.pack(f"<{table_len}I", *tab)


def block_header(entry_size, this_file, used, max_entries):
    bm = bytearray(2028 * 4)
    for u in used:
        bm[u // 8] |= 1 << (u % 8)
    return struct.pack("<IIhhiii4i4ii5i", 0xC104CAC3, 0x30000, this_file, 0, entry_size, len(used), max_entries,
                       0, 0, 0, max_entries - len(used), 0, 0, 0, 0, 0, 0, 0, 0, 0, 0) + bytes(bm)


def entry_store(key, sizes, addrs, t):
    k = key.encode()
    f = struct.pack("<IIIiiiQiI4i4II4iI", zlib.crc32(k), 0, ca(1, 0, 0), 1, 0, 0, t, len(k), 0, *sizes, *addrs, 0, 0, 0, 0, 0, 0x1234abcd)
    return f + k + bytes(160 - len(k))


def http_pickle(status, headers, times, extra_flags=None, certs=()):
    """net::HttpResponseInfo pickle as stored in Chromium cache stream 0."""
    flags = 3 | (0x100 if certs else 0)
    pay = b""
    if extra_flags is not None:
        flags |= 0x80000000
        pay += struct.pack("<I", extra_flags)
    pay = struct.pack("<I", flags) + pay + b"".join(struct.pack("<q", t) for t in times)
    raw = (status + "\0" + "\0".join(headers) + "\0\0").encode()
    pay += struct.pack("<i", len(raw)) + raw + bytes(-len(raw) % 4)
    if certs:
        pay += struct.pack("<i", len(certs))
        for c in certs:
            pay += struct.pack("<i", len(c)) + c + bytes(-len(c) % 4)
    return struct.pack("<I", len(pay)) + pay


PNG_BODY = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
            + struct.pack(">I", zlib.crc32(b"IHDR" + struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)))
            + struct.pack(">I", len(zlib.compress(b"\0\xff\x88\x00\xff"))) + b"IDAT" + zlib.compress(b"\0\xff\x88\x00\xff")
            + struct.pack(">I", zlib.crc32(b"IDAT" + zlib.compress(b"\0\xff\x88\x00\xff"))) + struct.pack(">I", 0) + b"IEND"
            + struct.pack(">I", zlib.crc32(b"IEND")))
JS_BODY = b"console.log('q0id cache sample');\n"
H1 = http_pickle("HTTP/1.1 200", ["content-type:image/png", "content-length:%d" % len(PNG_BODY)], [T0, T0 + 1000])
H2 = http_pickle("HTTP/1.1 200", ["content-type:application/javascript"], [T0 + 60_000_000, T0 + 60_001_000, T0 + 60_001_000], extra_flags=6)


def data_1():
    h = block_header(256, 1, [0, 1, 2], 64)
    e1 = entry_store("1/0/_dk_https://q0id.com https://q0id.com https://q0id.com/logo.png", [len(H1), len(PNG_BODY), 0, 0], [ca(3, 2, 0, 1), ca(0, 0, 5), 0, 0], T0)
    e2 = entry_store("https://q0id.com/app.js", [len(H2), len(JS_BODY), 0, 0], [ca(3, 2, 1), ca(2, 1, 2), 0, 0], T0 + 60_000_000)
    assert len(h) == 8192
    return h + e1 + e2 + JS_BODY + bytes(256 - len(JS_BODY)) + bytes(256)


def data_2():
    h = block_header(1024, 2, [0, 1], 64)
    return h + H1 + bytes(1024 - len(H1)) + H2 + bytes(1024 - len(H2))


def data_0():
    h = block_header(36, 0, [0, 1], 64)
    return h + bytes(36 * 4)


def simple_entry():
    key = b"1/0/_dk_https://q0id.com https://q0id.com https://q0id.com/style.css"
    hdr = struct.pack("<QIII", 0xFCFB6D1BA7725C30, 5, len(key), zlib.crc32(key)) + bytes(4)
    body = b"body { color: #ff8800 }\n"
    heads = http_pickle("HTTP/1.1 200 OK", ["Content-Type:text/css", "content-encoding:identity"], [T0, T0 + 5000, T0 + 5000], extra_flags=6)
    eof1 = struct.pack("<QIII", 0xF4FA6F45970D41D8, 1, zlib.crc32(body), len(body)) + bytes(4)
    eof0 = struct.pack("<QIII", 0xF4FA6F45970D41D8, 3, zlib.crc32(heads), len(heads)) + bytes(4)
    return hdr + key + body + eof1 + heads + hashlib.sha256(key).digest() + eof0


def ff_cache2():
    content = gzip.compress(b"<html><body>cached q0id page</body></html>", mtime=0)
    key = b"a,:https://q0id.com/index.html"
    nch = (len(content) + 262143) // 262144
    meta = struct.pack(">I", 0xDEADBEEF) + struct.pack(f">{nch}H", *([0x1234] * nch))
    meta += struct.pack(">8I", 3, 4, 1732600000, 1732500000, 777, 0xFFFFFFFF, len(key), 0) + key + b"\0"
    meta += b"request-method\0GET\0response-head\0HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Type: text/html\r\n\0"
    meta += b"net-response-time-onstart\x00120\x00"
    return content + meta + struct.pack(">I", len(content))


def files():
    sess, _ = session()
    return {"sessionstore.jsonlz4": sess, "search.json.mozlz4": search(),
            "Local State": json.dumps({"browser": {"enabled_labs_experiments": []}, "profile": {"info_cache": {"Default": {"name": "Person 1"}}}}).encode(),
            "Preferences": json.dumps({"homepage": "https://q0id.com", "session": {"restore_on_startup": 1}}).encode(),
            "chromium_cache/index": index(), "chromium_cache/data_0": data_0(), "chromium_cache/data_1": data_1(),
            "chromium_cache/data_2": data_2(), "chromium_cache/f_000005": PNG_BODY,
            "simple_cache/0123456789abcdef_0": simple_entry(),
            "cache2/entries/" + hashlib.sha1(b"a,:https://q0id.com/index.html").hexdigest().upper(): ff_cache2()}


def main():
    for n, b in files().items():
        p = os.path.join(OUT, n)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(b)
    print("wrote", len(files()))


if __name__ == "__main__":
    main()
