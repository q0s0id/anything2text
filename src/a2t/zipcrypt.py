"""ZIP entry decryption: traditional PKWARE encryption ("ZipCrypto", APPNOTE 6.1) and WinZip AES (AE-1 / AE-2,
method 99 with extra field 0x9901: PBKDF2-HMAC-SHA1 1000 rounds, AES-128/192/256 in CTR mode with a little-endian
counter from 1, 2-byte password verifier, 10-byte HMAC-SHA1 authentication code). Stdlib + a2t.aes (which uses the
optional ``cryptography`` package for speed when installed)."""
from __future__ import annotations

import hashlib
import hmac
import struct
import zlib

_CRC = [0] * 256
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = (_c >> 1) ^ 0xEDB88320 if _c & 1 else _c >> 1
    _CRC[_i] = _c

AES_STRENGTH = {1: (8, 16), 2: (12, 24), 3: (16, 32)}  # strength -> (salt bytes, key bytes)


class ZipCryptoKeys:
    def __init__(self, password: bytes):
        self.k0, self.k1, self.k2 = 305419896, 591751049, 878082192
        for b in password:
            self._update(b)

    def _update(self, b):
        self.k0 = (self.k0 >> 8) ^ _CRC[(self.k0 ^ b) & 0xFF]
        self.k1 = (self.k1 + (self.k0 & 0xFF)) & 0xFFFFFFFF
        self.k1 = (self.k1 * 134775813 + 1) & 0xFFFFFFFF
        self.k2 = (self.k2 >> 8) ^ _CRC[(self.k2 ^ (self.k1 >> 24)) & 0xFF]

    def decrypt(self, data: bytes) -> bytes:
        k0, k1, k2 = self.k0, self.k1, self.k2
        crc = _CRC
        out = bytearray(len(data))
        for i, c in enumerate(data):
            t = (k2 | 2) & 0xFFFF
            p = c ^ (((t * (t ^ 1)) >> 8) & 0xFF)
            out[i] = p
            k0 = (k0 >> 8) ^ crc[(k0 ^ p) & 0xFF]
            k1 = ((k1 + (k0 & 0xFF)) * 134775813 + 1) & 0xFFFFFFFF
            k2 = (k2 >> 8) ^ crc[(k2 ^ (k1 >> 24)) & 0xFF]
        self.k0, self.k1, self.k2 = k0, k1, k2
        return bytes(out)


def _pw_variants(pw: str) -> list:
    out = []
    for enc in ("utf-8", "cp437", "cp1252"):
        try:
            b = pw.encode(enc)
        except UnicodeEncodeError:
            continue
        if b not in out:
            out.append(b)
    return out


def zipcrypto_decrypt(raw: bytes, passwords, check_byte: int, check_alt: int | None = None):
    """-> (plaintext without the 12-byte header, password) or (None, None) when no password passes the check byte.
    ``check_byte``: high byte of the CRC (or of the DOS time when sizes are in a data descriptor); ``check_alt``:
    the other one (some writers use it), also accepted."""
    if len(raw) < 12:
        return None, None
    for pw in passwords:
        for b in _pw_variants(pw):
            k = ZipCryptoKeys(b)
            head = k.decrypt(raw[:12])
            if head[11] == check_byte or (check_alt is not None and head[11] == check_alt):
                return k.decrypt(raw[12:]), pw
    return None, None


def aes_extra(extra: bytes):
    """WinZip AES extra field 0x9901 -> dict(vendor_version, strength, method) or None."""
    p = 0
    while p + 4 <= len(extra):
        hid, ln = struct.unpack_from("<HH", extra, p)
        if hid == 0x9901 and ln >= 7 and p + 4 + 7 <= len(extra):
            ver, vid, strength, method = struct.unpack_from("<H2sBH", extra, p + 4)
            return {"vendor_version": f"AE-{ver}", "vendor_id": vid.decode("latin-1"), "strength": strength,
                    "key_bits": AES_STRENGTH.get(strength, (0, 0))[1] * 8, "method": method}
        p += 4 + ln
    return None


def _ctr(key: bytes, data: bytes) -> bytes:
    from . import aes
    n = (len(data) + 15) // 16
    ks = bytearray()
    step = 1 << 16
    for start in range(0, n, step):
        cnt = b"".join(struct.pack("<QQ", i + 1, 0) for i in range(start, min(n, start + step)))
        ks += aes.ecb_encrypt(key, cnt)
    return (int.from_bytes(data, "little") ^ int.from_bytes(bytes(ks[:len(data)]), "little")).to_bytes(len(data), "little") \
        if data else b""


def winzip_aes_decrypt(raw: bytes, passwords, strength: int):
    """-> (plaintext (still compressed with the actual method), password, auth_ok) or (None, None, None)."""
    if strength not in AES_STRENGTH:
        return None, None, None
    sl, kl = AES_STRENGTH[strength]
    if len(raw) < sl + 2 + 10:
        return None, None, None
    salt, pv, body, auth = raw[:sl], raw[sl:sl + 2], raw[sl + 2:-10], raw[-10:]
    for pw in passwords:
        for b in _pw_variants(pw):
            dk = hashlib.pbkdf2_hmac("sha1", b, salt, 1000, 2 * kl + 2)
            if dk[-2:] != pv:
                continue
            mac = hmac.new(dk[kl:2 * kl], body, hashlib.sha1).digest()[:10]
            return _ctr(dk[:kl], body), pw, hmac.compare_digest(mac, auth)
    return None, None, None


def crc32(b: bytes) -> int:
    return zlib.crc32(b) & 0xFFFFFFFF
