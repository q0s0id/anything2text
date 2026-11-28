import json
import os
import struct

from conftest import SAMPLES
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_bytes, pick

D = os.path.join(SAMPLES, "exe")


def load(name, sub="exe"):
    with open(os.path.join(SAMPLES, sub, name), "rb") as f:
        return f.read()


def test_elf_executable():
    data = load("hello.elf")
    rep = convert_bytes(data, "hello.elf", Options())
    assert rep.format_id == "elf"
    s = rep.summary
    assert s["class"] == "ELF64" and s["endianness"] == "little-endian" and s["machine"] == "x86-64"
    assert s["interpreter"].startswith("/lib") and s["needed"] == ["liba2t.so.1", "libc.so.6"]
    assert s["runpath"] == ["$ORIGIN/lib"] and len(s["build_id"]) == 40
    assert any(n.get("abi_tag") for n in rep.data["notes"])
    assert any("GCC" in c for c in s["comment"])
    names = {x["name"] for x in rep.data["sections"]}
    assert {".text", ".dynsym", ".dynamic", ".interp", ".shstrtab"} <= names
    dyn = {x["name"]: x for x in rep.data["symbols"][".dynsym"]}
    assert dyn["a2t_add"]["section"] == "UND" and dyn["a2t_add"]["bind"] == "GLOBAL"
    main = next(x for x in rep.data["symbols"][".symtab"] if x["name"] == "main")
    assert main["type"] == "FUNC" and main["section"] != "UND"
    text = next(x for x in rep.data["sections"] if x["name"] == ".text")
    assert "sha256" in text and "base64" not in json.dumps(text)
    # every non-section byte is an unparsed blob
    assert all(b.label in ("zero padding", "bytes outside ELF headers/sections") for b in rep.unparsed)
    assert "Symbols .dynsym" in render(rep, Options())


def test_elf_shared_object():
    rep = convert_bytes(load("liba2t.so"), "liba2t.so", Options())
    assert rep.summary["soname"] == "liba2t.so.1" and rep.summary["interpreter"] is None
    dyn = {x["name"]: x for x in rep.data["symbols"][".dynsym"]}
    assert dyn["a2t_counter"]["type"] == "OBJECT" and dyn["a2t_add"]["type"] == "FUNC"


def _be_elf32():
    """Minimal big-endian ELF32 (MIPS REL) with .comment, .note and .shstrtab."""
    shstr = b"\0.shstrtab\0.comment\0.note.gnu.build-id\0"
    comment = b"\0toolchain one\0toolchain two\0"
    note = struct.pack(">III", 4, 4, 3) + b"GNU\0" + b"\xde\xad\xbe\xef"
    body = shstr + comment + note
    hsz = 52
    shoff = hsz + len(body)
    shoff += (-shoff) % 4
    off_shstr, off_com, off_note = hsz, hsz + len(shstr), hsz + len(shstr) + len(comment)
    hdr = b"\x7fELF" + bytes([1, 2, 1, 0]) + b"\0" * 8
    hdr += struct.pack(">HHIIIIIHHHHHH", 1, 8, 1, 0, 0, shoff, 0, 52, 0, 0, 40, 4, 1)
    sh = b"\0" * 40
    sh += struct.pack(">IIIIIIIIII", 1, 3, 0, 0, off_shstr, len(shstr), 0, 0, 1, 0)
    sh += struct.pack(">IIIIIIIIII", 11, 1, 0x30, 0, off_com, len(comment), 0, 0, 1, 1)
    sh += struct.pack(">IIIIIIIIII", 20, 7, 2, 0, off_note, len(note), 0, 0, 4, 0)
    out = hdr + body
    return out + b"\0" * (shoff - len(out)) + sh


def test_elf32_big_endian_and_truncated():
    data = _be_elf32()
    rep = convert_bytes(data, "x.o", Options())
    assert rep.format_id == "elf"
    assert rep.summary["class"] == "ELF32" and rep.summary["endianness"] == "big-endian" and rep.summary["machine"] == "MIPS"
    assert rep.summary["comment"] == ["toolchain one", "toolchain two"]
    assert rep.summary["build_id"] == "deadbeef"
    assert [s["name"] for s in rep.data["sections"]] == ["", ".shstrtab", ".comment", ".note.gnu.build-id"]
    # truncated: section table cut off
    rep = convert_bytes(data[:-50], "x.o", Options())
    assert rep.format_id == "elf" and any("runs past the end" in w for w in rep.warnings)
    rep = convert_bytes(load("hello.elf")[:40], "x", Options())
    assert rep.format_id == "elf" and any("inside the ELF header" in w for w in rep.warnings)
    cut = load("hello.elf")[:5000]
    rep = convert_bytes(cut, "x", Options())
    assert rep.format_id == "elf" and rep.warnings and not rep.errors


def test_pe32plus_exe():
    data = load("tiny64.exe")
    rep = convert_bytes(data, "tiny64.exe", Options())
    assert rep.format_id == "pe" and not rep.errors
    s = rep.summary
    assert s["format"] == "PE32+" and s["machine"] == "AMD64" and s["kind"] == "EXE" and s["subsystem"] == "WINDOWS_CUI"
    assert s["imports"] == {"KERNEL32.dll": 3, "msvcrt.dll": 1}
    k32 = rep.data["imports"][0]["functions"]
    assert k32[0]["name"] == "ExitProcess" and k32[2] == {"ordinal": 0x2A}
    assert s["pdb"] == "C:\\build\\a2t\\tiny64.pdb"
    cv = rep.data["debug"][0]["codeview"]
    assert cv["guid"] == "03020100-0504-0706-0809-0A0B0C0D0E0F" and cv["age"] == 3
    assert s["version_strings"]["FileVersion"] == "1.2.3.4" and s["version_strings"]["CompanyName"] == "q0id"
    assert rep.data["resources"]["version_info"]["tree"]["fixed"]["file_version"] == "1.2.3.4"
    assert "q0id.a2t.tiny" in rep.data["resources"]["manifest"]
    types = [e.get("type") or e.get("name") for e in rep.data["resources"]["tree"]]
    assert types == ["A2TDATA", "RCDATA", "VERSION", "MANIFEST"]
    assert rep.data["rich_header"]["checksum_ok"] and len(rep.data["rich_header"]["entries"]) == 3
    assert s["checksum_ok"] and rep.data["optional_header"]["checksum"] == rep.data["optional_header"]["checksum_computed"] != 0
    assert len(rep.data["optional_header"]["data_directories"]) == 16
    assert "cannot be run in DOS mode" in rep.data["dos_stub"]["message"]
    fmts = [c.format_id for c in rep.children]
    assert fmts == ["png", "zip"]  # RCDATA PNG + overlay ZIP
    assert rep.data["overlay"]["child_format"] == "zip"
    assert all(b.label == "zero padding" for b in rep.unparsed)
    assert "Imports" in render(rep, Options())


def test_pe32_dll_exports():
    rep = convert_bytes(load("tiny32.dll"), "tiny32.dll", Options())
    assert rep.format_id == "pe" and rep.summary["format"] == "PE32" and rep.summary["kind"] == "DLL"
    ex = rep.data["exports"]
    assert ex["name"] == "tiny32.dll" and [f["names"] for f in ex["functions"]] == [["a2t_add"], ["a2t_zero"], ["a2t_forward"]]
    assert ex["functions"][2]["forwarder"] == "KERNEL32.GetTickCount"
    assert rep.data["imports"][0]["functions"][1] == {"ordinal": 17}
    assert rep.data["base_relocations"] == {"blocks": 1, "entries": 2}


def test_pe_damaged():
    data = load("tiny64.exe")
    rep = convert_bytes(data[:700], "t.exe", Options())  # cut inside the section data
    assert rep.format_id == "pe" and not rep.errors and any("past the end" in w for w in rep.warnings)
    rep = convert_bytes(data[:300], "t.exe", Options())  # cut inside the optional header
    assert rep.format_id == "pe" and rep.summary["valid_pe"] is False
    bad = bytearray(data)
    bad[0x80] ^= 0xFF  # Rich header tampered
    rep = convert_bytes(bytes(bad), "t.exe", Options())
    assert any("Rich header" in w for w in rep.warnings) or "error" in rep.data["rich_header"]
    dos = b"MZ" + b"\0" * 62 + b"plain dos"
    rep = convert_bytes(dos, "old.exe", Options())
    assert rep.format_id == "pe" and rep.summary["kind"] == "DOS MZ"


def test_qir_appended_to_pe_still_qir():
    exe = load("tiny64.exe")
    tiny = exe[:-165]  # strip the zip overlay
    bundle = load("app.qir", "qvm")
    data = tiny + bundle
    assert pick(data, "q0player.exe").id == "qir"
    rep = convert_bytes(data, "q0player.exe", Options())
    assert rep.format_id == "qir" and rep.data["valid_for_q0qir"]
    assert rep.data["prefix"]["length"] == len(tiny)
    # the PE converter (forced) reports the bundle as an overlay child
    rep = convert_bytes(data, "q0player.exe", Options(), forced="pe")
    assert rep.data["overlay"]["offset"] == len(tiny) and rep.data["overlay"]["child_format"] == "qir"
    # the crate's own exe sample is detected without forcing, too
    assert pick(load("exe.qir", "qvm"), "q0player.exe").id == "qir"


def test_detection_does_not_steal():
    for root, _, files in os.walk(SAMPLES):
        for f in files:
            p = os.path.join(root, f)
            if os.path.dirname(p) in (D, os.path.join(SAMPLES, "sqlite"), os.path.join(SAMPLES, "pspbin", "game")):  # real ELF there
                continue
            with open(p, "rb") as fh:
                assert pick(fh.read(), p).id not in ("elf", "pe", "sqlite"), p
    assert pick(b"MZ is a text file" + b"x" * 100, "readme.txt").id != "pe"
    assert pick(b"\x7fELF", "a").id == "elf"


def test_wix_burn_bundle_containers_manifest_and_payload_names():
    # tools/gen_burn_sample.py: tiny64.exe + .wixburn section + UX / attached cabinets around a placeholder signature
    b = load("burn_bundle.exe")
    r = convert_bytes(b, "burn_bundle.exe")
    assert r.format_id == "pe" and not r.warnings
    assert r.summary["wix_burn_bundle"] == {"name": "q0s Sample Bundle", "version": "1.2.3.0", "containers": 2, "packages": 2}
    wb = r.data["wix_burn"]
    assert wb["bundle_id"] == "{A2A2A2A2-0B0B-4C4C-8D8D-123456789ABC}" and wb["container_format"] == "cabinet"
    assert wb["stub_size"] == 4608 and wb["original_signature"]["size"] == 64
    c0, c1 = wb["containers"]
    assert (c0["offset"], c0["kind"]) == (4608, "UX container")
    assert c1["offset"] == wb["original_signature"]["offset"] + 64 and b[c1["offset"]:c1["offset"] + 4] == b"MSCF"
    ux, att = r.children[c0["child"]], r.children[c1["child"]]
    names = [(f["name"], f.get("burn_file_path"), f["detected"]) for f in att.data["files"]]
    assert names == [("a0", "sample.msi", "msi"), ("a1", "docs\\readme.txt", "generic"), ("a2", "data\\prices.csv", "csv")]
    assert att.children[0].summary["product"] == "q0s Sample Product"
    assert ux.data["files"][0]["burn_file_path"] == "(Burn manifest)" and ux.data["files"][1]["burn_file_path"] == "q0sBA.txt"
    m = wb["manifest"]
    pk = {p["id"]: p for p in m["packages"]}
    assert pk["SampleMsi"]["product_code"] == "{11111111-2222-3333-4444-555555555555}" and pk["SampleMsi"]["payloads"] == ["sample.msi"]
    pay = {p["id"]: p for p in m["payloads"]}
    assert pay["web"]["download_url"].endswith("extra.msi") and pay["sample.msi"]["packages"] == ["SampleMsi"]
    assert m["registration"]["ProviderKey"] == "q0s.sample" and m["variables"] == 1
    assert r.summary["overlay_bytes"] == 0 and "overlay" not in r.data
    md = render(r)
    assert "WiX Burn bundle" in md and "q0s Sample Bundle" in md and "sample.msi" in md


def test_wix_burn_damaged():
    b = load("burn_bundle.exe")
    r = convert_bytes(b[:-1500], "cut.exe")  # attached container cut short
    assert any("container 1 truncated" in w for w in r.warnings) and r.data["wix_burn"]["containers"][1]["size"] < 2909
    bad = bytearray(b)
    i = bad.index(struct.pack("<I", 0x00F14300))
    bad[i] ^= 0xFF
    r = convert_bytes(bytes(bad), "bad.exe")
    assert "wix_burn" not in r.data and any(".wixburn section present" in w for w in r.warnings)
    assert r.data["overlay"]["length"] > 3000  # everything after the image kept as overlay
    for cut in range(4096, len(b), 333):
        convert_bytes(b[:cut], "t.exe")
