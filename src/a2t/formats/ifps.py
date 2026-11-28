"""RemObjects Pascal Script compiled bytecode ("IFPS"), as embedded in Inno Setup installers ([Code] ->
CompiledCode.bin) and other Delphi applications; stdlib only, clean-room from the loader / interpreter semantics.

Header (build 12 - 23, counts, main proc), every type (base type, export name, record fields, array element types,
set sizes, class names, procedure-pointer signatures, attributes), every procedure (external imports by name, Inno's
``class:`` property / method stubs and ``dll:`` imports decoded; internal procedures with export names and
declarations -> parameter modes / types), global variables, and a full disassembly of each internal procedure into a
readable pseudo-Pascal listing (assignments, arithmetic, comparisons, calls by name, jumps with labels, try / except /
finally frames, constants with their types: strings, integers, floats, sets). Structural self-checks: every body must
decode exactly to its end and every jump must land on an instruction boundary. All string constants are collected.
"""
from __future__ import annotations

import struct

from ..core import Blob, partial_convert as _partial
from ..markdown import esc, table
from ..registry import register

MAGIC = b"IFPS"
STACK = 0x60000000  # PSAddrStackStart
NEG_STACK = 0x40000000  # PSAddrNegativeStackStart
INVALID = 0xFFFFFFFF

BT = {0: "ReturnAddress", 1: "U8", 2: "S8", 3: "U16", 4: "S16", 5: "U32", 6: "S32", 7: "Single", 8: "Double",
      9: "Extended", 10: "String", 11: "Record", 12: "Array", 13: "Pointer", 14: "PChar", 15: "ResourcePointer",
      16: "Variant", 17: "S64", 18: "Char", 19: "WideString", 20: "WideChar", 21: "ProcPtr", 22: "StaticArray",
      23: "Set", 24: "Currency", 25: "Class", 26: "Interface", 27: "NotificationVariant", 28: "UnicodeString",
      29: "U64"}
SIMPLE = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 13, 14, 16, 17, 18, 19, 20, 24, 28, 29}
CALC = ["+", "-", "*", "/", "mod", "shl", "shr", "and", "or", "xor", "as"]
CMP = [">=", "<=", ">", "<", "<>", "=", "in", "is"]
CALLCONV = ["register", "pascal", "cdecl", "stdcall", "safecall"]


class IfpsError(ValueError):
    pass


class _R:
    def __init__(self, b: bytes, p: int = 0, end: int | None = None):
        self.b, self.p, self.end = b, p, len(b) if end is None else end

    def take(self, n: int) -> bytes:
        if n < 0 or self.p + n > self.end:
            raise IfpsError(f"read of {n} bytes past the end at {self.p}")
        v = self.b[self.p:self.p + n]
        self.p += n
        return v

    def u8(self) -> int:
        return self.take(1)[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def lstr(self, limit: int | None = None) -> bytes:
        n = self.u32()
        if limit is not None and n > limit:
            raise IfpsError(f"implausible string length {n} at {self.p - 4}")
        return self.take(n)


def _txt(b: bytes) -> str:
    return b.decode("latin-1")


def _show(b: bytes) -> str:
    """Declaration bytes -> readable text (NULs as ' | ', other control bytes escaped)."""
    out = []
    for c in b.decode("latin-1"):
        out.append(" | " if c == "\0" else c if c.isprintable() else f"\\x{ord(c):02x}")
    return "".join(out)


def _pas(s: str) -> str:
    """Pascal string literal: 'it''s', control characters as #13 etc."""
    out, run = [], []
    for c in s:
        if c.isprintable() or c == " ":
            run.append("''" if c == "'" else c)
        else:
            if run:
                out.append("'" + "".join(run) + "'")
                run = []
            out.append(f"#{ord(c)}")
    if run or not out:
        out.append("'" + "".join(run) + "'")
    return "".join(out)


class Ifps:
    def __init__(self, data: bytes, max_insns: int = 2_000_000):
        self.d = data
        self.max_insns = max_insns
        self.problems: list[str] = []
        self.strings: dict[str, int] = {}
        self.regions: list[tuple[int, int, str]] = []
        r = _R(data)
        if r.take(4) != MAGIC:
            raise IfpsError("no IFPS signature")
        self.build, nt, np_, nv, self.main, self.import_size = (r.u32() for _ in range(6))
        if not 12 <= self.build <= 40:
            self.problems.append(f"unusual build number {self.build}")
        for n, what in ((nt, "types"), (np_, "procs"), (nv, "vars")):
            if n > len(data):
                raise IfpsError(f"implausible {what} count {n}")
        self.types: list[dict] = []
        for i in range(nt):
            self.types.append(self._type(r, i))
        self.procs: list[dict] = []
        for i in range(np_):
            self.procs.append(self._proc(r, i))
        self.vars: list[dict] = []
        for i in range(nv):
            t = r.u32()
            fl = r.u8()
            v = {"index": i, "type": t, "type_name": self.tname(t), "flags": fl}
            if fl & 1:
                v["export_name"] = _txt(r.lstr(len(data)))
            self.vars.append(v)
        self.tables_end = r.p
        self.regions.append((0, r.p, "IFPS header + type / proc / var tables"))
        if self.main != INVALID and self.main >= len(self.procs):
            self.problems.append(f"main proc {self.main} out of range")

    # ------------------------------------------------------------------------------------------------ tables
    def tname(self, t: int) -> str:
        if 0 <= t < len(self.types):
            ty = self.types[t]
            return ty.get("export_name") or (ty["base_type"] if ty["bt"] in SIMPLE else f"{ty['base_type']}#{t}")
        return f"type#{t}?"

    def _attributes(self, r: _R) -> list:
        out = []
        for _ in range(r.u32()):
            name = _txt(r.lstr(len(self.d)))
            fields = []
            for _ in range(r.u32()):
                t = r.u32()
                fields.append({"type": self.tname(t), "value": self._const(r, t)})
            out.append({"name": name, "fields": fields})
        return out

    def _type(self, r: _R, i: int) -> dict:
        bt = r.u8()
        exported = bool(bt & 128)
        bt &= 127
        ty = {"index": i, "base_type": BT.get(bt, f"bt{bt}"), "bt": bt}
        if bt in SIMPLE:
            pass
        elif bt in (25, 21):  # class name / procptr parameter info, length-prefixed (<= 255)
            n = r.u32()
            if n > 255:
                raise IfpsError(f"type {i}: implausible length {n}")
            v = r.take(n)
            if bt == 25:
                ty["class_name"] = _txt(v)
            else:
                ty["param_info"] = _show(v)
        elif bt == 26:
            g = r.take(16)
            a, b, c = struct.unpack_from("<IHH", g)
            ty["guid"] = f"{{{a:08X}-{b:04X}-{c:04X}-{g[8:10].hex().upper()}-{g[10:].hex().upper()}}}"
        elif bt == 23:
            n = r.u32()
            if n > 256:
                raise IfpsError(f"type {i}: set of {n} bits")
            ty["bits"], ty["byte_size"] = n, (n + 7) // 8
        elif bt == 22:
            ty["element_type"] = r.u32()
            ty["size"] = r.u32()
            ty["start_offset"] = r.u32()
        elif bt == 12:
            ty["element_type"] = r.u32()
        elif bt == 11:
            n = r.u32()
            if not 0 < n <= 100000:
                raise IfpsError(f"type {i}: record with {n} fields")
            ty["fields"] = [r.u32() for _ in range(n)]
        else:
            raise IfpsError(f"type {i}: unknown base type {bt}")
        for k in ("element_type",):
            if k in ty and ty[k] >= i:
                self.problems.append(f"type {i} refers to a later type {ty[k]}")
        if exported:
            ty["export_name"] = _txt(r.lstr(NEG_STACK))
        if self.build >= 21:
            att = self._attributes(r)
            if att:
                ty["attributes"] = att
        return ty

    def _proc(self, r: _R, i: int) -> dict:
        fl = r.u8()
        p = {"index": i, "flags": fl}
        if fl & 1:
            p["kind"] = "external"
            n = r.u8()
            p["name"] = _txt(r.take(n))
            if fl & 3 == 3:
                decl = r.lstr(len(self.d))
                p["decl"] = _show(decl)
                p.update(self._ext_decl(decl))
        else:
            p["kind"] = "internal"
            off, ln = r.u32(), r.u32()
            p["offset"], p["length"] = off, ln
            if ln <= 0 or off + ln > len(self.d):
                raise IfpsError(f"proc {i}: body {off}+{ln} outside the file")
            if fl & 2:
                p["export_name"] = _txt(r.lstr(NEG_STACK))
                p["decl"] = _txt(r.lstr(NEG_STACK))
                p["signature"] = self._signature(p["decl"])
        if fl & 4:
            att = self._attributes(r)
            if att:
                p["attributes"] = att
        return p

    def _ext_decl(self, decl: bytes) -> dict:
        out = {}
        if decl.startswith(b"dll:"):
            parts = decl[4:].split(b"\0", 2)
            out["dll"] = _txt(parts[0])
            if len(parts) > 1:
                out["function"] = _txt(parts[1])
            if len(parts) > 2 and parts[2]:
                rest = parts[2]
                out["calling_convention"] = CALLCONV[rest[0]] if rest[0] < len(CALLCONV) else rest[0]
                if len(rest) > 1:
                    out["dll_flags"] = rest[1:].hex()
        elif decl.startswith(b"class:"):
            parts = decl[6:].split(b"|")
            out["class"] = _txt(parts[0])
            if len(parts) > 1:
                m = _txt(parts[1])
                out["member"] = m.rstrip("@")
                if m.endswith("@"):
                    out["property"] = True
                    out["access"] = {1: "write", 2: "read"}.get(parts[2][0] if len(parts) > 2 and parts[2] else 0, "?")
        return out

    def _signature(self, decl: str) -> dict:
        tok = decl.split()
        if not tok:
            return {}
        try:
            res = int(tok[0])
        except ValueError:
            return {"raw": decl}
        params = []
        for t in tok[1:]:
            mode = {"@": "in", "!": "var"}.get(t[:1], "?")
            try:
                tn = self.tname(int(t[1:]))
            except ValueError:
                tn = t
            params.append({"mode": mode, "type": tn})
        return {"result": None if res < 0 else self.tname(res), "params": params}

    # --------------------------------------------------------------------------------------------- constants
    def _const(self, r: _R, t: int):
        if not 0 <= t < len(self.types):
            raise IfpsError(f"constant of unknown type {t}")
        ty = self.types[t]
        bt = ty["bt"]
        if bt in (1, 18):
            v = r.u8()
            return chr(v) if bt == 18 else v
        if bt == 2:
            return struct.unpack("<b", r.take(1))[0]
        if bt in (3, 20):
            v = struct.unpack("<H", r.take(2))[0]
            return chr(v) if bt == 20 else v
        if bt == 4:
            return struct.unpack("<h", r.take(2))[0]
        if bt in (5, 21):
            return r.u32()
        if bt == 6:
            return r.i32()
        if bt == 17:
            return struct.unpack("<q", r.take(8))[0]
        if bt == 29:
            return struct.unpack("<Q", r.take(8))[0]
        if bt == 7:
            return struct.unpack("<f", r.take(4))[0]
        if bt == 8:
            return struct.unpack("<d", r.take(8))[0]
        if bt == 24:
            return struct.unpack("<q", r.take(8))[0] / 10000
        if bt == 9:
            return _ext80(r.take(10))
        if bt in (10, 14):
            s = _txt(r.lstr(len(self.d)))
            self.strings[s] = self.strings.get(s, 0) + 1
            return s
        if bt in (19, 28):
            n = r.u32()
            if n > len(self.d):
                raise IfpsError(f"implausible wide string length {n}")
            s = r.take(2 * n).decode("utf-16-le", "surrogatepass")
            self.strings[s] = self.strings.get(s, 0) + 1
            return s
        if bt == 23:
            b = r.take(ty["byte_size"])
            return {"set": [k for k in range(ty["bits"]) if b[k >> 3] >> (k & 7) & 1]}
        raise IfpsError(f"constant of type {ty['base_type']} not supported")

    # ------------------------------------------------------------------------------------------ disassembly
    def _var_name(self, a: int, proc: dict) -> str:
        if a < NEG_STACK:
            v = self.vars[a] if a < len(self.vars) else None
            return (v.get("export_name") if v else None) or f"Global{a}"
        rel = a - STACK
        if rel > 0:
            return f"Var{rel}"
        if rel == 0:
            return "RetAddr"
        n = -rel - 1
        sig = proc.get("signature") or {}
        if sig:
            if sig.get("result"):
                return "Result" if n == 0 else f"Arg{n}"
            return f"Arg{n + 1}"
        return f"Param{n}"

    def _operand(self, r: _R, proc: dict) -> str:
        vt = r.u8()
        a = r.u32()
        if vt == 0:
            return self._var_name(a, proc)
        if vt == 1:
            v = self._const(r, a)
            tn = self.tname(a)
            if isinstance(v, str):
                return _pas(v)
            if isinstance(v, dict):
                return "[" + ", ".join(map(str, v["set"])) + "]"
            if isinstance(v, float):
                return f"{v!r}"
            return f"{v}" if tn.startswith(("S32", "U32", "U8", "S64")) or not tn else f"{tn}({v})"
        if vt == 2:
            base = self._var_name(a, proc)
            idx = r.u32()
            if a < NEG_STACK and a < len(self.vars) and self.types[self.vars[a]["type"]]["bt"] == 11:
                return f"{base}.f{idx}"
            return f"{base}[{idx}]"
        if vt == 3:
            base = self._var_name(a, proc)
            return f"{base}[{self._var_name(r.u32(), proc)}]"
        raise IfpsError(f"unknown operand kind {vt}")

    def _pname(self, n: int) -> str:
        if not 0 <= n < len(self.procs):
            return f"proc#{n}?"
        p = self.procs[n]
        if p["kind"] == "external":
            if p.get("name"):
                return p["name"]
            if p.get("class"):
                return f"{p['class']}.{p.get('member', '?')}" + (f" ({p.get('access')})" if p.get("property") else "")
            if p.get("dll"):
                return f"{p.get('function', '?')}@{p['dll']}"
            return f"ext#{n}"
        return p.get("export_name") or ("!MAIN" if n == self.main else f"proc_{n}")

    def disassemble(self, proc: dict) -> list[dict]:
        off, ln = proc["offset"], proc["length"]
        r = _R(self.d, off, off + ln)
        out, targets, budget = [], set(), self.max_insns
        while r.p < r.end:
            budget -= 1
            if budget < 0:
                raise IfpsError("instruction budget exhausted")
            at = r.p - off
            op = r.u8()
            ins = {"at": at, "op": op}
            if op == 0:
                d = self._operand(r, proc)
                ins["text"] = f"{d} := {self._operand(r, proc)}"
            elif op == 1:
                c = r.u8()
                d = self._operand(r, proc)
                s = self._operand(r, proc)
                ins["text"] = f"{d} := {d} {CALC[c] if c < len(CALC) else f'calc{c}'} {s}"
            elif op == 2:
                ins["text"] = f"push {self._operand(r, proc)}"
            elif op == 3:
                ins["text"] = f"pushvar {self._operand(r, proc)}"
            elif op == 4:
                ins["text"] = "pop"
            elif op == 5:
                n = r.u32()
                ins["text"], ins["call"] = f"call {self._pname(n)}", n
            elif op in (6, 25, 26, 18):
                rel = r.i32()
                tgt = r.p - off + rel
                ins["target"] = tgt
                ins["text"] = {6: "goto", 25: "pop; goto", 26: "pop; pop; goto", 18: "if flag goto"}[op] + f" loc_{tgt:X}"
            elif op in (7, 8):
                rel = r.i32()
                v = self._operand(r, proc)
                tgt = r.p - off + rel
                ins["target"] = tgt
                ins["text"] = f"if {'not ' if op == 8 else ''}{v} goto loc_{tgt:X}"
            elif op == 9:
                ins["text"] = "exit"
            elif op == 10:
                t, o = r.u32(), r.u32()
                ins["text"] = f"settype {self.tname(t)} at {o}"
            elif op == 11:
                t = r.u32()
                ins["text"] = f"pushtype {self.tname(t)}"
            elif op == 12:
                c = r.u8()
                d = self._operand(r, proc)
                a = self._operand(r, proc)
                b = self._operand(r, proc)
                ins["text"] = f"{d} := {a} {CMP[c] if c < len(CMP) else f'cmp{c}'} {b}"
            elif op == 13:
                ins["text"] = f"call [{self._operand(r, proc)}]"
            elif op == 14:
                d = self._operand(r, proc)
                ins["text"] = f"{d} := @{self._operand(r, proc)}"
            elif op == 15:
                v = self._operand(r, proc)
                ins["text"] = f"{v} := not {v}"
            elif op == 16:
                v = self._operand(r, proc)
                ins["text"] = f"{v} := -{v}"
            elif op == 17:
                v = self._operand(r, proc)
                ins["text"] = f"flag := {'not ' if r.u8() else ''}{v}"
            elif op == 19:
                vals = [r.u32() for _ in range(4)]
                end = r.p - off
                names = ("finally", "except", "finally2", "end")
                parts = []
                for k, v in zip(names, vals):
                    if v != INVALID:
                        tgt = end + v
                        targets.add(tgt)
                        parts.append(f"{k} loc_{tgt:X}")
                ins["text"] = "try (" + ", ".join(parts) + ")"
                ins["handlers"] = {k: end + v for k, v in zip(names, vals) if v != INVALID}
            elif op == 20:
                k = r.u8()
                ins["text"] = "end " + {0: "try", 1: "finally", 2: "except", 3: "finally2"}.get(k, f"block{k}")
            elif op == 21:
                v = self._operand(r, proc)
                ins["text"] = f"{v} := not {v} (bitwise)"
            elif op == 22:
                d = self._operand(r, proc)
                ins["text"] = f"{d} := copy of {self._operand(r, proc)}"
            elif op in (23, 24):
                ins["text"] = f"{'inc' if op == 23 else 'dec'}({self._operand(r, proc)})"
            elif op == 255:
                ins["text"] = "nop"
            else:
                raise IfpsError(f"unknown opcode {op} at +{at}")
            if "target" in ins:
                targets.add(ins["target"])
            out.append(ins)
        starts = {i["at"] for i in out}
        bad = sorted(t for t in targets if t not in starts and t != ln)
        if bad:
            self.problems.append(f"{self._pname(proc['index'])}: {len(bad)} jump target(s) not on an instruction boundary")
        proc["labels"] = sorted(targets)
        return out


def _ext80(b: bytes) -> float:
    mant, se = struct.unpack("<QH", b)
    s, e = se >> 15, se & 0x7FFF
    if e == 0 and mant == 0:
        return -0.0 if s else 0.0
    if e == 0x7FFF:
        return float("nan") if mant << 1 else (-1) ** s * float("inf")
    try:
        return (-1) ** s * mant * 2.0 ** (e - 16383 - 63)
    except OverflowError:
        return (-1) ** s * float("inf")


def listing(f: Ifps, p: dict, insns: list[dict]) -> str:
    sig = p.get("signature") or {}
    name = f._pname(p["index"])
    if sig:
        args = "; ".join(f"{'var ' if a['mode'] == 'var' else ''}Arg{k + 1}: {a['type']}" for k, a in enumerate(sig.get("params", [])))
        head = (f"function {name}({args}): {sig['result']}" if sig.get("result") else f"procedure {name}({args})")
    else:
        head = f"procedure {name}"
    lines = [f"{head};  {{proc {p['index']}, {p['length']} bytes at {p['offset']}}}"]
    labels = set(p.get("labels", ()))
    for i in insns:
        if i["at"] in labels:
            lines.append(f"loc_{i['at']:X}:")
        lines.append(f"  {i['at']:04X}  {i['text']}")
    if p["length"] in labels:
        lines.append(f"loc_{p['length']:X}:  {{end}}")
    return "\n".join(lines)


@register
class IfpsConverter:
    id = "ifps"
    name = "Pascal Script bytecode (IFPS, Inno Setup [Code])"
    extensions = (".ifps", ".psb")
    description = ("RemObjects Pascal Script compiled code: types, procedures (imports incl. Inno class / DLL stubs, "
                   "exports with signatures), globals, every procedure disassembled to a pseudo-Pascal listing, string "
                   "constants; structural self-checks.")

    def sniff(self, head, path):
        if head[:4] != MAGIC or len(head) < 28:
            return 0.0
        build = struct.unpack_from("<I", head, 4)[0]
        return 0.95 if 12 <= build <= 40 else 0.3

    @_partial
    def convert(self, rep, data, path, opts):
        f = Ifps(data)
        procs_out, listings, ninsn = [], [], 0
        cover = [(0, f.tables_end)]
        for p in f.procs:
            q = {k: v for k, v in p.items() if k not in ("labels",)}
            q["name"] = f._pname(p["index"])
            if p["kind"] == "internal":
                try:
                    ins = f.disassemble(p)
                except IfpsError as ex:
                    f.problems.append(f"{q['name']}: not disassembled: {ex}")
                    q["error"] = str(ex)
                    ins = []
                else:
                    cover.append((p["offset"], p["offset"] + p["length"]))
                q["instructions"] = len(ins)
                q["calls"] = sorted({f._pname(i["call"]) for i in ins if "call" in i})
                q["listing"] = [f"{i['at']:04X} {i['text']}" for i in ins]
                ninsn += len(ins)
                if ins:
                    listings.append(listing(f, p, ins))
            procs_out.append(q)
        for msg in f.problems:
            rep.warn(f"IFPS: {msg}")
        # bytes not covered by the tables or a procedure body
        cover.sort()
        pos, gaps = 0, []
        for a, b in cover:
            if a > pos:
                gaps.append((pos, a))
            pos = max(pos, b)
        if pos < len(data):
            gaps.append((pos, len(data)))
        for a, b in gaps:
            rep.unparsed.append(Blob(data[a:b], a, "IFPS bytes outside the tables and procedure bodies"))
        ext = [p for p in procs_out if p["kind"] == "external"]
        internal = [p for p in procs_out if p["kind"] == "internal"]
        rep.data = {"ifps": {"build": f.build, "type_count": len(f.types), "proc_count": len(f.procs),
                             "var_count": len(f.vars), "main_proc": None if f.main == INVALID else f.main,
                             "import_table_size": f.import_size, "types": f.types, "procs": procs_out,
                             "vars": f.vars, "strings": sorted(f.strings)}}
        rep.summary = {"build": f.build, "types": len(f.types), "procedures": len(internal), "imports": len(ext),
                       "exported": sum(1 for p in internal if p.get("export_name")), "globals": len(f.vars),
                       "instructions": ninsn, "strings": len(f.strings),
                       "dll_imports": sorted({p["dll"] for p in ext if p.get("dll")}) or None}
        md = rep.markdown_sections
        md.append(("Pascal Script bytecode", table([{"field": k, "value": v} for k, v in rep.summary.items() if v not in (None, "")], opts)))
        exp = [{"proc": p["index"], "name": p["name"], "signature": p.get("decl", ""), "instructions": p["instructions"],
                "calls": ", ".join(p["calls"][:12]) + (" …" if len(p["calls"]) > 12 else "")} for p in internal]
        md.append(("Procedures", table(exp, opts)))
        imp = [{"proc": p["index"], "name": p["name"], "dll": p.get("dll"), "function": p.get("function"),
                "class": p.get("class"), "member": p.get("member")} for p in ext]
        md.append(("Imports", table(imp, opts)))
        named = [{"type": t["index"], "name": t.get("export_name"), "base": t["base_type"],
                  "detail": esc(", ".join(f"{k}={v}" for k, v in t.items() if k in ("class_name", "fields", "element_type", "bits", "size", "param_info")))}
                 for t in f.types]
        md.append(("Types", table(named, opts)))
        if f.vars:
            md.append(("Global variables", table([{"var": v["index"], "name": v.get("export_name") or f"Global{v['index']}", "type": v["type_name"]} for v in f.vars], opts)))
        if f.strings:
            md.append(("String constants", "\n".join(f"- {esc(_pas(s))}" for s in sorted(f.strings))))
        if listings:
            md.append(("Disassembly", "```pascal\n" + "\n\n".join(listings) + "\n```"))
