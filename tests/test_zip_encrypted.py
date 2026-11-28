"""Password-protected ZIP entries (a2t.zipcrypt + a2t.zipread): ZipCrypto and WinZip AES. Samples from
tools/gen_zip_encrypted_samples.py (7-Zip 25.01); expected.json = what `7z x` extracted. Streamed (data descriptor)
ZipCrypto and AE-1 archives are built here with a2t's own symmetric primitives."""
import hashlib
import hmac
import json
import os
import struct
import zlib

import pytest

from conftest import SAMPLES
from a2t import zipcrypt
from a2t.core import Options, jsonable
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "zip_encrypted")
PW = "q0s-Secret"
EXPECTED = json.load(open(os.path.join(D, "expected.json")))


def listing(rep):
    return sorted([e["name"], rep.children[e["child"]].source["size"], rep.children[e["child"]].source["sha256"]]
                  for e in rep.data["entries"] if e.get("child") is not None)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_samples_decrypt_like_7z(name):
    rep = convert_file(os.path.join(D, name), Options(passwords=("wrong", PW)))
    assert rep.format_id == "zip" and not rep.warnings, rep.warnings
    assert listing(rep) == EXPECTED[name]
    assert rep.summary["password"] == "ok"
    enc = rep.summary["encryption"]
    assert enc == (["ZipCrypto"] if name.startswith("zipcrypto") else
                   ["WinZip AES-128 (AE-2)"] if "aes128" in name else ["WinZip AES-256 (AE-2)"])
    js = json.dumps(jsonable(rep.to_json(Options()), Options()), default=str)
    assert PW not in js and PW not in render(rep, Options())


@pytest.mark.parametrize("name", ["zipcrypto_deflate.zip", "aes256_deflate.zip"])
def test_no_or_wrong_password_keeps_raw(name):
    rep = convert_file(os.path.join(D, name), Options())
    assert rep.summary["password"] == "not given"
    raw = [e for e in rep.data["entries"] if "raw" in e]
    assert raw and all(e["raw"].note == "encrypted, not decrypted" for e in raw)
    assert any("--password" in w for w in rep.warnings)
    rep = convert_file(os.path.join(D, name), Options(passwords=("nope",)))
    assert rep.summary["password"] == "wrong"


def _zipcrypto_encrypt(pw: bytes, plain: bytes, check: int) -> bytes:
    k = zipcrypt.ZipCryptoKeys(pw)
    out = bytearray()
    for p in bytes(range(11)) + bytes((check,)) + plain:
        t = (k.k2 | 2) & 0xFFFF
        out.append(p ^ (((t * (t ^ 1)) >> 8) & 0xFF))
        k._update(p)
    return bytes(out)


def _zip(name: bytes, method: int, flags: int, crc: int, comp: bytes, usize: int, dtime: int, extra=b"",
         descriptor=False) -> bytes:
    lcrc, lcs, lus = (0, 0, 0) if descriptor else (crc, len(comp), usize)
    local = struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, flags, method, dtime, 0x5B7C, lcrc, lcs, lus,
                        len(name), len(extra)) + name + extra + comp
    if descriptor:
        local += struct.pack("<4sIII", b"PK\x07\x08", crc, len(comp), usize)
    cd = struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, flags, method, dtime, 0x5B7C, crc, len(comp), usize,
                     len(name), len(extra), 0, 0, 0, 0, 0) + name + extra
    eocd = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 1, 1, len(cd), len(local), 0)
    return local + cd + eocd


def test_streamed_zipcrypto_uses_time_check_byte():
    plain = b"streamed zipcrypto entry\n" * 20
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    c = comp.compress(plain) + comp.flush()
    dtime = 0xA4C2
    enc = _zipcrypto_encrypt(PW.encode(), c, (dtime >> 8) & 0xFF)
    data = _zip(b"s.txt", 8, 1 | 8, zlib.crc32(plain), enc, len(plain), dtime, descriptor=True)
    rep = convert_bytes(data, "s.zip", Options(passwords=(PW,)))
    assert rep.summary["password"] == "ok" and not rep.warnings, rep.warnings
    assert rep.children[0].source["sha256"] == hashlib.sha256(plain).hexdigest()


def test_ae1_checks_crc_and_auth():
    plain = b"AE-1 keeps the CRC\n" * 10
    salt = bytes(range(16))
    dk = hashlib.pbkdf2_hmac("sha1", PW.encode(), salt, 1000, 66)
    body = zipcrypt._ctr(dk[:32], plain)
    mac = hmac.new(dk[32:64], body, hashlib.sha1).digest()[:10]
    extra = struct.pack("<HHH2sBH", 0x9901, 7, 1, b"AE", 3, 0)
    raw = salt + dk[-2:] + body + mac
    good = _zip(b"a.txt", 99, 1, zlib.crc32(plain), raw, len(plain), 0x1234, extra)
    rep = convert_bytes(good, "a.zip", Options(passwords=(PW,)))
    assert rep.summary["encryption"] == ["WinZip AES-256 (AE-1)"] and not rep.warnings
    assert rep.data["entries"][0]["aes_auth_ok"] is True
    bad = bytearray(good)
    bad[30 + 5 + 11 + 18 + 3] ^= 1  # one ciphertext byte
    rep = convert_bytes(bytes(bad), "a.zip", Options(passwords=(PW,)))
    assert rep.data["entries"][0]["aes_auth_ok"] is False
    assert any("authentication code mismatch" in w for w in rep.warnings) and any("CRC-32 mismatch" in w for w in rep.warnings)


def test_pure_python_aes_path(monkeypatch):
    from a2t import aes
    monkeypatch.setattr(aes, "_fast", lambda: None)
    rep = convert_file(os.path.join(D, "aes128_bzip2.zip"), Options(passwords=(PW,)))
    assert listing(rep) == EXPECTED["aes128_bzip2.zip"]


def test_office_zip_readers_unchanged():
    # readers that call ZipArchive.read(e) without passwords keep the old behaviour for encrypted entries
    from a2t.zipread import ZipArchive
    z = ZipArchive(open(os.path.join(D, "zipcrypto_store.zip"), "rb").read())
    e = z.get("readme.txt")
    assert z.read(e) is None and e.warnings == ["encrypted entry; raw bytes kept"]
