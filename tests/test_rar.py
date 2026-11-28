"""RAR converter (a2t.formats.rar). Samples: libarchive test fixtures (tests/samples/rar/NOTICE). expected_7z.json
is the `7z l -slt` listing (7-Zip 25.01, TZ=UTC) of each sample: name, size, packed size, CRC, mtime, directory.
Reference cross-check: tools/crosscheck_rar.py."""
import hashlib
import json
import os
import random
import shutil

import pytest

from conftest import SAMPLES
from a2t.core import Options, jsonable
from a2t.formats import rar
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "rar")
EXP = json.load(open(os.path.join(D, "expected_7z.json"), encoding="utf-8"))
PW = "password"  # libarchive's test password


def conv(name, pw=()):
    return convert_file(os.path.join(D, name), Options(passwords=pw))


def ours(rep):
    out = []
    for e in rep.data["entries"]:
        if e.get("service"):
            continue
        out.append([e["name"], None if e.get("size") is None else str(e["size"]), str(e["packed_size"]),
                    (e.get("crc32") or "").upper() or None, (e.get("mtime") or "")[:19].replace("T", " "),
                    bool(e.get("directory"))])
    return out


@pytest.mark.parametrize("name", sorted(EXP))
def test_listing_matches_7z(name):
    rep = conv(name, (PW,) if "encrypted" in name else ())
    assert rep.format_id == "rar"
    got = ours(rep)
    exp = EXP[name]
    assert len(got) == len(exp)
    for g, x in zip(got, exp):
        assert g[0] == x[0]
        assert g[1] == x[1] or x[1] in ("", None)
        assert g[2] == x[2]
        if x[3] and not (rep.data["entries"][got.index(g)].get("encryption") or {}).get("uses_mac_checksums"):
            assert g[3] == x[3], g
        if x[4]:
            assert g[4] == x[4], (g, x)
        assert g[5] == x[5]
    js = json.dumps(jsonable(rep.to_json(Options()), Options()), default=str)
    assert f': "{PW}"' not in js and f'"{PW}",' not in js  # the password value never appears (the key "password" does)
    render(rep, Options())


def test_stored_members_converted_and_crc_checked():
    rep = conv("rar5_stored.rar")
    e = rep.data["entries"][0]
    assert e["crc_ok"] is True and rep.children[0].source["size"] == 29
    assert rep.summary["format"] == "RAR 5" and rep.summary["methods"] == ["store"]
    rep = conv("rar.rar")
    assert rep.summary["format"] == "RAR 1.5 - 4.x" and rep.summary["converted"] == 3
    assert all(e.get("crc_ok") for e in rep.data["entries"] if "child" in e)


def test_unicode_names():
    names = [e["name"] for e in conv("rar_unicode.rar").data["entries"]]
    assert "表だよ/新しいフォルダ/新規テキスト ドキュメント.txt" in names
    assert any("Ⓗⓐⓡⓓ" in e["name"] for e in conv("rar5_unicode.rar").data["entries"])


def test_rar5_records():
    ents = {e["name"]: e for e in conv("rar5_symlink.rar").data["entries"]}
    assert ents["symlink.txt"]["redirection"] == {"type": "unix symlink", "target": "file.txt", "target_is_directory": False}
    assert ents["symlink.txt"].get("link") and "child" not in ents["symlink.txt"]
    ents = {e["name"]: e for e in conv("rar5_owner.rar").data["entries"]}
    assert ents["root.txt"]["owner"] == {"user": "root", "group": "wheel"}
    assert ents["numeric.txt"]["owner"] == {"uid": 9999, "gid": 8888}
    e = conv("rar5_blake2.rar").data["entries"][0]
    assert e["hash"]["type"] == "BLAKE2sp" and len(e["hash"]["hex"]) == 64
    ents = {e["name"]: e for e in conv("rar5_hardlink.rar").data["entries"]}
    assert ents["hardlink.txt"]["redirection"]["type"] == "hard link"
    assert conv("rar5_zip_in_rar.rar").data["entries"][0]["detected"] == "zip"


LIB = json.load(open(os.path.join(D, "expected_libarchive.json"), encoding="utf-8"))


@pytest.mark.parametrize("name", ["rar_compress_best.rar", "rar_compress_normal.rar", "rar_filter.rar",
                                  "rar_multi_lzss_blocks.rar", "rar_unicode.rar", "rar3_lowdist_reset.rar",
                                  "rar_filter_incomplete_block.rar"])
def test_rar29_decompression(name):
    """RAR 2.9 LZ / PPMd / filters: CRC32 ok and bytes identical to libarchive's (where libarchive decodes them:
    it fails on lowdist_reset and returns nothing for filter_incomplete_block; there the CRC32 is the check)."""
    rep = conv(name)
    assert not rep.errors, rep.errors
    files = [e for e in rep.data["entries"] if not e.get("directory") and not e.get("service")]
    comp = [e for e in files if e.get("decompressed")]
    assert comp and all(e["crc_ok"] for e in comp), [(e["name"], e.get("note")) for e in files]
    assert rep.summary["not_decoded"] == 0 and "crc_failures" not in rep.summary
    got = {e["name"]: rep.children[e["child"]].source["sha256"] for e in files if e.get("child") is not None}
    for n, h in LIB.get(name, {}).items():
        assert got[n] == h, n


def test_rar29_decoder_details():
    rep = conv("rar_filter.rar")
    dec = rep.data["entries"][0]["decoder"]
    assert dec["filters"] == {"E8E9": 1, "DELTA": 6} and dec["lz_blocks"] == 5
    rep = conv("rar_compress_best.rar")
    dec = [e for e in rep.data["entries"] if e.get("decoder")][0]["decoder"]
    assert dec["ppm_blocks"] == 1 and dec["ppm_order"] == 8 and dec["ppm_memory_mb"] == 25
    rep = conv("rar_filter_incomplete_block.rar")
    dec = rep.data["entries"][0]["decoder"]
    assert dec["ppm_blocks"] == 1 and dec["lz_blocks"] == 1 and dec["filters"] == {"DELTA": 1}


def test_rar4_member_that_fails_keeps_packed_bytes(monkeypatch):
    from a2t import rar3unpack

    def broken(self, *a, **k):
        raise rar3unpack.Rar3Error("simulated")
    monkeypatch.setattr(rar3unpack.Rar3Unpacker, "unpack", broken)
    rep = conv("rar_compress_best.rar")
    comp = [e for e in rep.data["entries"] if e.get("decoded") is False]
    assert comp and all("does not decode" in e["note"] for e in comp)
    for e in comp:
        blob = [b for b in rep.unparsed if b.label and b.label.startswith(e["name"] + ":")][0]
        assert len(blob.data) == e["packed_size"]
    assert rep.summary["not_decoded"] == len(comp)


def test_rar29_damaged_data_is_contained():
    raw = open(os.path.join(D, "rar_filter.rar"), "rb").read()
    rnd = random.Random(29)
    for _ in range(12):
        b = bytearray(raw)
        for _ in range(3):
            b[rnd.randrange(200, len(b) - 20)] ^= 1 << rnd.randrange(8)
        rep = convert_bytes(bytes(b), "damaged.rar", Options())
        e = rep.data["entries"][0]
        assert e.get("crc_ok") is False or e.get("decoded") is False
    rep = conv("rar_ppmd_use_after_free.rar")  # libarchive fuzz case: malformed headers + PPMd data
    assert rep.format_id == "rar"


@pytest.mark.parametrize("name,files", [("rar5_compressed.rar", 1), ("rar5_solid.rar", 7), ("rar5_win32.rar", 7),
                                        ("rar5_blake2.rar", 1)])
def test_rar5_decompression(name, files):
    rep = conv(name)
    done = [e for e in rep.data["entries"] if e.get("decompressed")]
    assert len(done) == files and rep.summary["not_decoded"] == 0, rep.warnings
    assert all(e.get("crc_ok", True) and e.get("hash_ok", True) for e in done)
    assert all(e.get("crc_ok") is not None or e.get("hash_ok") is not None for e in done)
    assert not rep.warnings
    if name == "rar5_compressed.rar":
        e = done[0]
        assert e["method"] == "best" and e["dictionary_size"] == 128 << 10 and rep.children[0].source["size"] == 1200
    if name == "rar5_blake2.rar":
        assert done[0]["hash_ok"] is True


def test_blake2sp_vector():
    assert rar.blake2sp(b"").hex() == "dd0e891776933f43c7d032b08a917e25741f8aa9a12c12e1cac8801500f2ca4f"


def test_rar5_encrypted_members_and_headers():
    rep = conv("rar5_encrypted.rar", ("wrong", PW))
    ents = {e["name"]: e for e in rep.data["entries"]}
    assert ents["b.txt"]["encryption"]["kdf_log2_rounds"] == 15 and ents["b.txt"]["encryption"]["check_value_ok"]
    assert ents["b.txt"]["decompressed"] and ents["b.txt"]["crc_ok"] and ents["b.txt"]["crc_is_mac"]
    assert ents["b.txt"]["password"] == "ok"  # (d.txt uses another password in this fixture)
    rep = conv("rar5_encrypted.rar")
    ents = {e["name"]: e for e in rep.data["entries"]}
    assert ents["b.txt"]["decoded"] is False and "password not given" in ents["b.txt"]["note"]
    rep = conv("rar5_encrypted.rar", ("wrong",))
    assert {e["name"]: e for e in rep.data["entries"]}["b.txt"]["password"] == "wrong"
    rep = conv("rar5_encrypted_filenames.rar")
    assert rep.summary["headers_encrypted"] and rep.summary["password"] == "not given" and rep.summary["files"] == 0
    assert len(rep.unparsed) == 1 and "encrypted RAR headers" in rep.unparsed[0].label
    rep = conv("rar5_encrypted_filenames.rar", ("nope",))
    assert rep.summary["password"] == "wrong"
    rep = conv("rar5_encrypted_filenames.rar", ("nope", PW))
    assert rep.summary["password"] == "ok" and [e["name"] for e in rep.data["entries"]][:4] == ["a.txt", "b.txt", "c.txt", "d.txt"]
    assert all(b.get("encrypted_header") for b in rep.data["blocks"][3:])


def test_rar4_encrypted_headers_need_password():
    rep = conv("rar4_encrypted_filenames.rar")
    assert rep.data["archive"]["headers_encrypted"] is True
    assert rep.summary["password"] == "not given" and not rep.data["entries"]
    assert any("headers are encrypted" in w and "--password" in w for w in rep.warnings)
    assert len(rep.unparsed) == 1
    rep = conv("rar4_encrypted_filenames.rar", ("wrong",))
    assert rep.summary["password"] == "wrong" and not rep.data["entries"]


# libarchive's RAR 4 encryption fixtures: "This is from <name>"; in rar4_encrypted.rar a.txt / c.txt are plain,
# b.txt uses "password" and d.txt "password2"; in the solid / encrypted-header ones all four use "password"
@pytest.mark.parametrize("name,pws,status", [
    ("rar4_encrypted.rar", (), {"b.txt": "not given", "d.txt": "not given"}),
    ("rar4_encrypted.rar", (PW,), {"b.txt": "ok", "d.txt": "wrong"}),
    ("rar4_encrypted.rar", ("password2", PW), {"b.txt": "ok", "d.txt": "ok"}),
    ("rar4_encrypted_filenames.rar", (PW,), {n: "ok" for n in "abcd"}),
    ("rar4_solid_encrypted.rar", ("nope", PW), {n: "ok" for n in "abcd"}),
    ("rar4_solid_encrypted_filenames.rar", (PW,), {n: "ok" for n in "abcd"}),
])
def test_rar4_aes(name, pws, status):
    rep = conv(name, pws)
    status = {(k if "." in k else k + ".txt"): v for k, v in status.items()}
    got = {e["name"]: e.get("password") for e in rep.data["entries"] if e.get("password")}
    assert got == status
    for e in rep.data["entries"]:
        if e.get("child") is not None:
            assert e["crc_ok"]
            want = hashlib.sha256(f"This is from {e['name']}".encode()).hexdigest()
            assert rep.children[e["child"]].source["sha256"] == want
    if "filenames" in name:
        assert rep.summary["password"] == "ok" and all(b.get("encrypted_header") for b in rep.data["blocks"][2:])
    assert rep.summary["converted"] == sum(1 for v in status.values() if v == "ok") + (2 if name == "rar4_encrypted.rar" else 0)


def test_rar3_key_schedule():
    key, iv = rar.rar3_key("password", bytes.fromhex("be021b9a792a8a55"))
    raw = open(os.path.join(D, "rar4_encrypted.rar"), "rb").read()
    info = rar.parse4(raw, 0)
    b = [f for f in info["files"] if f["name"] == "b.txt"][0]
    from a2t import aes
    from a2t.rar3unpack import Rar3Unpacker
    plain = aes.cbc_decrypt(key, iv, raw[b["data_offset"]:b["data_offset"] + 32])
    assert Rar3Unpacker().unpack(plain, 18) == b"This is from b.txt"
    assert rar.rar3_key("x" * 29, b"12345678") is None


def test_rar29_encryption_fixture_with_header_encryption():
    rep = conv("rar_encryption_header.rar", ("12345678",))
    assert rep.summary["password"] == "ok"
    assert [(e["name"], e["password"], e["crc_ok"]) for e in rep.data["entries"]] == \
        [("foo.txt", "ok", True), ("bar.txt", "ok", True)]


def test_truncated_and_volume():
    rep = conv("rar_noeof.rar")
    assert any("end-of-archive" in w for w in rep.warnings)
    rep = conv("rar5_multiarchive.part01.rar")
    assert rep.summary["volume"] is True and rep.data["entries"][0]["split_after"] is True
    assert "split across volumes" in rep.data["entries"][0]["note"]


@pytest.mark.parametrize("first,nvol,names", [
    ("rar5_multiarchive.part01.rar", 8, ["bsdcat_test", "bsdtar_test"]),
    ("rar_multivolume_single_file.part1.rar", 3, ["LibarchiveAddingTest.html"])])
def test_multi_volume_members_joined(first, nvol, names):
    rep = convert_file(os.path.join(D, "volumes", first), Options())
    assert rep.summary["volumes"] == nvol and rep.summary["not_decoded"] == 0 and not rep.warnings, rep.warnings
    files = [e for e in rep.data["entries"] if not e.get("service")]
    assert [e["name"].rsplit("/", 1)[-1] for e in files] == names
    assert all(e["crc_ok"] for e in files) and all(len(e["volumes"]) > 1 for e in files)
    assert rep.data["volumes"][0]["name"] == first


def test_unicode_name_decoder():
    # FHD_UNICODE: high byte 0x30, then flags 01 (code unit = low | high<<8) for 3 chars
    enc = bytes([0x30, 0b01010100, 0x68, 0x69, 0x6E])
    assert rar.decode_unicode_name(b"abc", enc) == "\u3068\u3069\u306e"


def test_sniff_and_fuzz():
    data = open(os.path.join(D, "rar5_stored.rar"), "rb").read()
    assert convert_bytes(data, "noext", Options()).format_id == "rar"
    rnd = random.Random(3)
    for name in ("rar5_owner.rar", "rar_unicode.rar", "rar5_encrypted_filenames.rar", "rar4_encrypted.rar",
                 "rar5_solid.rar", "rar5_compressed.rar"):
        d = open(os.path.join(D, name), "rb").read()
        for _ in range(40):
            b = bytearray(d)
            for _ in range(rnd.randrange(1, 5)):
                b[rnd.randrange(len(b))] = rnd.randrange(256)
            convert_bytes(bytes(b), "f.rar", Options(passwords=(PW,)))
        for cut in range(0, len(d), max(1, len(d) // 25)):
            convert_bytes(d[:cut], "t.rar", Options(passwords=(PW,)))


@pytest.mark.skipif(not shutil.which("7z"), reason="7z binary not installed")
def test_crosscheck_tool():
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
    import crosscheck_rar
    assert crosscheck_rar.check(os.path.join(D, "rar_unicode.rar"), None, verbose=False)
    assert crosscheck_rar.check(os.path.join(D, "rar5_encrypted.rar"), PW, verbose=False)


R4 = os.path.join(SAMPLES, "rar4")
R4EXP = json.load(open(os.path.join(R4, "expected.json")))


@pytest.mark.parametrize("name,decoder", [
    ("normal.rar", {"AUDIO", "DELTA"}), ("solid.rar", {"AUDIO", "DELTA"}), ("ppm_text.rar", "ppm"),
    ("rgb.rar", {"RGB"}), ("x86.rar", {"E8"}), ("fastest.rar", set()), ("headers_encrypted.rar", {"DELTA"})])
def test_rar4_samples_from_rar624(name, decoder):
    """tools/gen_rar4_samples.py (RAR 6.24 -ma4): every member decoded, identical to the original files (the same
    archives were checked against unrar 6.24 / 7.12 x)."""
    rep = convert_file(os.path.join(R4, name), Options(passwords=("pw4test",)))
    assert not rep.warnings and not rep.errors, (rep.warnings, rep.errors)
    got = {e["name"]: rep.children[e["child"]].source["sha256"] for e in rep.data["entries"] if e.get("child") is not None}
    assert got == {n: R4EXP[n] for n in got} and len(got) == len([e for e in rep.data["entries"] if not e.get("directory")])
    filters = set()
    for e in rep.data["entries"]:
        filters |= set((e.get("decoder") or {}).get("filters") or {})
    if decoder == "ppm":
        assert all(e["decoder"]["ppm_blocks"] for e in rep.data["entries"] if not e["stored"])
    else:
        assert filters == decoder
    if name == "solid.rar":
        assert rep.summary["solid"] and all(e.get("solid") for e in rep.data["entries"][1:])
    if name == "headers_encrypted.rar":
        assert rep.summary["password"] == "ok"
