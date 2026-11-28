"""PPMd variant I revision 1 (Dmitry Shkarin's PPMII var.I, "PPMd8" in 7-Zip's naming): the context model behind ZIP
compression method 98 (PPMd, APPNOTE 5.12). Pure Python.

Like a2t.ppmd7, the model lives in one emulated heap (12-byte units, 32-bit offsets, the sub-allocator with its
stamped free nodes, block gluing and text-area expansion) because what the model does when memory runs out
depends on the allocator's exact layout. Both restore methods used in ZIP files are implemented: RESTART (orders
2 - 6 in 7-Zip / WinZip) and CUT_OFF (orders 7 - 16: prune the context tree, keep the model). FREEZE (method 2) is
refused, as 7-Zip does. Written from the public-domain description of PPMd var.I (Shkarin's 2002 sources and Igor
Pavlov's public-domain Ppmd8 port document the algorithm; no code copied).

The range coder is Subbotin's carry-less coder, the same as RAR 3.x (``a2t.ppmd7.RangeDecRar``).

ZIP method 98 data: u16 parameters (bits 0-3 order - 1, bits 4-11 model memory in MB - 1, bits 12-15 restore
method), then the coded stream."""
from __future__ import annotations

import struct

from .ppmd7 import (BIN_SCALE, EXP_ESCAPE, INDX2UNITS, INIT_BIN_ESC, MAX_FREQ, N_INDEXES, PERIOD_BITS, UNITS2INDX,
                    UNIT_SIZE, PpmdError, RangeDecRar)

MAX_O = 16
EMPTY_NODE = 0xFFFFFFFF
RESTORE_RESTART, RESTORE_CUT_OFF, RESTORE_FREEZE = 0, 1, 2
RESTORE_NAMES = {0: "restart", 1: "cut-off", 2: "freeze"}

NS2BSINDX = [0, 2] + [4] * 9 + [6] * (256 - 11)
NS2INDX = list(range(5)) + [0] * 255
_m, _k = 5, 1
for _i in range(5, 260):
    NS2INDX[_i] = _m
    _k -= 1
    if _k == 0:
        _m += 1
        _k = _m - 4
del _i, _k, _m

_U32 = struct.Struct("<I")
_U16 = struct.Struct("<H")
_M32 = 0xFFFFFFFF


class Ppmd8:
    """PPMd var.I rev.1 model with an emulated heap of ``mem_size`` bytes."""

    def __init__(self, mem_size: int):
        if mem_size < 2048 or mem_size > 0xFFFFFFFF - 12 * 3:
            raise PpmdError(f"PPMd memory size {mem_size} out of range")
        self.size = mem_size
        self.align = 4 - (mem_size & 3)
        self.m = bytearray(self.align + mem_size + 3 * UNIT_SIZE)
        self.max_order = 0
        self.restore = 0

    # ---------------------------------------------------------------- allocator
    def _insert(self, node, indx):
        m = self.m
        _U32.pack_into(m, node, EMPTY_NODE)
        _U32.pack_into(m, node + 4, self.free[indx])
        _U32.pack_into(m, node + 8, INDX2UNITS[indx])
        self.free[indx] = node
        self.stamps[indx] += 1

    def _remove(self, indx):
        node = self.free[indx]
        self.free[indx] = _U32.unpack_from(self.m, node + 4)[0]
        self.stamps[indx] -= 1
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
        self.glue_count = 1 << 13
        self.stamps = [0] * N_INDEXES
        if self.lo != self.hi:
            u32.pack_into(m, self.lo, 0)
        head = 0
        prev = -1                       # -1: the local head, else the offset of a node's Next field
        free = self.free
        for i in range(N_INDEXES):
            nxt = free[i]
            free[i] = 0
            while nxt:
                node = nxt
                nu = u32.unpack_from(m, node + 8)[0]
                if nu:
                    if prev < 0:
                        head = nxt
                    else:
                        u32.pack_into(m, prev, nxt)
                    prev = node + 4
                    while True:
                        node2 = node + nu * UNIT_SIZE
                        if u32.unpack_from(m, node2)[0] != EMPTY_NODE:
                            break
                        nu = (nu + u32.unpack_from(m, node2 + 8)[0]) & _M32
                        u32.pack_into(m, node + 8, nu)
                        u32.pack_into(m, node2 + 8, 0)
                nxt = u32.unpack_from(m, node + 4)[0]
        if prev < 0:
            head = 0
        else:
            u32.pack_into(m, prev, 0)
        while head:
            node = head
            head = u32.unpack_from(m, node + 4)[0]
            nu = u32.unpack_from(m, node + 8)[0]
            if nu == 0:
                continue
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
                self.glue_count = (self.glue_count - 1) & _M32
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

    def _special_free(self, ptr):
        if ptr != self.units_start:
            self._insert(ptr, 0)
        else:
            self.units_start += UNIT_SIZE

    def _move_units_up(self, old, nu):
        indx = UNITS2INDX[nu - 1]
        if old > self.units_start + 16 * 1024 or old > self.free[indx]:
            return old
        p = self._remove(indx)
        n = nu * UNIT_SIZE
        self.m[p:p + n] = self.m[old:old + n]
        if old != self.units_start:
            self._insert(old, indx)
        else:
            self.units_start += INDX2UNITS[indx] * UNIT_SIZE
        return p

    def _expand_text_area(self):
        m = self.m
        u32 = _U32
        count = [0] * N_INDEXES
        if self.lo != self.hi:
            u32.pack_into(m, self.lo, 0)
        node = self.units_start
        while u32.unpack_from(m, node)[0] == EMPTY_NODE:
            u32.pack_into(m, node, 0)
            nu = u32.unpack_from(m, node + 8)[0]
            count[UNITS2INDX[nu - 1]] += 1
            node += nu * UNIT_SIZE
        self.units_start = node
        for i in range(N_INDEXES):
            nxt = -1                    # -1: free[i], else the offset of a node's Next field
            while count[i]:
                node = self.free[i] if nxt < 0 else u32.unpack_from(m, nxt)[0]
                while u32.unpack_from(m, node)[0] == 0:
                    after = u32.unpack_from(m, node + 4)[0]
                    if nxt < 0:
                        self.free[i] = after
                    else:
                        u32.pack_into(m, nxt, after)
                    node = after
                    self.stamps[i] -= 1
                    count[i] -= 1
                    if count[i] == 0:
                        break
                nxt = node + 4

    def _used_memory(self):
        v = 0
        for i in range(N_INDEXES):
            v += self.stamps[i] * INDX2UNITS[i]
        return (self.size - (self.hi - self.lo) - (self.units_start - self.text) - v * UNIT_SIZE) & _M32

    # ---------------------------------------------------------------- model
    def init(self, max_order: int, restore: int):
        self.max_order = max_order
        self.restore = restore
        self._restart()
        self.dummy_see = [0, PERIOD_BITS, 64]

    def _restart(self):
        m = self.m
        self.free = [0] * N_INDEXES
        self.stamps = [0] * N_INDEXES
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
        m[c] = 255
        m[c + 1] = 0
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
        self.bin_summ = [[0] * 64 for _ in range(25)]
        i = 0
        for mm in range(25):
            while NS2INDX[i] == mm:
                i += 1
            row = self.bin_summ[mm]
            for k in range(8):
                val = BIN_SCALE - INIT_BIN_ESC[k] // (i + 1)
                for r in range(0, 64, 8):
                    row[k + r] = val
        # SEE contexts: [summ, shift, count]
        self.see = []
        i = 0
        for mm in range(24):
            while NS2INDX[i + 3] == mm + 3:
                i += 1
            self.see.append([[(2 * i + 5) << (PERIOD_BITS - 4), PERIOD_BITS - 4, 7] for _ in range(32)])

    def _refresh(self, ctx, old_nu, scale):
        m = self.m
        i = m[ctx]
        s = self._shrink(_U32.unpack_from(m, ctx + 4)[0], old_nu, (i + 2) >> 1)
        _U32.pack_into(m, ctx + 4, s)
        flags = (m[ctx + 1] & (0x10 + 0x04 * scale)) + (0x08 if m[s] >= 0x40 else 0)
        esc = _U16.unpack_from(m, ctx + 2)[0] - m[s + 1]
        f = (m[s + 1] + scale) >> scale
        m[s + 1] = f
        sum_f = f
        for _ in range(i):
            s += 6
            esc -= m[s + 1]
            f = (m[s + 1] + scale) >> scale
            m[s + 1] = f
            sum_f += f
            if m[s] >= 0x40:
                flags |= 0x08
        _U16.pack_into(m, ctx + 2, (sum_f + (((esc & _M32) + scale) >> scale)) & 0xFFFF)
        m[ctx + 1] = flags & 0xFF

    def _cut_off(self, ctx, order):
        m = self.m
        u32 = _U32
        ns = m[ctx]
        if ns == 0:
            s = ctx + 2
            if u32.unpack_from(m, s + 2)[0] >= self.units_start:
                if order < self.max_order:
                    u32.pack_into(m, s + 2, self._cut_off(u32.unpack_from(m, s + 2)[0], order + 1))
                else:
                    u32.pack_into(m, s + 2, 0)
                if u32.unpack_from(m, s + 2)[0] or order <= 9:
                    return ctx
            self._special_free(ctx)
            return 0
        tmp = (ns + 2) >> 1
        st = self._move_units_up(u32.unpack_from(m, ctx + 4)[0], tmp)
        u32.pack_into(m, ctx + 4, st)
        i = ns
        s = st + ns * 6
        while s >= st:
            succ = u32.unpack_from(m, s + 2)[0]
            if succ < self.units_start:
                s2 = st + i * 6
                i -= 1
                u32.pack_into(m, s + 2, 0)
                t = m[s:s + 6]
                m[s:s + 6] = m[s2:s2 + 6]
                m[s2:s2 + 6] = t
            elif order < self.max_order:
                u32.pack_into(m, s + 2, self._cut_off(succ, order + 1))
            else:
                u32.pack_into(m, s + 2, 0)
            s -= 6
        if i != ns and order:
            m[ctx] = i & 0xFF
            s = st
            if i < 0:
                self._insert(s, UNITS2INDX[tmp - 1])
                self._special_free(ctx)
                return 0
            if i == 0:
                m[ctx + 1] = (m[ctx + 1] & 0x10) + (0x08 if m[s] >= 0x40 else 0)
                m[ctx + 2:ctx + 8] = m[s:s + 6]
                self._insert(s, UNITS2INDX[tmp - 1])
                m[ctx + 3] = (m[ctx + 3] + 11) >> 3
            else:
                self._refresh(ctx, tmp, 1 if _U16.unpack_from(m, ctx + 2)[0] > 16 * i else 0)
        return ctx

    def _restore_model(self, c1):
        m = self.m
        u32 = _U32
        self.text = self.align
        c = self.max_ctx
        while c != c1:
            n = (m[c] - 1) & 0xFF
            m[c] = n
            if n == 0:
                s = u32.unpack_from(m, c + 4)[0]
                m[c + 1] = (m[c + 1] & 0x10) + (0x08 if m[s] >= 0x40 else 0)
                m[c + 2:c + 8] = m[s:s + 6]
                self._special_free(s)
                m[c + 3] = (m[c + 3] + 11) >> 3
            else:
                self._refresh(c, (n + 3) >> 1, 0)
            c = u32.unpack_from(m, c + 8)[0]
        while c != self.min_ctx:
            if m[c] == 0:
                f = m[c + 3]
                m[c + 3] = f - (f >> 1)
            else:
                sf = (_U16.unpack_from(m, c + 2)[0] + 4) & 0xFFFF
                _U16.pack_into(m, c + 2, sf)
                if sf > 128 + 4 * m[c]:
                    self._refresh(c, (m[c] + 2) >> 1, 1)
            c = u32.unpack_from(m, c + 8)[0]
        if self.restore == RESTORE_RESTART or self._used_memory() < (self.size >> 1):
            self._restart()
        else:
            while u32.unpack_from(m, self.max_ctx + 8)[0]:
                self.max_ctx = u32.unpack_from(m, self.max_ctx + 8)[0]
            while True:
                self._cut_off(self.max_ctx, 0)
                self._expand_text_area()
                if self._used_memory() <= 3 * (self.size >> 2):
                    break
            self.glue_count = 0
            self.order_fall = self.max_order

    def _create_successors(self, skip, s1, c):
        m = self.m
        u32 = _U32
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
            if s1 is not None:
                s = s1
                s1 = None
            elif m[c] != 0:
                s = u32.unpack_from(m, c + 4)[0]
                while m[s] != fsym:
                    s += 6
                if m[s + 1] < MAX_FREQ - 9:
                    m[s + 1] += 1
                    _U16.pack_into(m, c + 2, (_U16.unpack_from(m, c + 2)[0] + 1) & 0xFFFF)
            else:
                s = c + 2
                if m[s + 1] < 24 and m[u32.unpack_from(m, c + 8)[0]] == 0:
                    m[s + 1] += 1
            succ = u32.unpack_from(m, s + 2)[0]
            if succ != up_branch:
                c = succ
                if not ps:
                    return c
                break
            ps.append(s)
        up_sym = m[up_branch]
        up_succ = up_branch + 1
        flags = (0x10 if fsym >= 0x40 else 0) + (0x08 if up_sym >= 0x40 else 0)
        if m[c] == 0:
            up_freq = m[c + 3]
        else:
            s = u32.unpack_from(m, c + 4)[0]
            while m[s] != up_sym:
                s += 6
            cf = m[s + 1] - 1
            s0 = (_U16.unpack_from(m, c + 2)[0] - m[c] - cf) & _M32
            if 2 * cf <= s0:
                up_freq = 1 + (1 if 5 * cf > s0 else 0)
            else:
                up_freq = 1 + ((cf + 2 * s0 - 3) & _M32) // s0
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
            m[c1] = 0
            m[c1 + 1] = flags
            m[c1 + 2] = up_sym
            m[c1 + 3] = up_freq
            u32.pack_into(m, c1 + 4, up_succ)
            u32.pack_into(m, c1 + 8, c)
            u32.pack_into(m, ps.pop() + 2, c1)
            c = c1
        return c

    def _reduce_order(self, s1, c):
        m = self.m
        u32 = _U32
        fs = self.found
        fsym = m[fs]
        c1 = c
        up_branch = self.text
        u32.pack_into(m, fs + 2, up_branch)
        self.order_fall += 1
        while True:
            if s1 is not None:
                c = u32.unpack_from(m, c + 8)[0]
                s = s1
                s1 = None
            else:
                suf = u32.unpack_from(m, c + 8)[0]
                if not suf:
                    return c
                c = suf
                if m[c]:
                    s = u32.unpack_from(m, c + 4)[0]
                    while m[s] != fsym:
                        s += 6
                    if m[s + 1] < MAX_FREQ - 9:
                        m[s + 1] += 2
                        _U16.pack_into(m, c + 2, (_U16.unpack_from(m, c + 2)[0] + 2) & 0xFFFF)
                else:
                    s = c + 2
                    if m[s + 1] < 32:
                        m[s + 1] += 1
            if u32.unpack_from(m, s + 2)[0]:
                break
            u32.pack_into(m, s + 2, up_branch)
            self.order_fall += 1
        if u32.unpack_from(m, s + 2)[0] <= up_branch:
            s2 = self.found
            self.found = s
            succ = self._create_successors(False, None, c)
            u32.pack_into(m, s + 2, succ)
            self.found = s2
        if self.order_fall == 1 and c1 == self.max_ctx:
            u32.pack_into(m, self.found + 2, u32.unpack_from(m, s + 2)[0])
            self.text -= 1
        return u32.unpack_from(m, s + 2)[0]

    def _update_model(self):
        m = self.m
        u32 = _U32
        u16 = _U16
        fs = self.found
        fsym = m[fs]
        ffreq = m[fs + 1]
        f_succ = u32.unpack_from(m, fs + 2)[0]
        minc = self.min_ctx
        s = None
        if ffreq < MAX_FREQ // 4:
            c = u32.unpack_from(m, minc + 8)[0]
            if c:
                if m[c] == 0:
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
        c = self.max_ctx
        if self.order_fall == 0 and f_succ:
            cs = self._create_successors(True, s, minc)
            if not cs:
                u32.pack_into(m, self.found + 2, 0)
                self._restore_model(c)
            else:
                u32.pack_into(m, self.found + 2, cs)
                self.max_ctx = cs
            return
        m[self.text] = fsym
        self.text += 1
        successor = self.text
        if self.text >= self.units_start:
            self._restore_model(c)
            return
        if not f_succ:
            cs = self._reduce_order(s, minc)
            if not cs:
                self._restore_model(c)
                return
            f_succ = cs
        elif f_succ < self.units_start:
            cs = self._create_successors(False, s, minc)
            if not cs:
                self._restore_model(c)
                return
            f_succ = cs
        self.order_fall -= 1
        if self.order_fall == 0:
            successor = f_succ
            if self.max_ctx != self.min_ctx:
                self.text -= 1
        minc = self.min_ctx
        ns = m[minc]
        s0 = (u16.unpack_from(m, minc + 2)[0] - ns - ffreq) & _M32
        flag = 0x08 if fsym >= 0x40 else 0
        while c != minc:
            ns1 = m[c]
            if ns1:
                if ns1 & 1:
                    old_nu = (ns1 + 1) >> 1
                    i = UNITS2INDX[old_nu - 1]
                    if i != UNITS2INDX[old_nu]:
                        ptr = self._alloc(i + 1)
                        if not ptr:
                            self._restore_model(c)
                            return
                        old = u32.unpack_from(m, c + 4)[0]
                        n = old_nu * UNIT_SIZE
                        m[ptr:ptr + n] = m[old:old + n]
                        self._insert(old, i)
                        u32.pack_into(m, c + 4, ptr)
                if 3 * ns1 + 1 < ns:
                    u16.pack_into(m, c + 2, (u16.unpack_from(m, c + 2)[0] + 1) & 0xFFFF)
            else:
                s2 = self._alloc(0)
                if not s2:
                    self._restore_model(c)
                    return
                m[s2:s2 + 6] = m[c + 2:c + 8]
                u32.pack_into(m, c + 4, s2)
                fr = m[s2 + 1]
                if fr < MAX_FREQ // 4 - 1:
                    fr <<= 1
                else:
                    fr = MAX_FREQ - 4
                m[s2 + 1] = fr
                u16.pack_into(m, c + 2, (fr + self.init_esc + (1 if ns > 2 else 0)) & 0xFFFF)
            sf_c = u16.unpack_from(m, c + 2)[0]
            cf = (2 * ffreq * (sf_c + 6)) & _M32
            sf = (s0 + sf_c) & _M32
            if cf < ((6 * sf) & _M32):
                cf = 1 + (1 if cf > sf else 0) + (1 if cf >= ((4 * sf) & _M32) else 0)
                sf_c += 4
            else:
                cf = (4 + (1 if cf > ((9 * sf) & _M32) else 0) + (1 if cf > ((12 * sf) & _M32) else 0)
                      + (1 if cf > ((15 * sf) & _M32) else 0))
                sf_c += cf
            u16.pack_into(m, c + 2, sf_c & 0xFFFF)
            s2 = u32.unpack_from(m, c + 4)[0] + (ns1 + 1) * 6
            u32.pack_into(m, s2 + 2, successor)
            m[s2] = fsym
            m[s2 + 1] = cf
            m[c + 1] |= flag
            m[c] = ns1 + 1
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
        esc = _U16.unpack_from(m, mc + 2)[0] - m[s + 1]
        adder = 1 if self.order_fall != 0 else 0
        f = (((m[s + 1] + 4) & 0xFF) + adder) >> 1
        m[s + 1] = f
        sum_f = f
        num = m[mc]
        for _ in range(num):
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
        esc &= _M32
        if m[s + 1] == 0:
            i = 0
            while True:
                i += 1
                s -= 6
                if m[s + 1] != 0:
                    break
            esc = (esc + i) & _M32
            new_num = num - i
            m[mc] = new_num
            if new_num == 0:
                sym = m[stats]
                fr = (2 * m[stats + 1] + esc - 1) // esc
                if fr > MAX_FREQ // 3:
                    fr = MAX_FREQ // 3
                succ = m[stats + 2:stats + 6]
                self._insert(stats, UNITS2INDX[((num + 2) >> 1) - 1])
                m[mc + 1] = (m[mc + 1] & 0x10) + (0x08 if sym >= 0x40 else 0)
                m[mc + 2] = sym
                m[mc + 3] = fr & 0xFF
                m[mc + 4:mc + 8] = succ
                self.found = mc + 2
                return
            n0 = (num + 2) >> 1
            n1 = (new_num + 2) >> 1
            if n0 != n1:
                _U32.pack_into(m, mc + 4, self._shrink(stats, n0, n1))
            flags = m[mc + 1] & ~0x08 & 0xFF
            s = _U32.unpack_from(m, mc + 4)[0]
            for k in range(new_num + 1):
                if m[s + 6 * k] >= 0x40:
                    flags |= 0x08
                    break
            m[mc + 1] = flags
        _U16.pack_into(m, mc + 2, (sum_f + esc - (esc >> 1)) & 0xFFFF)
        m[mc + 1] |= 0x04
        self.found = _U32.unpack_from(m, mc + 4)[0]

    def _next_context(self):
        c = _U32.unpack_from(self.m, self.found + 2)[0]
        if self.order_fall == 0 and c >= self.units_start:
            self.min_ctx = self.max_ctx = c
        else:
            self._update_model()
            self.min_ctx = self.max_ctx

    # ---------------------------------------------------------------- decoding
    def decode_symbol(self, rc) -> int:
        """Next symbol (0..255), -1 for the end mark (escape from the order -1 context), -2 for a data error."""
        m = self.m
        u16 = _U16
        u32 = _U32
        mc = self.min_ctx
        ns = m[mc]
        if ns != 0:
            s = u32.unpack_from(m, mc + 4)[0]
            summ = u16.unpack_from(m, mc + 2)[0]
            count = rc.threshold(summ)
            hi = m[s + 1]
            if count < hi:
                rc.decode(0, hi)
                self.found = s
                sym = m[s]
                # update1_0
                self.prev_success = 1 if 2 * hi >= summ else 0
                self.run_length += self.prev_success
                u16.pack_into(m, mc + 2, (summ + 4) & 0xFFFF)
                m[s + 1] = hi = (hi + 4) & 0xFF
                if hi > MAX_FREQ:
                    self._rescale()
                self._next_context()
                return sym
            self.prev_success = 0
            for _ in range(ns):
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
            rc.decode(hi, summ - hi)
            masked = bytearray(256)
            st = u32.unpack_from(m, mc + 4)[0]
            for k in range(ns + 1):
                masked[m[st + 6 * k]] = 1
        else:
            os_ = mc + 2
            row = self.bin_summ[NS2INDX[m[os_ + 1] - 1]]
            suf = u32.unpack_from(m, mc + 8)[0]
            idx = (NS2BSINDX[m[suf]] + self.prev_success + m[mc + 1] + ((self.run_length >> 26) & 0x20))
            prob = row[idx]
            if rc.threshold(BIN_SCALE) < prob:
                rc.decode(0, prob)
                row[idx] = (prob + 128 - ((prob + 32) >> 7)) & 0xFFFF
                self.found = os_
                sym = m[os_]
                f = m[os_ + 1]
                m[os_ + 1] = f + (1 if f < 196 else 0)
                self.prev_success = 1
                self.run_length += 1
                self._next_context()
                return sym
            rc.decode(prob, BIN_SCALE - prob)
            prob = (prob - ((prob + 32) >> 7)) & 0xFFFF
            row[idx] = prob
            self.init_esc = EXP_ESCAPE[prob >> 10]
            masked = bytearray(256)
            masked[m[os_]] = 1
            self.prev_success = 0
        while True:
            n_masked = m[mc]
            while True:
                self.order_fall += 1
                suf = u32.unpack_from(m, mc + 8)[0]
                if not suf:
                    return -1
                mc = suf
                if m[mc] != n_masked:
                    break
            self.min_ctx = mc
            ns = m[mc]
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
            if ns != 0xFF:
                sufc = u32.unpack_from(m, mc + 8)[0]
                see = self.see[NS2INDX[ns + 2] - 3][
                    (1 if u16.unpack_from(m, mc + 2)[0] > 11 * (ns + 1) else 0)
                    + 2 * (1 if 2 * ns < m[sufc] + n_masked else 0)
                    + m[mc + 1]]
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
                if see[1] < PERIOD_BITS:
                    see[2] = (see[2] - 1) & 0xFF
                    if see[2] == 0:
                        see[0] = (see[0] << 1) & 0xFFFF
                        see[2] = (3 << see[1]) & 0xFF
                        see[1] += 1
                self.found = s
                sym = m[s]
                # update2
                u16.pack_into(m, mc + 2, (u16.unpack_from(m, mc + 2)[0] + 4) & 0xFFFF)
                f = (f + 4) & 0xFF
                m[s + 1] = f
                if f > MAX_FREQ:
                    self._rescale()
                self.run_length = self.init_rl
                self._update_model()
                self.min_ctx = self.max_ctx
                return sym
            if count >= freq_sum:
                return -2
            rc.decode(hi, freq_sum - hi)
            see[0] = (see[0] + freq_sum) & 0xFFFF
            for s in ps:
                masked[m[s]] = 1


def parse_zip_props(raw: bytes):
    """ZIP method 98 header -> (order, memory bytes, restore method)."""
    if len(raw) < 2:
        raise PpmdError("PPMd data shorter than its 2-byte header")
    v = raw[0] | (raw[1] << 8)
    return (v & 15) + 1, (((v >> 4) & 0xFF) + 1) << 20, v >> 12


def decode_zip(raw: bytes, out_size: int, max_mem: int = 256 << 20, stop_at_end: bool = False) -> bytes:
    """ZIP compression method 98 (PPMd var.I rev.1) entry data -> ``out_size`` bytes (``stop_at_end``: the size is
    unknown, ``out_size`` is only a limit and the end mark ends the data)."""
    order, mem, restore = parse_zip_props(raw)
    if order < 2:
        raise PpmdError(f"PPMd order {order} out of range")
    if restore > RESTORE_CUT_OFF:
        what = RESTORE_NAMES.get(restore, restore)
        raise PpmdError(f"PPMd restore method {what} is not supported (7-Zip refuses it too)")
    if mem > max_mem:
        raise PpmdError(f"PPMd model memory {mem >> 20} MB refused (limit {max_mem >> 20} MB)")
    model = Ppmd8(mem)
    model.init(order, restore)
    rc = RangeDecRar(raw, 2)
    if rc.code == 0xFFFFFFFF:
        raise PpmdError("PPMd stream: bad range coder start")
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
    if len(out) < out_size and not stop_at_end:
        raise PpmdError(f"PPMd stream ended after {len(out)} of {out_size} bytes")
    return bytes(out)
