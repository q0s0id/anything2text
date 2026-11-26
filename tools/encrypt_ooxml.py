"""Encrypt an OOXML ZIP (.docx/.xlsx/.pptx bytes) the way Office does, for test samples. Dev tool only.

  encrypt_standard(zip_bytes, password, key_bits=128) -> CFB bytes   (ECMA-376 Standard, AES-ECB, SHA-1 x 50 000)
  encrypt_agile(zip_bytes, password, hash_alg="SHA512", key_bits=256, spin=100000, integrity=True) -> CFB bytes

Uses a2t.aes (pure Python or `cryptography`) and tools/cfbwrite.py. CLI: python3 tools/encrypt_ooxml.py in out pw [standard|agile]
"""
import base64
import hashlib
import hmac
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))
sys.path.insert(0, HERE)
from a2t import aes  # noqa: E402
from a2t.msocrypt import (AGILE_BLOCK_HMAC_KEY, AGILE_BLOCK_HMAC_VALUE, AGILE_BLOCK_KEY, AGILE_BLOCK_VERIFIER_HASH,  # noqa: E402
                          AGILE_BLOCK_VERIFIER_INPUT, SEGMENT, _fit)
from cfbwrite import build_cfb  # noqa: E402

CSP = "Microsoft Enhanced RSA and AES Cryptographic Provider"


def _pad16(b: bytes) -> bytes:
    return b + bytes(-len(b) % 16)


def _dataspaces() -> dict:
    def ustr(s):
        return struct.pack("<I", len(s) * 2) + s.encode("utf-16-le") + bytes(-len(s) * 2 % 4)
    version = ustr("Microsoft.Container.DataSpaces") + struct.pack("<HHHHHH", 1, 0, 1, 0, 1, 0)
    ref = ustr("EncryptedPackage")
    entry = struct.pack("<II", 1, 0) + ref + ustr("StrongEncryptionDataSpace")
    dmap = struct.pack("<II", 8, 1) + struct.pack("<I", len(entry) + 4) + entry
    info = struct.pack("<II", 8, 1) + ustr("StrongEncryptionTransform")
    prim = struct.pack("<II", 0, 1) + ustr("{FF9A3F03-56EF-4613-BDD5-5A41C1D07246}") + ustr("Microsoft.Container.EncryptionTransform") \
        + struct.pack("<HHHHHH", 1, 0, 1, 0, 1, 0) + bytes(8)
    return {"Version": version, "DataSpaceMap": dmap, "DataSpaceInfo": {"StrongEncryptionDataSpace": info},
            "TransformInfo": {"StrongEncryptionTransform": {"\x06Primary": prim}}}


def _cfb(info: bytes, package: bytes) -> bytes:
    return build_cfb({"EncryptionInfo": info, "EncryptedPackage": package, "\x06DataSpaces": _dataspaces()})


def standard_key(password: str, salt: bytes, key_bits: int) -> bytes:
    h = hashlib.sha1(salt + password.encode("utf-16-le")).digest()
    for i in range(50000):
        h = hashlib.sha1(struct.pack("<I", i) + h).digest()
    h = hashlib.sha1(h + bytes(4)).digest()
    x1 = hashlib.sha1(bytes(a ^ 0x36 for a in h + bytes(44))).digest()
    x2 = hashlib.sha1(bytes(a ^ 0x5C for a in h + bytes(44))).digest()
    return (x1 + x2)[: key_bits // 8]


def encrypt_standard(zip_bytes: bytes, password: str, key_bits: int = 128, salt: bytes | None = None, version=(4, 2)) -> bytes:
    salt = salt or os.urandom(16)
    key = standard_key(password, salt, key_bits)
    alg = {128: 0x660E, 192: 0x660F, 256: 0x6610}[key_bits]
    hdr = struct.pack("<IIIIIIII", 0x24, 0, alg, 0x8004, key_bits, 0x18, 0, 0) + (CSP + "\0").encode("utf-16-le")
    ver = os.urandom(16)
    verifier = struct.pack("<I", 16) + salt + aes.ecb_encrypt(key, ver) + struct.pack("<I", 20) + aes.ecb_encrypt(key, _pad16(hashlib.sha1(ver).digest()))
    info = struct.pack("<HHI", *version, 0x24) + struct.pack("<I", len(hdr)) + hdr + verifier
    package = struct.pack("<Q", len(zip_bytes)) + aes.ecb_encrypt(key, _pad16(zip_bytes))
    return _cfb(info, package)


def encrypt_agile(zip_bytes: bytes, password: str, hash_alg: str = "SHA512", key_bits: int = 256, spin: int = 100000,
                  integrity: bool = True, tamper: bool = False) -> bytes:
    hn = hash_alg.lower().replace("-", "")
    H = lambda b: hashlib.new(hn, b).digest()  # noqa: E731
    hs = len(H(b""))
    kn = key_bits // 8
    secret, kd_salt, pk_salt, vin = os.urandom(kn), os.urandom(16), os.urandom(16), os.urandom(16)
    h = H(pk_salt + password.encode("utf-16-le"))
    for i in range(spin):
        h = H(struct.pack("<I", i) + h)
    k1, k2, k3 = (_fit(H(h + blk), kn) for blk in (AGILE_BLOCK_VERIFIER_INPUT, AGILE_BLOCK_VERIFIER_HASH, AGILE_BLOCK_KEY))
    e_vin = aes.cbc_encrypt(k1, pk_salt, vin)
    e_vh = aes.cbc_encrypt(k2, pk_salt, _pad16(H(vin)))
    e_key = aes.cbc_encrypt(k3, pk_salt, _pad16(secret))
    body = bytearray(struct.pack("<Q", len(zip_bytes)))
    for n, pos in enumerate(range(0, len(zip_bytes), SEGMENT)):
        body += aes.cbc_encrypt(secret, _fit(H(kd_salt + struct.pack("<I", n)), 16), _pad16(zip_bytes[pos:pos + SEGMENT]))
    package = bytes(body)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    common = f'blockSize="16" keyBits="{key_bits}" hashSize="{hs}" cipherAlgorithm="AES" cipherChaining="ChainingModeCBC" hashAlgorithm="{hash_alg}"'
    di = ""
    if integrity:
        hkey = os.urandom(hs)
        hval = hmac.new(hkey, package, hn).digest()
        if tamper:
            hval = bytes([hval[0] ^ 1]) + hval[1:]
        e_hk = aes.cbc_encrypt(secret, _fit(H(kd_salt + AGILE_BLOCK_HMAC_KEY), 16), _pad16(hkey))
        e_hv = aes.cbc_encrypt(secret, _fit(H(kd_salt + AGILE_BLOCK_HMAC_VALUE), 16), _pad16(hval))
        di = f'<dataIntegrity encryptedHmacKey="{b64(e_hk)}" encryptedHmacValue="{b64(e_hv)}"/>'
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
           '<encryption xmlns="http://schemas.microsoft.com/office/2006/encryption" '
           'xmlns:p="http://schemas.microsoft.com/office/2006/keyEncryptor/password">'
           f'<keyData saltSize="16" {common} saltValue="{b64(kd_salt)}"/>{di}'
           '<keyEncryptors><keyEncryptor uri="http://schemas.microsoft.com/office/2006/keyEncryptor/password">'
           f'<p:encryptedKey spinCount="{spin}" saltSize="16" {common} saltValue="{b64(pk_salt)}" '
           f'encryptedVerifierHashInput="{b64(e_vin)}" encryptedVerifierHashValue="{b64(e_vh)}" encryptedKeyValue="{b64(e_key)}"/>'
           '</keyEncryptor></keyEncryptors></encryption>').encode("utf-8")
    info = struct.pack("<HHI", 4, 4, 0x40) + xml
    return _cfb(info, package)


if __name__ == "__main__":
    src, dst, pw = sys.argv[1:4]
    mode = sys.argv[4] if len(sys.argv) > 4 else "agile"
    data = open(src, "rb").read()
    out = encrypt_standard(data, pw) if mode == "standard" else encrypt_agile(data, pw)
    open(dst, "wb").write(out)
