"""Windows Installer databases (.msi, merge modules .msm, patches .msp, transforms .mst) — written from the
documented MSI storage layout (Windows Installer SDK: database tables, column definitions, string pool; the stream
name compression scheme as described in public MSI format notes); no Wine / msitools code was ported.

* stream names: UTF-16 code units 0x3800–0x47FF pack two characters of the 64-symbol alphabet
  ``0-9 A-Z a-z . _``, 0x4800–0x483F one character, a leading 0x4840 marks a table stream;
* string pool: ``_StringPool`` (codepage + long-reference flag, then (length, refcount) per string id, lengths >= 64 KiB
  split over two entries) + ``_StringData`` (the bytes, in the database codepage);
* ``_Tables`` (table names) and ``_Columns`` (table, number, name, type) describe every table; table streams are
  column-major; integers are stored offset by 0x8000 / 0x80000000 (0 = NULL), strings as pool ids, binary columns
  point to streams named ``Table.key``;
* every table is decoded into rows (with column types, keys, nullability, localizable flags); the File table is
  joined with Component / Directory into install paths; Property / Feature / CustomAction / Registry / Shortcut /
  ServiceInstall are summarised; embedded cabinets (Media.Cabinet ``#name``) and Binary / Icon streams are converted
  as children (cabinet members renamed to their target file names in the File list);
* transforms (msi_transform.py): standalone .mst files are decoded with the standard table schemas; transforms
  embedded as sub-storages are decoded against this database (each change with its before values) or, inside a
  patch (.msp), against the standard schemas."""
from __future__ import annotations

import struct

from ..cfb import CFBError, SUMMARY_NAMES, open_cfb, read_property_set
from ..core import Blob, Report
from ..markdown import table
from ..registry import register
from .containers import convert_child
from . import msi_transform as T

ALPHA = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._"
MSI_CLSIDS = {"000C1084-0000-0000-C000-000000000046": "installer database", "000C1086-0000-0000-C000-000000000046": "patch",
              "000C1082-0000-0000-C000-000000000046": "transform"}
MAX_ROWS = 2_000_000
# column type bits (Windows Installer SDK msidefs)
T_VALID, T_LOCALIZABLE, T_STRING, T_NULLABLE, T_KEY, T_TEMPORARY = 0x0100, 0x0200, 0x0800, 0x1000, 0x2000, 0x4000


class MsiError(ValueError):
    pass


def decode_name(name: str):
    """-> (decoded name, is_table)."""
    out = []
    table = False
    for i, ch in enumerate(name):
        c = ord(ch)
        if i == 0 and c == 0x4840:
            table = True
        elif 0x3800 <= c < 0x4800:
            c -= 0x3800
            out.append(ALPHA[c & 0x3F])
            out.append(ALPHA[(c >> 6) & 0x3F])
        elif 0x4800 <= c < 0x4840:
            out.append(ALPHA[c - 0x4800])
        else:
            out.append(ch)
    return "".join(out), table


def encode_name(name: str, table: bool = False) -> str:
    out = ["\u4840"] if table else []
    i = 0
    while i < len(name):
        a = ALPHA.find(name[i])
        if a < 0:
            out.append(name[i])
            i += 1
            continue
        b = ALPHA.find(name[i + 1]) if i + 1 < len(name) else -1
        if b >= 0:
            out.append(chr(0x3800 + a + (b << 6)))
            i += 2
        else:
            out.append(chr(0x4800 + a))
            i += 1
    return "".join(out)


def _codec(cp):
    if cp in (0, None):
        return "cp1252"
    if cp == 65001:
        return "utf-8"
    try:
        "".encode(f"cp{cp}")
        return f"cp{cp}"
    except LookupError:
        return "cp1252"


def string_pool(pool: bytes, sdata: bytes):
    """-> (strings list indexed by id (0 = None), codepage, string-ref size, warnings)."""
    warns = []
    if len(pool) < 4:
        raise MsiError("_StringPool truncated")
    w = struct.unpack_from(f"<{len(pool) // 2}H", pool, 0)
    cp = w[0] | ((w[1] & 0x7FFF) << 16)
    refsz = 3 if w[1] & 0x8000 else 2
    enc = _codec(cp)
    strings = [None]
    i, off, n = 1, 0, len(w) // 2
    while i < n:
        ln, refs = w[2 * i], w[2 * i + 1]
        if ln == 0 and refs == 0:
            strings.append("")
            i += 1
            continue
        if ln == 0:  # >= 64 KiB: high word here, low word + refcount in the next entry
            if 2 * i + 3 >= len(w):
                warns.append("long-string pool entry truncated")
                break
            ln = (w[2 * i + 3] << 16) | w[2 * i + 2]
            i += 2
        else:
            i += 1
        if off + ln > len(sdata):
            warns.append(f"string {len(strings)} runs past _StringData")
            strings.append(sdata[off:].decode(enc, "replace"))
            break
        strings.append(sdata[off:off + ln].decode(enc, "replace"))
        off += ln
    if off < len(sdata):
        warns.append(f"{len(sdata) - off} unused byte(s) at the end of _StringData")
    return strings, cp, refsz, warns


def _col_size(typ, refsz):
    if typ & T_STRING:
        return 2 if (typ & ~T_NULLABLE) == (T_STRING | T_VALID) else refsz  # size-0 string = binary (stream) column
    return 4 if (typ & 0xFF) == 4 else 2


def _col_kind(typ):
    if (typ & ~T_NULLABLE) == (T_STRING | T_VALID):
        return "binary"
    return "string" if typ & T_STRING else ("i4" if (typ & 0xFF) == 4 else "i2")


def read_columns(data, refsz, cols, strings):
    """Column-major table data -> list of row tuples (raw decoded values)."""
    sizes = [_col_size(t, refsz) for _, t in cols]
    rsz = sum(sizes)
    if not rsz:
        return [], 0
    nrows = min(len(data) // rsz, MAX_ROWS)
    rest = len(data) - nrows * rsz
    out_cols = []
    base = 0
    for (name, t), sz in zip(cols, sizes):
        col = []
        kind = _col_kind(t)
        for r in range(nrows):
            p = base + r * sz
            raw = int.from_bytes(data[p:p + sz], "little")
            if kind == "string":
                col.append(strings[raw] if raw < len(strings) and raw else (None if not raw else f"<bad string id {raw}>"))
            elif kind == "binary":
                col.append(raw)
            elif kind == "i2":
                col.append(None if not raw else raw - 0x8000)
            else:
                col.append(None if not raw else (raw ^ 0x80000000) - (1 << 32 if raw ^ 0x80000000 >= 1 << 31 else 0))
        out_cols.append(col)
        base += nrows * sz
    return [tuple(c[r] for c in out_cols) for r in range(nrows)], rest


def _type_str(t):
    k = _col_kind(t)
    letter = {"string": "l" if t & T_LOCALIZABLE else "s", "binary": "v", "i2": "i", "i4": "i"}[k]
    size = {"i2": 2, "i4": 4, "binary": 0}.get(k, t & 0xFF)
    return (letter.upper() if t & T_NULLABLE else letter) + str(size)


def stream_map(cf, prefix=()):
    """{decoded stream name ("!" prefix for table streams): entry} for the streams directly inside storage prefix."""
    streams, n = {}, len(prefix)
    for e in cf.walk():
        if e.type == 2 and len(e.path) == n + 1 and list(e.path[:n]) == list(prefix):
            nm, is_t = decode_name(e.name)
            streams[("!" if is_t else "") + nm] = e
    return streams


def parse_database(cf):
    """-> dict with codepage, tables {name: {columns, rows, keys}}, streams {decoded name: entry}, warnings."""
    streams = stream_map(cf)
    warns = []
    if "!_StringPool" not in streams or "!_StringData" not in streams:
        raise MsiError("no string pool (not an MSI database?)")
    strings, cp, refsz, w = string_pool(cf.read(streams["!_StringPool"]), cf.read(streams["!_StringData"]))
    warns += w
    tdata = cf.read(streams["!_Tables"]) if "!_Tables" in streams else b""
    tnames = [strings[int.from_bytes(tdata[i:i + refsz], "little")] if int.from_bytes(tdata[i:i + refsz], "little") < len(strings)
              else None for i in range(0, len(tdata) - refsz + 1, refsz)]
    ccols = [("Table", T_VALID | T_STRING | T_KEY | 64), ("Number", T_VALID | T_KEY | 2), ("Name", T_VALID | T_STRING | 64),
             ("Type", T_VALID | 2)]
    crow, _ = read_columns(cf.read(streams["!_Columns"]) if "!_Columns" in streams else b"", refsz, ccols, strings)
    schema = {}
    for tbl, num, name, typ in crow:
        if tbl is None or num is None or typ is None:
            continue
        schema.setdefault(tbl, []).append((num, name, typ + 0x8000 - 0x8000 & 0xFFFF))
    tables = {}
    for tn in tnames:
        if tn is None:
            warns.append("_Tables names a missing string")
            continue
        cols = sorted(schema.get(tn, []))
        colspec = [(name, typ) for _, name, typ in cols]
        e = streams.get("!" + tn)
        raw = cf.read(e) if e is not None else b""
        rows, rest = read_columns(raw, refsz, colspec, strings)
        if rest:
            warns.append(f"table {tn}: {rest} byte(s) beyond the last full row")
        keys = [n for n, t in colspec if t & T_KEY]
        coldesc = [{"name": n, "type": _type_str(t), "kind": _col_kind(t), "key": bool(t & T_KEY),
                    "nullable": bool(t & T_NULLABLE), "localizable": bool(t & T_LOCALIZABLE),
                    **({"size": t & 0xFF} if t & T_STRING and _col_kind(t) == "string" else {})} for n, t in colspec]
        out_rows = []
        for r in rows:
            d = {}
            for (n, t), v in zip(colspec, r):
                if _col_kind(t) == "binary":
                    if v:
                        key = ".".join(str(r[i]) for i, (cn, ct) in enumerate(colspec) if ct & T_KEY)
                        sname = f"{tn}.{key}"
                        d[n] = {"stream": sname, "present": sname in streams}
                    else:
                        d[n] = None
                else:
                    d[n] = v
            out_rows.append(d)
        tables[tn] = {"columns": coldesc, "keys": keys, "rows": out_rows}
    used = {"!_StringPool", "!_StringData", "!_Tables", "!_Columns"} | {"!" + t for t in tables}
    return {"codepage": cp, "string_ref_size": refsz, "strings": len(strings) - 1, "tables": tables,
            "streams": streams, "used_streams": used, "warnings": warns,
            "schema": {tn: [(n, t) for _, n, t in sorted(schema.get(tn, []))] for tn in tables}}


def _dir_paths(tables):
    rows = {r.get("Directory"): r for r in tables.get("Directory", {}).get("rows", [])}
    memo = {}

    def name_of(dd):
        t = (dd or "").split(":")[0]
        t = t.split("|")[-1]
        return "" if t in (".", "SourceDir", "") else t

    def path(d, depth=0):
        if d in memo:
            return memo[d]
        r = rows.get(d)
        if r is None or depth > 64:
            return f"[{d}]"
        parent = r.get("Directory_Parent")
        nm = name_of(r.get("DefaultDir"))
        if not parent or parent == d:
            p = f"[{d}]" if d != "TARGETDIR" else ""
        else:
            pp = path(parent, depth + 1)
            if pp == "" and d != "TARGETDIR":
                pp = f"[{d}]"
                nm = ""
            p = pp + ("\\" + nm if nm else "")
        memo[d] = p
        return p
    return path


def install_files(tables):
    comp = {r.get("Component"): r for r in tables.get("Component", {}).get("rows", [])}
    path = _dir_paths(tables)
    out = []
    for r in tables.get("File", {}).get("rows", []):
        c = comp.get(r.get("Component_"), {})
        long = (r.get("FileName") or "").split("|")[-1]
        d = c.get("Directory_")
        out.append({"file": r.get("File"), "name": long, "path": (path(d) + "\\" + long) if d else long,
                    "size": r.get("FileSize"), "version": r.get("Version"), "component": r.get("Component_"),
                    "sequence": r.get("Sequence")})
    return out


def _signer(sig):
    """Subject of the certificate whose serial matches the first signer info."""
    if not sig or not sig.get("signers"):
        return None
    serial = sig["signers"][0].get("sid_serial")
    for c in sig.get("certificates", []):
        if serial and c.get("serial") == serial:
            return c.get("subject")
    return None


@register
class MsiConverter:
    id = "msi"
    name = "Windows Installer database (MSI)"
    extensions = (".msi", ".msm", ".msp", ".mst", ".pcp")
    description = ("Every table decoded (string pool, column types, keys), summary information, product properties, "
                   "install file list with target paths, features, custom actions, registry, shortcuts, services; "
                   "embedded cabinets (incl. LZX) and Binary/Icon streams converted as children; transforms (.mst, "
                   "embedded language / patch transforms) decoded into per-table inserts / updates / deletes.")

    def sniff(self, head, path):
        if head[:8] != bytes.fromhex("d0cf11e0a1b11ae1"):
            return 0.0
        return 0.75 if path.lower().endswith(self.extensions) else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            cf = open_cfb(data)
            root = cf.entries[0].clsid if cf.entries else None
            if (root or "").strip("{}").upper() == T.TRANSFORM_CLSID or (
                    path.lower().endswith(".mst") and "!_Columns" not in stream_map(cf)):
                return _convert_transform(cf, path, opts, rep)
            db = parse_database(cf)
        except (CFBError, MsiError, T.TransformError, struct.error, IndexError) as ex:
            from .legacy_common import generic_fallback
            return generic_fallback(data, path, opts, f"not a readable MSI database: {ex}")
        for w in cf.warnings + db["warnings"]:
            rep.warn(w)
        root = cf.entries[0].clsid if cf.entries else None
        kind = MSI_CLSIDS.get((root or "").strip("{}").upper(), "installer database")
        tables = db["tables"]
        props = {r.get("Property"): r.get("Value") for r in tables.get("Property", {}).get("rows", [])}
        streams = db["streams"]
        si = {}
        for nm in ("\x05SummaryInformation", "SummaryInformation"):
            e = next((x for x in cf.walk() if x.type == 2 and x.name == nm), None)
            if e is not None:
                si = read_property_set(cf.read(e))
                break
        summ_props = {}
        for sec in si.get("sections", []):
            for pid, v in sec["properties"].items():
                if pid in SUMMARY_NAMES and v not in (None, ""):
                    summ_props[SUMMARY_NAMES[pid]] = v
        files = install_files(tables)
        by_key = {f["file"]: f for f in files}
        # children: embedded cabinets, then Binary / Icon streams, then other unreferenced streams
        used = set(db["used_streams"]) | {"\x05SummaryInformation", "SummaryInformation"}
        cabinets = []
        for r in tables.get("Media", {}).get("rows", []):
            cab = r.get("Cabinet") or ""
            if cab.startswith("#"):
                sname = cab[1:]
                e = streams.get(sname)
                rec = {"disk": r.get("DiskId"), "cabinet": sname, "last_sequence": r.get("LastSequence"), "embedded": e is not None}
                if e is not None:
                    used.add(sname)
                    ch = convert_child(cf.read(e), f"{path}!/{sname}", opts)
                    rec["child"], rec["detected"] = len(rep.children), ch.format_id
                    for f in (ch.data.get("files", []) if isinstance(ch.data, dict) else []):
                        tgt = by_key.get(f.get("name"))
                        if tgt is not None and "child" in f:
                            tgt["cabinet"] = sname
                            tgt["cabinet_child"] = f["child"]
                            try:
                                ch.children[f["child"]].source["msi_target_path"] = tgt["path"]
                            except (IndexError, AttributeError):
                                pass
                    rep.children.append(ch)
                cabinets.append(rec)
            elif cab:
                cabinets.append({"disk": r.get("DiskId"), "cabinet": cab, "last_sequence": r.get("LastSequence"), "embedded": False})
        if "MergeModule.CABinet" in streams:  # merge modules
            used.add("MergeModule.CABinet")
            ch = convert_child(cf.read(streams["MergeModule.CABinet"]), f"{path}!/MergeModule.CABinet", opts)
            cabinets.append({"cabinet": "MergeModule.CABinet", "embedded": True, "child": len(rep.children), "detected": ch.format_id})
            rep.children.append(ch)
        bin_streams = []
        for tn in ("Binary", "Icon", "MsiDigitalCertificate", "MsiPatchHeaders"):
            for r in tables.get(tn, {}).get("rows", []):
                for v in r.values():
                    if isinstance(v, dict) and v.get("present"):
                        sname = v["stream"]
                        used.add(sname)
                        ch = convert_child(cf.read(streams[sname]), f"{path}!/{sname}", opts)
                        v["child"], v["detected"] = len(rep.children), ch.format_id
                        bin_streams.append({"stream": sname, "size": streams[sname].size, "child": v["child"], "detected": ch.format_id})
                        rep.children.append(ch)
        for tn, t in tables.items():  # binary columns of other tables
            if tn in ("Binary", "Icon", "MsiDigitalCertificate", "MsiPatchHeaders"):
                continue
            for r in t["rows"]:
                for v in r.values():
                    if isinstance(v, dict) and v.get("present") and v["stream"] not in used:
                        used.add(v["stream"])
                        ch = convert_child(cf.read(streams[v["stream"]]), f"{path}!/{v['stream']}", opts)
                        v["child"], v["detected"] = len(rep.children), ch.format_id
                        rep.children.append(ch)
        signature = None
        if "\x05DigitalSignature" in streams:  # Authenticode PKCS#7 over the database streams
            from ..asn1 import Asn1Error, parse_cms
            b = cf.read(streams["\x05DigitalSignature"])
            try:
                c = parse_cms(b)
                content = c.pop("content", None)
                signature = {"content_type": c.get("content_type"), "encap_content_type": c.get("encap_content_type"),
                             "certificates": [{k: v for k, v in x.items() if k in ("subject", "issuer", "serial", "not_before",
                                                                                     "not_after", "signature_algorithm")}
                                              for x in c.get("certificates", [])],
                             "signers": c.get("signer_infos"), "digest_algorithms": c.get("digest_algorithms")}
                if content is not None:
                    signature["indirect_data"] = Blob(content, None, "SpcIndirectDataContent")
            except (Asn1Error, IndexError, ValueError, struct.error) as ex:
                rep.warn(f"DigitalSignature: {ex}")
            rep.unparsed.append(Blob(b, None, "stream \x05DigitalSignature (PKCS#7, summarised in digital_signature)"))
            used.add("\x05DigitalSignature")
        other = []
        for nm, e in streams.items():
            if nm not in used:
                b = cf.read(e)
                other.append({"stream": nm, "size": len(b)})
                rep.unparsed.append(Blob(b, None, f"stream {nm}"))
        storages, transforms = [], []
        for e in cf.entries:
            if e.type != 1 or len(e.path) != 1:
                continue
            sname = decode_name(e.name)[0]
            storages.append(sname)
            sub = stream_map(cf, e.path)
            if "!_StringPool" not in sub:
                rep.warn(f"sub-storage {sname!r}: not a transform (no string pool); listed only")
                continue
            # embedded language / instance transforms apply to this database; patch transforms (.msp) apply to the
            # target product, so only the standard schemas are available for them
            own = kind != "patch"
            try:
                dec = T.decode(sub, cf.read, string_pool, db["schema"] if own else None,
                               {tn: t["rows"] for tn, t in tables.items()} if own else None, _standard())
            except (T.TransformError, MsiError, struct.error, IndexError) as ex:
                rep.warn(f"embedded transform {sname!r}: {ex}")
                continue
            dec.pop("result_rows", None)
            tr = {"storage": sname, "clsid": e.clsid or None, "applies_to": "this database" if own else "the patch target", **dec}
            si_e = sub.get("\x05SummaryInformation")
            if si_e is not None:
                tr["transform_info"] = T.summary_info(_summary_props(read_property_set(cf.read(si_e))))
            for w in dec["warnings"]:
                rep.warn(f"transform {sname!r}: {w}")
            for u in dec["undecoded_tables"]:
                rep.warn(f"transform {sname!r}: table {u['table']} not decoded ({u['reason']})")
            _transform_streams(cf, sub, dec, rep, f"{path}!/{sname}", opts)
            transforms.append(tr)
        rep.data = {"kind": kind, "root_clsid": root, "codepage": db["codepage"], "string_ref_size": db["string_ref_size"],
                    "string_count": db["strings"], "summary_information": si or None, "properties": props,
                    "files": files, "cabinets": cabinets, "binary_streams": bin_streams, "other_streams": other,
                    "storages": storages, "embedded_transforms": transforms, "digital_signature": signature, "tables": tables}
        rep.summary = {"kind": f"Windows Installer {kind}", "product": props.get("ProductName"),
                       "version": props.get("ProductVersion"), "manufacturer": props.get("Manufacturer"),
                       "product_code": props.get("ProductCode"), "upgrade_code": props.get("UpgradeCode"),
                       "tables": len(tables), "files": len(files),
                       "features": len(tables.get("Feature", {}).get("rows", [])),
                       "custom_actions": len(tables.get("CustomAction", {}).get("rows", [])),
                       "cabinets": len(cabinets), "signed": signature is not None,
                       **({"embedded_transforms": len(transforms)} if transforms else {}),
                       "signer": _signer(signature),
                       **{k: v for k, v in summ_props.items() if k in ("title", "subject", "author", "template", "revision")}}
        for tr in transforms:
            rep.markdown_sections.append((f"Embedded transform {tr['storage']} ({tr['applies_to']})",
                                          table(T.change_rows(tr), opts) or "(no table changes)"))
        if props:
            rep.markdown_sections.append(("Properties", table([{"property": k, "value": v} for k, v in props.items()], opts)))
        if files:
            rep.markdown_sections.append(("Files", table([{k: f.get(k) for k in ("path", "size", "version", "cabinet")} for f in files], opts)))
        for tn in ("Feature", "CustomAction", "Registry", "Shortcut", "ServiceInstall", "Upgrade", "LaunchCondition"):
            if tables.get(tn, {}).get("rows"):
                rep.markdown_sections.append((tn, table(tables[tn]["rows"], opts)))
        shown = {"Property", "Feature", "CustomAction", "Registry", "Shortcut", "ServiceInstall", "Upgrade", "LaunchCondition"}
        for tn in sorted(tables):
            if tn not in shown and tables[tn]["rows"]:
                cols = ", ".join(f"{c['name']} {c['type']}{' key' if c['key'] else ''}" for c in tables[tn]["columns"])
                rep.markdown_sections.append((f"Table {tn}", f"Columns: {cols}\n\n" + table(tables[tn]["rows"], opts)))
        rep._md_skip_full = True
        return rep


def _standard():
    from .msi_schema_data import SCHEMAS
    return SCHEMAS


def _summary_props(si) -> dict:
    out = {}
    for sec in si.get("sections", []):
        out.update(sec["properties"])
    return out


def _transform_streams(cf, sub, dec, rep, base, opts):
    """Binary-column data carried by a transform (stream Table.key) -> children; returns the stream names used."""
    used = set()
    for tn, t in dec["tables"].items():
        for ch in t["changes"]:
            for col, st in ch.get("streams", {}).items():
                e = sub.get(st["stream"])
                if e is None or st["stream"] in used:
                    continue
                used.add(st["stream"])
                c = convert_child(cf.read(e), f"{base}/{st['stream']}", opts)
                st["child"], st["detected"], st["size"] = len(rep.children), c.format_id, e.size
                rep.children.append(c)
    return used



def _convert_transform(cf, path, opts, rep):
    sub = stream_map(cf)
    dec = T.decode(sub, cf.read, string_pool, None, None, _standard())
    for w in cf.warnings + dec["warnings"]:
        rep.warn(w)
    for u in dec["undecoded_tables"]:
        rep.warn(f"table {u['table']} not decoded ({u['reason']}); stream kept raw")
        rep.unparsed.append(Blob(cf.read(sub["!" + u["table"]]), None, f"transform table stream {u['table']}"))
    used = _transform_streams(cf, sub, dec, rep, path + "!", opts)
    used |= {"!_StringPool", "!_StringData", "\x05SummaryInformation", "SummaryInformation"}
    used |= {"!" + t for t in dec["tables"]} | {"!" + u["table"] for u in dec["undecoded_tables"]}
    used |= {"!_Tables", "!_Columns"}
    si, info = {}, {}
    e = sub.get("\x05SummaryInformation")
    if e is not None:
        si = read_property_set(cf.read(e))
        props = _summary_props(si)
        info = T.summary_info(props)
        info.update({SUMMARY_NAMES[k]: v for k, v in props.items() if k in (2, 3, 4, 6) and v not in (None, "")})
    other = []
    for nm, e in sub.items():
        if nm not in used:
            b = cf.read(e)
            other.append({"stream": nm, "size": len(b)})
            rep.unparsed.append(Blob(b, None, f"stream {nm}"))
    root = cf.entries[0].clsid if cf.entries else None
    rep.data = {"kind": "transform", "root_clsid": root, "transform_info": info, "summary_information": si or None,
                "other_streams": other, **dec}
    nch = sum(len(t["changes"]) for t in dec["tables"].values())
    rep.summary = {"kind": "Windows Installer transform", "tables_changed": len(dec["tables"]), "changes": nch,
                   "tables_added": dec["tables_added"], "tables_dropped": dec["tables_dropped"],
                   "columns_added": len(dec["columns_added"]), "undecoded_tables": [u["table"] for u in dec["undecoded_tables"]],
                   **{k: info[k] for k in ("base_product_code", "base_version", "target_product_code", "target_version",
                                           "base_languages", "validation") if info.get(k)}}
    if info:
        rep.markdown_sections.append(("Transform", table([{"field": k, "value": v} for k, v in info.items()], opts)))
    rep.markdown_sections.append(("Changes (columns: standard Windows Installer schema unless added by the transform)",
                                  table(T.change_rows(dec), opts) or "(none)"))
    rep._md_skip_full = True
    return rep

