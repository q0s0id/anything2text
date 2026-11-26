"""PSP .BIN pieces: UMD_DATA.BIN, savedata DATA.BIN/SECURE.BIN paired with PARAM.SFO, plain-ELF and ~PSP EBOOT.BIN, PSAR."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from a2t.registry import convert_bytes, convert_file  # noqa: E402
import gen_pspbin_samples as G  # noqa: E402

S = os.path.join(ROOT, "tests", "samples", "pspbin")
SAVE = os.path.join(S, "SAVEDATA", "ULUS12345SAVE00")


def test_samples_reproducible():
    for n, b in G.files().items():
        assert open(os.path.join(S, n), "rb").read() == b, n


def test_umd_data():
    r = convert_file(os.path.join(S, "UMD_DATA.BIN"))
    assert r.format_id == "psp_umd_data" and r.summary == {"disc_id": "ULUS-10041", "disc_number": "0001", "content_type": "G", "region": "USA"}
    assert convert_bytes(b"ULUS-10041|0123456789ABCDEF|0001|G", "anything.bin").format_id == "psp_umd_data"


def test_savedata_pairing():
    r = convert_file(os.path.join(SAVE, "DATA.BIN"))
    assert r.format_id == "psp_savedata_file" and not r.errors
    sd = r.data["psp_savedata"]
    assert sd["encrypted"] and sd["param_sfo"] == "PARAM.SFO" and sd["file_list_entry"]["hash"] == bytes(range(16)).hex()
    assert sd["savedata"]["savedata_directory"] == "ULUS12345SAVE00" and r.summary["title"] == "A2T Save Game"
    assert r.unparsed and r.unparsed[0].data == open(os.path.join(SAVE, "DATA.BIN"), "rb").read()
    s = convert_file(os.path.join(SAVE, "SECURE.BIN"))
    assert s.format_id == "psp_savedata_file" and s.data["psp_savedata"]["file_list_entry"]["index"] == 1
    p = convert_file(os.path.join(SAVE, "PLAIN.BIN"))
    assert not p.data["psp_savedata"]["encrypted"] and any("unencrypted" in w for w in p.warnings)
    # without a sibling PARAM.SFO the same bytes are just an unknown binary
    assert convert_bytes(open(os.path.join(SAVE, "DATA.BIN"), "rb").read(), "/nonexistent/DATA.BIN").format_id == "generic"


def test_eboot_variants_and_psar():
    e = convert_file(os.path.join(S, "game", "EBOOT.BIN"))
    assert e.format_id == "elf" and e.summary["psp_module"] == "a2t_eboot" and e.data["psp"]["machine"] == "MIPS (Allegrex)"
    x = convert_file(os.path.join(S, "enc", "EBOOT.BIN"))
    assert x.format_id == "psp-prx" and x.summary["encrypted"] and x.summary["modname"] == "A2TEboot"
    p = convert_file(os.path.join(S, "DATA.PSAR"))
    assert p.format_id == "psp_update_psar" and p.summary["version"] == 1
