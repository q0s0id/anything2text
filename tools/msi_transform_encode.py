"""Minimal Windows Installer transform writer for test samples (dev tool; written from the transform layout described
in src/a2t/formats/msi_transform.py, cross-checked by applying the output with Wine's msi.dll —
tools/crosscheck_msi_transform.py).

  build_transform(schema, records, tables_added=(), tables_dropped=(), columns_added=(), streams=None,
                  summary=None, refsz=2, codepage=0, as_tree=False) -> bytes (or the storage dict for embedding)

schema: {table: [(column, type word)]} of the base database; records: [(table, kind, {column: value})] with kind
"insert" (full row, mask (ncols << 8) | 1), "delete" (keys only, mask 0) or "update" (keys + the given columns,
mask = their bits); columns_added: [(table, number or None, name, type)]; streams: {"Table.key": bytes}."""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from cfbwrite import build_cfb  # noqa: E402
from a2t.formats.msi import encode_name  # noqa: E402

T_VALID, T_STRING, T_NULLABLE, T_KEY = 0x0100, 0x0800, 0x1000, 0x2000
FMTID_SUMMARY = bytes.fromhex("E0859FF2F94F6810AB9108002B27B3D9")


def _clsid(s):
    a, b, c, d, e = s.split("-")
    return struct.pack("<IHH", int(a, 16), int(b, 16), int(c, 16)) + bytes.fromhex(d + e)


TRANSFORM_CLSID = _clsid("000C1082-0000-0000-C000-000000000046")


def summary_stream(props: dict) -> bytes:
    """Property set with the SummaryInformation FMTID; values: str -> VT_LPSTR, int -> VT_I4 (pid 1: VT_I2)."""
    body, offs = b"", []
    n = len(props)
    base = 8 + 8 * n
    for pid, v in sorted(props.items()):
        offs.append((pid, base + len(body)))
        if isinstance(v, str):
            s = v.encode("cp1252") + b"\0"
            s += b"\0" * (-len(s) % 4)
            body += struct.pack("<II", 30, len(v) + 1) + s
        elif pid == 1:
            body += struct.pack("<IhH", 2, v, 0)
        else:
            body += struct.pack("<Ii", 3, v)
    sec = struct.pack("<II", base + len(body), n) + b"".join(struct.pack("<II", p, o) for p, o in offs) + body
    return struct.pack("<HHI16sI", 0xFFFE, 0, 0x00020006, b"\0" * 16, 1) + FMTID_SUMMARY + struct.pack("<I", 48) + sec


class _Pool:
    def __init__(self):
        self.ids, self.items = {}, []

    def ref(self, s):
        if s is None:
            return 0
        if s not in self.ids:
            self.items.append([s, 0])
            self.ids[s] = len(self.items)
        self.items[self.ids[s] - 1][1] += 1
        return self.ids[s]

    def streams(self, refsz, codepage):
        enc = "utf-8" if codepage == 65001 else f"cp{codepage or 1252}"
        pool = struct.pack("<HH", codepage & 0xFFFF, (codepage >> 16) | (0x8000 if refsz == 3 else 0))
        data = b""
        for s, rc in self.items:
            b = s.encode(enc)
            pool += struct.pack("<HH", 0, len(b) >> 16) + struct.pack("<HH", len(b) & 0xFFFF, rc) if len(b) >= 1 << 16 \
                else struct.pack("<HH", len(b), rc)
            data += b
        return pool, data


def _cell(v, t, pool, refsz):
    if (t & ~T_NULLABLE) == (T_STRING | T_VALID):  # binary column: placeholder (non-zero = stream present)
        return struct.pack("<H", 1 if v else 0)
    if t & T_STRING:
        return pool.ref(v).to_bytes(refsz, "little")
    if (t & 0xFF) == 4:
        return struct.pack("<I", 0 if v is None else (v ^ 0x80000000) & 0xFFFFFFFF)
    return struct.pack("<H", 0 if v is None else (v + 0x8000) & 0xFFFF)


def build_transform(schema, records, tables_added=(), tables_dropped=(), columns_added=(), streams=None, summary=None,
                    refsz=2, codepage=0, as_tree=False):
    schema = {k: list(v) for k, v in schema.items()}
    pool = _Pool()
    out = {}
    if tables_added or tables_dropped:
        raw = b""
        for t in tables_added:
            raw += struct.pack("<H", 0x0101) + _cell(t, T_STRING | T_KEY | 64, pool, refsz)
            schema.setdefault(t, [])
        for t in tables_dropped:
            raw += struct.pack("<H", 0) + _cell(t, T_STRING | T_KEY | 64, pool, refsz)
        out["_Tables"] = raw
    if columns_added:
        raw = b""
        for t, num, name, typ in columns_added:
            raw += struct.pack("<H", 0x0401) + _cell(t, T_STRING | 64, pool, refsz) + _cell(num, 2, pool, refsz)
            raw += _cell(name, T_STRING | 64, pool, refsz) + _cell(typ - 0x8000 if typ >= 0x8000 else typ, 2, pool, refsz)
            schema.setdefault(t, []).append((name, typ))
        out["_Columns"] = raw
    for table, kind, vals in records:
        cols = schema[table]
        if kind == "insert":
            mask = len(cols) << 8 | 1
            present = range(len(cols))
        else:
            mask = 0
            if kind == "update":
                for i, (c, _t) in enumerate(cols):
                    if c in vals and not _t & T_KEY:
                        mask |= 1 << i
                assert mask and not mask & 1, "update must change a non-key column other than column 0"
            present = [i for i, (c, t) in enumerate(cols) if t & T_KEY or mask >> i & 1]
        rec = struct.pack("<H", mask) + b"".join(_cell(vals.get(cols[i][0]), cols[i][1], pool, refsz) for i in present)
        out[table] = out.get(table, b"") + rec
    sp, sd = pool.streams(refsz, codepage)
    tree = {encode_name("_StringPool", True): sp, encode_name("_StringData", True): sd}
    for t, raw in out.items():
        tree[encode_name(t, True)] = raw
    for name, b in (streams or {}).items():
        tree[encode_name(name, False)] = b
    if summary:
        tree["\x05SummaryInformation"] = summary_stream(summary)
    if as_tree:
        tree["__clsid__"] = TRANSFORM_CLSID
        return tree
    return build_cfb(tree, root_clsid=TRANSFORM_CLSID)
