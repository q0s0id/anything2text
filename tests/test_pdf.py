import os
import shutil
import subprocess
import sys
import zlib

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import pdf as P
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "pdf")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def test_basic_structure_text_and_metadata():
    rep = conv("basic.pdf")
    assert rep.format_id == "pdf" and not rep.errors and not rep.unparsed and not rep.warnings
    s = rep.summary
    assert (s["version"], s["pages"], s["xref"], s["title"], s["author"]) == ("1.4", 2, "table", "Basic sample", "Q0S0ID")
    assert rep.data["info"]["Subject"] == "Тест"
    assert rep.data["xmp"]["fields"]["title"] == "Basic & Sample" and rep.data["xmp"]["fields"]["creator"] == "Q0S0ID"
    p1, p2 = rep.data["pages"]
    assert p1["paper"] == "A4" and p1["rotate"] == 0 and p2["size_pt"] == [612.0, 792.0] and p2["rotate"] == 90
    lines = p1["text"].split("\n")
    # drawn out of order -> reading order; kerning gap -> space; WinAnsi + Differences, MacRoman, Standard quoteright
    assert lines[:2] == ["Hello PDF World", "Second line comes later"]
    assert "Kerned wordshere" in lines and "Café € 5 Жé" in lines and "Mac été" in lines and "It’s Courier" in lines
    assert "Next via quote" in lines and "Dquote line" in lines and lines[-1] == "Inside a form XObject"
    assert p2["text"] == "Rotated page two"
    assert any(i.get("inline") and i["W"] == 2 for i in p1["images_drawn"])


def test_basic_outline_annots_forms_embedded_images_fonts():
    rep = conv("basic.pdf")
    o = rep.data["outlines"]
    assert o[0]["title"] == "Chapter 1 — Intro" and o[0]["page"] == 1 and o[0]["children"][0] == {"title": "Section 1.1", "level": 1, "page": 2}
    assert o[1]["uri"] == "https://q0id.com/"
    an = rep.data["pages"][0]["annotations"]
    assert any(a.get("uri") == "https://github.com/q0s0id/q0idmation" for a in an)
    assert any(a["subtype"] == "Text" and a["contents"] == "A sticky note" for a in an)
    f = {x["name"]: x for x in rep.data["acroform"]["fields"]}
    assert f["customer.name"]["value"] == "Артем" and f["customer.name"]["tooltip"] == "Your name"
    assert f["customer.email"]["type"] == "text" and f["agree"]["value"] == "/Yes" and f["os"]["options"] == ["Windows", "Linux"]
    emb = rep.data["embedded_files"][0]
    assert emb["filename"] == "notes.txt" and emb["size"] == 36
    kids = rep.children
    assert kids[emb["child"]].format_id != "pdf"
    img = rep.data["images"][0]
    assert (img["width"], img["height"], img["filters"]) == (16, 16, ["DCTDecode"]) and kids[img["child"]].format_id == "jpeg"
    fonts = {x["base_font"]: x for x in rep.data["fonts"]}
    assert fonts["Helvetica"]["encoding"] == "WinAnsiEncoding + 2 Differences" and fonts["Times-Roman"]["encoding"] == "MacRomanEncoding"
    md = render(rep, Options())
    assert "Hello PDF World" in md and "customer.name" in md


def test_modern_xref_stream_objstm_cid_filters_incremental():
    rep = conv("modern.pdf")
    assert not rep.errors and not rep.unparsed
    s = rep.summary
    assert s["xref"] == "stream+stream" and s["incremental_updates"] == 1 and s["title"] == "Modern sample v2"
    assert rep.data["xref"]["compressed"] == 8  # object 13 (Info) moved out of the object stream by the update
    texts = [p["text"] for p in rep.data["pages"]]
    assert texts == ["Привет мир\nASCII85 plus Flate", "Updated LZW page", "RunLength and hex page"]
    assert rep.data["pages"][2]["rotate"] == 180
    sup = rep.data["superseded_objects"]
    assert [x["num"] for x in sup] == [11]
    f = next(x for x in rep.data["fonts"] if x["subtype"] == "Type0")
    assert f["to_unicode"] and f["encoding"] == "Identity-H" and f["descendant"] == "CIDFontType2"


@pytest.mark.parametrize("name,method", [("rc4.pdf", "RC4"), ("aes.pdf", "AES-128")])
def test_encrypted_empty_user_password(name, method):
    rep = conv(name)
    e = rep.data["encryption"]
    assert e["method"] == method and e["decrypted"] and e["empty_user_password"]
    assert rep.data["pages"][0]["text"] == f"Secret {method[:3]} text"
    assert rep.summary["title"] == f"Encrypted {method[:3]}"


def test_encrypted_with_password_reported_not_decrypted():
    data = open(os.path.join(D, "rc4.pdf"), "rb").read()
    i = data.find(b"/U <") + 4
    bad = data[:i] + b"00" + data[i + 2:]
    rep = convert_bytes(bad, "x.pdf")
    assert rep.data["encryption"]["decrypted"] is False and "not empty" in rep.data["encryption"]["why_not"]
    assert any("encrypted" in w for w in rep.warnings)
    raw = [o for o in rep.data["objects"] if o["type"] == "stream"]
    assert raw and all("raw" in o for o in raw)


def test_broken_xref_recovered_by_scan():
    rep = conv("broken.pdf")
    assert rep.summary["xref"] == "scanned" and rep.data["pages"][0]["text"] == "Recovered by scanning"
    assert any("scanning" in w for w in rep.warnings)
    assert rep.unparsed and b"xreX" in rep.unparsed[0].data


def test_filters_units():
    assert P.ascii85(b"87cURD]i,\"Ebo80~>") == b"Hello World!"
    assert P.ascii_hex(b"48 65 6C6C 6F>") == b"Hello"
    assert P.run_length(b"\x02abc\xfdz\x80") == b"abczzzz"
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import gen_pdf_samples as G
    data = b"TOBEORNOTTOBEORTOBEORNOT" * 50 + bytes(range(256)) * 3
    assert P.lzw(G.lzw_encode(data)) == data
    rows = bytes([2, 1, 2, 3, 2, 1, 1, 1])  # PNG Up on 3 columns
    assert P._predict(rows, {"Predictor": 12, "Columns": 3}) == bytes([1, 2, 3, 2, 3, 4])


def test_aes_against_reference_and_cmap():
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    for key in (bytes(range(16)), bytes(range(32))):
        iv = bytes(16)
        e = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        ct = e.update(b"0123456789abcdef" * 3 + b"\x10" * 16) + e.finalize()
        assert P.aes_cbc_decrypt(key, iv + ct) == b"0123456789abcdef" * 3
    cm = P.parse_cmap(b"1 begincodespacerange <00> <FF> endcodespacerange 1 beginbfrange <41> <43> <0061> endbfrange")
    assert cm["map"][b"B"] == "b"


def test_hostile_budgets():
    # page tree cycle, self-referencing outlines, huge declared counts and bad lengths must not hang
    body = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R/Outlines 4 0 R>>endobj\n"
            b"2 0 obj<</Type/Pages/Kids[2 0 R 3 0 R]/Count 99999999>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/Contents 5 0 R/MediaBox[0 0 10 10]>>endobj\n"
            b"4 0 obj<</First 6 0 R>>endobj\n6 0 obj<</Title(x)/Next 6 0 R/First 6 0 R>>endobj\n"
            b"5 0 obj<</Length 99999999/Filter/FlateDecode>>stream\n" + zlib.compress(b"q " * 100000 + b"BT (a) Tj ET") +
            b"\nendstream endobj\ntrailer<</Root 1 0 R>>\n%%EOF")
    rep = convert_bytes(body, "h.pdf")
    assert rep.format_id == "pdf" and rep.summary["pages"] == 1
    assert any("cycle" in w for w in rep.warnings)
    render(rep, Options())


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="poppler-utils not installed")
def test_crosscheck_pdftotext():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "crosscheck_pdf.py")], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr


# ------------------------------------------------------------------ password-encrypted PDFs (fixtures made by pypdf)
PENC = os.path.join(SAMPLES, "pdf_encrypted")
PDF_PW_CASES = [  # file, method, R, user password, owner password
    ("aes256_r6_user.pdf", "AES-256", 6, "Пароль user", "owner-pw"),
    ("aes256_r6_empty.pdf", "AES-256", 6, "", "owner-pw"),
    ("aes256_r5_user.pdf", "AES-256", 5, "user5", "owner5"),
    ("aes128_user.pdf", "AES-128", 4, "user128", "own128"),
    ("rc4_128_owner.pdf", "RC4", 3, "u-rc4", "o-rc4"),
]


@pytest.mark.parametrize("name,method,R,user,owner", PDF_PW_CASES)
def test_password_encrypted_pdfs(name, method, R, user, owner):
    path = os.path.join(PENC, name)
    plain = [p["text"] for p in convert_bytes(open(os.path.join(D, "basic.pdf"), "rb").read(), "b.pdf").data["pages"]]
    locked = convert_bytes(open(path, "rb").read(), name)
    e = locked.data["encryption"]
    assert e["method"] == method and e["R"] == R
    if user:
        assert e["decrypted"] is False and "--password" in e["why_not"] and locked.summary["title"] is None
        assert "not decrypted" in locked.summary["encrypted"]
    else:
        assert e["decrypted"] and e["opened_with"] == "empty user password" and e["empty_user_password"]
    for pw, how in ((user, "user"), (owner, "owner")):
        rep = convert_bytes(open(path, "rb").read(), name, Options(passwords=("wrong", pw)))
        e = rep.data["encryption"]
        assert e["decrypted"] and [p["text"] for p in rep.data["pages"]] == plain
        assert rep.summary["title"].startswith("Encrypted ")
        if user:
            assert e["opened_with"] == f"{how} password (supplied)"
        if R >= 5:
            assert e["perms_valid"] is True
        md = render(rep, Options())
        assert "decrypted (" in md and (not pw or pw not in md)
    bad = convert_bytes(open(path, "rb").read(), name, Options(passwords=("nope",)))
    if user:
        assert "did not match" in bad.data["encryption"]["why_not"]


def test_unsigned_P_and_r6_hash_vector():
    # pypdf writes /P as an unsigned 32-bit number (4294967292); it used to break the key derivation
    rep = convert_bytes(open(os.path.join(PENC, "rc4_128_owner.pdf"), "rb").read(), "x.pdf", Options(passwords=("u-rc4",)))
    assert rep.data["encryption"]["P"] == -4 and not any("encryption dictionary" in w for w in rep.warnings)
    # algorithm 2.B terminates and differs from plain SHA-256
    assert P._r6_hash(b"pw", b"12345678", b"", 6) != P._r6_hash(b"pw", b"12345678", b"", 5)
    assert len(P._r6_hash(b"pw", b"12345678", b"x" * 48, 6)) == 32
