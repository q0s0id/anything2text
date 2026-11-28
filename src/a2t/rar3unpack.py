"""RAR 2.9 / 3.x / 4.x decompression ("RAR 3" LZ, unpack version 29): Huffman LZ blocks (main / distance /
low-distance / repeat-length tables, 4 old distances, low-distance repeat run), PPMd variant H blocks (a2t.ppmd7 with
the RAR range coder, escape codes for LZ matches, filters and block ends inside PPM data) and the RAR VM's standard
filters (E8, E8E9, Itanium, Delta, RGB, Audio), recognised by the CRC32 of their byte code as every unrar since 5.0
does (arbitrary VM programs are not executed). Pure Python, written from the published behaviour of the format
(RARLAB's freeware unrar sources are the reference implementation; no code taken from them).

Solid archives: one ``Rar3Unpacker`` is fed every member's packed data in order (window, tables, PPMd model and
filter definitions carry over)."""
from __future__ import annotations

import zlib

from .ppmd7 import Ppmd7, PpmdError, RangeDecRar
from .rar5unpack import _Bits, _Huff, Rar5Error

NC, DC, LDC, RC = 299, 60, 17, 28
HUFF_TABLE = NC + DC + LDC + RC
BC = 20
LDECODE = (0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 14, 16, 20, 24, 28, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224)
LBITS = (0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5)
SDDECODE = (0, 4, 8, 16, 32, 64, 128, 192)
SDBITS = (2, 2, 3, 4, 5, 6, 6, 6)
DDECODE, DBITS = [], []
_d = 0
for _bl, _cnt in enumerate((4, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 14, 0, 12)):
    for _ in range(_cnt):
        DDECODE.append(_d)
        DBITS.append(_bl)
        _d += 1 << _bl
del _d, _bl, _cnt
VM_MEMSIZE = 0x40000
VM_MEMMASK = VM_MEMSIZE - 1
MAX_FILTERS = 1024
# (code length, CRC32 of the VM byte code) -> standard filter
STD_FILTERS = {(53, 0xAD576887): "E8", (57, 0x3CD7E57E): "E8E9", (120, 0x3769893F): "ITANIUM",
               (29, 0x0E06077D): "DELTA", (149, 0x1C2C5DC8): "RGB", (216, 0xBC85E701): "AUDIO"}
ITANIUM_MASKS = (4, 4, 6, 6, 0, 0, 7, 7, 4, 4, 0, 0, 4, 4, 0, 0)


class Rar3Error(ValueError):
    pass


def _vm_read_data(br: _Bits) -> int:
    data = br.get16()
    t = data & 0xC000
    if t == 0:
        br.pos += 6
        return (data >> 10) & 0xF
    if t == 0x4000:
        if (data & 0x3C00) == 0:
            br.pos += 14
            return 0xFFFFFF00 | ((data >> 2) & 0xFF)
        br.pos += 10
        return (data >> 6) & 0xFF
    if t == 0x8000:
        br.pos += 2
        v = br.get16()
        br.pos += 16
        return v
    br.pos += 2
    v = br.get16() << 16
    br.pos += 16
    v |= br.get16()
    br.pos += 16
    return v


class _Filter:
    __slots__ = ("start", "length", "kind", "regs", "parent")

    def __init__(self):
        self.start = 0
        self.length = 0
        self.kind = None
        self.regs = [0] * 7
        self.parent = 0


# ---------------------------------------------------------------- standard filters

def _f_e8(mem: bytearray, size: int, file_offset: int, e9: bool) -> bool:
    if size > VM_MEMSIZE or size < 4:
        return False
    fs = 0x1000000
    i = 0
    limit = size - 4
    while i < limit:
        b = mem[i]
        i += 1
        if b == 0xE8 or (e9 and b == 0xE9):
            off = (i + file_offset) & 0xFFFFFFFF
            addr = int.from_bytes(mem[i:i + 4], "little")
            if addr & 0x80000000:
                if not ((addr + off) & 0x80000000):
                    mem[i:i + 4] = ((addr + fs) & 0xFFFFFFFF).to_bytes(4, "little")
            elif (addr - fs) & 0x80000000:
                mem[i:i + 4] = ((addr - off) & 0xFFFFFFFF).to_bytes(4, "little")
            i += 4
    return True


def _f_itanium(mem: bytearray, size: int, file_offset: int) -> bool:
    if size > VM_MEMSIZE or size < 21:
        return False
    pos = 0
    file_offset >>= 4
    while pos < size - 21:
        b = (mem[pos] & 0x1F) - 0x10
        if b >= 0:
            cmd = ITANIUM_MASKS[b]
            if cmd:
                for i in range(3):
                    if cmd & (1 << i):
                        start = i * 41 + 5
                        bp = start + 37
                        v = int.from_bytes(mem[pos + (bp >> 3):pos + (bp >> 3) + 4], "little") >> (bp & 7)
                        if (v & 0xF) == 5:
                            bp = start + 13
                            a = pos + (bp >> 3)
                            word = int.from_bytes(mem[a:a + 4], "little")
                            sh = bp & 7
                            off = (word >> sh) & 0xFFFFF
                            off = (off - file_offset) & 0xFFFFF
                            mask = 0xFFFFF << sh
                            word = (word & ~mask & 0xFFFFFFFF) | (off << sh)
                            mem[a:a + 4] = word.to_bytes(4, "little")
        pos += 16
        file_offset += 1
    return True


def _f_delta(mem: bytearray, size: int, channels: int) -> bool:
    if size > VM_MEMSIZE // 2 or channels > 1024 or channels == 0:
        return False
    sp = 0
    for ch in range(channels):
        prev = 0
        for dp in range(size + ch, 2 * size, channels):
            prev = (prev - mem[sp]) & 0xFF
            mem[dp] = prev
            sp += 1
    return True


def _f_rgb(mem: bytearray, size: int, width: int, pos_r: int) -> bool:
    width = (width - 3) & 0xFFFFFFFF
    if size > VM_MEMSIZE // 2 or size < 3 or width > size or pos_r > 2:
        return False
    src = 0
    dst = size
    for ch in range(3):
        prev = 0
        for i in range(ch, size, 3):
            if i >= width + 3:
                up = dst + i - width
                ub = mem[up]
                ul = mem[up - 3]
                pred = prev + ub - ul
                pa = abs(pred - prev)
                pb = abs(pred - ub)
                pc = abs(pred - ul)
                if pa <= pb and pa <= pc:
                    pred = prev
                elif pb <= pc:
                    pred = ub
                else:
                    pred = ul
            else:
                pred = prev
            prev = (pred - mem[src]) & 0xFF
            src += 1
            mem[dst + i] = prev
    for i in range(pos_r, size - 2, 3):
        g = mem[dst + i + 1]
        mem[dst + i] = (mem[dst + i] + g) & 0xFF
        mem[dst + i + 2] = (mem[dst + i + 2] + g) & 0xFF
    return True


def _f_audio(mem: bytearray, size: int, channels: int) -> bool:
    if size > VM_MEMSIZE // 2 or channels > 128 or channels == 0:
        return False
    src = 0
    dst = size
    for ch in range(channels):
        prev_byte = prev_delta = 0
        dif = [0] * 7
        d1 = d2 = d3 = 0
        k1 = k2 = k3 = 0
        count = 0
        for i in range(ch, size, channels):
            d3 = d2
            d2 = prev_delta - d1
            d1 = prev_delta
            pred = ((8 * prev_byte + k1 * d1 + k2 * d2 + k3 * d3) & 0xFFFFFFFF) >> 3 & 0xFF
            cur = mem[src]
            src += 1
            pred = (pred - cur) & 0xFFFFFFFF
            mem[dst + i] = pred & 0xFF
            pd = (pred - prev_byte) & 0xFF
            prev_delta = pd - 256 if pd >= 128 else pd
            prev_byte = pred
            d = cur - 256 if cur >= 128 else cur
            d <<= 3
            dif[0] += abs(d)
            dif[1] += abs(d - d1)
            dif[2] += abs(d + d1)
            dif[3] += abs(d - d2)
            dif[4] += abs(d + d2)
            dif[5] += abs(d - d3)
            dif[6] += abs(d + d3)
            if (count & 0x1F) == 0:
                mn = dif[0]
                nm = 0
                dif[0] = 0
                for j in range(1, 7):
                    if dif[j] < mn:
                        mn = dif[j]
                        nm = j
                    dif[j] = 0
                if nm == 1:
                    if k1 >= -16:
                        k1 -= 1
                elif nm == 2:
                    if k1 < 16:
                        k1 += 1
                elif nm == 3:
                    if k2 >= -16:
                        k2 -= 1
                elif nm == 4:
                    if k2 < 16:
                        k2 += 1
                elif nm == 5:
                    if k3 >= -16:
                        k3 -= 1
                elif nm == 6:
                    if k3 < 16:
                        k3 += 1
            count += 1
    return True


def run_filter(kind: str, data: bytes, regs: list, file_offset: int) -> bytes:
    """Apply one standard filter to a block; returns the filtered bytes (what unrar writes)."""
    mem = bytearray(VM_MEMSIZE + 4)
    n = min(len(data), VM_MEMSIZE)
    mem[:n] = data[:n]
    size = regs[4] & 0xFFFFFFFF
    out_size = size & VM_MEMMASK
    if kind in ("E8", "E8E9"):
        _f_e8(mem, size, file_offset & 0xFFFFFFFF, kind == "E8E9")
        return bytes(mem[:out_size])
    if kind == "ITANIUM":
        _f_itanium(mem, size, file_offset & 0xFFFFFFFF)
        return bytes(mem[:out_size])
    if kind == "DELTA":
        ok = _f_delta(mem, size, regs[0])
    elif kind == "RGB":
        ok = _f_rgb(mem, size, regs[0], regs[1])
    elif kind == "AUDIO":
        ok = _f_audio(mem, size, regs[0])
    else:
        raise Rar3Error("unknown RAR VM filter")
    if 2 * out_size > VM_MEMSIZE or not ok:
        return bytes(mem[:out_size])
    return bytes(mem[out_size:2 * out_size])


# ---------------------------------------------------------------- decoder

class Rar3Unpacker:
    """State of one RAR 2.9 decoding stream (a non-solid member, or a whole solid archive)."""

    def __init__(self, dict_size: int = 4 << 20):
        self.dict_size = max(dict_size, 1 << 16)
        self.hist = bytearray()
        self.hist_base = 0          # absolute position of hist[0] (history trimmed in long solid streams)
        self.wr = 0                 # absolute write position (everything before is written / filtered)
        self.old_dist = [0, 0, 0, 0]
        self.last_len = 0
        self.old_table = bytearray(HUFF_TABLE)
        self.tables = None
        self.tables_read = False
        self.ppm_block = False
        self.ppm = None
        self.ppm_esc = 2
        self.prev_low = 0
        self.low_rep = 0
        self.filters = []           # filter definitions (code kinds), kept across solid members
        self.old_lengths = []
        self.last_filter = 0
        self.stats = {"lz_blocks": 0, "ppm_blocks": 0, "filters": {}}

    # ---------------------------------------------------------------- tables
    def _read_tables(self, br: _Bits, d: bytes) -> bool:
        br.pos = (br.pos + 7) & ~7
        if br.pos > br.nbits:
            raise Rar3Error("tables past the end of the data")
        if br.get16() & 0x8000:
            self.ppm_block = True
            self.stats["ppm_blocks"] += 1
            return self._ppm_init(br, d)
        self.ppm_block = False
        self.stats["lz_blocks"] += 1
        self.prev_low = 0
        self.low_rep = 0
        if not (br.get16() & 0x4000):
            self.old_table = bytearray(HUFF_TABLE)
        br.pos += 2
        bl = []
        while len(bl) < BC:
            L = br.get16() >> 12
            br.pos += 4
            if L == 15:
                z = br.get16() >> 12
                br.pos += 4
                if z == 0:
                    bl.append(15)
                else:
                    bl.extend([0] * min(z + 2, BC - len(bl)))
            else:
                bl.append(L)
        bc = _Huff(bl)
        t = bytearray()
        old = self.old_table
        while len(t) < HUFF_TABLE:
            if br.pos > br.nbits + 64:
                raise Rar3Error("tables run past the data")
            n = bc.decode(br)
            if n < 16:
                t.append((n + old[len(t)]) & 0xF)
            elif n < 18:
                if n == 16:
                    c = (br.get16() >> 13) + 3
                    br.pos += 3
                else:
                    c = (br.get16() >> 9) + 11
                    br.pos += 7
                if not t:
                    raise Rar3Error("repeat with no previous length")
                t.extend([t[-1]] * min(c, HUFF_TABLE - len(t)))
            else:
                if n == 18:
                    c = (br.get16() >> 13) + 3
                    br.pos += 3
                else:
                    c = (br.get16() >> 9) + 11
                    br.pos += 7
                t.extend(bytes(min(c, HUFF_TABLE - len(t))))
        self.tables_read = True
        if br.pos > br.nbits:
            raise Rar3Error("tables run past the data")
        self.tables = (_Huff(t[:NC]), _Huff(t[NC:NC + DC]), _Huff(t[NC + DC:NC + DC + LDC]), _Huff(t[NC + DC + LDC:]))
        self.old_table = t
        return True

    def _ppm_init(self, br: _Bits, d: bytes) -> bool:
        p = br.pos >> 3
        n = len(d)

        def byte():
            nonlocal p
            v = d[p] if p < n else 0
            p += 1
            return v
        max_order = byte()
        reset = bool(max_order & 0x20)
        max_mb = byte() if reset else 0
        if not reset and self.ppm is None:
            raise Rar3Error("PPM block continues a model that was never started")
        if max_order & 0x40:
            self.ppm_esc = byte()
        self.rc = RangeDecRar(d, p)
        if reset:
            order = (max_order & 0x1F) + 1
            if order > 16:
                order = 16 + (order - 16) * 3
            if order == 1:
                self.ppm = None
                raise Rar3Error("PPM order 1 (invalid)")
            if max_mb + 1 > 256:
                raise Rar3Error("PPM model memory above 256 MB")
            self.ppm = Ppmd7((max_mb + 1) << 20)
            self.ppm.init(order)
            self.stats["ppm_order"] = order
            self.stats["ppm_memory_mb"] = max_mb + 1
        return True

    # ---------------------------------------------------------------- filters
    def _add_vm_code(self, first: int, code: bytes) -> bool:
        vb = _Bits(code)
        if first & 0x80:
            pos = _vm_read_data(vb)
            if pos == 0:
                self.filters = []
                self.old_lengths = []
            else:
                pos -= 1
        else:
            pos = self.last_filter
        if pos > len(self.filters) or pos > len(self.old_lengths):
            return False
        self.last_filter = pos
        new = pos == len(self.filters)
        sf = _Filter()
        if new:
            if pos > MAX_FILTERS:
                return False
            self.filters.append(None)
            self.old_lengths.append(0)
        sf.parent = pos
        if len(self.stack) > MAX_FILTERS:
            return False
        start = _vm_read_data(vb)
        if first & 0x40:
            start += 258
        sf.start = self._unp() + (start & 0xFFFFFFFF)
        if first & 0x20:
            sf.length = _vm_read_data(vb)
            self.old_lengths[pos] = sf.length
        else:
            sf.length = self.old_lengths[pos] if pos < len(self.old_lengths) else 0
        regs = [0] * 7
        regs[4] = sf.length
        if first & 0x10:
            mask = vb.get16() >> 9
            vb.pos += 7
            for i in range(7):
                if mask & (1 << i):
                    regs[i] = _vm_read_data(vb)
        sf.regs = regs
        if new:
            size = _vm_read_data(vb)
            if size >= 0x10000 or size == 0 or (vb.pos >> 3) + size > len(code):
                return False
            prog = bytearray()
            for _ in range(size):
                prog.append(vb.get16() >> 8)
                vb.pos += 8
            kind = None
            x = 0
            for b in prog[1:]:
                x ^= b
            if x == prog[0]:
                kind = STD_FILTERS.get((size, zlib.crc32(prog)))
            self.filters[pos] = kind or "unknown"
        sf.kind = self.filters[pos]
        self.stack.append(sf)
        k = self.stats["filters"]
        k[sf.kind] = k.get(sf.kind, 0) + 1
        return True

    def _read_vm_code(self, br: _Bits) -> bool:
        first = br.get16() >> 8
        br.pos += 8
        length = (first & 7) + 1
        if length == 7:
            length = (br.get16() >> 8) + 7
            br.pos += 8
        elif length == 8:
            length = br.get16()
            br.pos += 16
        if length == 0:
            return False
        code = bytearray()
        for _ in range(length):
            code.append(br.get16() >> 8)
            br.pos += 8
        return self._add_vm_code(first, bytes(code))

    def _read_vm_code_ppm(self) -> bool:
        dec = self._ppm_char
        first = dec()
        length = (first & 7) + 1
        if length == 7:
            length = dec() + 7
        elif length == 8:
            b1 = dec()
            length = b1 * 256 + dec()
        if length == 0:
            return False
        code = bytes(dec() for _ in range(length))
        return self._add_vm_code(first, code)

    def _ppm_char(self) -> int:
        c = self.ppm.decode_symbol(self.rc)
        if c < 0:
            raise Rar3Error("PPM data error")
        return c

    # ---------------------------------------------------------------- output
    def _unp(self) -> int:
        return self.hist_base + len(self.hist)

    def _get(self, start: int, length: int) -> bytes:
        a = start - self.hist_base
        return bytes(self.hist[a:a + length])

    def _write_buf(self, out: bytearray):
        written = self.wr
        unp = self._unp()
        st = self.stack
        i = 0
        while i < len(st):
            f = st[i]
            if f is None:
                i += 1
                continue
            bs, bl = f.start, f.length
            if written <= bs < unp:
                if written != bs:
                    out += self._get(written, bs - written)
                    written = bs
                if bl <= unp - written:
                    data = self._get(bs, bl)
                    if f.kind == "unknown":
                        raise Rar3Error("non-standard RAR VM filter program (not executed)")
                    fd = run_filter(f.kind, data, f.regs, self.file_written + len(out))
                    st[i] = None
                    while i + 1 < len(st):
                        nf = st[i + 1]
                        if nf is None or nf.start != bs or nf.length != len(fd):
                            break
                        if nf.kind == "unknown":
                            raise Rar3Error("non-standard RAR VM filter program (not executed)")
                        regs = list(nf.regs)
                        fd = run_filter(nf.kind, fd, regs, self.file_written + len(out))
                        i += 1
                        st[i] = None
                    out += fd
                    written = bs + bl
                else:
                    self.wr = written
                    return
            i += 1
        if unp > written:
            out += self._get(written, unp - written)
        self.wr = unp
        while st and st[0] is None:
            st.pop(0)

    def _copy(self, length: int, dist: int):
        hist = self.hist
        n = len(hist)
        src = n - dist
        if src < 0:
            if self.hist_base:
                raise Rar3Error("match distance beyond the kept history")
            # unrar's window starts zero-filled
            pad = min(-src, length)
            hist += bytes(pad)
            length -= pad
            if not length:
                return
            n = len(hist)
            src = n - dist
        if dist >= length:
            hist += hist[src:src + length]
        elif dist == 1:
            hist += bytes((hist[src],)) * length
        else:
            chunk = hist[src:n]
            reps, rest = divmod(length, dist)
            hist += chunk * reps + chunk[:rest]

    # ---------------------------------------------------------------- main
    def unpack(self, packed: bytes, size: int, solid: bool = False) -> bytes:
        """Decode one member's packed data; returns up to ``size`` bytes (fewer if the data ends early)."""
        if not solid:
            self.__init__(self.dict_size)
        self.stack = []
        self.file_written = 0
        if solid:
            self.stats.update(lz_blocks=0, ppm_blocks=0, filters={})
        br = _Bits(packed)
        d = packed
        out = bytearray()
        if not solid or not self.tables_read:
            self._read_tables(br, d)
        limit_bits = br.nbits + 256
        hard_stop = self._unp() + size + (1 << 20)
        old = self.old_dist
        hist = self.hist
        done = False
        while not done:
            if self.ppm_block:
                done = self._run_ppm(br, d, size, out)
                continue
            if self.tables is None:
                raise Rar3Error("no Huffman tables")
            ld, dd, ldd, rd = self.tables
            while True:
                if br.pos > limit_bits:
                    done = True
                    break
                n = ld.decode(br)
                if n < 256:
                    hist.append(n)
                    continue
                if n >= 271:
                    n -= 271
                    length = LDECODE[n] + 3
                    b = LBITS[n]
                    if b:
                        length += br.get16() >> (16 - b)
                        br.pos += b
                    dn = dd.decode(br)
                    dist = DDECODE[dn] + 1
                    b = DBITS[dn]
                    if b:
                        if dn > 9:
                            if b > 4:
                                dist += (br.get16() >> (20 - b)) << 4
                                br.pos += b - 4
                            if self.low_rep > 0:
                                self.low_rep -= 1
                                dist += self.prev_low
                            else:
                                low = ldd.decode(br)
                                if low == 16:
                                    self.low_rep = 15
                                    dist += self.prev_low
                                else:
                                    dist += low
                                    self.prev_low = low
                        else:
                            dist += br.get16() >> (16 - b)
                            br.pos += b
                    if dist >= 0x2000:
                        length += 1
                        if dist >= 0x40000:
                            length += 1
                    old[3], old[2], old[1], old[0] = old[2], old[1], old[0], dist
                    self.last_len = length
                    self._copy(length, dist)
                elif n == 256:
                    bits = br.get16()
                    if bits & 0x8000:
                        br.pos += 1
                        self.tables_read = False
                        self._read_tables(br, d)
                        break
                    br.pos += 2
                    self.tables_read = not (bits & 0x4000)
                    done = True
                    break
                elif n == 257:
                    if not self._read_vm_code(br):
                        raise Rar3Error("bad filter record")
                elif n == 258:
                    if self.last_len:
                        self._copy(self.last_len, old[0])
                elif n < 263:
                    k = n - 259
                    dist = old[k]
                    for j in range(k, 0, -1):
                        old[j] = old[j - 1]
                    old[0] = dist
                    ln = rd.decode(br)
                    length = LDECODE[ln] + 2
                    b = LBITS[ln]
                    if b:
                        length += br.get16() >> (16 - b)
                        br.pos += b
                    self.last_len = length
                    self._copy(length, dist)
                else:
                    n -= 263
                    dist = SDDECODE[n] + 1
                    b = SDBITS[n]
                    if b:
                        dist += br.get16() >> (16 - b)
                        br.pos += b
                    old[3], old[2], old[1], old[0] = old[2], old[1], old[0], dist
                    self.last_len = 2
                    self._copy(2, dist)
                if len(hist) + self.hist_base > hard_stop:
                    raise Rar3Error("output runs far past the unpacked size (corrupt data)")
        self._write_buf(out)
        self.file_written += len(out)
        self._trim()
        return bytes(out[:size])

    def _run_ppm(self, br: _Bits, d: bytes, size: int, out: bytearray) -> bool:
        """Decode PPM data until the block or the file ends. Returns True at the end of the file."""
        hist = self.hist
        dec = self.ppm.decode_symbol
        rc = self.rc
        esc = self.ppm_esc
        limit = len(d) + 32
        hard_stop = self._unp() + size + (1 << 20)
        try:
            while True:
                if rc.pos > limit:
                    return True
                c = dec(rc)
                if c < 0:
                    raise Rar3Error("PPM data error")
                if c == esc:
                    nc = dec(rc)
                    if nc < 0:
                        raise Rar3Error("PPM data error")
                    if nc == 0:
                        br.pos = rc.pos * 8
                        self._read_tables(br, d)
                        return False
                    if nc == 2:
                        return True
                    if nc == 3:
                        if not self._read_vm_code_ppm():
                            raise Rar3Error("bad filter record in PPM data")
                        continue
                    if nc == 4:
                        dist = 0
                        for _ in range(3):
                            dist = (dist << 8) + self._ppm_char()
                        length = self._ppm_char()
                        self._copy(length + 32, dist + 2)
                        continue
                    if nc == 5:
                        length = self._ppm_char()
                        self._copy(length + 4, 1)
                        continue
                hist.append(c)
                if len(hist) + self.hist_base > hard_stop:
                    raise Rar3Error("output runs far past the unpacked size (corrupt data)")
        except (PpmdError, ZeroDivisionError, IndexError) as ex:
            raise Rar3Error(f"PPM data error ({ex})") from None

    def _trim(self):
        keep = max(self.dict_size, 4 << 20)
        cut = min(self.wr, self._unp() - keep) - self.hist_base
        if cut > (32 << 20):
            del self.hist[:cut]
            self.hist_base += cut


def unpack29(packed: bytes, size: int, dict_size: int = 4 << 20) -> bytes:
    """One non-solid RAR 2.9 member."""
    try:
        return Rar3Unpacker(dict_size).unpack(packed, size)
    except (Rar5Error, IndexError) as ex:
        raise Rar3Error(str(ex)) from None
