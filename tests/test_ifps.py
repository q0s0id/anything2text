"""Pascal Script bytecode (IFPS): Inno Setup [Code] compiled by ISCC 6.4.3 (Unicode, build 23) and 5.5.3 (ANSI,
build 22) from the same script (tools/gen_ifps_samples.py)."""
import os
import struct

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.registry import convert_bytes
from a2t.formats import ifps as P


def load(n):
    return open(os.path.join(SAMPLES, "ifps", n), "rb").read()


def conv(n, data=None):
    return convert_bytes(load(n) if data is None else data, n, Options())


@pytest.mark.parametrize("name,build", [("inno_643_code.ifps", 23), ("inno_553_ansi_code.ifps", 22)])
def test_ifps_inno_code(name, build):
    r = conv(name)
    assert r.format_id == "ifps" and not r.warnings and not r.errors and not r.unparsed
    d = r.data["ifps"]
    assert d["build"] == build
    procs = {p["name"]: p for p in d["procs"]}
    for ev in ("INITIALIZESETUP", "CURSTEPCHANGED", "INITIALIZEWIZARD", "TWICE", "FILL"):
        assert procs[ev]["kind"] == "internal" and procs[ev]["instructions"] > 0
    tw = procs["TWICE"]["signature"]
    assert tw["result"] == "S32" and [a["mode"] for a in tw["params"]] == ["in", "var"]
    assert procs["INITIALIZESETUP"]["signature"]["result"] == "BOOLEAN"
    for s in ("Hello from q0s ", "two or three", "caught: ", "Software\\q0s", "math broke", "name"):
        assert s in d["strings"]
    assert {"MSGBOX", "POS", "LOG", "REGKEYEXISTS", "RAISEEXCEPTION", "GETEXCEPTIONMESSAGE"} <= set(procs["INITIALIZESETUP"]["calls"])
    ext = [p for p in d["procs"] if p["kind"] == "external"]
    assert any(p.get("class") == "TINPUTQUERYWIZARDPAGE" and p.get("member") == "ADD" for p in ext)
    assert any(p.get("class") == "TFORM" and p.get("member") == "CAPTION" and p.get("property") for p in ext)
    lst = "\n".join(procs["TWICE"]["listing"])
    assert "Arg2 := Arg1" in lst and "Arg2 := Arg2 * 2" in lst and "Result := Result + 1" in lst
    fill = "\n".join(procs["FILL"]["listing"])
    pt = next(v["index"] for v in d["vars"] if v["type_name"].startswith("Record#"))
    assert f"Global{pt}.f0 := 10" in fill and f"Global{pt}.f1 := -20" in fill and " := [0, 2]" in fill
    assert " := 2.5\n" in fill and (" := 1234567890123\n" if build == 23 else " := 123456789\n") in fill
    init = "\n".join(procs["INITIALIZESETUP"]["listing"])
    assert "try (except loc_" in init and "end except" in init and " := 1 in Global" in init
    assert "call MSGBOX" in init and "-2147483647" in init  # HKCU
    assert ("TMSGBOXTYPE(2)" in init) == (build == 23)  # mbError: a named enum type in the Unicode build
    md = "\n".join(t for _h, t in r.markdown_sections)
    assert "function INITIALIZESETUP(): BOOLEAN;" in md and "procedure CURSTEPCHANGED(Arg1: " in md


def test_ifps_from_inno_installer():
    """The [Code] of a real ISCC 7.0.0.1+ build (procedure A2TOnLog) is detected and disassembled as a child."""
    r = convert_bytes(open(os.path.join(SAMPLES, "exe", "inno_iscc_711.exe"), "rb").read(), "s.exe", Options())
    kids = [c for c in r.children if c.format_id == "ifps"]
    assert len(kids) == 1 and not kids[0].warnings
    names = {p["name"] for p in kids[0].data["ifps"]["procs"]}
    assert "A2TONLOG" in names and "LOG" in names


def test_ifps_damage_detected():
    data = bytearray(load("inno_643_code.ifps"))
    r = conv("x.ifps", bytes(data))
    p = next(p for p in r.data["ifps"]["procs"] if p["name"] == "FILL")
    lst = p["listing"]
    # FILL: patch the loop's back jump ("goto loc_44") to land inside an instruction
    at = next(int(x.split()[0], 16) for x in lst if x.split()[1] == "goto")
    o = p["offset"] + at
    assert data[o] == 6
    rel = struct.unpack_from("<i", data, o + 1)[0]
    struct.pack_into("<i", data, o + 1, rel + 1)
    r = conv("x.ifps", bytes(data))
    assert any("FILL: 1 jump target(s) not on an instruction boundary" in w for w in r.warnings)
    data[p["offset"]] = 0xEE  # unknown opcode -> that body is reported, the rest still decodes
    r = conv("x.ifps", bytes(data))
    assert any("FILL: not disassembled: unknown opcode 238" in w for w in r.warnings)
    assert any(b.offset == p["offset"] for b in r.unparsed)
    r = conv("x.ifps", bytes(data[:200]))
    assert r.errors and r.errors[0].get("partial")


def test_ext80_and_literals():
    assert P._ext80(bytes(10)) == 0.0
    assert P._ext80(struct.pack("<QH", 0xA000000000000000, 16384)) == 2.5
    assert P._ext80(struct.pack("<QH", 0x8000000000000000, 16383 | 0x8000)) == -1.0
    assert P._pas("it's\r\n") == "'it''s'#13#10" and P._pas("") == "''"
