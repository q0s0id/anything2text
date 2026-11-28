"""Clean-room LZX decompressor (stdlib only) for Microsoft Cabinet folders and CHM (ITSF) content.

Written from Microsoft's published format descriptions (the Cabinet SDK "LZX Data Compression Format" text and
[MS-PATCH] "LZX DELTA Compression and Decompression", sections on the bitstream, block types, pretree-coded path
lengths, position slots, repeated offsets and E8 call translation); no code from libmspack / cabextract / 7-Zip /
Wine was copied or translated.

Stream summary:

* the bitstream is a sequence of 16-bit little-endian words, each consumed most-significant bit first;
* output is produced in 32 KiB frames; after every frame the input realigns to a 16-bit boundary; matches do not cross
  frame ends (a decoder error, as in the reference decoders) — except at the very end of the requested output: CHM
  compilers encode whole frames, so the last match may run past the declared length (the excess is dropped);
* at the start (and after every CHM reset) one bit selects E8 call translation, followed by a 32-bit translation size;
* blocks: 3-bit type (1 verbatim, 2 aligned offset, 3 uncompressed) + 24-bit uncompressed size; aligned blocks first
  carry an 8-symbol aligned-offset tree (3-bit lengths); verbatim and aligned blocks carry the main tree (256 literals +
  8 * position slots) and the 249-symbol length tree, each delta-coded against the previous block's lengths through a
  20-symbol pretree; uncompressed blocks realign, carry R0/R1/R2 (3 x LE32) and raw bytes (+1 pad byte if odd);
* main symbols >= 256 encode a 3-bit length header (7 -> + length-tree symbol) and a position slot; slots 0-2 are the
  repeated offsets R0/R1/R2, other slots carry extra bits (low 3 bits Huffman-coded in aligned blocks when >= 3);
* E8 translation (frames before the 32768th, frames longer than 10 bytes) is undone on the output copy, the history
  window keeps the untranslated bytes.

Every read is bounds-checked; damaged input raises ``LzxError`` (a ValueError). Each loop iteration consumes input or
produces output, so decoding cannot hang; work is bounded by the output size."""
from __future__ import annotations

__all__ = ["LzxError", "decompress", "position_slots"]

FRAME = 32768
_SLOTS = {15: 30, 16: 32, 17: 34, 18: 36, 19: 38, 20: 42, 21: 50, 22: 66, 23: 98, 24: 162, 25: 290}
_EXTRA = []
_BASE = []
_b = 0
for _i in range(290):
    _e = 0 if _i < 4 else min((_i - 2) >> 1, 17)
    _EXTRA.append(_e)
    _BASE.append(_b)
    _b += 1 << _e
del _b, _i, _e


class LzxError(ValueError):
    pass


def position_slots(window_bits: int) -> int:
    if window_bits not in _SLOTS:
        raise LzxError(f"unsupported LZX window size 2^{window_bits}")
    return _SLOTS[window_bits]


def _table(lens, name):
    """Canonical Huffman decode table indexed by the next 16 bits -> (symbol << 5) | length; -1 = unused code.
    Returns None for an empty tree (all lengths zero)."""
    counts = [0] * 17
    for ln in lens:
        counts[ln] += 1
    counts[0] = 0
    if not any(counts):
        return None
    code, nxt = 0, [0] * 17
    for ln in range(1, 17):
        code = (code + counts[ln - 1]) << 1
        nxt[ln] = code
    # oversubscription check
    left = 1
    for ln in range(1, 17):
        left = (left << 1) - counts[ln]
        if left < 0:
            raise LzxError(f"{name} tree is oversubscribed")
    tbl = [-1] * 65536
    for sym, ln in enumerate(lens):
        if ln:
            c = nxt[ln]
            nxt[ln] += 1
            a = c << (16 - ln)
            b = a + (1 << (16 - ln))
            tbl[a:b] = [(sym << 5) | ln] * (b - a)
    return tbl


class _Bits:
    """MSB-first reader over 16-bit LE words. ``s`` is the input with each word byte-swapped (+ zero padding)."""
    __slots__ = ("raw", "s", "bp", "end")

    def __init__(self, raw):
        raw = bytes(raw)
        self.raw = raw
        n = len(raw)
        sw = bytearray(raw + (b"\0" if n & 1 else b""))
        sw[0::2], sw[1::2] = sw[1::2], sw[0::2]
        self.s = bytes(sw) + bytes(8)
        self.bp = 0
        self.end = n * 8

    def read(self, k):
        if not k:
            return 0
        bp = self.bp
        if bp + k > self.end + 16:  # a little slack: the last word may be padded
            raise LzxError("input truncated")
        i = bp >> 3
        v = int.from_bytes(self.s[i:i + 4], "big")
        self.bp = bp + k
        return (v >> (32 - (bp & 7) - k)) & ((1 << k) - 1)

    def sym(self, tbl, name):
        if tbl is None:
            raise LzxError(f"symbol from the empty {name} tree")
        bp = self.bp
        if bp >= self.end + 16:
            raise LzxError("input truncated")
        i = bp >> 3
        v = (int.from_bytes(self.s[i:i + 3], "big") >> (8 - (bp & 7))) & 0xFFFF
        e = tbl[v]
        if e < 0:
            raise LzxError(f"invalid {name} code")
        self.bp = bp + (e & 31)
        return e >> 5

    def align16(self, force=False):
        r = self.bp & 15
        if r:
            self.bp += 16 - r
        elif force:
            self.bp += 16


def _read_lengths(br, lens, first, last):
    pre = [br.read(4) for _ in range(20)]
    pt = _table(pre, "pretree")
    x = first
    while x < last:
        z = br.sym(pt, "pretree")
        if z == 17:
            run = 4 + br.read(4)
            v = 0
        elif z == 18:
            run = 20 + br.read(5)
            v = 0
        elif z == 19:
            run = 4 + br.read(1)
            z = br.sym(pt, "pretree")
            if z > 16:
                raise LzxError("bad pretree run symbol")
            v = (lens[x] - z) % 17
        else:
            lens[x] = (lens[x] - z) % 17
            x += 1
            continue
        if x + run > last:
            raise LzxError("pretree run past the end of the tree")
        lens[x:x + run] = [v] * run
        x += run


def _e8(buf, frame_off, size):
    """Undo E8 call translation on one frame (bytearray, modified in place)."""
    n = len(buf)
    if n <= 10:
        return
    i = buf.find(0xE8, 0, n - 10)
    while i >= 0:
        a = int.from_bytes(buf[i + 1:i + 5], "little", signed=True)
        cur = frame_off + i
        if -cur <= a < size:
            rel = a - cur if a >= 0 else a + size
            buf[i + 1:i + 5] = (rel & 0xFFFFFFFF).to_bytes(4, "little")
        i = buf.find(0xE8, i + 5, n - 10)


def decompress(src, out_size: int, window_bits: int, reset_interval_frames: int = 0, frame_offsets=None, wim: bool = False):
    """Decode ``out_size`` bytes of an LZX stream.

    ``wim``: the WIM variant (one chunk of a WIM resource, decoded independently): no E8 header (translation is
    always on with a 12000000-byte translation size), block sizes are a 1-bit "default 32768" flag else 16 bits (+8
    more bits for windows >= 64 KiB), and the chunk is a single unit (no 32 KiB frame realignment).

    ``window_bits``: 15..21 (CAB) or up to 25. ``reset_interval_frames``: CHM-style full state reset every N frames
    (0 = never). ``frame_offsets``: optional expected input byte offset of every frame start (a CHM reset table
    lists one per frame); a frame that starts anywhere else raises LzxError (damage / wrong reset interval)."""
    nslots = position_slots(window_bits)
    nmain = 256 + 8 * nslots
    br = _Bits(src)
    win = bytearray()
    out = []
    main_len = [0] * nmain
    len_len = [0] * 249
    main_t = len_t = al_t = None
    r0 = r1 = r2 = 1
    btype = 0
    blen = 0
    remaining = 0
    e8_size = 0
    header_read = False
    frame = 0
    pos = 0
    rawsrc = br.raw
    if wim:
        e8_size = 12000000
        header_read = True
    while pos < out_size:
        if reset_interval_frames and frame % reset_interval_frames == 0 and frame:
            if remaining:
                raise LzxError(f"block continues across the reset at frame {frame}")
            main_len = [0] * nmain
            len_len = [0] * 249
            main_t = len_t = al_t = None
            r0 = r1 = r2 = 1
            header_read = False
        if frame_offsets is not None and frame < len(frame_offsets) and br.bp != frame_offsets[frame] * 8:
            raise LzxError(f"frame {frame} starts at input byte {br.bp / 8:g}, the reset table says {frame_offsets[frame]}")
        if not header_read:
            e8_size = (br.read(16) << 16 | br.read(16)) if br.read(1) else 0
            header_read = True
        fend = out_size if wim else min(pos + FRAME, out_size)
        fstart = pos
        while pos < fend:
            if remaining == 0:
                btype = br.read(3)
                if not wim:
                    remaining = br.read(16) << 8 | br.read(8)
                elif br.read(1):
                    remaining = FRAME
                else:
                    remaining = br.read(16)
                    if window_bits >= 16:
                        remaining = remaining << 8 | br.read(8)
                if btype == 2:
                    al = [br.read(3) for _ in range(8)]
                    al_t = _table(al, "aligned")
                if btype in (1, 2):
                    _read_lengths(br, main_len, 0, 256)
                    _read_lengths(br, main_len, 256, nmain)
                    main_t = _table(main_len, "main")
                    _read_lengths(br, len_len, 0, 249)
                    len_t = _table(len_len, "length")
                elif btype == 3:
                    br.align16(force=True)
                    q = br.bp >> 3
                    if q + 12 > len(rawsrc):
                        raise LzxError("uncompressed block header truncated")
                    r0, r1, r2 = (int.from_bytes(rawsrc[q + k:q + k + 4], "little") for k in (0, 4, 8))
                    br.bp = (q + 12) * 8
                else:
                    raise LzxError(f"invalid block type {btype}")
                if remaining == 0:
                    raise LzxError("zero-length block")
                blen = remaining
            run = min(remaining, fend - pos)
            target = pos + run
            if btype == 3:
                q = br.bp >> 3
                if q + run > len(rawsrc):
                    raise LzxError("uncompressed block truncated")
                win += rawsrc[q:q + run]
                pos += run
                remaining -= run
                q += run
                if remaining == 0 and blen & 1:
                    q += 1  # odd-sized uncompressed blocks are followed by one pad byte
                br.bp = q * 8
                continue
            aligned = btype == 2
            sym = br.sym
            read = br.read
            while pos < target:
                m = sym(main_t, "main")
                if m < 256:
                    win.append(m)
                    pos += 1
                    continue
                m -= 256
                ln = m & 7
                if ln == 7:
                    ln += sym(len_t, "length")
                ln += 2
                slot = m >> 3
                if slot == 0:
                    off = r0
                elif slot == 1:
                    off = r1
                    r1 = r0
                    r0 = off
                elif slot == 2:
                    off = r2
                    r2 = r0
                    r0 = off
                else:
                    ex = _EXTRA[slot]
                    off = _BASE[slot] - 2
                    if aligned and ex >= 3:
                        if ex > 3:
                            off += read(ex - 3) << 3
                        off += sym(al_t, "aligned")
                    elif ex:
                        off += read(ex)
                    r2, r1, r0 = r1, r0, off
                if off > pos or off <= 0:
                    raise LzxError(f"match offset {off} before the start of the output (position {pos})")
                if pos + ln > fend and fend != out_size:
                    raise LzxError(f"match runs past the frame end (position {pos}, length {ln})")
                p = pos - off
                if off >= ln:
                    win += win[p:p + ln]
                else:
                    chunk = win[p:pos]
                    qq, rr = divmod(ln, off)
                    win += chunk * qq + chunk[:rr]
                pos += ln
            # the last match may have overrun this run (but not the frame): charge the block for it
            over = pos - target
            remaining -= run
            if over and fend != out_size:
                if over > remaining:
                    raise LzxError("match runs past the end of its block")
                remaining -= over
        fb = bytearray(win[fstart:fend])
        if e8_size and frame < 32768:
            _e8(fb, fstart, e8_size)
        out.append(fb)
        frame += 1
        if btype != 3 or remaining == 0:  # byte-mode (inside an uncompressed block) needs no realignment
            br.align16()
    return b"".join(out)

