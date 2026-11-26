"""AVM2 (DoABC) decompile-to-pseudocode: synthetic method bodies + real Ruffle movies."""
import os
import struct

from a2t.formats.swf_avm import Abc
from a2t.formats.swf_avm2_decompile import decompile_method
from a2t.markdown import render
from a2t.registry import convert_file
from conftest import SAMPLES

D = os.path.join(SAMPLES, "swf")


def _abc():
    """Bare constant pool: strings 1..n, multinames QName(public, string i) with the same index."""
    a = Abc.__new__(Abc)
    a.strings = [None, "trace", "x", "a", "b", "e", "Error", "obj", "n"]
    a.namespaces = [None, ("PackageNamespace", "")]
    a.multinames = [None] + [("QName", 1, i) for i in range(1, len(a.strings))]
    a.ints, a.uints, a.doubles = [0], [0], [float("nan")]
    a.methods = [{"param_types": [0], "return_type": 0, "name": 0, "flags": 0x80, "options": [], "param_names": [8]}]
    a.instances = []
    return a


def _asm(items):
    """items: bytes, ('jmp', opcode, label) or ('L', label).  Two passes for s24 offsets."""
    pos, labels = 0, {}
    for it in items:
        if isinstance(it, tuple) and it[0] == "L":
            labels[it[1]] = pos
        else:
            pos += 4 if isinstance(it, tuple) else len(it)
    out = b""
    for it in items:
        if isinstance(it, tuple) and it[0] == "L":
            continue
        if isinstance(it, tuple):
            out += bytes([it[1]]) + (labels[it[2]] - (len(out) + 4)).to_bytes(3, "little", signed=True)
        else:
            out += it
    return out, labels


TRACE = lambda s: bytes([0x5D, 1, 0x2C, s, 0x46, 1, 1, 0x29])  # trace("<str s>")


def _body(code, exceptions=()):
    return {"code": code, "exceptions": list(exceptions), "traits": [], "max_stack": 4, "local_count": 3}


def test_if_else_while_and_names():
    code, _ = _asm([
        b"\xd1\x24\x05", ("jmp", 0x0C, "else"),          # if (n < 5)   [ifnlt]
        TRACE(3), ("jmp", 0x10, "end"),
        ("L", "else"), TRACE(4),
        ("L", "end"), b"\x24\x00\xd6",                    # _loc2 = 0
        ("jmp", 0x10, "cond"), ("L", "body"), b"\x09",    # while (...) { label
        b"\xc2\x02",                                       #   _loc2++
        ("L", "cond"), b"\xd2\xd1", ("jmp", 0x15, "body"),  # } while _loc2 < n  [iflt]
        b"\x47"])
    r = decompile_method(_abc(), 0, _body(code))
    assert r["unhandled"] == []
    pc = r["pseudocode"]
    assert 'if (n < 5) {\n  trace("a");\n} else {\n  trace("b");\n}' in pc
    assert "while (_loc2 < n) {\n  _loc2++;\n}" in pc
    assert "return" not in pc  # trailing returnvoid is implicit


def test_try_catch_short_circuit_and_unhandled():
    code, L = _asm([
        ("L", "from"), TRACE(3), ("L", "to"), ("jmp", 0x10, "end"),
        ("L", "h"), b"\x5a\x00\x29", TRACE(5),           # catch: newcatch; pop the scope, keep e
        b"\x29",
        ("L", "end"),
        b"\xd1\x2a", ("jmp", 0x12, "sc"), b"\x29\x26",  # n && true
        ("L", "sc"), b"\xd5",                             # _loc1 = ...
        b"\x1b\x00\x00\x00\x00\x00\x00\x00",             # lookupswitch -> unhandled
        b"\x47"])
    ex = [{"from": L["from"], "to": L["to"], "target": L["h"], "exc_type": 6, "var_name": 5}]
    r = decompile_method(_abc(), 0, _body(code, ex))
    pc = r["pseudocode"]
    assert 'try {\n  trace("a");\n} catch (e:Error) {' in pc
    assert "n = n && true;" in pc
    assert "/* unhandled: " in pc and any("lookupswitch" in u for u in r["unhandled"])


def test_real_movies_json_and_markdown():
    rep = convert_file(os.path.join(D, "avm2__bitmapdata_pixeldissolve__test.swf"))
    abc = rep.data["abc"][0]
    assert abc["decompile"]["bodies"] > 0 and abc["decompile"]["complete"] == abc["decompile"]["bodies"]
    m = next(m for m in abc["methods"] if "try {" in (m.get("pseudocode") or ""))
    assert "} catch (e:Error) {" in m["pseudocode"] and m["code"]  # raw listing kept alongside
    md = render(rep)
    assert "### Methods (pseudocode)" in md and "```actionscript" in md and "Disassembly:" in md

    rep = convert_file(os.path.join(D, "avm2__stage3d_blend__test.swf"))
    dc = [a["decompile"] for a in rep.data["abc"]]
    assert sum(d["bodies"] for d in dc) >= 30
    allpc = "\n".join(m.get("pseudocode") or "" for a in rep.data["abc"] for m in a["methods"])
    assert "while (" in allpc and "break;" in allpc and " ? " in allpc


def test_for_each_and_for_in():
    for op, kw in ((0x23, "for each (_loc4 in n) {"), (0x1E, "for (_loc4 in n) {")):
        code, _ = _asm([
            b"\x24\x00\xd6\xd1\xd7",                       # _loc2 = 0; _loc3 = n
            ("jmp", 0x10, "cond"), ("L", "body"), b"\x09",
            b"\xd3\xd2" + bytes([op]) + b"\x63\x04",         # _loc4 = nextvalue/nextname(_loc3, _loc2)
            b"\x5d\x01\x62\x04\x4f\x01\x01",                # trace(_loc4)
            ("L", "cond"), b"\x32\x03\x02", ("jmp", 0x11, "body"),  # hasnext2 3,2; iftrue
            b"\x47"])
        r = decompile_method(_abc(), 0, _body(code))
        assert r["unhandled"] == []
        assert r["pseudocode"].splitlines() == [kw, "  trace(_loc4);", "}"]


def test_else_if_chain_folded():
    code, _ = _asm([
        b"\xd1\x24\x05", ("jmp", 0x0C, "e1"), TRACE(3), ("jmp", 0x10, "end"),
        ("L", "e1"), b"\xd1\x24\x06", ("jmp", 0x0C, "e2"), TRACE(4), ("jmp", 0x10, "end"),
        ("L", "e2"), TRACE(5),
        ("L", "end"), b"\x47"])
    r = decompile_method(_abc(), 0, _body(code))
    assert r["unhandled"] == []
    assert r["pseudocode"].splitlines() == [
        "if (n < 5) {", '  trace("a");', "} else if (n < 6) {", '  trace("b");', "} else {", '  trace("e");', "}"]


def test_precedence_parentheses():
    code = (b"\x5d\x01\xd1\x24\x01\xa0\xd1\xa2\x4f\x01\x01"      # trace((n + 1) * n)
            b"\x5d\x01\xd1\x24\x02\xa2\x24\x01\xa0\x4f\x01\x01"  # trace(n * 2 + 1)
            b"\x5d\x01\xd1\xd1\x24\x01\xa1\xa1\x4f\x01\x01\x47")  # trace(n - (n - 1))
    r = decompile_method(_abc(), 0, _body(code))
    assert r["pseudocode"].splitlines() == ["trace((n + 1) * n);", "trace(n * 2 + 1);", "trace(n - (n - 1));"]


def test_try_finally_return_switch():
    items = [("L", "from"), TRACE(3), ("L", "to"), ("jmp", 0x10, "lend"),
             ("L", "tgt"), b"\xd6\x24\x00", ("jmp", 0x10, "lend"),
             ("L", "rethrow"), b"\x09\x29\x09\xd2\x03",      # label pop label getlocal_2 throw
             ("L", "lend"), TRACE(4)]
    code, lb = _asm(items)
    sw = len(code)                                         # lookupswitch default -> next; cases 0 -> rethrow
    code += b"\x1b" + (8).to_bytes(3, "little", signed=True) + b"\x00" + (lb["rethrow"] - sw).to_bytes(3, "little", signed=True) + b"\x47"
    r = decompile_method(_abc(), 0, _body(code, [{"from": lb["from"], "to": lb["to"], "target": lb["tgt"], "exc_type": 0, "var_name": 0}]))
    assert r["unhandled"] == []
    assert r["pseudocode"].splitlines() == ["try {", '  trace("a");', "} finally {", '  trace("b");', "}"]
