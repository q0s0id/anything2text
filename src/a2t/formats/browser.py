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


def _block(rep, data, path):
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
                if 0 < e["key_len"] < (1 << 20):
                    entries.append(e)
    rep.data = {"kind": "block_file", "header": hdr, "used_blocks": used[:100000], "entries": entries}
    rep.summary = {"kind": f"Chromium disk cache block file ({es}-byte blocks)", "version": hdr["version"],
                   "num_entries": f[5], "used_blocks": len(used), "entries_decoded": len(entries)}
    if entries:
        rep.markdown_sections.append(("Entries", "| block | key | created | sizes |\n|---|---|---|---|\n" + "\n".join(
            f"| {e['block']} | {esc(e['key'][:200])} | {e['creation_time']} | {e['data_size']} |" for e in entries[:2000])))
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
            _block(rep, data, path)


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
            start = max(pos, end - sz - sha)
            body = data[start:end - sha] if sz else b""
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
        for nm, s in zip(names, streams):
            if s["size"]:
                ch = convert_child(s["body"], f"{path}!/{nm}", opts)
                rep.children.append(ch)
        rep.data["streams"] = [{"name": n, "offset": s["start"], "size": s["size"]} for n, s in zip(names, streams)]
        rep.summary = {"key": rep.data["key"][:300], "version": ver, "streams": [s["size"] for s in streams]}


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
        if body:
            ch = convert_child(body, f"{path}!/content", opts)
            rep.children.append(ch)
            m["content_detected"] = ch.format_id
        rep.data = m
        rh = next((v for k, v in m["elements"] if k == "response-head"), None)
        rep.summary = {"key": m["key"][:300], "content_size": m["content_size"], "fetch_count": m["fetch_count"],
                       "elements": [k for k, _ in m["elements"]], "content_detected": m.get("content_detected")}
        if rh:
            rep.markdown_sections.append(("response-head", "```\n" + rh + "\n```"))
