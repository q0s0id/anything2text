"""AVM2 (ActionScript 3 / DoABC) method bodies -> readable pseudocode.

Same approach as the AVM1 pass (swf_avm1_decompile.py): a symbolic stack machine rebuilds
expressions with multinames resolved through the ABC constant pool; forward conditional jumps become
if/else (and ``&&``/``||``/``?:`` when the branch only produces a value), ``jump L; body; L: cond;
iftrue body`` becomes while, ``label; body; cond; iftrue label`` becomes do-while, exception records
become try/catch.  Anything that cannot be rebuilt faithfully is marked ``/* unhandled: ... */`` (or
``goto Lnnn``) and counted in ``unhandled``; the raw listing stays next to it.
"""
from __future__ import annotations

import struct

from .swf_avm import AVM2_OPS, _R

_BIN = {"add": "+", "subtract": "-", "multiply": "*", "divide": "/", "modulo": "%", "lshift": "<<", "rshift": ">>",
        "urshift": ">>>", "bitand": "&", "bitor": "|", "bitxor": "^", "equals": "==", "strictequals": "===",
        "lessthan": "<", "lessequals": "<=", "greaterthan": ">", "greaterequals": ">=", "instanceof": "instanceof",
        "in": "in", "add_i": "+", "subtract_i": "-", "multiply_i": "*", "astypelate": "as", "istypelate": "is"}
# conditional jumps: op -> (operands popped, condition under which the jump is taken)
_IF2 = {"ifeq": "==", "ifne": "!=", "iflt": "<", "ifle": "<=", "ifgt": ">", "ifge": ">=", "ifstricteq": "===",
        "ifstrictne": "!==", "ifnlt": "!<", "ifnle": "!<=", "ifngt": "!>", "ifnge": "!>="}
_NEG = {"==": "!=", "!=": "==", "===": "!==", "!==": "===", "<": "!<", "<=": "!<=", ">": "!>", ">=": "!>=",
        "!<": "<", "!<=": "<=", "!>": ">", "!>=": ">="}
_SILENT = {"label", "nop", "pushscope", "popscope", "pushwith", "debug", "debugline", "debugfile", "timestamp", "kill",
           "bkpt", "bkptline", "checkfilter", "coerce_a", "dxnslate"}
_PASS = {"coerce", "coerce_b", "coerce_i", "coerce_d", "coerce_s", "coerce_u", "coerce_o", "convert_s", "convert_i",
         "convert_u", "convert_d", "convert_b", "convert_o", "esc_xelem", "esc_xattr", "sxi1", "sxi8", "sxi16"}
_COND = set(_IF2) | {"iftrue", "iffalse"}


class V(str):
    """Stack value. kind: '' plain expression, 'scope' (findprop/global/scope object: members print bare),
    'act' (activation / catch scope: slots print by trait name)."""
    kind = ""
    call = False
    prec = None  # operator precedence of the outermost operator (None: unknown, judged by _p's text heuristic)


# JS/AS3 binary operator precedence (higher binds tighter)
_PREC = {"||": 4, "&&": 5, "|": 6, "^": 7, "&": 8, "==": 9, "!=": 9, "===": 9, "!==": 9, "<": 10, ">": 10, "<=": 10,
         ">=": 10, "instanceof": 10, "in": 10, "is": 10, "as": 10, "<<": 11, ">>": 11, ">>>": 11, "+": 12, "-": 12,
         "*": 13, "/": 13, "%": 13}
_ATOM, _UNARY = 20, 14


def v(t, kind="", call=False, prec=None):
    x = V(t); x.kind = kind; x.call = call; x.prec = _ATOM if call and prec is None else prec; return x


class _Unh(Exception):
    pass


class _Stop(Exception):
    pass


def _decode(abc, code: bytes):
    """-> list of (off, name, raw operands, next_off)."""
    r = _R(code)
    out = []
    while r.p < len(code):
        off = r.p
        op = r.u8()
        nm, ops = AVM2_OPS.get(op, (f"op_0x{op:02X}", ""))
        a = []
        try:
            for o in ops:
                if o == "o":
                    d = r.s24(); a.append(r.p + d)
                elif o == "L":
                    d = r.s24(); n = r.u30(); a.append((off + d, [off + r.s24() for _ in range(n + 1)]))
                elif o in "Bb":
                    x = r.u8(); a.append(x - 256 if (o == "B" and x > 127) else x)
                else:
                    a.append(r.u30())
        except (IndexError, struct.error):
            out.append((off, "truncated", [], len(code)))
            break
        out.append((off, nm, a, r.p))
    return out


class _M:
    def __init__(self, abc, mi, body):
        self.abc, self.body = abc, body
        self.ins = _decode(abc, body["code"])
        self.idx = {x[0]: i for i, x in enumerate(self.ins)}
        self.end = len(body["code"])
        self.unhandled: list[str] = []
        m = abc.methods[mi]
        names = m["param_names"]
        self.loc = {0: "this"}
        for i in range(len(m["param_types"])):
            self.loc[i + 1] = abc.strings[names[i]] if i < len(names) and names[i] and names[i] < len(abc.strings) else f"arg{i + 1}"
        if m["flags"] & 0x05:
            self.loc[len(m["param_types"]) + 1] = "rest" if m["flags"] & 0x04 else "arguments"
        for off, nm, a, _ in self.ins:  # debug register names
            if nm == "debug" and len(a) == 4 and a[0] == 1 and a[1] < len(abc.strings) and abc.strings[a[1]]:
                self.loc.setdefault(a[2] + 1, abc.strings[a[1]])
        self.slots = {}
        for t in body.get("traits") or []:
            if "slot_id" in t:
                self.slots[t["slot_id"]] = abc.mn(t["name"]).split("::")[-1]
        self.alias: dict = {}
        self.scopes: list = []
        self.catchname = "exception"
        self.depth = 0

    def mark(self, why):
        self.unhandled.append(why)
        return f"/* unhandled: {why} */"

    def lname(self, n):
        return self.loc.get(n, f"_loc{n}")

    def s(self, i):
        return self.abc.strings[i] if 0 < i < len(self.abc.strings) else "?"

    # ---- multinames with runtime parts
    def prop(self, st, mi, obj_pop=True):
        """pop runtime name parts then the object; -> access text."""
        mnl = self.abc.multinames
        kind = mnl[mi][0] if 0 < mi < len(mnl) else "QName"
        late = None
        if kind in ("MultinameL", "RTQNameL"):
            late = self.pop(st)
        if kind in ("RTQName", "RTQNameL"):
            self.pop(st)
        name = self.abc.mn(mi).split("::")[-1] if kind not in ("MultinameL", "RTQNameL") else None
        obj = self.pop(st) if obj_pop else v("", "scope")
        if late is not None:
            return f"{obj}[{late}]" if obj.kind != "scope" else f"[{late}]"
        if obj.kind == "scope" or obj == "":
            return name
        return f"{obj}.{name}"

    def pop(self, st):
        if not st:
            raise _Unh("stack underflow")
        return st.pop()

    def args(self, st, n):
        a = [self.pop(st) for _ in range(n)][::-1]
        return ", ".join(a)

    # ---- structuring
    def block(self, start, end, st, ctx, out, ind):
        self.depth += 1
        if self.depth > 150:
            raise _Unh("nesting too deep")
        try:
            i = self.idx.get(start)
            if i is None and start < end:
                out.append("  " * ind + self.mark(f"jump into the middle of an instruction at {start}"))
                return
            n = len(self.ins)
            while i is not None and i < n and self.ins[i][0] < end:
                i = self.step(i, end, st, ctx, out, ind)
        finally:
            self.depth -= 1

    def jump_text(self, tgt, ctx):
        for c, b in reversed(ctx.get("loops", [])):
            if tgt == b:
                return "break;"
            if tgt == c:
                return "continue;"
        if tgt in ctx.get("quiet", ()):
            return ""
        return None

    def try_at(self, off):
        return [e for e in self.body["exceptions"] if e["from"] == off]

    def step(self, i, end, st, ctx, out, ind):
        off, nm, a, nxt = self.ins[i]
        pad = "  " * ind
        emit = lambda t: out.append(pad + t)
        # try/catch starting here (outermost range first)
        exs = [e for e in self.try_at(off) if e["to"] <= end and (off, e["to"]) not in ctx.get("tries", set())]
        if exs:
            to = max(e["to"] for e in exs)
            grp = sorted([e for e in exs if e["to"] == to], key=lambda e: e["target"])
            j = self.idx.get(to)
            while j is not None and j < len(self.ins) and self.ins[j][1] in ("debugline", "debugfile", "nop", "label", "debug") and self.ins[j][0] < grp[0]["target"]:
                j += 1
            if j is None or j >= len(self.ins) or self.ins[j][1] != "jump" or not st == []:
                emit(self.mark(f"try block at {off} not in compiler shape"))
                ctx2 = dict(ctx); ctx2["tries"] = ctx.get("tries", set()) | {(off, to)}
                return self._linear(i, end, st, ctx2, out, ind)
            lend = self.ins[j][2][0]
            fin = self.finally_switch(grp, lend, end)
            ctx2 = dict(ctx); ctx2["tries"] = ctx.get("tries", set()) | {(off, to)}
            ctx2["quiet"] = set(ctx.get("quiet", ())) | {lend}
            tb = []
            self.block(off, to, [], ctx2, tb, ind + 1)
            p1 = pad + "  "
            tops = [x for x in tb if x.startswith(p1) and not x.startswith(p1 + " ")]
            if (fin is not None and tb and tb[0] == p1 + "try {" and tb[-1] == p1 + "}" and tops.count(p1 + "}") == 1
                    and all(x.startswith(p1 + "} catch (") for x in tops[1:-1])):  # try {try {} catch {}} finally {}
                out.extend(x[2:] for x in tb[:-1])
            else:
                emit("try {"); out.extend(tb)
            targets = [e["target"] for e in grp]
            for k, e in enumerate(grp):
                hend = targets[k + 1] if k + 1 < len(targets) else lend
                vn = self.abc.mn(e["var_name"]).split("::")[-1]
                ty = self.abc.mn(e["exc_type"]).split("::")[-1]
                if vn == "*" and ty == "*":
                    if fin is not None:
                        continue
                    emit("} catch (*) {  // finally / rethrow handler")
                else:
                    emit(f"}} catch ({vn}:{ty}) {{")
                self.scopes = []
                self.catchname = vn if vn != "*" else "exception"
                self.block(e["target"], min(hend, end), [v(self.catchname)], ctx2, out, ind + 1)
            if fin is not None:
                emit("} finally {")
                self.block(lend, self.ins[fin][0], [], ctx, out, ind + 1)
                emit("}")
                return self.idx.get(self.ins[fin][3], len(self.ins))
            emit("}")
            if lend > end:
                emit(self.mark(f"try end {lend} beyond the enclosing block"))
                return len(self.ins)
            return self.idx.get(lend, len(self.ins))
        return self._linear(i, end, st, ctx, out, ind)

    def finally_switch(self, grp, lend, end):
        """ASC try/finally: a catch(*) rethrow handler, the finally body after the try at lend, then
        ``lookupswitch default -> next; cases 0 -> (rethrow inside the handler)`` dispatching on the return
        address.  -> index of that lookupswitch, or None."""
        h = [e for e in grp if self.abc.mn(e["var_name"]).split("::")[-1] == "*" and self.abc.mn(e["exc_type"]).split("::")[-1] == "*"]
        if len(h) != 1 or lend not in self.idx:
            return None
        for k in range(self.idx[lend], len(self.ins)):
            o, n, a, nx = self.ins[k]
            if o >= end or n in ("jump", "returnvalue", "returnvoid", "throw") or n in _COND:
                return None
            if n == "lookupswitch":
                dflt, cases = a[0]
                if dflt == nx and len(cases) == 1 and h[0]["target"] <= cases[0] < lend:
                    return k
                return None
        return None

    def _linear(self, i, end, st, ctx, out, ind):
        off, nm, a, nxt = self.ins[i]
        pad = "  " * ind
        emit = lambda t: out.append(pad + t)
        try:
            return self._op(i, off, nm, a, nxt, end, st, ctx, out, ind, emit)
        except _Unh as e:
            emit(self.mark(f"{e} at {off} ({nm})"))
            st.clear()
            return i + 1

    def cond_of(self, nm, st):
        """pop the operands of a conditional jump; -> jump-taken condition (text, op or None)."""
        if nm == "iftrue":
            return self.pop(st), None
        if nm == "iffalse":
            return self.pop(st), "!"
        b = self.pop(st); a = self.pop(st)
        return (a, b), _IF2[nm]

    @staticmethod
    def render(c, op, negate=False):
        if op is None or op == "!":
            truth = (op is None) != negate
            return str(c) if truth else (f"!{c}" if _simple(c) else f"!({c})")
        if negate:
            op = _NEG[op]
        a, b = c
        pr = _PREC[op.lstrip("!") if op.startswith("!") and len(op) > 1 and op[1] in "<>" else op]
        a, b = _p(a, pr), _p(b, pr, True)
        if op in ("!<", "!<=", "!>", "!>="):
            return f"!({a} {op[1:]} {b})"
        return f"{a} {op} {b}"

    def find_back(self, start_i, end, tgt):
        """first conditional jump in [start_i, end) whose target is tgt."""
        for k in range(start_i, len(self.ins)):
            o, n, a, _ = self.ins[k]
            if o >= end:
                break
            if n in _COND and a and a[0] == tgt:
                return k
        return None

    def _op(self, i, off, nm, a, nxt, end, st, ctx, out, ind, emit):
        pop, push = (lambda: self.pop(st)), st.append
        if nm in _SILENT:
            if nm == "popscope" and self.scopes:
                self.scopes.pop()
            if nm in ("pushscope", "pushwith"):
                x = pop()
                self.scopes.append(x)
                if nm == "pushwith":
                    emit(self.mark(f"with ({x}) at {off}"))
            if nm == "label":  # do-while head?
                k = None
                for kk in range(i + 1, len(self.ins)):
                    o, n2, a2, _ = self.ins[kk]
                    if o >= end:
                        break
                    if n2 in _COND and a2 and a2[0] == off:
                        k = kk
                if k is not None and not ctx.get("loop_head") == off:
                    after = self.ins[k][3]
                    body, bst = [], list(st)
                    ctx2 = dict(ctx); ctx2["loops"] = ctx.get("loops", []) + [(None, after)]
                    self.block(nxt, self.ins[k][0], bst, ctx2, body, ind + 1)
                    c, op = self.cond_of(self.ins[k][1], bst)
                    emit("do {"); out.extend(body); emit(f"}} while ({self.render(c, op)});")
                    return self.idx.get(after, len(self.ins))
            return i + 1
        if nm in _PASS:
            if not st:
                raise _Unh("stack underflow")
            return i + 1
        if nm == "jump":
            t = a[0]
            if off < t < end + 1 and t <= end:
                k = self.find_back(self.idx.get(t, len(self.ins)), end, nxt)
                if k is not None:  # while loop
                    after = self.ins[k][3]
                    cst = list(st); pre = []
                    self.block(t, self.ins[k][0], cst, ctx, pre, ind)
                    c, op = self.cond_of(self.ins[k][1], cst)
                    if pre:
                        out.extend(pre); emit(self.mark(f"statements in loop condition at {t}"))
                    ctx2 = dict(ctx); ctx2["loops"] = ctx.get("loops", []) + [(t, after)]; ctx2["loop_head"] = nxt
                    body = []
                    self.block(nxt, t, list(st), ctx2, body, ind + 1)
                    emit(_for_in(out, "  " * ind, c, op, body) or f"while ({self.render(c, op)}) {{")
                    out.extend(body)
                    emit("}")
                    return self.idx.get(after, len(self.ins))
            jt = self.jump_text(t, ctx)
            if jt is None:
                if t >= end and t == ctx.get("fall"):
                    return len(self.ins)
                emit(f"goto L{t};  " + self.mark(f"unstructured jump at {off} -> {t}"))
            elif jt:
                emit(jt)
            # skip dead code to end of block
            return i + 1
        if nm in _COND:
            t = a[0]
            j = i - 1
            while j > 0 and self.ins[j][1] in _PASS:
                j -= 1
            prev = self.ins[j][1] if i else ""
            c, op = self.cond_of(nm, st)
            # && / || : value; dup; iftrue/iffalse L; pop; rhs; L:
            if nm in ("iftrue", "iffalse") and prev == "dup" and nxt < t <= end and self.ins[i + 1][1] == "pop" and st:
                lhs = pop()
                rst = list(st); body = []
                self.block(self.ins[i + 1][3], t, rst, ctx, body, ind)
                if body or len(rst) != len(st) + 1:
                    raise _Unh("short-circuit operand with statements")
                o = '||' if nm == 'iftrue' else '&&'
                push(v(f"{_p(lhs, _PREC[o])} {o} {_p(rst[-1], _PREC[o], True)}", prec=_PREC[o]))
                return self.idx.get(t, len(self.ins))
            jt = self.jump_text(t, ctx)
            if t > off and t <= end and jt is None:
                ti = self.idx.get(t)
                if ti is None:
                    raise _Unh("branch into an instruction")
                last = self.ins[ti - 1]
                els = None
                if last[1] == "jump" and t < last[2][0] <= end and last[0] >= nxt and self.jump_text(last[2][0], ctx) is None:
                    els = last[2][0]
                then_end = last[0] if els is not None else t
                tb, tst = [], list(st)
                ctx2 = dict(ctx); ctx2["fall"] = els if els is not None else t
                self.block(nxt, then_end, tst, ctx2, tb, ind + 1)
                cond = self.render(c, op, negate=True)
                if els is not None:
                    eb, est = [], list(st)
                    self.block(t, els, est, ctx2, eb, ind + 1)
                    if not tb and not eb and len(tst) == len(st) + 1 and len(est) == len(st) + 1:
                        push(v(f"({cond} ? {tst[-1]} : {est[-1]})", prec=_ATOM))
                        return self.idx.get(els, len(self.ins))
                    if len(tst) != len(st) or len(est) != len(st):
                        emit(self.mark(f"branch at {off} changes stack depth"))
                    emit(f"if ({cond}) {{"); out.extend(tb)
                    if _else_if(eb, "  " * ind + "  "):
                        out.append("  " * ind + "} else " + eb[0].lstrip()); out.extend(x[2:] for x in eb[1:])
                    else:
                        emit("} else {"); out.extend(eb); emit("}")
                    return self.idx.get(els, len(self.ins))
                if len(tst) != len(st):
                    emit(self.mark(f"branch at {off} changes stack depth"))
                emit(f"if ({cond}) {{"); out.extend(tb); emit("}")
                return ti
            if jt is not None:
                emit(f"if ({self.render(c, op)}) {jt}" if jt else f"if ({self.render(c, op)}) {{}}")
                return i + 1
            emit(f"if ({self.render(c, op)}) goto L{t};  " + self.mark(f"unstructured branch at {off} -> {t}"))
            return i + 1
        A = self.abc
        if nm in ("pushbyte", "pushshort"):
            push(v(str(a[0] if nm == "pushbyte" else (a[0] - (1 << 30) if a[0] & 0x20000000 else a[0])))); return i + 1
        if nm == "pushint":
            push(v(str(A.ints[a[0]] if a[0] < len(A.ints) else "?"))); return i + 1
        if nm == "pushuint":
            push(v(str(A.uints[a[0]] if a[0] < len(A.uints) else "?"))); return i + 1
        if nm == "pushdouble":
            d = A.doubles[a[0]] if a[0] < len(A.doubles) else float("nan")
            push(v(repr(int(d)) if d == d and d not in (float("inf"), float("-inf")) and d == int(d) else repr(d))); return i + 1
        if nm == "pushstring":
            push(v(_q(self.s(a[0])), prec=_ATOM)); return i + 1
        lits = {"pushtrue": "true", "pushfalse": "false", "pushnull": "null", "pushundefined": "undefined", "pushnan": "NaN"}
        if nm in lits:
            push(v(lits[nm])); return i + 1
        if nm == "pushnamespace":
            push(v(f"namespace({A.ns(a[0])!r})")); return i + 1
        if nm.startswith("getlocal"):
            n = int(nm[-1]) if nm[-1].isdigit() else a[0]
            push(self.alias.get(n) or v(self.lname(n), prec=_ATOM)); return i + 1
        if nm.startswith("setlocal"):
            n = int(nm[-1]) if nm[-1].isdigit() else a[0]
            x = pop()
            if x.kind in ("act", "scope", "catch"):
                self.alias[n] = x; return i + 1
            emit(f"{self.lname(n)} = {x};"); return i + 1
        if nm in ("inclocal", "declocal", "inclocal_i", "declocal_i"):
            emit(f"{self.lname(a[0])}{'++' if nm.startswith('inc') else '--'};"); return i + 1
        if nm in ("findpropstrict", "findproperty", "finddef"):
            push(v("", "scope")); return i + 1
        if nm == "getlex":
            push(v(A.mn(a[0]).split("::")[-1], prec=_ATOM)); return i + 1
        if nm in ("getglobalscope", "getouterscope"):
            push(v("", "scope")); return i + 1
        if nm == "getscopeobject":
            push(self.scopes[a[0]] if a[0] < len(self.scopes) and self.scopes[a[0]].kind in ("act", "catch") else v("", "act" if a[0] >= 1 else "scope")); return i + 1
        if nm == "newactivation":
            push(v("", "act")); return i + 1
        if nm == "newcatch":
            push(v("", "catch")); return i + 1
        if nm == "getproperty":
            push(v(self.prop(st, a[0]), prec=_ATOM)); return i + 1
        if nm in ("setproperty", "initproperty"):
            val = pop(); emit(f"{self.prop(st, a[0])} = {val};"); return i + 1
        if nm == "deleteproperty":
            push(v(f"delete {self.prop(st, a[0])}")); return i + 1
        if nm == "getdescendants":
            mnm = A.mn(a[0]).split("::")[-1]; o = pop() if A.multinames[a[0]][0] not in ("MultinameL", "RTQNameL") else (pop(), pop())[1]
            push(v(f"{o}..{mnm}")); return i + 1
        if nm in ("getsuper", "setsuper"):
            val = pop() if nm == "setsuper" else None
            p = self.prop(st, a[0]); p = "super." + p.split(".")[-1] if "." in p else "super." + p
            if val is None:
                push(v(p))
            else:
                emit(f"{p} = {val};")
            return i + 1
        if nm in ("callproperty", "callproplex", "callpropvoid", "constructprop", "callsuper", "callsupervoid"):
            ar = self.args(st, a[1]); p = self.prop(st, a[0])
            if nm.startswith("callsuper"):
                p = "super." + p.split(".")[-1]
            e = f"new {p}({ar})" if nm == "constructprop" else f"{p}({ar})"
            if nm.endswith("void"):
                emit(e + ";")
            else:
                push(v(e, call=True))
            return i + 1
        if nm in ("callmethod", "callstatic"):
            ar = self.args(st, a[1]); o = pop()
            push(v(f"{o}.method#{a[0]}({ar})", call=True)); return i + 1
        if nm == "call":
            ar = self.args(st, a[0]); recv = pop(); f = pop()
            push(v(f"{_p(f)}({ar})" + ("" if recv in ("this", "null", "") else f" /* this={recv} */"), call=True)); return i + 1
        if nm == "construct":
            ar = self.args(st, a[0]); o = pop(); push(v(f"new {_p(o)}({ar})", call=True)); return i + 1
        if nm == "constructsuper":
            ar = self.args(st, a[0]); pop(); emit(f"super({ar});"); return i + 1
        if nm == "applytype":
            ar = self.args(st, a[0]); o = pop(); push(v(f"{o}.<{ar}>")); return i + 1
        if nm == "newobject":
            kv = [pop() for _ in range(2 * a[0])][::-1]
            push(v("{" + ", ".join(f"{kv[j]}: {kv[j + 1]}" for j in range(0, len(kv), 2)) + "}")); return i + 1
        if nm == "newarray":
            push(v("[" + self.args(st, a[0]) + "]", prec=_ATOM)); return i + 1
        if nm == "newfunction":
            push(v(f"function method#{a[0]}")); return i + 1
        if nm == "newclass":
            pop(); ci = a[0]
            push(v(f"class {A.mn(A.instances[ci]['name']).split('::')[-1] if ci < len(A.instances) else ci}")); return i + 1
        if nm in ("getslot", "getglobalslot"):
            o = pop() if nm == "getslot" else v("", "scope")
            sn = self.slots.get(a[0]) if o.kind == "act" else (self.catchname if o.kind == "catch" else None)
            push(v(sn or f"{o or 'global'}.slot{a[0]}", prec=_ATOM)); return i + 1
        if nm in ("setslot", "setglobalslot"):
            val = pop(); o = pop() if nm == "setslot" else v("", "scope")
            if o.kind == "catch" or (o.kind == "act" and a[0] not in self.slots):
                return i + 1  # catch-scope bookkeeping
            sn = self.slots.get(a[0]) if o.kind == "act" else None
            emit(f"{sn or (o or 'global') + '.slot' + str(a[0])} = {val};"); return i + 1
        if nm in _BIN:
            b = pop(); x = pop(); o = _BIN[nm]; pr = _PREC[o]
            push(v(f"{_p(x, pr)} {o} {_p(b, pr, True)}", prec=pr)); return i + 1
        un = {"not": "!{}", "negate": "-{}", "negate_i": "-{}", "bitnot": "~{}", "increment": "{} + 1", "increment_i": "{} + 1",
              "decrement": "{} - 1", "decrement_i": "{} - 1", "typeof": "typeof {}"}
        if nm in un:
            pr = 12 if "{} " in un[nm] else _UNARY
            push(v(un[nm].format(_p(pop(), pr)), prec=pr)); return i + 1
        if nm in ("astype", "istype"):
            push(v(f"{_p(pop(), 10)} {'as' if nm == 'astype' else 'is'} {A.mn(a[0]).split('::')[-1]}", prec=10)); return i + 1
        if nm == "dup":
            x = pop(); push(x); push(x); return i + 1
        if nm == "swap":
            x = pop(); y = pop(); push(x); push(y); return i + 1
        if nm == "pop":
            x = pop()
            if x.call or x.startswith("delete "):
                emit(f"{x};")
            return i + 1
        if nm == "returnvoid":
            if not (ctx.get("top") and nxt >= self.end):
                emit("return;")
            return i + 1
        if nm == "returnvalue":
            emit(f"return {pop()};"); return i + 1
        if nm == "throw":
            emit(f"throw {pop()};"); return i + 1
        if nm == "dxns":
            emit(f"default xml namespace = {_q(self.s(a[0]))};"); return i + 1
        if nm in ("hasnext", "nextname", "nextvalue"):
            ix = pop(); o = pop(); push(v(f"{nm}({o}, {ix})")); return i + 1
        if nm == "hasnext2":
            push(v(f"hasnext2({self.lname(a[0])}, {self.lname(a[1])})")); return i + 1
        if nm in ("li8", "li16", "li32", "lf32", "lf64"):
            push(v(f"{nm}({pop()})")); return i + 1
        if nm in ("si8", "si16", "si32", "sf32", "sf64"):
            ad = pop(); val = pop(); emit(f"{nm}({ad}, {val});"); return i + 1
        raise _Unh(f"opcode {nm}")


def _simple(x):
    return all(ch.isalnum() or ch in "_.$" for ch in x)


def _p(x, p=17, right=False):
    """parenthesise x as an operand of an operator of precedence p (right operand: equal precedence wraps too)."""
    xp = getattr(x, "prec", None)
    if xp is not None:
        return str(x) if (xp > p or (xp == p and not right)) else f"({x})"
    s = str(x)
    if _simple(s) or (s[:1] in "\"'[{" and s[-1:] in "\"']}") or (s.endswith(")") and s.count("(") == 1 and not s.startswith("(") and _simple(s.split("(")[0])):
        return s
    return f"({s})"


def _for_in(out, pad, c, op, body):
    """while (hasnext2(O, I)) { X = nextname/nextvalue(O, I); ... } -> for (X in obj) / for each (X in obj);
    drops the ``I = 0; O = obj;`` set-up just before the loop.  Edits out/body in place; -> header or None."""
    import re
    m = re.fullmatch(r"hasnext2\((\S+), (\S+)\)", str(c)) if op is None else None
    if not m or not body:
        return None
    o, ix = m.groups()
    b = re.fullmatch(r"(\s*)(.+?) = next(name|value)\(" + re.escape(o) + ", " + re.escape(ix) + r"\);", body[0])
    if not b:
        return None
    obj = o
    tail = out[-2:]
    if len(tail) == 2 and {tail[0], tail[1]} & {f"{pad}{ix} = 0;"} and any(x.startswith(f"{pad}{o} = ") for x in tail):
        obj = next(x for x in tail if x.startswith(f"{pad}{o} = "))[len(pad) + len(o) + 3:-1]
        del out[-2:]
    del body[0]
    return f"for{' each' if b.group(3) == 'value' else ''} ({b.group(2)} in {obj}) {{"


def _else_if(eb, pad1):
    """else body that is exactly one if-statement (with its else / else-if arms) -> foldable to ``else if``."""
    if not eb or not eb[0].startswith(pad1 + "if (") or not eb[0].endswith("{") or eb[-1] != pad1 + "}":
        return False
    for x in eb[1:]:
        if x.startswith(pad1) and not x.startswith(pad1 + " ") and not (x == pad1 + "}" or x == pad1 + "} else {" or x.startswith(pad1 + "} else if (")):
            return False
    # the first closing brace at pad1 level must be followed only by else arms
    tops = [k for k, x in enumerate(eb) if x.startswith(pad1) and not x.startswith(pad1 + " ")]
    return all(eb[k] != pad1 + "}" for k in tops[1:-1])


def _q(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r") + '"'


def decompile_method(abc, mi: int, body: dict) -> dict:
    """-> {"pseudocode": str, "unhandled": [..]} for one method body (never raises)."""
    try:
        m = _M(abc, mi, body)
    except Exception as e:  # noqa: BLE001
        return {"pseudocode": f"/* decompiler error: {type(e).__name__}: {e} */", "unhandled": [f"decoder error {type(e).__name__}"]}
    out: list = []
    st: list = []
    try:
        m.block(0, m.end, st, {"top": True}, out, 0)
        if st:
            out.append(m.mark("leftover stack: " + ", ".join(x or "<scope>" for x in st)))
    except _Unh as e:
        out.append(m.mark(str(e)))
    except RecursionError:
        out.append(m.mark("recursion limit"))
    except Exception as e:  # noqa: BLE001 - never break conversion
        out.append(m.mark(f"decompiler error {type(e).__name__}: {e}"))
    return {"pseudocode": "\n".join(out), "unhandled": m.unhandled}
