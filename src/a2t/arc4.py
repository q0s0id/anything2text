"""ARC4 (RC4) keystream for old encrypted formats (Inno Setup 4.2 - 6.3 chunks). Pure Python; if the optional
``cryptography`` package is installed its (decrepit) ARC4 is used for speed. ``A2T_PURE_ARC4=1`` forces pure Python."""
from __future__ import annotations

import os


def _fast():
    if os.environ.get("A2T_PURE_ARC4"):
        return None
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher  # type: ignore
        try:
            from cryptography.hazmat.decrepit.ciphers.algorithms import ARC4 as A  # type: ignore
        except ImportError:  # older cryptography
            from cryptography.hazmat.primitives.ciphers.algorithms import ARC4 as A  # type: ignore
    except Exception:  # noqa: BLE001 - optional dependency
        return None
    return Cipher, A


class ARC4:
    """``crypt`` may be called repeatedly (the keystream continues); ``discard(n)`` drops n keystream bytes."""

    def __init__(self, key: bytes):
        if not 1 <= len(key) <= 256:
            raise ValueError("ARC4 key must be 1..256 bytes")
        f = _fast()
        self._enc = None
        if f and len(key) >= 5:  # cryptography accepts 40..2048-bit keys
            Cipher, A = f
            try:
                self._enc = Cipher(A(bytes(key)), mode=None).encryptor()
                return
            except Exception:  # noqa: BLE001 - e.g. a FIPS build without ARC4
                self._enc = None
        s = list(range(256))
        j = 0
        n = len(key)
        for i in range(256):
            j = (j + s[i] + key[i % n]) & 255
            s[i], s[j] = s[j], s[i]
        self.s, self.i, self.j = s, 0, 0

    def _stream(self, n: int) -> bytes:
        s, i, j = self.s, self.i, self.j
        out = bytearray(n)
        for k in range(n):
            i = (i + 1) & 255
            si = s[i]
            j = (j + si) & 255
            sj = s[j]
            s[i], s[j] = sj, si
            out[k] = s[(si + sj) & 255]
        self.i, self.j = i, j
        return bytes(out)

    def discard(self, n: int) -> None:
        self.crypt(bytes(n))

    def crypt(self, data: bytes) -> bytes:
        if self._enc is not None:
            return self._enc.update(bytes(data))
        n = len(data)
        if not n:
            return b""
        ks = self._stream(n)
        return (int.from_bytes(data, "little") ^ int.from_bytes(ks, "little")).to_bytes(n, "little")
