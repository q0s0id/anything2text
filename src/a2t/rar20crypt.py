"""The RAR 2.0 cipher (members with unpack version 20 / 26 and the "encrypted" flag, written by RAR / WinRAR 2.x):
a 16-byte-block Feistel-style cipher with 32 rounds, a password-shuffled byte substitution table and keys that are
updated from the CRC32 table after every block. Pure Python; the initial substitution table and key constants are
the format's published constants (as in RARLAB's freeware unrar sources). The password is used as bytes (UTF-8 for
non-ASCII passwords, which matches RAR 2.x only for ASCII). RAR has no password check value: callers verify the
member CRC32."""
from __future__ import annotations

import struct

_INIT_SUBST = bytes((
    215, 19, 149, 35, 73, 197, 192, 205, 249, 28, 16, 119, 48, 221, 2, 42,
    232, 1, 177, 233, 14, 88, 219, 25, 223, 195, 244, 90, 87, 239, 153, 137,
    255, 199, 147, 70, 92, 66, 246, 13, 216, 40, 62, 29, 217, 230, 86, 6,
    71, 24, 171, 196, 101, 113, 218, 123, 93, 91, 163, 178, 202, 67, 44, 235,
    107, 250, 75, 234, 49, 167, 125, 211, 83, 114, 157, 144, 32, 193, 143, 36,
    158, 124, 247, 187, 89, 214, 141, 47, 121, 228, 61, 130, 213, 194, 174, 251,
    97, 110, 54, 229, 115, 57, 152, 94, 105, 243, 212, 55, 209, 245, 63, 11,
    164, 200, 31, 156, 81, 176, 227, 21, 76, 99, 139, 188, 127, 17, 248, 51,
    207, 120, 189, 210, 8, 226, 41, 72, 183, 203, 135, 165, 166, 60, 98, 7,
    122, 38, 155, 170, 69, 172, 252, 238, 39, 134, 59, 128, 236, 27, 240, 80,
    131, 3, 85, 206, 145, 79, 154, 142, 159, 220, 201, 133, 74, 64, 20, 129,
    224, 185, 138, 103, 173, 182, 43, 34, 254, 82, 198, 151, 231, 180, 58, 10,
    118, 26, 102, 12, 50, 132, 22, 191, 136, 111, 162, 179, 45, 4, 148, 108,
    161, 56, 78, 126, 242, 222, 15, 175, 146, 23, 33, 241, 181, 190, 77, 225,
    0, 46, 169, 186, 68, 95, 237, 65, 53, 208, 253, 168, 9, 18, 100, 52,
    116, 184, 160, 96, 109, 37, 30, 106, 140, 104, 150, 5, 204, 117, 112, 84,
))
M = 0xFFFFFFFF


def _crc_table():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC = _crc_table()


def _rol(x: int, n: int) -> int:
    return ((x << n) | (x >> (32 - n))) & M


class Rar20Cipher:
    def __init__(self, password: str):
        pw = password.encode("utf-8")
        self.key = [0xD3A3B879, 0x3F6D12F7, 0x7515A235, 0xA4E7F123]
        s = bytearray(_INIT_SUBST)
        pz = pw + b"\0"
        for j in range(256):
            for i in range(0, len(pw), 2):
                n1 = _CRC[(pz[i] - j) & 0xFF] & 0xFF
                n2 = _CRC[(pz[i + 1] + j) & 0xFF] & 0xFF
                k = 1
                while n1 != n2:
                    a, b = n1, (n1 + i + k) & 0xFF
                    s[a], s[b] = s[b], s[a]
                    n1 = (n1 + 1) & 0xFF
                    k += 1
        self.subst = bytes(s)
        p = pw + bytes(-len(pw) % 16)
        for i in range(0, len(pw), 16):
            self._encrypt_block(p[i:i + 16])

    def _sl(self, t: int) -> int:
        s = self.subst
        return s[t & 255] | s[(t >> 8) & 255] << 8 | s[(t >> 16) & 255] << 16 | s[t >> 24] << 24

    def _upd(self, buf: bytes):
        k, c = self.key, _CRC
        for i in range(0, 16, 4):
            k[0] ^= c[buf[i]]
            k[1] ^= c[buf[i + 1]]
            k[2] ^= c[buf[i + 2]]
            k[3] ^= c[buf[i + 3]]

    def _rounds(self, buf: bytes, order) -> bytes:
        k, sl = self.key, self._sl
        a, b, c, d = struct.unpack("<4I", buf)
        a ^= k[0]
        b ^= k[1]
        c ^= k[2]
        d ^= k[3]
        for i in order:
            ki = k[i & 3]
            ta = a ^ sl(((c + _rol(d, 11)) & M) ^ ki)
            tb = b ^ sl(((d ^ _rol(c, 17)) + ki) & M)
            a, b, c, d = c, d, ta, tb
        return struct.pack("<4I", c ^ k[0], d ^ k[1], a ^ k[2], b ^ k[3])

    def _encrypt_block(self, buf: bytes) -> bytes:
        out = self._rounds(buf, range(32))
        self._upd(out)
        return out

    def decrypt(self, data: bytes) -> bytes:
        """Decrypt whole 16-byte blocks (a trailing partial block is dropped)."""
        out = bytearray()
        order = range(31, -1, -1)
        for i in range(0, len(data) - 15, 16):
            blk = data[i:i + 16]
            out += self._rounds(blk, order)
            self._upd(blk)
        return bytes(out)
