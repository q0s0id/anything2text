"""Shared helpers for the legacy binary Office converters (.doc / .xls / .ppt) built on ``a2t/cfb.py``.

* stream bookkeeping: every stream of the compound file is listed and kept raw (decoded streams are marked
  ``decoded`` and their raw bytes still carried, undecoded ones also land in ``rep.unparsed``);
* summary / document-summary property sets with readable names;
* OfficeArt (Escher) record walking and BLIP (embedded picture) extraction, used by Word's Data stream,
  PowerPoint's Pictures stream and BStore containers;
* the generic-CFB fallback used when a file is not what its streams promised.
"""
from __future__ import annotations

import dataclasses
import re
import struct

from .. import budget
from ..core import Blob, Report

OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
MAX_BLIPS = 5000
MAX_ART_RECORDS = 200_000

DOCSUMMARY_NAMES = {1: "codepage", 2: "category", 3: "presentation_target", 4: "bytes", 5: "lines", 6: "paragraphs", 7: "slides",
                    8: "notes", 9: "hidden_slides", 10: "multimedia_clips", 11: "scale_crop", 12: "heading_pairs", 13: "document_parts",
                    14: "manager", 15: "company", 16: "links_dirty", 17: "characters_with_spaces", 23: "app_version"}


def u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def i16(b, o):
    return struct.unpack_from("<h", b, o)[0]


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def i32(b, o):
    return struct.unpack_from("<i", b, o)[0]


def has_stream(head: bytes, name: str) -> bool:
    """Directory entry name (UTF-16LE, as stored) present in the sniff window."""
    return head[:8] == OLE_MAGIC and name.encode("utf-16-le") + b"\0\0" in head


class Streams:
    """Compound file (or one storage inside it) + stream lookup + bookkeeping of which streams were decoded."""

    def __init__(self, data: bytes | None, rep: Report, cf=None, base: tuple = ()):
        from ..cfb import open_cfb
        self.cf = cf if cf is not None else open_cfb(data)
        self.rep = rep
        self.base = tuple(base)
        if cf is None:
            for w in self.cf.warnings:
                rep.warn(f"compound file: {w}")
        self.root = {}
        n = len(self.base)
        for e in self.cf.walk():
            if len(e.path) == n + 1 and tuple(e.path[:n]) == self.base and e.type == 2:
                self.root.setdefault(e.name.lower(), e)
        self.used: dict[str, str] = {}
        self.delegated: dict[str, int] = {}  # storage path -> child report index (converted as an embedded document)
        self._cache: dict[str, bytes] = {}

    def sub(self, base: tuple, rep: Report) -> "Streams":
        return Streams(None, rep, cf=self.cf, base=base)

    def storages(self) -> list:
        """Direct child storages of this storage: [(name, path tuple)]."""
        n = len(self.base)
        return [(e.name, tuple(e.path)) for e in self.cf.walk() if e.type == 1 and len(e.path) == n + 1 and tuple(e.path[:n]) == self.base]

    def get(self, name: str, role: str | None = None) -> bytes | None:
        e = self.root.get(name.lower())
        if e is None:
            return None
        key = "/".join(e.path)
        if key not in self._cache:
            self._cache[key] = self.cf.read(e)
        if role:
            self.used[key] = role
        return self._cache[key]

    def read_path(self, e) -> bytes:
        key = "/".join(e.path)
        if key not in self._cache:
            self._cache[key] = self.cf.read(e)
        return self._cache[key]

    def listing(self) -> list:
        """Every stream (and storage) below this storage with its raw bytes; undecoded streams also go to rep.unparsed;
        streams of a storage converted as an embedded document are only referenced (their raw bytes are in that child)."""
        out = []
        n = len(self.base)
        for e in self.cf.walk():
            if len(e.path) <= n or tuple(e.path[:n]) != self.base:
                continue
            p = "/".join(e.path)
            owner = next((c for sp, c in self.delegated.items() if p == sp or p.startswith(sp + "/")), None)
            if e.type == 1:
                rec = {"path": p, "type": "storage", "clsid": e.clsid or None}
                if owner is not None:
                    rec["child"] = owner
                out.append(rec)
                continue
            if e.type != 2:
                continue
            if owner is not None:
                out.append({"path": p, "size": e.size, "decoded": True, "role": "embedded document", "child": owner})
                continue
            b = self.read_path(e)
            rec = {"path": p, "size": len(b), "decoded": p in self.used}
            if p in self.used:
                rec["role"] = self.used[p]
                rec["raw"] = Blob(b, None, p, f"raw stream ({self.used[p]}; decoded into data)")
            else:
                rec["raw"] = Blob(b, None, p, "stream not decoded")
                self.rep.unparsed.append(rec["raw"])
            out.append(rec)
        return out

    def properties(self) -> dict:
        """SummaryInformation + DocumentSummaryInformation with names (raw property ids kept too)."""
        from ..cfb import SUMMARY_NAMES, read_property_set
        out = {}
        for nm, names in (("\x05SummaryInformation", SUMMARY_NAMES), ("\x05DocumentSummaryInformation", DOCSUMMARY_NAMES)):
            b = self.get(nm, "property set")
            if b is None:
                continue
            try:
                ps = read_property_set(b)
            except Exception as ex:  # noqa: BLE001 - damaged property sets are reported, the raw stream is kept
                self.rep.warn(f"{nm.lstrip(chr(5))}: unreadable property set ({type(ex).__name__}: {ex})")
                continue
            named = {}
            for sec in ps.get("sections", [])[:1]:
                for pid, v in sec.get("properties", {}).items():
                    if isinstance(pid, int) and pid in names and v not in (None, ""):
                        if names[pid] == "edit_time" and isinstance(v, str) and v.startswith("1601-"):
                            continue  # a duration stored as FILETIME; the raw set below keeps it
                        named[names[pid]] = v
            out[nm.lstrip("\x05")] = {"named": named, "property_set": ps}
        return out


def flat_props(props: dict) -> dict:
    out = {}
    for k in ("SummaryInformation", "DocumentSummaryInformation"):
        for n, v in props.get(k, {}).get("named", {}).items():
            if n != "codepage" and not isinstance(v, dict):
                out.setdefault(n, v)
    return out


def codepage_of(props: dict) -> int | None:
    cp = props.get("SummaryInformation", {}).get("named", {}).get("codepage")
    if isinstance(cp, int):
        return cp & 0xFFFF
    return None


def py_codec(cp: int | None, default: str = "cp1252") -> str:
    if not cp:
        return default
    if cp in (1200, 1201):
        return "utf-16-le"
    if cp == 65001:
        return "utf-8"
    if cp == 10000:
        return "mac_roman"
    if cp == 10007:
        return "mac_cyrillic"
    name = f"cp{cp}"
    try:
        "".encode(name)
        return name
    except LookupError:
        return default


def cfb_fallback(data: bytes, path: str, opts, why: str) -> Report:
    from ..registry import get
    o = dataclasses.replace(opts)
    o._cfb_plain = True  # never dispatch back to the specialised converter
    rep = get("cfb").convert(data, path, o)
    rep.warn(why)
    return rep


def generic_fallback(data: bytes, path: str, opts, why: str) -> Report:
    from ..registry import get
    rep = get("generic").convert(data, path, opts)
    rep.warn(why)
    return rep


# ------------------------------------------------------------------ OfficeArt (Escher)

ART_NAMES = {0xF000: "DggContainer", 0xF001: "BStoreContainer", 0xF002: "DgContainer", 0xF003: "SpgrContainer", 0xF004: "SpContainer",
             0xF005: "SolverContainer", 0xF006: "FDGGBlock", 0xF007: "FBSE", 0xF008: "FDG", 0xF009: "FSPGR", 0xF00A: "FSP", 0xF00B: "FOPT",
             0xF00D: "ClientTextbox", 0xF00F: "ChildAnchor", 0xF010: "ClientAnchor", 0xF011: "ClientData", 0xF012: "FConnectorRule",
             0xF014: "FArcRule", 0xF017: "FCalloutRule", 0xF01A: "BlipEMF", 0xF01B: "BlipWMF", 0xF01C: "BlipPICT", 0xF01D: "BlipJPEG",
             0xF01E: "BlipPNG", 0xF01F: "BlipDIB", 0xF029: "BlipTIFF", 0xF02A: "BlipJPEG", 0xF118: "FPSPL", 0xF11A: "ColorMRU",
             0xF11D: "FDGSL", 0xF11E: "SplitMenuColors", 0xF11F: "SelectionContainer", 0xF121: "SecondaryFOPT", 0xF122: "TertiaryFOPT"}
BLIP_TYPES = {0xF01A: ("emf", (0x3D4,)), 0xF01B: ("wmf", (0x216,)), 0xF01C: ("pict", (0x542,)), 0xF01D: ("jpg", (0x46A, 0x6E2)),
              0xF01E: ("png", (0x6E0,)), 0xF01F: ("bmp", (0x7A8,)), 0xF029: ("tiff", (0x6E4,)), 0xF02A: ("jpg", (0x46A, 0x6E2))}
_BLIP_RE = re.compile(rb"(?s)[\x00\x10-\xff][\x00-\xff][\x1a-\x1f\x29\x2a]\xf0")


def art_header(b: bytes, o: int):
    if o + 8 > len(b):
        return None
    vi, t, ln = struct.unpack_from("<HHI", b, o)
    return vi & 0xF, vi >> 4, t, ln


def blip_payload(b: bytes, o: int, end_limit: int | None = None):
    """Decode one BLIP record at ``o``. Returns (info dict, file bytes or None) or None if it is not a BLIP."""
    h = art_header(b, o)
    if h is None:
        return None
    ver, inst, t, ln = h
    if t not in BLIP_TYPES or ver != 0:
        return None
    ext, bases = BLIP_TYPES[t]
    if not any(inst in (bb, bb + 1) for bb in bases):
        return None
    end = o + 8 + ln
    if ln < 17 or end > len(b) or (end_limit is not None and end > end_limit):
        return None
    two_uids = any(inst == bb + 1 for bb in bases)
    p = o + 8 + 16 + (16 if two_uids else 0)
    info = {"offset": o, "record": ART_NAMES.get(t), "type": ext, "length": ln, "uid": b[o + 8:o + 24].hex()}
    if ext in ("emf", "wmf", "pict"):
        if p + 34 > end:
            return None
        cb, = struct.unpack_from("<I", b, p)
        csave, comp = struct.unpack_from("<IB", b, p + 28)
        info.update({"uncompressed_size": cb, "compression": "deflate" if comp == 0 else "none" if comp == 0xFE else comp})
        raw = b[p + 34:min(end, p + 34 + csave)]
        if comp == 0:
            try:
                r = budget.inflate(raw, 15, max_out=max(cb, 1) if cb < (64 << 20) else None)
            except Exception as ex:  # noqa: BLE001 - zlib.error on damaged data: keep the record raw
                r = b""
                info["error"] = f"deflate failed: {ex}"
            if not r:
                info.setdefault("error", "deflate produced nothing")
                return info, None
            raw = bytes(r)
        if ext == "wmf" and raw[:4] != b"\xd7\xcd\xc6\x9a":
            info["note"] = "WMF without placeable header"
        return info, raw
    p += 1  # tag byte
    raw = b[p:end]
    if ext == "bmp" and len(raw) >= 40:
        hs, = struct.unpack_from("<I", raw, 0)
        bc, = struct.unpack_from("<H", raw, 14)
        comp, = struct.unpack_from("<I", raw, 16)
        used, = struct.unpack_from("<I", raw, 32)
        pal = (used or (1 << bc if bc <= 8 else 0)) * 4 + (12 if comp == 3 and hs == 40 else 0)
        raw = b"BM" + struct.pack("<IHHI", 14 + len(raw), 0, 0, 14 + hs + pal) + raw
        info["note"] = "DIB wrapped with a BITMAPFILEHEADER"
    return info, raw


def scan_blips(b: bytes, rep: Report, where: str) -> list:
    """Find BLIP records anywhere in a stream (validated header: type/instance/length); returns [(info, bytes)]."""
    out, pos = [], 0
    for m in _BLIP_RE.finditer(b):
        o = m.start()
        if o < pos:
            continue
        r = blip_payload(b, o)
        if r is None:
            continue
        if len(out) >= MAX_BLIPS:
            budget.note(rep, f"pictures extracted from {where}", MAX_BLIPS, kept="raw stream")
            break
        out.append(r)
        pos = o + 8 + r[0]["length"]
    return out


def walk_art(b: bytes, start: int, end: int, depth: int = 0, counter=None):
    """OfficeArt record tree between start and end: list of {type,name,inst,ver,offset,length,children?}."""
    counter = counter if counter is not None else [0]
    out, o = [], start
    while o + 8 <= end:
        ver, inst, t, ln = art_header(b, o)
        if t < 0xF000 or o + 8 + ln > end:
            break
        counter[0] += 1
        if counter[0] > MAX_ART_RECORDS:
            break
        rec = {"type": f"0x{t:04X}", "name": ART_NAMES.get(t), "inst": inst, "offset": o, "length": ln}
        if ver == 0xF and depth < budget.MAX_TREE_DEPTH:
            rec["children"] = walk_art(b, o + 8, o + 8 + ln, depth + 1, counter)
        out.append(rec)
        o += 8 + ln
    return out


def add_picture_children(blips: list, rep: Report, path: str, opts, label: str) -> list:
    """Convert extracted pictures as child reports; returns the image table rows."""
    from .containers import convert_child
    rows = []
    for i, (info, raw) in enumerate(blips):
        row = dict(info)
        if raw:
            child = convert_child(raw, f"{path}!/{label}/picture{i + 1}.{info['type']}", opts)
            row["child"] = len(rep.children)
            row["detected"] = child.format_id
            row["bytes"] = len(raw)
            rep.children.append(child)
        rows.append(row)
    return rows


# ------------------------------------------------------------------ embedded OLE objects

KIND_BY_STREAM = (("worddocument", "doc"), ("workbook", "xls"), ("book", "xls"), ("powerpoint document", "ppt"))


def storage_kind(st: "Streams") -> str | None:
    for n, k in KIND_BY_STREAM:
        if n in st.root:
            return k
    return None


def embedded_storages(st: "Streams", rep: Report, path: str, opts, storages: list) -> list:
    """Convert embedded OLE objects stored as sub-storages (Word ObjectPool/_N, Excel MBD*): Word/Excel/PowerPoint
    storages through the matching converter, Ole10Native packages unwrapped, OOXML "Package" streams and other
    "CONTENTS" streams as ordinary children. Returns rows for data.embedded_objects."""
    from .containers import _DEPTH, MAX_DEPTH, convert_child
    from ..registry import get
    rows = []
    for name, sp in storages:
        sub = st.sub(sp, rep)
        spath = "/".join(sp)
        row = {"storage": spath, "streams": sorted(e.name for e in sub.root.values())}
        comp = sub.get("\x01CompObj")
        if comp and len(comp) > 28:
            row["prog_id"] = compobj_progid(comp)
        kind = storage_kind(sub)
        if kind:
            d = _DEPTH.get()
            if d >= MAX_DEPTH or not budget.take_child():
                budget.note(rep, "embedded documents", "nesting/child budget", kept="raw streams")
                rows.append(row)
                continue
            tok = _DEPTH.set(d + 1)
            try:
                crep = Report(kind, get(kind).name)
                try:
                    get(kind).convert_streams(sub, f"{path}!/{spath}", opts, crep)
                except Exception as ex:  # noqa: BLE001 - the embedded document stays raw in the parent listing
                    rep.warn(f"embedded {kind} in {spath} not decoded: {type(ex).__name__}: {ex}")
                    rows.append(row)
                    continue
                crep.source = {"path": f"{path}!/{spath}", "name": name, "embedded_storage": spath}
                crep.stats.setdefault("converter", kind)
            finally:
                _DEPTH.reset(tok)
            row["child"] = len(rep.children)
            row["detected"] = kind
            rep.children.append(crep)
            st.delegated[spath] = row["child"]
        else:
            native = sub.get("\x01Ole10Native")
            pkg = sub.get("Package") or sub.get("CONTENTS") or sub.get("Contents")
            if native and len(native) > 4:
                from .rtf import ole1_package
                pk = ole1_package(native[4:])
                payload = pk.pop("_data", None)
                row["package"] = pk
                if payload:
                    sub.get("\x01Ole10Native", "Ole10Native package (payload converted as a child)")
                    c = convert_child(payload, f"{path}!/{spath}/{pk.get('label') or 'package.bin'}", opts)
                    row["child"], row["detected"] = len(rep.children), c.format_id
                    rep.children.append(c)
            elif pkg:
                c = convert_child(pkg, f"{path}!/{spath}/package", opts)
                row["child"], row["detected"] = len(rep.children), c.format_id
                rep.children.append(c)
            for k_, v_ in sub.used.items():
                st.used[k_] = v_
        rows.append(row)
    return rows


def compobj_progid(b: bytes) -> str | None:
    """CompObj stream: AnsiUserType, AnsiClipboardFormat, then the AnsiProgID (length-prefixed strings)."""
    try:
        p = 28
        for i in range(3):
            n = u32(b, p)
            if n > 4096:
                return None
            if i == 1 and n in (0xFFFFFFFF, 0xFFFFFFFE):
                p += 8
                continue
            val = b[p + 4:p + 4 + n].split(b"\0")[0].decode("latin-1")
            p += 4 + n
            if i == 2:
                return val or None
    except struct.error:
        return None
    return None
