"""Legacy Office (97-2003) document decryption, stdlib only ([MS-OFFCRYPTO] 2.3.5 / 2.3.6 / 2.3.7).

* RC4 "binary" encryption (Office 97/2000, EncryptionVersionInfo 1.1): MD5 key derivation, 16-byte salt,
  verifier + MD5 verifier hash; per-block keys MD5(H1[:5] + block).
* RC4 CryptoAPI encryption (EncryptionVersionInfo 2|3|4 . 2): EncryptionHeader (algorithm, key size, CSP name) +
  EncryptionVerifier; SHA-1 key derivation SHA1(salt + password), per-block keys SHA1(H0 + block) truncated to the
  key size (40-bit keys zero-padded to 128 bits as CryptoAPI does).
* XOR obfuscation method 1 (Excel): key/verifier check (2.3.7.1/2.3.7.2) and the 16-byte XOR array.

Decryption is only attempted with passwords the caller supplies plus the well-known defaults Office itself uses
("VelvetSweatshop" for workbooks that are only write-protected, and the empty password). Nothing is brute-forced.
"""

from __future__ import annotations

import hashlib
import struct

DEFAULT_PASSWORDS = ("VelvetSweatshop", "")

ALG_IDS = {0x6801: "RC4", 0x660E: "AES-128", 0x660F: "AES-192", 0x6610: "AES-256"}
HASH_IDS = {0x8004: "SHA-1", 0x8003: "MD5"}


def rc4(key: bytes, data: bytes, skip: int = 0) -> bytes:
    s = list(range(256))
    j = 0
    kl = len(key)
    for i in range(256):
        j = (j + s[i] + key[i % kl]) & 0xFF
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray(len(data))
    for _ in range(skip):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
    for n, b in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out[n] = b ^ s[(s[i] + s[j]) & 0xFF]
    return bytes(out)


def _xor(a: bytes, b: bytes) -> bytes:
    n = len(a)
    return (int.from_bytes(a, "little") ^ int.from_bytes(b[:n], "little")).to_bytes(n, "little")


class CryptoError(ValueError):
    pass


class Rc4Cipher:
    """Password-verified RC4 key schedule (binary or CryptoAPI flavour)."""

    def __init__(self, kind: str, salt: bytes, verifier: bytes, verifier_hash: bytes, key_bits: int = 128, header: dict | None = None):
        self.kind, self.salt, self.verifier, self.verifier_hash = kind, salt, verifier, verifier_hash
        self.key_bits = key_bits or 40
        self.header = header or {}
        self.base: bytes | None = None
        self.password: str | None = None

    # -- key derivation
    def _base(self, password: str) -> bytes:
        pw = password[:255].encode("utf-16-le")
        if self.kind == "rc4":
            h0 = hashlib.md5(pw).digest()[:5]
            return hashlib.md5((h0 + self.salt) * 16).digest()[:5]
        return hashlib.sha1(self.salt + pw).digest()

    def block_key(self, block: int, base: bytes | None = None) -> bytes:
        base = base if base is not None else self.base
        bk = struct.pack("<I", block & 0xFFFFFFFF)
        if self.kind == "rc4":
            return hashlib.md5(base + bk).digest()
        k = hashlib.sha1(base + bk).digest()[: self.key_bits // 8]
        if self.key_bits == 40:
            k = k + b"\0" * 11
        return k

    def check(self, password: str) -> bool:
        base = self._base(password)
        dec = rc4(self.block_key(0, base), self.verifier + self.verifier_hash)
        ver, vh = dec[:16], dec[16:]
        calc = hashlib.md5(ver).digest() if self.kind == "rc4" else hashlib.sha1(ver).digest()
        if calc == vh[: len(calc)]:
            self.base, self.password = base, password
            return True
        return False

    def unlock(self, passwords) -> bool:
        for pw in passwords:
            if pw is not None and self.check(pw):
                return True
        return False

    # -- data
    def keystream(self, length: int, block_size: int, start_block: int = 0) -> bytes:
        """Keystream for a byte stream re-keyed every `block_size` bytes (stream position 0 = block start_block)."""
        out = bytearray()
        b = start_block
        while len(out) < length:
            out += rc4(self.block_key(b), bytes(min(block_size, length - len(out))))
            b += 1
        return bytes(out)

    def decrypt_stream(self, data: bytes, block_size: int) -> bytes:
        return _xor(data, self.keystream(len(data), block_size))

    def decrypt_block(self, data: bytes, block: int) -> bytes:
        """One continuous RC4 run keyed with `block` (PowerPoint persist objects, CryptoAPI pictures)."""
        return rc4(self.block_key(block), data)

    def describe(self) -> dict:
        d = {"method": "RC4" if self.kind == "rc4" else "RC4 CryptoAPI", "key_bits": self.key_bits if self.kind != "rc4" else 40,
             "salt": self.salt.hex()}
        d.update({k: v for k, v in self.header.items() if v not in (None, "")})
        return d


def parse_encryption_info(d: bytes, off: int = 0) -> Rc4Cipher:
    """EncryptionVersionInfo + RC4 / RC4 CryptoAPI header & verifier (as in FILEPASS after wEncryptionType, the
    start of a Word table stream, or a PowerPoint CryptSession10Container)."""
    if len(d) < off + 4:
        raise CryptoError("encryption header truncated")
    major, minor = struct.unpack_from("<HH", d, off)
    p = off + 4
    if major == 1 and minor == 1:
        if len(d) < p + 48:
            raise CryptoError("RC4 encryption header truncated")
        return Rc4Cipher("rc4", d[p:p + 16], d[p + 16:p + 32], d[p + 32:p + 48], 40, {"version": "1.1"})
    if major in (2, 3, 4) and minor == 2:
        if len(d) < p + 8:
            raise CryptoError("CryptoAPI header truncated")
        _flags, hsize = struct.unpack_from("<II", d, p)
        p += 8
        h = d[p:p + hsize]
        if len(h) < 32:
            raise CryptoError("CryptoAPI EncryptionHeader truncated")
        hflags, _extra, alg, alg_hash, key_bits, prov = struct.unpack_from("<IIIIII", h, 0)
        csp = h[32:].decode("utf-16-le", "replace").split("\0")[0]
        hdr = {"version": f"{major}.{minor}", "algorithm": ALG_IDS.get(alg, f"0x{alg:04X}"), "hash": HASH_IDS.get(alg_hash, f"0x{alg_hash:04X}"),
               "provider_type": prov, "csp_name": csp, "header_flags": f"0x{hflags:08X}"}
        if alg not in (0x6801, 0):
            raise CryptoError(f"unsupported CryptoAPI algorithm {hdr['algorithm']}")
        p += hsize
        if len(d) < p + 4:
            raise CryptoError("EncryptionVerifier truncated")
        ssize = struct.unpack_from("<I", d, p)[0]
        if ssize != 16 or len(d) < p + 4 + 16 + 16 + 4:
            raise CryptoError("EncryptionVerifier malformed")
        salt = d[p + 4:p + 20]
        ver = d[p + 20:p + 36]
        vhs = struct.unpack_from("<I", d, p + 36)[0]
        vh = d[p + 40:p + 40 + min(vhs, 64)]
        return Rc4Cipher("cryptoapi", salt, ver, vh, key_bits or 40, hdr)
    raise CryptoError(f"unsupported encryption version {major}.{minor}")


# -- XOR obfuscation (method 1, Excel)
_INITIAL_CODE = (0xE1F0, 0x1D0F, 0xCC9C, 0x84C0, 0x110C, 0x0E10, 0xF1CE, 0x313E, 0x1872, 0xE139, 0xD40F, 0x84F9, 0x280C, 0xA96A, 0x4EC3)
_PAD = bytes((0xBB, 0xFF, 0xFF, 0xBA, 0xFF, 0xFF, 0xB9, 0x80, 0x00, 0xBE, 0x0F, 0x00, 0xBF, 0x0F, 0x00))
_MATRIX = (
    (0xAEFC, 0x4DD9, 0x9BB2, 0x2745, 0x4E8A, 0x9D14, 0x2A09), (0x7B61, 0xF6C2, 0xFDA5, 0xEB6B, 0xC6F7, 0x9DCF, 0x2BBF),
    (0x4563, 0x8AC6, 0x05AD, 0x0B5A, 0x16B4, 0x2D68, 0x5AD0), (0x0375, 0x06EA, 0x0DD4, 0x1BA8, 0x3750, 0x6EA0, 0xDD40),
    (0xD849, 0xA0B3, 0x5147, 0xA28E, 0x553D, 0xAA7A, 0x44D5), (0x6F45, 0xDE8A, 0xAD35, 0x4A4B, 0x9496, 0x390D, 0x721A),
    (0xEB23, 0xC667, 0x9CEF, 0x29FF, 0x53FE, 0xA7FC, 0x5FD9), (0x47D3, 0x8FA6, 0x0F6D, 0x1EDA, 0x3DB4, 0x7B68, 0xF6D0),
    (0xB861, 0x60E3, 0xC1C6, 0x93AD, 0x377B, 0x6EF6, 0xDDEC), (0x45A0, 0x8B40, 0x06A1, 0x0D42, 0x1A84, 0x3508, 0x6A10),
    (0xAA51, 0x4483, 0x8906, 0x022D, 0x045A, 0x08B4, 0x1168), (0x76B4, 0xED68, 0xCAF1, 0x85C3, 0x1BA7, 0x374E, 0x6E9C),
    (0x3730, 0x6E60, 0xDCC0, 0xA9A1, 0x4363, 0x86C6, 0x1DAD), (0x3331, 0x6662, 0xCCC4, 0x89A9, 0x0373, 0x06E6, 0x0DCC),
    (0x1021, 0x2042, 0x4084, 0x8108, 0x1231, 0x2462, 0x48C4))


def _ansi(pw: str) -> bytes:
    return bytes(((ord(c) & 0xFF) or ((ord(c) >> 8) & 0xFF)) for c in pw[:15])


def xor_verifier(pw: str) -> int:
    b = _ansi(pw)
    if not b:
        return 0
    v = 0
    for ch in reversed(b + b""):
        v = (((v >> 14) & 1) | ((v << 1) & 0x7FFF)) ^ ch
    v = (((v >> 14) & 1) | ((v << 1) & 0x7FFF)) ^ len(b)
    return (v ^ 0xCE4B) & 0xFFFF


def xor_key(pw: str) -> int:
    b = _ansi(pw)
    if not b:
        return 0
    k = _INITIAL_CODE[len(b) - 1]
    line = 15 - len(b)
    for ch in b:
        for x in _MATRIX[line]:
            if ch & 1:
                k ^= x
            ch >>= 1
        line += 1
    return k & 0xFFFF


def _rotl8(v: int, n: int) -> int:
    return ((v << n) | (v >> (8 - n))) & 0xFF


def xor_array(pw: str, rotate: int = 2) -> bytes:
    b = _ansi(pw)
    arr = bytearray(16)
    arr[:len(b)] = b
    pad = _PAD if not b else _PAD[:16 - len(b)]
    arr[len(b):len(b) + len(pad)] = pad
    k = xor_key(pw)
    kb = (k & 0xFF, k >> 8)
    for i in range(16):
        arr[i] = _rotl8(arr[i] ^ kb[i & 1], rotate)
    return bytes(arr)


class XorCipher:
    def __init__(self, key: int, verifier: int):
        self.key, self.verifier = key, verifier
        self.array: bytes | None = None
        self.password: str | None = None

    def unlock(self, passwords) -> bool:
        for pw in passwords:
            if pw is None:
                continue
            if xor_key(pw) == self.key and xor_verifier(pw) == self.verifier:
                self.array, self.password = xor_array(pw), pw
                return True
        return False

    def decrypt_record(self, data: bytes, data_pos: int) -> bytes:
        """Excel method 1: byte i of a record whose data starts at stream position `data_pos`."""
        a = self.array
        n = len(data)
        return bytes(_rotl8(c, 3) ^ a[(data_pos + n + i) & 15] for i, c in enumerate(data))

    def describe(self) -> dict:
        return {"method": "XOR obfuscation (method 1)", "key": f"0x{self.key:04X}", "verifier": f"0x{self.verifier:04X}"}


def password_list(opts) -> list[str]:
    extra = list(getattr(opts, "passwords", None) or [])
    out = []
    for p in extra + list(DEFAULT_PASSWORDS):
        if p not in out:
            out.append(p)
    return out
