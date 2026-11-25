"""q0idmation QVM bytecode (compiled q0lang) and QIR app bundles.

QVM: ``q0vm/src/lib.rs`` (``Chunk::encode`` / ``Chunk::decode``, ``Opcode``, the ``op_*`` operand
readers) at q0idmation v0.1.0-beta.7 (commit 28eff08)::

    "QVM\\0" version:u16  n_const:u32  { tag:u8 payload }*  code_len:u32 code  n_lines:u32 {offset:u32 line:u32}*
    tags: 0 f64 | 1 string | 2 ident | 3 raw (u32 len + utf-8) | 4 bool u8 (0/1) | 5 null

QIR: ``q0qir/src/lib.rs`` (``Bundle::encode`` / ``decode``, ``Trailer::read``, ``Manifest::problems``)::

    [anything, e.g. q0player.exe][manifest JSON][icon PNG][movie .q0s/.q1s][trailer 40 bytes]
    trailer = "Q0QIR\\0\\0\\x01" payload_len:u64 manifest_len:u32 icon_len:u32 movie_len:u64 fnv1a64(payload):u64
"""
from __future__ import annotations

import json
import re
import struct

from ..core import Blob, Report
from ..markdown import table
from ..registry import register

QVM_MAGIC = b"QVM\0"
QVM_VERSION = 3
MAX_CONSTANTS = 65_536
MAX_CODE_BYTES = 16 * 1024 * 1024
MAX_STRING_BYTES = 1024 * 1024
MAX_LINE_ENTRIES = 1_000_000

OPCODES = ["Halt", "Constant", "LoadGlobal", "StoreGlobal", "Neg", "Add", "Sub", "Mul", "Div", "Rem", "Pow",
           "CallMath", "GoRun", "GoStop", "Shell", "Rig", "Listen", "Unlisten", "Import", "DefinePublic",
           "DefinePrivate", "PushRaw", "Pop", "Jump", "JumpIfFalse", "LoadLocal", "StoreLocal", "Equal",
           "NotEqual", "Less", "LessEqual", "Greater", "GreaterEqual", "Not", "ToBool", "CallUser", "Return",
           "Scene", "RangeStart", "RangeNext", "RangeEnd", "Physics", "Particles", "Light", "CallHost", "Layer",
           "Window"]
OP = {n: i for i, n in enumerate(OPCODES)}
# operand shapes, from the op_* readers in q0vm (n = name constant u32, c = constant u32, a = argc u8,
# t = code target u32, s = range scope u8, P = argc param names, written after argc)
SHAPES = {"Constant": "c", "LoadGlobal": "n", "StoreGlobal": "n", "LoadLocal": "n", "StoreLocal": "n",
          "PushRaw": "n", "Import": "n", "CallMath": "na", "CallHost": "na", "CallUser": "na",
          "Shell": "na", "Rig": "na", "Scene": "na", "Physics": "na", "Particles": "na", "Light": "na",
          "Layer": "na", "Window": "na", "Listen": "nn", "Unlisten": "nn", "DefinePublic": "naPt",
          "DefinePrivate": "naPt", "Jump": "t", "JumpIfFalse": "t", "RangeNext": "nst"}
# BYTECODE_VERSION comment: "Version 2 adds range iteration, version 3 host queries and the layer and window channels"
MIN_VERSION = {"RangeStart": 2, "RangeNext": 2, "RangeEnd": 2, "CallHost": 3, "Layer": 3, "Window": 3}
CONST_KINDS = {0: "number", 1: "string", 2: "ident", 3: "raw", 4: "bool", 5: "null"}


class _Trunc(Exception):
    pass


def _num(v: float):
    if v != v or v in (float("inf"), float("-inf")):
        return str(v)
    return int(v) if v.is_integer() and abs(v) < 2**53 else v


def decode_qvm(data: bytes) -> dict:
    """Mirror of Chunk::decode; collects the first fatal error (with offset) like the crate, but keeps
    everything decoded before it."""
    out: dict = {"constants": [], "code": None, "lines": [], "error": None, "error_offset": None}
    pos = 0

    def take(n):
        nonlocal pos
        if pos + n > len(data):
            raise _Trunc("truncated qvm bytecode")
        b = data[pos:pos + n]
        pos += n
        return b

    def fail(msg, at):
        out["error"], out["error_offset"] = msg, at
        out["consumed"] = pos
        return out

    try:
        if take(4) != QVM_MAGIC:
            return fail("bad qvm bytecode magic", 0)
        ver = struct.unpack("<H", take(2))[0]
        out["version"] = ver
        if not 1 <= ver <= QVM_VERSION:
            return fail(f"unsupported qvm bytecode version {ver}", 4)
        at = pos
        n = struct.unpack("<I", take(4))[0]
        out["constant_count"] = n
        if n > MAX_CONSTANTS:
            return fail("constant pool exceeds 65536 entries", at)
        for i in range(n):
            at = pos
            tag = take(1)[0]
            c: dict = {"index": i, "offset": at, "tag": tag}
            if tag == 0:
                raw = take(8)
                c.update(kind="number", value=_num(struct.unpack("<d", raw)[0]), bits=raw[::-1].hex())
            elif tag in (1, 2, 3):
                la = pos
                ln = struct.unpack("<I", take(4))[0]
                if ln > MAX_STRING_BYTES:
                    return fail("qvm string constant exceeds 1 MiB", la)
                b = take(ln)
                try:
                    s = b.decode("utf-8")
                except UnicodeDecodeError:
                    out["bad_utf8_bytes"] = Blob(b, la + 4, f"constant {i}")
                    return fail("qvm bytecode contains invalid utf-8", la + 4)
                c.update(kind=CONST_KINDS[tag], value=s)
            elif tag == 4:
                v = take(1)[0]
                if v > 1:
                    return fail("invalid qvm bool constant", pos - 1)
                c.update(kind="bool", value=bool(v))
            elif tag == 5:
                c.update(kind="null", value=None)
            else:
                return fail("unknown qvm constant tag", at)
            out["constants"].append(c)
        at = pos
        cl = struct.unpack("<I", take(4))[0]
        if cl > MAX_CODE_BYTES:
            return fail("qvm bytecode exceeds 16 MiB", at)
        out["code_offset"] = pos
        out["code"] = take(cl)
        at = pos
        nl = struct.unpack("<I", take(4))[0]
        if nl > MAX_LINE_ENTRIES:
            return fail("qvm line table is too large", at)
        prev = None
        for _ in range(nl):
            at = pos
            off, line = struct.unpack("<II", take(8))
            if off >= cl and cl:
                return fail("qvm line entry points outside code", at)
            if prev is not None and off <= prev:
                return fail("qvm line table is not ordered", at)
            prev = off
            out["lines"].append({"offset": off, "line": line})
        if pos != len(data):
            out["trailing"] = Blob(data[pos:], pos, "trailing bytes")
            return fail("trailing bytes after qvm chunk", pos)
    except _Trunc as e:
        return fail(str(e), pos)
    out["consumed"] = pos
    return out


def line_at(lines: list, off: int) -> int:
    best = 0
    for e in lines:
        if e["offset"] <= off:
            best = e["line"]
        else:
            break
    return best


def disassemble(code: bytes, constants: list, lines: list, version: int):
    """Linear sweep of the code using the operand shapes of q0vm's interpreter. Function bodies follow
    their Define* instruction inline, so a linear sweep reaches every instruction the compiler emits."""
    ins, problems = [], []
    ip = 0
    starts = set()

    def name_of(idx, at):
        if idx >= len(constants):
            problems.append(f"code {at}: qvm constant index outside pool ({idx})")
            return None
        c = constants[idx]
        if c["kind"] not in ("string", "ident", "raw"):
            problems.append(f"code {at}: qvm name operand points to a non-string constant ({idx})")
        return c.get("value")

    while ip < len(code):
        at = ip
        op = code[ip]
        ip += 1
        starts.add(at)
        if op >= len(OPCODES):
            problems.append(f"code {at}: unknown qvm opcode {op}")
            ins.append({"offset": at, "line": line_at(lines, at), "op": f"<unknown {op}>", "opcode": op,
                        "raw_rest": Blob(code[at:], at, "undecodable code from here")})
            break
        name = OPCODES[op]
        rec: dict = {"offset": at, "line": line_at(lines, at), "op": name, "opcode": op}
        if MIN_VERSION.get(name, 1) > version:
            problems.append(f"code {at}: {name} needs bytecode version {MIN_VERSION[name]}, chunk is version {version}")
        args, text = [], []
        try:
            argc = 0
            for k in SHAPES.get(name, ""):
                if k in "nct":
                    if ip + 4 > len(code):
                        raise _Trunc
                    v = struct.unpack_from("<I", code, ip)[0]
                    ip += 4
                    if k == "c":
                        c = constants[v] if v < len(constants) else None
                        if c is None:
                            problems.append(f"code {at}: qvm constant index outside pool ({v})")
                        args.append({"const": v, "value": c and c.get("value"), "kind": c and c["kind"]})
                        text.append(f"#{v} " + (json.dumps(c.get("value"), ensure_ascii=False) if c else "?"))
                    elif k == "n":
                        nm = name_of(v, at)
                        args.append({"name_const": v, "name": nm})
                        text.append(f"{nm}" if nm is not None else f"#{v}?")
                    else:
                        args.append({"target": v})
                        text.append(f"-> {v}")
                        rec["target"] = v
                elif k in "as":
                    if ip >= len(code):
                        raise _Trunc
                    v = code[ip]
                    ip += 1
                    if k == "a":
                        argc = v
                        args.append({"argc": v})
                        text.append(f"argc={v}")
                    else:
                        if v > 1:
                            problems.append(f"code {at}: invalid qvm range variable scope ({v})")
                        args.append({"local": v == 1, "scope_byte": v})
                        text.append("local" if v == 1 else "global")
                elif k == "P":
                    ps = []
                    for _ in range(argc):
                        if ip + 4 > len(code):
                            raise _Trunc
                        v = struct.unpack_from("<I", code, ip)[0]
                        ip += 4
                        ps.append(name_of(v, at))
                    args.append({"params": ps})
                    text.append("(" + ", ".join(map(str, ps)) + ")")
        except _Trunc:
            problems.append(f"code {at}: truncated qvm bytecode operand ({name})")
            rec.update(args=args, raw_rest=Blob(code[at:], at, "truncated instruction"))
            ins.append(rec)
            break
        rec["args"] = args
        rec["size"] = ip - at
        rec["text"] = (name + " " + " ".join(text)).strip()
        ins.append(rec)
    for r in ins:
        if "target" in r:
            t = r["target"]
            if r["op"] == "RangeNext":
                if t >= len(code) or code[t] != OP["RangeEnd"]:
                    problems.append(f"code {r['offset']}: range exit does not point to RangeEnd ({t})")
            elif r["op"].startswith("Define"):
                if t > len(code):
                    problems.append(f"code {r['offset']}: function body end outside code ({t})")
            elif t > len(code):
                problems.append(f"code {r['offset']}: jump target outside code ({t})")
            elif t != len(code) and t not in starts:
                problems.append(f"code {r['offset']}: jump target {t} is not an instruction boundary")
    labels = sorted({r["target"] for r in ins if "target" in r})
    return ins, problems, labels


@register
class QvmConverter:
    id = "qvm"
    name = "q0idmation QVM bytecode (compiled q0lang)"
    extensions = (".qvm",)
    description = "QVM\\0 chunk from q0vm: constant pool, line table, full disassembly with the crate's opcode names and operands, every Chunk::decode check with offsets."

    def sniff(self, head, path):
        if head[:4] == QVM_MAGIC:
            return 1.0
        return 0.4 if path.lower().endswith(".qvm") else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        d = decode_qvm(data)
        ver = d.get("version", 0)
        code = d["code"]
        ins, problems, labels = ([], [], [])
        if code is not None:
            ins, problems, labels = disassemble(code, d["constants"], d["lines"], ver)
        if d["error"]:
            rep.warn(f"Chunk::decode fails at offset {d['error_offset']}: {d['error']}")
            rest = d.get("consumed", 0)
            if rest < len(data) and "trailing" not in d:
                rep.unparsed.append(Blob(data[rest:], rest, "bytes after the decode error"))
        for p in problems:
            rep.warn(p)
        if "trailing" in d:
            rep.unparsed.append(d["trailing"])
        consts = d["constants"]
        kinds: dict = {}
        for c in consts:
            kinds[c["kind"]] = kinds.get(c["kind"], 0) + 1
        ops: dict = {}
        for r in ins:
            ops[r["op"]] = ops.get(r["op"], 0) + 1
        funcs = [{"name": r["args"][0]["name"], "visibility": "public" if r["op"] == "DefinePublic" else "private",
                  "params": r["args"][2]["params"], "entry": r["offset"] + r["size"], "end": r["args"][3]["target"],
                  "line": r["line"]} for r in ins if r["op"].startswith("Define") and "size" in r]
        rep.data = {
            "magic": "QVM\\0", "version": ver, "supported_versions": f"1..{QVM_VERSION}",
            "decodes_in_q0vm": d["error"] is None, "decode_error": d["error"], "decode_error_offset": d["error_offset"],
            "constants": consts, "code_offset": d.get("code_offset"), "code_length": len(code) if code is not None else None,
            "code": Blob(code, d.get("code_offset"), "bytecode") if code is not None else None,
            "lines": d["lines"], "functions": funcs, "jump_targets": labels,
            "instructions": ins, "problems": problems,
        }
        rep.summary = {"qvm_version": ver, "constants": len(consts), "constant_kinds": kinds,
                       "code_bytes": len(code) if code is not None else None, "instructions": len(ins),
                       "functions": [f["name"] for f in funcs], "opcodes_used": ops,
                       "valid": d["error"] is None and not problems}
        S = rep.markdown_sections
        if d["error"] or problems:
            S.append(("Problems", "\n".join(f"- {p}" for p in ([f"offset {d['error_offset']}: {d['error']}"] if d["error"] else []) + problems)))
        S.append(("Constant pool", table([{"#": c["index"], "kind": c["kind"], "value": json.dumps(c["value"], ensure_ascii=False)} for c in consts], opts)))
        if funcs:
            S.append(("Functions", table([{"name": f["name"], "visibility": f["visibility"], "params": ", ".join(map(str, f["params"])),
                                            "body": f"{f['entry']}..{f['end']}", "line": f["line"]} for f in funcs], opts)))
        lab = set(labels)
        lst = []
        last_line = None
        for r in ins:
            if r["offset"] in lab:
                lst.append(f"L{r['offset']}:")
            ln = r["line"]
            src = f"; line {ln}" if ln != last_line else ""
            last_line = ln
            lst.append(f"  {r['offset']:5d}  {r.get('text', r['op']):<48} {src}".rstrip())
        if code is not None and len(code) in lab:
            lst.append(f"L{len(code)}:  (end of code)")
        S.append(("Disassembly", "```text\n" + "\n".join(lst) + "\n```"))
        rep._md_skip_full = False
        return rep


# ---------------------------------------------------------------- QIR
QIR_MAGIC = b"Q0QIR\0\0\x01"
QIR_TRAILER = 40
QIR_FORMAT = 1


def fnv1a64(b: bytes) -> int:
    h = 0xCBF29CE484222325
    for x in b:
        h = ((h ^ x) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def is_app_id(s: str) -> bool:
    parts = s.split(".")
    return len(parts) >= 2 and all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", p) for p in parts)


def manifest_problems(m: dict) -> list:
    """Manifest::problems, applied to the fields present (serde defaults fill the rest in the crate)."""
    out = []
    app, win, ren = m.get("app") or {}, m.get("window") or {}, m.get("render") or {}
    if "name" in app and not str(app["name"]).strip():
        out.append("the app needs a name")
    if "id" in app and not is_app_id(str(app["id"])):
        out.append(f"\"{app['id']}\" is not an app id: use two or more dot-separated parts of letters, digits and _, each starting with a letter (com.author.game)")
    if "version" in app and any(not re.fullmatch(r"\+?[0-9]+", p) or int(p) > 0xFFFFFFFF for p in str(app["version"]).split(".")):
        out.append(f"version \"{app['version']}\" should be numbers separated by dots, like 1.0.0")
    w, h = win.get("width"), win.get("height")
    if isinstance(w, int) and isinstance(h, int):
        if w < 64 or h < 64:
            out.append("the window must be at least 64 × 64")
        if win.get("min_width", 0) > w or win.get("min_height", 0) > h:
            out.append("the minimum window size is larger than the window")
    if "msaa" in ren and ren["msaa"] not in (1, 2, 4, 8):
        out.append("anti-aliasing must be 1, 2, 4 or 8 samples")
    return out


def find_qir(data: bytes):
    return len(data) >= QIR_TRAILER and data[-QIR_TRAILER:-QIR_TRAILER + 8] == QIR_MAGIC


@register
class QirConverter:
    id = "qir"
    name = "q0idmation QIR app bundle (Q0Build)"
    extensions = (".qir",)
    description = "Q0QIR trailer at the end of a file (app.qir, or appended to q0player.exe / AppImage): manifest JSON, icon PNG, embedded q0s/q1s movie (converted as a child), FNV-1a checksum, Manifest::problems."

    def sniff(self, head, path):
        # the trailer is at the end; registry only passes the head, so rely on the extension + JSON start
        if path.lower().endswith(".qir"):
            return 0.9 if head[:1] == b"{" else 0.5
        return 0.0

    def sniff_tail(self, tail, size, path):
        """Registry trailer hook: only the last bytes are looked at (40-byte Q0QIR trailer)."""
        if size >= QIR_TRAILER and len(tail) >= QIR_TRAILER and tail[-QIR_TRAILER:-QIR_TRAILER + 8] == QIR_MAGIC:
            return 1.3  # a valid trailer outranks head magic (+ .exe/.AppImage extension hint) of the prefix program
        return 0.0

    def convert(self, data, path, opts) -> Report:
        from .containers import convert_child
        rep = Report(self.id, self.name)
        if not find_qir(data):
            rep.warn("no QIR bundle in this file")
            rep.data = {"raw": Blob(data, 0, "file")}
            rep.summary = {"valid": False}
            return rep
        t = data[-QIR_TRAILER:]
        payload_len, ml, il, mvl, csum = struct.unpack_from("<QIIQQ", t, 8)
        tr = {"offset": len(data) - QIR_TRAILER, "magic": "Q0QIR\\0\\0\\x01", "layout_version": 1,
              "payload_len": payload_len, "manifest_len": ml, "icon_len": il, "movie_len": mvl, "checksum": f"{csum:016x}"}
        problems = []
        want = ml + il + mvl
        end = len(data) - QIR_TRAILER
        if payload_len != want:
            problems.append(f"the QIR bundle is cut short (trailer payload_len {payload_len} != manifest+icon+movie {want})")
        start = end - want
        rep.data = {"trailer": tr}
        if start < 0:
            problems.append("the QIR bundle is cut short (lengths exceed file)")
            for p in problems:
                rep.warn(p)
            rep.unparsed.append(Blob(data[:end], 0, "bytes before trailer"))
            rep.summary = {"valid": False}
            return rep
        payload = data[start:end]
        actual = fnv1a64(payload)
        tr["checksum_actual"] = f"{actual:016x}"
        tr["checksum_ok"] = actual == csum
        if actual != csum:
            problems.append("the QIR bundle is damaged (checksum mismatch)")
        if start:
            rep.data["prefix"] = {"length": start, "kind": "PE executable (q0player.exe)" if data[:2] == b"MZ" else
                                  "ELF (AppImage runtime)" if data[:4] == b"\x7fELF" else "unknown",
                                  "bytes": Blob(data[:start], 0, "program in front of the bundle")}
        mbytes = payload[:ml]
        manifest = None
        try:
            manifest = json.loads(mbytes.decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            problems.append(f"the QIR manifest cannot be read: {e}")
        man = {"offset": start, "length": ml, "text": mbytes.decode("utf-8", "replace"), "parsed": manifest}
        if isinstance(manifest, dict):
            fmt = manifest.get("format", QIR_FORMAT)
            if isinstance(fmt, int) and fmt > QIR_FORMAT:
                problems.append(f"this app was built for a newer runtime (manifest format {fmt}, this runtime reads {QIR_FORMAT})")
            man["problems"] = manifest_problems(manifest)
        rep.data["manifest"] = man
        icon = payload[ml:ml + il]
        if il:
            ic = {"offset": start + ml, "length": il, "is_png": icon[:8] == b"\x89PNG\r\n\x1a\n"}
            if icon[16:24] and ic["is_png"]:
                ic["width"], ic["height"] = struct.unpack(">II", icon[16:24])
            ic["bytes"] = Blob(icon, start + ml, "icon PNG")
            rep.data["icon"] = ic
        movie = payload[ml + il:]
        mv = {"offset": start + ml + il, "length": len(movie), "magic": movie[:4].decode("latin-1")}
        if movie:
            child = convert_child(movie, f"{path}!/movie" + (".q1s" if movie[:4] == b"Q1S\0" else ".q0s"), opts)
            rep.children.append(child)
            mv["child_index"] = len(rep.children) - 1
            mv["child_format"] = child.format_id
        rep.data["movie"] = mv
        rep.data["valid_for_q0qir"] = not problems
        rep.data["problems"] = problems
        for p in problems:
            rep.warn(p)
        app = (manifest or {}).get("app", {}) if isinstance(manifest, dict) else {}
        rep.summary = {"app": app.get("name"), "id": app.get("id"), "version": app.get("version"),
                       "manifest_format": (manifest or {}).get("format") if isinstance(manifest, dict) else None,
                       "prefix_bytes": start, "icon_bytes": il, "movie_bytes": len(movie),
                       "checksum_ok": tr["checksum_ok"], "valid": not problems}
        if isinstance(manifest, dict):
            rep.markdown_sections.append(("Manifest", "```json\n" + json.dumps(manifest, indent=2, ensure_ascii=False) + "\n```"))
        return rep
