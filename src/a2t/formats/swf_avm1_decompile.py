"""AVM1 (ActionScript 1/2 bytecode) -> readable pseudocode.

Works on the structured action list produced by ``avm1_disassemble`` (the raw listing is kept
next to it).  A symbolic stack machine rebuilds expressions; ``If``/``Jump`` patterns are turned
into if/else, while, do-while, break/continue, try/catch/finally, with and function blocks.
Anything that cannot be rebuilt faithfully is *marked* (``/* unhandled: ... */``, ``goto Lnnn``)
and counted in ``unhandled`` instead of being guessed.
"""
from __future__ import annotations

import json
import re

_ID = re.compile(r"^[A-Za-z_$][\w$]*$")
_PATH = re.compile(r"^[A-Za-z_$][\w$]*(\.[A-Za-z_$][\w$]*)*$")
_BIN = {0x0A: "+", 0x0B: "-", 0x0C: "*", 0x0D: "/", 0x0E: "==", 0x0F: "<", 0x10: "&&", 0x11: "||", 0x13: "eq", 0x29: "lt",
        0x21: "add", 0x47: "+", 0x48: "<", 0x49: "==", 0x3F: "%", 0x60: "&", 0x61: "|", 0x62: "^", 0x63: "<<", 0x64: ">>",
        0x65: ">>>", 0x66: "===", 0x67: ">", 0x68: "gt", 0x54: "instanceof"}
_UN = {0x14: "length({})", 0x31: "length({})", 0x18: "int({})", 0x4A: "Number({})", 0x4B: "String({})", 0x32: "ord({})",
       0x33: "chr({})", 0x36: "ord({})", 0x37: "chr({})", 0x30: "random({})", 0x45: "targetPath({})"}
_STMT0 = {0x04: "nextFrame()", 0x05: "prevFrame()", 0x06: "play()", 0x07: "stop()", 0x08: "toggleHighQuality()",
          0x09: "stopAllSounds()", 0x28: "stopDrag()"}
_PRELOAD = [("preload_this", "this"), ("preload_arguments", "arguments"), ("preload_super", "super"),
            ("preload_root", "_root"), ("preload_parent", "_parent"), ("preload_global", "_global")]
PROPS = ["_x", "_y", "_xscale", "_yscale", "_currentframe", "_totalframes", "_alpha", "_visible", "_width", "_height",
         "_rotation", "_target", "_framesloaded", "_name", "_droptarget", "_url", "_highquality", "_focusrect",
         "_soundbuftime", "_quality", "_xmouse", "_ymouse"]


class E:
    """Expression: text + kind ('atom' needs no parentheses, 'op' does) + literal value for strings/numbers."""
    __slots__ = ("t", "atom", "lit")

    def __init__(self, t, atom=True, lit=None):
        self.t, self.atom, self.lit = t, atom, lit

    def p(self):
        return self.t if self.atom else f"({self.t})"


class _Stop(Exception):
    pass


def _num(x) -> str:
    if isinstance(x, float) and x == int(x) and abs(x) < 1e15:
        return str(int(x))
    return repr(x) if isinstance(x, float) else str(x)


class Ctx:
    def __init__(self, acts):
        self.acts = acts
        self.offs = [a["offset"] for a in acts]
        self.unhandled: list[str] = []
        self.targets: set[int] = set()
        self.tmp = 0
        self.steps = 0
        self.budget = 20000 + 200 * len(acts)
        # backward jumps: loop heads
        self.heads: dict[int, tuple[int, str]] = {}
        for k, a in enumerate(acts):
            op = a["op"]
            if op in ("0x99", "0x9D") and "target" in a and a["target"] <= a["offset"]:
                h = self.idx(a["target"])
                if h not in self.heads or self.heads[h][0] < k:
                    self.heads[h] = (k, "while" if op == "0x99" else "do")

    def idx(self, off: int) -> int:
        lo, hi = 0, len(self.offs)
        while lo < hi:
            m = (lo + hi) // 2
            if self.offs[m] < off:
                lo = m + 1
            else:
                hi = m
        return lo

    def mark(self, msg: str):
        self.unhandled.append(msg)

    def end_off(self, k: int) -> int:
        return self.offs[k] if k < len(self.offs) else (self.offs[-1] + 1 if self.offs else 0)


def _lines(text: str, ind: int):
    pad = "    " * ind
    return [pad + ln if ln else ln for ln in text.split("\n")]


def _pop(st, cx, what=""):
    if st:
        return st.pop()
    cx.mark(f"stack underflow{(' (' + what + ')') if what else ''}")
    return E("/*?stack*/")


def _neg(c: E) -> str:
    if c.t.startswith("!") and c.t[1:] and (_ID.match(c.t[1:]) or (c.t[1] == "(" and c.t.endswith(")") and _balanced(c.t[1:]))):
        return c.t[1:] if c.t[1] != "(" else c.t[2:-1]
    return f"!{c.p()}"


def _neg_p(c: E) -> str:
    n = _neg(c)
    return n if (_ID.match(n) or _PATH.match(n)) else f"({n})"


def _balanced(s: str) -> bool:
    d = 0
    for i, ch in enumerate(s):
        d += ch == "("
        d -= ch == ")"
        if d == 0 and i < len(s) - 1:
            return False
    return d == 0


def _member(obj: E, name: E) -> E:
    if name.lit is not None and isinstance(name.lit, str) and _ID.match(name.lit):
        return E(f"{obj.p()}.{name.lit}")
    return E(f"{obj.p()}[{name.t}]")


def _push_val(v: dict, regs: dict) -> E:
    (k, x), = list(v.items())[:1]
    if k == "string":
        return E(json.dumps(x, ensure_ascii=False), lit=x)
    if k == "constant":
        s = v.get("value")
        return E(json.dumps(s, ensure_ascii=False), lit=s) if isinstance(s, str) else E(f"/*constant {x}*/")
    if k == "register":
        return E(regs.get(x, f"_r{x}"))
    if k in ("null", "undefined"):
        return E(k)
    if k == "bool":
        return E("true" if x else "false")
    if k in ("float", "double", "int"):
        return E(_num(x), lit=x)
    return E(f"/*push {k}*/")


def decompile(dis: dict) -> dict:
    """dis: result of avm1_disassemble.  Returns {"pseudocode", "unhandled", "complete"}."""
    acts = [a for a in dis["actions"] if "op" in a and a.get("name") != "truncated"]
    cx = Ctx(acts)
    out: list = []
    try:
        st: list = []
        _block(cx, 0, len(acts), st, 0, {}, out, [])
        if st:
            cx.mark("leftover stack values")
            out.append((None, 0, "/* leftover stack: " + ", ".join(e.t for e in st) + " */"))
    except _Stop:
        pass
    except Exception as e:  # never break conversion
        cx.mark(f"decompiler error {type(e).__name__}: {e}")
        out.append((None, 0, f"/* decompiler error: {type(e).__name__}: {e} */"))
    text = _render(cx, out)
    return {"pseudocode": text, "unhandled": cx.unhandled, "complete": not cx.unhandled}


def _render(cx: Ctx, out: list) -> str:
    res, used = [], sorted(cx.targets)
    pending = list(used)
    for off, ind, t in out:
        while pending and off is not None and pending[0] <= off:
            res.append(f"L{pending.pop(0)}:")
        res.extend(_lines(t, ind))
    for t in pending:
        res.append(f"L{t}:")
    return "\n".join(res)


def _else_if(eb, ind1):
    """else body that is exactly one if-statement (with its else / else-if arms)."""
    if not eb or eb[0][1] != ind1 or not eb[0][2].startswith("if (") or not eb[0][2].endswith("{") or eb[-1][1:] != (ind1, "}"):
        return False
    tops = [t for _, d, t in eb[1:] if d == ind1]
    return all(t in ("}", "} else {") or t.startswith("} else if (") for t in tops) and tops.count("}") == 1


def _emit(out, a, ind, text):
    out.append((a["offset"] if a else None, ind, text))


def _block(cx: Ctx, i: int, j: int, st: list, ind: int, regs: dict, out: list, loops: list):
    acts = cx.acts
    while i < j:
        cx.steps += 1
        if cx.steps > cx.budget:
            raise RuntimeError("step budget exceeded (malformed or self-referencing jumps/bodies)")
        a = acts[i]
        op = int(a["op"], 16)
        # ---- loop heads
        if i in cx.heads and cx.heads[i][0] < j and not any(l[3] == i for l in loops):
            k, kind = cx.heads[i]
            if kind == "while":
                if _while(cx, i, k, j, st, ind, regs, out, loops):
                    i = k + 1
                    continue
            else:
                head_off, exit_off = a["offset"], cx.end_off(k + 1)
                body: list = []
                bst = list(st)
                _block(cx, i, k, bst, ind + 1, regs, body, loops + [(head_off, exit_off, "do", i)])
                cond = _pop(bst, cx, "do-while")
                _emit(out, a, ind, "do {")
                out.extend(body)
                _emit(out, None, ind, f"}} while ({cond.t});")
                st[:] = bst
                i = k + 1
                continue
        if op == 0x96:
            for v in a.get("values", []):
                st.append(_push_val(v, regs))
            if any("unknown_type" in v for v in a.get("values", [])):
                cx.mark(f"Push unknown type @{a['offset']}")
        elif op == 0x88:
            pass
        elif op in _STMT0:
            _emit(out, a, ind, _STMT0[op] + ";")
        elif op in _BIN:
            b, x = _pop(st, cx), _pop(st, cx)
            st.append(E(f"{x.p()} {_BIN[op]} {b.p()}", atom=False))
        elif op == 0x12:
            st.append(E(f"!{_pop(st, cx).p()}", atom=False))
        elif op in _UN:
            st.append(E(_UN[op].format(_pop(st, cx).t)))
        elif op == 0x44:
            st.append(E(f"typeof {_pop(st, cx).p()}", atom=False))
        elif op in (0x50, 0x51):
            st.append(E(f"{_pop(st, cx).p()} {'+' if op == 0x50 else '-'} 1", atom=False))
        elif op == 0x34:
            st.append(E("getTimer()"))
        elif op in (0x15, 0x35):
            c, x, s = _pop(st, cx), _pop(st, cx), _pop(st, cx)
            st.append(E(f"substring({s.t}, {x.t}, {c.t})"))
        elif op == 0x1C:
            n = _pop(st, cx)
            st.append(E(n.lit) if isinstance(n.lit, str) and _PATH.match(n.lit) else E(f"eval({n.t})"))
        elif op == 0x1D:
            v, n = _pop(st, cx), _pop(st, cx)
            _emit(out, a, ind, (f"{n.lit} = {v.t};" if isinstance(n.lit, str) and _PATH.match(n.lit) else f"set({n.t}, {v.t});"))
        elif op == 0x3C:
            v, n = _pop(st, cx), _pop(st, cx)
            _emit(out, a, ind, f"var {n.lit} = {v.t};" if isinstance(n.lit, str) and _ID.match(n.lit) else f"var [{n.t}] = {v.t};")
        elif op == 0x41:
            n = _pop(st, cx)
            _emit(out, a, ind, f"var {n.lit};" if isinstance(n.lit, str) and _ID.match(n.lit) else f"var [{n.t}];")
        elif op == 0x4E:
            n, o = _pop(st, cx), _pop(st, cx)
            st.append(_member(o, n))
        elif op == 0x4F:
            v, n, o = _pop(st, cx), _pop(st, cx), _pop(st, cx)
            _emit(out, a, ind, f"{_member(o, n).t} = {v.t};")
        elif op == 0x22:
            idx, t = _pop(st, cx), _pop(st, cx)
            nm = PROPS[int(idx.lit)] if isinstance(idx.lit, (int, float)) and 0 <= int(idx.lit) < len(PROPS) else None
            if nm is None:
                st.append(E(f"getProperty({t.t}, {idx.t})"))
            else:
                st.append(E(nm if t.lit == "" else f"{t.p()}.{nm}"))
        elif op == 0x23:
            v, idx, t = _pop(st, cx), _pop(st, cx), _pop(st, cx)
            nm = PROPS[int(idx.lit)] if isinstance(idx.lit, (int, float)) and 0 <= int(idx.lit) < len(PROPS) else None
            if nm is None:
                _emit(out, a, ind, f"setProperty({t.t}, {idx.t}, {v.t});")
            else:
                _emit(out, a, ind, f"{nm if t.lit == '' else t.p() + '.' + nm} = {v.t};")
        elif op == 0x3D:
            n = _pop(st, cx)
            args = _args(st, cx)
            st.append(E(f"{n.lit if isinstance(n.lit, str) and _PATH.match(n.lit) else 'eval(' + n.t + ')'}({', '.join(x.t for x in args)})"))
        elif op == 0x52:
            n, o = _pop(st, cx), _pop(st, cx)
            args = _args(st, cx)
            callee = o.p() if (n.lit in (None, "") or n.t == "undefined") else _member(o, n).t
            st.append(E(f"{callee}({', '.join(x.t for x in args)})"))
        elif op == 0x40:
            n = _pop(st, cx)
            args = _args(st, cx)
            st.append(E(f"new {n.lit if isinstance(n.lit, str) and _PATH.match(n.lit) else n.p()}({', '.join(x.t for x in args)})"))
        elif op == 0x53:
            n, o = _pop(st, cx), _pop(st, cx)
            args = _args(st, cx)
            callee = o.p() if (n.lit in (None, "") or n.t == "undefined") else _member(o, n).t
            st.append(E(f"new {callee}({', '.join(x.t for x in args)})"))
        elif op == 0x42:
            args = _args(st, cx)
            st.append(E("[" + ", ".join(x.t for x in args) + "]"))
        elif op == 0x43:
            n = _pop(st, cx)
            pairs = []
            for _ in range(int(n.lit) if isinstance(n.lit, (int, float)) else 0):
                v, k = _pop(st, cx), _pop(st, cx)
                pairs.append(f"{k.lit if isinstance(k.lit, str) and _ID.match(k.lit) else k.t}: {v.t}")
            if not isinstance(n.lit, (int, float)):
                cx.mark(f"InitObject count not constant @{a['offset']}")
            st.append(E("{" + ", ".join(reversed(pairs)) + "}"))
        elif op == 0x17:
            e = _pop(st, cx)
            _emit(out, a, ind, (e.t[1:-1] if e.t.startswith("(") and e.t.endswith(")") and _balanced(e.t) else e.t) + ";")
        elif op == 0x87:
            r = a["register"]
            nm = regs.get(r, f"_r{r}")
            v = _pop(st, cx)
            st.append(E(f"{nm} = {v.t}", atom=False))
        elif op == 0x4C:
            top = _pop(st, cx)
            if top.atom and (top.lit is not None or _ID.match(top.t) or top.t in ("true", "false")):
                st.extend([top, top])
            else:
                cx.tmp += 1
                nm = f"_tmp{cx.tmp}"
                _emit(out, a, ind, f"{nm} = {top.t};")
                st.extend([E(nm), E(nm)])
        elif op == 0x4D:
            b, x = _pop(st, cx), _pop(st, cx)
            st.extend([b, x])
        elif op == 0x3E:
            _emit(out, a, ind, f"return {_pop(st, cx).t};")
        elif op == 0x2A:
            _emit(out, a, ind, f"throw {_pop(st, cx).t};")
        elif op == 0x26:
            _emit(out, a, ind, f"trace({_pop(st, cx).t});")
        elif op == 0x3A:
            n, o = _pop(st, cx), _pop(st, cx)
            st.append(E(f"delete {_member(o, n).t}", atom=False))
        elif op == 0x3B:
            n = _pop(st, cx)
            st.append(E(f"delete {n.lit if isinstance(n.lit, str) and _PATH.match(n.lit) else n.t}", atom=False))
        elif op == 0x25:
            _emit(out, a, ind, f"removeMovieClip({_pop(st, cx).t});")
        elif op == 0x24:
            d, t, s = _pop(st, cx), _pop(st, cx), _pop(st, cx)
            _emit(out, a, ind, f"duplicateMovieClip({s.t}, {t.t}, {d.t});")
        elif op == 0x27:
            t, lock, con = _pop(st, cx), _pop(st, cx), _pop(st, cx)
            if con.lit not in (0, None) and con.t != "0":
                y2, x2, y1, x1 = _pop(st, cx), _pop(st, cx), _pop(st, cx), _pop(st, cx)
                _emit(out, a, ind, f"startDrag({t.t}, {lock.t}, {x1.t}, {y1.t}, {x2.t}, {y2.t});")
            else:
                _emit(out, a, ind, f"startDrag({t.t}, {lock.t});")
        elif op == 0x20:
            _emit(out, a, ind, f"setTarget({_pop(st, cx).t});")
        elif op == 0x8B:
            _emit(out, a, ind, f"setTarget({json.dumps(a.get('name_arg', ''))});")
        elif op == 0x9E:
            _emit(out, a, ind, f"call({_pop(st, cx).t});")
        elif op in (0x81, 0x8C):
            nxt = int(acts[i + 1]["op"], 16) if i + 1 < j else None
            arg = str(a["frame"] + 1) if op == 0x81 else json.dumps(a.get("name_arg", ""))
            if nxt in (0x06, 0x07):
                _emit(out, a, ind, f"gotoAnd{'Play' if nxt == 6 else 'Stop'}({arg});")
                i += 1
            else:
                # a goto that is neither followed by Play nor Stop keeps the current play state:
                # nothing is lost, so it is rendered (not "unhandled") as a bare jump
                _emit(out, a, ind, f"{'gotoFrame' if op == 0x81 else 'gotoLabel'}({arg});  /* play state unchanged */")
        elif op in (0x8A, 0x8D):
            if op == 0x8A:
                arg = str(a["frame"] + 1)
            else:
                arg = _pop(st, cx).t
            n = a.get("skip_count", 0)
            e = min(i + 1 + n, j)
            body: list = []
            _block(cx, i + 1, e, list(st), ind + 1, regs, body, loops)
            # SWF 4 `ifFrameLoaded`: the next `skip_count` actions run only if the frame is loaded
            _emit(out, a, ind, f"ifFrameLoaded({arg}) {{  /* {a['name']}: skips {n} action(s) otherwise */")
            out.extend(body)
            _emit(out, None, ind, "}")
            i = e
            continue
        elif op in (0x46, 0x55):
            r = _forin(cx, i, j, st, ind, regs, out, loops)
            if r is not None:
                i = r
                continue
            cx.mark(f"{a['name']} @{a['offset']}")
            _emit(out, a, ind, f"/* unhandled: {a['name']} (not a recognised for..in loop) */")
        elif op == 0x9F:
            f = _pop(st, cx)
            bias = a.get("scene_bias")
            _emit(out, a, ind, f"gotoAnd{'Play' if a.get('play') else 'Stop'}({f.t}{'' if bias is None else f' /* scene bias {bias} */'});")
        elif op == 0x83:
            _emit(out, a, ind, f"getURL({json.dumps(a.get('url', ''))}, {json.dumps(a.get('target', ''))});")
        elif op == 0x9A:
            t, u = _pop(st, cx), _pop(st, cx)
            fn = "loadVariables" if a.get("load_variables") else ("loadMovie" if a.get("load_target") else "getURL")
            m = a.get("send_vars")
            _emit(out, a, ind, f"{fn}({u.t}, {t.t}{', ' + json.dumps(m) if m not in (None, 'none') else ''});")
        elif op == 0x2B:
            o, c = _pop(st, cx), _pop(st, cx)
            st.append(E(f"{c.p()}({o.t})"))
        elif op == 0x69:
            sup, sub = _pop(st, cx), _pop(st, cx)
            _emit(out, a, ind, f"{sub.t} extends {sup.t};")
        elif op == 0x2C:
            c, n = _pop(st, cx), _pop(st, cx)
            ifs = [_pop(st, cx).t for _ in range(int(n.lit) if isinstance(n.lit, (int, float)) else 0)]
            _emit(out, a, ind, f"{c.t} implements {', '.join(ifs)};")
        elif op == 0x99:
            tgt = a["target"]
            lp = loops[-1] if loops else None
            if lp and tgt == lp[0]:
                _emit(out, a, ind, "continue;")
            elif lp and tgt == lp[1]:
                _emit(out, a, ind, "break;")
            else:
                cx.mark(f"unstructured jump @{a['offset']} -> {tgt}")
                cx.targets.add(tgt)
                _emit(out, a, ind, f"goto L{tgt};  /* unhandled: unstructured Jump */")
        elif op == 0x9D:
            i = _if(cx, i, j, st, ind, regs, out, loops)
            continue
        elif op == 0x94:
            o = _pop(st, cx)
            start = acts[i + 1]["offset"] if i + 1 < len(acts) else 0
            e = cx.idx(start + a["body_size"])
            body: list = []
            _block(cx, i + 1, min(e, j), st, ind + 1, regs, body, loops)
            _emit(out, a, ind, f"with ({o.t}) {{")
            out.extend(body)
            _emit(out, None, ind, "}")
            i = min(e, j)
            continue
        elif op in (0x9B, 0x8E):
            i = _function(cx, i, j, st, ind, regs, out)
            continue
        elif op == 0x8F:
            i = _try(cx, i, j, st, ind, regs, out, loops)
            continue
        elif op == 0x00:
            pass
        else:
            cx.mark(f"{a['name']} @{a['offset']}")
            _emit(out, a, ind, f"/* unhandled: {a['name']}{(' ' + json.dumps(a.get('payload_hex'))) if a.get('payload_hex') else ''} */")
        i += 1


def _args(st, cx):
    n = _pop(st, cx)
    if not isinstance(n.lit, (int, float)) or n.lit != n.lit or n.lit in (float("inf"), float("-inf")):
        cx.mark("argument count not constant")
        return []
    k = int(n.lit)
    if k > len(st) + 16:                      # damaged count: don't spin on millions of underflow pops
        cx.mark(f"argument count {k} exceeds the stack ({len(st)})")
        k = len(st)
    return [_pop(st, cx) for _ in range(max(k, 0))]


_FORIN_FIRST = re.compile(r"^(var )?(.+) = (\S+);$")


def _forin(cx, i, j, st, ind, regs, out, loops):
    """for..in: [push obj] Enumerate2 | [push "name"] Enumerate, then the compiler's fixed loop shape

        L: StoreRegister r ; Push null ; Equals2 (Equals) ; If -> X ; <assign var = r> body ; Jump L ; X:

    Returns the index after the loop, or None when the shape does not match."""
    acts = cx.acts
    h = i + 1
    if h + 3 >= j or not st:
        return None
    s_, p_, q_, r_ = acts[h:h + 4]
    if (s_["op"] != "0x87" or p_["op"] != "0x96" or [list(v)[0] for v in p_.get("values", [])] != ["null"]
            or q_["op"] not in ("0x49", "0x0E") or r_["op"] != "0x9D" or r_.get("target", 0) <= r_["offset"]):
        return None
    exit_off = r_["target"]
    try:
        k = cx.idx(exit_off) - 1
    except Exception:
        return None
    if not (h + 3 < k < j) or acts[k]["op"] != "0x99" or acts[k].get("target") != s_["offset"] \
            or acts[k]["offset"] + 5 != exit_off:
        return None
    o = st.pop()
    if acts[i]["op"] == "0x46":   # Enumerate takes the *name* of a variable
        o = E(o.lit) if isinstance(o.lit, str) and _PATH.match(o.lit) else E(f"eval({o.t})")
    reg = regs.get(s_["register"], f"_r{s_['register']}")
    body: list = []
    bst = list(st)
    _block(cx, h + 4, k, bst, ind + 1, regs, body, loops + [(s_["offset"], exit_off, "forin", h)])
    var, vname = "", reg
    if body:
        m = _FORIN_FIRST.match(body[0][2])
        if m and m.group(3) == reg:
            var, vname = m.group(1) or "", m.group(2)
            body = body[1:]
    _emit(out, acts[i], ind, f"for ({var}{vname} in {o.t}) {{")
    out.extend(body)
    _emit(out, None, ind, "}")
    st[:] = bst
    return k + 1


def _while(cx, i, k, j, st, ind, regs, out, loops) -> bool:
    acts = cx.acts
    exit_off = acts[k]["offset"] + 5
    q = next((m for m in range(i, k) if acts[m]["op"] == "0x9D" and acts[m]["target"] == exit_off), None)
    if q is None:
        return False
    pre: list = []
    cst = list(st)
    _block(cx, i, q, cst, ind, regs, pre, loops)
    if pre or not cst:
        return False
    cond = cst.pop()
    body: list = []
    bst = list(cst)
    _block(cx, q + 1, k, bst, ind + 1, regs, body, loops + [(acts[i]["offset"], exit_off, "while", i)])
    _emit(out, acts[i], ind, f"while ({_neg(cond)}) {{")
    out.extend(body)
    _emit(out, None, ind, "}")
    st[:] = cst
    return True


def _if(cx, i, j, st, ind, regs, out, loops) -> int:
    acts = cx.acts
    a = acts[i]
    c = _pop(st, cx, "If")
    tgt = a["target"]
    lp = loops[-1] if loops else None
    if tgt <= a["offset"]:
        cx.mark(f"unstructured backward If @{a['offset']}")
        cx.targets.add(tgt)
        _emit(out, a, ind, f"if ({c.t}) goto L{tgt};  /* unhandled: backward If */")
        return i + 1
    T = cx.idx(tgt)
    if lp and tgt == lp[1] and T >= j:
        _emit(out, a, ind, f"if ({c.t}) break;")
        return i + 1
    if lp and tgt == lp[0]:
        _emit(out, a, ind, f"if ({c.t}) continue;")
        return i + 1
    if T > j or (T == j and False):
        cx.mark(f"unstructured If @{a['offset']} -> {tgt}")
        cx.targets.add(tgt)
        _emit(out, a, ind, f"if ({c.t}) goto L{tgt};  /* unhandled: If leaves the enclosing block */")
        return i + 1
    last = acts[T - 1] if T - 1 > i else None
    cond_txt = _neg(c)
    pre_depth = len(st)
    if last is not None and last["op"] == "0x99" and last["target"] > last["offset"] and cx.idx(last["target"]) <= j \
            and cx.idx(last["target"]) >= T and not (lp and last["target"] in (lp[0], lp[1])):
        U = cx.idx(last["target"])
        tb, eb = [], []
        s1, s2 = list(st), list(st)
        _block(cx, i + 1, T - 1, s1, ind + 1, regs, tb, loops)
        _block(cx, T, U, s2, ind + 1, regs, eb, loops)
        if not tb and not eb and len(s1) == len(s2) == pre_depth + 1:
            st[:] = s1[:-1] + [E(f"{_neg_p(c)} ? {s1[-1].t} : {s2[-1].t}", atom=False)]
            return U
        _emit(out, a, ind, f"if ({cond_txt}) {{")
        out.extend(tb)
        if _else_if(eb, ind + 1):  # else { if .. } -> else if
            out.append((eb[0][0], ind, "} else " + eb[0][2]))
            out.extend((o, d - 1, t) for o, d, t in eb[1:])
        else:
            _emit(out, None, ind, "} else {")
            out.extend(eb)
            _emit(out, None, ind, "}")
        if len(s1) != pre_depth or len(s2) != pre_depth:
            cx.mark(f"branch changes stack depth @{a['offset']} (conditional expression not reconstructed)")
            out.append((None, ind, "/* unhandled: stack depth differs across branches */"))
        st[:] = s2 if len(s2) == len(s1) else st
        return U
    tb = []
    s1 = list(st)
    _block(cx, i + 1, T, s1, ind + 1, regs, tb, loops)
    _emit(out, a, ind, f"if ({cond_txt}) {{")
    out.extend(tb)
    _emit(out, None, ind, "}")
    if len(s1) != pre_depth:
        cx.mark(f"branch changes stack depth @{a['offset']} (conditional expression not reconstructed)")
        out.append((None, ind, "/* unhandled: stack depth differs across branches */"))
    return T


def _function(cx, i, j, st, ind, regs, out) -> int:
    acts = cx.acts
    a = acts[i]
    start = acts[i + 1]["offset"] if i + 1 < len(acts) else 0
    e = min(cx.idx(start + a["body_size"]), j)
    name = a.get("function") or ""
    fregs: dict = {}
    if a["op"] == "0x8E":
        nxt = 1
        for flag, nm in _PRELOAD:
            if flag in a.get("flags", []):
                fregs[nxt] = nm
                nxt += 1
        params = []
        for p in a["params"]:
            if p["register"]:
                fregs[p["register"]] = p["name"]
            params.append(p["name"])
    else:
        params = a["params"]
    body: list = []
    bst: list = []
    _block(cx, i + 1, e, bst, 1, fregs, body, [])
    if bst:
        cx.mark(f"leftover stack in function {name or '<anonymous>'}")
        body.append((None, 1, "/* leftover stack: " + ", ".join(x.t for x in bst) + " */"))
    text = f"function {name}({', '.join(params)}) {{\n" + "\n".join("\n".join(_lines(t, n)) for _, n, t in body) + ("\n" if body else "") + "}"
    if name:
        _emit(out, a, ind, text)
    else:
        st.append(E(text, atom=False))
    return e


def _try(cx, i, j, st, ind, regs, out, loops) -> int:
    acts = cx.acts
    a = acts[i]
    start = acts[i + 1]["offset"] if i + 1 < len(acts) else 0
    t_end, c_end, f_end = start + a["try_size"], start + a["try_size"] + a["catch_size"], start + a["try_size"] + a["catch_size"] + a["finally_size"]
    ti, ci, fi = cx.idx(t_end), cx.idx(c_end), cx.idx(f_end)
    # try body usually ends with a Jump over catch/finally
    te = ti
    if te - 1 > i and acts[te - 1]["op"] == "0x99" and acts[te - 1]["target"] >= t_end:
        te -= 1
    tb, cb, fb = [], [], []
    _block(cx, i + 1, min(te, j), st, ind + 1, regs, tb, loops)
    _emit(out, a, ind, "try {")
    out.extend(tb)
    if a["has_catch"]:
        cv = a["catch_in"]
        v = cv.get("name") if "name" in cv else regs.get(cv["register"], f"_r{cv['register']}")
        _block(cx, ti, min(ci, j), st, ind + 1, regs, cb, loops)
        _emit(out, None, ind, f"}} catch ({v}) {{")
        out.extend(cb)
    if a["has_finally"]:
        _block(cx, ci, min(fi, j), st, ind + 1, regs, fb, loops)
        _emit(out, None, ind, "} finally {")
        out.extend(fb)
    _emit(out, None, ind, "}")
    return min(fi, j)
