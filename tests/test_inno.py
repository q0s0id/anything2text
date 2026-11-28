"""Inno Setup installers (src/a2t/formats/innosetup.py via the PE converter). Samples: tools/gen_inno_samples.py
(synthetic, built from Inno Setup's record layouts); real Inno Setup 5.5.3 - 6.4.3 setups were cross-checked with
tools/crosscheck_inno.py against innoextract."""
import hashlib
import os
import random
import struct
import zlib

import pytest

from conftest import SAMPLES
from a2t.formats import innosetup as I
from a2t.markdown import render
from a2t.registry import convert_bytes


def load(name):
    with open(os.path.join(SAMPLES, "exe", name), "rb") as f:
        return f.read()


@pytest.mark.parametrize("name,version,unicode,comp,hashalg", [
    ("inno_643_lzma2.exe", "6.4.3", True, "lzma2", "sha256"),
    ("inno_550_zlib_ansi.exe", "5.5.0", False, "zlib", "sha1"),
])
def test_inno_samples(name, version, unicode, comp, hashalg):
    b = load(name)
    r = convert_bytes(b, name)
    assert r.format_id == "pe" and not r.warnings, r.warnings
    n = r.data["inno_setup"]
    assert n["setup_data_version"] == version and n["unicode"] is unicode
    assert n["setup_ldr"]["crc_ok"] and n["setup_e32"]["crc_ok"] and n["setup_e32"]["size_ok"]
    assert r.summary["overlay_bytes"] == 0 and "overlay" not in r.data
    h = n["header"]
    assert (h["app_name"], h["app_version"], h["app_publisher"], h["default_dir_name"]) == \
        ("A2T Inno Sample", "1.2.3", "q0s", "{autopf}\\A2TInno")
    assert h["compression"] == comp and h["license_text"] == "MIT-like test license\r\n"
    assert h["compiled_code"]["bytes"] == 64 and "header_block_unparsed" not in n
    assert [x["name"] for x in n["languages"]] == ["en", "ru"] and n["languages"][1]["language_name"] == "Русский"
    assert n["languages"][1]["messages"]["texts"][1] == "Вас приветствует Мастер установки"
    assert all(x["messages"]["crc_ok"] for x in n["languages"])
    assert [(m["language"], m["value"]) for m in n["custom_messages"]] == [("en", "Hello"), ("ru", "Привет от q0s")]
    assert [t["type"] for t in n["types"]] == ["default_full", "default_custom"]
    assert n["components"][0]["options"] == ["Fixed"] and n["tasks"][0]["options"] == ["Unchecked"]
    assert [f["destination"] for f in n["files"]] == ["{app}\\readme.txt", "{app}\\docs\\readme_copy.txt",
                                                     "{app}\\sub\\data.bin", "{app}\\prog.bin"]
    assert [f["location"] for f in n["files"]] == [0, 0, 1, 2] and n["files"][3]["options"] == ["IgnoreVersion"]
    assert all(f["checksum_ok"] for f in n["files"]) and all(hashalg in e for e in n["data_entries"])
    assert "CallInstructionOptimized" in n["data_entries"][2]["flags"]
    ch = {c.source.get("inno_destination"): c for c in r.children if c.source.get("inno_destination")}
    assert set(ch) == {"{app}\\readme.txt", "{app}\\sub\\data.bin", "{app}\\prog.bin"}  # shared location -> one child
    assert ch["{app}\\sub\\data.bin"].source["sha256"] == hashlib.sha256(bytes(range(256)) * 40).hexdigest()
    prog = r.children[n["files"][3]["data_child"]]
    assert prog.source["size"] == 1056
    reg = n["registry_entries"]
    assert [(x["root"], x["value_name"], x["value_type"], x["value_data"]) for x in reg] == \
        [("HKCU", "Path", "string", "{app}"), ("HKCU", "Runs", "dword", "7")]
    assert n["ini_entries"][0]["options"] == ["CreateKeyIfDoesntExist", "HasValue"]
    assert n["run_entries"][0]["options"] == ["PostInstall", "SkipIfSilent"] and n["uninstall_run_entries"][0]["run_once_id"] == "bye"
    assert n["icons"][0]["comment"] == "the sample program" and n["directories"][0]["options"] == ["UninsAlwaysUninstall"]
    assert len(n["wizard_images"]) == (1 if unicode else 2) and n["wizard_images"][0]["detected"] == "bmp"
    assert (len(n["embedded_dlls"]) == 1) is (not unicode)
    assert r.summary["inno_setup_installer"]["files"] == 4
    md = render(r)
    for s in ("## Inno Setup installer", "## Inno Setup [Files]", "Привет от q0s", "## Inno Setup [Registry]", "{app}\\prog.bin"):
        assert s in md


def test_inno_call_filter_roundtrip():
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
    import gen_inno_samples as G
    rnd = random.Random(5)
    for n in (5, 100, 70000, 200000):
        b = bytes(rnd.choice((0xE8, 0xE9, 0x00, 0xFF, 0x12, rnd.randrange(256))) for _ in range(n))
        assert I.unfilter_calls(G.encode_calls(b), True, block=0) == b
    # files are transformed in 64 KiB buffers: a CALL in the last 4 bytes of a buffer is left alone
    b = bytearray(0x10000 + 16)
    b[0xFFFD] = 0xE8
    assert I.unfilter_calls(bytes(b), True) == bytes(b)


def test_inno_damaged():
    b = load("inno_643_lzma2.exe")
    ldr = I.find_loader(b)
    s0 = ldr["setup0_offset"]
    # flipped byte inside block 1 -> chunk CRC warning, still a PE report
    bad = bytearray(b)
    bad[s0 + 64 + 9 + 4 + 50] ^= 0xFF
    r = convert_bytes(bytes(bad), "bad.exe")
    assert r.format_id == "pe" and any("chunk CRC32 mismatches" in w for w in r.warnings)
    # broken loader table CRC
    bad = bytearray(b)
    bad[ldr["offset"] + 40] ^= 1
    r = convert_bytes(bytes(bad), "bad.exe")
    assert any("offset table CRC32 mismatch" in w for w in r.warnings)
    # truncated in the middle of setup-0 / setup.e32
    for cut in (s0 + 30, s0 + 200, ldr["exe_offset"] + 20, len(b) - 3):
        r = convert_bytes(b[:cut], "cut.exe")
        assert r.format_id == "pe" and r.warnings
    # unknown setup data version: loader + ID reported, records not decoded
    bad = bytearray(b)
    bad[s0:s0 + 64] = b"Inno Setup Setup Data (9.9.9)".ljust(64, b"\0")
    r = convert_bytes(bytes(bad), "new.exe")
    assert r.data["inno_setup"]["setup_data_version"] == "9.9.9" and "files" not in r.data["inno_setup"]
    assert any("outside the decoded range" in w for w in r.warnings)
    # fuzz: random cuts and byte flips never raise
    rnd = random.Random(7)
    for _ in range(40):
        x = bytearray(b[:rnd.randrange(ldr["setup1_offset"] + 8, len(b) + 1)])
        for _ in range(rnd.randrange(1, 6)):
            p = rnd.randrange(ldr["setup1_offset"], len(x))
            x[p] = rnd.randrange(256)
        convert_bytes(bytes(x), "fuzz.exe")


def test_inno_loader_table_revision2():
    body = b"rDlPtS\xcd\xe6\xd7{\x0b*" + struct.pack("<IqqIiqqI", 2, 1000, 900, 50, 0, 800, 600, 0)
    t = I.parse_loader(body + struct.pack("<I", zlib.crc32(body)), 0)
    assert t["revision"] == 2 and t["crc_ok"] and (t["setup0_offset"], t["setup1_offset"], t["exe_offset"]) == (800, 600, 900)
    assert t["size"] == 64


# ----------------------------------------------------------------------------------- setup data 6.5 - 7.2 (ISCC)
# Real ISCC output for each setup data version (tools/gen_inno_samples.py --iscc): the setup-0 / setup-1 bytes as
# compiled by that Inno Setup release under Wine, rewrapped behind a tiny PE stub (setup.e32 replaced).
ISCC = [("inno_iscc_650.exe", "6.5.0"), ("inno_iscc_652.exe", "6.5.2"), ("inno_iscc_660.exe", "6.6.0"),
        ("inno_iscc_661.exe", "6.6.1"), ("inno_iscc_670.exe", "6.7.0"), ("inno_iscc_7001.exe", "7.0.0.1"),
        ("inno_iscc_7003.exe", "7.0.0.3"), ("inno_iscc_711.exe", "7.1.1"), ("inno_iscc_720.exe", "7.2.0"),
        ("inno_iscc_720_zstd.exe", "7.2.0"), ("inno_iscc_661_same_images.exe", "6.6.1")]


def _vt(s):
    t = tuple(int(x) for x in s.split("."))
    return t + (0,) * (4 - len(t))


@pytest.mark.parametrize("name,version", ISCC)
def test_inno_iscc_new_layouts(name, version):
    v = _vt(version)
    r = convert_bytes(load(name), name)
    assert r.format_id == "pe" and not r.warnings, r.warnings
    assert r.summary["overlay_bytes"] == 0
    n = r.data["inno_setup"]
    assert n["setup_data_version"] == version and n["unicode"] and "setup_data_layout" in n
    assert n["setup_ldr"]["revision"] == 2 and n["setup_e32"]["crc_ok"] and "header_block_unparsed" not in n
    assert n["encryption_header"]["crc_ok"] and n["encryption_header"]["use"] == "none"
    h = n["header"]
    assert (h["app_name"], h["app_version"], h["app_publisher"], h["app_copyright"]) == ("A2T Inno Sample", "1.2.3", "q0s", "(c) q0s")
    assert h["default_dir_name"] == "{autopf}\\A2TInno" and h["setup_mutex"] == "A2TInnoSetupMutex"
    assert h["close_applications_filter_excludes"] == "keep.exe" and h["seven_zip_library_name"] == ""
    assert h["architectures_install_in_64bit_mode"] == "x64compatible"
    assert ("base_filename" in h) is (v < (7, 1, 1, 0))
    assert h["privileges_required"] == "lowest" and h["privileges_required_overrides_allowed"] == ["commandline", "dialog"]  # dialog implies commandline
    assert (h["wizard_resize_percent_x"], h["wizard_resize_percent_y"]) == (110, 105)
    assert h["compression"] == ("zstd" if "zstd" in name else "lzma2")
    assert h["license_text"] == "MIT-like test license\r\n" and h["compiled_code"]["bytes"] > 0
    assert ("compiled_code_version" in h) is (v >= (7, 0, 0, 3))
    if v >= (7, 0, 0, 3):
        assert h["compiled_code_version"].startswith("7.")
    opts = set(h["options"])
    assert {"DisableStartupPrompt", "CreateAppDir", "AppendDefaultDirName"} <= opts and "EncryptionUsed" not in opts
    if v >= (6, 7, 0):  # UsePrevious* became strings ("no" from UsePreviousAppDir=no)
        assert h["use_previous_app_dir"] == "no" and h["use_previous_group"] == "yes"
        assert not any(o.startswith("UsePrevious") and o not in ("UsePreviousLanguage", "UsePreviousPrivileges") for o in opts)
        assert h["wizard_back_image_opacity"] == 50 and h["wizard_light_control_styling"] == "only_required"
        assert "WizardBevelsHidden" in opts  # a back image implies the windows11 special style (Compile.pas)
    else:
        assert "UsePreviousGroup" in opts and "UsePreviousAppDir" not in opts
    if v >= (6, 6, 0):
        assert h["wizard_dark_style"] == "dynamic" and "WizardModern" in opts and "wizard_style" not in h
    else:
        assert h["wizard_style"] == "modern"
    if v >= (6, 6, 1):
        assert h["wizard_image_opacity"] == 200
    if v >= (6, 5, 2):
        assert len(h["wizard_image_back_color"]) == 8
    cnt = h["counts"]
    assert (cnt["language"], cnt["file"], cnt["file_location"], cnt["issig_key"], cnt["registry"], cnt["run"]) == (2, 9, 3, 1, 3, 3)
    assert [(x["name"], x["language_id"]) for x in n["languages"]] == [("en", 1033), ("ru", 1049)]
    assert all(x["messages"]["crc_ok"] for x in n["languages"]) and n["languages"][0]["dialog_font"] == ("Segoe UI" if v >= (6, 6, 0) else "Tahoma")
    if v >= (6, 6, 0):
        assert n["languages"][0]["dialog_font_base_scale_height"] > 0 and "title_font" not in n["languages"][0]
    assert [(m["language"], m["value"]) for m in n["custom_messages"] if m["name"] == "Greeting"] == [("en", "Hello"), ("ru", "Привет от q0s")]
    assert n["issig_keys"][0]["public_x"].startswith("515dc7d6") and n["issig_keys"][0]["public_y"].startswith("f3c21f6b")
    assert [c["level"] for c in n["components"]] == [0, 0] and n["components"][0]["options"] == ["Fixed"]
    F = n["files"]
    assert [f["destination"] for f in F] == ["", "{app}\\MyProg.exe", "{app}\\readme.txt", "{app}\\docs\\readme_copy.txt",
                                            "{app}\\sub\\data.bin", "{app}\\x64\\MyProg.exe", "{app}\\plugins\\", "{app}\\tool.bin",
                                            "{app}\\hash.bin"]
    assert F[0]["file_type"] == "uninstaller_exe" and [f["location"] for f in F] == [-1, 0, 1, 1, 2, 0, -1, -1, -1]
    assert F[5]["check"] == "Is64BitInstallMode" and F[6]["source"] == "{src}\\plugins\\*" and F[6]["excludes"] == "*.bak"
    assert F[6]["options"] == ["RecurseSubDirsExternal"]  # external = no location; ISCC applies Excludes itself otherwise
    F = F[:6] + F[7:]
    assert F[6]["verification"] == {"type": "issig", "issig_allowed_keys": [0]}
    assert (F[6]["download_user_name"], F[6]["download_password"], F[6]["external_size"]) == ("user", "pw", 4096)
    assert F[7]["verification"] == {"type": "hash", "sha256": "2f6294f9aa09f59a574b5dcd33be54e16b39377984f3d5658cda44950fa0f8fc"}
    assert "Download" in F[6]["options"] and "IgnoreVersion" in F[7]["options"]
    reg, run = n["registry_entries"], n["run_entries"]
    assert [(x["root"], x["value_name"], x["value_type"]) for x in reg] == [("HKCU", "Path", "string"), ("HKCU", "Runs", "dword"), ("HKLM", "Big", "qword")]
    if v >= (7, 0, 0, 3):  # TSetupEntryBitness replaces the 32bit / 64bit flags
        assert F[5]["bitness"] == reg[2]["bitness"] == run[2]["bitness"] == "64bit" and F[0]["bitness"] == "current_process"
        assert "64bit" not in F[5]["options"] + reg[2]["options"] + run[2]["options"]
    else:
        assert "64bit" in F[5]["options"] and "64bit" in reg[2]["options"] and "64bit" in run[2]["options"]
    assert "LogOutput" in run[2]["options"] and run[2]["parameters"] == "/c ver"
    assert run[2].get("on_log") == ("A2TOnLog" if v >= (7, 0, 0, 1) else None)
    assert all(e["checksum_ok"] and "sha256" in e for e in n["data_entries"])
    kinds = [w["kind"] for w in n["wizard_images"]]
    assert kinds[:2] == ["wizard_image", "wizard_small_image"] and all(w["detected"] in ("bmp", "png") for w in n["wizard_images"])
    assert ("wizard_back_image" in kinds) is (v >= (6, 7, 0)) and ("wizard_image_dynamic_dark" in kinds) is (v >= (6, 6, 0))
    if v >= (6, 6, 1) and ("zstd" in name or "same_images" in name):  # identical dark small image: stored as count -1
        assert n["wizard_images_same_as_light"] == ["wizard_small_image_dynamic_dark"]
        assert "wizard_small_image_dynamic_dark" not in kinds
    else:
        assert "wizard_images_same_as_light" not in n and ("wizard_small_image_dynamic_dark" in kinds) is (v >= (6, 6, 0))
    assert [d["name"] for d in n["embedded_dlls"]] == (["decompressor.dll"] if "zstd" in name else [])
    ch = {c.source.get("inno_destination"): c for c in r.children if c.source.get("inno_destination")}
    assert ch["{app}\\sub\\data.bin"].source["sha256"] == hashlib.sha256(bytes(range(256)) * 40).hexdigest()
    assert ch["{app}\\MyProg.exe"].format_id == "pe" and ch["{app}\\MyProg.exe"].source["sha256"] == \
        hashlib.sha256(load("tiny32.dll")).hexdigest()
    md = render(r)
    for s in ("## Inno Setup [ISSigKeys]", "## Inno Setup [Files]", "https://example.invalid/a2t/tool.bin", "Привет от q0s"):
        assert s in md


def test_inno_iscc_encrypted():
    r = convert_bytes(load("inno_iscc_670_full_encrypted.exe"), "enc.exe")
    n = r.data["inno_setup"]
    assert r.format_id == "pe" and n["encryption_header"]["use"] == "full" and n["encryption_header"]["kdf_iterations"] > 0
    assert len(n["blocks"]) == 2 and all(b["encrypted"] and b["header_crc_ok"] for b in n["blocks"])
    assert n["setup_e32"]["crc_ok"] and "files" not in n and r.summary["overlay_bytes"] == 0
    assert any("Encryption=full" in w for w in r.warnings)
    r = convert_bytes(load("inno_iscc_711_files_encrypted.exe"), "enc.exe")
    n = r.data["inno_setup"]
    assert n["encryption_header"]["use"] == "files" and "Password" in n["header"]["options"]
    assert len(n["files"]) == 9 and all(e["encrypted"] and "ChunkEncrypted" in e["flags"] for e in n["data_entries"])
    assert n["files"][1]["encrypted"] and not [c for c in r.children if c.source.get("inno_destination")]
    assert any("encrypted chunks" in w for w in r.warnings) and r.summary["overlay_bytes"] == 0


def test_inno_guarded_unknown_new_version():
    """A setup data version that is newer than the transcribed ones stays guarded: no guessed record decode."""
    b = bytearray(load("inno_iscc_720.exe"))
    s0 = I.find_loader(bytes(b))["setup0_offset"]
    b[s0:s0 + 64] = b"Inno Setup Setup Data (7.3.0)".ljust(64, b"\0")
    r = convert_bytes(bytes(b), "new.exe")
    n = r.data["inno_setup"]
    assert n["setup_data_version"] == "7.3.0" and "files" not in n and "header" not in n
    assert n["header_strings"]["app_name"] == "A2T Inno Sample" and n["setup_e32"]["crc_ok"]
    assert any("outside the decoded range" in w for w in r.warnings)
    # a damaged 6.7+ header block (64-bit block header) is reported, never raises
    for cut in (s0 + 64 + 30, s0 + 64 + 60, s0 + 300):
        r = convert_bytes(load("inno_iscc_720.exe")[:cut], "cut.exe")
        assert r.format_id == "pe" and r.warnings


@pytest.mark.parametrize("method", ["lzma2", "lzma1", "zlib", "bzip2"])
def test_inno_solid_chunk_decoded_incrementally(method, monkeypatch):
    """A solid chunk is decoded once, extended as the locations ask for more (regression: Git for Windows, 9.5k files
    in one solid chunk, re-decoded the chunk per file and did not finish in 12 minutes)."""
    import bz2
    import lzma
    from a2t import budget
    payload = b"".join(hashlib.sha256(i.to_bytes(4, "little")).digest() * 7 for i in range(9000))  # ~2 MB
    if method == "lzma2":
        raw = bytes([16]) + lzma.compress(payload, format=lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "dict_size": 1 << 20}])
    elif method == "lzma1":
        props = bytes([3 + 9 * 0 + 45 * 2]) + struct.pack("<I", 1 << 20)
        raw = props + lzma.compress(payload, format=lzma.FORMAT_RAW, filters=[
            {"id": lzma.FILTER_LZMA1, "dict_size": 1 << 20, "lc": 3, "lp": 0, "pb": 2}])
    elif method == "zlib":
        raw = zlib.compress(payload)
    else:
        raw = bz2.compress(payload)
    data = b"pad!" + b"zlb\x1a" + raw
    monkeypatch.setattr(I._Chunks, "STEP", 1 << 16)
    made = []
    orig = I._Chunks._decoder
    monkeypatch.setattr(I._Chunks, "_decoder", lambda self, r: made.append(1) or orig(self, r))
    with budget.scope():
        c = I._Chunks(data, 4, method, None)
        pos = 0
        for n in [1, 100, 70000, 5, 300000, 1000000, 12345, len(payload) - 1382451]:
            ck = c.get(0, len(raw), pos + n, True, False)
            assert bytes(ck[pos:pos + n]) == payload[pos:pos + n]
            pos += n
        assert pos == len(payload) and made == [1]
        assert budget._state().inflated <= len(payload)


def test_inno_iscc_encrypted_with_password():
    """6.5+ XChaCha20: PBKDF2-SHA256 key from the password, password test, per-chunk nonces, Encryption=full blocks."""
    from a2t.core import Options
    plain = convert_bytes(load("inno_iscc_670.exe"), "p.exe")
    want = sorted((c.source["inno_destination"], c.source["sha256"]) for c in plain.children if c.source.get("inno_destination"))
    for name in ("inno_iscc_670_full_encrypted.exe", "inno_iscc_711_files_encrypted.exe"):
        r = convert_bytes(load(name), name, Options(passwords=("nope", "a2t-test")))
        n = r.data["inno_setup"]
        assert not r.warnings, r.warnings
        assert n["encryption_header"]["password"] == "ok" and len(n["files"]) == 9
        assert all(e["encrypted"] and e["decrypted"] and e["checksum_ok"] for e in n["data_entries"])
        got = sorted((c.source["inno_destination"], c.source["sha256"]) for c in r.children if c.source.get("inno_destination"))
        assert got == want
        if "full" in name:
            assert all(b.get("decrypted") for b in n["blocks"]) and n["header"]["app_name"] == "A2T Inno Sample"
        r = convert_bytes(load(name), name, Options(passwords=("wrong",)))
        assert r.data["inno_setup"]["encryption_header"]["password"] == "wrong"
        assert any("1 password(s) tried, none passed" in w for w in r.warnings)


def test_chacha_vectors():
    import os
    from a2t import chacha
    # draft-irtf-cfrg-xchacha-03 2.2.1 HChaCha20 test vector
    k = bytes(range(32))
    assert chacha.hchacha20(k, bytes.fromhex("000000090000004a0000000031415927")).hex() == \
        "82413b4227b27bfed30e42508a877d73a0f9e4d58a74a853c12ec41326d3ecdc"
    # RFC 8439 2.3.2 block function (counter 1, nonce 000000090000004a00000000): original layout = counter words
    # 12..13 = 1, 0x09000000 then nonce 0x4a000000, 0
    old = os.environ.get("A2T_PURE_CHACHA")
    os.environ["A2T_PURE_CHACHA"] = "1"
    try:
        c = chacha.ChaCha20(k, bytes.fromhex("0000004a00000000"), counter=1 | 0x09000000 << 32)
        assert c.crypt(bytes(16)).hex() == "10f1e7e4d13b5915500fdd1fa32071c4"
        pure = chacha.xchacha20(bytes(range(0x80, 0xA0)), bytes(range(0x40, 0x58)))
        a = pure.crypt(bytes(100)) + pure.crypt(bytes(1000))
    finally:
        if old is None:
            os.environ.pop("A2T_PURE_CHACHA")
        else:
            os.environ["A2T_PURE_CHACHA"] = old
    other = chacha.xchacha20(bytes(range(0x80, 0xA0)), bytes(range(0x40, 0x58)))
    assert other.crypt(bytes(1100)) == a  # fast backend (if installed) == pure, and the stream continues across calls


def test_inno_iscc_643_encrypted_with_password():
    """6.4.x XChaCha20: KDF salt / iterations / base nonce + password test live in the setup header (no 6.5 encryption
    header); ISCC 6.4.3 build, solid LZMA2 + a stored encrypted chunk."""
    import hashlib
    from a2t.core import Options
    data = load("inno_iscc_643_files_encrypted.exe")
    r = convert_bytes(data, "e.exe", Options(passwords=("a2t-test",)))
    n = r.data["inno_setup"]
    assert not r.warnings, r.warnings
    assert n["setup_data_version_id"] == "Inno Setup Setup Data (6.4.3)" and n["header"]["password"] == "ok"
    assert len(n["data_entries"]) == 4
    assert all(e["encrypted"] and e["decrypted"] and e["checksum_ok"] for e in n["data_entries"])
    got = {c.source["inno_destination"]: c.source["sha256"] for c in r.children if c.source.get("inno_destination")}
    assert got[r"{app}\license.txt"] == hashlib.sha256(b"MIT-like test license\r\n").hexdigest()
    assert len(got) == 4
    md = "\n".join(t for _h, t in r.markdown_sections)
    assert "files (password ok)" in md and "a2t-test" not in md and "a2t-test" not in str(r.data)
    for pw, state, why in (((), "not given", "use --password"), (("nope",), "wrong", "none of the given passwords")):
        r = convert_bytes(data, "e.exe", Options(passwords=pw))
        assert r.data["inno_setup"]["header"]["password"] == state
        assert any("4 file location(s) are in encrypted chunks" in w and why in w for w in r.warnings), r.warnings
        assert not any(c.source.get("inno_destination") for c in r.children)


@pytest.mark.parametrize("name,ver", [("inno_iscc_553_arc4.exe", "Inno Setup Setup Data (5.5.0)"),
                                      ("inno_iscc_558u_arc4.exe", "Inno Setup Setup Data (5.5.7) (u)"),
                                      ("inno_iscc_622_arc4.exe", "Inno Setup Setup Data (6.1.0) (u)")])
def test_inno_arc4_encrypted_with_password(name, ver):
    """4.2 - 6.3 encryption: SHA-1("PasswordCheckHash" + salt + password) check, per-chunk 8-byte salt, ARC4 key =
    SHA-1(salt + password) with 1000 keystream bytes dropped; ANSI (5.5.3) and Unicode (UTF-16LE password) setups,
    solid and non-solid, a stored encrypted chunk (ISCC builds with Inno's ISCrypt.dll)."""
    import hashlib
    from a2t.core import Options
    data = load(name)
    r = convert_bytes(data, name, Options(passwords=("wrong", "a2t-test")))
    n = r.data["inno_setup"]
    assert not r.warnings, r.warnings
    assert n["setup_data_version_id"] == ver and n["header"]["password"] == "ok"
    assert len(n["data_entries"]) == 4 and all(e["decrypted"] and e["checksum_ok"] for e in n["data_entries"])
    got = {c.source["inno_destination"]: c.source["sha256"] for c in r.children if c.source.get("inno_destination")}
    assert got[r"{app}\license.txt"] == hashlib.sha256(b"MIT-like test license\r\n").hexdigest() and len(got) == 4
    assert r.summary["overlay_bytes"] == 0
    r = convert_bytes(data, name, Options(passwords=("wrong",)))
    assert r.data["inno_setup"]["header"]["password"] == "wrong" and r.summary["overlay_bytes"] == 0
    assert any("none of the given passwords" in w for w in r.warnings)


def test_arc4_vectors(monkeypatch):
    from a2t import arc4
    for pure in ("", "1"):
        monkeypatch.setenv("A2T_PURE_ARC4", pure) if pure else monkeypatch.delenv("A2T_PURE_ARC4", raising=False)
        c = arc4.ARC4(bytes([1, 2, 3, 4, 5]))  # RFC 6229, 40-bit key, offsets 0 and 1008
        assert c.crypt(bytes(8)).hex() + c.crypt(bytes(8)).hex() == "b2396305f03dc027ccc3524a0a1118a8"
        c.discard(1008 - 16)
        assert c.crypt(bytes(16)).hex() == "45129048e6a0ed0b56b490338f078da5"


@pytest.mark.parametrize("stem,slices,sig", [("inno_span_643", ["-1a.bin", "-1b.bin"], "idska32"),
                                             ("inno_span_711", ["-1.bin", "-2.bin"], "idskb32")])
def test_inno_disk_spanning_slices(stem, slices, sig, tmp_path):
    """DiskSpanning=yes: setup-1 lives in <setup>-N[x].bin next to the exe; the solid chunk crosses into slice 2."""
    import shutil
    from a2t.core import Options
    exe = os.path.join(SAMPLES, "exe", stem + ".exe")
    data = open(exe, "rb").read()
    r = convert_bytes(data, exe, Options())
    n = r.data["inno_setup"]
    assert not r.warnings, r.warnings
    assert [d["file"] for d in n["disk_slices"]] == [stem + s for s in slices]
    assert all(d["signature"] == sig for d in n["disk_slices"])
    assert any(e["first_slice"] == 0 and e["last_slice"] == 1 for e in n["data_entries"])
    assert all(e["checksum_ok"] for e in n["data_entries"]) and r.summary["overlay_bytes"] == 0
    got = {c.source["inno_destination"] for c in r.children if c.source.get("inno_destination")}
    assert got == {r"{app}\small.txt", r"{app}\big.bin"}  # again.txt shares small.txt's location
    user = [f for f in n["files"] if f["file_type"] == "user_file"]
    assert {f["destination"] for f in user} == got | {r"{app}\copy\again.txt"} and all(f["checksum_ok"] for f in user)
    # renamed setup without its slices: one clear warning, records still decoded
    lone = tmp_path / "renamed.exe"
    lone.write_bytes(data)
    r = convert_bytes(data, str(lone), Options())
    assert len(r.warnings) == 1 and "DiskSpanning" in r.warnings[0] and "renamed" + slices[0] in r.warnings[0]
    assert len(r.data["inno_setup"]["files"]) == 4
    # slices found under the header's BaseFilename (6.4.3) or the exe's own name, case-insensitively
    shutil.copyfile(exe, tmp_path / "Setup.EXE")
    for s in slices:
        shutil.copyfile(os.path.join(SAMPLES, "exe", stem + s), tmp_path / ("SETUP" + s.upper()))
    r = convert_bytes(data, str(tmp_path / "Setup.EXE"), Options())
    assert not r.warnings and all(e["checksum_ok"] for e in r.data["inno_setup"]["data_entries"])


def test_inno_slice_names():
    assert I.slice_filename("setup", 0, 1) == "setup-1.bin" and I.slice_filename("setup", 4, 1) == "setup-5.bin"
    assert [I.slice_filename("s", i, 3) for i in range(4)] == ["s-1a.bin", "s-1b.bin", "s-1c.bin", "s-2a.bin"]


@pytest.mark.parametrize("name,ver,ldr", [("inno_iscc_426.exe", "4.2.6", "4.1.6"), ("inno_iscc_504.exe", "5.0.4", "4.1.6"),
                                          ("inno_iscc_5113.exe", "5.1.13", "5.1.5"), ("inno_iscc_523.exe", "5.2.3", "5.1.5")])
def test_inno_pre55_layouts(name, ver, ldr):
    """Inno Setup 4.2 - 5.2 (ANSI) record layouts: texts and [Code] earlier in the header, no disable-page enums /
    display size, fewer option flags, 1-byte data-entry flags before 5.1.13 (SolidBreak), no verb before 5.1.13,
    4.1.8-5.1.x CALL filter (operand relative to the end of the 5-byte instruction), revision-less loader table
    (4.1.6), pre-5.0 uninstaller file entry. ISCC builds, cross-checked against innoextract."""
    import hashlib
    r = convert_bytes(load(name), name)
    assert r.format_id == "pe" and not r.warnings, r.warnings
    n = r.data["inno_setup"]
    assert n["setup_data_version"] == ver and n["setup_ldr"]["loader_version"] == ldr and n["unicode"] is False
    assert n["setup_ldr"]["crc_ok"] and n["setup_e32"]["crc_ok"] and "header_block_unparsed" not in n
    h = n["header"]
    assert (h["app_name"], h["app_publisher"], h["default_dir_name"]) == (f"A2T Inno {ver}", "q0s", "{pf}\\A2TOld")
    assert h["compression"] == "lzma1" and h["implied_options"] == ["AllowNetworkDrive"]
    assert [c["name"] for c in n["components"]] == ["main", "extra"] and [t["name"] for t in n["tasks"]] == ["desktopicon"]
    assert n["registry_entries"][0]["subkey"] == "Software\\A2T" and n["ini_entries"][0]["value"] == ver
    assert [i["name"] for i in n["icons"]] == ["{group}\\A2T", "{userdesktop}\\A2T"]
    # Flags: isreadme -> a ShellExec post-install run entry; nowait is the Wait enum, not a flag
    rd, run = n["run_entries"]
    assert rd["filename"] == "{app}\\readme.txt" and {"ShellExec", "PostInstall", "SkipIfSilent"} <= set(rd["options"])
    assert run["filename"] == "{app}\\MyProg.exe" and run["wait"] == "no_wait" and run["description"] == "Run"
    assert {"PostInstall", "SkipIfSilent"} <= set(run["options"]) and "ShellExec" not in run["options"]
    user = [f for f in n["files"] if f.get("file_type") == "user_file"]
    assert [f["destination"] for f in user] == ["{app}\\MyProg.exe", "{app}\\readme.txt", "{app}\\sub\\data.bin",
                                                "{app}\\license.txt"]
    assert all(e["checksum_ok"] for e in n["data_entries"])
    assert any("CallInstructionOptimized" in e["flags"] for e in n["data_entries"])  # MyProg.exe went through the filter
    got = {c.source["inno_destination"]: c.source["sha256"] for c in r.children if c.source.get("inno_destination")}
    assert got[r"{app}\license.txt"] == hashlib.sha256(b"MIT-like test license\r\n").hexdigest()
    if ver == "4.2.6":
        assert "$inno/uninstaller.exe" in got  # the uninstaller is a file entry without a destination before 5.0
    assert r.summary["overlay_bytes"] == 0


def test_inno_old_call_filter_roundtrip():
    """4.1.8 - 5.1.x transform: every E8 / E9 operand (also unaligned / truncated at the end) += next-instruction offset."""
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
    import gen_inno_samples as G
    rnd = random.Random(11)
    for n in (1, 3, 6, 100, 70000):
        b = bytes(rnd.choice((0xE8, 0xE9, 0x00, 0xFF, rnd.randrange(256))) for _ in range(n))
        assert I.unfilter_calls(G.encode_calls_4108(b), False, old4108=True) == b
    assert G.encode_calls_4108(bytes.fromhex("90e800000000")) == bytes.fromhex("90e806000000")
