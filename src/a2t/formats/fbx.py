"""Autodesk FBX: binary (6.x/7.x incl. 7.5+ 64-bit node records, zlib-compressed array properties) and ASCII.

Layer 1 — the node tree, losslessly: every node with every property typed (Y/C/I/F/D/L scalars, S strings, R raw
bytes, f/d/l/i/b arrays). Arrays up to a per-array / per-file value budget are inlined; larger ones become a summary
(count, min, max, first values, stored encoding) + the bytes exactly as stored in the file (compressed or not).
Binary strings ``Name\\x00\\x01Class`` are shown in the ASCII convention ``Class::Name``.

Layer 2 — semantics: FBXHeaderExtension (version, creator, creation time, SceneInfo), GlobalSettings (axes, unit
scale, TimeMode/frame rate, time span), Definitions (object type counts), Objects (Model with Lcl transforms,
Geometry counts/bounds/face sizes/layer elements, Material, Texture, Video with embedded Content converted as a
child, Deformer Skin/Cluster/BlendShape, Pose, NodeAttribute, AnimationStack/Layer/CurveNode/Curve with key times
(FBX ticks -> seconds) and values within a budget), Connections (OO/OP with property names) resolved into a scene
hierarchy, animation bindings, skin bindings and texture/material links; Takes.
"""
from __future__ import annotations

import array
import math
import re
import struct
import sys
import zlib

from .. import budget
from ..core import Blob, Coverage, Report
from ..markdown import esc, table
from ..registry import register

MAGIC = b"Kaydara FBX Binary  \x00"
FOOT_MAGIC = bytes.fromhex("f85a8c6adef5d97eece90ce3758f290b")   # last 16 bytes of SDK-written binary files
TICKS = 46186158000                 # FBX KTime ticks per second
MAX_INLINE_ARRAY = 4096             # values of one array property inlined in the node tree
MAX_INLINE_TOTAL = 200_000          # array values inlined per file (rest: summary + stored bytes)
MAX_ARRAY_ELEMS = budget.MAX_TABLE_ENTRIES * 4   # elements decoded from one array property (semantics: counts/bounds)
MAX_NODES = 2_000_000               # nodes materialised per file
MAX_KEY_VALUES = 20000              # animation key times/values listed per file
MAX_KEYS_PER_CURVE = 2000
MAX_TOKENS = 30_000_000             # ASCII tokens per file
MAX_LIST = 5000                     # rows in semantic lists (objects of one kind are all kept; markdown capped)

TIME_MODES = {0: ("default", None), 1: ("120 fps", 120.0), 2: ("100 fps", 100.0), 3: ("60 fps", 60.0), 4: ("50 fps", 50.0),
              5: ("48 fps", 48.0), 6: ("30 fps", 30.0), 7: ("30 fps drop-frame", 30.0), 8: ("NTSC drop-frame 29.97", 29.97003),
              9: ("NTSC full-frame 29.97", 29.97003), 10: ("PAL 25", 25.0), 11: ("cinema 24", 24.0), 12: ("1000 fps", 1000.0),
              13: ("cinema ND 23.976", 23.976), 14: ("custom", None), 15: ("96 fps", 96.0), 16: ("72 fps", 72.0),
              17: ("59.94 fps", 59.94), 18: ("119.88 fps", 119.88)}
AXES = {0: "X", 1: "Y", 2: "Z"}
ARR = {"f": ("f", 4), "d": ("d", 8), "l": ("q", 8), "i": ("i", 4), "b": ("B", 1), "c": ("B", 1)}   # "c": byte array (seen in the wild)


def f32(x):
    """Shortest decimal that round-trips the float32 value (exact, readable)."""
    if not math.isfinite(x):
        return str(x)
    for p in (6, 7, 8, 9):
        s = float("%.*g" % (p, x))
        try:
            if struct.pack("<f", s) == struct.pack("<f", x):
                return s
        except OverflowError:
            break
    return x


def fnum(x):
    return x if not isinstance(x, float) or math.isfinite(x) else str(x)


class FArr:
    """An array property: values (decoded) and the bytes as stored."""
    __slots__ = ("t", "count", "encoding", "stored", "offset", "values", "problem")

    def __init__(self, t, count, encoding=None, stored=None, offset=None, values=None, problem=None):
        self.t, self.count, self.encoding, self.stored, self.offset, self.values, self.problem = t, count, encoding, stored, offset, values, problem


class FNode:
    __slots__ = ("name", "props", "types", "children", "offset", "line")

    def __init__(self, name, offset=None, line=None):
        self.name, self.props, self.types, self.children, self.offset, self.line = name, [], "", [], offset, line

    def child(self, name):
        for c in self.children:
            if c.name == name:
                return c
        return None

    def all(self, name):
        return [c for c in self.children if c.name == name]

    def val(self, name, default=None):
        c = self.child(name)
        if c is None or not c.props:
            return default
        v = c.props[0]
        return v.values if isinstance(v, FArr) else v


def numbers(node):
    """Numeric values of a node: its array property, or its scalar numeric properties (FBX 6 ASCII style)."""
    if node is None:
        return []
    if len(node.props) == 1 and isinstance(node.props[0], FArr):
        return node.props[0].values or []
    if node.props and isinstance(node.props[0], FArr):
        return node.props[0].values or []
    return [p for p in node.props if isinstance(p, (int, float)) and not isinstance(p, bool)]


class _Bad(Exception):
    pass


# ------------------------------------------------------------------------------------------------ binary

class BinaryParser:
    def __init__(self, data, rep):
        self.d, self.rep = data, rep
        self.version = struct.unpack_from("<I", data, 23)[0] if len(data) >= 27 else 0
        self.wide = self.version >= 7500
        self.hdr = 25 if self.wide else 13
        self.nodes = 0
        self.lossy_strings = 0

    def string(self, raw, off):
        try:
            s = raw.decode("utf-8")
        except UnicodeDecodeError:
            s = raw.decode("utf-8", "replace")
            self.lossy_strings += 1
            if self.lossy_strings <= 1000:
                self.rep.unparsed.append(Blob(raw, off, "FBX string property that is not valid UTF-8"))
        if "\x00\x01" in s:
            name, _, cls = s.partition("\x00\x01")
            s = f"{cls}::{name}"
        return s

    def parse(self):
        d, n = self.d, len(self.d)
        pos, roots, end_seen = 27, [], False
        while pos < n:
            try:
                node, pos2 = self.node(pos, 0)
            except _Bad as e:
                self.rep.errors.append({"converter": "fbx", "error": str(e), "offset": pos})
                break
            pos = pos2
            if node is None:
                end_seen = True
                break
            roots.append(node)
        return roots, pos, end_seen

    def node(self, pos, depth):
        d, n = self.d, len(self.d)
        if pos + self.hdr > n:
            raise _Bad(f"node record header truncated at {pos}")
        if self.wide:
            end, nprops, plen = struct.unpack_from("<QQQ", d, pos)
        else:
            end, nprops, plen = struct.unpack_from("<III", d, pos)
        nlen = d[pos + self.hdr - 1]
        if end == 0 and nprops == 0 and plen == 0 and nlen == 0:
            return None, pos + self.hdr
        p = pos + self.hdr + nlen
        if end > n:
            raise _Bad(f"node end offset {end} beyond file size {n}")
        if end < p or p + plen > end:
            raise _Bad(f"node at {pos}: inconsistent end offset {end} / property length {plen}")
        if depth > budget.MAX_TREE_DEPTH:
            raise _Bad(f"node nesting deeper than {budget.MAX_TREE_DEPTH} at {pos}")
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise _Bad(f"more than {MAX_NODES} nodes (budget)")
        node = FNode(d[pos + self.hdr:p].decode("latin-1"), pos)
        q = self.props(node, p, p + plen, nprops)
        if q != p + plen:
            self.rep.warn(f"node {node.name!r} at {pos}: properties end at {q}, declared {p + plen}")
        q = p + plen
        while q < end:
            if end - q == self.hdr and not any(d[q:end]):
                q = end
                break
            try:
                ch, q2 = self.node(q, depth + 1)
            except _Bad as e:
                self.rep.errors.append({"converter": "fbx", "error": f"in {node.name!r}: {e}", "offset": q})
                self.rep.unparsed.append(Blob(d[q:end], q, f"undecoded rest of node {node.name!r}"))
                break
            if ch is None:
                q = q2
                break
            node.children.append(ch)
            q = q2
        if q < end and not node.children:
            self.rep.unparsed.append(Blob(d[q:end], q, f"bytes after properties of node {node.name!r}"))
        return node, end

    def props(self, node, p, lim, nprops):
        d = self.d
        types = []
        for _ in range(min(nprops, 1 << 24)):
            if p >= lim:
                self.rep.warn(f"node {node.name!r}: property list ends before {nprops} properties")
                break
            t = chr(d[p])
            p += 1
            try:
                if t == "Y":
                    v = struct.unpack_from("<h", d, p)[0]; p += 2
                elif t == "C":      # 0/1 as bool; writers also store the characters 'T'/'F'/'Y'/'N' -> kept as that letter
                    v = bool(d[p]) if d[p] in (0, 1) else chr(d[p]); p += 1
                elif t == "I":
                    v = struct.unpack_from("<i", d, p)[0]; p += 4
                elif t == "F":
                    v = f32(struct.unpack_from("<f", d, p)[0]); p += 4
                elif t == "D":
                    v = fnum(struct.unpack_from("<d", d, p)[0]); p += 8
                elif t == "L":
                    v = struct.unpack_from("<q", d, p)[0]; p += 8
                elif t in "SR":
                    ln = struct.unpack_from("<I", d, p)[0]; p += 4
                    if p + ln > lim:
                        raise _Bad(f"{t} property length {ln} runs past the node")
                    raw = d[p:p + ln]
                    v = self.string(raw, p) if t == "S" else Blob(raw, p, f"raw property of {node.name}")
                    p += ln
                elif t in ARR:
                    cnt, enc, clen = struct.unpack_from("<III", d, p); p += 12
                    if p + clen > lim:
                        raise _Bad(f"array property length {clen} runs past the node")
                    v = self.array(t, cnt, enc, d[p:p + clen], p, node.name)
                    p += clen
                else:
                    raise _Bad(f"unknown property type {t!r} (0x{ord(t):02x})")
            except (struct.error, _Bad) as e:
                self.rep.errors.append({"converter": "fbx", "error": f"node {node.name!r} property {len(types)}: {e}", "offset": p})
                if p < lim:
                    self.rep.unparsed.append(Blob(d[p - 1:lim], p - 1, f"undecoded properties of node {node.name!r}"))
                return lim
            types.append(t)
            node.props.append(v)
        node.types = "".join(types)
        return p

    def array(self, t, cnt, enc, stored, off, owner):
        tc, sz = ARR[t]
        a = FArr(t, cnt, "zlib" if enc == 1 else "raw" if enc == 0 else f"unknown {enc}", stored, off)
        if cnt > MAX_ARRAY_ELEMS:
            budget.note(self.rep, "FBX array elements decoded", MAX_ARRAY_ELEMS, kept="stored bytes", node=owner)
            a.problem = "not decoded (budget)"
            return a
        want = cnt * sz
        if enc == 1:
            try:
                raw = budget.inflate(stored, max_out=want)
            except zlib.error as e:
                a.problem = f"zlib: {e}"
                self.rep.errors.append({"converter": "fbx", "error": f"array in {owner!r}: zlib: {e}", "offset": off})
                return a
            if getattr(raw, "budget_hit", False):
                budget.note(self.rep, "FBX inflated array bytes", raw.cap, kept="stored bytes")
        elif enc == 0:
            raw = stored
        else:
            a.problem = f"unknown array encoding {enc}"
            self.rep.errors.append({"converter": "fbx", "error": f"array in {owner!r}: unknown encoding {enc}", "offset": off})
            return a
        if len(raw) != want:
            a.problem = f"decoded {len(raw)} bytes, expected {want}"
            self.rep.warn(f"array in {owner!r} at {off}: {a.problem}")
            raw = raw[:len(raw) // sz * sz]
        arr = array.array(tc)
        arr.frombytes(bytes(raw))
        if sys.byteorder == "big":
            arr.byteswap()
        a.values = arr
        return a


# ------------------------------------------------------------------------------------------------ ASCII

_TOK = re.compile(r"""
  [ \t\r\n]+
| (?P<c>;[^\n]*)
| (?P<s>"[^"]*")
| (?P<k>[A-Za-z_][\w|\-.]*)[ \t]*:
| (?P<a>\*\d+)
| (?P<n>[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)(?![\w.])
| (?P<p>[{},])
| (?P<w>[^\s,{}";:]+)
| (?P<x>.)
""", re.X | re.S)


class AsciiParser:
    def __init__(self, text, rep):
        self.text, self.rep = text, rep
        self.toks = []
        self.i = 0
        self.nodes = 0

    def lex(self):
        out = self.toks
        for m in _TOK.finditer(self.text):
            k = m.lastgroup
            if k is None or k == "c":
                continue
            if len(out) >= MAX_TOKENS:
                budget.note(self.rep, "FBX ASCII tokens", MAX_TOKENS, kept="full text")
                break
            if k == "x":
                self.rep.warn(f"unexpected character {m.group()!r} at line {self.text.count(chr(10), 0, m.start()) + 1}")
                continue
            out.append((k, m.group(k), m.start()))

    def line(self, pos):
        return self.text.count("\n", 0, pos) + 1

    def parse(self):
        self.lex()
        return self.block(0, False)

    def value(self, tok):
        k, s, _ = tok
        if k == "s":
            return "S", s[1:-1].replace("&quot;", '"')
        if k == "n":
            if re.fullmatch(r"[-+]?\d+", s):
                v = int(s)
                return ("I" if -2 ** 31 <= v < 2 ** 31 else "L"), v
            return "D", fnum(float(s))
        return "w", s

    def block(self, depth, braced):
        nodes, toks = [], self.toks
        while self.i < len(toks):
            k, s, pos = toks[self.i]
            self.i += 1
            if k == "p" and s == "}":
                if braced:
                    return nodes
                self.rep.warn(f"stray '}}' at line {self.line(pos)}")
                continue
            if k != "k":
                self.rep.warn(f"unexpected token {s[:40]!r} at line {self.line(pos)}")
                continue
            self.nodes += 1
            if self.nodes > MAX_NODES:
                budget.note(self.rep, "FBX nodes", MAX_NODES, kept="full text")
                self.i = len(toks)
                return nodes
            node = FNode(s, None, pos)
            types = []
            if self.i + 1 < len(toks) and toks[self.i][1] == "," and toks[self.i][0] == "p" and toks[self.i + 1][0] in ("s", "n", "w"):
                self.i += 1     # "Content: ,\n "base64..."" (ASCII FBX embedded media)
            while self.i < len(toks):
                k2, s2, p2 = toks[self.i]
                if k2 == "a":
                    self.i += 1
                    t, v = self.star_array(int(s2[1:]), node.name)
                    types.append(t)
                    node.props.append(v)
                elif k2 in ("s", "n", "w"):
                    self.i += 1
                    t, v = self.value(toks[self.i - 1])
                    types.append(t)
                    node.props.append(v)
                else:
                    break
                if self.i < len(toks) and toks[self.i][0] == "p" and toks[self.i][1] == ",":
                    self.i += 1
                    continue
                break
            if len(node.props) > 16 and all(t in "IDL" for t in types):   # FBX 6 style long numeric lists
                vals = node.props
                t = "d" if "D" in types else "l" if "L" in types else "i"
                node.props, types = [FArr(t, len(vals), "ascii", None, None, vals)], [t]
            node.types = "".join(types)
            if self.i < len(toks) and toks[self.i][0] == "p" and toks[self.i][1] == "{":
                self.i += 1
                if depth >= budget.MAX_TREE_DEPTH:
                    self.rep.errors.append({"converter": "fbx", "error": f"nesting deeper than {budget.MAX_TREE_DEPTH} at line {self.line(pos)}"})
                    self.skip_block()
                else:
                    node.children = self.block(depth + 1, True)
            nodes.append(node)
        if braced:
            self.rep.warn("unclosed '{' at end of file")
        return nodes

    def skip_block(self):
        lvl = 1
        while self.i < len(self.toks) and lvl:
            k, s, _ = self.toks[self.i]
            self.i += 1
            if k == "p":
                lvl += 1 if s == "{" else -1 if s == "}" else 0

    def star_array(self, n, owner):
        toks = self.toks
        vals = []
        if self.i < len(toks) and toks[self.i][1] == "{":
            self.i += 1
            while self.i < len(toks):
                k, s, pos = toks[self.i]
                self.i += 1
                if k == "p" and s == "}":
                    break
                if k == "n":
                    if len(vals) < MAX_ARRAY_ELEMS:
                        vals.append(self.value((k, s, pos))[1])
                elif k == "k" and s == "a" or k == "p":
                    continue
                else:
                    self.rep.warn(f"array of {owner!r}: unexpected token {s[:40]!r} at line {self.line(pos)}")
        if n > MAX_ARRAY_ELEMS:
            budget.note(self.rep, "FBX array elements decoded", MAX_ARRAY_ELEMS, kept="full text", node=owner)
        t = "d" if any(isinstance(v, float) or isinstance(v, str) for v in vals) else "i"
        if t == "i" and any(not -2 ** 31 <= v < 2 ** 31 for v in vals):
            t = "l"
        a = FArr(t, n, "ascii", None, None, vals)
        if len(vals) != n and n <= MAX_ARRAY_ELEMS:
            a.problem = f"declared *{n}, found {len(vals)} values"
            self.rep.warn(f"array of {owner!r}: {a.problem}")
        return t, a


# ------------------------------------------------------------------------------------------------ JSON of the node tree

class Jsonizer:
    def __init__(self, rep):
        self.rep = rep
        self.inlined = 0
        self.summarised = 0

    def arr(self, a: FArr):
        vals = a.values
        if vals is not None and len(vals) <= MAX_INLINE_ARRAY and self.inlined + len(vals) <= MAX_INLINE_TOTAL and not a.problem:
            self.inlined += len(vals)
            return [f32(v) for v in vals] if a.t == "f" else [fnum(v) for v in vals]
        if vals is not None and len(vals) <= MAX_INLINE_ARRAY and self.inlined + len(vals) > MAX_INLINE_TOTAL:
            budget.note(self.rep, "FBX array values inlined", MAX_INLINE_TOTAL, kept="summary + stored bytes")
        self.summarised += 1
        out = {"array": a.t, "count": a.count, "encoding": a.encoding}
        if vals:
            fin = [v for v in vals[:MAX_ARRAY_ELEMS] if isinstance(v, (int, float)) and (not isinstance(v, float) or math.isfinite(v))]
            if fin:
                out["min"], out["max"] = fnum(min(fin)), fnum(max(fin))
            out["first"] = [f32(v) if a.t == "f" else fnum(v) for v in vals[:12]]
            out["decoded"] = len(vals)
        if a.problem:
            out["problem"] = a.problem
        if a.stored is not None:
            out["stored_bytes"] = len(a.stored)
            out["raw"] = Blob(a.stored, a.offset, f"array {a.t}[{a.count}] as stored ({a.encoding})")
        else:
            out["raw"] = "values are in the FBX text blob"
        return out

    def node(self, n: FNode, depth=0):
        o = {"name": n.name}
        if n.props:
            o["types"] = n.types
            o["props"] = [self.arr(p) if isinstance(p, FArr) else p for p in n.props]
        if n.offset is not None and depth == 0:
            o["offset"] = n.offset
        if n.children:
            o["children"] = [self.node(c, depth + 1) for c in n.children]
        return o


# ------------------------------------------------------------------------------------------------ semantics

def secs(t):
    return round(t / TICKS, 6) if isinstance(t, int) and not isinstance(t, bool) else None


def props70(node):
    """Properties70 (P: name, type, label, flags, values...) or Properties60 (Property: name, type, flags, values...)."""
    out = {}
    if node is None:
        return out
    p70 = node.child("Properties70")
    if p70 is not None:
        for p in p70.all("P"):
            if not p.props or not isinstance(p.props[0], str):
                continue
            vals = [fnum(x) if not isinstance(x, FArr) else list(x.values or [])[:64] for x in p.props[4:]]
            out[p.props[0]] = {"type": p.props[1] if len(p.props) > 1 else None,
                               **({"label": p.props[2]} if len(p.props) > 2 and p.props[2] else {}),
                               **({"flags": p.props[3]} if len(p.props) > 3 and p.props[3] else {}),
                               "value": vals[0] if len(vals) == 1 else vals}
        return out
    p60 = node.child("Properties60")
    if p60 is not None:
        for p in p60.all("Property"):
            if not p.props or not isinstance(p.props[0], str):
                continue
            vals = [fnum(x) for x in p.props[3:] if not isinstance(x, FArr)]
            out[p.props[0]] = {"type": p.props[1] if len(p.props) > 1 else None,
                               **({"flags": p.props[2]} if len(p.props) > 2 and p.props[2] else {}),
                               "value": vals[0] if len(vals) == 1 else vals}
    return out


def pv(props, name, default=None):
    e = props.get(name)
    return e["value"] if e is not None else default


def split_name(s):
    if isinstance(s, str) and "::" in s:
        cls, _, name = s.partition("::")
        return cls, name
    return None, s if isinstance(s, str) else None


def bounds3(vals):
    n = len(vals) // 3
    if not n:
        return None
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for k in range(3):
        col = [v for v in vals[k:n * 3:3] if isinstance(v, (int, float)) and math.isfinite(v)]
        if col:
            lo[k], hi[k] = min(col), max(col)
    if lo[0] > hi[0]:
        return None
    r = lambda x: round(x, 6) if math.isfinite(x) else str(x)  # noqa: E731
    return {"min": [r(x) for x in lo], "max": [r(x) for x in hi], "size": [r(hi[i] - lo[i]) for i in range(3)]}


class Semantics:
    def __init__(self, roots, rep, opts, version):
        self.roots, self.rep, self.opts, self.version = roots, rep, opts, version
        self.top = {}
        for n in roots:
            self.top.setdefault(n.name, n)
        self.objs = {}           # id -> record
        self.order = []
        self.key_budget = MAX_KEY_VALUES

    def run(self):
        D = self.rep.data
        D["header"] = self.header()
        D["global_settings"] = self.global_settings()
        D["definitions"] = self.definitions()
        D["documents"] = self.documents()
        self.objects()
        D["objects"] = [self.objs[i] for i in self.order]
        D["connections"] = self.connections()
        D["scene"] = self.hierarchy()
        D["animation"] = self.animation()
        D["skins"] = self.skins()
        D["material_links"] = self.material_links()
        D["takes"] = self.takes()

    # --- header / settings
    def header(self):
        h = {}
        ext = self.top.get("FBXHeaderExtension")
        if ext is not None:
            for k in ("FBXHeaderVersion", "FBXVersion", "EncryptionType", "Creator"):
                v = ext.val(k)
                if v is not None:
                    h[k] = v
            ts = ext.child("CreationTimeStamp")
            if ts is not None:
                t = {k: ts.val(k) for k in ("Year", "Month", "Day", "Hour", "Minute", "Second", "Millisecond")}
                h["CreationTimeStamp"] = t
                if all(isinstance(t[k], int) for k in t):
                    h["created"] = "%04d-%02d-%02d %02d:%02d:%02d.%03d" % tuple(t[k] for k in t)
            si = ext.child("SceneInfo")
            if si is not None:
                p = props70(si)
                h["SceneInfo"] = {"name": si.props[0] if si.props else None, "type": si.val("Type"),
                                  "metadata": {c.name: c.props[0] if c.props else None for c in (si.child("MetaData").children if si.child("MetaData") else [])},
                                  "properties": p}
                for k in ("ApplicationVendor", "ApplicationName", "ApplicationVersion"):
                    for pre in ("Original|", "LastSaved|"):
                        if pre + k in p and k not in h:
                            h[k] = p[pre + k]["value"]
        for k in ("Creator", "CreationTime"):
            n = self.top.get(k)
            if n is not None and n.props:
                h["top_" + k] = n.props[0]
        fid = self.top.get("FileId")
        if fid is not None and fid.props and isinstance(fid.props[0], Blob):
            h["FileId"] = fid.props[0].data.hex()
        return h

    def global_settings(self):
        gs = self.top.get("GlobalSettings")
        if gs is None:      # FBX 6: Objects -> GlobalSettings
            ob = self.top.get("Objects")
            gs = ob.child("GlobalSettings") if ob is not None else None
        if gs is None:
            return {}
        p = props70(gs)
        out = {"version": gs.val("Version"), "properties": p}
        for k in ("Up", "Front", "Coord"):
            ax, sg = pv(p, f"{k}Axis"), pv(p, f"{k}AxisSign")
            if isinstance(ax, int):
                out[f"{k.lower()}_axis"] = ("-" if sg == -1 else "+") + AXES.get(ax, str(ax))
        usf = pv(p, "UnitScaleFactor")
        if isinstance(usf, (int, float)):
            out["unit_scale_factor"] = usf
            out["unit"] = {1: "centimeter", 100: "meter", 0.1: "millimeter", 2.54: "inch", 30.48: "foot", 100000: "kilometer"}.get(usf, f"{usf} cm")
        tm = pv(p, "TimeMode")
        if isinstance(tm, int):
            nm, fps = TIME_MODES.get(tm, (f"unknown {tm}", None))
            if tm == 14:
                fps = pv(p, "CustomFrameRate")
            out["time_mode"] = nm
            out["frame_rate"] = fps
        a, b = pv(p, "TimeSpanStart"), pv(p, "TimeSpanStop")
        if isinstance(a, int) and isinstance(b, int):
            out["time_span_seconds"] = [secs(a), secs(b)]
        return out

    def definitions(self):
        d = self.top.get("Definitions")
        if d is None:
            return {}
        types = {}
        for ot in d.all("ObjectType"):
            nm = ot.props[0] if ot.props else "?"
            types[str(nm)] = {"count": ot.val("Count"),
                              "templates": [pt.props[0] for pt in ot.all("PropertyTemplate") if pt.props]}
        return {"version": d.val("Version"), "count": d.val("Count"), "object_types": types}

    def documents(self):
        d = self.top.get("Documents")
        if d is None:
            return []
        out = []
        for doc in d.all("Document"):
            p = props70(doc)
            out.append({"id": doc.props[0] if doc.props else None, "name": doc.props[1] if len(doc.props) > 1 else None,
                        "root_node": doc.val("RootNode"), "active_animation_stack": pv(p, "ActiveAnimStackName")})
        return out

    # --- objects
    def objects(self):
        ob = self.top.get("Objects")
        if ob is None:
            return
        for n in ob.children:
            if n.name == "GlobalSettings":
                continue
            if n.props and isinstance(n.props[0], int) and not isinstance(n.props[0], bool):
                oid, full, sub = n.props[0], (n.props[1] if len(n.props) > 1 else None), (n.props[2] if len(n.props) > 2 else None)
            else:
                oid, full, sub = (n.props[0] if n.props else None), (n.props[0] if n.props else None), (n.props[1] if len(n.props) > 1 else None)
            cls, name = split_name(full)
            rec = {"id": oid, "kind": n.name, "name": name, "class": cls, "subclass": sub if isinstance(sub, str) else None}
            p = props70(n)
            fn = getattr(self, "obj_" + n.name, None)
            if fn is not None:
                try:
                    fn(n, rec, p)
                except (TypeError, ValueError, IndexError, KeyError, AttributeError) as e:
                    rec["problem"] = f"{type(e).__name__}: {e}"
                    self.rep.warn(f"{n.name} {name!r}: semantic decode failed ({e}); node tree kept")
            if p:
                rec["properties"] = p
            key = oid if isinstance(oid, (int, str)) else f"#{len(self.order)}"
            if key in self.objs:
                key = f"{key}#dup{len(self.order)}"
                rec["problem"] = "duplicate object id"
            self.objs[key] = rec
            self.order.append(key)

    def obj_Model(self, n, rec, p):
        for k, dk in (("Lcl Translation", "translation"), ("Lcl Rotation", "rotation"), ("Lcl Scaling", "scaling")):
            v = pv(p, k)
            if v is not None:
                rec[dk] = v
        for k in ("RotationOrder", "Visibility", "InheritType", "PreRotation", "PostRotation", "RotationPivot", "ScalingPivot", "DefaultAttributeIndex"):
            if k in p:
                rec.setdefault("transform_extra", {})[k] = p[k]["value"]
        for k in ("Version", "Shading", "Culling", "MultiLayer", "MultiTake"):
            v = n.val(k)
            if v is not None:
                rec.setdefault("model", {})[k] = v
        if n.child("Vertices") is not None:     # FBX 6: geometry lives inside the Model
            self.obj_Geometry(n, rec, p)

    def obj_Geometry(self, n, rec, p):
        g = {}
        v = numbers(n.child("Vertices"))
        if n.child("Vertices") is not None:
            g["vertices"] = len(v) // 3
            g["bounds"] = bounds3(v)
        pvi = numbers(n.child("PolygonVertexIndex"))
        if n.child("PolygonVertexIndex") is not None:
            sizes, cur, oob, nv = {}, 0, 0, len(v) // 3
            for x in pvi:
                if not isinstance(x, int):
                    continue
                cur += 1
                idx = ~x if x < 0 else x
                if idx >= nv:
                    oob += 1
                if x < 0:
                    sizes[cur] = sizes.get(cur, 0) + 1
                    cur = 0
            g["polygon_vertex_indices"] = len(pvi)
            g["polygons"] = sum(sizes.values())
            g["face_sizes"] = {("triangles" if k == 3 else "quads" if k == 4 else f"{k}-gons"): c for k, c in sorted(sizes.items())}
            if cur:
                g["unterminated_polygon_indices"] = cur
            if oob:
                g["out_of_range_indices"] = oob
                self.rep.warn(f"Geometry {rec.get('name')!r}: {oob} polygon indices point outside the vertex list")
        if n.child("Edges") is not None:
            g["edges"] = len(numbers(n.child("Edges")))
        for k in ("GeometryVersion", "Version"):
            if n.val(k) is not None:
                g[k] = n.val(k)
        if n.child("Indexes") is not None:     # Shape (blend shape target)
            g["shape_indexes"] = len(numbers(n.child("Indexes")))
        if n.child("Normals") is not None and n.child("LayerElementNormal") is None:
            g["shape_normals"] = len(numbers(n.child("Normals"))) // 3
        layers = []
        main = {"LayerElementNormal": ("Normals", 3), "LayerElementBinormal": ("Binormals", 3), "LayerElementTangent": ("Tangents", 3),
                "LayerElementUV": ("UV", 2), "LayerElementColor": ("Colors", 4), "LayerElementMaterial": ("Materials", 1),
                "LayerElementSmoothing": ("Smoothing", 1), "LayerElementVisibility": ("Visibility", 1),
                "LayerElementEdgeCrease": ("EdgeCrease", 1), "LayerElementPolygonGroup": ("PolygonGroup", 1),
                "LayerElementTexture": ("TextureId", 1)}
        for c in n.children:
            if not c.name.startswith("LayerElement"):
                continue
            arr_name, comp = main.get(c.name, (None, 1))
            e = {"type": c.name[len("LayerElement"):], "index": c.props[0] if c.props else None}
            for k in ("Name", "MappingInformationType", "ReferenceInformationType", "Version"):
                if c.val(k) is not None:
                    e[k] = c.val(k)
            if arr_name and c.child(arr_name) is not None:
                vals = numbers(c.child(arr_name))
                e["count"] = len(vals) // comp
                if c.name == "LayerElementMaterial":
                    e["material_indices_used"] = sorted({x for x in vals if isinstance(x, int)})[:256]
            for ik in (arr_name + "Index" if arr_name else None, "UVIndex", "ColorIndex", "NormalsIndex"):
                if ik and c.child(ik) is not None:
                    e["index_count"] = len(numbers(c.child(ik)))
                    break
            layers.append(e)
        if layers:
            g["layer_elements"] = layers
            g["uv_sets"] = [e.get("Name") for e in layers if e["type"] == "UV"]
        lay = [{"index": L.props[0] if L.props else None,
                "elements": [{"type": le.val("Type"), "typed_index": le.val("TypedIndex")} for le in L.all("LayerElement")]}
               for L in n.all("Layer")]
        if lay:
            g["layers"] = lay
        if g:
            rec["geometry"] = g

    def obj_Material(self, n, rec, p):
        rec["shading_model"] = n.val("ShadingModel")
        rec["multi_layer"] = n.val("MultiLayer")
        for k in ("DiffuseColor", "Diffuse", "AmbientColor", "SpecularColor", "EmissiveColor", "Opacity", "TransparencyFactor",
                  "Shininess", "ShininessExponent", "ReflectionFactor", "NormalMap", "BumpFactor"):
            if k in p:
                rec.setdefault("values", {})[k] = p[k]["value"]

    def obj_Texture(self, n, rec, p):
        for k in ("Type", "Version", "TextureName", "Media", "FileName", "RelativeFilename", "ModelUVTranslation",
                  "ModelUVScaling", "Texture_Alpha_Source", "Cropping"):
            v = n.val(k)
            if v is not None:
                rec[k] = list(v) if isinstance(v, array.array) else v

    def obj_Video(self, n, rec, p):
        for k in ("Type", "UseMipMap", "Filename", "FileName", "RelativeFilename"):
            v = n.val(k)
            if v is not None:
                rec[k] = v
        c = n.child("Content")
        raw = None
        if c is not None:
            for x in c.props:
                if isinstance(x, Blob) and len(x):
                    raw = x.data
            if raw is None and c.props and all(isinstance(x, str) for x in c.props):   # ASCII FBX: base64 text (maybe split)
                import base64
                import binascii
                try:
                    raw = base64.b64decode("".join(c.props), validate=False)
                except (binascii.Error, ValueError):
                    raw = None
        if raw:
            from .containers import convert_child
            fname = str(rec.get("RelativeFilename") or rec.get("FileName") or rec.get("Filename") or f"video_{rec['id']}.bin")
            fname = fname.replace("\\", "/").rsplit("/", 1)[-1] or "embedded.bin"
            self.rep.children.append(convert_child(raw, fname, self.opts))
            rec["embedded_content"] = {"bytes": len(raw), "child": len(self.rep.children) - 1, "converted_as": self.rep.children[-1].format_id}

    def obj_Deformer(self, n, rec, p):
        sub = rec.get("subclass")
        if sub == "Cluster" or n.child("TransformLink") is not None:
            idx, w = numbers(n.child("Indexes")), numbers(n.child("Weights"))
            rec["cluster"] = {"mode": n.val("Mode"), "indexes": len(idx), "weights": len(w),
                              "weight_range": [round(min(w), 6), round(max(w), 6)] if w else None,
                              "transform": [round(x, 6) for x in numbers(n.child("Transform"))][:16] or None,
                              "transform_link": [round(x, 6) for x in numbers(n.child("TransformLink"))][:16] or None}
        elif sub == "Skin":
            rec["skin"] = {"link_deform_accuracy": n.val("Link_DeformAcuracy"), "skinning_type": n.val("SkinningType")}
        elif sub == "BlendShapeChannel":
            fw = numbers(n.child("FullWeights"))
            rec["blend_shape_channel"] = {"deform_percent": n.val("DeformPercent"), "full_weights": [round(x, 6) for x in fw[:64]]}

    def obj_Pose(self, n, rec, p):
        rec["pose"] = {"type": n.val("Type"), "nb_pose_nodes": n.val("NbPoseNodes"),
                       "nodes": [{"node": pn.val("Node"), "matrix": [round(x, 6) for x in numbers(pn.child("Matrix"))][:16]}
                                 for pn in n.all("PoseNode")[:MAX_LIST]]}

    def obj_NodeAttribute(self, n, rec, p):
        for k in ("TypeFlags", "Size", "LookAt", "Position", "Up"):
            v = n.val(k)
            if v is not None:
                rec.setdefault("attribute", {})[k] = list(v) if isinstance(v, array.array) else v

    def obj_AnimationStack(self, n, rec, p):
        for k in ("LocalStart", "LocalStop", "ReferenceStart", "ReferenceStop"):
            v = pv(p, k)
            if isinstance(v, int):
                rec.setdefault("seconds", {})[k] = secs(v)

    def obj_AnimationCurve(self, n, rec, p):
        kt = numbers(n.child("KeyTime"))
        kv = numbers(n.child("KeyValueFloat")) or numbers(n.child("KeyValueDouble"))
        c = {"default": n.val("Default"), "key_version": n.val("KeyVer"), "keys": len(kt)}
        if kt:
            c["time_range_seconds"] = [secs(int(kt[0])), secs(int(kt[-1]))]
        fin = [x for x in kv if isinstance(x, (int, float)) and math.isfinite(x)]
        if fin:
            c["value_range"] = [f32(min(fin)), f32(max(fin))]
        take = min(len(kt), MAX_KEYS_PER_CURVE, max(0, self.key_budget))
        if take:
            self.key_budget -= take
            c["times_seconds"] = [secs(int(x)) for x in kt[:take]]
            c["values"] = [f32(x) for x in kv[:take]]
        if len(kt) > take:
            c["keys_omitted"] = len(kt) - take
            budget.note(self.rep, "FBX animation keys listed", MAX_KEY_VALUES, kept="node tree arrays")
        flags = numbers(n.child("KeyAttrFlags"))
        interp = set()
        for f in flags:
            if isinstance(f, int):
                interp.add("constant" if f & 0x2 else "linear" if f & 0x4 else "cubic" if f & 0x8 else f"flags 0x{f & 0xFFFFFFFF:x}")
        if interp:
            c["interpolation"] = sorted(interp)
        rec["curve"] = c

    # --- connections / hierarchy
    def connections(self):
        con = self.top.get("Connections")
        out = []
        if con is None:
            return out
        for c in con.children:
            if c.name not in ("C", "Connect") or len(c.props) < 3:
                continue
            e = {"type": c.props[0], "child": c.props[1], "parent": c.props[2]}
            if len(c.props) > 3:
                e["property"] = c.props[3]
            for k in ("child", "parent"):
                o = self.objs.get(e[k])
                if o is not None:
                    e[k + "_desc"] = f"{o['kind']}::{o['name']}"
                elif e[k] in (0, "Model::Scene"):
                    e[k + "_desc"] = "(root)"
            out.append(e)
        self.links = out
        return out

    def hierarchy(self):
        links = getattr(self, "links", [])
        self.by_parent = {}
        for lk in links:
            self.by_parent.setdefault(lk["parent"], []).append(lk)
        root = 0 if any(lk["parent"] == 0 for lk in links) else "Model::Scene"
        seen = set()

        def walk(oid, depth):
            o = self.objs.get(oid)
            out = {"id": oid, "name": o["name"] if o else None, "type": o.get("subclass") if o else None}
            if o and "translation" in o:
                out["T"] = o["translation"]
            if o and "rotation" in o:
                out["R"] = o["rotation"]
            if o and "scaling" in o:
                out["S"] = o["scaling"]
            if oid in seen or depth > budget.MAX_TREE_DEPTH:
                out["problem"] = "cycle or depth limit"
                return out
            seen.add(oid)
            att, kids = [], []
            for lk in self.by_parent.get(oid, []):
                c = self.objs.get(lk["child"])
                if c is None:
                    continue
                if c["kind"] == "Model" and lk["type"] == "OO":
                    kids.append(lk["child"])
                elif c["kind"] in ("Geometry", "Material", "NodeAttribute", "Deformer"):
                    att.append(f"{c['kind']}:{c.get('subclass') or ''}:{c['name']}")
            if att:
                out["attached"] = att
            if kids:
                out["children"] = [walk(k, depth + 1) for k in kids[:MAX_LIST * 20]]
            return out

        roots = []
        for lk in self.by_parent.get(root, []):
            c = self.objs.get(lk["child"])
            if c is not None and c["kind"] == "Model":
                roots.append(walk(lk["child"], 0))
        orphan = [k for k in self.order if self.objs[k]["kind"] == "Model" and k not in seen]
        return {"root": root, "roots": roots, "models_not_in_hierarchy": orphan[:MAX_LIST]}

    def animation(self):
        stacks = []
        bp = getattr(self, "by_parent", {})
        parents = {}
        for lk in getattr(self, "links", []):
            parents.setdefault(lk["child"], []).append(lk)
        for k in self.order:
            o = self.objs[k]
            if o["kind"] != "AnimationStack":
                continue
            st = {"id": k, "name": o["name"], "seconds": o.get("seconds"), "layers": []}
            for lk in bp.get(k, []):
                L = self.objs.get(lk["child"])
                if L is None or L["kind"] != "AnimationLayer":
                    continue
                lay = {"id": lk["child"], "name": L["name"], "curve_nodes": []}
                for lk2 in bp.get(lk["child"], []):
                    cn = self.objs.get(lk2["child"])
                    if cn is None or cn["kind"] != "AnimationCurveNode":
                        continue
                    tgt = [(self.objs.get(p["parent"]), p.get("property")) for p in parents.get(lk2["child"], []) if p["type"] == "OP"]
                    e = {"id": lk2["child"], "name": cn["name"],
                         "targets": [{"object": f"{t['kind']}::{t['name']}", "property": prop} for t, prop in tgt if t],
                         "default_values": {kk: vv["value"] for kk, vv in (cn.get("properties") or {}).items()},
                         "curves": []}
                    for lk3 in bp.get(lk2["child"], []):
                        cu = self.objs.get(lk3["child"])
                        if cu is None or cu["kind"] != "AnimationCurve":
                            continue
                        c = cu.get("curve", {})
                        e["curves"].append({"channel": lk3.get("property"), "curve": lk3["child"], "keys": c.get("keys"),
                                            "time_range_seconds": c.get("time_range_seconds"), "value_range": c.get("value_range")})
                    lay["curve_nodes"].append(e)
                st["layers"].append(lay)
            stacks.append(st)
        return stacks

    def skins(self):
        bp = getattr(self, "by_parent", {})
        out = []
        for k in self.order:
            o = self.objs[k]
            if o["kind"] != "Deformer" or o.get("subclass") != "Skin":
                continue
            geo = [self.objs[lk["parent"]]["name"] for lk in getattr(self, "links", []) if lk["child"] == k and lk["parent"] in self.objs]
            clusters = []
            for lk in bp.get(k, []):
                cl = self.objs.get(lk["child"])
                if cl is None:
                    continue
                bones = [self.objs[l2["child"]]["name"] for l2 in bp.get(lk["child"], []) if l2["child"] in self.objs and self.objs[l2["child"]]["kind"] == "Model"]
                clusters.append({"cluster": cl["name"], "bone": bones[0] if bones else None,
                                 "vertices": (cl.get("cluster") or {}).get("indexes")})
            out.append({"skin": o["name"], "geometry": geo, "clusters": clusters})
        return out

    def material_links(self):
        out = []
        for lk in getattr(self, "links", []):
            c, p = self.objs.get(lk["child"]), self.objs.get(lk["parent"])
            if c and p and (c["kind"], p["kind"]) in (("Texture", "Material"), ("Video", "Texture"), ("Material", "Model"), ("Texture", "LayeredTexture")):
                out.append({"from": f"{c['kind']}::{c['name']}", "to": f"{p['kind']}::{p['name']}", "property": lk.get("property")})
        return out

    def takes(self):
        t = self.top.get("Takes")
        if t is None:
            return {}
        out = {"current": t.val("Current"), "takes": []}
        for tk in t.all("Take"):
            e = {"name": tk.props[0] if tk.props else None, "file": tk.val("FileName")}
            for k in ("LocalTime", "ReferenceTime"):
                c = tk.child(k)
                if c is not None and len(c.props) >= 2:
                    e[k + "_seconds"] = [secs(c.props[0]), secs(c.props[1])]
            out["takes"].append(e)
        return out


# ------------------------------------------------------------------------------------------------ converter

class FbxConverter:
    id = "fbx"
    name = "Autodesk FBX 3D scene"
    extensions = (".fbx",)
    description = ("Binary (6.x/7.x, 7.5+ 64-bit records, zlib arrays) and ASCII FBX: full typed node tree, header/creator, "
                   "global settings (axes, units, frame rate), objects (models + transforms, geometry counts/bounds/layers, "
                   "materials, textures, embedded media as children, skins/clusters, poses, animation curves with key times "
                   "in seconds), connections resolved into the scene hierarchy.")

    def sniff(self, head, path):
        if head[:18] == MAGIC[:18]:
            return 1.0
        t = head[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
        if t.startswith(b"; FBX ") or (b"FBXHeaderExtension:" in head[:65536] and b"\0" not in head[:4096]):
            return 0.95
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        cov = Coverage(len(data))
        if data[:18] == MAGIC[:18]:
            if data[18:23] != MAGIC[18:] + b"\x1a\x00":
                rep.warn(f"binary FBX magic tail is {data[18:23].hex()} (expected {(MAGIC[18:] + b'\x1a\x00').hex()}); file may be damaged "
                         "(e.g. NUL bytes replaced by text conversion)")
            if len(data) < 27:
                rep.errors.append({"converter": self.id, "error": "binary FBX header truncated", "offset": 0})
                rep.unparsed.append(Blob(data, 0, "truncated FBX header"))
                return rep
            bp = BinaryParser(data, rep)
            cont = {"kind": "binary", "version": bp.version, "record_width": "64-bit" if bp.wide else "32-bit",
                    "magic_tail": data[21:23].hex()}
            cov.mark(0, 27, "header")
            roots, end, end_seen = bp.parse()
            cov.mark(27, end - 27, "node records")
            cont["nodes"] = bp.nodes
            if not end_seen:
                rep.warn("no top-level end-of-records marker (file truncated or damaged)")
            if end < len(data):
                foot = data[end:]
                cont["footer"] = self.footer(foot, end, bp.version)
                cov.mark(end, len(foot), "footer")
            rep.data["container"] = cont
            version = bp.version
        else:
            text = data.decode("utf-8", "replace")
            ap = AsciiParser(text, rep)
            roots = ap.parse()
            m = re.search(r"FBX\s+(\d+)\.(\d+)\.(\d+)", text[:400])
            version = None
            cont = {"kind": "ascii", "header_comment": text[:200].split("\n", 1)[0] if text.startswith(";") else None,
                    "nodes": ap.nodes, "tokens": len(ap.toks)}
            rep.data["container"] = cont
            for n in roots:
                if n.name == "FBXHeaderExtension":
                    version = n.val("FBXVersion")
            if version is None and m:
                version = int(m.group(1)) * 1000 + int(m.group(2)) * 100 + int(m.group(3))
            cont["version"] = version
            rep.data["text"] = Blob(data, 0, "FBX ASCII text (full)")
            cov.mark(0, len(data), "text")
        sem = Semantics(roots, rep, opts, version)
        try:
            sem.run()
        except (RecursionError, MemoryError) as e:
            rep.errors.append({"converter": self.id, "error": f"semantic layer: {type(e).__name__}: {e}"})
        jz = Jsonizer(rep)
        rep.data["nodes"] = [jz.node(n) for n in roots]
        rep.stats["arrays_inlined_values"] = jz.inlined
        rep.stats["arrays_summarised"] = jz.summarised
        for a, b in cov.gaps():
            rep.unparsed.append(Blob(data[a:b], a, "bytes outside the node records"))
        self.summary(rep, version)
        self.markdown(rep, opts)
        return rep

    def footer(self, foot, off, version):
        """Bytes after the top-level end marker: footer id, padding, version repeat, zero block, closing magic.
        Kept raw; the version repeat and the closing magic (as written by the FBX SDK / Blender exporter) are reported."""
        out = {"offset": off, "length": len(foot), "raw": Blob(foot, off, "FBX footer")}
        if len(foot) >= 16:
            out["footer_id"] = foot[:16].hex()
        i = foot.find(struct.pack("<I", version) + bytes(120), 16) if version else -1
        if i >= 0:
            out["version_repeat_at"] = off + i
        out["closing_magic"] = foot[-16:].hex() if len(foot) >= 16 else None
        out["standard_closing_magic"] = foot[-16:] == FOOT_MAGIC
        return out

    def summary(self, rep, version):
        D = rep.data
        objs = D.get("objects", [])
        kinds = {}
        for o in objs:
            kinds[o["kind"]] = kinds.get(o["kind"], 0) + 1
        geo = [o["geometry"] for o in objs if o.get("geometry")]
        h, gs = D.get("header", {}), D.get("global_settings", {})
        rep.summary.update({
            "encoding": D["container"]["kind"], "version": version, "creator": h.get("Creator") or h.get("top_Creator"),
            "application": " ".join(str(h[k]) for k in ("ApplicationName", "ApplicationVersion") if h.get(k)) or None,
            "created": h.get("created"), "up_axis": gs.get("up_axis"), "unit": gs.get("unit"), "frame_rate": gs.get("frame_rate"),
            "time_span_seconds": gs.get("time_span_seconds"), "objects": kinds,
            "models": kinds.get("Model", 0), "meshes": sum(1 for g in geo if "vertices" in g),
            "vertices": sum(g.get("vertices", 0) for g in geo if g.get("polygons") is not None),
            "polygons": sum(g.get("polygons", 0) or 0 for g in geo),
            "materials": kinds.get("Material", 0), "textures": kinds.get("Texture", 0),
            "embedded_media": sum(1 for o in objs if o.get("embedded_content")),
            "animation_stacks": len(D.get("animation", [])), "animation_curves": kinds.get("AnimationCurve", 0),
            "connections": len(D.get("connections", []))})

    def markdown(self, rep, opts):
        D = rep.data
        lines = []

        def walk(t, d):
            bits = [f"({t['type']})" if t.get("type") else "", f"T={t['T']}" if "T" in t else "", f"R={t['R']}" if "R" in t else "",
                    f"S={t['S']}" if "S" in t else "", ("[" + ", ".join(t["attached"]) + "]") if t.get("attached") else ""]
            lines.append("  " * d + f"- **{esc(t.get('name') or t['id'])}** " + esc(" ".join(b for b in bits if b)) +
                         (f" ⚠ {t['problem']}" if t.get("problem") else ""))
            for c in t.get("children", []):
                if len(lines) < 5000:
                    walk(c, d + 1)

        for r in D.get("scene", {}).get("roots", []):
            walk(r, 0)
        if lines:
            rep.markdown_sections.append(("Scene hierarchy", "\n".join(lines)))
        objs = D.get("objects", [])
        g = [{"object": f"{o['kind']}::{o['name']}", "type": o.get("subclass"), "vertices": o["geometry"].get("vertices"),
              "polygons": o["geometry"].get("polygons"), "faces": o["geometry"].get("face_sizes"),
              "layers": ", ".join(f"{e['type']}({e.get('Name') or e.get('count')})" for e in o["geometry"].get("layer_elements", [])),
              "bounds": (f"{o['geometry']['bounds']['min']} .. {o['geometry']['bounds']['max']}" if o["geometry"].get("bounds") else "")}
             for o in objs if o.get("geometry")]
        if g:
            rep.markdown_sections.append(("Geometry", table(g[:MAX_LIST], opts)))
        m = [{"material": o["name"], "shading": o.get("shading_model"), **{k: v for k, v in (o.get("values") or {}).items()}}
             for o in objs if o["kind"] == "Material"]
        if m:
            rep.markdown_sections.append(("Materials", table(m[:MAX_LIST], opts)))
        t = [{"object": f"{o['kind']}::{o['name']}", "file": o.get("RelativeFilename") or o.get("FileName") or o.get("Filename"),
              "embedded": (o.get("embedded_content") or {}).get("bytes")} for o in objs if o["kind"] in ("Texture", "Video")]
        if t:
            rep.markdown_sections.append(("Textures and media", table(t[:MAX_LIST], opts)))
        a = []
        for st in D.get("animation", []):
            for L in st["layers"]:
                for cn in L["curve_nodes"]:
                    for c in cn["curves"] or [{}]:
                        a.append({"stack": st["name"], "layer": L["name"],
                                  "target": ", ".join(f"{x['object']}.{x['property']}" for x in cn["targets"]),
                                  "channel": c.get("channel"), "keys": c.get("keys"), "seconds": c.get("time_range_seconds"),
                                  "values": c.get("value_range")})
        if a:
            rep.markdown_sections.append(("Animation", table(a[:MAX_LIST], opts)))
        s = [{"skin": sk["skin"], "geometry": ", ".join(sk["geometry"]), "cluster": c["cluster"], "bone": c["bone"], "vertices": c["vertices"]}
             for sk in D.get("skins", []) for c in sk["clusters"] or [{"cluster": None, "bone": None, "vertices": None}]]
        if s:
            rep.markdown_sections.append(("Skinning", table(s[:MAX_LIST], opts)))


register(FbxConverter)
