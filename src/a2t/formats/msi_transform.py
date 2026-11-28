"""Windows Installer transforms (.mst files, transforms embedded in an .msi as sub-storages, patch transforms inside
an .msp) — decoded from the transform storage layout: the transform has its own string pool, and every table stream
holds change records (row-based, not column-major like a database table):

* a 16-bit mask word starts each record; bit 0 set -> the record carries the first ``mask >> 8`` columns in full
  (insert, or replace the row with the same key); bit 0 clear and mask != 0 -> the key columns plus every column whose
  bit ``1 << index`` is set (update); mask == 0 -> only the key columns (delete);
* strings are references into the transform's string pool, integers use the database encoding (+0x8000 /
  ^0x80000000, 0 = NULL), binary (stream) columns are a 2-byte placeholder and the new data is the transform stream
  ``Table.key``;
* ``_Tables`` records add (insert) or drop (delete) tables, ``_Columns`` records add columns (a NULL Number means
  "next column of that table"); they are applied before the other tables.

Column layouts come from the base database when there is one (embedded transforms), from ``_Columns`` records of
the transform itself (new tables), or else from the standard table schemas in ``msi_schema_data`` (every variant is
tried; one that parses the stream exactly, with valid string references, wins). Tables whose layout stays unknown are
kept raw. The summary information of a transform (product codes / versions of the base and target, platform and
languages, validation + error-suppression flags) is decoded too."""
from __future__ import annotations

import struct

T_VALID, T_LOCALIZABLE, T_STRING, T_NULLABLE, T_KEY = 0x0100, 0x0200, 0x0800, 0x1000, 0x2000
TRANSFORM_CLSID = "000C1082-0000-0000-C000-000000000046"

VALIDATE = {0x1: "language", 0x2: "product code", 0x4: "platform", 0x8: "major version", 0x10: "minor version",
            0x20: "update version", 0x40: "new version < base", 0x80: "new version <= base",
            0x100: "new version = base", 0x200: "new version >= base", 0x400: "new version > base", 0x800: "upgrade code"}
ERRORS = {0x1: "add existing row", 0x2: "delete missing row", 0x4: "add existing table", 0x8: "delete missing table",
          0x10: "update missing row", 0x20: "change codepage", 0x100: "view transform"}


class TransformError(ValueError):
    pass


def _is_binary(t):
    return (t & ~T_NULLABLE) == (T_STRING | T_VALID)


def _size(t, refsz):
    if _is_binary(t):
        return 2
    if t & T_STRING:
        return refsz
    return 4 if (t & 0xFF) == 4 else 2


def _value(raw, t, strings):
    if _is_binary(t):
        return raw  # placeholder; the data is the stream Table.key
    if t & T_STRING:
        if not raw:
            return None
        if raw >= len(strings):
            raise TransformError(f"bad string id {raw}")
        return strings[raw]
    if not raw:
        return None
    if (t & 0xFF) == 4:
        v = raw ^ 0x80000000
        return v - (1 << 32) if v >= 1 << 31 else v
    return raw - 0x8000


def parse_records(raw: bytes, cols, strings, refsz):
    """-> list of (mask, {column: value}) for one table stream; raises TransformError when the layout does not fit."""
    out, n, ncol = [], 0, len(cols)
    while n < len(raw):
        if n + 2 > len(raw):
            raise TransformError(f"record header cut at {n}")
        mask = raw[n] | raw[n + 1] << 8
        p = n + 2
        if mask & 1:
            take = mask >> 8
            if not 0 < take <= ncol:
                raise TransformError(f"record at {n} carries {take} columns, table has {ncol}")
            idx = range(take)
        else:
            if mask >> ncol:
                raise TransformError(f"record at {n}: mask {mask:#x} names columns beyond {ncol}")
            idx = [i for i, (_, t) in enumerate(cols) if t & T_KEY or mask >> i & 1]
        vals = {}
        for i in idx:
            name, t = cols[i]
            sz = _size(t, refsz)
            if p + sz > len(raw):
                raise TransformError(f"record at {n} runs past the end of the stream")
            vals[name] = _value(int.from_bytes(raw[p:p + sz], "little"), t, strings)
            p += sz
        out.append((mask, vals))
        n = p
    return out


def _keycols(cols):
    return [n for n, t in cols if t & T_KEY] or [cols[0][0]]


def summary_info(props: dict) -> dict:
    """Transform-specific readings of the summary information (props: {pid: value})."""
    out = {}
    tpl, last, rev, chars = props.get(7), props.get(8), props.get(9), props.get(16)
    if isinstance(tpl, str):
        p, _, langs = tpl.partition(";")
        out["base_platform"], out["base_languages"] = p or None, langs or None
    if isinstance(last, str):
        p, _, langs = last.partition(";")
        out["target_platform"], out["target_languages"] = p or None, langs or None
    if isinstance(rev, str) and ";" in rev:
        parts = rev.split(";")
        for label, part in zip(("base", "target"), parts[:2]):
            if part.startswith("{") and "}" in part:
                code, ver = part[:part.index("}") + 1], part[part.index("}") + 1:]
                out[f"{label}_product_code"], out[f"{label}_version"] = code, ver or None
        if len(parts) > 2 and parts[2]:
            out["upgrade_code"] = parts[2]
    if isinstance(chars, int):
        lo, hi = chars & 0xFFFF, chars >> 16 & 0xFFFF
        out["error_conditions_suppressed"] = [n for b, n in ERRORS.items() if lo & b]
        out["validation"] = [n for b, n in VALIDATE.items() if hi & b]
        out["character_count_word"] = chars
    return out


def decode(streams: dict, read, string_pool, base_schema: dict | None = None, base_rows: dict | None = None,
           standard: dict | None = None):
    """streams: {decoded name ("!" prefix = table stream): entry}; read(entry) -> bytes; string_pool: the msi
    string_pool() function. base_schema {table: [(column, type)]} and base_rows {table: [row dict]} describe the
    database the transform applies to (optional). Returns a dict with the decoded changes (and, with base_rows,
    each change classified against the base row + the before values)."""
    if "!_StringPool" not in streams or "!_StringData" not in streams:
        raise TransformError("transform has no string pool")
    strings, cp, refsz, warns = string_pool(read(streams["!_StringPool"]), read(streams["!_StringData"]))
    schema = {k: list(v) for k, v in (base_schema or {}).items()}
    source = {k: "base database" for k in schema}
    rows = {k: [dict(r) for r in v] for k, v in (base_rows or {}).items()} if base_rows is not None else None
    standard = standard or {}
    res = {"codepage": cp, "string_ref_size": refsz, "strings": len(strings) - 1, "tables_added": [],
           "tables_dropped": [], "columns_added": [], "tables": {}, "undecoded_tables": [], "warnings": warns}
    names = [k[1:] for k in streams if k.startswith("!") and k not in ("!_StringPool", "!_StringData")]
    order = [t for t in ("_Tables", "_Columns") if t in names] + [t for t in names if t not in ("_Tables", "_Columns")]
    tcols = [("Name", T_VALID | T_STRING | T_KEY | 64)]
    ccols = [("Table", T_VALID | T_STRING | T_KEY | 64), ("Number", T_VALID | T_KEY | 2),
             ("Name", T_VALID | T_STRING | 64), ("Type", T_VALID | 2)]
    for tn in order:
        raw = read(streams["!" + tn])
        if tn == "_Tables":
            for mask, v in parse_records(raw, tcols, strings, refsz):
                (res["tables_added"] if mask else res["tables_dropped"]).append(v.get("Name"))
                if not mask:
                    schema.pop(v.get("Name"), None)
                    if rows is not None:
                        rows.pop(v.get("Name"), None)
                elif v.get("Name") not in schema:
                    schema[v.get("Name")], source[v.get("Name")] = [], "transform (_Columns)"
                    if rows is not None:
                        rows[v.get("Name")] = []
            continue
        if tn == "_Columns":
            colno = {}
            for mask, v in parse_records(raw, ccols, strings, refsz):
                t, num = v.get("Table"), v.get("Number")
                if not mask:
                    res["warnings"].append(f"_Columns: column {t}.{num} deleted (not supported by Windows Installer)")
                    continue
                if num is None:  # NULL Number = the next column of that table
                    colno[t] = colno.get(t, len(schema.get(t, []))) + 1
                    num = colno[t]
                typ = (v.get("Type") or 0) & 0xFFFF
                res["columns_added"].append({"table": t, "number": num, "name": v.get("Name"), "type": typ})
                cols = schema.setdefault(t, [])
                source.setdefault(t, "transform (_Columns)")
                if not any(c[0] == v.get("Name") for c in cols):
                    cols.append((v.get("Name"), typ))
            continue
        cands = []
        if schema.get(tn):
            cands.append((schema[tn], source.get(tn, "base database")))
        cands += [(list(c), "standard schema") for c in standard.get(tn, []) if list(c) != schema.get(tn)]
        recs, err, used, fits = None, None, None, []
        for cols, src in cands:
            try:
                fits.append((parse_records(raw, cols, strings, refsz), (cols, src)))
            except TransformError as ex:
                err = err or f"{ex} ({src})"
            if fits and src != "standard schema":
                break  # the base database / the transform's own _Columns define the table: no guessing
        if fits:
            # several standard variants may fit (CustomAction with / without ExtendedType): full-row records carry
            # every column of the table, so prefer the variant whose width matches them
            width = max((m >> 8 for f in fits for m, _ in f[0] if m & 1), default=0)
            recs, used = next((f for f in fits if len(f[1][0]) == width), fits[0])
        if recs is None:
            res["undecoded_tables"].append({"table": tn, "size": len(raw), "reason": err or "column layout unknown"})
            continue
        cols, src = used
        schema.setdefault(tn, cols)
        keys = _keycols(cols)
        changes = []
        base = rows.get(tn) if rows is not None else None
        index = {tuple(r.get(k) for k in keys): r for r in base} if base is not None else None
        for mask, v in recs:
            key = {k: v.get(k) for k in keys}
            ch = {"op": "delete" if not mask else ("insert" if mask & 1 else "update"), "key": key}
            if mask:
                ch["values"] = {k: x for k, x in v.items() if k not in keys or mask & 1}
            for (cn, ct) in cols:
                if _is_binary(ct) and cn in v and v[cn]:
                    sname = f"{tn}." + ".".join(str(v.get(k)) for k in keys)
                    ch.setdefault("streams", {})[cn] = {"stream": sname, "present": sname in streams}
                    ch.get("values", {}).pop(cn, None)
            if index is not None:
                k = tuple(key.values())
                old = index.get(k)
                if not mask:
                    if old is None:
                        ch["result"] = "row not found (Windows Installer: error unless suppressed)"
                    else:
                        ch["before"] = old
                        base.remove(old)
                        del index[k]
                elif old is None:
                    if not mask & 1:
                        ch["result"] = "row not found -> inserted with the given columns"
                    new = {c: v.get(c) for c, _ in cols}
                    base.append(new)
                    index[k] = new
                else:
                    if mask & 1:
                        ch["op"] = "replace"
                    ch["before"] = {c: old.get(c) for c in ch.get("values", {})}
                    for c, x in ch.get("values", {}).items():
                        old[c] = x
            changes.append(ch)
        res["tables"][tn] = {"columns_from": src, "columns": [c for c, _ in cols], "keys": keys, "changes": changes}
    if rows is not None:
        res["result_rows"] = {tn: rows.get(tn, []) for tn in res["tables"]}
    return res


def change_rows(dec: dict) -> list[dict]:
    """Flat list (table, op, key, changed values) for Markdown tables."""
    out = []
    for tn, t in dec["tables"].items():
        for ch in t["changes"]:
            vals = ch.get("values", {})
            if ch.get("before") and ch["op"] in ("update", "replace"):
                vals = {k: f"{ch['before'].get(k)!r} -> {x!r}" for k, x in vals.items() if ch["before"].get(k) != x}
            row = {"table": tn, "op": ch["op"], "key": ", ".join(f"{k}={x}" for k, x in ch["key"].items()),
                   "values": "; ".join(f"{k}={x}" for k, x in vals.items()) + (" [stream]" if ch.get("streams") else "")}
            if ch.get("result"):
                row["note"] = ch["result"]
            out.append(row)
    return out
