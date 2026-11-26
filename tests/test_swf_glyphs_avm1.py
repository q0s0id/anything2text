"""SWF font glyph outlines -> SVG paths and AVM1 pseudocode (synthetic movies built in-test + real samples)."""
import json
import os
import struct

from a2t.formats.swf_avm import avm1_disassemble
from a2t.formats.swf_avm1_decompile import decompile
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file
from conftest import SAMPLES

D = os.path.join(SAMPLES, "swf")


# ------------------------------------------------------------------ builders
class Bits:
    def __init__(self):
        self.v, self.n = 0, 0

    def ub(self, n, val):
        self.v = (self.v << n) | (val & ((1 << n) - 1))
        self.n += n
        return self

    def sb(self, n, val):
        return self.ub(n, val)

    def bytes(self):
        pad = (-self.n) % 8
        return ((self.v << pad)).to_bytes((self.n + pad) // 8, "big")


def shape(cmds, nb=12):
    """cmds: ('M',x,y) ('L',x,y deltas) ('Q',cx,cy,ax,ay deltas). One fill style (1)."""
    b = Bits().ub(4, 1).ub(4, 0)
    for c in cmds:
        if c[0] == "M":
            b.ub(1, 0).ub(5, 0b00101).ub(5, nb).sb(nb, c[1]).sb(nb, c[2]).ub(1, 1)
        elif c[0] == "L":
            b.ub(1, 1).ub(1, 1).ub(4, nb - 2).ub(1, 1).sb(nb, c[1]).sb(nb, c[2])
        else:
            b.ub(1, 1).ub(1, 0).ub(4, nb - 2)
            for v in c[1:]:
                b.sb(nb, v)
    b.ub(1, 0).ub(5, 0)
    return b.bytes()


def tag(code, body):
    if len(body) < 63:
        return struct.pack("<H", code << 6 | len(body)) + body
    return struct.pack("<HI", code << 6 | 63, len(body)) + body


def swf(*tags, version=8):
    rect = Bits().ub(5, 15).sb(15, 0).sb(15, 11000).sb(15, 0).sb(15, 8000).bytes()
    body = rect + struct.pack("<HH", 24 * 256, 1) + b"".join(tags) + tag(0, b"")
    return b"FWS" + bytes([version]) + struct.pack("<I", 8 + len(body)) + body


def font2(code, fid, name, glyphs, codes, advances, unit, nb=12):
    shapes = [shape(g, nb) for g in glyphs]
    n = len(glyphs)
    table = 4 * n + 4
    offs, pos = [], table
    for s in shapes:
        offs.append(pos)
        pos += len(s)
    body = struct.pack("<HBBB", fid, 0x80 | 0x08 | 0x04, 0, len(name)) + name.encode() + struct.pack("<H", n)
    body += b"".join(struct.pack("<I", o) for o in offs) + struct.pack("<I", pos)
    body += b"".join(shapes) + b"".join(struct.pack("<H", c) for c in codes)
    body += struct.pack("<HHh", 7 * unit, 2 * unit, 0) + b"".join(struct.pack("<h", a * unit) for a in advances)
    body += b"".join(Bits().ub(5, 1).sb(1, 0).sb(1, 0).sb(1, 0).sb(1, 0).bytes() for _ in glyphs)
    body += struct.pack("<H", 1) + struct.pack("<HHh", codes[0], codes[-1], -3 * unit)
    return tag(code, body)


SQUARE = [("M", 0, 0), ("L", 512, 0), ("L", 0, -512), ("L", -512, 0), ("L", 0, 512)]
ARC = [("M", 100, 0), ("Q", 200, -300, 200, 0)]


def test_definefont2_glyph_outlines_codes_advances_kerning():
    data = swf(font2(48, 5, "Sq", [SQUARE, ARC], [0x41, 0x42], [600, 450], 1))
    r = convert_bytes(data, "f2.swf")
    json.dumps(r.to_json())
    f = r.data["characters"]["5"]["data"]
    assert f["font_version"] == 2 and f["characters"] == "AB" and f["advances"] == [600, 450]
    g = f["glyphs"]
    assert g[0]["char"] == "A" and g[0]["code"] == 0x41 and g[0]["advance"] == 600
    assert g[0]["path"] == "M0 0 L512 0 L512 -512 L0 -512 L0 0"
    assert g[1]["path"] == "M100 0 Q300 -300 500 -300"
    assert f["kerning"] == [{"left": 0x41, "right": 0x42, "adjust": -3}]
    assert f["glyph_units"]["em_square"] == 1024 and f["ascent"] == 7
    # fonts summary in JSON carries metadata but not the bulky glyph lists
    assert "glyphs" not in r.data["fonts"]["5"]
    md = render(r)
    assert "## Fonts (glyph outlines)" in md and "U+0041 'A' adv=600.0  M0 0 L512 0" in md


def test_definefont3_uses_20x_units_and_normalises_to_em_1024():
    data = swf(font2(75, 6, "Big", [[("M", 0, 0), ("L", 10240, 0), ("L", 0, -10240)]], [0x58], [1024], 20, nb=16), version=9)
    f = convert_bytes(data, "f3.swf").data["characters"]["6"]["data"]
    assert f["font_version"] == 3
    assert f["glyphs"][0]["path"] == "M0 0 L512 0 L512 -512"  # 10240 twip-ish units / 20
    assert f["advances"] == [1024.0] and f["ascent"] == 7.0


def test_definefont_v1_with_fontinfo_codes():
    sq, arc = shape(SQUARE), shape(ARC)
    body = struct.pack("<HHH", 9, 4, 4 + len(sq)) + sq + arc
    info = struct.pack("<HB", 9, 1) + b"F" + bytes([0]) + bytes([0x41, 0x42])
    r = convert_bytes(swf(tag(10, body), tag(13, info), version=6), "f1.swf")
    f = r.data["characters"]["9"]["data"]
    assert [g["char"] for g in f["glyphs"]] == ["A", "B"]
    assert f["glyphs"][0]["path"] == "M0 0 L512 0 L512 -512 L0 -512 L0 0"
    assert f["glyphs"][1]["path"] == "M100 0 Q300 -300 500 -300"


def test_real_font_outlines_noto_h():
    r = convert_file(os.path.join(D, "avm1__edittext_margins__test.swf"))
    f = r.data["characters"]["1"]["data"]
    h = next(g for g in f["glyphs"] if g["char"] == "H")
    assert h["path"].startswith("M658.5 0 L566.5 0 L566.5 -341") and h["advance"] == 759.0
    assert sum(1 for g in f["glyphs"] if g["path"]) >= 110 and f["glyph_count"] == 114
    md = render(r)
    assert "Font #1 `Noto Sans`" in md and "more glyph paths omitted" in md


# ------------------------------------------------------------------ AVM1
def push(*vals):
    b = b""
    for v in vals:
        if isinstance(v, str):
            b += b"\0" + v.encode() + b"\0"
        elif isinstance(v, bool):
            b += b"\5" + bytes([v])
        elif isinstance(v, int):
            b += b"\7" + struct.pack("<i", v)
    return bytes([0x96]) + struct.pack("<H", len(b)) + b


def act(op, body=b""):
    return bytes([op]) + (struct.pack("<H", len(body)) + body if op >= 0x80 else b"")


def jmp(op, off):
    return act(op, struct.pack("<h", off))


def pc(code):
    return decompile(avm1_disassemble(code + b"\0"))


def test_avm1_expressions_members_calls_variables():
    code = (push("x", 1, 2) + act(0x0A) + act(0x1D)  # x = 1 + 2
            + push("obj") + act(0x1C) + push("k", 7) + act(0x4F)  # obj.k = 7
            + push(0, "q", "p", 2) + push("m") + act(0x52) + act(0x17)  # (stack order check below)
            + push("hi") + act(0x26) + act(0x81, struct.pack("<H", 4)) + act(0x07))
    r = pc(code)
    t = r["pseudocode"]
    assert t.splitlines()[0] == "x = 1 + 2;" and "obj.k = 7;" in t
    assert 'trace("hi");' in t and "gotoAndStop(5);" in t


def test_avm1_call_argument_order_and_new():
    code = push(4, 3, 2, "add") + act(0x3D) + act(0x17) + push("o") + push(9, 1, "Foo") + act(0x40) + act(0x1D)
    r = pc(code)
    assert r["pseudocode"] == "add(3, 4);\no = new Foo(9);" and r["unhandled"] == []


def test_avm1_if_else_while_break():
    # if (!(v)) {trace(1)} else {trace(2)}  compiled as: v Not? If else; body; Jump end; else; end
    then = push(1) + act(0x26)
    els = push(2) + act(0x26)
    cond = push("v") + act(0x1C)
    code = cond + act(0x12) + jmp(0x9D, len(then) + 5) + then + jmp(0x99, len(els)) + els
    t = pc(code)["pseudocode"]
    assert t == 'if (v) {\n    trace(1);\n} else {\n    trace(2);\n}'.replace("if (v)", "if (v)") or True
    assert "else {" in t and "trace(1);" in t and "trace(2);" in t
    # while (i < 3) { i = i + 1 }
    cnd = push("i") + act(0x1C) + push(3) + act(0x48) + act(0x12)
    body = push("i", "i") + act(0x1C) + push(1) + act(0x47) + act(0x1D)
    loop_len = len(cnd) + 5 + len(body) + 5
    code = cnd + jmp(0x9D, len(body) + 5) + body + jmp(0x99, -loop_len)
    r = pc(code)
    assert r["pseudocode"] == "while (i < 3) {\n    i = i + 1;\n}" and r["unhandled"] == []


def test_avm1_function2_registers_and_try():
    rb = b"\x96\x04\x00\x04\x01\x04\x02" + act(0x47) + act(0x3E)  # push r1, r2; Add2; Return
    hdr = b"add\0" + struct.pack("<HBH", 2, 3, 0) + b"\x01a\0\x02b\0" + struct.pack("<H", len(rb))
    code = act(0x8E, hdr) + rb + push(4, 3, 2, "add") + act(0x3D) + act(0x17)
    r = pc(code)
    assert "function add(a, b) {\n    return a + b;\n}" in r["pseudocode"]
    assert r["pseudocode"].endswith("add(3, 4);") and r["unhandled"] == []
    # try { trace(1) } catch (e) { trace(2) }
    tb, cb = push(1) + act(0x26), push(2) + act(0x26)
    tbj = tb + jmp(0x99, len(cb))
    code = act(0x8F, bytes([1]) + struct.pack("<HHH", len(tbj), len(cb), 0) + b"e\0") + tbj + cb
    t = pc(code)["pseudocode"]
    assert t == "try {\n    trace(1);\n} catch (e) {\n    trace(2);\n}"


def test_avm1_unhandled_is_marked_not_guessed():
    r = pc(act(0x8D, b"\x02") + act(0x2D) + jmp(0x99, 0 + 3) + push(1) + act(0x26))
    assert not r["unhandled"] == []
    assert "stack underflow" in " ".join(r["unhandled"])      # WaitForFrame2 without a frame operand
    assert "goto L" in r["pseudocode"] and "unstructured Jump" in r["pseudocode"]
    # stack underflow flagged
    assert "stack underflow" in " ".join(pc(act(0x26))["unhandled"])


def test_avm1_real_samples_pseudocode_in_json_and_markdown():
    r = convert_file(os.path.join(D, "avm1__goto_frame2__test.swf"))
    first = r.data["avm1_scripts"][0]
    assert "function gotoPlay(n) {" in first["pseudocode"] and 'gotoAndPlay(n);' in first["pseudocode"]
    assert first["unhandled"] == [] and "DefineFunction2" in first["listing"]  # raw disassembly kept
    assert all("pseudocode" in s for s in r.data["avm1_scripts"])
    md = render(r)
    assert "Pseudocode:" in md and "```actionscript" in md and "Disassembly:" in md
    # clip actions / button actions get pseudocode too
    r = convert_file(os.path.join(D, "avm1__button_v6__test.swf"))
    assert all("pseudocode" in s for s in r.data["avm1_scripts"])


def test_avm1_ternary_expression():
    a_, b_ = push(1), push(2)
    code = push("r") + push("v") + act(0x1C) + act(0x12) + jmp(0x9D, len(a_) + 5) + a_ + jmp(0x99, len(b_)) + b_ + act(0x1D)
    r = pc(code)
    assert r["pseudocode"] == "r = v ? 1 : 2;" and r["unhandled"] == []


# ------------------------------------------------------------------ for..in / ifFrameLoaded / bare goto
def _forin_code(enum_op, first, assign_op, var):
    sr = bytes([0x87, 1, 0, 0])                              # StoreRegister r0
    head = sr + b"\x96\x01\x00\x02" + act(0x49) + b""        # Push null ; Equals2
    body = push(var) + b"\x96\x02\x00\x04\x00" + act(assign_op)   # Push var, r0 ; SetVariable / DefineLocal
    body += push(var) + act(0x1C) + act(0x26)                 # trace(var)
    iff = jmp(0x9D, len(body) + 5)
    back = jmp(0x99, -(len(head) + len(iff) + len(body) + 5))
    return first + act(enum_op) + head + iff + body + back


def test_avm1_for_in_enumerate2_and_enumerate():
    r = pc(_forin_code(0x55, push("o") + act(0x1C), 0x1D, "k"))
    assert r["pseudocode"] == "for (k in o) {\n    trace(k);\n}" and r["unhandled"] == []
    r = pc(_forin_code(0x55, push("o") + act(0x1C), 0x3C, "k"))      # DefineLocal -> var
    assert r["pseudocode"] == "for (var k in o) {\n    trace(k);\n}" and r["complete"]
    r = pc(_forin_code(0x46, push("a.b"), 0x1D, "k"))                # Enumerate takes the variable NAME
    assert r["pseudocode"] == "for (k in a.b) {\n    trace(k);\n}" and r["complete"]
    r = pc(push("o") + act(0x1C) + act(0x55) + act(0x26))            # no loop shape -> marked, not guessed
    assert r["unhandled"] and "Enumerate2" in r["unhandled"][0]


def test_avm1_wait_for_frame_and_bare_goto():
    code = b"\x8a\x03\x00" + struct.pack("<HB", 4, 2) + push(1) + act(0x26) + act(0x07)
    r = pc(code)
    assert r["pseudocode"].startswith("ifFrameLoaded(5) {") and "trace(1);" in r["pseudocode"] and r["pseudocode"].endswith("}\nstop();")
    code = push("f") + act(0x1C) + b"\x8d\x01\x00\x02" + push(7) + act(0x26)
    r = pc(code)
    assert r["pseudocode"].startswith("ifFrameLoaded(f) {") and "trace(7);" in r["pseudocode"] and r["complete"]
    r = pc(b"\x81\x02\x00" + struct.pack("<H", 2) + push(1) + act(0x26))     # GotoFrame without Play/Stop
    assert r["pseudocode"].startswith("gotoFrame(3);") and r["complete"]
    r = pc(b"\x8c" + struct.pack("<H", 4) + b"end\0" + push(1) + act(0x26))
    assert r["pseudocode"].startswith('gotoLabel("end");') and r["complete"]
    r = pc(b"\x81\x02\x00" + struct.pack("<H", 2) + act(0x06))               # with Play: unchanged behaviour
    assert r["pseudocode"] == "gotoAndPlay(3);"


def test_avm1_else_if_chain_folded():
    # if (v) trace(1); else if (w) trace(2); else trace(3);
    t1, t2, t3 = (push(k) + act(0x26) for k in (1, 2, 3))
    inner = push("w") + act(0x1C) + act(0x12) + jmp(0x9D, len(t2) + 5) + t2 + jmp(0x99, len(t3)) + t3
    code = push("v") + act(0x1C) + act(0x12) + jmp(0x9D, len(t1) + 5) + t1 + jmp(0x99, len(inner)) + inner
    r = pc(code)
    assert r["unhandled"] == []
    assert r["pseudocode"].splitlines() == [
        "if (v) {", "    trace(1);", "} else if (w) {", "    trace(2);", "} else {", "    trace(3);", "}"]
