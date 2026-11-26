"""Structure-aware mutators for tools/fuzz_samples.py --structured.

Each mutator parses a sample just far enough to know where its framing lives, then yields
(label, bytes) variants that keep the framing valid (correct chunk/stream lengths, CRCs,
re-deflated bodies, re-zipped XFL) while putting hostile values into the fields a decoder
trusts: lengths, counts, varints, offsets, dimensions, sibling/child ids, sector chains.
A smaller share deliberately breaks one framing field (declared length vs. real length).

Formats: .q0v/.qvs, .q0s/.q1s, .flp, .mid/.midi/.rmi, .fla (CFB and XFL/ZIP).
Everything is deterministic for (sample bytes, seed).
"""
from __future__ import annotations

import io
import random
import struct
import zipfile
import zlib


def hostile(bits: int, rng: random.Random, ctx: int = 0) -> int:
    """A value for an unsigned field of `bits` bits. ctx = a size from the file (file length, count...)."""
    m = (1 << bits) - 1
    pool = [0, 1, 2, m, m - 1, m >> 1, (m >> 1) + 1, 0x7F & m, 0x80 & m, 0xFF & m, 0x100 & m, 0xFFFF & m, 0x10000 & m,
            0x7FFFFFFF & m, 0x80000000 & m, ctx & m, (ctx + 1) & m, max(ctx - 1, 0) & m, (ctx * 2) & m, rng.getrandbits(bits)]
    return rng.choice(pool)


def _put(b: bytearray, off: int, fmt: str, val: int):
    struct.pack_into(fmt, b, off, val & ((1 << (8 * struct.calcsize(fmt))) - 1))


def _scribble(buf: bytes, rng: random.Random, n: int, endian: str = "<", lo: int = 0, hi: int | None = None) -> bytes:
    """Overwrite n aligned 1/2/4/8-byte words (in [lo, hi)) with hostile values; length is preserved."""
    b = bytearray(buf)
    hi = len(b) if hi is None else min(hi, len(b))
    for _ in range(n):
        size = rng.choice([1, 2, 2, 4, 4, 8])
        if hi - lo < size:
            continue
        off = rng.randrange(lo, hi - size + 1)
        _put(b, off, endian + {1: "B", 2: "H", 4: "I", 8: "Q"}[size], hostile(8 * size, rng, len(buf)))
    return bytes(b)


# ------------------------------------------------------------------ q0v

Q0V_FIELDS = [("version", 4, "H"), ("flags", 6, "H"), ("width", 8, "I"), ("height", 12, "I"), ("fps", 16, "I"),
              ("timeline_frames", 20, "I"), ("video_frames", 24, "I"), ("audio_sample_rate", 28, "I"),
              ("audio_channels", 32, "H"), ("audio_bits", 34, "H"), ("audio_codec", 36, "I"),
              ("audio_samples", 40, "Q"), ("audio_offset", 48, "Q"), ("index_offset", 56, "Q"),
              ("index_entries", 64, "I"), ("header_size", 68, "I")]


def _png_set_dims(png: bytes, w: int, h: int) -> bytes:
    if len(png) < 33 or png[12:16] != b"IHDR":
        return png
    b = bytearray(png)
    struct.pack_into(">II", b, 16, w & 0xFFFFFFFF, h & 0xFFFFFFFF)
    struct.pack_into(">I", b, 29, zlib.crc32(bytes(b[12:29])))
    return bytes(b)


def mutate_q0v(data: bytes, rng: random.Random, seed: int):
    if len(data) < 80 or data[:4] != b"Q0V\0":
        return
    n = len(data)
    for i in range(6):  # header fields, framing intact
        b = bytearray(data)
        for name, off, f in rng.sample(Q0V_FIELDS, rng.choice([1, 1, 2, 3])):
            _put(b, off, "<" + f, hostile(8 * struct.calcsize(f), rng, n))
        yield f"q0v.header#{seed}.{i}", bytes(b)
    idx_off, = struct.unpack_from("<Q", data, 56)
    ents, = struct.unpack_from("<I", data, 64)
    idx_ok = idx_off + 24 * ents == n and ents > 0
    if idx_ok:
        entries = [struct.unpack_from("<QQII", data, idx_off + 24 * k) for k in range(ents)]
        for i in range(4):  # index entry fields
            b = bytearray(data)
            k = rng.randrange(ents)
            which = rng.choice([0, 1, 2, 2, 3])
            fmt = "<Q" if which < 2 else "<I"
            _put(b, idx_off + 24 * k + (0, 8, 16, 20)[which], fmt, hostile(64 if which < 2 else 32, rng, n))
            yield f"q0v.index{k}.{which}#{seed}.{i}", bytes(b)
        # many index entries, consistent counts (valid framing): every entry points at frame 0
        k = rng.choice([1000, 50000])
        b = bytearray(data[:idx_off])
        e0 = entries[0]
        for j in range(k):
            b += struct.pack("<QQII", j * 400000, e0[1], e0[2], 0)
        struct.pack_into("<II", b, 20, k, k)
        struct.pack_into("<I", b, 64, k)
        yield f"q0v.index_flood{k}#{seed}", bytes(b)
        # PNG frame with hostile IHDR dimensions, CRC fixed
        pts, off, ln, _ = entries[rng.randrange(ents)]
        if off + ln <= n and data[off:off + 8] == b"\x89PNG\r\n\x1a\n":
            for i, (w, h) in enumerate([(65535, 65535), (0, 0), (1, 0xFFFFFFFF), (5000, 4000), (rng.randrange(1, 9000), rng.randrange(1, 9000))]):
                png = _png_set_dims(data[off:off + ln], w, h)
                yield f"q0v.png_dims{w}x{h}", data[:off] + png + data[off + ln:]
            png = bytearray(data[off:off + ln])  # IDAT/IHDR chunk length field (framing break inside the frame)
            _put(png, 8, ">I", hostile(32, rng, ln))
            yield f"q0v.png_chunklen#{seed}", data[:off] + bytes(png) + data[off + ln:]
    # deflate audio blocks: u32 decoded_len, u32 compressed_len
    codec, = struct.unpack_from("<I", data, 36)
    aoff, = struct.unpack_from("<Q", data, 48)
    if codec == 1 and 0 < aoff < n - 8:
        blocks, p = [], aoff
        end = idx_off if idx_ok else n
        while p + 8 <= end:
            dl, cl = struct.unpack_from("<II", data, p)
            if p + 8 + cl > end:
                break
            blocks.append(p)
            p += 8 + cl
        for i in range(min(4, len(blocks)) if blocks else 0):
            b = bytearray(data)
            bp = rng.choice(blocks)
            _put(b, bp + rng.choice([0, 0, 4]), "<I", hostile(32, rng, n))
            yield f"q0v.audio_block#{seed}.{i}", bytes(b)
        if blocks:  # decoded_len lies: block inflates to much more than declared (valid framing)
            bp = blocks[0]
            dl, cl = struct.unpack_from("<II", data, bp)
            bomb = zlib.compress(bytes(rng.choice([1 << 16, 1 << 22])))
            nb = data[:bp] + struct.pack("<II", dl, len(bomb)) + bomb
            rest = data[bp + 8 + cl:]
            delta = len(bomb) - cl
            nb = bytearray(nb + rest)
            if idx_ok:
                struct.pack_into("<Q", nb, 56, idx_off + delta)
                for k in range(ents):
                    o = idx_off + delta + 24 * k + 8
                    po, = struct.unpack_from("<Q", nb, o)
                    if po > bp:
                        struct.pack_into("<Q", nb, o, po + delta)
            yield f"q0v.audio_bomb#{seed}", bytes(nb)


# ------------------------------------------------------------------ q0s / q1s

def _q0_container(data: bytes):
    """-> (prefix_without_len, body, packed) or None. prefix includes magic+version(+body version)."""
    if len(data) < 6 or data[:4] not in (b"Q0S\0", b"Q1S\0"):
        return None
    ver, = struct.unpack_from("<H", data, 4)
    packed = (data[:4] == b"Q1S\0" and ver == 900) or (data[:4] == b"Q0S\0" and ver == 42)
    if packed:
        if len(data) < 12:
            return None
        try:
            body = zlib.decompress(data[12:], -15)
        except zlib.error:
            return None
        return data[:8], body, True
    return data[:6], data[6:], False


def _q0_pack(prefix: bytes, body: bytes, packed: bool, body_len: int | None = None) -> bytes:
    if not packed:
        return prefix + body
    c = zlib.compressobj(6, zlib.DEFLATED, -15)
    z = c.compress(body) + c.flush()
    return prefix + struct.pack("<I", (len(body) if body_len is None else body_len) & 0xFFFFFFFF) + z


def mutate_q0(data: bytes, rng: random.Random, seed: int):
    c = _q0_container(data)
    if c is None:
        return
    prefix, body, packed = c
    v1 = not packed and struct.unpack_from("<H", data, 4)[0] == 1
    # body header: u16 flags, u16 asset_count, u16 q0rg_count, str16 name, u16 fps, u16 w, u16 h, u16 entry
    for i in range(6):
        b = bytearray(body)
        for _ in range(rng.choice([1, 2])):
            off = rng.choice([0, 2, 4, 6] if not v1 else [0, 2, 4, 6, 8, 10, 12])
            if off + 2 <= len(b):
                _put(b, off, "<H", hostile(16, rng, len(body)))
        yield f"q0.body_header#{seed}.{i}", _q0_pack(prefix, bytes(b), packed)
    for i in range(6):  # hostile u16/u32 counts/lengths anywhere in the body, framing intact
        yield f"q0.body_words#{seed}.{i}", _q0_pack(prefix, _scribble(body, rng, rng.choice([1, 2, 4])), packed)
    for i in range(2):
        cut = rng.randrange(len(body) + 1) if body else 0
        yield f"q0.body_trunc{cut}#{seed}.{i}", _q0_pack(prefix, body[:cut], packed)
    yield f"q0.body_junk#{seed}", _q0_pack(prefix, body + bytes(rng.getrandbits(8) for _ in range(64)), packed)
    if packed:
        for i in range(3):  # declared body_len vs real (framing break)
            bl = hostile(32, rng, len(body))
            yield f"q0.body_len{bl}#{seed}.{i}", _q0_pack(prefix, body, True, bl)
        bv = bytearray(prefix)  # inner body version
        _put(bv, 6, "<H", rng.choice([0, 1, 2, 51, 52, 899, 900, 0xFFFF, rng.getrandbits(16)]))
        yield f"q0.inner_version#{seed}", _q0_pack(bytes(bv), body, True)
    for v in rng.sample([0, 1, 2, 3, 20, 21, 41, 42, 43, 51, 52, 899, 900, 901, 0xFFFF], 3):
        b = bytearray(data)
        _put(b, 4, "<H", v)
        yield f"q0.version{v}", bytes(b)


# ------------------------------------------------------------------ MIDI

def vlq(n: int) -> bytes:
    n &= 0x0FFFFFFF if n >= 0 else 0
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def _rd_vlq(b: bytes, p: int):
    v = 0
    for _ in range(4):
        if p >= len(b):
            raise ValueError
        c = b[p]
        p += 1
        v = (v << 7) | (c & 0x7F)
        if not c & 0x80:
            return v, p
    raise ValueError


def midi_chunks(data: bytes):
    off = 12 if data[:4] == b"RIFF" else 0
    if data[off:off + 4] == b"RMID":
        off += 4
    if data[:4] == b"RIFF":  # RMID: find 'data' chunk
        p = 12
        while p + 8 <= len(data):
            cid, ln = data[p:p + 4], struct.unpack_from("<I", data, p + 4)[0]
            if cid == b"data":
                return midi_chunks(data[p + 8:p + 8 + ln])
            p += 8 + ln + (ln & 1)
        return []
    out, p = [], 0
    while p + 8 <= len(data):
        cid, ln = data[p:p + 4], struct.unpack_from(">I", data, p + 4)[0]
        out.append([cid, data[p + 8:p + 8 + ln]])
        p += 8 + ln
    return out


def midi_events(trk: bytes):
    """-> list of [delta, status, payload] with explicit status; meta payload = type + data, sysex = data."""
    ev, p, run = [], 0, None
    try:
        while p < len(trk):
            d, p = _rd_vlq(trk, p)
            s = trk[p]
            if s & 0x80:
                p += 1
                if s < 0xF0:
                    run = s
            else:
                if run is None:
                    break
                s = run
            if s == 0xFF:
                t = trk[p]
                ln, q = _rd_vlq(trk, p + 1)
                ev.append([d, s, bytes([t]) + trk[q:q + ln]])
                p = q + ln
            elif s in (0xF0, 0xF7):
                ln, q = _rd_vlq(trk, p)
                ev.append([d, s, trk[q:q + ln]])
                p = q + ln
            else:
                k = 1 if (s & 0xF0) in (0xC0, 0xD0) else 2
                ev.append([d, s, trk[p:p + k]])
                p += k
    except (ValueError, IndexError):
        pass
    return ev


def midi_track_bytes(ev, overrides=None) -> bytes:
    out = bytearray()
    for i, (d, s, pl) in enumerate(ev):
        o = (overrides or {}).get(i, {})
        out += o.get("delta_raw", vlq(d))
        out.append(s)
        if s == 0xFF:
            pl = pl or b"\x01"
            out.append(pl[0])
            out += o.get("len_raw", vlq(len(pl) - 1))
            out += pl[1:]
        elif s in (0xF0, 0xF7):
            out += o.get("len_raw", vlq(len(pl)))
            out += pl
        else:
            out += pl
    return bytes(out)


def midi_file(hdr: bytes, tracks, hdr_len=None, trk_lens=None) -> bytes:
    out = b"MThd" + struct.pack(">I", len(hdr) if hdr_len is None else hdr_len) + hdr
    for i, t in enumerate(tracks):
        ln = len(t) if not trk_lens or i not in trk_lens else trk_lens[i]
        out += b"MTrk" + struct.pack(">I", ln & 0xFFFFFFFF) + t
    return out


def mutate_midi(data: bytes, rng: random.Random, seed: int):
    ch = midi_chunks(data)
    if not ch or ch[0][0] != b"MThd" or len(ch[0][1]) < 6:
        return
    hdr = ch[0][1]
    tracks = [midi_events(c[1]) for c in ch[1:] if c[0] == b"MTrk"]
    if not tracks:
        return
    raw = [midi_track_bytes(t) for t in tracks]
    for i in range(4):  # header fields (format, ntrks, division)
        h = bytearray(hdr)
        off = rng.choice([0, 2, 4, 4])
        _put(h, off, ">H", rng.choice([hostile(16, rng, len(tracks)), 0xE700 | rng.randrange(256), 0x8000, 0xE200, 0x0000]))
        yield f"midi.header@{off}#{seed}.{i}", midi_file(bytes(h), raw)
    yield f"midi.hdrlen#{seed}", midi_file(hdr + bytes(rng.choice([0, 4, 100])), raw, hdr_len=rng.choice([0, 5, 0xFFFFFFFF, len(hdr) + 4]))
    for i in range(3):  # chunk length vs. content (framing break)
        k = rng.randrange(len(raw))
        yield f"midi.trklen{k}#{seed}.{i}", midi_file(hdr, raw, trk_lens={k: hostile(32, rng, len(raw[k]))})
    for i in range(8):  # inner VLQs and payloads, chunk lengths recomputed
        k = rng.randrange(len(tracks))
        ev = [list(e) for e in tracks[k]]
        if not ev:
            continue
        j = rng.randrange(len(ev))
        mode = rng.choice(["delta", "delta_overlong", "len_huge", "len_overlong", "payload_big", "payload_empty",
                           "drop_eot", "status_only", "orphan_data"])
        ov = {}
        if mode == "delta":
            ev[j][0] = rng.choice([0x0FFFFFFF, 0x0FFFFFFE, 1 << 21])
        elif mode == "delta_overlong":
            ov[j] = {"delta_raw": b"\x80\x80\x80\x80\x80\x00"}
        elif mode == "len_huge":
            m = [x for x, e in enumerate(ev) if e[1] in (0xFF, 0xF0, 0xF7)]
            if m:
                j = rng.choice(m)
                ov[j] = {"len_raw": vlq(rng.choice([0x0FFFFFFF, 0x7F, 0x3FFF, len(raw[k])]))}
        elif mode == "len_overlong":
            m = [x for x, e in enumerate(ev) if e[1] in (0xFF, 0xF0, 0xF7)]
            if m:
                j = rng.choice(m)
                ov[j] = {"len_raw": b"\xff\xff\xff\xff\x7f"}
        elif mode == "payload_big":
            m = [x for x, e in enumerate(ev) if e[1] == 0xFF] or [j]
            j = rng.choice(m)
            ev[j] = [ev[j][0], 0xFF, bytes([rng.choice([1, 3, 0x51, 0x58, 0x59, 0x54, 0x7F, 0x20, 0x21])]) + bytes(rng.choice([0, 1, 2, 5, 70000]))]
        elif mode == "payload_empty":
            m = [x for x, e in enumerate(ev) if e[1] == 0xFF] or [j]
            j = rng.choice(m)
            ev[j] = [ev[j][0], 0xFF, bytes([rng.choice([0x51, 0x58, 0x59, 0x54, 0x00, 0x20, 0x21, 0x2F])])]
        elif mode == "drop_eot":
            ev = [e for e in ev if not (e[1] == 0xFF and e[2][:1] == b"\x2f")]
        elif mode == "status_only":
            m = [x for x, e in enumerate(ev) if e[1] < 0xF0] or [j]
            j = rng.choice(m)
            ev[j][2] = b""
        elif mode == "orphan_data":
            ev.insert(0, [0, 0x40, b"\x40"])  # data byte where a status is required
        t = list(raw)
        t[k] = midi_track_bytes(ev, ov)
        yield f"midi.{mode}.t{k}e{j}#{seed}.{i}", midi_file(hdr, t)
    # event flood and track-count flood, valid framing
    n = rng.choice([20000, 600000])
    note = vlq(0) + b"\x90\x3c\x40"
    yield f"midi.event_flood{n}#{seed}", midi_file(hdr, [note * n + b"\x00\xff\x2f\x00"])
    nt = rng.choice([2000, 65535])
    h = bytearray(hdr)
    _put(h, 0, ">H", 1)
    _put(h, 2, ">H", nt)
    yield f"midi.track_flood{nt}#{seed}", midi_file(bytes(h), [b"\x00\xff\x2f\x00"] * nt)


# ------------------------------------------------------------------ FLP

def flp_split(data: bytes):
    """-> (hdr6, events [(id, payload)], tail) or None."""
    if data[:4] != b"FLhd" or len(data) < 22:
        return None
    hl, = struct.unpack_from("<I", data, 4)
    p = 8 + hl
    if data[p:p + 4] != b"FLdt":
        return None
    dl, = struct.unpack_from("<I", data, p + 4)
    p += 8
    end = min(len(data), p + dl)
    ev = []
    while p < end:
        eid = data[p]
        p += 1
        if eid < 64:
            ev.append((eid, data[p:p + 1])); p += 1
        elif eid < 128:
            ev.append((eid, data[p:p + 2])); p += 2
        elif eid < 192:
            ev.append((eid, data[p:p + 4])); p += 4
        else:
            ln, sh = 0, 0
            while p < end:
                c = data[p]; p += 1
                ln |= (c & 0x7F) << sh; sh += 7
                if not c & 0x80:
                    break
            ev.append((eid, data[p:p + ln])); p += ln
    return data[8:8 + hl], ev, data[end:]


def leb(n: int) -> bytes:
    out = bytearray()
    while True:
        c = n & 0x7F
        n >>= 7
        out.append(c | (0x80 if n else 0))
        if not n:
            return bytes(out)


def flp_event(eid: int, pl: bytes, len_raw: bytes | None = None) -> bytes:
    if eid >= 192:
        return bytes([eid]) + (leb(len(pl)) if len_raw is None else len_raw) + pl
    return bytes([eid]) + pl


def flp_file(hdr: bytes, body: bytes, dl=None, hl=None) -> bytes:
    return (b"FLhd" + struct.pack("<I", len(hdr) if hl is None else hl) + hdr +
            b"FLdt" + struct.pack("<I", (len(body) if dl is None else dl) & 0xFFFFFFFF) + body)


def mutate_flp(data: bytes, rng: random.Random, seed: int):
    s = flp_split(data)
    if s is None:
        return
    hdr, ev, _ = s
    if not ev:
        return
    body = b"".join(flp_event(i, p) for i, p in ev)
    for i in range(3):  # header: format, channel count, ppq
        h = bytearray(hdr)
        if len(h) >= 6:
            _put(h, rng.choice([0, 2, 4]), "<H", hostile(16, rng, len(ev)))
        yield f"flp.header#{seed}.{i}", flp_file(bytes(h), body)
    yield f"flp.hdrlen#{seed}", flp_file(hdr, body, hl=rng.choice([0, 4, 0xFFFFFFFF, 7]))
    for i in range(2):
        yield f"flp.dtlen#{seed}.{i}", flp_file(hdr, body, dl=hostile(32, rng, len(body)))
    for i in range(12):
        e = list(ev)
        j = rng.randrange(len(e))
        eid, pl = e[j]
        mode = rng.choice(["value", "value", "data_words", "data_trunc", "data_big", "data_odd", "utf16_bad",
                           "varint_overlong", "varint_huge", "varint_64", "reorder", "drop", "dup_struct"])
        raw = {}
        if mode == "value":
            m = [x for x, (a, _) in enumerate(e) if a < 192] or [j]
            j = rng.choice(m)
            eid, pl = e[j]
            bits = 8 * len(pl)
            if bits:
                e[j] = (eid, hostile(bits, rng, len(ev)).to_bytes(len(pl), "little"))
        else:
            m = [x for x, (a, _) in enumerate(e) if a >= 192] or [j]
            j = rng.choice(m)
            eid, pl = e[j]
            if eid < 192:
                pass
            elif mode == "data_words":
                e[j] = (eid, _scribble(pl, rng, rng.choice([1, 2, 4])) if pl else pl)
            elif mode == "data_trunc":
                e[j] = (eid, pl[:rng.randrange(len(pl) + 1)] if pl else pl)
            elif mode == "data_big":
                e[j] = (eid, pl + bytes(rng.choice([1, 4096, 300000])))
            elif mode == "data_odd":
                e[j] = (eid, pl + b"\x41")
            elif mode == "utf16_bad":
                e[j] = (eid, b"\x00\xd8\x41\x00\xff\xdf" * rng.choice([1, 50]) + b"\x00")
            elif mode == "varint_overlong":
                raw[j] = bytes([0x80 | (len(pl) & 0x7F)]) + b"\x80" * 6 + b"\x00"
            elif mode == "varint_huge":
                raw[j] = leb(rng.choice([0xFFFFFFFF, 0x7FFFFFFF, 1 << 40, len(body)]))
            elif mode == "varint_64":
                raw[j] = b"\xff" * 12 + b"\x01"
            elif mode == "reorder":
                e.insert(rng.randrange(len(e) + 1), e.pop(j))
            elif mode == "drop":
                del e[j]
            elif mode == "dup_struct":
                e[j:j] = [e[j]] * rng.choice([2, 500])
        b = b"".join(flp_event(a, p, raw.get(x)) for x, (a, p) in enumerate(e))
        yield f"flp.{mode}.e{j}({eid})#{seed}.{i}", flp_file(hdr, b)
    n = rng.choice([30000, 600000])  # event flood with valid framing (tiny byte events)
    yield f"flp.event_flood{n}#{seed}", flp_file(hdr, b"\x1d\x01" * n)
    n = rng.choice([1000, 70000])  # many channels/patterns: ChanNew (64) / PatNew (65) word events
    yield f"flp.chan_flood{n}#{seed}", flp_file(hdr, b"".join(flp_event(rng.choice([64, 65]), struct.pack("<H", k & 0xFFFF)) for k in range(n)))


# ------------------------------------------------------------------ FLA (CFB and XFL)

def _cfb_layout(data: bytes):
    if data[:8] != bytes.fromhex("d0cf11e0a1b11ae1") or len(data) < 512:
        return None
    shift, = struct.unpack_from("<H", data, 0x1E)
    if shift not in (9, 12):
        return None
    ss = 1 << shift
    nfat, dir0 = struct.unpack_from("<I", data, 0x2C)[0], struct.unpack_from("<I", data, 0x30)[0]
    difat = list(struct.unpack_from("<109I", data, 0x4C))[:nfat]
    fat = []
    for s in difat:
        o = (s + 1) * ss
        if o + ss > len(data):
            return None
        fat += struct.unpack_from(f"<{ss // 4}I", data, o)
    dirs, s, seen = [], dir0, set()
    while s < len(fat) and s not in seen:
        seen.add(s)
        o = (s + 1) * ss
        for k in range(ss // 128):
            dirs.append(o + 128 * k)
        s = fat[s]
    return {"ss": ss, "fat_sectors": difat, "fat": fat, "dirs": dirs}


def mutate_fla_cfb(data: bytes, rng: random.Random, seed: int):
    L = _cfb_layout(data)
    if L is None:
        return
    n = len(data)
    hdr_fields = [(0x18, "H"), (0x1A, "H"), (0x1E, "H"), (0x20, "H"), (0x28, "I"), (0x2C, "I"), (0x30, "I"),
                  (0x38, "I"), (0x3C, "I"), (0x40, "I"), (0x44, "I"), (0x48, "I"), (0x4C, "I")]
    for i in range(4):
        b = bytearray(data)
        off, f = rng.choice(hdr_fields)
        _put(b, off, "<" + f, hostile(8 * struct.calcsize(f), rng, n // L["ss"]))
        yield f"fla.cfb_header@{off:#x}#{seed}.{i}", bytes(b)
    used = [o for o in L["dirs"] if o + 128 <= n and data[o + 0x42] in (1, 2, 5)]
    nd = len(L["dirs"])
    # directory entries: name length, type, left/right/child ids, start sector, stream size
    dfields = [(0x40, "H", 16), (0x42, "B", 8), (0x44, "I", 32), (0x48, "I", 32), (0x4C, "I", 32), (0x74, "I", 32), (0x78, "I", 32), (0x7C, "I", 32)]
    for i in range(10):
        if not used:
            break
        b = bytearray(data)
        o = rng.choice(used)
        off, f, bits = rng.choice(dfields)
        me = L["dirs"].index(o)
        v = rng.choice([hostile(bits, rng, nd), me, 0, 0xFFFFFFFE & ((1 << bits) - 1), rng.randrange(max(nd, 1))])
        _put(b, o + off, "<" + f, v)
        yield f"fla.cfb_dir{me}@{off:#x}={v}#{seed}.{i}", bytes(b)
    for i in range(3):  # FAT chain loops / out of range / free in the middle
        b = bytearray(data)
        fs = rng.choice(L["fat_sectors"])
        k = rng.randrange(L["ss"] // 4)
        idx = L["fat_sectors"].index(fs) * (L["ss"] // 4) + k
        v = rng.choice([idx, max(idx - 1, 0), 0xFFFFFFFF, 0xFFFFFFFD, 0x7FFFFFFF, n // L["ss"] + 5])
        _put(b, (fs + 1) * L["ss"] + 4 * k, "<I", v)
        yield f"fla.cfb_fat{idx}={v:#x}#{seed}.{i}", bytes(b)
    # stream contents: hostile counts/lengths inside stream sectors, CFB framing intact
    streams = [o for o in used if data[o + 0x42] == 2]
    for i in range(6):
        if not streams:
            break
        o = rng.choice(streams)
        start, size = struct.unpack_from("<II", data, o + 0x74)
        if size < 4096 or start >= len(L["fat"]):  # mini-stream streams: scribble the first big sector of the file instead
            lo = L["ss"] * (rng.randrange(1, max(2, n // L["ss"])))
            yield f"fla.cfb_sector_words#{seed}.{i}", _scribble(data, rng, 4, "<", lo, lo + L["ss"])
            continue
        b, s, seen = data, start, set()
        chain = []
        while s < len(L["fat"]) and s not in seen and len(chain) < 64:
            seen.add(s); chain.append(s); s = L["fat"][s]
        sec = rng.choice(chain)
        lo = (sec + 1) * L["ss"]
        yield f"fla.cfb_stream_words@{lo}#{seed}.{i}", _scribble(data, rng, rng.choice([1, 2, 4]), "<", lo, lo + L["ss"])


def _xml_hostile(x: bytes, rng: random.Random) -> bytes:
    import re
    mode = rng.choice(["num", "num", "num", "dup", "deep", "trunc", "attr_flood", "entity"])
    if mode == "num":
        ms = list(re.finditer(rb'="(-?[0-9.]+)"', x))
        if ms:
            b = bytearray(x)
            for m in sorted(rng.sample(ms, min(len(ms), rng.choice([1, 3, 10]))), key=lambda m: -m.start(1)):
                v = rng.choice([b"1e308", b"-1", b"4294967296", b"2147483648", b"NaN", b"-inf", b"", b"abc", b"0", b"99999999999999999999", b"1e-400"])
                b[m.start(1):m.end(1)] = v
            return bytes(b)
    if mode == "dup":
        ms = list(re.finditer(rb"<(\w+)\b[^>]*/>", x))
        if ms:
            m = rng.choice(ms)
            return x[:m.end()] + m.group(0) * rng.choice([1000, 100000]) + x[m.end():]
    if mode == "deep":
        ms = list(re.finditer(rb"<(\w+)\b[^>]*/>", x))
        if ms:
            m = rng.choice(ms)
            d = rng.choice([300, 5000])
            return x[:m.start()] + b"<DOMLayer>" * d + m.group(0) + b"</DOMLayer>" * d + x[m.end():]
    if mode == "trunc":
        return x[:rng.randrange(len(x) + 1)]
    if mode == "attr_flood":
        i = x.find(b"<", x.find(b"?>") + 2)
        j = x.find(b" ", i)
        if i >= 0 and j > i:
            return x[:j] + b"".join(b' a%d="%d"' % (k, k) for k in range(rng.choice([1000, 50000]))) + x[j:]
    if mode == "entity":
        return b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY e "' + b"x" * 1000 + b'">]>' + x.split(b"?>", 1)[-1].replace(b">", b">&e;", 3)
    return x


def mutate_fla_xfl(data: bytes, rng: random.Random, seed: int):
    try:  # Flash writes zips stdlib zipfile rejects; use the project's tolerant reader
        from a2t.zipread import ZipArchive
        z = ZipArchive(data)
        ents = [(e.name, z.read(e)) for e in z.entries if not e.is_dir]
        ents = [(n, d) for n, d in ents if d is not None]
    except Exception:
        return
    if not ents:
        return
    xml = [k for k, (i, _) in enumerate(ents) if i.lower().endswith((".xml", ".xfl"))]
    dat = [k for k, (i, _) in enumerate(ents) if i.lower().endswith(".dat")]

    def rezip(new):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as w:
            for i, d in new:
                w.writestr(i, d)
        return out.getvalue()

    for i in range(10):
        if not xml:
            break
        k = rng.choice(xml)
        new = list(ents)
        new[k] = (ents[k][0], _xml_hostile(ents[k][1], rng))
        yield f"fla.xfl_xml.{ents[k][0]}#{seed}.{i}", rezip(new)
    for i in range(6):
        if not dat:
            break
        k = rng.choice(dat)
        d = bytearray(ents[k][1])
        if len(d) >= 28 and d[:2] in (b"\x03\x05", b"\x03\x03"):
            off = rng.choice([2, 4, 6, 4, 6, 8, 25])
            _put(d, off, "<H" if off < 8 else ("<i" if off < 24 else "<B"), hostile(16 if off < 8 else 8, rng, len(d)))
            if off == 25:
                d[25] = 1
        else:
            d = bytearray(_scribble(bytes(d), rng, 2, "<", 0, 64))
        new = list(ents)
        new[k] = (ents[k][0], bytes(d))
        yield f"fla.xfl_dat.{ents[k][0]}#{seed}.{i}", rezip(new)
    # a bitmap that declares big dimensions with a tiny stream, in a valid zip
    if dat:
        k = rng.choice(dat)
        hdr = struct.pack("<HHHHiiii", 0x0503, 4 * 4000, 4000, 4000, 0, 0, 80000, 80000) + b"\x01\x00"
        new = list(ents)
        new[k] = (ents[k][0], hdr + zlib.compress(bytes(1 << 20)))
        yield f"fla.xfl_dat_big#{seed}", rezip(new)


def mutate_fla(data: bytes, rng: random.Random, seed: int):
    if data[:4] == b"PK\x03\x04":
        yield from mutate_fla_xfl(data, rng, seed)
    else:
        yield from mutate_fla_cfb(data, rng, seed)


MUTATORS = {".q0v": mutate_q0v, ".qvs": mutate_q0v, ".q0s": mutate_q0, ".q1s": mutate_q0, ".flp": mutate_flp,
            ".mid": mutate_midi, ".midi": mutate_midi, ".rmi": mutate_midi, ".fla": mutate_fla}


def structured_mutations(data: bytes, ext: str, seed: int):
    f = MUTATORS.get(ext)
    if f is None:
        return
    rng = random.Random(seed * 7919 + len(data) * 31 + sum(data[:64]))
    yield from f(data, rng, seed)
