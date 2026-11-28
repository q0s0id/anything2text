"""PPMd variant H (Dmitry Shkarin's PPMII, "PPMd7" in 7-Zip's naming): the context model used by 7-Zip's PPMD coder
(method 030401) and by RAR 2.9 / 3.x / 4.x PPM blocks. Pure Python.

The model lives in one emulated heap (12-byte units, 32-bit offsets, the sub-allocator with its free lists and block
gluing) exactly like the reference implementations, because the model's behaviour when memory runs out (restart)
depends on the allocator's layout. Written from the public-domain description of PPMd var.H (Shkarin's sources and
Igor Pavlov's public-domain Ppmd7 port document the algorithm; no code copied).

Two range decoders: ``RangeDec7z`` (7-Zip's PPMD coder) and ``RangeDecRar`` (the carry-less coder of RAR 3.x)."""
from __future__ import annotations

import struct

MAX_O = 64
INT_BITS = 7
PERIOD_BITS = 7
BIN_SCALE = 1 << (INT_BITS + PERIOD_BITS)
MAX_FREQ = 124
UNIT_SIZE = 12
N_INDEXES = 4 + 4 + 4 + 26
TOP = 1 << 24
BOT = 1 << 15
EXP_ESCAPE = (25, 14, 9, 7, 5, 5, 4, 4, 4, 3, 3, 3, 2, 2, 2, 2)
INIT_BIN_ESC = (0x3CDD, 0x1F3F, 0x59BF, 0x48F3, 0x64A1, 0x5ABC, 0x6632, 0x6051)

_U32 = struct.Struct("<I")
_U16 = struct.Struct("<H")

# allocator tables
INDX2UNITS = []
UNITS2INDX = [0] * 128
_k = 0
for _i in range(N_INDEXES):
    _step = 4 if _i >= 12 else (_i >> 2) + 1
    for _ in range(_step):
        UNITS2INDX[_k] = _i
        _k += 1
    INDX2UNITS.append(_k)
NS2BSINDX = [0, 2] + [4] * 9 + [6] * (256 - 11)
NS2INDX = [0, 1, 2] + [0] * 253
_m, _k = 3, 1
for _i in range(3, 256):
    NS2INDX[_i] = _m
    _k -= 1
    if _k == 0:
        _m += 1
        _k = _m - 2
HB2FLAG = [0] * 0x40 + [8] * 0xC0
del _i, _k, _m, _step


class PpmdError(ValueError):
    pass


class RangeDec7z:
    """7-Zip's PPMd range decoder over ``data`` starting at ``pos``."""
    __slots__ = ("d", "pos", "code", "range")

    def __init__(self, data, pos: int = 0):
        self.d = data
        self.pos = pos
        self.range = 0xFFFFFFFF
        if self._byte() != 0:
            raise PpmdError("PPMd stream: first byte must be 0")
        code = 0
        for _ in range(4):
            code = (code << 8) | self._byte()
        self.code = code
        if code == 0xFFFFFFFF:
            raise PpmdError("PPMd stream: bad range coder start")

    def _byte(self):
        p = self.pos
        self.pos = p + 1
        d = self.d
        return d[p] if p < len(d) else 0

    def threshold(self, total):
        self.range //= total
        return self.code // self.range

    def decode(self, start, size):
        r = self.range
        self.code -= start * r
        r *= size
        while r < TOP:
            self.code = ((self.code << 8) | self._byte()) & 0xFFFFFFFF
            r = (r << 8) & 0xFFFFFFFF
        self.range = r

    def bit(self, size0, total):
        nb = (self.range // total) * size0
        if self.code < nb:
            s = 0
            r = nb
        else:
            s = 1
            self.code -= nb
            r = self.range - nb
        while r < TOP:
            self.code = ((self.code << 8) | self._byte()) & 0xFFFFFFFF
            r = (r << 8) & 0xFFFFFFFF
        self.range = r
        return s

    def finished_ok(self):
        return self.code == 0


class RangeDecRar:
    """RAR 3.x carry-less range decoder (Subbotin) over ``data`` starting at ``pos``."""
    __slots__ = ("d", "pos", "code", "range", "low")

    def __init__(self, data, pos: int = 0):
        self.d = data
        self.pos = pos
        self.low = 0
        self.range = 0xFFFFFFFF
        code = 0
        for _ in range(4):
            code = (code << 8) | self._byte()
        self.code = code

    def _byte(self):
        p = self.pos
        self.pos = p + 1
        d = self.d
        return d[p] if p < len(d) else 0

    def threshold(self, total):
        self.range //= total
        return ((self.code - self.low) & 0xFFFFFFFF) // self.range

    def decode(self, start, size):
        low = (self.low + start * self.range) & 0xFFFFFFFF
        r = (self.range * size) & 0xFFFFFFFF
        while True:
            if (low ^ (low + r)) & 0xFFFFFFFF >= TOP:
                if r >= BOT:
                    break
                r = (-low) & (BOT - 1)
            self.code = ((self.code << 8) | self._byte()) & 0xFFFFFFFF
            r = (r << 8) & 0xFFFFFFFF
            low = (low << 8) & 0xFFFFFFFF
        self.low = low
        self.range = r

    def bit(self, size0, total):
        if self.threshold(total) < size0:
            self.decode(0, size0)
            return 0
        self.decode(size0, total - size0)
        return 1


class Ppmd7:
    """PPMd var.H model with an emulated heap of ``mem_size`` bytes."""

    def __init__(self, mem_size: int):
        if mem_size < 2048 or mem_size > 0xFFFFFFFF - 12 * 3:
            raise PpmdError(f"PPMd memory size {mem_size} out of range")
        self.size = mem_size
        self.align = 4 - (mem_size & 3)
        self.m = bytearray(self.align + mem_size + UNIT_SIZE)
        self.max_order = 0

    # ---------------------------------------------------------------- allocator
    def _insert(self, node, indx):
        _U32.pack_into(self.m, node, self.free[indx])
        self.free[indx] = node

    def _remove(self, indx):
        node = self.free[indx]
        self.free[indx] = _U32.unpack_from(self.m, node)[0]
        return node

    def _split(self, ptr, old_i, new_i):
        nu = INDX2UNITS[old_i] - INDX2UNITS[new_i]
        ptr += INDX2UNITS[new_i] * UNIT_SIZE
        i = UNITS2INDX[nu - 1]
        if INDX2UNITS[i] != nu:
            i -= 1
            k = INDX2UNITS[i]
            self._insert(ptr + k * UNIT_SIZE, nu - k - 1)
        self._insert(ptr, i)

    def _glue(self):
        m = self.m
        u32 = _U32
        head = self.align + self.size
        n = head
        self.glue_count = 255
        free = self.free
        for i in range(N_INDEXES):
            nu = INDX2UNITS[i]
            nxt = free[i]
            free[i] = 0
            while nxt:
                node = nxt
                u32.pack_into(m, node + 4, n)          # node.Next = n
                u32.pack_into(m, n + 8, nxt)           # NODE(n).Prev = next
                n = nxt
                nxt = u32.unpack_from(m, node)[0]
                m[node] = 0
                m[node + 1] = 0                        # Stamp = 0
                _U16.pack_into(m, node + 2, nu)        # NU
        _U16.pack_into(m, head, 1)
        u32.pack_into(m, head + 4, n)
        u32.pack_into(m, n + 8, head)
        if self.lo != self.hi:
            _U16.pack_into(m, self.lo, 1)
        # glue adjacent free blocks
        while n != head:
            node = n
            nu = _U16.unpack_from(m, node + 2)[0]
            while True:
                node2 = node + nu * UNIT_SIZE
                nu += _U16.unpack_from(m, node2 + 2)[0]
                if _U16.unpack_from(m, node2)[0] != 0 or nu >= 0x10000:
                    break
                prev2 = u32.unpack_from(m, node2 + 8)[0]
                next2 = u32.unpack_from(m, node2 + 4)[0]
                u32.pack_into(m, prev2 + 4, next2)
                u32.pack_into(m, next2 + 8, prev2)
                _U16.pack_into(m, node + 2, nu)
            n = u32.unpack_from(m, node + 4)[0]
        # refill the free lists
        n = u32.unpack_from(m, head + 4)[0]
        while n != head:
            node = n
            nxt = u32.unpack_from(m, node + 4)[0]
            nu = _U16.unpack_from(m, node + 2)[0]
            while nu > 128:
                self._insert(node, N_INDEXES - 1)
                nu -= 128
                node += 128 * UNIT_SIZE
            i = UNITS2INDX[nu - 1]
            if INDX2UNITS[i] != nu:
                i -= 1
                k = INDX2UNITS[i]
                self._insert(node + k * UNIT_SIZE, nu - k - 1)
            self._insert(node, i)
            n = nxt

    def _alloc_rare(self, indx):
        if self.glue_count == 0:
            self._glue()
            if self.free[indx]:
                return self._remove(indx)
        i = indx
        while True:
            i += 1
            if i == N_INDEXES:
                nb = INDX2UNITS[indx] * UNIT_SIZE
                self.glue_count = (self.glue_count - 1) & 0xFF
                if self.units_start - self.text > nb:
                    self.units_start -= nb
                    return self.units_start
                return 0
            if self.free[i]:
                break
        r = self._remove(i)
        self._split(r, i, indx)
        return r

    def _alloc(self, indx):
        if self.free[indx]:
            return self._remove(indx)
        nb = INDX2UNITS[indx] * UNIT_SIZE
        if nb <= self.hi - self.lo:
            r = self.lo
            self.lo += nb
            return r
        return self._alloc_rare(indx)

    def _shrink(self, old, old_nu, new_nu):
        i0 = UNITS2INDX[old_nu - 1]
        i1 = UNITS2INDX[new_nu - 1]
        if i0 == i1:
            return old
        if self.free[i1]:
            p = self._remove(i1)
            n = new_nu * UNIT_SIZE
            self.m[p:p + n] = self.m[old:old + n]
            self._insert(old, i0)
            return p
        self._split(old, i0, i1)
        return old

    # ---------------------------------------------------------------- model
    def init(self, max_order: int):
        self.max_order = max_order
        self._restart()
        self.dummy_see = [0, PERIOD_BITS, 64]

    def _restart(self):
        m = self.m
        self.free = [0] * N_INDEXES
        self.text = self.align
        self.hi = self.text + self.size
        self.lo = self.units_start = self.hi - self.size // 8 // UNIT_SIZE * 7 * UNIT_SIZE
        self.glue_count = 0
        self.order_fall = self.max_order
        self.run_length = self.init_rl = -(self.max_order if self.max_order < 12 else 12) - 1
        self.prev_success = 0
        self.init_esc = 0
        self.hi -= UNIT_SIZE
        c = self.hi
        self.min_ctx = self.max_ctx = c
        _U32.pack_into(m, c + 8, 0)
        _U16.pack_into(m, c, 256)
        _U16.pack_into(m, c + 2, 257)
        s = self.lo
        self.found = s
        self.lo += 128 * UNIT_SIZE
        _U32.pack_into(m, c + 4, s)
        for i in range(256):
            o = s + 6 * i
            m[o] = i
            m[o + 1] = 1
            m[o + 2:o + 6] = b"\0\0\0\0"
        self.bin_summ = [[0] * 64 for _ in range(128)]
        for i in range(128):
            row = self.bin_summ[i]
            for k in range(8):
                val = BIN_SCALE - INIT_BIN_ESC[k] // (i + 2)
                for j in range(k, 64, 8):
                    row[j] = val
        # SEE contexts: [summ, shift, count]
        self.see = [[[(5 * i + 10) << (PERIOD_BITS - 4), PERIOD_BITS - 4, 4] for _ in range(16)] for i in range(25)]
        self.hibits = 0

    def _create_successors(self, skip):
        m = self.m
        u32 = _U32
        c = self.min_ctx
        fs = self.found
        up_branch = u32.unpack_from(m, fs + 2)[0]
        fsym = m[fs]
        ps = []
        if not skip:
            ps.append(fs)
        while True:
            suf = u32.unpack_from(m, c + 8)[0]
            if not suf:
                break
            c = suf
            if _U16.unpack_from(m, c)[0] != 1:
                s = u32.unpack_from(m, c + 4)[0]
                while m[s] != fsym:
                    s += 6
            else:
                s = c + 2
            succ = u32.unpack_from(m, s + 2)[0]
            if succ != up_branch:
                c = succ
                if not ps:
                    return c
                break
            ps.append(s)
        up_sym = m[up_branch]
        up_succ = up_branch + 1
        if _U16.unpack_from(m, c)[0] == 1:
            up_freq = m[c + 3]
        else:
            s = u32.unpack_from(m, c + 4)[0]
            while m[s] != up_sym:
                s += 6
            cf = m[s + 1] - 1
            s0 = _U16.unpack_from(m, c + 2)[0] - _U16.unpack_from(m, c)[0] - cf
            if 2 * cf <= s0:
                up_freq = 1 + (1 if 5 * cf > s0 else 0)
            else:
                up_freq = 1 + (2 * cf + 3 * s0 - 1) // (2 * s0)
            up_freq &= 0xFF
        while ps:
            if self.hi != self.lo:
                self.hi -= UNIT_SIZE
                c1 = self.hi
            elif self.free[0]:
                c1 = self._remove(0)
            else:
                c1 = self._alloc_rare(0)
                if not c1:
                    return 0
            _U16.pack_into(m, c1, 1)
            m[c1 + 2] = up_sym
            m[c1 + 3] = up_freq
            u32.pack_into(m, c1 + 4, up_succ)
            u32.pack_into(m, c1 + 8, c)
            u32.pack_into(m, ps.pop() + 2, c1)
            c = c1
        return c

    def _update_model(self):
        m = self.m
        u32 = _U32
        u16 = _U16
        fs = self.found
        fsym = m[fs]
        ffreq = m[fs + 1]
        f_succ = u32.unpack_from(m, fs + 2)[0]
        minc = self.min_ctx
        if ffreq < MAX_FREQ // 4:
            suf = u32.unpack_from(m, minc + 8)[0]
            if suf:
                c = suf
                if u16.unpack_from(m, c)[0] == 1:
                    s = c + 2
                    if m[s + 1] < 32:
                        m[s + 1] += 1
                else:
                    s = u32.unpack_from(m, c + 4)[0]
                    if m[s] != fsym:
                        s += 6
                        while m[s] != fsym:
                            s += 6
                        if m[s + 1] >= m[s - 5]:
                            t = m[s:s + 6]
                            m[s:s + 6] = m[s - 6:s]
                            m[s - 6:s] = t
                            s -= 6
                    if m[s + 1] < MAX_FREQ - 9:
                        m[s + 1] += 2
                        u16.pack_into(m, c + 2, (u16.unpack_from(m, c + 2)[0] + 2) & 0xFFFF)
        if self.order_fall == 0:
            c = self._create_successors(True)
            self.min_ctx = self.max_ctx = c
            if not c:
                self._restart()
                return
            u32.pack_into(m, self.found + 2, c)
            return
        m[self.text] = fsym
        self.text += 1
        successor = self.text
        if self.text >= self.units_start:
            self._restart()
            return
        if f_succ:
            if f_succ <= successor:
                cs = self._create_successors(False)
                if not cs:
                    self._restart()
                    return
                f_succ = cs
            self.order_fall -= 1
            if self.order_fall == 0:
                successor = f_succ
                if self.max_ctx != self.min_ctx:
                    self.text -= 1
        else:
            u32.pack_into(m, fs + 2, successor)
            f_succ = self.min_ctx
        ns = u16.unpack_from(m, minc)[0]
        ffreq = m[fs + 1]
        s0 = u16.unpack_from(m, minc + 2)[0] - ns - (ffreq - 1)
        c = self.max_ctx
        while c != minc:
            ns1 = u16.unpack_from(m, c)[0]
            if ns1 != 1:
                if (ns1 & 1) == 0:
                    old_nu = ns1 >> 1
                    i = UNITS2INDX[old_nu - 1]
                    if i != UNITS2INDX[old_nu]:
                        ptr = self._alloc(i + 1)
                        if not ptr:
                            self._restart()
                            return
                        old = u32.unpack_from(m, c + 4)[0]
                        n = old_nu * UNIT_SIZE
                        m[ptr:ptr + n] = m[old:old + n]
                        self._insert(old, i)
                        u32.pack_into(m, c + 4, ptr)
                sf_c = u16.unpack_from(m, c + 2)[0]
                sf_c += (1 if 2 * ns1 < ns else 0) + 2 * (1 if (4 * ns1 <= ns) and (sf_c <= 8 * ns1) else 0)
                sf_c &= 0xFFFF
            else:
                s = self._alloc(0)
                if not s:
                    self._restart()
                    return
                m[s:s + 6] = m[c + 2:c + 8]
                u32.pack_into(m, c + 4, s)
                fr = m[s + 1]
                if fr < MAX_FREQ // 4 - 1:
                    fr <<= 1
                else:
                    fr = MAX_FREQ - 4
                m[s + 1] = fr
                sf_c = (fr + self.init_esc + (1 if ns > 3 else 0)) & 0xFFFF
            cf = 2 * ffreq * (sf_c + 6)
            sf = s0 + sf_c
            if cf < 6 * sf:
                cf = 1 + (1 if cf > sf else 0) + (1 if cf >= 4 * sf else 0)
                sf_c += 3
            else:
                cf = 4 + (1 if cf >= 9 * sf else 0) + (1 if cf >= 12 * sf else 0) + (1 if cf >= 15 * sf else 0)
                sf_c += cf
            u16.pack_into(m, c + 2, sf_c & 0xFFFF)
            s = u32.unpack_from(m, c + 4)[0] + ns1 * 6
            u32.pack_into(m, s + 2, successor)
            m[s] = fsym
            m[s + 1] = cf
            u16.pack_into(m, c, ns1 + 1)
            c = u32.unpack_from(m, c + 8)[0]
        self.max_ctx = self.min_ctx = f_succ

    def _rescale(self):
        m = self.m
        mc = self.min_ctx
        stats = _U32.unpack_from(m, mc + 4)[0]
        s = self.found
        if s != stats:
            tmp = m[s:s + 6]
            m[stats + 6:s + 6] = m[stats:s]
            m[stats:stats + 6] = tmp
        s = stats
        num = _U16.unpack_from(m, mc)[0]
        esc = _U16.unpack_from(m, mc + 2)[0] - m[s + 1]
        adder = 1 if self.order_fall != 0 else 0
        f = (((m[s + 1] + 4) & 0xFF) + adder) >> 1
        m[s + 1] = f
        sum_f = f
        for _ in range(num - 1):
            s += 6
            esc -= m[s + 1]
            f = (m[s + 1] + adder) >> 1
            m[s + 1] = f
            sum_f += f
            if f > m[s - 5]:
                tmp = m[s:s + 6]
                s1 = s
                while True:
                    s1 -= 6
                    if s1 == stats or f <= m[s1 - 5]:
                        break
                m[s1 + 6:s + 6] = m[s1:s]
                m[s1:s1 + 6] = tmp
        if m[s + 1] == 0:
            i = 0
            while True:
                i += 1
                s -= 6
                if m[s + 1] != 0:
                    break
            esc += i
            new_num = num - i
            _U16.pack_into(m, mc, new_num)
            if new_num == 1:
                sym, fr = m[stats], m[stats + 1]
                succ = m[stats + 2:stats + 6]
                while True:
                    fr -= fr >> 1
                    esc >>= 1
                    if esc <= 1:
                        break
                self._insert(stats, UNITS2INDX[((num + 1) >> 1) - 1])
                m[mc + 2] = sym
                m[mc + 3] = fr
                m[mc + 4:mc + 8] = succ
                self.found = mc + 2
                return
            n0 = (num + 1) >> 1
            n1 = (new_num + 1) >> 1
            if n0 != n1:
                _U32.pack_into(m, mc + 4, self._shrink(stats, n0, n1))
        _U16.pack_into(m, mc + 2, (sum_f + esc - (esc >> 1)) & 0xFFFF)
        self.found = _U32.unpack_from(m, mc + 4)[0]

    def _next_context(self):
        c = _U32.unpack_from(self.m, self.found + 2)[0]
        if self.order_fall == 0 and c > self.text:
            self.min_ctx = self.max_ctx = c
        else:
            self._update_model()

    # ---------------------------------------------------------------- decoding
    def decode_symbol(self, rc) -> int:
        """Next symbol (0..255), -1 for the end mark (escape from the order -1 context), -2 for a data error."""
        m = self.m
        u16 = _U16
        u32 = _U32
        mc = self.min_ctx
        ns = u16.unpack_from(m, mc)[0]
        if ns != 1:
            s = u32.unpack_from(m, mc + 4)[0]
            summ = u16.unpack_from(m, mc + 2)[0]
            count = rc.threshold(summ)
            hi = m[s + 1]
            if count < hi:
                rc.decode(0, hi)
                self.found = s
                sym = m[s]
                # update1_0
                self.prev_success = 1 if 2 * hi > summ else 0
                self.run_length += self.prev_success
                u16.pack_into(m, mc + 2, (summ + 4) & 0xFFFF)
                m[s + 1] = hi = (hi + 4) & 0xFF
                if hi > MAX_FREQ:
                    self._rescale()
                self._next_context()
                return sym
            self.prev_success = 0
            for _ in range(ns - 1):
                s += 6
                f = m[s + 1]
                hi += f
                if hi > count:
                    rc.decode(hi - f, f)
                    self.found = s
                    sym = m[s]
                    # update1
                    f = (f + 4) & 0xFF
                    m[s + 1] = f
                    u16.pack_into(m, mc + 2, (summ + 4) & 0xFFFF)
                    if f > m[s - 5]:
                        t = m[s:s + 6]
                        m[s:s + 6] = m[s - 6:s]
                        m[s - 6:s] = t
                        s -= 6
                        self.found = s
                        if f > MAX_FREQ:
                            self._rescale()
                    self._next_context()
                    return sym
            if count >= summ:
                return -2
            self.hibits = HB2FLAG[m[self.found]]
            rc.decode(hi, summ - hi)
            masked = bytearray(256)
            st = u32.unpack_from(m, mc + 4)[0]
            for k in range(ns):
                masked[m[st + 6 * k]] = 1
        else:
            os_ = mc + 2
            suf = u32.unpack_from(m, mc + 8)[0]
            self.hibits = HB2FLAG[m[self.found]]
            row = self.bin_summ[m[os_ + 1] - 1]
            idx = (self.prev_success + NS2BSINDX[u16.unpack_from(m, suf)[0] - 1] + self.hibits
                   + 2 * HB2FLAG[m[os_]] + ((self.run_length >> 26) & 0x20))
            prob = row[idx]
            if rc.bit(prob, BIN_SCALE) == 0:
                row[idx] = (prob + (1 << INT_BITS) - ((prob + 32) >> 7)) & 0xFFFF
                self.found = os_
                sym = m[os_]
                f = m[os_ + 1]
                m[os_ + 1] = f + (1 if f < 128 else 0)
                self.prev_success = 1
                self.run_length += 1
                self._next_context()
                return sym
            prob = (prob - ((prob + 32) >> 7)) & 0xFFFF
            row[idx] = prob
            self.init_esc = EXP_ESCAPE[prob >> 10]
            masked = bytearray(256)
            masked[m[os_]] = 1
            self.prev_success = 0
        n_masked = ns
        while True:
            while True:
                self.order_fall += 1
                suf = u32.unpack_from(m, mc + 8)[0]
                if not suf:
                    return -1
                mc = suf
                ns = u16.unpack_from(m, mc)[0]
                if ns != n_masked:
                    break
            self.min_ctx = mc
            s = u32.unpack_from(m, mc + 4)[0]
            ps = []
            hi = 0
            num = ns - n_masked
            while len(ps) != num:
                if not masked[m[s]]:
                    hi += m[s + 1]
                    ps.append(s)
                s += 6
            # make escape frequency (SEE)
            if ns != 256:
                non_masked = ns - n_masked
                sufc = u32.unpack_from(m, mc + 8)[0]
                summ_c = u16.unpack_from(m, mc + 2)[0]
                see = self.see[NS2INDX[non_masked - 1]][
                    (1 if non_masked < u16.unpack_from(m, sufc)[0] - ns else 0)
                    + 2 * (1 if summ_c < 11 * ns else 0)
                    + 4 * (1 if n_masked > non_masked else 0)
                    + self.hibits]
                r = see[0] >> see[1]
                see[0] = (see[0] - r) & 0xFFFF
                esc = r + (1 if r == 0 else 0)
            else:
                see = self.dummy_see
                esc = 1
            freq_sum = esc + hi
            count = rc.threshold(freq_sum)
            if count < hi:
                acc = 0
                for s in ps:
                    acc += m[s + 1]
                    if acc > count:
                        break
                f = m[s + 1]
                rc.decode(acc - f, f)
                # SEE update
                if see[1] < PERIOD_BITS:
                    see[2] = (see[2] - 1) & 0xFF
                    if see[2] == 0:
                        see[0] = (see[0] << 1) & 0xFFFF
                        see[2] = (3 << see[1]) & 0xFF
                        see[1] += 1
                self.found = s
                sym = m[s]
                # update2
                f = (f + 4) & 0xFF
                m[s + 1] = f
                u16.pack_into(m, mc + 2, (u16.unpack_from(m, mc + 2)[0] + 4) & 0xFFFF)
                if f > MAX_FREQ:
                    self._rescale()
                self.run_length = self.init_rl
                self._update_model()
                return sym
            if count >= freq_sum:
                return -2
            rc.decode(hi, freq_sum - hi)
            see[0] = (see[0] + freq_sum) & 0xFFFF
            for s in ps:
                masked[m[s]] = 1
            n_masked = ns


def decode_7z(data: bytes, order: int, mem_size: int, out_size: int) -> bytes:
    """7-Zip PPMD coder (030401) stream -> ``out_size`` bytes."""
    if not 2 <= order <= MAX_O:
        raise PpmdError(f"PPMd order {order} out of range")
    model = Ppmd7(mem_size)
    model.init(order)
    rc = RangeDec7z(data, 0)
    out = bytearray()
    dec = model.decode_symbol
    for _ in range(out_size):
        try:
            sym = dec(rc)
        except (ZeroDivisionError, IndexError, struct.error) as ex:
            raise PpmdError(f"PPMd data error after {len(out)} bytes ({type(ex).__name__})") from None
        if sym < 0:
            if sym == -1:
                break
            raise PpmdError(f"PPMd data error after {len(out)} bytes")
        out.append(sym)
    if len(out) < out_size:
        raise PpmdError(f"PPMd stream ended after {len(out)} of {out_size} bytes")
    return bytes(out)
