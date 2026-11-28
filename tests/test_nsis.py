"""NSIS installers (src/a2t/formats/nsis.py via the PE converter). Samples: tools/gen_nsis_samples.py (real makensis
3.11 builds); 7-Zip cross-check: tools/crosscheck_nsis.py."""
import bz2
import os
import random
import struct

import pytest

from conftest import SAMPLES
from a2t.markdown import render
from a2t.nsis_bzip2 import NsisBzip2Error, decompress as nsis_bz2
from a2t.registry import convert_bytes

FILES = {"$INSTDIR\\readme.txt": b"q0s sample readme\r\nline 2\r\n",
         "$INSTDIR\\data\\data.csv": b"item,price\nq0editor,0\nq0player,0\n"}


def load(name):
    with open(os.path.join(SAMPLES, "exe", name), "rb") as f:
        return f.read()


@pytest.mark.parametrize("name,method,solid,charset", [
    ("nsis_lzma_solid.exe", "lzma", True, "Unicode (UTF-16LE)"),
    ("nsis_zlib_ansi.exe", "zlib", False, "ANSI"),
    ("nsis_bzip2.exe", "bzip2", False, "Unicode (UTF-16LE)"),
])
def test_nsis_samples(name, method, solid, charset):
    b = load(name)
    r = convert_bytes(b, name)
    assert r.format_id == "pe" and not r.warnings, r.warnings
    n = r.data["nsis"]
    assert (n["compression"]["method"], n["compression"]["solid"], n["character_set"]) == (method, solid, charset)
    assert n["crc32"]["ok"] and n["installer_kind"] == "installer" and n["version_guess"].startswith("NSIS 3")
    assert r.summary["overlay_bytes"] == 0 and "overlay" not in r.data
    assert r.summary["nsis_installer"]["files"] == 5 and r.summary["nsis_installer"]["install_dir"] == "$PROGRAMFILES\\q0s Sample"
    h = n["header"]
    assert h["install_dir_reg"] == {"root": "HKLM", "key": "Software\\q0s\\Sample", "value": "InstallDir"}
    assert [t["name"] for t in h["install_types"]] == ["Full", "Minimal"] and list(h["callbacks"]) == [".onInit"]
    assert [p["type"] for p in n["pages"]] == ["license", "components", "directory", "instfiles", "completed"]
    s0, s1 = n["sections"]
    assert (s0["name_text"], s0["install_types"], "read_only" in s0["flags_decoded"]) == ("Core files", [0, 1], True)
    assert (s1["name_text"], s1["install_types"]) == ("Data", [0])
    paths = [f["target_path"] for f in n["files"]]
    assert paths == ["$INSTDIR\\readme.txt", "$INSTDIR\\config.json", "$INSTDIR\\docs\\notes.md", "$INSTDIR\\data\\data.csv",
                     "$PLUGINSDIR\\System.dll"]
    for f in n["files"]:
        ch = r.children[f["child"]]
        assert ch.source["nsis_target_path"] == f["target_path"]
        if f["target_path"] in FILES:
            assert ch.data["text"].encode() == FILES[f["target_path"]].decode().encode()
    assert [r.children[f["child"]].format_id for f in n["files"]] == ["generic", "json", "generic", "csv", "pe"]
    assert n["files"][0]["time"] == "2026-01-01T00:00:00Z" and n["files"][0]["section"] == 0
    # uninstaller rebuilt exactly like exehead: its own CRC32 (over the patched stub + data) verifies
    u, = n["uninstallers"]
    assert u["target_path"] == "$INSTDIR\\uninstall.exe" and u["icon_patches"] == 2
    uc = r.children[u["child"]]
    un = uc.data["nsis"]
    assert un["installer_kind"] == "uninstaller" and un["crc32"]["ok"] and uc.summary["nsis_installer"]["kind"] == "uninstaller"
    assert [p["type"] for p in un["pages"]] == ["uninstConfirm", "instfiles", "completed"]
    assert "DeleteRegKey HKLM \"Software\\q0s\\Sample\"" in "\n".join(un["script"])
    sc = "\n".join(n["script"])
    for line in ('Section "Core files"', 'SetOutPath "$INSTDIR\\docs"', 'File "notes.md"',
                 'WriteRegStr HKLM "Software\\q0s\\Sample" "InstallDir" "$INSTDIR"',
                 'WriteRegDWORD HKCU "Software\\q0s\\Sample" "Runs" "5"', 'WriteRegBin HKCU "Software\\q0s\\Sample" "Blob" 0A0B0C0D',
                 'CreateShortCut "$SMPROGRAMS\\q0s\\Readme.lnk" "$INSTDIR\\readme.txt"', 'StrCpy $_0_ "$(LSTR_37) $\\"quoted$\\" 100%"',
                 'StrCmp "$0" "1" label_19 0', "  label_19:", 'System::Call', 'Push "kernel32::GetTickCount()i.r1"',
                 "Function .onInit", 'StrCpy $1 "$APPDATA\\q0s"', 'ReadRegStr $R0 HKLM "Software\\q0s\\Sample" "InstallDir"',
                 'WriteUninstaller "$INSTDIR\\uninstall.exe"', "SectionEnd", "FunctionEnd"):
        assert line in sc, line
    langs = {L["lang_id"]: {s["id"]: s for s in L["strings"]} for L in n["language_tables"]}
    assert set(langs) == {1033, 1049}
    assert langs[1049][37]["text"] == "Привет от q0s" and langs[1033][37]["text"] == "Hello from q0s"
    assert langs[1033][2]["name"] == "^Name" and langs[1033][2]["text"] == "q0s Sample App"
    lic = langs[1033][41]
    assert lic["license_data"] and lic["text"] == "q0s sample readme\r\nline 2\r\n"
    assert lic["license_format"] == ("text" if charset == "ANSI" else "text (unicode)")
    assert "header_unparsed" not in n and not n["unreferenced_items"]
    refs = [d["referenced_by"] for d in n["data_items"]]
    assert all(refs) and any("uninstaller data" in x[0] for x in refs)
    md = render(r)
    assert "NSIS installer" in md and "NSIS script" in md and "Привет от q0s" in md and "$INSTDIR\\docs\\notes.md" in md


def test_nsis_damaged():
    b = load("nsis_lzma_solid.exe")
    off = b.index(b"\xef\xbe\xad\xdeNullsoftInst") - 4
    bad = bytearray(b)
    bad[off + 5000] ^= 0x55  # inside the solid stream: CRC mismatch (data may or may not still decode)
    r = convert_bytes(bytes(bad), "bad.exe")
    assert any("CRC32 mismatch" in w for w in r.warnings)
    r = convert_bytes(b[:off + 3000], "cut.exe")  # solid stream cut: header still decodes, later items missing
    assert any("truncated" in w for w in r.warnings)
    bad = bytearray(b)
    bad[off + 8] ^= 0xFF  # not NullsoftInst any more -> plain overlay
    r = convert_bytes(bytes(bad), "nomagic.exe")
    assert "nsis" not in r.data and r.data["overlay"]["length"] > 10000
    for name in ("nsis_zlib_ansi.exe", "nsis_bzip2.exe"):
        b = load(name)
        off = b.index(b"\xef\xbe\xad\xdeNullsoftInst") - 4
        for cut in range(off, len(b), 997):
            convert_bytes(b[:cut], "t.exe")
        rnd = random.Random(3)
        for _ in range(25):
            bad = bytearray(b)
            for _k in range(4):
                bad[rnd.randrange(off + 28, len(b))] = rnd.randrange(256)
            convert_bytes(bytes(bad), "f.exe")


def test_nsis_bzip2_block_decoder_matches_bz2():
    rnd = random.Random(5)
    for n in (0, 1, 7, 300, 5000, 120000):
        x = bytes(rnd.choice(b"aab\x00\xff") for _ in range(n)) + bytes(rnd.getrandbits(8) for _ in range(n // 3)) + b"z" * n
        out, eos, _ = nsis_bz2(bz2.compress(x, 9), standard=True)
        assert out == x and eos
    with pytest.raises(NsisBzip2Error):
        nsis_bz2(b"\x31\x00\x00\x01\xff\xff", 10)
    assert nsis_bz2(b"\x17")[0] == b""


def test_nsis_amd64_header_layout():
    # amd64-unicode stubs store the block table with pointer-sized offsets (12-byte entries, 332-byte header)
    from a2t.formats import nsis as N
    h = bytearray(332 + 64)
    struct.pack_into("<I", h, 0, 0)
    for i in range(8):
        struct.pack_into("<qI", h, 4 + 12 * i, 332 if i < 7 else 0, 0)
    assert N.block_size(bytes(h)) == 12
    h2 = bytearray(300 + 64)
    for i in range(8):
        struct.pack_into("<iI", h2, 4 + 8 * i, 300 if i < 7 else 0, 0)
    assert N.block_size(bytes(h2)) == 8
