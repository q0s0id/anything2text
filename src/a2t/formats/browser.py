"""Browser profile / cache binaries (stdlib only).

* ``mozlz4``: Firefox ``.jsonlz4`` / ``.mozlz4`` / ``.baklz4`` / ``addonStartup.json.lz4`` (magic ``mozLz40\\0``,
  u32 LE decompressed size, one LZ4 block) -> decompressed JSON child (sessionstore, search engines, bookmarks backups).
* ``chromium_blockfile``: Chromium disk-cache block files — ``index`` (magic 0xC103CAC3: header, LRU data, every
  used hash-table CacheAddr decoded) and ``data_N`` (0xC104CAC3: header, allocation bitmap -> used blocks; in
  256-byte entry files every EntryStore: key/URL, creation time, stream sizes + addresses); file bodies kept raw.
* ``chromium_simple_cache``: Simple Cache entry files (``<hash>_0`` / ``_1`` / ``_s``): header, key, EOF records
  (stream flags, CRC, stream sizes), streams as children.
* ``firefox_cache2``: Firefox ``cache2/entries/<SHA1>``: content (child) + metadata (chunk hashes, fetch count,
  timestamps, frecency, key, every element incl. ``response-head`` HTTP headers).
"""
from __future__ import annotations

import os
import struct
import time

from ..core import Blob, Report, partial_convert as _partial
from ..markdown import esc
from ..registry import register
from .containers import convert_child
from .psp import lz4_block_decompress

MOZ_MAGIC = b"mozLz40\0"


def _content_encoding(headers):
    """Content-Encoding header value from [[name, value], ...] or raw HTTP header text; None when absent."""
    if isinstance(headers, str):
        headers = [ln.split(":", 1) for ln in headers.splitlines() if ":" in ln]
    for kv in headers or ():
        if len(kv) == 2 and kv[0].strip().lower() == "content-encoding" and kv[1].strip():
            return kv[1].strip()
    return None


def decode_content(body, encoding):
    """Undo an HTTP Content-Encoding chain ("br", "gzip", "deflate", "zstd", "identity", or "gzip, br" -> decoded
    right to left). -> (decoded bytes or None, info dict). Budgeted (a2t.budget); Brotli via the pure-Python
    decoder when the brotli module is absent."""
    import zlib
    from .. import budget
    from .. import brotli as _br
    from .. import zstd as _zs
    codings = [c.strip().lower() for c in encoding.split(",") if c.strip()]
    info = {"content_encoding": encoding, "encoded_bytes": len(body)}
    out = body
    for c in reversed(codings):
        try:
            if c in ("identity", "none"):
                continue
            if c == "br":
                r = budget.decompress_brotli(out)
            elif c in ("gzip", "x-gzip"):
                r = budget.inflate(out, 31)
            elif c == "deflate":  # RFC says zlib-wrapped; some servers send raw deflate
                try:
                    r = budget.inflate(out, 15, strict=True)
                except zlib.error:
                    r = budget.inflate(out, -15)
            elif c == "zstd":
                r = budget.decompress_zstd(out)
            else:
                info["error"] = f"unsupported content-encoding {c!r}"
                return None, info
        except (zlib.error, _br.BrotliError, _zs.ZstdError, ValueError) as e:
            info["error"] = f"{c}: {e}"
            return None, info
        if r.truncated:
            info["truncated"] = True
        out = bytes(r)
    info["decoded_bytes"] = len(out)
    return out, info


def _body_child(rep, body, encoding, child_path, opts):
    """Convert a cached HTTP body as a child: decoded first when the response's Content-Encoding has no magic of
    its own (br, deflate, chains containing them); the stored bytes stay in the input file and the decode is noted
    in ``rep.data['content_decoding']``."""
    codings = {c.strip().lower() for c in (encoding or "").split(",") if c.strip()}
    # gzip / zstd bodies carry their own magic: the child converter shows their headers + inner child itself
    if codings - {"identity", "none", "gzip", "x-gzip", "zstd"}:
        dec, info = decode_content(body, encoding)
        rep.data.setdefault("content_decoding", []).append(info)
        if dec is not None:
            if info.get("truncated"):
                from .. import budget
                budget.note(rep, "decoded HTTP body", budget.MAX_INFLATE_STREAM, kept="partial body converted")
            return convert_child(dec, child_path, opts)
        rep.warn(f"body could not be decoded (content-encoding: {encoding}): {info.get('error')}; converted as stored")
    return convert_child(body, child_path, opts)


@register
class MozLz4Converter:
    id = "mozlz4"
    name = "Firefox mozLz4 (jsonlz4)"
    extensions = (".jsonlz4", ".mozlz4", ".baklz4", ".lz4")
    description = "mozLz40 header + LZ4 block -> decompressed JSON child."

    def sniff(self, head, path):
        return 0.98 if head[:8] == MOZ_MAGIC and len(head) >= 12 else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        size, = struct.unpack_from("<I", data, 8)
        from .. import budget
        if size > budget.inflate_cap():
            raise ValueError(f"declared size {size} exceeds the decompression budget")
        out, used = lz4_block_decompress(data[12:], size)
        budget.charge(len(out))
        base = os.path.basename(path)
        for suf in (".jsonlz4", ".mozlz4", ".baklz4", ".lz4"):
            if base.lower().endswith(suf):
                base = base[:-len(suf)]
                break
        if not base.lower().endswith(".json"):
            base += ".json"
        info = {"magic": MOZ_MAGIC.decode("latin-1").rstrip("\0"), "decompressed_size": size, "compressed_size": len(data) - 12,
                "compressed_bytes_used": used}
        if len(out) != size:
            rep.warn(f"decompressed {len(out)} of {size} declared bytes")
        if 12 + used < len(data):
            rep.unparsed.append(Blob(data[12 + used:], 12 + used, "bytes after the LZ4 block"))
        ch = convert_child(bytes(out), f"{path}!/{base}", opts)
        info["child"], info["detected"] = 0, ch.format_id
        rep.children.append(ch)
        rep.data = info
        rep.summary = {"decompressed_size": size, "detected": ch.format_id, **({"json_top_keys": ch.summary.get("top_level_keys")} if ch.summary.get("top_level_keys") else {})}


# ----------------------------------------------------------------------------- Chromium block files
INDEX_MAGIC, BLOCK_MAGIC = 0xC103CAC3, 0xC104CAC3
_FILE_TYPES = {0: "external", 1: "rankings", 2: "block_256", 3: "block_1k", 4: "block_4k", 5: "block_files", 6: "block_entries", 7: "block_evicted"}


def _win_time(us):
    # Chromium base::Time internal value: microseconds since 1601-01-01 UTC
    if not us:
        return None
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(us / 1e6 - 11644473600))
    except (OverflowError, OSError, ValueError):
        return None


def cache_addr(v):
    if not v:
        return None
    d = {"raw": f"0x{v:08x}", "initialized": bool(v & 0x80000000)}
    ft = (v >> 28) & 7
    d["file_type"] = _FILE_TYPES.get(ft, ft)
    if ft == 0:
        d["file"] = f"f_{v & 0x0FFFFFFF:06x}"
    else:
        d["file"] = f"data_{(v >> 16) & 0xFF}"
        d["start_block"] = v & 0xFFFF
        d["blocks"] = ((v >> 24) & 3) + 1
    return d


def _index(rep, data):
    f = struct.unpack_from("<IIiiiiIiiiQq", data, 0)
    hdr = {"magic": f"0x{f[0]:08x}", "version": f"{f[1] >> 16}.{f[1] & 0xFFFF}", "num_entries": f[2], "num_bytes_v2": f[3],
           "last_file": f[4], "this_id": f[5], "stats": cache_addr(f[6]), "table_len": f[7], "crash": f[8],
           "experiment": f[9], "create_time": _win_time(f[10]), "num_bytes": f[11]}
    lru = struct.unpack_from("<2ii5i5I5IIii7i", data, 256)
    hdr["lru"] = {"filled": lru[2], "sizes": list(lru[3:8]), "heads": [cache_addr(x) for x in lru[8:13]],
                  "tails": [cache_addr(x) for x in lru[13:18]], "transaction": cache_addr(lru[18]), "operation": lru[19],
                  "operation_list": lru[20]}
    tl = f[7] or 0x10000
    n = min(tl, (len(data) - 368) // 4)
    table = struct.unpack_from(f"<{n}I", data, 368) if n > 0 else ()
    used = [{"bucket": i, **cache_addr(v)} for i, v in enumerate(table) if v]
    rep.data = {"kind": "index", "header": hdr, "used_buckets": used}
    rep.summary = {"kind": "Chromium disk cache index", "version": hdr["version"], "entries": f[2], "used_buckets": len(used),
                   "created": hdr["create_time"]}
    rep.unparsed.append(Blob(data, 0, "index file (decoded above)"))


def _entry_store(b, off):
    f = struct.unpack_from("<IIIiiiQiI4i4II4iI", b, off)
    klen = f[7]
    key_raw = b[off + 96:off + 256]
    key = key_raw[:klen] if 0 <= klen <= 160 else key_raw.split(b"\0")[0]
    return {"block_offset": off, "hash": f"0x{f[0]:08x}", "next": cache_addr(f[1]), "rankings_node": cache_addr(f[2]),
            "reuse_count": f[3], "refetch_count": f[4], "state": {0: "normal", 1: "evicted", 2: "doomed"}.get(f[5], f[5]),
            "creation_time": _win_time(f[6]), "key_len": klen, "long_key": cache_addr(f[8]),
            "data_size": list(f[9:13]), "data_addr": [cache_addr(x) for x in f[13:17]], "flags": f[17],
            "self_hash": f"0x{f[22]:08x}", "key": key.decode("utf-8", "replace")}


_BLOCK_SIZES = {1: 36, 2: 256, 3: 1024, 4: 4096, 6: 104, 7: 48}
MAX_FOLLOW = 2000


def _read_addr(dirpath, addr, size, cache):
    """Read `size` bytes of a stream stored at a cache address (data_N block file or external f_XXXXXX file)."""
    if not addr or size <= 0 or not dirpath:
        return None, "no address"
    fn = os.path.join(dirpath, addr["file"])
    if fn not in cache:
        try:
            with open(fn, "rb") as fh:
                cache[fn] = fh.read()
        except OSError:
            cache[fn] = None
    b = cache[fn]
    if b is None:
        return None, f"{addr['file']} not found next to this file"
    if addr["file_type"] == "external":
        return b[:size], None
    bs = _BLOCK_SIZES.get(int(addr["raw"], 16) >> 28 & 7)
    if not bs:
        return None, "unknown block size"
    off = 8192 + addr["start_block"] * bs
    if off + size > len(b) or size > addr["blocks"] * bs:
        return None, f"stream runs past {addr['file']} / its {addr['blocks']} block(s)"
    return b[off:off + size], None


def _follow_streams(rep, entries, path, opts):
    """For EntryStores: decode stream 0 (HttpResponseInfo) and emit stream 1 (body) as a child, from sibling files."""
    dirpath = os.path.dirname(path) if path and os.path.isfile(path) else None
    if not dirpath:
        return
    cache = {}
    for e in entries[:MAX_FOLLOW]:
        notes = {}
        for i, (addr, size) in enumerate(zip(e["data_addr"], e["data_size"])):
            if not addr or size <= 0:
                continue
            b, why = _read_addr(dirpath, addr, size, cache)
            if b is None:
                notes[f"stream_{i}"] = why
                continue
            if i == 0:
                hi = parse_http_response_info(b)
                if hi:
                    certs = hi.pop("_certs", [])
                    hi["certificate_chain"] = _certs_info(certs)
                    e["http_response_info"] = hi
                    continue
            nm = os.path.basename(e["key"].split(" ")[-1].split("?")[0].rstrip("/")) or "body"
            enc = _content_encoding(e.get("http_response_info", {}).get("headers")) if i == 1 else None
            ch = _body_child(rep, b, enc, f"{path}!/block{e['block']}_stream{i}_{nm[:60]}", opts)
            rep.children.append(ch)
        if notes:
            e["stream_notes"] = notes


def _certs_info(certs):
    chain = []
    for der in certs:
        try:
            from .android import parse_cert
            c = parse_cert(der)
        except Exception as ex:  # noqa: BLE001
            c = {"error": f"{type(ex).__name__}: {ex}"}
        c = dict(c) if isinstance(c, dict) else {"value": c}
        c["der"] = Blob(der, None, "X.509 certificate (DER)")
        chain.append(c)
    return chain


def _block(rep, data, path, opts=None):
    f = struct.unpack_from("<IIhhiii4i", data, 0)
    hdr = {"magic": f"0x{f[0]:08x}", "version": f"{f[1] >> 16}.{f[1] & 0xFFFF}", "this_file": f[2], "next_file": f[3],
           "entry_size": f[4], "num_entries": f[5], "max_entries": f[6], "empty": list(f[7:11])}
    hdr["hints"] = list(struct.unpack_from("<4i", data, 40))
    hdr["updating"], = struct.unpack_from("<i", data, 56)
    hdr["user"] = list(struct.unpack_from("<5i", data, 60))
    bitmap = data[80:80 + 2028 * 4]
    es = f[4]
    used = []
    for i, byte in enumerate(bitmap):
        if byte:
            for bit in range(8):
                if byte >> bit & 1:
                    used.append(i * 8 + bit)
    used = [u for u in used if u < f[6] or not f[6]]
    entries = []
    if es == 256:
        for u in used:
            off = 8192 + u * 256
            if off + 256 <= len(data):
                e = _entry_store(data, off)
                e["block"] = u
                k = e["key"]
                if 0 < e["key_len"] < (1 << 20) and (e["key_len"] <= 160 or e["long_key"]) and k and "\ufffd" not in k \
                        and all(c >= " " for c in k[:160]):
                    entries.append(e)
    _follow_streams(rep, entries, path, opts)
    rep.data = {"kind": "block_file", "header": hdr, "used_blocks": used[:100000], "entries": entries}
    rep.summary = {"kind": f"Chromium disk cache block file ({es}-byte blocks)", "version": hdr["version"],
                   "num_entries": f[5], "used_blocks": len(used), "entries_decoded": len(entries)}
    if entries:
        rep.markdown_sections.append(("Entries", "| block | key | created | sizes | http |\n|---|---|---|---|---|\n" + "\n".join(
            f"| {e['block']} | {esc(e['key'][:200])} | {e['creation_time']} | {e['data_size']} | {esc((e.get('http_response_info') or {}).get('status_line') or '')} |" for e in entries[:2000])))
    rep.unparsed.append(Blob(data, 0, "block file (header decoded; block contents raw)"))


@register
class ChromiumBlockFileConverter:
    id = "chromium_blockfile"
    name = "Chromium disk cache (index / data_N)"
    extensions = ()
    description = "Blockfile cache index (hash table of cache addresses) and data_N block files (entries with keys/URLs)."

    def sniff(self, head, path):
        if len(head) < 368:
            return 0.0
        m, = struct.unpack_from("<I", head, 0)
        return 0.95 if m in (INDEX_MAGIC, BLOCK_MAGIC) else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        m, = struct.unpack_from("<I", data, 0)
        if m == INDEX_MAGIC:
            _index(rep, data)
        else:
            _block(rep, data, path, opts)


SIMPLE_INITIAL, SIMPLE_EOF = 0xFCFB6D1BA7725C30, 0xF4FA6F45970D41D8


@register
class ChromiumSimpleCacheConverter:
    id = "chromium_simple_cache"
    name = "Chromium Simple Cache entry"
    extensions = ()
    description = "SimpleFileHeader, key, streams (children) and EOF records."

    def sniff(self, head, path):
        return 0.95 if len(head) >= 20 and struct.unpack_from("<Q", head, 0)[0] == SIMPLE_INITIAL else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        magic, ver, klen, khash = struct.unpack_from("<QIII", data, 0)
        # sizeof(SimpleFileHeader) is 24 (8-byte aligned); accept the packed 20-byte layout too
        pos = 24 if data[20:24] == b"\0\0\0\0" and klen and data[24:25] not in (b"", b"\0") else 20
        key = data[pos:pos + klen]
        pos += klen
        # EOF records: scan from the end backwards (stream 0 + 1 share file _0; stream 2 lives in _1)
        eofs = []
        end = len(data)
        streams = []
        guard = 0
        while end - 20 >= pos and guard < 4:
            guard += 1
            found = None
            for rs in (24, 20):
                if end - rs >= pos and struct.unpack_from("<Q", data, end - rs)[0] == SIMPLE_EOF:
                    found = rs
                    break
            if not found:
                break
            f = struct.unpack_from("<QIII", data, end - found)
            rec = {"offset": end - found, "flags": f[1], "has_crc32": bool(f[1] & 1), "has_key_sha256": bool(f[1] & 2),
                   "crc32": f"0x{f[2]:08x}", "stream_size": f[3]}
            if found == 24:
                rec["padding"] = struct.unpack_from("<I", data, end - 4)[0]
            eofs.append(rec)
            end = end - found
            sz = f[3]
            sha = 32 if rec["has_key_sha256"] and not streams else 0
            if streams:  # stream 1 (body) runs from the end of the key to its EOF record; its stream_size is often 0
                start = pos
                if sz and sz != end - pos:
                    rec["note"] = f"stream_size {sz} differs from the stored span {end - pos}"
            else:
                start = max(pos, end - sz - sha)
            body = data[start:end - sha]
            if sha:
                rec["key_sha256"] = data[end - sha:end].hex()
            streams.append({"start": start, "size": len(body), "body": body})
            end = start
        streams.reverse()
        rep.data = {"header": {"magic": f"0x{magic:016x}", "version": ver, "key_length": klen, "key_hash": f"0x{khash:08x}"},
                    "key": key.decode("utf-8", "replace"), "eof_records": eofs}
        names = ["stream_1_body", "stream_0_headers"] if len(streams) == 2 else [f"stream_{i}" for i in range(len(streams))]
        if pos < (streams[0]["start"] if streams else len(data)):
            rep.unparsed.append(Blob(data[pos:streams[0]["start"] if streams else len(data)], pos, "bytes between key and streams"))
        for nm, s in zip(names, streams):  # headers first: the body may need their Content-Encoding
            if nm == "stream_0_headers" and s["size"]:
                hi = parse_http_response_info(s["body"])
                if hi:
                    certs = hi.pop("_certs", [])
                    hi["certificate_chain"] = _certs_info(certs)
                    rep.data["http_response_info"] = hi
                    rep.data["stream_0_raw"] = Blob(s["body"], s["start"], "HttpResponseInfo pickle (decoded above)")
        for nm, s in zip(names, streams):
            if not s["size"] or (nm == "stream_0_headers" and "http_response_info" in rep.data):
                continue
            enc = _content_encoding(rep.data.get("http_response_info", {}).get("headers")) if nm == "stream_1_body" else None
            ch = _body_child(rep, s["body"], enc, f"{path}!/{nm}", opts)
            rep.children.append(ch)
        rep.data["streams"] = [{"name": n, "offset": s["start"], "size": s["size"]} for n, s in zip(names, streams)]
        rep.summary = {"key": rep.data["key"][:300], "version": ver, "streams": [s["size"] for s in streams]}
        hi = rep.data.get("http_response_info")
        if hi:
            rep.summary["http_status"] = hi.get("status_line")
            rep.summary["content_type"] = next((v for k, v in hi.get("headers", []) if k.lower() == "content-type"), None)
            enc = next((v.strip() for k, v in hi.get("headers", []) if k.lower() == "content-encoding"), None)
            if enc:
                rep.summary["content_encoding"] = enc
                if rep.data.get("content_decoding"):
                    rep.summary["body_decoded_bytes"] = rep.data["content_decoding"][-1].get("decoded_bytes")
            rep.markdown_sections.append(("HTTP response headers", "```\n" + "\n".join([hi.get("status_line") or ""] + [f"{k}: {v}" for k, v in hi.get("headers", [])]) + "\n```"))
        if not streams and klen == 0 and len(data) <= 64:
            rep.summary["kind"] = "Simple Cache fake index file (real index lives in index-dir/the-real-index)"


def parse_http_response_info(b):
    """net::HttpResponseInfo pickle (Chromium cache stream 0): flags, timestamps, raw headers, certificate chain."""
    if len(b) < 32:
        return None
    psize, flags = struct.unpack_from("<Ii", b, 0)
    h = b.find(b"HTTP/", 8, 96)
    if h < 0 or h < 12:
        return None
    hlen, = struct.unpack_from("<i", b, h - 4)
    if hlen <= 0 or h + hlen > len(b):
        return None
    pre = b[8:h - 4]
    out = {"payload_size": psize, "flags": f"0x{flags & 0xFFFFFFFF:08x}", "version": flags & 0xFF}
    if len(pre) % 8 == 4:
        out["extra_flags"] = f"0x{struct.unpack_from('<I', pre, 0)[0]:08x}"
        pre = pre[4:]
    times = [struct.unpack_from("<q", pre, i)[0] for i in range(0, len(pre) - 7, 8)]
    out["times"] = [{"raw": t, "utc": _win_time(t)} for t in times]
    for nm, t in zip(("request_time", "response_time", "original_response_time"), times):
        out[nm] = _win_time(t)
    raw = b[h:h + hlen].split(b"\0")
    out["status_line"] = raw[0].decode("latin-1")
    out["headers"] = [list(x.decode("latin-1").split(":", 1)) if b":" in x else [x.decode("latin-1"), ""] for x in raw[1:] if x]
    p = (h + hlen + 3) & ~3
    certs = []
    if p + 8 <= len(b):
        n, = struct.unpack_from("<i", b, p)
        q = p + 4
        if 0 < n <= 16:
            for _ in range(n):
                if q + 4 > len(b):
                    break
                ln, = struct.unpack_from("<i", b, q)
                if not (0 < ln <= len(b) - q - 4) or b[q + 4] != 0x30:
                    break
                certs.append(b[q + 4:q + 4 + ln])
                q = (q + 4 + ln + 3) & ~3
    out["certificates"] = len(certs)
    out["_certs"] = certs
    return out


# --------------------------------------------------------------------------------- Firefox cache2
CHUNK = 256 * 1024


def _ff_cache2(data):
    if len(data) < 32:
        return None
    off, = struct.unpack_from(">I", data, len(data) - 4)
    if off > len(data) - 4 - 32:
        return None
    nchunks = (off + CHUNK - 1) // CHUNK
    p = off + 4 + 2 * nchunks
    if p + 28 > len(data) - 4:
        return None
    ver, fetch, last_fetched, last_mod, frec, exp, klen = struct.unpack_from(">7I", data, p)
    if ver not in (1, 2, 3) or klen > 65536:
        return None
    p += 28
    flags = None
    if ver >= 2:
        flags, = struct.unpack_from(">I", data, p)
        p += 4
    if p + klen + 1 > len(data) - 4 or data[p + klen] != 0:
        return None
    key = data[p:p + klen].decode("utf-8", "replace")
    p += klen + 1
    elems_raw = data[p:len(data) - 4]
    parts = elems_raw.split(b"\0")
    if parts and parts[-1] == b"":
        parts = parts[:-1]
    elems = []
    for i in range(0, len(parts) - 1, 2):
        elems.append([parts[i].decode("utf-8", "replace"), parts[i + 1].decode("utf-8", "replace")])
    return {"content_size": off, "metadata_hash": f"0x{struct.unpack_from('>I', data, off)[0]:08x}",
            "chunk_hashes": [f"{h:04x}" for h in struct.unpack_from(f">{nchunks}H", data, off + 4)], "version": ver,
            "fetch_count": fetch, "last_fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(last_fetched)),
            "last_modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(last_mod)), "frecency": frec,
            "expiration": exp if exp == 0xFFFFFFFF else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(exp)),
            "flags": flags, "key": key, "elements": elems, "odd_element": parts[-1].decode("utf-8", "replace") if len(parts) % 2 else None}


@register
class FirefoxCache2Converter:
    id = "firefox_cache2"
    name = "Firefox cache2 entry"
    extensions = ()
    description = "cache2 entry: content as a child + metadata (key/URL, fetch stats, elements incl. response-head)."

    def sniff(self, head, path):
        p = path.replace("\\", "/")
        if "/cache2/entries/" not in p and not os.path.basename(p).isalnum():
            return 0.0
        return 0.0  # needs the tail: decided in sniff_tail

    def sniff_tail(self, tail, size, path):
        p = path.replace("\\", "/")
        if "/cache2/entries/" not in p and not (len(os.path.basename(p)) == 40 and all(c in "0123456789ABCDEFabcdef" for c in os.path.basename(p))):
            return 0.0
        if len(tail) < 4:
            return 0.0
        off, = struct.unpack_from(">I", tail, len(tail) - 4)
        if off >= size - 36:
            return 0.0
        return 1.05 if "/cache2/entries/" in p else 0.9  # content may itself sniff as gzip/png/...: the folder decides

    @_partial
    def convert(self, rep, data, path, opts):
        m = _ff_cache2(data)
        if not m:
            raise ValueError("not a Firefox cache2 entry (metadata offset/version check failed)")
        body = data[:m["content_size"]]
        rep.data = m
        rh = next((v for k, v in m["elements"] if k == "response-head"), None)
        if body:
            ch = _body_child(rep, body, _content_encoding(rh) if rh else None, f"{path}!/content", opts)
            rep.children.append(ch)
            m["content_detected"] = ch.format_id
        rep.summary = {"key": m["key"][:300], "content_size": m["content_size"], "fetch_count": m["fetch_count"],
                       "elements": [k for k, _ in m["elements"]], "content_detected": m.get("content_detected")}
        if rh:
            rep.markdown_sections.append(("response-head", "```\n" + rh + "\n```"))
