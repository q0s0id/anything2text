"""AES (FIPS-197) block cipher, ECB and CBC modes — pure Python, stdlib only.

Used for ECMA-376 (Office 2007+) document decryption. If the optional `cryptography` package is installed its
AES is used for speed (``backend() == "cryptography"``); otherwise a table-driven pure-Python implementation
(~1-2 MB/s) does the work. Both give identical results; ``A2T_PURE_AES=1`` forces the pure-Python path.
"""
from __future__ import annotations

import os
import struct

# ------------------------------------------------------------------ tables


def _build():
    sbox = [0] * 256
    inv = [0] * 256
    p = q = 1
    while True:  # multiplicative inverse via generator 3, affine transform
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ ((q << 1) | (q >> 7)) & 0xFF ^ ((q << 2) | (q >> 6)) & 0xFF ^ ((q << 3) | (q >> 5)) & 0xFF ^ ((q << 4) | (q >> 4)) & 0xFF
        x = (x ^ 0x63) & 0xFF
        sbox[p] = x
        inv[x] = p
        if p == 1:
            break
    sbox[0] = 0x63
    inv[0x63] = 0

    def mul(a, b):
        r = 0
        while b:
            if b & 1:
                r ^= a
            a = ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else a << 1
            b >>= 1
        return r

    te = [[0] * 256 for _ in range(4)]
    td = [[0] * 256 for _ in range(4)]
    for i in range(256):
        s = sbox[i]
        w = (mul(s, 2) << 24) | (s << 16) | (s << 8) | mul(s, 3)
        si = inv[i]
        v = (mul(si, 14) << 24) | (mul(si, 9) << 16) | (mul(si, 13) << 8) | mul(si, 11)
        for k in range(4):
            te[k][i] = ((w >> (8 * k)) | (w << (32 - 8 * k))) & 0xFFFFFFFF
            td[k][i] = ((v >> (8 * k)) | (v << (32 - 8 * k))) & 0xFFFFFFFF
    return sbox, inv, te, td, mul


SBOX, INV_SBOX, TE, TD, _mul = _build()
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


class AES:
    """One AES key (128/192/256-bit); encrypt_block / decrypt_block on 16-byte blocks."""

    def __init__(self, key: bytes):
        if len(key) not in (16, 24, 32):
            raise ValueError(f"AES key must be 16/24/32 bytes, not {len(key)}")
        nk = len(key) // 4
        self.rounds = nk + 6
        w = list(struct.unpack(f">{nk}I", key))
        for i in range(nk, 4 * (self.rounds + 1)):
            t = w[i - 1]
            if i % nk == 0:
                t = ((SBOX[(t >> 16) & 0xFF] << 24) | (SBOX[(t >> 8) & 0xFF] << 16) | (SBOX[t & 0xFF] << 8) | SBOX[t >> 24]) ^ (_RCON[i // nk - 1] << 24)
            elif nk > 6 and i % nk == 4:
                t = (SBOX[t >> 24] << 24) | (SBOX[(t >> 16) & 0xFF] << 16) | (SBOX[(t >> 8) & 0xFF] << 8) | SBOX[t & 0xFF]
            w.append(w[i - nk] ^ t)
        self.ek = w
        # decryption key schedule: reversed round keys, InvMixColumns on the middle ones
        dk = []
        for r in range(self.rounds, -1, -1):
            rk = w[4 * r:4 * r + 4]
            if 0 < r < self.rounds:
                rk = [TD[0][SBOX[x >> 24]] ^ TD[1][SBOX[(x >> 16) & 0xFF]] ^ TD[2][SBOX[(x >> 8) & 0xFF]] ^ TD[3][SBOX[x & 0xFF]] for x in rk]
            dk.extend(rk)
        self.dk = dk

    def encrypt_block(self, b: bytes) -> bytes:
        k = self.ek
        t0, t1, t2, t3 = TE
        s0, s1, s2, s3 = struct.unpack(">4I", b)
        s0 ^= k[0]; s1 ^= k[1]; s2 ^= k[2]; s3 ^= k[3]  # noqa: E702
        i = 4
        for _ in range(self.rounds - 1):
            a0 = t0[s0 >> 24] ^ t1[(s1 >> 16) & 255] ^ t2[(s2 >> 8) & 255] ^ t3[s3 & 255] ^ k[i]
            a1 = t0[s1 >> 24] ^ t1[(s2 >> 16) & 255] ^ t2[(s3 >> 8) & 255] ^ t3[s0 & 255] ^ k[i + 1]
            a2 = t0[s2 >> 24] ^ t1[(s3 >> 16) & 255] ^ t2[(s0 >> 8) & 255] ^ t3[s1 & 255] ^ k[i + 2]
            a3 = t0[s3 >> 24] ^ t1[(s0 >> 16) & 255] ^ t2[(s1 >> 8) & 255] ^ t3[s2 & 255] ^ k[i + 3]
            s0, s1, s2, s3 = a0, a1, a2, a3
            i += 4
        S = SBOX
        return struct.pack(
            ">4I",
            ((S[s0 >> 24] << 24) | (S[(s1 >> 16) & 255] << 16) | (S[(s2 >> 8) & 255] << 8) | S[s3 & 255]) ^ k[i],
            ((S[s1 >> 24] << 24) | (S[(s2 >> 16) & 255] << 16) | (S[(s3 >> 8) & 255] << 8) | S[s0 & 255]) ^ k[i + 1],
            ((S[s2 >> 24] << 24) | (S[(s3 >> 16) & 255] << 16) | (S[(s0 >> 8) & 255] << 8) | S[s1 & 255]) ^ k[i + 2],
            ((S[s3 >> 24] << 24) | (S[(s0 >> 16) & 255] << 16) | (S[(s1 >> 8) & 255] << 8) | S[s2 & 255]) ^ k[i + 3])

    def decrypt_block(self, b: bytes) -> bytes:
        k = self.dk
        t0, t1, t2, t3 = TD
        s0, s1, s2, s3 = struct.unpack(">4I", b)
        s0 ^= k[0]; s1 ^= k[1]; s2 ^= k[2]; s3 ^= k[3]  # noqa: E702
        i = 4
        for _ in range(self.rounds - 1):
            a0 = t0[s0 >> 24] ^ t1[(s3 >> 16) & 255] ^ t2[(s2 >> 8) & 255] ^ t3[s1 & 255] ^ k[i]
            a1 = t0[s1 >> 24] ^ t1[(s0 >> 16) & 255] ^ t2[(s3 >> 8) & 255] ^ t3[s2 & 255] ^ k[i + 1]
            a2 = t0[s2 >> 24] ^ t1[(s1 >> 16) & 255] ^ t2[(s0 >> 8) & 255] ^ t3[s3 & 255] ^ k[i + 2]
            a3 = t0[s3 >> 24] ^ t1[(s2 >> 16) & 255] ^ t2[(s1 >> 8) & 255] ^ t3[s0 & 255] ^ k[i + 3]
            s0, s1, s2, s3 = a0, a1, a2, a3
            i += 4
        S = INV_SBOX
        return struct.pack(
            ">4I",
            ((S[s0 >> 24] << 24) | (S[(s3 >> 16) & 255] << 16) | (S[(s2 >> 8) & 255] << 8) | S[s1 & 255]) ^ k[i],
            ((S[s1 >> 24] << 24) | (S[(s0 >> 16) & 255] << 16) | (S[(s3 >> 8) & 255] << 8) | S[s2 & 255]) ^ k[i + 1],
            ((S[s2 >> 24] << 24) | (S[(s1 >> 16) & 255] << 16) | (S[(s0 >> 8) & 255] << 8) | S[s3 & 255]) ^ k[i + 2],
            ((S[s3 >> 24] << 24) | (S[(s2 >> 16) & 255] << 16) | (S[(s1 >> 8) & 255] << 8) | S[s0 & 255]) ^ k[i + 3])


# ------------------------------------------------------------------ modes (optional fast backend)

def _fast():
    if os.environ.get("A2T_PURE_AES"):
        return None
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # type: ignore
    except Exception:  # noqa: BLE001 - optional dependency, any import problem means "not available"
        return None
    return Cipher, algorithms, modes


def backend() -> str:
    return "cryptography" if _fast() else "pure-python"


def _check(key: bytes, data: bytes, iv: bytes | None = None):
    if len(key) not in (16, 24, 32):
        raise ValueError(f"AES key must be 16/24/32 bytes, not {len(key)}")
    if len(data) % 16:
        raise ValueError("AES data length must be a multiple of 16")
    if iv is not None and len(iv) != 16:
        raise ValueError("AES IV must be 16 bytes")


def _run(key, data, iv, decrypt):
    f = _fast()
    if f is None:
        return None
    Cipher, algorithms, modes = f
    c = Cipher(algorithms.AES(key), modes.CBC(iv) if iv is not None else modes.ECB())
    x = c.decryptor() if decrypt else c.encryptor()
    return x.update(data) + x.finalize()


def ecb_decrypt(key: bytes, data: bytes) -> bytes:
    _check(key, data)
    r = _run(key, data, None, True)
    if r is not None:
        return r
    a = AES(key)
    return b"".join(a.decrypt_block(data[i:i + 16]) for i in range(0, len(data), 16))


def ecb_encrypt(key: bytes, data: bytes) -> bytes:
    _check(key, data)
    r = _run(key, data, None, False)
    if r is not None:
        return r
    a = AES(key)
    return b"".join(a.encrypt_block(data[i:i + 16]) for i in range(0, len(data), 16))


def cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    _check(key, data, iv)
    r = _run(key, data, iv, True)
    if r is not None:
        return r
    a = AES(key)
    out = bytearray()
    prev = int.from_bytes(iv, "big")
    for i in range(0, len(data), 16):
        blk = data[i:i + 16]
        out += (int.from_bytes(a.decrypt_block(blk), "big") ^ prev).to_bytes(16, "big")
        prev = int.from_bytes(blk, "big")
    return bytes(out)


def cbc_encrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    _check(key, data, iv)
    r = _run(key, data, iv, False)
    if r is not None:
        return r
    a = AES(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(data), 16):
        prev = a.encrypt_block((int.from_bytes(data[i:i + 16], "big") ^ int.from_bytes(prev, "big")).to_bytes(16, "big"))
        out += prev
    return bytes(out)
