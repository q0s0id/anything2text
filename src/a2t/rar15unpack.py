"""RAR 1.5 decompression (unpack version 15, archives written by RAR 1.50 - 1.54 / 1.55 and RAR 1.5x comments):
an adaptive scheme with no transmitted tables. A flag byte (itself coded through an adaptive "move up on use" byte
ranking) selects, per item, a literal, a short match or a long match; literals and the high distance bits are coded
as positions in adaptively re-sorted symbol lists read with fixed piecewise code tables that are chosen by running
averages; after 16 literals in a row the stream switches to a pure-literal mode with an escape. Pure Python, written
from the published behaviour of the format (RARLAB's freeware unrar sources are the reference implementation; no code
taken from them). Also the RAR 1.5 member cipher (``rar15_decrypt``). Solid streams: one ``Rar15Unpacker`` per stream."""
from __future__ import annotations

from .rar5unpack import _Bits

# piecewise code tables: (first code length, upper code bounds, first symbol of each length)
L1 = (2, (0x8000, 0xA000, 0xC000, 0xD000, 0xE000, 0xEA00, 0xEE00, 0xF000, 0xF200, 0xF200, 0xFFFF),
      (0, 0, 0, 2, 3, 5, 7, 11, 16, 20, 24, 32, 32))
L2 = (3, (0xA000, 0xC000, 0xD000, 0xE000, 0xEA00, 0xEE00, 0xF000, 0xF200, 0xF240, 0xFFFF),
      (0, 0, 0, 0, 5, 7, 9, 13, 18, 22, 26, 34, 36))
HF0 = (4, (0x8000, 0xC000, 0xE000, 0xF200, 0xF200, 0xF200, 0xF200, 0xF200, 0xFFFF),
       (0, 0, 0, 0, 0, 8, 16, 24, 33, 33, 33, 33, 33))
HF1 = (5, (0x2000, 0xC000, 0xE000, 0xF000, 0xF200, 0xF200, 0xF7E0, 0xFFFF), (0, 0, 0, 0, 0, 0, 4, 44, 60, 76, 80, 80, 127))
HF2 = (5, (0x1000, 0x2400, 0x8000, 0xC000, 0xFA00, 0xFFFF, 0xFFFF, 0xFFFF), (0, 0, 0, 0, 0, 0, 2, 7, 53, 117, 233, 0, 0))
HF3 = (6, (0x0800, 0x2400, 0xEE00, 0xFE80, 0xFFFF, 0xFFFF, 0xFFFF), (0, 0, 0, 0, 0, 0, 0, 2, 16, 218, 251, 0, 0))
HF4 = (8, (0xFF00, 0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF), (0, 0, 0, 0, 0, 0, 0, 0, 0, 255, 0, 0, 0))

SHORT_LEN1 = (1, 3, 4, 4, 5, 6, 7, 8, 8, 4, 4, 5, 6, 6, 4, 0)
SHORT_XOR1 = (0, 0xA0, 0xD0, 0xE0, 0xF0, 0xF8, 0xFC, 0xFE, 0xFF, 0xC0, 0x80, 0x90, 0x98, 0x9C, 0xB0, 0)
SHORT_LEN2 = (2, 3, 3, 3, 4, 4, 5, 6, 6, 4, 4, 5, 6, 6, 4, 0)
SHORT_XOR2 = (0, 0x40, 0x60, 0xA0, 0xD0, 0xE0, 0xF0, 0xF8, 0xFC, 0xC0, 0x80, 0x90, 0x98, 0x9C, 0xB0, 0)


class Rar15Error(ValueError):
    pass


def _crc_table():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC = _crc_table()


def rar15_decrypt(password: str, data: bytes) -> bytes:
    """The RAR 1.5 member cipher: a byte-wise keystream from four 16-bit keys seeded with the password CRC32."""
    import zlib
    pw = password.encode("utf-8")
    c = zlib.crc32(pw) ^ 0xFFFFFFFF  # the CRC register before the final inversion
    k0, k1, k2, k3 = c & 0xFFFF, c >> 16, 0, 0
    for p in pw:
        k2 ^= p ^ (_CRC[p] & 0xFFFF)
        k3 = (k3 + p + (_CRC[p] >> 16)) & 0xFFFF
    k2 &= 0xFFFF
    out = bytearray(data)
    crc = _CRC
    for i in range(len(out)):
        k0 = (k0 + 0x1234) & 0xFFFF
        t = crc[(k0 & 0x1FE) >> 1]
        k1 ^= t & 0xFFFF
        k2 = (k2 - (t >> 16)) & 0xFFFF
        k0 ^= k2
        k3 = ((k3 >> 1) | (k3 << 15)) & 0xFFFF ^ k1
        k3 = ((k3 >> 1) | (k3 << 15)) & 0xFFFF
        k0 ^= k3
        out[i] ^= k0 >> 8
    return bytes(out)


class Rar15Unpacker:
    def __init__(self, window: int = 0x10000):
        self.window = window
        self.hist = bytearray()
        self.old = [-1, -1, -1, -1]
        self.old_ptr = 0
        self.last_dist = -1
        self.last_len = 0
        self.avr_plc_b = self.avr_ln1 = self.avr_ln2 = self.avr_ln3 = self.buf60 = 0
        self.avr_plc = 0x3500
        self.max_dist3 = 0x2001
        self.nhfb = self.nlzb = 0x80
        self.num_huf = 0
        # adaptive symbol lists: high byte = symbol, low byte = use count; ntopl = next free place per count
        self.chset = [i << 8 for i in range(256)]
        self.chset_b = [i << 8 for i in range(256)]
        self.chset_a = list(range(256))
        self.chset_c = [((-i) & 0xFF) << 8 for i in range(256)]
        self.ntopl = [0] * 256
        self.ntopl_b = [0] * 256
        self.ntopl_c = [0] * 256
        self._corr(self.chset_b, self.ntopl_b)
        self.stats = {"literals": 0, "matches": 0}

    @staticmethod
    def _corr(cs, ntp):
        for i in range(7, -1, -1):
            for j in range(32):
                k = (7 - i) * 32 + j
                cs[k] = (cs[k] & ~0xFF) | i
        for i in range(256):
            ntp[i] = 0
        for i in range(6, -1, -1):
            ntp[i] = (7 - i) * 32

    def _num(self, tab) -> int:
        start, dec, pos = tab
        br = self.br
        num = br.get16() & 0xFFF0
        i = 0
        while dec[i] <= num:
            start += 1
            i += 1
        br.pos += start
        return ((num - (dec[i - 1] if i else 0)) >> (16 - start)) + pos[start]

    def _copy(self, dist: int, length: int):
        hist = self.hist
        self.left -= length
        n = len(hist)
        if dist <= 0 or dist > n or dist > self.window:
            hist += bytes(length)
        elif dist >= length:
            hist += hist[n - dist:n - dist + length]
        else:
            chunk = hist[n - dist:]
            reps, rest = divmod(length, dist)
            hist += chunk * reps + chunk[:rest]
        self.stats["matches"] += 1

    def _short_lz(self):
        br = self.br
        self.num_huf = 0
        bf = br.get16()
        if self.lcount == 2:
            br.pos += 1
            if bf >= 0x8000:
                self._copy(self.last_dist, self.last_len)
                return
            bf = (bf << 1) & 0xFFFF
            self.lcount = 0
        bf >>= 8
        if self.avr_ln1 < 37:
            lens, xors, sp = SHORT_LEN1, SHORT_XOR1, 1
        else:
            lens, xors, sp = SHORT_LEN2, SHORT_XOR2, 3
        length = 0
        while True:
            ln = self.buf60 + 3 if length == sp else lens[length]
            if not ((bf ^ xors[length]) & (~(0xFF >> ln) & 0xFF)):
                break
            length += 1
        br.pos += ln
        if length >= 9:
            if length == 9:
                self.lcount += 1
                self._copy(self.last_dist, self.last_len)
                return
            if length == 14:
                self.lcount = 0
                length = self._num(L2) + 5
                dist = (br.get16() >> 1) | 0x8000
                br.pos += 15
                self.last_len, self.last_dist = length, dist
                self._copy(dist, length)
                return
            self.lcount = 0
            save = length
            dist = self.old[(self.old_ptr - (length - 9)) & 3]
            length = self._num(L1) + 2
            if length == 0x101 and save == 10:
                self.buf60 ^= 1
                return
            if dist > 256:
                length += 1
            if dist >= self.max_dist3:
                length += 1
            self.old[self.old_ptr] = dist
            self.old_ptr = (self.old_ptr + 1) & 3
            self.last_len, self.last_dist = length, dist
            self._copy(dist, length)
            return
        self.lcount = 0
        self.avr_ln1 += length
        self.avr_ln1 -= self.avr_ln1 >> 4
        place = self._num(HF2) & 0xFF
        ca = self.chset_a
        dist = ca[place]
        if place:
            ca[place] = ca[place - 1]
            ca[place - 1] = dist
        length += 2
        dist += 1
        self.old[self.old_ptr] = dist
        self.old_ptr = (self.old_ptr + 1) & 3
        self.last_len, self.last_dist = length, dist
        self._copy(dist, length)

    def _long_lz(self):
        br = self.br
        self.num_huf = 0
        self.nlzb += 16
        if self.nlzb > 0xFF:
            self.nlzb = 0x90
            self.nhfb >>= 1
        old_avr2 = self.avr_ln2
        if self.avr_ln2 >= 122:
            length = self._num(L2)
        elif self.avr_ln2 >= 64:
            length = self._num(L1)
        else:
            bf = br.get16()
            if bf < 0x100:
                length = bf
                br.pos += 16
            else:
                length = 0
                while not (bf << length) & 0x8000:
                    length += 1
                br.pos += length + 1
        self.avr_ln2 += length
        self.avr_ln2 -= self.avr_ln2 >> 5
        if self.avr_plc_b > 0x28FF:
            place = self._num(HF2)
        elif self.avr_plc_b > 0x6FF:
            place = self._num(HF1)
        else:
            place = self._num(HF0)
        self.avr_plc_b += place
        self.avr_plc_b -= self.avr_plc_b >> 8
        cb, nb = self.chset_b, self.ntopl_b
        place &= 0xFF
        while True:
            dist = cb[place]
            newp = nb[dist & 0xFF]
            nb[dist & 0xFF] += 1
            dist += 1
            if not dist & 0xFF:
                self._corr(cb, nb)
            else:
                break
        cb[place] = cb[newp]
        cb[newp] = dist
        dist = ((dist & 0xFF00) | (br.get16() >> 8)) >> 1
        br.pos += 7
        old_avr3 = self.avr_ln3
        if length != 1 and length != 4:
            if length == 0 and dist <= self.max_dist3:
                self.avr_ln3 += 1
                self.avr_ln3 -= self.avr_ln3 >> 8
            elif self.avr_ln3 > 0:
                self.avr_ln3 -= 1
        length += 3
        if dist >= self.max_dist3:
            length += 1
        if dist <= 256:
            length += 8
        self.max_dist3 = 0x7F00 if old_avr3 > 0xB0 or (self.avr_plc >= 0x2A00 and old_avr2 < 0x40) else 0x2001
        self.old[self.old_ptr] = dist
        self.old_ptr = (self.old_ptr + 1) & 3
        self.last_len, self.last_dist = length, dist
        self._copy(dist, length)

    def _huff(self):
        br = self.br
        bf = br.get16()
        ap = self.avr_plc
        if ap > 0x75FF:
            place = self._num(HF4)
        elif ap > 0x5DFF:
            place = self._num(HF3)
        elif ap > 0x35FF:
            place = self._num(HF2)
        elif ap > 0x0DFF:
            place = self._num(HF1)
        else:
            place = self._num(HF0)
        place &= 0xFF
        if self.st_mode:
            if place == 0 and bf > 0xFFF:
                place = 0x100
            place -= 1
            if place == -1:
                bf = br.get16()
                br.pos += 1
                if bf & 0x8000:
                    self.num_huf = self.st_mode = 0
                    return
                length = 4 if bf & 0x4000 else 3
                br.pos += 1
                dist = self._num(HF2)
                dist = (dist << 5) | (br.get16() >> 11)
                br.pos += 5
                self._copy(dist, length)
                return
        else:
            self.num_huf += 1
            if self.num_huf > 16 and self.flags_cnt == 0:
                self.st_mode = 1
        self.avr_plc += place
        self.avr_plc -= self.avr_plc >> 8
        self.nhfb += 16
        if self.nhfb > 0xFF:
            self.nhfb = 0x90
            self.nlzb >>= 1
        cs, nt = self.chset, self.ntopl
        self.hist.append((cs[place] >> 8) & 0xFF)
        self.left -= 1
        self.stats["literals"] += 1
        while True:
            cur = cs[place]
            newp = nt[cur & 0xFF]
            nt[cur & 0xFF] += 1
            cur += 1
            if (cur & 0xFF) > 0xA1:
                self._corr(cs, nt)
            else:
                break
        cs[place] = cs[newp]
        cs[newp] = cur

    def _flags(self):
        place = self._num(HF2)
        if place >= 256:
            return
        cc, nc = self.chset_c, self.ntopl_c
        while True:
            fl = cc[place]
            self.flag_buf = fl >> 8
            newp = nc[fl & 0xFF]
            nc[fl & 0xFF] += 1
            fl += 1
            if fl & 0xFF:
                break
            self._corr(cc, nc)
        cc[place] = cc[newp]
        cc[newp] = fl

    def unpack(self, packed: bytes, size: int, solid: bool = False) -> bytes:
        if not solid:
            self.__init__(self.window)
        self.stats = {"literals": 0, "matches": 0}
        self.br = br = _Bits(packed)
        self.flags_cnt = self.flag_buf = self.st_mode = self.lcount = 0  # num_huf carries over in solid streams
        hist = self.hist
        start = len(hist)
        self.left = size - 1
        limit = br.nbits + 32
        try:
            if self.left >= 0:
                self._flags()
                self.flags_cnt = 8
            while self.left >= 0:
                if br.pos > limit:
                    break
                if self.st_mode:
                    self._huff()
                    continue
                self.flags_cnt -= 1
                if self.flags_cnt < 0:
                    self._flags()
                    self.flags_cnt = 7
                if self.flag_buf & 0x80:
                    self.flag_buf = (self.flag_buf << 1) & 0xFF
                    if self.nlzb > self.nhfb:
                        self._long_lz()
                    else:
                        self._huff()
                else:
                    self.flag_buf = (self.flag_buf << 1) & 0xFF
                    self.flags_cnt -= 1
                    if self.flags_cnt < 0:
                        self._flags()
                        self.flags_cnt = 7
                    if self.flag_buf & 0x80:
                        self.flag_buf = (self.flag_buf << 1) & 0xFF
                        if self.nlzb > self.nhfb:
                            self._huff()
                        else:
                            self._long_lz()
                    else:
                        self.flag_buf = (self.flag_buf << 1) & 0xFF
                        self._short_lz()
        except (IndexError, TypeError) as ex:
            raise Rar15Error(f"RAR 1.5 data error: {ex}") from None
        out = bytes(hist[start:start + size])
        if len(hist) > (4 << 20):
            del hist[:len(hist) - (1 << 20)]
        return out
