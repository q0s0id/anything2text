"""RAR 2.0 decompression (unpack version 20 / 26): Huffman LZ blocks (main / distance / repeat-length tables, 4 old
distances in a ring, "repeat last match" code) and the multimedia (audio) blocks with per-channel adaptive delta
predictors. Pure Python, written from the published behaviour of the format (RARLAB's freeware unrar sources are the
reference implementation; no code taken from them). Solid streams: one ``Rar2Unpacker`` per stream."""
from __future__ import annotations

from .rar5unpack import _Bits, _Huff, Rar5Error

NC, DC, RC, BC, MC = 298, 48, 28, 19, 257
LDECODE = (0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 14, 16, 20, 24, 28, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224)
LBITS = (0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5)
DDECODE = (0, 1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024, 1536, 2048, 3072, 4096,
           6144, 8192, 12288, 16384, 24576, 32768, 49152, 65536, 98304, 131072, 196608, 262144, 327680, 393216, 458752,
           524288, 589824, 655360, 720896, 786432, 851968, 917504, 983040)
DBITS = (0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13, 14, 14, 15, 15,
         16, 16, 16, 16, 16, 16, 16, 16, 16, 16, 16, 16, 16, 16)
SDDECODE = (0, 4, 8, 16, 32, 64, 128, 192)
SDBITS = (2, 2, 3, 4, 5, 6, 6, 6)


class Rar2Error(ValueError):
    pass


class _Audio:
    __slots__ = ("k", "d1", "d2", "d3", "d4", "last_delta", "dif", "count", "last_char")

    def __init__(self):
        self.k = [0, 0, 0, 0, 0]
        self.d1 = self.d2 = self.d3 = self.d4 = 0
        self.last_delta = 0
        self.dif = [0] * 11
        self.count = 0
        self.last_char = 0


def _sbyte(v: int) -> int:
    v &= 0xFF
    return v - 256 if v >= 128 else v


class Rar2Unpacker:
    def __init__(self):
        self.hist = bytearray()
        self.old = [0, 0, 0, 0]
        self.old_ptr = 0
        self.last_dist = 0
        self.last_len = 0
        self.old_table = bytearray(MC * 4)
        self.tables_read = False
        self.audio = False
        self.channels = 1
        self.cur_channel = 0
        self.channel_delta = 0
        self.aud = [_Audio() for _ in range(4)]
        self.md = [None] * 4
        self.tables = None
        self.stats = {"lz_blocks": 0, "audio_blocks": 0}

    def _read_tables(self, br: _Bits):
        if br.pos > br.nbits:
            raise Rar2Error("tables past the end of the data")
        bits = br.get16()
        self.audio = bool(bits & 0x8000)
        if not bits & 0x4000:
            self.old_table = bytearray(MC * 4)
        br.pos += 2
        if self.audio:
            self.stats["audio_blocks"] += 1
            self.channels = ((bits >> 12) & 3) + 1
            if self.cur_channel >= self.channels:
                self.cur_channel = 0
            br.pos += 2
            size = MC * self.channels
        else:
            self.stats["lz_blocks"] += 1
            size = NC + DC + RC
        bl = []
        for _ in range(BC):
            bl.append(br.get16() >> 12)
            br.pos += 4
        bc = _Huff(bl)
        t = bytearray()
        old = self.old_table
        while len(t) < size:
            if br.pos > br.nbits + 64:
                raise Rar2Error("tables run past the data")
            n = bc.decode(br)
            if n < 16:
                t.append((n + old[len(t)]) & 0xF)
            elif n == 16:
                c = (br.get16() >> 14) + 3
                br.pos += 2
                if not t:
                    raise Rar2Error("repeat with no previous length")
                t.extend([t[-1]] * min(c, size - len(t)))
            else:
                if n == 17:
                    c = (br.get16() >> 13) + 3
                    br.pos += 3
                else:
                    c = (br.get16() >> 9) + 11
                    br.pos += 7
                t.extend(bytes(min(c, size - len(t))))
        self.tables_read = True
        if self.audio:
            for i in range(self.channels):
                self.md[i] = _Huff(t[i * MC:(i + 1) * MC])
        else:
            self.tables = (_Huff(t[:NC]), _Huff(t[NC:NC + DC]), _Huff(t[NC + DC:]))
        old[:size] = t

    def _decode_audio(self, delta: int) -> int:
        v = self.aud[self.cur_channel]
        v.count += 1
        v.d4 = v.d3
        v.d3 = v.d2
        v.d2 = v.last_delta - v.d1
        v.d1 = v.last_delta
        k = v.k
        pch = 8 * v.last_char + k[0] * v.d1 + k[1] * v.d2 + k[2] * v.d3 + k[3] * v.d4 + k[4] * self.channel_delta
        pch = (pch >> 3) & 0xFF
        ch = pch - delta
        d = _sbyte(delta) << 3
        cd = self.channel_delta
        dif = v.dif
        dif[0] += abs(d)
        dif[1] += abs(d - v.d1)
        dif[2] += abs(d + v.d1)
        dif[3] += abs(d - v.d2)
        dif[4] += abs(d + v.d2)
        dif[5] += abs(d - v.d3)
        dif[6] += abs(d + v.d3)
        dif[7] += abs(d - v.d4)
        dif[8] += abs(d + v.d4)
        dif[9] += abs(d - cd)
        dif[10] += abs(d + cd)
        self.channel_delta = v.last_delta = _sbyte(ch - v.last_char)
        v.last_char = ch
        if (v.count & 0x1F) == 0:
            mn = dif[0]
            nm = 0
            dif[0] = 0
            for j in range(1, 11):
                if dif[j] < mn:
                    mn = dif[j]
                    nm = j
                dif[j] = 0
            if nm:
                i = (nm - 1) >> 1  # K1..K5 (K5 weights the inter-channel delta)
                if nm & 1:
                    if k[i] >= -16:
                        k[i] -= 1
                elif k[i] < 16:
                    k[i] += 1
        return ch & 0xFF

    def _copy(self, length: int, dist: int):
        self.last_dist = self.old[self.old_ptr & 3] = dist
        self.old_ptr += 1
        self.last_len = length
        hist = self.hist
        n = len(hist)
        src = n - dist
        if src < 0:
            pad = min(-src, length)
            hist += bytes(pad)
            length -= pad
            n = len(hist)
            src = n - dist
        if length <= 0:
            return
        if dist >= length:
            hist += hist[src:src + length]
        else:
            chunk = hist[src:n]
            reps, rest = divmod(length, dist)
            hist += chunk * reps + chunk[:rest]

    def unpack(self, packed: bytes, size: int, solid: bool = False) -> bytes:
        if not solid:
            self.__init__()
        else:
            self.stats = {"lz_blocks": 0, "audio_blocks": 0}
        br = _Bits(packed)
        start = len(self.hist)
        hist = self.hist
        end = start + size
        limit = br.nbits + 256
        try:
            if not solid or not self.tables_read:
                self._read_tables(br)
            while len(hist) < end:
                if br.pos > limit:
                    break
                if self.audio:
                    n = self.md[self.cur_channel].decode(br)
                    if n == 256:
                        self._read_tables(br)
                        continue
                    hist.append(self._decode_audio(n))
                    self.cur_channel += 1
                    if self.cur_channel == self.channels:
                        self.cur_channel = 0
                    continue
                ld, dd, rd = self.tables
                n = ld.decode(br)
                if n < 256:
                    hist.append(n)
                elif n > 269:
                    n -= 270
                    length = LDECODE[n] + 3
                    b = LBITS[n]
                    if b:
                        length += br.get16() >> (16 - b)
                        br.pos += b
                    dn = dd.decode(br)
                    dist = DDECODE[dn] + 1
                    b = DBITS[dn]
                    if b:
                        dist += br.get16() >> (16 - b)
                        br.pos += b
                    if dist >= 0x2000:
                        length += 1
                        if dist >= 0x40000:
                            length += 1
                    self._copy(length, dist)
                elif n == 269:
                    self._read_tables(br)
                elif n == 256:
                    self._copy(self.last_len, self.last_dist)
                elif n < 261:
                    dist = self.old[(self.old_ptr - (n - 256)) & 3]
                    ln = rd.decode(br)
                    length = LDECODE[ln] + 2
                    b = LBITS[ln]
                    if b:
                        length += br.get16() >> (16 - b)
                        br.pos += b
                    if dist >= 0x101:
                        length += 1
                        if dist >= 0x2000:
                            length += 1
                            if dist >= 0x40000:
                                length += 1
                    self._copy(length, dist)
                else:
                    n -= 261
                    dist = SDDECODE[n] + 1
                    b = SDBITS[n]
                    if b:
                        dist += br.get16() >> (16 - b)
                        br.pos += b
                    self._copy(2, dist)
            # tables for the next solid member may follow the data
            if br.pos + 5 * 8 <= br.nbits:
                save = br.pos
                if self.audio:
                    if self.md[self.cur_channel].decode(br) == 256:
                        self._read_tables(br)
                    else:
                        br.pos = save
                elif self.tables and self.tables[0].decode(br) == 269:
                    self._read_tables(br)
        except (Rar5Error, IndexError, TypeError) as ex:
            raise Rar2Error(f"RAR 2.0 data error: {ex}") from None
        out = bytes(hist[start:end])
        if len(hist) > (16 << 20):
            keep = 4 << 20
            del hist[:len(hist) - keep]
        return out
