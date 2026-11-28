"""RAR 1.5 / 2.0-format archives (unpack versions 15 / 20 / 26): the RAR 2.0 LZ + multimedia (audio) decoder
(a2t.rar2unpack), the RAR 1.5 decoder + cipher (a2t.rar15unpack), the RAR 2.0 cipher (a2t.rar20crypt), embedded
RAR 1.5 - 2.x comments. Samples: tests/samples/rar2, made with RAR 2.90 by tools/gen_rar2_samples.py, and
tests/samples/rar15, made with RAR 1.55 for DOS by tools/gen_rar15_samples.py (expected.json = sha256 of the
originals; all archives were checked against unrar 7.12 x with tools/crosscheck_rar.py --unrar), plus two rarfile
test files (tests/samples/rar2/NOTICE)."""
import hashlib
import json
import os
import random

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats.rar import RarConverter, parse4
from a2t.markdown import render
from a2t.rar20crypt import Rar20Cipher
from a2t.rar15unpack import Rar15Error, Rar15Unpacker, rar15_decrypt
from a2t.rar2unpack import Rar2Error, Rar2Unpacker
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "rar2")
EXP = json.load(open(os.path.join(D, "expected.json")))
PW = "pw2test"


def conv(name, pws=(PW,)):
    return convert_file(os.path.join(D, name), Options(passwords=pws))


def decoded(rep):
    return {e["name"]: rep.children[e["child"]].source["sha256"] for e in rep.data["entries"] if e.get("child") is not None}


@pytest.mark.parametrize("name,audio", [
    ("normal.rar", False), ("fastest.rar", False), ("solid_d64.rar", False), ("audio.rar", True),
    ("audio_forced_solid.rar", True), ("encrypted_solid.rar", False), ("encrypted_stored.rar", False),
    ("comment.rar", False)])
def test_rar2_samples_identical_to_originals(name, audio):
    rep = conv(name)
    assert rep.format_id == "rar" and not rep.warnings and not rep.errors, (rep.warnings, rep.errors)
    files = [e for e in rep.data["entries"] if not e.get("service")]
    assert all(e["version_needed"] == "2.0" for e in files)
    got = decoded(rep)
    assert len(got) == len(files) and got == {n: EXP[n] for n in got}
    assert all(e["crc_ok"] for e in files)
    assert rep.data["archive"]["end_block"].startswith("none")  # RAR 2.x writes no ENDARC block
    blocks = sum((e.get("decoder") or {}).get("audio_blocks", 0) for e in files)
    assert bool(blocks) == audio
    if "solid" in name:
        assert rep.summary["solid"] and all(e.get("solid") for e in files[1:])
    if "encrypted" in name:
        assert all(e["password"] == "ok" for e in files)
    render(rep, Options())


def test_rar2_audio_stereo_16bit():
    rep = conv("audio.rar")
    wav = [e for e in rep.data["entries"] if e["name"] == "audio.wav"][0]
    assert wav["decoder"]["audio_blocks"] >= 1 and wav["crc_ok"]


@pytest.mark.parametrize("pws,status", [((), "not given"), (("nope",), {"wrong", "not checked"}), (("nope", PW), "ok")])
def test_rar2_password_status(pws, status):
    rep = conv("encrypted_solid.rar", pws)
    files = rep.data["entries"]
    assert {e["password"] for e in files} == (status if isinstance(status, set) else {status})
    assert rep.summary["converted"] == (len(files) if status == "ok" else 0)
    js = json.dumps(rep.to_json(Options()), default=str)
    assert PW not in js


def test_rar2_cipher_stored_member():
    raw = open(os.path.join(D, "encrypted_stored.rar"), "rb").read()
    info = parse4(raw, 0)
    f = [f for f in info["files"] if f["name"] == "data.bin"][0]
    enc = raw[f["data_offset"]:f["data_offset"] + f["packed_size"]]
    plain = Rar20Cipher(PW).decrypt(enc)[:f["size"]]
    assert hashlib.sha256(plain).hexdigest() == EXP["data.bin"]
    assert Rar20Cipher("other").decrypt(enc)[:64] != plain[:64]
    assert Rar20Cipher(PW).decrypt(enc[:20]) == plain[:16]  # trailing partial block dropped


def test_rar2_cipher_budget(monkeypatch):
    monkeypatch.setattr(RarConverter, "CRYPT20_LIMIT", 100)
    rep = conv("encrypted_stored.rar")
    ents = {e["name"]: e for e in rep.data["entries"]}
    assert ents["small.txt"]["password"] == "ok"
    assert ents["data.bin"]["password"] == "not tried" and "budget" in ents["data.bin"]["note"]


def test_rar2_comments():
    rep = conv("comment.rar")
    cb = rep.data["archive"]["comment_block"]
    assert cb["crc_ok"] and cb["text"] == "anything2text RAR 2.x archive comment\r\nsecond line\r\n"
    assert rep.summary["comment"].startswith("anything2text RAR 2.x archive comment")
    rep = conv("rar202-comment-psw.rar", ("password",))  # rarfile fixture: file comments + RAR 2.0 cipher
    assert rep.data["archive"]["comment_block"]["text"] == "RARcomment"
    assert [(e["name"], e["comment"], e["password"], e["crc_ok"]) for e in rep.data["entries"]] == \
        [("FILE1.TXT", "file1comment", "ok", True), ("FILE2.TXT", "file2comment", "ok", True)]
    assert not rep.warnings


def test_rar2_unpacker_solid_state_and_errors():
    raw = open(os.path.join(D, "solid_d64.rar"), "rb").read()
    info = parse4(raw, 0)
    u = Rar2Unpacker()
    for i, f in enumerate(info["files"]):
        body = u.unpack(raw[f["data_offset"]:f["data_offset"] + f["packed_size"]], f["size"], solid=i > 0)
        assert hashlib.sha256(body).hexdigest() == EXP[f["name"]]
    rnd = random.Random(5)
    for _ in range(200):
        try:
            Rar2Unpacker().unpack(bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 600))), 5000)
        except Rar2Error:
            pass


def test_rar2_fuzz_no_crash():
    rnd = random.Random(11)
    for name in ("audio.rar", "encrypted_solid.rar", "comment.rar"):
        d = open(os.path.join(D, name), "rb").read()
        for _ in range(25):
            b = bytearray(d)
            for _ in range(rnd.randrange(1, 6)):
                b[rnd.randrange(30, len(b))] ^= 1 << rnd.randrange(8)
            rep = convert_bytes(bytes(b), name, Options(passwords=(PW,)))
            assert rep.format_id == "rar" and not rep.errors
            render(rep, Options())


D15 = os.path.join(SAMPLES, "rar15")
EXP15 = json.load(open(os.path.join(D15, "expected.json")))
PW15 = "pw15test"


@pytest.mark.parametrize("name", ["normal.rar", "fastest.rar", "best.rar", "solid.rar", "encsolid.rar",
                                  "encstore.rar", "comment.rar"])
def test_rar15_samples_identical_to_originals(name):
    rep = convert_file(os.path.join(D15, name), Options(passwords=("wrong", PW15)))
    assert rep.format_id == "rar" and not rep.warnings and not rep.errors, (rep.warnings, rep.errors)
    files = rep.data["entries"]
    assert all(e["version_needed"] == "1.5" for e in files)
    got = decoded(rep)
    assert len(got) == len(files) and got == {n: EXP15[n] for n in got}
    assert all(e["crc_ok"] for e in files)
    if name.startswith(("solid", "encsolid")):
        # RAR 1.5 has no per-file solid flag: the archive flag makes every file after the first continue the stream
        assert rep.summary["solid"] and [bool(e.get("solid")) for e in files] == [False] + [True] * (len(files) - 1)
    if name.startswith("enc"):
        assert all(e["password"] == "ok" for e in files)
    if name == "comment.rar":
        cb = rep.data["archive"]["comment_block"]
        assert cb["crc_ok"] and cb["text"] == "anything2text RAR 1.5 archive comment\r\nsecond line\r\n"
    render(rep, Options())


def test_rar15_window_and_passwords():
    rep = convert_file(os.path.join(D15, "best.rar"), Options())
    big = [e for e in rep.data["entries"] if e["name"] == "BIG.TXT"][0]
    assert big["size"] > 65536 and big["crc_ok"]  # matches reach back across the 64 KB window
    rep = convert_file(os.path.join(D15, "encsolid.rar"), Options(passwords=("nope",)))
    assert [e["password"] for e in rep.data["entries"]] == ["wrong", "not checked", "not checked"]
    raw = open(os.path.join(D15, "encstore.rar"), "rb").read()
    f = [f for f in parse4(raw, 0)["files"] if f["name"] == "SMALL.TXT"][0]
    enc = raw[f["data_offset"]:f["data_offset"] + f["packed_size"]]
    assert hashlib.sha256(rar15_decrypt(PW15, enc)).hexdigest() == EXP15["SMALL.TXT"]
    assert rar15_decrypt("x", enc) != rar15_decrypt(PW15, enc)


def test_rar15_rarfile_fixture_and_comment():
    rep = conv("rar15-comment.rar", ())
    assert rep.data["archive"]["comment_block"] == {"unpacked_size": 16, "version_needed": "1.5", "method": "good",
                                                    "crc_ok": True, "text": "RARcomment -----"}
    assert [(e["name"], e["comment"], e["crc_ok"]) for e in rep.data["entries"]] == \
        [("FILE1.TXT", "file1comment -----", True), ("FILE2.TXT", "file2comment -----", True)]
    assert rep.summary["converted"] == 2 and not rep.warnings


def test_rar15_unpacker_errors():
    rnd = random.Random(9)
    for _ in range(200):
        try:
            Rar15Unpacker().unpack(bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 400))), 3000)
        except Rar15Error:
            pass
    d = open(os.path.join(D15, "solid.rar"), "rb").read()
    for _ in range(25):
        b = bytearray(d)
        for _ in range(rnd.randrange(1, 6)):
            b[rnd.randrange(30, len(b))] ^= 1 << rnd.randrange(8)
        rep = convert_bytes(bytes(b), "x.rar", Options())
        assert rep.format_id == "rar" and not rep.errors
