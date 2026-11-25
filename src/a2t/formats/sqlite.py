"""SQLite 3 database files.

1. The 100-byte database header is decoded field by field (page size incl. the 1 == 65536
   encoding, file format versions, reserved space, payload fractions, change counter, size in
   pages, freelist, schema cookie/format, cache size, auto/incremental vacuum, text encoding,
   user_version, application_id, version-valid-for, SQLITE_VERSION_NUMBER).
2. Every page is classified by our own walk: freelist trunk/leaf pages (following the trunk
   chain), b-tree pages (type 2/5/10/13 with cell counts, free blocks, fragmented bytes,
   right-most pointer), pointer-map pages, the lock-byte page and the rest
   (overflow / unknown). This gives byte coverage without SQLite.
3. Content via the stdlib ``sqlite3`` module on a temporary copy opened with
   ``mode=ro&immutable=1``: sqlite_schema, every table's columns and rows, indexes, views,
   triggers. Rows per table are capped by ``Options.max_table_rows`` (default 100000; ``None`` =
   no cap); the cap is reported. BLOB values up to ``BLOB_CHILD_MIN`` bytes are Blobs (base64 in
   JSON); larger blobs are handed to the registry as child reports (row/column noted).
If SQLite cannot open/read the file (corrupt, truncated, encrypted), the report falls back to
header + page walk with warnings. A ``-wal`` / ``-journal`` file next to the database is noted:
immutable mode ignores it, so uncommitted WAL frames are NOT part of the dump.
"""
from __future__ import annotations

import os
import struct
import tempfile

from ..core import Blob, Coverage, Report
from ..markdown import esc, table
from ..registry import register

MAGIC = b"SQLite format 3\0"
BLOB_CHILD_MIN = 4096
DEFAULT_MAX_ROWS = 100000
PAGE_TYPES = {2: "interior index b-tree", 5: "interior table b-tree", 10: "leaf index b-tree", 13: "leaf table b-tree"}
ENCODINGS = {1: "UTF-8", 2: "UTF-16le", 3: "UTF-16be"}


def parse_header(h: bytes) -> dict:
    (ps, wv, rv, reserved, maxf, minf, leaff, counter, npages, ftrunk, fcount, cookie, sformat, cache,
     largest_root, enc, user_version, incr, app_id) = struct.unpack(">HBBBBBB12I", h[16:72])
    vvf, svn = struct.unpack(">II", h[92:100])
    page_size = 65536 if ps == 1 else ps
    out = {
        "magic": h[:16].decode("latin-1").rstrip("\0"),
        "page_size": page_size, "page_size_raw": ps,
        "page_size_valid": page_size >= 512 and page_size & (page_size - 1) == 0,
        "write_version": wv, "read_version": rv,
        "journal_mode_hint": {1: "legacy (rollback journal)", 2: "WAL"}.get(wv, "unknown"),
        "reserved_bytes_per_page": reserved,
        "max_embedded_payload_fraction": maxf, "min_embedded_payload_fraction": minf, "leaf_payload_fraction": leaff,
        "payload_fractions_valid": (maxf, minf, leaff) == (64, 32, 32),
        "file_change_counter": counter, "database_size_pages": npages,
        "freelist_trunk_page": ftrunk, "freelist_page_count": fcount,
        "schema_cookie": cookie, "schema_format": sformat, "default_cache_size": struct.unpack(">i", h[48:52])[0],
        "largest_root_btree_page": largest_root, "autovacuum": largest_root != 0,
        "text_encoding": ENCODINGS.get(enc, f"invalid ({enc})"), "text_encoding_raw": enc,
        "user_version": struct.unpack(">i", h[60:64])[0], "incremental_vacuum": bool(incr),
        "application_id": app_id, "application_id_hex": f"0x{app_id:08x}",
        "reserved_for_expansion": h[72:92].hex(), "reserved_zero": h[72:92] == b"\0" * 20,
        "version_valid_for": vvf, "sqlite_version_number": svn,
        "sqlite_version": f"{svn // 1000000}.{svn // 1000 % 1000}.{svn % 1000}",
        "size_in_header_valid": npages != 0 and counter == vvf,
    }
    return out


def walk_pages(data: bytes, hdr: dict, rep: Report, cov: Coverage) -> dict:
    ps = hdr["page_size"]
    if not hdr["page_size_valid"]:
        rep.warn(f"invalid page size {hdr['page_size_raw']} at offset 16; page walk skipped")
        return {}
    usable = ps - hdr["reserved_bytes_per_page"]
    n_file = len(data) // ps
    n = hdr["database_size_pages"] if hdr["size_in_header_valid"] else n_file
    if len(data) % ps:
        rep.warn(f"file size {len(data)} is not a multiple of the page size {ps} (truncated? {len(data) % ps} trailing bytes)")
    if n > n_file:
        rep.warn(f"header says {n} pages but the file holds only {n_file} complete pages (truncated)")
        n = n_file
    kind: dict[int, str] = {}
    # freelist
    trunk, seen, free_leaves = hdr["freelist_trunk_page"], set(), []
    while trunk and trunk <= n and trunk not in seen:
        seen.add(trunk)
        kind[trunk] = "freelist trunk"
        off = (trunk - 1) * ps
        nxt, cnt = struct.unpack_from(">II", data, off)
        if cnt > usable // 4 - 2:
            rep.warn(f"freelist trunk page {trunk} (offset {off}) claims {cnt} leaves; capped")
            cnt = usable // 4 - 2
        for i in range(cnt):
            lp = struct.unpack_from(">I", data, off + 8 + 4 * i)[0]
            if 1 <= lp <= n:
                kind.setdefault(lp, "freelist leaf")
                free_leaves.append(lp)
        trunk = nxt
    if trunk and trunk in seen:
        rep.warn("freelist trunk chain loops")
    lock_page = 1073741824 // ps + 1
    pages = []
    counts: dict[str, int] = {}
    autovac = hdr["autovacuum"]
    for pno in range(1, n + 1):
        off = (pno - 1) * ps
        k = kind.get(pno)
        info = {"page": pno, "offset": off}
        if pno == lock_page:
            k = "lock-byte page"
        elif k is None:
            bo = off + (100 if pno == 1 else 0)
            t = data[bo]
            if t in PAGE_TYPES:
                k = PAGE_TYPES[t]
                fb, ncell, cstart, frag = struct.unpack_from(">HHHB", data, bo + 1)
                info.update({"cells": ncell, "first_freeblock": fb, "cell_content_start": cstart or 65536, "fragmented_bytes": frag})
                if t in (2, 5):
                    info["right_most_pointer"] = struct.unpack_from(">I", data, bo + 8)[0]
                hl = 12 if t in (2, 5) else 8
                if bo + hl + 2 * ncell > off + ps:
                    rep.warn(f"page {pno} (offset {off}): cell pointer array overruns the page")
            elif autovac and pno >= 2 and (pno - 2) % (usable // 5 + 1) == 0:
                k = "pointer map"
            elif pno == 1:
                k = "page 1 (invalid b-tree type)"
                rep.warn(f"page 1 b-tree type byte {t} at offset 100 is invalid")
            else:
                k = "overflow or unknown"
        info["type"] = k
        counts[k] = counts.get(k, 0) + 1
        cov.mark(off + (100 if pno == 1 else 0), ps - (100 if pno == 1 else 0), f"page {pno}")
        pages.append(info)
    if len(free_leaves) + len(seen) != hdr["freelist_page_count"]:
        rep.warn(f"freelist count {hdr['freelist_page_count']} in header, {len(free_leaves) + len(seen)} pages found walking it")
    return {"page_count_walked": n, "pages_in_file": n_file, "usable_page_size": usable, "type_counts": counts,
            "freelist_pages_found": len(free_leaves) + len(seen), "pages": pages}


def _value(v, ctx, rep, opts, path):
    if isinstance(v, bytes):
        if len(v) >= BLOB_CHILD_MIN:
            from .containers import convert_child
            child = convert_child(v, f"{path}!/{ctx}", opts)
            rep.children.append(child)
            return {"$blob_child": len(rep.children) - 1, "length": len(v), "child_format": child.format_id}
        return Blob(v, None, ctx)
    if isinstance(v, _BadText):
        return {"$invalid_text": Blob(v.raw, None, ctx)}
    return v


class _BadText:
    def __init__(self, raw):
        self.raw = raw


def _text_factory(b: bytes):
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return _BadText(b)


def qident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def dump_sql(data: bytes, path: str, rep: Report, opts) -> dict | None:
    import sqlite3
    max_rows = getattr(opts, "max_table_rows", DEFAULT_MAX_ROWS)
    fd, tmp = tempfile.mkstemp(suffix=".sqlite")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        con = sqlite3.connect(f"file:{tmp}?mode=ro&immutable=1", uri=True)
        con.text_factory = _text_factory
        try:
            out: dict = {"sqlite_library_version": sqlite3.sqlite_version}
            try:
                schema = con.execute("SELECT type, name, tbl_name, rootpage, sql FROM sqlite_master ORDER BY rowid").fetchall()
            except sqlite3.DatabaseError as e:
                rep.warn(f"sqlite3 cannot read the schema: {e}; fallback to header + page walk")
                return None
            out["schema"] = [{"type": t, "name": n, "tbl_name": tn, "rootpage": rp, "sql": s} for t, n, tn, rp, s in schema]
            try:
                out["integrity_check"] = [r[0] for r in con.execute("PRAGMA quick_check").fetchall()]
            except sqlite3.DatabaseError as e:
                out["integrity_check"] = [f"error: {e}"]
            if out["integrity_check"] != ["ok"]:
                rep.warn("PRAGMA quick_check: " + "; ".join(map(str, out["integrity_check"][:5])))
            tables = []
            for t, name, tn, rp, sql in schema:
                if t != "table":
                    continue
                tinfo: dict = {"name": name, "rootpage": rp, "sql": sql,
                               "without_rowid": bool(sql and "WITHOUT ROWID" in sql.upper()),
                               "virtual": bool(sql and sql.upper().lstrip().startswith("CREATE VIRTUAL"))}
                try:
                    cols = con.execute(f"PRAGMA table_xinfo({qident(name)})").fetchall()
                    tinfo["columns"] = [{"cid": c[0], "name": c[1], "type": c[2], "notnull": bool(c[3]), "default": c[4],
                                         "pk": c[5], "hidden": c[6]} for c in cols]
                    tinfo["foreign_keys"] = [dict(zip(("id", "seq", "table", "from", "to", "on_update", "on_delete", "match"), r))
                                             for r in con.execute(f"PRAGMA foreign_key_list({qident(name)})").fetchall()]
                    total = con.execute(f"SELECT count(*) FROM {qident(name)}").fetchone()[0]
                    tinfo["row_count"] = total
                    rowid = "" if tinfo["without_rowid"] or tinfo["virtual"] else "rowid AS \"$rowid\", "
                    lim = "" if max_rows is None else f" LIMIT {int(max_rows)}"
                    try:
                        cur = con.execute(f"SELECT {rowid}* FROM {qident(name)}{lim}")
                    except sqlite3.OperationalError:
                        rowid = ""
                        cur = con.execute(f"SELECT * FROM {qident(name)}{lim}")
                    names = [d[0] for d in cur.description]
                    rows = []
                    for ri, r in enumerate(cur):
                        rows.append({nm: _value(v, f"{name}[{ri}].{nm}", rep, opts, path) for nm, v in zip(names, r)})
                    tinfo["rows"] = rows
                    if max_rows is not None and total > max_rows:
                        tinfo["rows_truncated"] = True
                        rep.warn(f"table {name!r}: {total} rows, only the first {max_rows} dumped (Options.max_table_rows)")
                except sqlite3.DatabaseError as e:
                    tinfo["error"] = str(e)
                    rep.warn(f"table {name!r}: {e}")
                tables.append(tinfo)
            out["tables"] = tables
            out["indexes"] = []
            for t, name, tn, rp, sql in schema:
                if t == "index":
                    try:
                        cols = [r[2] for r in con.execute(f"PRAGMA index_info({qident(name)})").fetchall()]
                    except sqlite3.DatabaseError:
                        cols = None
                    out["indexes"].append({"name": name, "table": tn, "rootpage": rp, "columns": cols, "sql": sql,
                                           "auto": sql is None})
            out["views"] = [{"name": n, "sql": s} for t, n, tn, rp, s in schema if t == "view"]
            out["triggers"] = [{"name": n, "table": tn, "sql": s} for t, n, tn, rp, s in schema if t == "trigger"]
            pr = {}
            for p in ("page_count", "freelist_count", "encoding", "user_version", "application_id", "auto_vacuum", "journal_mode"):
                try:
                    pr[p] = con.execute(f"PRAGMA {p}").fetchone()[0]
                except sqlite3.DatabaseError:
                    pass
            out["pragmas"] = pr
            return out
        finally:
            con.close()
    except Exception as e:  # noqa: BLE001
        rep.warn(f"sqlite3 cannot open the database: {type(e).__name__}: {e}; fallback to header + page walk")
        return None
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


@register
class SqliteConverter:
    id = "sqlite"
    name = "SQLite 3 database"
    extensions = (".sqlite", ".sqlite3", ".db", ".db3", ".s3db", ".sl3")
    description = "SQLite 3: full 100-byte header, own page walk (b-tree/freelist/overflow), schema, every table's columns and rows, indexes, views, triggers via stdlib sqlite3 (read-only, immutable)."

    def sniff(self, head, path):
        return 1.0 if head[:16] == MAGIC else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        cov = Coverage(len(data))
        if len(data) < 100:
            rep.warn(f"file is {len(data)} bytes, shorter than the 100-byte SQLite header")
            rep.unparsed.append(Blob(data, 0, "truncated header"))
            rep.summary = {"valid": False}
            return rep
        hdr = parse_header(data[:100])
        cov.mark(0, 100, "header")
        if not hdr["payload_fractions_valid"]:
            rep.warn("payload fractions at offset 21..23 are not 64/32/32")
        if hdr["text_encoding_raw"] not in ENCODINGS and hdr["text_encoding_raw"] != 0:
            rep.warn(f"invalid text encoding {hdr['text_encoding_raw']} at offset 56")
        side = {}
        for suf in ("-wal", "-journal", "-shm"):
            if path and os.path.isfile(path + suf):
                side[suf] = os.path.getsize(path + suf)
        if side:
            hdr["side_files"] = side
            if "-wal" in side and side["-wal"] > 32:
                rep.warn(f"a WAL file ({side['-wal']} bytes) exists next to the database: its frames are not checkpointed and are NOT included (immutable read)")
            if "-journal" in side and side["-journal"]:
                rep.warn("a hot rollback journal exists next to the database; the database may be mid-transaction")
        if hdr["write_version"] == 2 or hdr["read_version"] == 2:
            hdr["wal_note"] = "database is in WAL mode (versions 2); committed data in a -wal file would not be visible here"
        pw = walk_pages(data, hdr, rep, cov)
        sql = dump_sql(data, path, rep, opts)
        rep.data = {"header": hdr, "page_walk": pw}
        if sql is not None:
            rep.data["database"] = sql
        for a, b in cov.gaps():
            rep.unparsed.append(Blob(data[a:b], a, "bytes outside complete pages"))
        rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(data)}"
        tables = (sql or {}).get("tables", [])
        rep.summary = {
            "page_size": hdr["page_size"], "pages": pw.get("page_count_walked"), "text_encoding": hdr["text_encoding"],
            "sqlite_version": hdr["sqlite_version"], "user_version": hdr["user_version"], "application_id": hdr["application_id_hex"],
            "tables": len(tables), "rows": sum(t.get("row_count", 0) for t in tables),
            "indexes": len((sql or {}).get("indexes", [])), "views": len((sql or {}).get("views", [])),
            "triggers": len((sql or {}).get("triggers", [])), "sql_readable": sql is not None,
            "page_types": pw.get("type_counts"),
        }
        if sql is not None:
            schema_sql = "\n".join((s["sql"] or f"-- auto {s['type']} {s['name']}") + ";" for s in sql["schema"])
            rep.markdown_sections.append(("Schema", "```sql\n" + schema_sql + "\n```"))
            for t in tables:
                rows = t.get("rows") or []
                prev = [{k: (f"<blob {len(v)} B>" if isinstance(v, Blob) else v) for k, v in r.items()} for r in rows[:50]]
                note = f"\n\n{t.get('row_count')} rows" + (" (first 50 shown)" if len(rows) > 50 else "")
                rep.markdown_sections.append((f"Table {esc(t['name'])}", (table(prev, opts) if prev else "_empty_") + note))
        return rep
