"""Encrypted legacy Office: RC4 (binary), RC4 CryptoAPI (40/128-bit) and XOR obfuscation for .xls/.doc/.ppt.
Encrypted variants of the synthetic samples are built in-test with tools/encrypt_legacy_office.py (round trip:
decrypted output must equal the plain sample's); real POI files are checked when the local corpus is present."""
import json
import os
import random
import sys
import urllib.request

import pytest

from conftest import ROOT, SAMPLES
from a2t import msocrypt
from a2t.cfb import open_cfb
from a2t.cli import main
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

sys.path.insert(0, os.path.join(ROOT, "tools"))
from cfbwrite import build_cfb  # noqa: E402
import encrypt_legacy_office as enc  # noqa: E402
import gen_legacy_office_samples as gen  # noqa: E402

D = os.path.join(SAMPLES, "legacy_office")
REAL = "/workspace/a2t-realcorpus/office-legacy"


def streams(b):
    cf = open_cfb(b)
    return {"/".join(e.path): cf.read(e) for e in cf.walk() if e.type == 2}


def conv(b, name, *pws):
    rep = convert_bytes(b, name, Options(passwords=tuple(pws)))
    render(rep, Options())
    return rep


def strip_offsets(o):
    if isinstance(o, dict):
        return {k: strip_offsets(v) for k, v in o.items() if not k.endswith("offset")}
    if isinstance(o, list):
        return [strip_offsets(v) for v in o]
    return o


XLS = streams(open(os.path.join(D, "xlwt_features.xls"), "rb").read())


def enc_xls(method, pw):
    return build_cfb({**XLS, "Workbook": enc.encrypt_xls(XLS["Workbook"], method, pw)})


def enc_doc(method, pw):
    return build_cfb(enc.encrypt_doc(streams(gen.synthetic_doc(b"\0" * 300)), method, pw))


def enc_ppt(method, pw):
    return build_cfb(enc.encrypt_ppt(streams(gen.synthetic_ppt()), pw, method))


# ------------------------------------------------------------------ primitives
def test_rc4_and_xor_primitives():
    assert msocrypt.rc4(b"Key", b"Plaintext").hex() == "bbf316e8d940af0ad3"
    assert msocrypt.rc4(b"Wiki", b"pedia").hex() == "1021bf0420"
    # [MS-OFFCRYPTO] 2.3.7.4 example: password "Example" -> key 0x64CE, verifier 0xED7E (method 2 = key<<16 | verifier)
    assert (msocrypt.xor_key("Example"), msocrypt.xor_verifier("Example")) == (0x64CE, 0xED7E)
    assert msocrypt.xor_key("") == 0 and msocrypt.xor_verifier("") == 0
    assert len(msocrypt.xor_array("abc")) == 16
    assert msocrypt.password_list(Options(passwords=("x", ""))) == ["x", "", "VelvetSweatshop"]


# ------------------------------------------------------------------ .xls
@pytest.mark.parametrize("method,pw", [("rc4", "pw-Zq9"), ("cryptoapi", "VelvetSweatshop"), ("cryptoapi40", "pw-Zq9"), ("xor", "abc")])
def test_xls_decrypts_to_the_plain_workbook(method, pw):
    plain = conv(build_cfb(XLS), "p.xls")
    rep = conv(enc_xls(method, pw), "e.xls", "pw-Zq9", "abc")
    wb = rep.data["workbook"]
    assert wb["encryption"]["status"] == "decrypted" and "encrypted" not in rep.summary
    assert rep.summary["decrypted"] == {"rc4": "RC4", "xor": "XOR obfuscation (method 1)"}.get(method, "RC4 CryptoAPI")
    assert strip_offsets(wb["sheets"]) == strip_offsets(plain.data["workbook"]["sheets"])
    assert wb["defined_names"] == plain.data["workbook"]["defined_names"]
    assert rep.summary["cells"] == plain.summary["cells"]
    if pw == "VelvetSweatshop":
        assert "VelvetSweatshop" in wb["encryption"]["password"]
    else:
        assert wb["encryption"]["password"] == "(supplied)"
        assert pw not in json.dumps(rep.to_json(Options()), default=str)  # the password itself never appears


@pytest.mark.parametrize("method", ["rc4", "cryptoapi", "xor"])
def test_xls_wrong_password_reports_and_keeps_raw(method):
    rep = conv(enc_xls(method, "secret"), "e.xls", "nope")
    wb = rep.data["workbook"]
    assert rep.summary["encrypted"] and wb["encryption"]["status"].startswith("password required")
    assert not wb.get("sheets") and not any("SST" in w or "budget" in w for w in rep.warnings)
    assert any(s["path"] == "Workbook" and s.get("raw") is not None for s in rep.data["streams"])


# ------------------------------------------------------------------ .doc
@pytest.mark.parametrize("method", ["rc4", "cryptoapi", "cryptoapi40"])
def test_doc_decrypts_to_the_plain_document(method):
    plain = conv(gen.synthetic_doc(b"\0" * 300), "p.doc")
    rep = conv(enc_doc(method, "secret"), "e.doc", "secret")
    m = rep.data["document"] if "document" in rep.data else rep.data
    assert rep.summary.get("decrypted") and not rep.summary.get("encrypted")
    assert dict(rep.markdown_sections)["Document"] == dict(plain.markdown_sections)["Document"]
    assert "Привет, мир!" in dict(rep.markdown_sections)["Document"]
    assert rep.summary["paragraphs"] == plain.summary["paragraphs"]
    assert json.dumps(m, default=str).count('"status": "decrypted"') == 1


def test_doc_wrong_password():
    rep = conv(enc_doc("rc4", "secret"), "e.doc")
    assert rep.summary["encrypted"] is True and "Document" not in dict(rep.markdown_sections)
    assert any("password required" in w for w in rep.warnings)


# ------------------------------------------------------------------ .ppt
@pytest.mark.parametrize("method", ["cryptoapi", "cryptoapi40"])
def test_ppt_decrypts_to_the_plain_presentation(method):
    plain = conv(gen.synthetic_ppt(), "p.ppt")
    rep = conv(enc_ppt(method, "secret"), "e.ppt", "secret")
    pr = rep.data["presentation"]
    assert pr["encryption"]["status"] == "decrypted" and not pr.get("encrypted")
    assert strip_offsets(pr["slides"]) == strip_offsets(plain.data["presentation"]["slides"])
    assert rep.summary["slides"] == 2 and rep.summary["hyperlinks"] == 1


def test_ppt_default_write_protection_password_and_wrong_password():
    rep = conv(enc_ppt("cryptoapi", "/01Hannes Ruescher/01"), "e.ppt")
    assert "Hannes" in rep.data["presentation"]["encryption"]["password"] and rep.summary["slides"] == 2
    rep = conv(enc_ppt("cryptoapi", "secret"), "e.ppt")
    assert rep.data["presentation"]["encrypted"] is True and "slides" not in rep.summary


# ------------------------------------------------------------------ CLI / web / robustness
def test_cli_password_option(tmp_path, capsys):
    p = tmp_path / "e.xls"
    p.write_bytes(enc_xls("rc4", "s3cr3t"))
    assert main(["convert", str(p), "-f", "md"]) == 0
    assert "password required" in capsys.readouterr().out
    assert main(["convert", str(p), "-f", "md", "--password", "wrong", "--password", "s3cr3t"]) == 0
    out = capsys.readouterr().out
    assert "decrypted with (supplied) password" in out and "s3cr3t" not in out


def test_web_password_header():
    from a2t.web import serve_in_thread
    srv, _t = serve_in_thread(port=0, max_bytes=10_000_000)
    try:
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        page = urllib.request.urlopen(base + "/", timeout=10).read().decode()
        assert 'type="password"' in page
        req = urllib.request.Request(base + "/convert?name=e.doc&format=md", data=enc_doc("rc4", "пароль"), method="POST",
                                     headers={"X-A2T-Password": urllib.request.quote("пароль")})
        j = json.loads(urllib.request.urlopen(req, timeout=30).read())
        assert "Legacy Word sample" in j["output"] and "пароль" not in j["output"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_mutated_encrypted_files_never_crash():
    rnd = random.Random(1126)
    for name, blob in (("e.xls", enc_xls("cryptoapi", "VelvetSweatshop")), ("e.doc", enc_doc("rc4", "VelvetSweatshop")),
                       ("e.ppt", enc_ppt("cryptoapi", "VelvetSweatshop"))):
        for _ in range(40):
            b = bytearray(blob)
            for _ in range(rnd.randint(1, 12)):
                b[rnd.randrange(512, len(b))] = rnd.randrange(256)
            rep = convert_bytes(bytes(b), name, Options())
            assert rep.format_id
            render(rep, Options())


# ------------------------------------------------------------------ real files (Apache POI test data, local only)
REAL_CASES = [
    ("spreadsheet/password.xls", "password", "RC4", "A ZIP bomb"),
    ("spreadsheet/xor-encryption-abc.xls", "abc", "XOR obfuscation (method 1)", None),
    ("spreadsheet/35897-type4.xls", "freedom", "RC4 CryptoAPI", "hello there!"),
    ("spreadsheet/50833.xls", None, "RC4", None),
    ("spreadsheet/60284.xls", None, "XOR obfuscation (method 1)", "PI PAD Attenuator"),
    ("document/password_tika_binaryrc4.doc", "tika", "RC4", "This is an encrypted Word 2007 File."),
    ("document/password_password_cryptoapi.doc", "password", "RC4 CryptoAPI", "This is a test"),
    ("slideshow/Password_Protected-hello.ppt", "hello", "RC4 CryptoAPI", "The password is"),
    ("slideshow/Password_Protected-56-hello.ppt", "hello", "RC4 CryptoAPI", "It does have notes"),
    ("slideshow/cryptoapi-proc2356.ppt", "crypto", "RC4 CryptoAPI", "Dominic Salemno"),
    ("slideshow/ppt_with_png_encrypted.ppt", "password", "RC4 CryptoAPI", None),
]


@pytest.mark.parametrize("rel,pw,method,needle", REAL_CASES)
def test_real_encrypted_files(rel, pw, method, needle):
    p = os.path.join(REAL, rel)
    if not os.path.exists(p):
        pytest.skip("local POI corpus not present")
    rep = convert_file(p, Options(passwords=(pw,) if pw else ()))
    md = render(rep, Options())
    assert rep.summary.get("decrypted") == method and not rep.summary.get("encrypted")
    if needle:
        assert needle in md
    if rel.endswith("png_encrypted.ppt") or "proc2356" in rel:
        assert rep.children and all(c.format_id in ("png", "jpeg") for c in rep.children)
