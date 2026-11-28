"""ChaCha20 / XChaCha20 stream cipher (RFC 8439 block function, draft-irtf-cfrg-xchacha HChaCha20) — pure Python.

Used for Inno Setup 6.4+ encrypted installers (XChaCha20 with a PBKDF2-SHA256 key). The original 64-bit block counter
+ 64-bit nonce layout (as libsodium's crypto_stream_xchacha20 and Inno Setup's ChaCha20.pas use for XChaCha20). If the
optional `cryptography` package is installed its ChaCha20 does the keystream (identical output for streams below
2^32 blocks = 256 GiB); ``A2T_PURE_CHACHA=1`` forces the pure-Python path (~1-2 MB/s)."""
from __future__ import annotations

import os
import struct

_SIGMA = (0x61707865, 0x3320646E, 0x79622D32, 0x6B206574)
M = 0xFFFFFFFF


def _rounds(s):
    x = list(s)
    for _ in range(10):
        for a, b, c, d in ((0, 4, 8, 12), (1, 5, 9, 13), (2, 6, 10, 14), (3, 7, 11, 15),
                           (0, 5, 10, 15), (1, 6, 11, 12), (2, 7, 8, 13), (3, 4, 9, 14)):
            x[a] = (x[a] + x[b]) & M; t = x[d] ^ x[a]; x[d] = ((t << 16) | (t >> 16)) & M  # noqa: E702
            x[c] = (x[c] + x[d]) & M; t = x[b] ^ x[c]; x[b] = ((t << 12) | (t >> 20)) & M  # noqa: E702
            x[a] = (x[a] + x[b]) & M; t = x[d] ^ x[a]; x[d] = ((t << 8) | (t >> 24)) & M  # noqa: E702
            x[c] = (x[c] + x[d]) & M; t = x[b] ^ x[c]; x[b] = ((t << 7) | (t >> 25)) & M  # noqa: E702
    return x


def hchacha20(key: bytes, nonce16: bytes) -> bytes:
    if len(key) != 32 or len(nonce16) != 16:
        raise ValueError("HChaCha20 needs a 32-byte key and a 16-byte nonce")
    x = _rounds(_SIGMA + struct.unpack("<8I", key) + struct.unpack("<4I", nonce16))
    return struct.pack("<8I", *(x[0:4] + x[12:16]))


def _fast():
    if os.environ.get("A2T_PURE_CHACHA"):
        return None
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms  # type: ignore
    except Exception:  # noqa: BLE001 - optional dependency
        return None
    return Cipher, algorithms


def backend() -> str:
    return "cryptography" if _fast() else "pure-python"


class ChaCha20:
    """Keystream XOR with a 32-byte key, an 8-byte nonce and a 64-bit block counter; ``crypt`` may be called
    repeatedly (the stream continues)."""

    def __init__(self, key: bytes, nonce8: bytes, counter: int = 0):
        if len(key) != 32 or len(nonce8) != 8:
            raise ValueError("ChaCha20 needs a 32-byte key and an 8-byte nonce")
        self.key, self.nonce, self.counter = key, nonce8, counter
        self.buf = b""
        f = _fast()
        self._enc = None
        if f and counter < 1 << 32:
            Cipher, algorithms = f
            # cryptography's 16-byte nonce = 32-bit LE counter + 96-bit nonce; with the original layout's counter
            # high word 0 this is the same state (words 12..15 = counter lo, counter hi, nonce).
            iv = struct.pack("<Q", counter) + nonce8
            self._enc = Cipher(algorithms.ChaCha20(key, iv), mode=None).encryptor()

    def _block(self) -> bytes:
        s = _SIGMA + struct.unpack("<8I", self.key) + (self.counter & M, self.counter >> 32 & M) + struct.unpack("<2I", self.nonce)
        x = _rounds(s)
        self.counter += 1
        return struct.pack("<16I", *((x[i] + s[i]) & M for i in range(16)))

    def crypt(self, data: bytes) -> bytes:
        if self._enc is not None:
            return self._enc.update(bytes(data))
        n = len(data)
        ks = bytearray(self.buf)
        while len(ks) < n:
            ks += self._block()
        self.buf = bytes(ks[n:])
        if not n:
            return b""
        return (int.from_bytes(data, "little") ^ int.from_bytes(ks[:n], "little")).to_bytes(n, "little")


def xchacha20(key: bytes, nonce24: bytes, counter: int = 0) -> ChaCha20:
    if len(nonce24) != 24:
        raise ValueError("XChaCha20 needs a 24-byte nonce")
    return ChaCha20(hchacha20(key, nonce24[:16]), nonce24[16:], counter)
