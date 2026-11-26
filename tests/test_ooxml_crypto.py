"""Password-protected OOXML (.docx/.xlsx/.pptx): ECMA-376 Standard (AES-ECB) and Agile (AES-CBC, SHA-1..SHA-512).
Encrypted variants of the plain office samples are built in-test with tools/encrypt_ooxml.py (cross-checked against
msoffcrypto-tool); tests/samples/office_encrypted holds files encrypted by msoffcrypto-tool itself; real Apache POI
encrypted files are checked when the local corpus is present."""
import json
import os
import random
import sys
import urllib.request

import pytest

from conftest import ROOT, SAMPLES
from a2t import aes, msocrypt
from a2t.cli import main
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick

sys.path.insert(0, os.path.join(ROOT, "tools"))
import encrypt_ooxml as enc  # noqa: E402

OFF = os.path.join(SAMPLES, "office")
ENC = os.path.join(SAMPLES, "office_encrypted")
REAL = "/workspace/a2t-realcorpus/office-encrypted"
PLAIN = {k: open(os.path.join(OFF, f"sample.{k}"), "rb").read() for k in ("docx", "xlsx", "pptx")}
_PLAIN_REPS = {}


def plain_doc(kind):
    if kind not in _PLAIN_REPS:
        _PLAIN_REPS[kind] = convert_bytes(PLAIN[kind], f"s.{kind}", Options()).data["document"]
    return _PLAIN_REPS[kind]


def conv(b, name, *pws):
    rep = convert_bytes(b, name, Options(passwords=tuple(pws)))
    render(rep, Options())
    return rep


# ------------------------------------------------------------------ AES


@pytest.mark.parametrize("key,ct", [
    ("000102030405060708090a0b0c0d0e0f", "69c4e0d86a7b0430d8cdb78070b4c55a"),
    ("000102030405060708090a0b0c0d0e0f1011121314151617", "dda97ca4864cdfe06eaf70a0ec0d7191"),
    ("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f", "8ea2b7ca516745bfeafc49904b496089"),
])
def test_aes_fips197_vectors(key, ct):
    a = aes.AES(bytes.fromhex(key))
    pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    assert a.encrypt_block(pt).hex() == ct and a.decrypt_block(bytes.fromhex(ct)) == pt


def test_aes_cbc_sp800_38a_and_pure_matches_backend(monkeypatch):
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    pt = bytes.fromhex("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51")
    ct = bytes.fromhex("7649abac8119b246cee98e9b12e9197d5086cb9b507219ee95db113a917678b2")
    rnd = random.Random(7)
    data = bytes(rnd.getrandbits(8) for _ in range(4096))
    k256 = bytes(rnd.getrandbits(8) for _ in range(32))
    results = []
    for pure in (False, True):
        if pure:
            monkeypatch.setenv("A2T_PURE_AES", "1")
            assert aes.backend() == "pure-python"
        assert aes.cbc_encrypt(key, iv, pt) == ct and aes.cbc_decrypt(key, iv, ct) == pt
        results.append((aes.cbc_encrypt(k256, iv, data), aes.ecb_encrypt(k256, data)))
        assert aes.cbc_decrypt(k256, iv, results[-1][0]) == data and aes.ecb_decrypt(k256, results[-1][1]) == data
    assert results[0] == results[1]
    with pytest.raises(ValueError):
        aes.ecb_decrypt(key, b"x" * 15)


# ------------------------------------------------------------------ round trips


def _cases():
    yield "standard-128", lambda z, pw: enc.encrypt_standard(z, pw, 128)
    yield "standard-256", lambda z, pw: enc.encrypt_standard(z, pw, 256, version=(3, 2))
    yield "agile-sha512", lambda z, pw: enc.encrypt_agile(z, pw, "SHA512", 256, spin=2000)
    yield "agile-sha1-128", lambda z, pw: enc.encrypt_agile(z, pw, "SHA1", 128, spin=2000)
    yield "agile-sha256-192", lambda z, pw: enc.encrypt_agile(z, pw, "SHA256", 192, spin=2000, integrity=False)


@pytest.mark.parametrize("kind", ["docx", "xlsx", "pptx"])
@pytest.mark.parametrize("label,fn", list(_cases()), ids=[c[0] for c in _cases()])
def test_round_trip_equals_plain(kind, label, fn):
    blob = fn(PLAIN[kind], "Секрет 42")
    rep = conv(blob, f"e.{kind}", "wrong", "Секрет 42")
    assert rep.format_id == kind
    assert rep.data["document"] == plain_doc(kind)
    e = rep.data["encryption"]
    assert e["status"] == "decrypted" and e["password"] == "(supplied)"
    assert rep.summary["decrypted"].startswith("ECMA-376 " + ("Standard" if label.startswith("standard") else "Agile"))
    if label.startswith("agile"):
        assert e["data_integrity"] == ("absent" if "192" in label else "ok")
    assert "Секрет" not in json.dumps(rep.to_json(Options()), ensure_ascii=False) and "Секрет" not in render(rep, Options())
    assert {s["path"] for s in rep.data["container"]} >= {"EncryptionInfo", "EncryptedPackage", "\x06DataSpaces/Version"}


@pytest.mark.parametrize("label,fn", list(_cases())[::2], ids=[c[0] for c in _cases()][::2])
def test_password_required_keeps_everything_raw(label, fn):
    blob = fn(PLAIN["xlsx"], "hunter2")
    rep = conv(blob, "locked.xlsx", "nope")
    assert rep.format_id == "ooxml-encrypted"
    assert rep.summary["encrypted"] is True and rep.summary["kind"] == "xlsx"
    assert rep.data["encryption"]["status"].startswith("password required")
    pkg = next(s for s in rep.data["container"] if s["path"] == "EncryptedPackage")
    assert pkg["raw"].data and pkg["declared_plain_size"] == len(PLAIN["xlsx"])
    md = render(rep, Options())
    assert "password required" in md and "--password" in md


def test_default_passwords():
    # Office writes "VelvetSweatshop" when a file is encrypted without asking for a password
    for blob in (enc.encrypt_standard(PLAIN["docx"], "VelvetSweatshop"), enc.encrypt_agile(PLAIN["docx"], "VelvetSweatshop", spin=1000),
                 enc.encrypt_agile(PLAIN["docx"], "", spin=1000)):
        rep = conv(blob, "d.docx")
        assert rep.format_id == "docx" and rep.data["encryption"]["password"] in ("VelvetSweatshop", "(empty)")


def test_integrity_mismatch_warns():
    rep = conv(enc.encrypt_agile(PLAIN["docx"], "x", spin=1000, tamper=True), "t.docx", "x")
    assert rep.format_id == "docx" and rep.data["encryption"]["data_integrity"] == "mismatch"
    assert any("HMAC" in w for w in rep.warnings)


def test_routing_any_name_and_stub_streams():
    blob = enc.encrypt_agile(PLAIN["pptx"], "p", spin=1000)
    assert pick(blob, "x.bin").id == "ooxml-encrypted"
    for name in ("noext", "x.doc", "x.pptx", "x.cfb"):
        assert conv(blob, name, "p").format_id == "pptx"
    # Word 2007 encrypted files may carry a stub WordDocument stream: still the OOXML path
    from cfbwrite import build_cfb
    from a2t.cfb import open_cfb
    cf = open_cfb(enc.encrypt_standard(PLAIN["docx"], "p"))
    st = {e.name: cf.read(e) for e in cf.walk() if e.type == 2 and len(e.path) == 1}
    stub = build_cfb({"WordDocument": b"\xec\xa5" + bytes(1200), **st})
    for name in ("s.doc", "s.docx"):
        rep = conv(stub, name, "p")
        assert rep.format_id == "docx" and any(s["path"] == "WordDocument" for s in rep.data["container"])


def test_unsupported_and_damaged_info():
    import struct
    from cfbwrite import build_cfb
    bad = [struct.pack("<HHI", 4, 4, 0x40) + b"<encryption><broken", struct.pack("<HHI", 9, 9, 0), b"\x04\x00",
           struct.pack("<HHI", 4, 4, 0x40) + b'<encryption xmlns="http://schemas.microsoft.com/office/2006/encryption"><keyData saltSize="16" '
           b'blockSize="16" keyBits="128" hashSize="20" cipherAlgorithm="DES" hashAlgorithm="SHA1" saltValue="AAAA"/></encryption>']
    for info in bad:
        rep = conv(build_cfb({"EncryptionInfo": info, "EncryptedPackage": bytes(64)}), "u.docx", "x")
        assert rep.format_id == "ooxml-encrypted" and not rep.data["encryption"]["status"].startswith("decrypted")


def test_mutated_encrypted_files_never_crash():
    rnd = random.Random(2611)
    for blob in (enc.encrypt_standard(PLAIN["docx"], "VelvetSweatshop"), enc.encrypt_agile(PLAIN["xlsx"], "VelvetSweatshop", spin=500)):
        for _ in range(30):
            b = bytearray(blob)
            for _ in range(rnd.randint(1, 10)):
                b[rnd.randrange(len(b))] = rnd.randrange(256)
            rep = convert_bytes(bytes(b), "m.docx", Options())
            render(rep, Options())
            assert not rep.errors or all("Traceback" not in str(e) for e in rep.errors)


def test_spin_count_limit():
    xml = (b'<encryption xmlns="http://schemas.microsoft.com/office/2006/encryption" xmlns:p="http://schemas.microsoft.com/office/2006/keyEncryptor/password">'
           b'<keyData saltSize="16" blockSize="16" keyBits="128" hashSize="20" cipherAlgorithm="AES" cipherChaining="ChainingModeCBC" hashAlgorithm="SHA1" saltValue="AAAAAAAAAAAAAAAAAAAAAA=="/>'
           b'<keyEncryptors><keyEncryptor uri="x"><p:encryptedKey spinCount="999999999" saltSize="16" blockSize="16" keyBits="128" hashSize="20" '
           b'cipherAlgorithm="AES" cipherChaining="ChainingModeCBC" hashAlgorithm="SHA1" saltValue="AAAAAAAAAAAAAAAAAAAAAA==" '
           b'encryptedVerifierHashInput="AAAAAAAAAAAAAAAAAAAAAA==" encryptedVerifierHashValue="AAAA" encryptedKeyValue="AAAA"/></keyEncryptor></keyEncryptors></encryption>')
    with pytest.raises(msocrypt.CryptoError, match="spinCount"):
        msocrypt.parse_ooxml_encryption_info(b"\x04\x00\x04\x00\x40\x00\x00\x00" + xml)


# ------------------------------------------------------------------ msoffcrypto-tool encrypted fixtures


@pytest.mark.parametrize("kind", ["docx", "xlsx", "pptx"])
def test_msoffcrypto_encrypted_fixture(kind):
    rep = convert_file(os.path.join(ENC, f"msoffcrypto_agile.{kind}"), Options(passwords=("Пароль-1",)))
    assert rep.format_id == kind and rep.data["document"] == plain_doc(kind)
    assert rep.data["encryption"]["data_integrity"] == "ok" and rep.data["encryption"]["hash"] == "SHA512"


def test_cli_and_web(tmp_path, capsys):
    p = tmp_path / "e.docx"
    p.write_bytes(open(os.path.join(ENC, "msoffcrypto_agile.docx"), "rb").read())
    assert main(["convert", str(p), "-f", "md"]) == 0
    assert "password required" in capsys.readouterr().out
    assert main(["convert", str(p), "-f", "md", "--password", "Пароль-1"]) == 0
    out = capsys.readouterr().out
    assert "decrypted with (supplied) password" in out and "Пароль-1" not in out
    from a2t.web import serve_in_thread
    srv, _t = serve_in_thread(port=0, max_bytes=10_000_000)
    try:
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        req = urllib.request.Request(base + "/convert?name=e.xlsx&format=md", data=open(os.path.join(ENC, "msoffcrypto_agile.xlsx"), "rb").read(),
                                     method="POST", headers={"X-A2T-Password": urllib.request.quote("Пароль-1")})
        j = json.loads(urllib.request.urlopen(req, timeout=30).read())
        assert j["format_id"] == "xlsx" and "Пароль" not in j["output"] and "decrypted" in j["output"]
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------ real files (Apache POI test data, local only)
REAL_CASES = [
    ("protect.xlsx", None, "Standard", "xlsx", None),
    ("protected_agile.docx", None, "Agile", "docx", None),
    ("protected_passtika.xlsx", "tika", "Standard", "xlsx", "This is an Encrypted Excel spreadsheet."),
    ("protected_sha512.xlsx", "this is a test", "Agile (AES-256-CBC, SHA512)", "xlsx", None),
    ("60320-protected.xlsx", "Test001!!", "Agile", "xlsx", None),
    ("extenxls_pwd123.xlsx", "pwd123", "Standard", "xlsx", None),
    ("bug53475-password-is-pass.docx", "pass", "Agile (AES-256-CBC, SHA1)", "docx", None),
    ("bug53475-password-is-solrcell.docx", "solrcell", "Standard", "docx", None),
]


@pytest.mark.parametrize("name,pw,method,kind,needle", REAL_CASES)
def test_real_encrypted_ooxml(name, pw, method, kind, needle):
    p = os.path.join(REAL, name)
    if not os.path.exists(p):
        pytest.skip("local POI corpus not present")
    rep = convert_file(p, Options(passwords=(pw,) if pw else ()))
    md = render(rep, Options())
    assert rep.format_id == kind and method in rep.summary["decrypted"]
    if needle:
        assert needle in md
    if pw:
        assert convert_file(p, Options()).format_id == "ooxml-encrypted"
