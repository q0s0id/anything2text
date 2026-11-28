"""CCITT bilevel (fax) decoding for TIFF: Modified Huffman RLE (TIFF compression 2), T.4 / Group 3 one- and
two-dimensional (compression 3) and T.6 / Group 4 (compression 4). Clean-room from ITU-T T.4 / T.6 and TIFF 6.0 §10/11.

Output: packed rows (MSB first, rows padded to a byte), 1 bits = black, which is what libtiff hands back for these
compressions (so the TIFF photometric (MinIsWhite / MinIsBlack) then decides how the bits are shown)."""

from __future__ import annotations

_WT = ("00110101 000111 0111 1000 1011 1100 1110 1111 10011 10100 00111 01000 001000 000011 110100 110101 101010 101011 "
       "0100111 0001100 0001000 0010111 0000011 0000100 0101000 0101011 0010011 0100100 0011000 00000010 00000011 "
       "00011010 00011011 00010010 00010011 00010100 00010101 00010110 00010111 00101000 00101001 00101010 00101011 "
       "00101100 00101101 00000100 00000101 00001010 00001011 01010010 01010011 01010100 01010101 00100100 00100101 "
       "01011000 01011001 01011010 01011011 01001010 01001011 00110010 00110011 00110100")
_WM = ("11011 10010 010111 0110111 00110110 00110111 01100100 01100101 01101000 01100111 011001100 011001101 011010010 "
       "011010011 011010100 011010101 011010110 011010111 011011000 011011001 011011010 011011011 010011000 010011001 "
       "010011010 011000 010011011")
_BT = ("0000110111 010 11 10 011 0011 0010 00011 000101 000100 0000100 0000101 0000111 00000100 00000111 000011000 "
       "0000010111 0000011000 0000001000 00001100111 00001101000 00001101100 00000110111 00000101000 00000010111 "
       "00000011000 000011001010 000011001011 000011001100 000011001101 000001101000 000001101001 000001101010 "
       "000001101011 000011010010 000011010011 000011010100 000011010101 000011010110 000011010111 000001101100 "
       "000001101101 000011011010 000011011011 000001010100 000001010101 000001010110 000001010111 000001100100 "
       "000001100101 000001010010 000001010011 000000100100 000000110111 000000111000 000000100111 000000101000 "
       "000001011000 000001011001 000000101011 000000101100 000001011010 000001100110 000001100111")
_BM = ("0000001111 000011001000 000011001001 000001011011 000000110011 000000110100 000000110101 0000001101100 "
       "0000001101101 0000001001010 0000001001011 0000001001100 0000001001101 0000001110010 0000001110011 "
       "0000001110100 0000001110101 0000001110110 0000001110111 0000001010010 0000001010011 0000001010100 "
       "0000001010101 0000001011010 0000001011011 0000001100100 0000001100101")
_XM = ("00000001000 00000001100 00000001101 000000010010 000000010011 000000010100 000000010101 000000010110 "
       "000000010111 000000011100 000000011101 000000011110 000000011111")


def _table(term, makeup):
    t = {c: n for n, c in enumerate(term.split())}
    t.update({c: 64 * (n + 1) for n, c in enumerate(makeup.split())})
    t.update({c: 1792 + 64 * n for n, c in enumerate(_XM.split())})
    return t


WHITE, BLACK = _table(_WT, _WM), _table(_BT, _BM)
# 2-D mode codes -> (mode, vertical offset)
MODES = {"1": ("V", 0), "011": ("V", 1), "000011": ("V", 2), "0000011": ("V", 3), "010": ("V", -1),
         "000010": ("V", -2), "0000010": ("V", -3), "0001": ("P", 0), "001": ("H", 0)}
EOL = "000000000001"
_REV = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


class CCITTError(ValueError):
    pass


class _Reader:
    def __init__(self, data: bytes, lsb_first: bool):
        if lsb_first:
            data = data.translate(_REV)
        self.s = bin(int.from_bytes(b"\x01" + data, "big"))[3:] if data else ""
        self.p = 0

    def code(self, table, lo, hi):
        s, p = self.s, self.p
        for n in range(lo, hi + 1):
            v = table.get(s[p:p + n])
            if v is not None:
                self.p = p + n
                return v
        raise CCITTError(f"bad code at bit {p}")

    def run(self, colour) -> int:
        total = 0
        while True:
            v = self.code(BLACK, 2, 13) if colour else self.code(WHITE, 4, 12)
            total += v
            if v < 64:
                return total

    def at_eol(self) -> bool:
        return self.s.startswith("00000000000", self.p)

    def skip_eol(self) -> bool:
        """Skip fill zeros + an EOL if one starts here; True when one was skipped."""
        if not self.at_eol():
            return False
        q = self.s.find("1", self.p)
        if q < 0:
            self.p = len(self.s)
            return False
        self.p = q + 1
        return True

    def align(self):
        self.p = (self.p + 7) & ~7

    def done(self) -> bool:
        return self.p >= len(self.s)


def _row_1d(r: _Reader, w: int) -> list:
    """Changing elements of one Modified Huffman row (positions where the colour flips, starting from white)."""
    out, a0, colour = [], 0, 0
    while a0 < w:
        a0 += r.run(colour)
        if a0 > w:
            raise CCITTError(f"run past the row end ({a0} > {w})")
        out.append(a0)
        colour ^= 1
    return out


def _row_2d(r: _Reader, w: int, ref: list) -> list:
    out, a0, colour = [], -1, 0
    refp = ref + [w, w, w]
    i = 0
    while a0 < w:
        # b1: first changing element of the reference line right of a0 with the opposite colour (even index = to black);
        # the [w, w, w] tail bounds the search
        while refp[i] <= a0 or i % 2 != colour:
            i += 1
        b1, b2 = refp[i], refp[i + 1]
        mode, d = r.code(MODES, 1, 7) if not r.at_eol() else (None, 0)
        if mode is None:
            raise CCITTError("EOL inside a 2-D row")
        if mode == "P":
            a0 = b2
        elif mode == "H":
            start = max(a0, 0)
            a1 = start + r.run(colour)
            a2 = a1 + r.run(colour ^ 1)
            if a2 > w:
                raise CCITTError(f"run past the row end ({a2} > {w})")
            out += [a1, a2]
            a0 = a2
        else:
            a1 = b1 + d
            if a1 < max(a0, 0) or a1 > w:
                raise CCITTError(f"vertical mode outside the row ({a1})")
            out.append(a1)
            a0 = a1
            colour ^= 1
        # step back so b1 can be re-found from a0 (the reference pointer never needs to move left by more than 2)
        i = max(0, i - 2)
    return out


def _pack(changes: list, w: int) -> bytes:
    parts, pos, colour = [], 0, 0
    for c in changes:
        c = min(c, w)
        if c > pos:
            parts.append(("1" if colour else "0") * (c - pos))
            pos = c
        colour ^= 1
    if pos < w:
        parts.append(("1" if colour else "0") * (w - pos))
    s = "".join(parts)
    s += "0" * (-len(s) % 8)
    return int(s, 2).to_bytes(len(s) // 8, "big") if s else b""


def decode(data: bytes, compression: int, w: int, h: int, t4options: int = 0, t6options: int = 0,
           lsb_first: bool = False) -> tuple[bytes, str | None]:
    """-> (packed rows, problem or None). A damaged stream gives the rows decoded so far (the rest white) + the reason."""
    # no valid stream needs more than ~14 bits a pixel (1-pixel runs, 2-D mode codes) + an EOL and fill per row: cap the
    # bit string (one character per bit) for oversized / garbage strips
    data = data[:(w * h * 14 + h * 24) // 8 + 64]
    r = _Reader(data, lsb_first)
    rb = (w + 7) // 8
    rows, ref, problem = [], [], None
    two_d = compression == 4 or (compression == 3 and t4options & 1)
    try:
        for y in range(h):
            if compression == 2:
                if y:
                    r.align()
                ref = _row_1d(r, w)
            elif compression == 3:
                r.skip_eol()
                if r.done():
                    break
                if two_d:
                    tag = r.s[r.p:r.p + 1]
                    r.p += 1
                    ref = _row_1d(r, w) if tag == "1" else _row_2d(r, w, ref)
                else:
                    ref = _row_1d(r, w)
            else:
                if r.at_eol():  # EOFB
                    break
                ref = _row_2d(r, w, ref)
            rows.append(_pack(ref, w))
    except CCITTError as ex:
        problem = f"row {len(rows)}: {ex}"
    except IndexError:
        problem = f"row {len(rows)}: data ends inside the row"
    if len(rows) < h and problem is None:
        problem = f"only {len(rows)} of {h} rows coded"
    return b"".join(rows) + bytes(rb * (h - len(rows))), problem
