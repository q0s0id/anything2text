"""ActionScript bytecode: AVM1 action records (SWF 1-9) and AVM2 ABC files (DoABC).

Both produce faithful disassembly (every instruction, every operand) with names resolved
from the constant pools, plus structured views (AVM1 constant pools / function definitions,
AVM2 classes, traits, method signatures and bodies)."""
from __future__ import annotations

import struct

AVM1_NAMES = {
    0x00: "End", 0x04: "NextFrame", 0x05: "PreviousFrame", 0x06: "Play", 0x07: "Stop", 0x08: "ToggleQuality",
    0x09: "StopSounds", 0x0A: "Add", 0x0B: "Subtract", 0x0C: "Multiply", 0x0D: "Divide", 0x0E: "Equals", 0x0F: "Less",
    0x10: "And", 0x11: "Or", 0x12: "Not", 0x13: "StringEquals", 0x14: "StringLength", 0x15: "StringExtract", 0x17: "Pop",
    0x18: "ToInteger", 0x1C: "GetVariable", 0x1D: "SetVariable", 0x20: "SetTarget2", 0x21: "StringAdd", 0x22: "GetProperty",
    0x23: "SetProperty", 0x24: "CloneSprite", 0x25: "RemoveSprite", 0x26: "Trace", 0x27: "StartDrag", 0x28: "EndDrag",
    0x29: "StringLess", 0x2A: "Throw", 0x2B: "CastOp", 0x2C: "ImplementsOp", 0x2D: "FSCommand2", 0x30: "RandomNumber",
    0x31: "MBStringLength", 0x32: "CharToAscii", 0x33: "AsciiToChar", 0x34: "GetTime", 0x35: "MBStringExtract",
    0x36: "MBCharToAscii", 0x37: "MBAsciiToChar", 0x3A: "Delete", 0x3B: "Delete2", 0x3C: "DefineLocal", 0x3D: "CallFunction",
    0x3E: "Return", 0x3F: "Modulo", 0x40: "NewObject", 0x41: "DefineLocal2", 0x42: "InitArray", 0x43: "InitObject",
    0x44: "TypeOf", 0x45: "TargetPath", 0x46: "Enumerate", 0x47: "Add2", 0x48: "Less2", 0x49: "Equals2", 0x4A: "ToNumber",
    0x4B: "ToString", 0x4C: "PushDuplicate", 0x4D: "StackSwap", 0x4E: "GetMember", 0x4F: "SetMember", 0x50: "Increment",
    0x51: "Decrement", 0x52: "CallMethod", 0x53: "NewMethod", 0x54: "InstanceOf", 0x55: "Enumerate2", 0x60: "BitAnd",
    0x61: "BitOr", 0x62: "BitXor", 0x63: "BitLShift", 0x64: "BitRShift", 0x65: "BitURShift", 0x66: "StrictEquals",
    0x67: "Greater", 0x68: "StringGreater", 0x69: "Extends", 0x81: "GotoFrame", 0x83: "GetURL", 0x87: "StoreRegister",
    0x88: "ConstantPool", 0x8A: "WaitForFrame", 0x8B: "SetTarget", 0x8C: "GotoLabel", 0x8D: "WaitForFrame2",
    0x8E: "DefineFunction2", 0x8F: "Try", 0x94: "With", 0x96: "Push", 0x99: "Jump", 0x9A: "GetURL2", 0x9B: "DefineFunction",
    0x9D: "If", 0x9E: "Call", 0x9F: "GotoFrame2",
}
PROPERTY_NAMES = ["_x", "_y", "_xscale", "_yscale", "_currentframe", "_totalframes", "_alpha", "_visible", "_width", "_height",
                  "_rotation", "_target", "_framesloaded", "_name", "_droptarget", "_url", "_highquality", "_focusrect",
                  "_soundbuftime", "_quality", "_xmouse", "_ymouse"]


def _cstr(b: bytes, p: int, enc: str):
    e = b.find(b"\0", p)
    if e < 0:
        e = len(b)
    return b[p:e].decode(enc, "replace"), e + 1


def avm1_disassemble(code: bytes, base: int = 0, enc: str = "utf-8", pool: list | None = None) -> dict:
    """Return {"actions": [...], "listing": str, "constant_pools": [...], "functions": [...], "strings": [...]}."""
    pool = list(pool or [])
    actions, pools, funcs, strings = [], [], [], []
    p = 0
    ends: list[tuple[int, str]] = []  # (offset where a block ends, label)
    lines = []
    while p < len(code):
        while ends and p >= ends[-1][0]:
            ends.pop()
        off = p
        op = code[p]
        p += 1
        ln = 0
        if op >= 0x80:
            if p + 2 > len(code):
                actions.append({"offset": base + off, "op": op, "name": "truncated"})
                break
            ln = struct.unpack_from("<H", code, p)[0]
            p += 2
        body = code[p:p + ln]
        p += ln
        a: dict = {"offset": base + off, "op": f"0x{op:02X}", "name": AVM1_NAMES.get(op, f"Unknown_0x{op:02X}")}
        args = ""
        try:
            if op == 0x96:
                vals, q = [], 0
                while q < len(body):
                    t = body[q]; q += 1
                    if t == 0:
                        s, q = _cstr(body, q, enc); vals.append({"string": s}); strings.append(s)
                    elif t == 1:
                        vals.append({"float": struct.unpack_from("<f", body, q)[0]}); q += 4
                    elif t == 2:
                        vals.append({"null": None})
                    elif t == 3:
                        vals.append({"undefined": None})
                    elif t == 4:
                        vals.append({"register": body[q]}); q += 1
                    elif t == 5:
                        vals.append({"bool": bool(body[q])}); q += 1
                    elif t == 6:
                        hi, lo = struct.unpack_from("<II", body, q); q += 8
                        vals.append({"double": struct.unpack("<d", struct.pack("<II", lo, hi))[0]})
                    elif t == 7:
                        vals.append({"int": struct.unpack_from("<i", body, q)[0]}); q += 4
                    elif t in (8, 9):
                        if t == 8:
                            i = body[q]; q += 1
                        else:
                            i = struct.unpack_from("<H", body, q)[0]; q += 2
                        vals.append({"constant": i, "value": pool[i] if i < len(pool) else None})
                    else:
                        vals.append({"unknown_type": t}); break
                a["values"] = vals
                args = ", ".join(_avm1_val(v) for v in vals)
            elif op == 0x88:
                n = struct.unpack_from("<H", body)[0]
                q, pool = 2, []
                for _ in range(n):
                    s, q = _cstr(body, q, enc); pool.append(s)
                pools.append({"offset": base + off, "constants": pool})
                strings.extend(pool)
                a["constants"] = pool
                args = f"{n} constants: " + ", ".join(repr(s) for s in pool[:40]) + (" …" if n > 40 else "")
            elif op == 0x83:
                url, q = _cstr(body, 0, enc); tgt, q = _cstr(body, q, enc)
                a.update(url=url, target=tgt); args = f"{url!r}, {tgt!r}"; strings += [url, tgt]
            elif op in (0x8B, 0x8C):
                s, _ = _cstr(body, 0, enc); a["name_arg"] = s; args = repr(s); strings.append(s)
            elif op == 0x81:
                a["frame"] = struct.unpack_from("<H", body)[0]; args = f"frame {a['frame'] + 1} (index {a['frame']})"
            elif op == 0x8A:
                a["frame"], a["skip_count"] = struct.unpack_from("<HB", body); args = f"frame {a['frame']}, skip {a['skip_count']}"
            elif op == 0x8D:
                a["skip_count"] = body[0]; args = f"skip {body[0]}"
            elif op == 0x87:
                a["register"] = body[0]; args = f"r{body[0]}"
            elif op in (0x99, 0x9D):
                d = struct.unpack_from("<h", body)[0]
                a["branch_offset"] = d; a["target"] = base + p + d; args = f"-> {base + p + d}"
            elif op == 0x9A:
                f = body[0]
                a.update(send_vars=["none", "GET", "POST"][f >> 6 & 3] if f >> 6 < 3 else f >> 6, load_target=bool(f & 2), load_variables=bool(f & 1))
                args = f"method={a['send_vars']} target={a['load_target']} vars={a['load_variables']}"
            elif op == 0x9F:
                f = body[0]
                a.update(play=bool(f & 1), scene_bias=struct.unpack_from("<H", body, 1)[0] if f & 2 else None)
                args = f"play={a['play']}" + (f" bias={a['scene_bias']}" if a["scene_bias"] is not None else "")
            elif op == 0x94:
                sz = struct.unpack_from("<H", body)[0]; a["body_size"] = sz; ends.append((p + sz, "with")); args = f"{{ {sz} bytes }}"
            elif op == 0x9B:
                name, q = _cstr(body, 0, enc); n = struct.unpack_from("<H", body, q)[0]; q += 2
                params = []
                for _ in range(n):
                    s, q = _cstr(body, q, enc); params.append(s)
                sz = struct.unpack_from("<H", body, q)[0]
                a.update(function=name, params=params, body_size=sz)
                funcs.append({"offset": base + off, "name": name, "params": params, "body_size": sz, "kind": "DefineFunction"})
                ends.append((p + sz, "function")); args = f"function {name or '<anonymous>'}({', '.join(params)}) {{ {sz} bytes }}"
                strings.append(name)
            elif op == 0x8E:
                name, q = _cstr(body, 0, enc)
                n, regs, flags = struct.unpack_from("<HBH", body, q); q += 5
                params = []
                for _ in range(n):
                    r = body[q]; s, q = _cstr(body, q + 1, enc); params.append({"register": r, "name": s})
                sz = struct.unpack_from("<H", body, q)[0]
                fl = [nm for bit, nm in enumerate(["preload_this", "suppress_this", "preload_arguments", "suppress_arguments",
                                                   "preload_super", "suppress_super", "preload_root", "preload_parent", "preload_global"]) if flags >> bit & 1]
                a.update(function=name, register_count=regs, flags=fl, params=params, body_size=sz)
                funcs.append({"offset": base + off, "name": name, "params": [x["name"] for x in params], "body_size": sz, "kind": "DefineFunction2", "flags": fl, "register_count": regs})
                ends.append((p + sz, "function"))
                args = f"function {name or '<anonymous>'}({', '.join((x['name'] or f'r{x['register']}') + (f'@r{x['register']}' if x['register'] and x['name'] else '') for x in params)}) regs={regs} flags=[{','.join(fl)}] {{ {sz} bytes }}"
                strings.append(name)
            elif op == 0x8F:
                f = body[0]
                ts, cs, fs = struct.unpack_from("<HHH", body, 1)
                q = 7
                if f & 4:
                    cv = {"register": body[q]}
                else:
                    s, _ = _cstr(body, q, enc); cv = {"name": s}
                a.update(try_size=ts, catch_size=cs, finally_size=fs, catch_in=cv, has_catch=bool(f & 1), has_finally=bool(f & 2))
                ends.append((p + ts + cs + fs, "try")); args = f"try {ts}, catch {cs} {cv}, finally {fs}"
            elif ln:
                a["payload_hex"] = body.hex()
                args = body.hex()
        except (struct.error, IndexError) as e:
            a["decode_error"] = str(e)
            a["payload_hex"] = body.hex()
        actions.append(a)
        lines.append(f"{base + off:6d}  {'  ' * len(ends) if op not in (0x94, 0x9B, 0x8E, 0x8F) else '  ' * (len(ends) - 1)}{a['name']}{(' ' + args) if args else ''}")
        if op == 0:
            if p < len(code):
                a["trailing_bytes"] = len(code) - p
            break
    return {"actions": actions, "listing": "\n".join(lines), "constant_pools": pools, "functions": funcs,
            "strings": sorted({s for s in strings if s}), "action_count": len(actions), "pool": pool}


def _avm1_val(v: dict) -> str:
    (k, x), = list(v.items())[:1]
    if k == "string":
        return repr(x)
    if k == "constant":
        return f"c{x}:{v['value']!r}"
    if k == "register":
        return f"r{x}"
    if k in ("null", "undefined"):
        return k
    return f"{x}"


# ---------------------------------------------------------------- AVM2

class _R:
    def __init__(self, b, p=0):
        self.b, self.p = b, p

    def u8(self):
        v = self.b[self.p]; self.p += 1; return v

    def u16(self):
        v = struct.unpack_from("<H", self.b, self.p)[0]; self.p += 2; return v

    def s24(self):
        v = int.from_bytes(self.b[self.p:self.p + 3], "little", signed=True)
        if self.p + 3 > len(self.b):
            raise IndexError("s24 past end")
        self.p += 3; return v

    def u30(self):
        v, sh = 0, 0
        for _ in range(5):
            c = self.b[self.p]; self.p += 1
            v |= (c & 0x7F) << sh
            if not c & 0x80:
                break
            sh += 7
        return v & 0xFFFFFFFF

    def s32(self):
        v = self.u30()
        return v - (1 << 32) if v & 0x80000000 else v

    def d64(self):
        v = struct.unpack_from("<d", self.b, self.p)[0]; self.p += 8; return v

    def bytes(self, n):
        if self.p + n > len(self.b):
            raise IndexError("bytes past end")
        v = self.b[self.p:self.p + n]; self.p += n; return v


NS_KINDS = {0x08: "Namespace", 0x16: "PackageNamespace", 0x17: "PackageInternalNs", 0x18: "ProtectedNamespace",
            0x19: "ExplicitNamespace", 0x1A: "StaticProtectedNs", 0x05: "PrivateNs"}
TRAIT_KINDS = ["slot", "method", "getter", "setter", "class", "function", "const"]
# operand codes: m=multiname, s=string, i=int, u=uint, d=double, n=namespace, M=method, C=class, U=u30, B=u8 signed, b=u8, o=s24 offset
AVM2_OPS = {
    0x01: ("bkpt", ""), 0x02: ("nop", ""), 0x03: ("throw", ""), 0x04: ("getsuper", "m"), 0x05: ("setsuper", "m"),
    0x06: ("dxns", "s"), 0x07: ("dxnslate", ""), 0x08: ("kill", "U"), 0x09: ("label", ""), 0x0C: ("ifnlt", "o"),
    0x0D: ("ifnle", "o"), 0x0E: ("ifngt", "o"), 0x0F: ("ifnge", "o"), 0x10: ("jump", "o"), 0x11: ("iftrue", "o"),
    0x12: ("iffalse", "o"), 0x13: ("ifeq", "o"), 0x14: ("ifne", "o"), 0x15: ("iflt", "o"), 0x16: ("ifle", "o"),
    0x17: ("ifgt", "o"), 0x18: ("ifge", "o"), 0x19: ("ifstricteq", "o"), 0x1A: ("ifstrictne", "o"), 0x1B: ("lookupswitch", "L"),
    0x1C: ("pushwith", ""), 0x1D: ("popscope", ""), 0x1E: ("nextname", ""), 0x1F: ("hasnext", ""), 0x20: ("pushnull", ""),
    0x21: ("pushundefined", ""), 0x23: ("nextvalue", ""), 0x24: ("pushbyte", "B"), 0x25: ("pushshort", "U"),
    0x26: ("pushtrue", ""), 0x27: ("pushfalse", ""), 0x28: ("pushnan", ""), 0x29: ("pop", ""), 0x2A: ("dup", ""),
    0x2B: ("swap", ""), 0x2C: ("pushstring", "s"), 0x2D: ("pushint", "i"), 0x2E: ("pushuint", "u"), 0x2F: ("pushdouble", "d"),
    0x30: ("pushscope", ""), 0x31: ("pushnamespace", "n"), 0x32: ("hasnext2", "UU"), 0x35: ("li8", ""), 0x36: ("li16", ""),
    0x37: ("li32", ""), 0x38: ("lf32", ""), 0x39: ("lf64", ""), 0x3A: ("si8", ""), 0x3B: ("si16", ""), 0x3C: ("si32", ""),
    0x3D: ("sf32", ""), 0x3E: ("sf64", ""), 0x40: ("newfunction", "M"), 0x41: ("call", "U"), 0x42: ("construct", "U"),
    0x43: ("callmethod", "UU"), 0x44: ("callstatic", "MU"), 0x45: ("callsuper", "mU"), 0x46: ("callproperty", "mU"),
    0x47: ("returnvoid", ""), 0x48: ("returnvalue", ""), 0x49: ("constructsuper", "U"), 0x4A: ("constructprop", "mU"),
    0x4C: ("callproplex", "mU"), 0x4E: ("callsupervoid", "mU"), 0x4F: ("callpropvoid", "mU"), 0x50: ("sxi1", ""),
    0x51: ("sxi8", ""), 0x52: ("sxi16", ""), 0x53: ("applytype", "U"), 0x55: ("newobject", "U"), 0x56: ("newarray", "U"),
    0x57: ("newactivation", ""), 0x58: ("newclass", "C"), 0x59: ("getdescendants", "m"), 0x5A: ("newcatch", "U"),
    0x5D: ("findpropstrict", "m"), 0x5E: ("findproperty", "m"), 0x5F: ("finddef", "m"), 0x60: ("getlex", "m"),
    0x61: ("setproperty", "m"), 0x62: ("getlocal", "U"), 0x63: ("setlocal", "U"), 0x64: ("getglobalscope", ""),
    0x65: ("getscopeobject", "b"), 0x66: ("getproperty", "m"), 0x67: ("getouterscope", "U"), 0x68: ("initproperty", "m"),
    0x6A: ("deleteproperty", "m"), 0x6C: ("getslot", "U"), 0x6D: ("setslot", "U"), 0x6E: ("getglobalslot", "U"),
    0x6F: ("setglobalslot", "U"), 0x70: ("convert_s", ""), 0x71: ("esc_xelem", ""), 0x72: ("esc_xattr", ""),
    0x73: ("convert_i", ""), 0x74: ("convert_u", ""), 0x75: ("convert_d", ""), 0x76: ("convert_b", ""), 0x77: ("convert_o", ""),
    0x78: ("checkfilter", ""), 0x80: ("coerce", "m"), 0x81: ("coerce_b", ""), 0x82: ("coerce_a", ""), 0x83: ("coerce_i", ""),
    0x84: ("coerce_d", ""), 0x85: ("coerce_s", ""), 0x86: ("astype", "m"), 0x87: ("astypelate", ""), 0x88: ("coerce_u", ""),
    0x89: ("coerce_o", ""), 0x90: ("negate", ""), 0x91: ("increment", ""), 0x92: ("inclocal", "U"), 0x93: ("decrement", ""),
    0x94: ("declocal", "U"), 0x95: ("typeof", ""), 0x96: ("not", ""), 0x97: ("bitnot", ""), 0xA0: ("add", ""),
    0xA1: ("subtract", ""), 0xA2: ("multiply", ""), 0xA3: ("divide", ""), 0xA4: ("modulo", ""), 0xA5: ("lshift", ""),
    0xA6: ("rshift", ""), 0xA7: ("urshift", ""), 0xA8: ("bitand", ""), 0xA9: ("bitor", ""), 0xAA: ("bitxor", ""),
    0xAB: ("equals", ""), 0xAC: ("strictequals", ""), 0xAD: ("lessthan", ""), 0xAE: ("lessequals", ""),
    0xAF: ("greaterthan", ""), 0xB0: ("greaterequals", ""), 0xB1: ("instanceof", ""), 0xB2: ("istype", "m"),
    0xB3: ("istypelate", ""), 0xB4: ("in", ""), 0xC0: ("increment_i", ""), 0xC1: ("decrement_i", ""), 0xC2: ("inclocal_i", "U"),
    0xC3: ("declocal_i", "U"), 0xC4: ("negate_i", ""), 0xC5: ("add_i", ""), 0xC6: ("subtract_i", ""), 0xC7: ("multiply_i", ""),
    0xD0: ("getlocal_0", ""), 0xD1: ("getlocal_1", ""), 0xD2: ("getlocal_2", ""), 0xD3: ("getlocal_3", ""),
    0xD4: ("setlocal_0", ""), 0xD5: ("setlocal_1", ""), 0xD6: ("setlocal_2", ""), 0xD7: ("setlocal_3", ""),
    0xEF: ("debug", "bsbU"), 0xF0: ("debugline", "U"), 0xF1: ("debugfile", "s"), 0xF2: ("bkptline", "U"), 0xF3: ("timestamp", ""),
}


class Abc:
    def __init__(self, b: bytes):
        r = _R(b)
        self.minor, self.major = r.u16(), r.u16()
        self.ints = [0] + [r.s32() for _ in range(max(0, r.u30() - 1))]
        self.uints = [0] + [r.u30() for _ in range(max(0, r.u30() - 1))]
        self.doubles = [float("nan")] + [r.d64() for _ in range(max(0, r.u30() - 1))]
        self.strings = [None]
        for _ in range(max(0, r.u30() - 1)):
            n = r.u30(); self.strings.append(r.bytes(n).decode("utf-8", "replace"))
        self.namespaces = [None]
        for _ in range(max(0, r.u30() - 1)):
            k = r.u8(); self.namespaces.append((NS_KINDS.get(k, f"0x{k:02x}"), self.strings[r.u30()]))
        self.ns_sets = [None]
        for _ in range(max(0, r.u30() - 1)):
            self.ns_sets.append([r.u30() for _ in range(r.u30())])
        self.multinames = [None]
        for _ in range(max(0, r.u30() - 1)):
            k = r.u8()
            if k in (0x07, 0x0D):
                self.multinames.append(("QName", r.u30(), r.u30()))
            elif k in (0x0F, 0x10):
                self.multinames.append(("RTQName", None, r.u30()))
            elif k in (0x11, 0x12):
                self.multinames.append(("RTQNameL", None, None))
            elif k in (0x09, 0x0E):
                n = r.u30(); self.multinames.append(("Multiname", r.u30(), n))
            elif k in (0x1B, 0x1C):
                self.multinames.append(("MultinameL", r.u30(), None))
            elif k == 0x1D:
                q = r.u30(); self.multinames.append(("TypeName", q, [r.u30() for _ in range(r.u30())]))
            else:
                raise ValueError(f"unknown multiname kind 0x{k:02x}")
        self.methods = []
        for _ in range(r.u30()):
            pc = r.u30(); ret = r.u30(); params = [r.u30() for _ in range(pc)]
            name = r.u30(); flags = r.u8()
            m = {"param_types": params, "return_type": ret, "name": name, "flags": flags, "options": [], "param_names": []}
            if flags & 0x08:
                m["options"] = [(r.u30(), r.u8()) for _ in range(r.u30())]
            if flags & 0x80:
                m["param_names"] = [r.u30() for _ in range(pc)]
            self.methods.append(m)
        self.metadata = []
        for _ in range(r.u30()):
            name = r.u30(); n = r.u30()
            keys = [r.u30() for _ in range(n)]; vals = [r.u30() for _ in range(n)]
            self.metadata.append({"name": self.strings[name], "items": [{"key": self.strings[k] if k else None, "value": self.strings[v]} for k, v in zip(keys, vals)]})
        nc = r.u30()
        self.instances = []
        for _ in range(nc):
            i = {"name": r.u30(), "super": r.u30(), "flags": r.u8()}
            if i["flags"] & 0x08:
                i["protected_ns"] = r.u30()
            i["interfaces"] = [r.u30() for _ in range(r.u30())]
            i["iinit"] = r.u30()
            i["traits"] = self._traits(r)
            self.instances.append(i)
        self.classes = [{"cinit": r.u30(), "traits": self._traits(r)} for _ in range(nc)]
        self.scripts = [{"init": r.u30(), "traits": self._traits(r)} for _ in range(r.u30())]
        self.bodies = []
        for _ in range(r.u30()):
            bd = {"method": r.u30(), "max_stack": r.u30(), "local_count": r.u30(), "init_scope_depth": r.u30(), "max_scope_depth": r.u30()}
            n = r.u30(); bd["code_offset"] = r.p; bd["code"] = r.bytes(n)
            bd["exceptions"] = [dict(zip(("from", "to", "target", "exc_type", "var_name"), (r.u30() for _ in range(5)))) for _ in range(r.u30())]
            bd["traits"] = self._traits(r)
            self.bodies.append(bd)
        self.consumed = r.p
        self.size = len(b)

    def _traits(self, r):
        out = []
        for _ in range(r.u30()):
            t = {"name": r.u30()}
            k = r.u8(); t["kind"] = TRAIT_KINDS[k & 0xF] if (k & 0xF) < 7 else k & 0xF
            t["attrs"] = [n for bit, n in ((1, "final"), (2, "override"), (4, "metadata")) if (k >> 4) & bit]
            if k & 0xF in (0, 6):
                t["slot_id"] = r.u30(); t["type"] = r.u30(); v = r.u30(); t["vindex"] = v
                if v:
                    t["vkind"] = r.u8()
            elif k & 0xF in (1, 2, 3):
                t["disp_id"] = r.u30(); t["method"] = r.u30()
            elif k & 0xF == 4:
                t["slot_id"] = r.u30(); t["class"] = r.u30()
            elif k & 0xF == 5:
                t["slot_id"] = r.u30(); t["function"] = r.u30()
            if (k >> 4) & 4:
                t["metadata"] = [r.u30() for _ in range(r.u30())]
            out.append(t)
        return out

    # ---- naming
    def ns(self, i):
        if not i or i >= len(self.namespaces):
            return "*"
        k, n = self.namespaces[i]
        if k == "PackageNamespace":
            return n or ""
        return f"{k}({n!r})" if n else k

    def mn(self, i) -> str:
        if not i or i >= len(self.multinames):
            return "*"
        k, a, b = self.multinames[i]
        if k == "QName":
            pkg = self.ns(a)
            nm = self.strings[b] if b else "*"
            return f"{pkg}::{nm}" if pkg not in ("", "*") and not pkg.startswith(("Private", "PackageInternal", "Protected", "StaticProt")) else (nm if pkg in ("", "*") else f"{pkg}::{nm}")
        if k == "RTQName":
            return f"<rt>::{self.strings[b]}"
        if k == "RTQNameL":
            return "<rt>::<rt>"
        if k == "Multiname":
            return f"{self.strings[b] if b else '*'}"
        if k == "MultinameL":
            return "<late>"
        if k == "TypeName":
            return f"{self.mn(a)}.<{', '.join(self.mn(x) for x in b)}>"
        return "?"

    def default(self, vi, vk):
        if not vi:
            return None
        try:
            return {0x03: lambda: self.ints[vi], 0x04: lambda: self.uints[vi], 0x06: lambda: self.doubles[vi], 0x01: lambda: self.strings[vi],
                    0x0B: lambda: True, 0x0A: lambda: False, 0x0C: lambda: None, 0x00: lambda: "undefined"}.get(vk, lambda: f"ns:{self.ns(vi)}")()
        except IndexError:
            return f"<bad {vk}:{vi}>"

    def sig(self, mi, name=None) -> str:
        m = self.methods[mi]
        names = m["param_names"]
        ps = []
        nopt = len(m["options"])
        for i, t in enumerate(m["param_types"]):
            pn = self.strings[names[i]] if i < len(names) and names[i] else f"arg{i + 1}"
            s = f"{pn}:{self.mn(t)}"
            j = i - (len(m["param_types"]) - nopt)
            if j >= 0:
                s += f" = {self.default(*m['options'][j])!r}"
            ps.append(s)
        if m["flags"] & 0x04:
            ps.append("...rest")
        if m["flags"] & 0x01:
            ps.append("...arguments")
        return f"{name or (self.strings[m['name']] if m['name'] else '')}({', '.join(ps)}):{self.mn(m['return_type'])}"

    def disassemble(self, code: bytes) -> list[str]:
        r = _R(code)
        out = []
        while r.p < len(code):
            off = r.p
            op = r.u8()
            nm, ops = AVM2_OPS.get(op, (f"op_0x{op:02X}", ""))
            args = []
            try:
                for o in ops:
                    if o == "m":
                        args.append(self.mn(r.u30()))
                    elif o == "s":
                        i = r.u30(); args.append(repr(self.strings[i]) if i < len(self.strings) else f"<str {i}>")
                    elif o == "i":
                        args.append(str(self.ints[r.u30()]))
                    elif o == "u":
                        args.append(str(self.uints[r.u30()]))
                    elif o == "d":
                        args.append(repr(self.doubles[r.u30()]))
                    elif o == "n":
                        args.append(self.ns(r.u30()))
                    elif o == "M":
                        args.append(f"method#{r.u30()}")
                    elif o == "C":
                        i = r.u30(); args.append(self.mn(self.instances[i]["name"]) if i < len(self.instances) else f"class#{i}")
                    elif o == "U":
                        args.append(str(r.u30()))
                    elif o == "B":
                        v = r.u8(); args.append(str(v - 256 if v > 127 else v))
                    elif o == "b":
                        args.append(str(r.u8()))
                    elif o == "o":
                        d = r.s24(); args.append(f"-> {r.p + d}")
                    elif o == "L":
                        d = r.s24(); n = r.u30()
                        cases = [r.s24() for _ in range(n + 1)]
                        args.append(f"default -> {off + d}; cases " + ", ".join(f"{i}->{off + c}" for i, c in enumerate(cases)))
            except (IndexError, struct.error):
                out.append(f"{off:5d}  {nm} <truncated operands>")
                break
            out.append(f"{off:5d}  {nm}{(' ' + ', '.join(args)) if args else ''}")
        return out

    def to_json(self, max_listing_lines: int = 200000) -> dict:
        body_of = {b["method"]: b for b in self.bodies}
        owner: dict[int, str] = {}

        def trait_json(t, owner_name):
            d = {"name": self.mn(t["name"]), "kind": t["kind"]}
            if t["attrs"]:
                d["attrs"] = t["attrs"]
            if t["kind"] in ("slot", "const"):
                d["type"] = self.mn(t["type"])
                if t.get("vindex"):
                    d["default"] = self.default(t["vindex"], t.get("vkind"))
            elif "method" in t:
                d["signature"] = self.sig(t["method"], self.mn(t["name"]).split("::")[-1])
                d["method_index"] = t["method"]
                owner[t["method"]] = f"{owner_name}.{d['name'].split('::')[-1]}" + ("" if t["kind"] == "method" else f" ({t['kind']})")
            elif t["kind"] == "class":
                d["class_index"] = t["class"]
            elif t["kind"] == "function":
                d["method_index"] = t["function"]
                owner[t["function"]] = f"{owner_name}.{d['name']}"
            if t.get("metadata"):
                d["metadata"] = [self.metadata[i] for i in t["metadata"] if i < len(self.metadata)]
            return d

        classes = []
        for i, (inst, cls) in enumerate(zip(self.instances, self.classes)):
            name = self.mn(inst["name"])
            owner[inst["iinit"]] = f"{name} (constructor)"
            owner[cls["cinit"]] = f"{name} (static init)"
            classes.append({
                "name": name, "super": self.mn(inst["super"]),
                "flags": [n for bit, n in ((1, "sealed"), (2, "final"), (4, "interface"), (8, "protected_ns")) if inst["flags"] & bit],
                "interfaces": [self.mn(x) for x in inst["interfaces"]],
                "constructor": self.sig(inst["iinit"], name.split("::")[-1]),
                "instance_traits": [trait_json(t, name) for t in inst["traits"]],
                "static_traits": [trait_json(t, name + " static") for t in cls["traits"]],
            })
        scripts = []
        for i, s in enumerate(self.scripts):
            owner.setdefault(s["init"], f"script#{i} init")
            scripts.append({"init_method": s["init"], "traits": [trait_json(t, f"script#{i}") for t in s["traits"]]})
        methods = []
        total_lines = 0
        for mi, m in enumerate(self.methods):
            d = {"index": mi, "owner": owner.get(mi), "signature": self.sig(mi)}
            b = body_of.get(mi)
            if b:
                d.update({k: b[k] for k in ("max_stack", "local_count", "init_scope_depth", "max_scope_depth")})
                d["code_size"] = len(b["code"])
                if b["exceptions"]:
                    d["exceptions"] = [{**e, "exc_type": self.mn(e["exc_type"]), "var_name": self.mn(e["var_name"])} for e in b["exceptions"]]
                if b["traits"]:
                    d["activation_traits"] = [trait_json(t, d["owner"] or f"method#{mi}") for t in b["traits"]]
                if total_lines < max_listing_lines:
                    from .swf_avm2_decompile import decompile_method
                    dc = decompile_method(self, mi, b)
                    d["pseudocode"], d["unhandled"] = dc["pseudocode"], dc["unhandled"]
                    d["code"] = self.disassemble(b["code"])
                    total_lines += len(d["code"]) + dc["pseudocode"].count("\n")
                else:
                    d["code_hex"] = b["code"].hex()
            else:
                d["native_or_interface"] = True
            methods.append(d)
        dec = [m for m in methods if "pseudocode" in m]
        return {
            "abc_version": f"{self.major}.{self.minor}",
            "decompile": {"bodies": len(dec), "complete": sum(1 for m in dec if not m["unhandled"])},
            "constant_pool": {"ints": len(self.ints) - 1, "uints": len(self.uints) - 1, "doubles": len(self.doubles) - 1,
                              "strings": self.strings[1:], "namespaces": [f"{k} {n!r}" for k, n in self.namespaces[1:]],
                              "multinames": len(self.multinames) - 1},
            "metadata": self.metadata,
            "classes": classes, "scripts": scripts, "methods": methods,
            "consumed_bytes": self.consumed, "size": self.size,
        }
