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


# ================================================================== ECMA-376 (Office 2007+) document encryption
# [MS-OFFCRYPTO] 2.3.4: a password-protected .docx/.xlsx/.pptx is a compound file holding EncryptionInfo +
# EncryptedPackage (8-byte plaintext size + the encrypted ZIP) + \x06DataSpaces bookkeeping.
#   * Standard encryption (EncryptionInfo 2|3|4 . 2, fCryptoAPI|fAES): AES-128/192/256 ECB, SHA-1 key derivation
#     with 50 000 iterations + CryptDeriveKey, verifier check (2.3.4.7-9).
#   * Agile encryption (EncryptionInfo 4.4, XML descriptor): AES-CBC per 4096-byte segment, any hash (SHA-1 ...
#     SHA-512), spinCount iterations, password key encryptor, HMAC data integrity (2.3.4.10-15).

AGILE_BLOCK_VERIFIER_INPUT = bytes.fromhex("fea7d2763b4b9e79")
AGILE_BLOCK_VERIFIER_HASH = bytes.fromhex("d7aa0f6d3061344e")
AGILE_BLOCK_KEY = bytes.fromhex("146e0be7abacd0d6")
AGILE_BLOCK_HMAC_KEY = bytes.fromhex("5fb2ad010cb9e1f6")
AGILE_BLOCK_HMAC_VALUE = bytes.fromhex("a0677f02b22c8433")
SEGMENT = 4096
MAX_SPIN = 10_000_000  # Office writes 100 000; anything far above is hostile (one SHA per spin per password)

_HASHES = {"SHA1": "sha1", "SHA-1": "sha1", "SHA256": "sha256", "SHA-256": "sha256", "SHA384": "sha384", "SHA-384": "sha384",
           "SHA512": "sha512", "SHA-512": "sha512", "MD5": "md5", "MD4": "md4", "RIPEMD-160": "ripemd160", "RIPEMD160": "ripemd160"}


def _hash_fn(name: str):
    n = _HASHES.get((name or "").upper())
    if not n:
        raise CryptoError(f"unsupported hash algorithm {name!r}")
    try:
        hashlib.new(n)
    except ValueError as ex:
        raise CryptoError(f"hash algorithm {name!r} not available in this Python") from ex
    return lambda b: hashlib.new(n, b).digest()


def _fit(b: bytes, n: int, pad: int = 0x36) -> bytes:
    """Truncate or pad (with 0x36, per 2.3.4.11) to n bytes."""
    return b[:n] if len(b) >= n else b + bytes([pad]) * (n - len(b))


class StandardCipher:
    """ECMA-376 Standard encryption (AES-ECB, SHA-1)."""

    kind = "standard"

    def __init__(self, header: dict, salt: bytes, verifier: bytes, verifier_hash: bytes, verifier_hash_size: int):
        self.header, self.salt, self.verifier, self.verifier_hash, self.vh_size = header, salt, verifier, verifier_hash, verifier_hash_size
        self.key_bits = header["key_bits"]
        self.key: bytes | None = None
        self.password: str | None = None

    def derive(self, password: str) -> bytes:
        h = hashlib.sha1(self.salt + password[:255].encode("utf-16-le")).digest()
        for i in range(50000):
            h = hashlib.sha1(struct.pack("<I", i) + h).digest()
        h = hashlib.sha1(h + b"\0\0\0\0").digest()
        x1 = hashlib.sha1(_xor(bytes([0x36]) * 64, h + bytes(64 - len(h)))).digest()
        x2 = hashlib.sha1(_xor(bytes([0x5C]) * 64, h + bytes(64 - len(h)))).digest()
        return (x1 + x2)[: self.key_bits // 8]

    def check(self, password: str) -> bool:
        from . import aes
        key = self.derive(password)
        ver = aes.ecb_decrypt(key, self.verifier)
        vh = aes.ecb_decrypt(key, self.verifier_hash[: len(self.verifier_hash) // 16 * 16])
        if hashlib.sha1(ver).digest() == vh[: min(20, self.vh_size or 20)]:
            self.key, self.password = key, password
            return True
        return False

    def unlock(self, passwords) -> bool:
        return any(pw is not None and self.check(pw) for pw in passwords)

    def decrypt_package(self, data: bytes) -> tuple[bytes, list[str]]:
        from . import aes
        warns = []
        if len(data) < 8:
            raise CryptoError("EncryptedPackage truncated")
        size = struct.unpack_from("<Q", data, 0)[0]
        body = data[8:]
        if len(body) % 16:
            warns.append(f"EncryptedPackage body is {len(body)} bytes, not a multiple of the AES block; {len(body) % 16} trailing bytes ignored")
            body = body[: len(body) // 16 * 16]
        out = aes.ecb_decrypt(self.key, body)
        if size > len(out):
            warns.append(f"EncryptedPackage declares {size} bytes but only {len(out)} are present")
        return out[:size], warns

    def describe(self) -> dict:
        d = {"method": f"ECMA-376 Standard ({self.header['algorithm']}-ECB, SHA-1)", "key_bits": self.key_bits, "salt": self.salt.hex()}
        d.update({k: v for k, v in self.header.items() if k not in ("key_bits",) and v not in (None, "")})
        return d


class AgileCipher:
    """ECMA-376 Agile encryption (XML descriptor; password key encryptor)."""

    kind = "agile"

    def __init__(self, xml_info: dict):
        self.info = xml_info
        kd = xml_info["keyData"]
        self.kd = kd
        self.pk = xml_info.get("password")
        self.secret: bytes | None = None
        self.password: str | None = None
        if self.pk is None:
            raise CryptoError("no password key encryptor (certificate-only encryption)")
        for d in (kd, self.pk):
            if (d.get("cipherAlgorithm") or "AES").upper() != "AES":
                raise CryptoError(f"unsupported cipher {d.get('cipherAlgorithm')}")
            if (d.get("cipherChaining") or "ChainingModeCBC") != "ChainingModeCBC":
                raise CryptoError(f"unsupported chaining {d.get('cipherChaining')}")
            if d["keyBits"] not in (128, 192, 256) or d["blockSize"] != 16:
                raise CryptoError(f"unsupported AES key/block size {d['keyBits']}/{d['blockSize']}")
        if self.pk["spinCount"] > MAX_SPIN:
            raise CryptoError(f"spinCount {self.pk['spinCount']} exceeds the {MAX_SPIN} safety limit")
        self.kh = _hash_fn(kd["hashAlgorithm"])
        self.ph = _hash_fn(self.pk["hashAlgorithm"])

    def _keys(self, password: str) -> tuple[bytes, bytes, bytes]:
        pk, H = self.pk, self.ph
        h = H(pk["saltValue"] + password.encode("utf-16-le"))
        pack = struct.Struct("<I").pack
        for i in range(pk["spinCount"]):
            h = H(pack(i) + h)
        n = pk["keyBits"] // 8
        return tuple(_fit(H(h + blk), n) for blk in (AGILE_BLOCK_VERIFIER_INPUT, AGILE_BLOCK_VERIFIER_HASH, AGILE_BLOCK_KEY))

    def check(self, password: str) -> bool:
        from . import aes
        pk = self.pk
        k1, k2, k3 = self._keys(password)
        iv = _fit(pk["saltValue"], 16)
        try:
            vin = aes.cbc_decrypt(k1, iv, pk["encryptedVerifierHashInput"])[: pk["saltSize"]]
            vh = aes.cbc_decrypt(k2, iv, pk["encryptedVerifierHashValue"])[: pk["hashSize"]]
        except ValueError:
            return False
        if self.ph(vin)[: pk["hashSize"]] != vh:
            return False
        self.secret = aes.cbc_decrypt(k3, iv, pk["encryptedKeyValue"])[: self.kd["keyBits"] // 8]
        self.password = password
        return True

    def unlock(self, passwords) -> bool:
        return any(pw is not None and self.check(pw) for pw in passwords)

    def decrypt_package(self, data: bytes) -> tuple[bytes, list[str]]:
        from . import aes
        warns = []
        if len(data) < 8:
            raise CryptoError("EncryptedPackage truncated")
        size = struct.unpack_from("<Q", data, 0)[0]
        salt = self.kd["saltValue"]
        out = bytearray()
        body = data[8:]
        for n, pos in enumerate(range(0, len(body), SEGMENT)):
            seg = body[pos:pos + SEGMENT]
            if len(seg) % 16:
                warns.append(f"last EncryptedPackage segment is {len(seg)} bytes (not a multiple of 16); {len(seg) % 16} bytes ignored")
                seg = seg[: len(seg) // 16 * 16]
            if not seg:
                break
            out += aes.cbc_decrypt(self.secret, _fit(self.kh(salt + struct.pack("<I", n)), 16), seg)
            if len(out) >= size:
                break
        if size > len(out):
            warns.append(f"EncryptedPackage declares {size} bytes but only {len(out)} are present")
        integrity = self.verify_integrity(data)
        if integrity == "mismatch":
            warns.append("data integrity HMAC does not match (package modified or damaged)")
        self.integrity = integrity
        return bytes(out[:size]), warns

    def verify_integrity(self, data: bytes) -> str:
        import hmac
        from . import aes
        di = self.info.get("dataIntegrity")
        if not di:
            return "absent"
        try:
            hs = self.kd["hashSize"]
            salt = self.kd["saltValue"]
            key = aes.cbc_decrypt(self.secret, _fit(self.kh(salt + AGILE_BLOCK_HMAC_KEY), 16), di["encryptedHmacKey"])[:hs]
            val = aes.cbc_decrypt(self.secret, _fit(self.kh(salt + AGILE_BLOCK_HMAC_VALUE), 16), di["encryptedHmacValue"])[:hs]
            name = _HASHES[self.kd["hashAlgorithm"].upper()]
            return "ok" if hmac.compare_digest(hmac.new(key, data, name).digest(), val) else "mismatch"
        except (ValueError, KeyError):
            return "unverifiable"

    def describe(self) -> dict:
        kd, pk = self.kd, self.pk
        d = {"method": f"ECMA-376 Agile (AES-{kd['keyBits']}-CBC, {kd['hashAlgorithm']})", "key_bits": kd["keyBits"],
             "hash": kd["hashAlgorithm"], "spin_count": pk["spinCount"], "key_data_salt": kd["saltValue"].hex(),
             "password_salt": pk["saltValue"].hex(), "key_encryptors": self.info.get("key_encryptors", [])}
        if getattr(self, "integrity", None):
            d["data_integrity"] = self.integrity
        return d


def _agile_xml(xml: bytes) -> dict:
    import base64
    import binascii
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as ex:
        raise CryptoError(f"agile EncryptionInfo XML malformed: {ex}") from ex

    def attrs(el) -> dict:
        d = {}
        for k, v in el.attrib.items():
            k = k.split("}")[-1]
            if k in ("saltSize", "blockSize", "keyBits", "hashSize", "spinCount"):
                try:
                    d[k] = int(v)
                except ValueError as ex:
                    raise CryptoError(f"bad {k} {v!r}") from ex
            elif k in ("saltValue", "encryptedVerifierHashInput", "encryptedVerifierHashValue", "encryptedKeyValue",
                       "encryptedHmacKey", "encryptedHmacValue"):
                try:
                    d[k] = base64.b64decode(v)
                except (binascii.Error, ValueError) as ex:
                    raise CryptoError(f"bad base64 in {k}") from ex
            else:
                d[k] = v
        return d

    info: dict = {"key_encryptors": []}
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag == "keyData":
            info["keyData"] = attrs(el)
        elif tag == "dataIntegrity":
            info["dataIntegrity"] = attrs(el)
        elif tag == "keyEncryptor":
            info["key_encryptors"].append(el.get("uri"))
        elif tag == "encryptedKey" and "password" in el.tag:
            info["password"] = attrs(el)
    if "keyData" not in info:
        raise CryptoError("agile EncryptionInfo has no keyData")
    for need in ("saltValue", "keyBits", "blockSize", "hashAlgorithm", "hashSize"):
        if need not in info["keyData"]:
            raise CryptoError(f"agile keyData lacks {need}")
    pk = info.get("password")
    if pk is not None:
        for need in ("saltValue", "keyBits", "blockSize", "hashAlgorithm", "hashSize", "spinCount", "encryptedVerifierHashInput",
                     "encryptedVerifierHashValue", "encryptedKeyValue"):
            if need not in pk:
                raise CryptoError(f"agile password key encryptor lacks {need}")
        pk.setdefault("saltSize", len(pk["saltValue"]))
    return info


def parse_ooxml_encryption_info(d: bytes):
    """EncryptionInfo stream of an encrypted OOXML package → StandardCipher | AgileCipher (raises CryptoError)."""
    if len(d) < 8:
        raise CryptoError("EncryptionInfo truncated")
    major, minor, flags = struct.unpack_from("<HHI", d, 0)
    if (major, minor) == (4, 4):
        if flags != 0x40:
            pass  # reserved; Office writes 0x40
        return AgileCipher(_agile_xml(d[8:]))
    if major in (2, 3, 4) and minor == 2:
        if len(d) < 12:
            raise CryptoError("EncryptionHeader size missing")
        hsize = struct.unpack_from("<I", d, 8)[0]
        h = d[12:12 + hsize]
        if len(h) < 32 or hsize > len(d):
            raise CryptoError("EncryptionHeader truncated")
        hflags, _extra, alg, alg_hash, key_bits, prov = struct.unpack_from("<IIIIII", h, 0)
        csp = h[32:].decode("utf-16-le", "replace").split("\0")[0]
        if alg == 0 and hflags & 0x20:
            alg = 0x660E
        hdr = {"version": f"{major}.{minor}", "algorithm": ALG_IDS.get(alg, f"0x{alg:04X}"), "hash": HASH_IDS.get(alg_hash or 0x8004, f"0x{alg_hash:04X}"),
               "key_bits": key_bits or 128, "provider_type": prov, "csp_name": csp, "flags": f"0x{flags:08X}", "header_flags": f"0x{hflags:08X}"}
        if alg not in (0x660E, 0x660F, 0x6610):
            raise CryptoError(f"unsupported Standard encryption algorithm {hdr['algorithm']}" + (" (RC4 CryptoAPI OOXML)" if alg == 0x6801 else ""))
        if hdr["key_bits"] not in (128, 192, 256):
            raise CryptoError(f"bad AES key size {key_bits}")
        p = 12 + hsize
        if len(d) < p + 4 + 16 + 16 + 4 + 32:
            raise CryptoError("EncryptionVerifier truncated")
        ssize = struct.unpack_from("<I", d, p)[0]
        if ssize != 16:
            raise CryptoError("EncryptionVerifier salt size is not 16")
        salt, ver = d[p + 4:p + 20], d[p + 20:p + 36]
        vhs = struct.unpack_from("<I", d, p + 36)[0]
        vh = d[p + 40:p + 72]
        return StandardCipher(hdr, salt, ver, vh, vhs)
    raise CryptoError(f"unsupported EncryptionInfo version {major}.{minor}")


def password_label(pw: str) -> str:
    return "(empty)" if pw == "" else pw if pw in DEFAULT_PASSWORDS else "(supplied)"
