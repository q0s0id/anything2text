"""QVM bytecode + QIR bundles, on samples written by q0idmation's own encoders (bin/q0vmgen, bridges/q0vmgen)."""
import json
import os
import shutil
import struct
import subprocess

import pytest

from a2t.core import Options
from a2t.registry import convert_bytes, pick

HERE = os.path.dirname(__file__)
S = os.path.join(HERE, "samples", "qvm")
BIN = os.path.join(HERE, "..", "bin", "q0vmgen")
QVMS = ["hello", "loops", "funcs", "host"]
QIRS = ["app", "noicon", "exe"]


def load(n):
    with open(os.path.join(S, n), "rb") as f:
        return f.read()


@pytest.mark.parametrize("name", QVMS)
def test_qvm_matches_crate_decode(name):
    data = load(name + ".qvm")
    ref = json.loads(load(name + ".qvm.json"))
    rep = convert_bytes(data, name + ".qvm", Options())
    assert rep.format_id == "qvm"
    d = rep.data
    assert d["decodes_in_q0vm"] and not d["problems"] and not rep.warnings
    assert d["code"].data.hex() == ref["code_hex"]
    assert [[l["offset"], l["line"]] for l in d["lines"]] == ref["lines"]
    assert len(d["constants"]) == len(ref["constants"])
    for mine, theirs in zip(d["constants"], ref["constants"]):
        assert mine["kind"] == theirs["kind"]
        if theirs["kind"] == "number":
            assert mine["bits"] == theirs["bits"]
        elif theirs["kind"] != "null":
            assert mine["value"] == theirs["value"]
    # disassembly covers the code exactly, ending in Halt
    ins = d["instructions"]
    assert sum(i["size"] for i in ins) == len(ref["code_hex"]) // 2
    assert ins[-1]["op"] == "Halt"


def test_qvm_disassembly_content():
    d = convert_bytes(load("funcs.qvm"), "funcs.qvm", Options()).data
    fn = {f["name"]: f for f in d["functions"]}
    assert fn["add"]["visibility"] == "public" and fn["add"]["params"] == ["a", "b"]
    assert fn["neg"]["visibility"] == "private" and fn["neg"]["params"] == ["x"]
    ops = {i["op"] for i in d["instructions"]}
    assert {"DefinePublic", "DefinePrivate", "CallUser", "CallMath", "JumpIfFalse", "Jump", "Return", "Neg"} <= ops
    lp = convert_bytes(load("loops.qvm"), "loops.qvm", Options()).data
    assert {"RangeStart", "RangeNext", "RangeEnd"} <= {i["op"] for i in lp["instructions"]}
    h = convert_bytes(load("host.qvm"), "host.qvm", Options()).data
    assert {"Import", "Listen", "GoRun", "GoStop", "Layer", "CallHost", "PushRaw"} <= {i["op"] for i in h["instructions"]}


def _damaged():
    good = load("hello.qvm")
    n = struct.unpack_from("<I", good, 6)[0]
    yield "magic", b"QVX\0" + good[4:], "bad qvm bytecode magic", 0
    yield "version", good[:4] + struct.pack("<H", 9) + good[6:], "unsupported qvm bytecode version 9", 4
    yield "truncated", good[:-3], "truncated qvm bytecode", None
    yield "trailing", good + b"\0", "trailing bytes after qvm chunk", len(good)
    yield "tag", good[:10] + b"\x09" + good[11:], "unknown qvm constant tag", 10
    yield "count", good[:6] + struct.pack("<I", 70000) + good[10:], "constant pool exceeds 65536 entries", 6


@pytest.mark.parametrize("label,data,msg,off", list(_damaged()), ids=lambda x: x if isinstance(x, str) and len(x) < 12 else None)
def test_qvm_damaged(label, data, msg, off, tmp_path):
    rep = convert_bytes(data, "x.qvm", Options())
    assert rep.data["decode_error"] == msg
    if off is not None:
        assert rep.data["decode_error_offset"] == off
    if os.path.exists(BIN):
        p = tmp_path / "x.qvm"
        p.write_bytes(data)
        if data[:4] == b"QVM\0":
            out = json.loads(subprocess.run([BIN, "check", str(p)], capture_output=True, text=True, check=True).stdout)
            assert out == {"ok": False, "error": msg}


def test_qvm_bad_operand_and_unknown_opcode():
    good = bytearray(load("hello.qvm"))
    d = convert_bytes(bytes(good), "h.qvm", Options()).data
    co = d["code_offset"]
    good[co + d["instructions"][-1]["offset"]] = 0xEE  # Halt -> unknown opcode
    rep = convert_bytes(bytes(good), "h.qvm", Options())
    assert any("unknown qvm opcode 238" in w for w in rep.warnings)
    assert rep.data["instructions"][-1]["raw_rest"].data == b"\xee"


@pytest.mark.parametrize("name", QIRS)
def test_qir_matches_crate(name):
    data = load(name + ".qir")
    ref = json.loads(load(name + ".qir.json"))
    rep = convert_bytes(data, name + ".qir", Options(), forced="qir" if name == "exe" else None)
    assert rep.format_id == "qir"
    d = rep.data
    assert d["valid_for_q0qir"] and d["trailer"]["checksum_ok"]
    assert d["trailer"]["checksum"] == ref["checksum"]
    assert d["manifest"]["parsed"] == ref["manifest"]
    assert d["manifest"]["problems"] == ref["problems"]
    assert d["movie"]["length"] == ref["movie_len"]
    assert (d.get("icon") or {}).get("length") == ref["icon_len"]
    assert len(data) - d["trailer"]["offset"] + d["trailer"]["payload_len"] == ref["bundle_len"]
    assert rep.children and rep.children[0].format_id == "q0s"
    if name == "exe":
        assert d["prefix"]["length"] == len(b"MZ pretend program")


def test_qir_damaged():
    data = bytearray(load("app.qir"))
    data[5] ^= 1
    rep = convert_bytes(bytes(data), "app.qir", Options())
    assert "the QIR bundle is damaged (checksum mismatch)" in rep.warnings
    rep = convert_bytes(b"{}just bytes" * 10, "x.qir", Options())
    assert "no QIR bundle in this file" in rep.warnings


def test_pick():
    assert pick(load("hello.qvm"), "anything.bin").id == "qvm"
    assert pick(load("app.qir"), "app.qir").id == "qir"
