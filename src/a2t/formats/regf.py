"""Windows registry hive (regf): NTUSER.DAT, SYSTEM, SOFTWARE, SAM, UsrClass.dat, Amcache.hve...

Base block (sequence numbers, timestamp, version, root cell, checksum verified), every hbin,
the key tree from the root nk cell (subkey lists lf/lh/li/ri, class names, timestamps, flags,
security cell offset) and every value (vk; REG_SZ/EXPAND_SZ/MULTI_SZ/DWORD/DWORD_BE/QWORD/LINK
decoded, everything else kept as raw bytes; big data "db" segments joined). Free (unallocated)
cells are kept as raw blobs (deleted keys/values live there). Stdlib only.
"""
from __future__ import annotations

import struct

from .. import budget
from ..cfb import filetime
from ..core import Blob, Report, partial_convert
from ..markdown import esc
from ..registry import register

TYPES = {0: "REG_NONE", 1: "REG_SZ", 2: "REG_EXPAND_SZ", 3: "REG_BINARY", 4: "REG_DWORD", 5: "REG_DWORD_BIG_ENDIAN",
         6: "REG_LINK", 7: "REG_MULTI_SZ", 8: "REG_RESOURCE_LIST", 9: "REG_FULL_RESOURCE_DESCRIPTOR",
         10: "REG_RESOURCE_REQUIREMENTS_LIST", 11: "REG_QWORD"}
MAX_KEYS = 500_000
MAX_VALUES = 2_000_000
MAX_FREE_BLOBS = 20000


class HiveError(ValueError):
    pass


def _utf16z(b: bytes) -> str:
    s = b.decode("utf-16-le", "replace")
    return s.split("\0", 1)[0] if "\0" in s else s


class Hive:
    def __init__(self, data: bytes, rep: Report):
        self.d, self.rep = data, rep
        self.keys = 0
        self.values = 0
        self.seen: set[int] = set()
        self.minor = 0

    def cell(self, off: int) -> bytes:
        p = 4096 + off
        if off < 0 or p + 4 > len(self.d):
            raise HiveError(f"cell offset 0x{off:x} outside the hive")
        sz, = struct.unpack_from("<i", self.d, p)
        if sz >= 0:
            raise HiveError(f"cell 0x{off:x} is not allocated (size {sz})")
        sz = -sz
        if sz < 4 or p + sz > len(self.d):
            raise HiveError(f"cell 0x{off:x} has bad size {sz}")
        return self.d[p + 4:p + sz]

    def subkey_offsets(self, off: int, depth: int = 0) -> list[int]:
        c = self.cell(off)
        sig, n = c[:2], struct.unpack_from("<H", c, 2)[0]
        if sig in (b"lf", b"lh"):
            n = min(n, (len(c) - 4) // 8)
            return [struct.unpack_from("<I", c, 4 + 8 * i)[0] for i in range(n)]
        if sig == b"li":
            n = min(n, (len(c) - 4) // 4)
            return [struct.unpack_from("<I", c, 4 + 4 * i)[0] for i in range(n)]
        if sig == b"ri" and depth < 4:
            out = []
            for i in range(min(n, (len(c) - 4) // 4)):
                out += self.subkey_offsets(struct.unpack_from("<I", c, 4 + 4 * i)[0], depth + 1)
            return out
        raise HiveError(f"unknown subkey list {sig!r} at 0x{off:x}")

    def value_data(self, size: int, off: int) -> bytes:
        if size & 0x80000000:  # resident in the offset field
            return struct.pack("<I", off)[:size & 0x7FFFFFFF]
        if size == 0:
            return b""
        c = self.cell(off)
        if c[:2] == b"db" and size > 16344 and self.minor >= 4:
            n, lst = struct.unpack_from("<HI", c, 2)
            segs = self.cell(lst)
            out = bytearray()
            for i in range(min(n, len(segs) // 4)):
                out += self.cell(struct.unpack_from("<I", segs, 4 * i)[0])[:16344]
            return bytes(out[:size])
        return c[:size]

    def value(self, off: int) -> dict:
        c = self.cell(off)
        if c[:2] != b"vk":
            raise HiveError(f"value cell 0x{off:x} has signature {c[:2]!r}")
        nlen, dsize, doff, typ, flags = struct.unpack_from("<HIIIH", c, 2)
        raw_name = c[20:20 + nlen]
        name = raw_name.decode("latin-1") if flags & 1 else raw_name.decode("utf-16-le", "replace")
        v = {"name": name or "(default)", "type": TYPES.get(typ, f"0x{typ:x}"), "cell": off}
        try:
            data = self.value_data(dsize, doff)
        except HiveError as e:
            v["error"] = str(e)
            return v
        v["size"] = len(data)
        try:
            if typ in (1, 2, 6):
                v["data"] = _utf16z(data)
            elif typ == 7:
                v["data"] = [s for s in data.decode("utf-16-le", "replace").split("\0") if s]
            elif typ == 4 and len(data) >= 4:
                v["data"] = struct.unpack_from("<I", data)[0]
            elif typ == 5 and len(data) >= 4:
                v["data"] = struct.unpack_from(">I", data)[0]
            elif typ == 11 and len(data) >= 8:
                v["data"] = struct.unpack_from("<Q", data)[0]
            else:
                v["data"] = Blob(data, None, name or "(default)")
        except struct.error:
            v["data"] = Blob(data, None, name)
        return v

    def key(self, off: int, depth: int = 0) -> dict:
        if off in self.seen:
            return {"cell": off, "error": "cycle: key already visited"}
        self.seen.add(off)
        c = self.cell(off)
        if c[:2] != b"nk":
            raise HiveError(f"key cell 0x{off:x} has signature {c[:2]!r}")
        flags, ts = struct.unpack_from("<HQ", c, 2)
        parent, nsub, nvol, sub_off, vol_off, nval, val_off, sec, cls_off = struct.unpack_from("<9I", c, 16)
        nlen, clen = struct.unpack_from("<HH", c, 72)
        raw = c[76:76 + nlen]
        name = raw.decode("latin-1") if flags & 0x20 else raw.decode("utf-16-le", "replace")
        self.keys += 1
        k = {"name": name, "last_written": filetime(ts), "flags": flags, "cell": off, "security_cell": sec}
        if clen and cls_off != 0xFFFFFFFF:
            try:
                k["class_name"] = self.cell(cls_off)[:clen].decode("utf-16-le", "replace")
            except HiveError as e:
                k["class_error"] = str(e)
        vals = []
        if nval and val_off != 0xFFFFFFFF:
            try:
                vl = self.cell(val_off)
                for i in range(min(nval, len(vl) // 4)):
                    if self.values >= MAX_VALUES:
                        budget.note(self.rep, "registry values decoded", MAX_VALUES, kept="raw hive bytes")
                        break
                    self.values += 1
                    try:
                        vals.append(self.value(struct.unpack_from("<I", vl, 4 * i)[0]))
                    except (HiveError, struct.error) as e:
                        vals.append({"error": str(e)})
            except HiveError as e:
                k["values_error"] = str(e)
        if vals:
            k["values"] = vals
        subs = []
        if nsub and sub_off != 0xFFFFFFFF:
            if depth >= budget.MAX_TREE_DEPTH:
                budget.note(self.rep, "registry key depth", budget.MAX_TREE_DEPTH)
            else:
                try:
                    for so in self.subkey_offsets(sub_off):
                        if self.keys >= MAX_KEYS:
                            budget.note(self.rep, "registry keys decoded", MAX_KEYS, kept="raw hive bytes")
                            break
                        try:
                            subs.append(self.key(so, depth + 1))
                        except (HiveError, struct.error) as e:
                            subs.append({"cell": so, "error": str(e)})
                except (HiveError, struct.error) as e:
                    k["subkeys_error"] = str(e)
        if subs:
            k["subkeys"] = subs
        k["subkey_count"], k["value_count"] = nsub, nval
        return k


def _md_tree(k: dict, path: str, out: list, limit: int = 20000):
    if len(out) >= limit:
        return
    p = f"{path}\\{k.get('name', '?')}" if path else k.get("name", "?")
    out.append(f"- **{esc(p)}** ({k.get('last_written')})" + (f" — error: {esc(k['error'])}" if "error" in k else ""))
    for v in k.get("values", []):
        d = v.get("data")
        if isinstance(d, Blob):
            d = d.data[:32].hex() + ("…" if len(d.data) > 32 else "")
        out.append(f"  - {esc(v.get('name'))} [{v.get('type')}] = {esc(str(d)[:300])}")
    for s in k.get("subkeys", []):
        _md_tree(s, p, out, limit)


@register
class RegfConverter:
    id = "regf"
    name = "Windows registry hive"
    extensions = (".hve", ".dat", ".hiv")
    description = "regf base block, hbins, full key/value tree (all value types), free cells kept raw."

    def sniff(self, head, path):
        return 0.97 if head[:4] == b"regf" and len(head) >= 512 else 0.0

    @partial_convert
    def convert(self, rep, data, path, opts):
        if len(data) < 512 or data[:4] != b"regf":
            raise HiveError("not a regf hive")
        s1, s2, ts, major, minor, ftype, fmt, root, hbsize, clus = struct.unpack_from("<IIQIIIIIII", data, 4)
        fname = _utf16z(data[48:112])
        x = 0
        for i in range(127):
            x ^= struct.unpack_from("<I", data, 4 * i)[0]
        stored, = struct.unpack_from("<I", data, 508)
        x = 1 if x == 0 else (0xFFFFFFFE if x == 0xFFFFFFFF else x)
        header = {"sequence_primary": s1, "sequence_secondary": s2, "last_written": filetime(ts),
                  "version": f"{major}.{minor}", "file_type": ftype, "file_format": fmt, "root_cell": root,
                  "hive_bins_size": hbsize, "clustering_factor": clus, "embedded_filename": fname,
                  "checksum": stored, "checksum_ok": stored == x, "dirty": s1 != s2}
        if s1 != s2:
            rep.warn("sequence numbers differ: hive was not cleanly written (transaction logs may hold newer data)")
        if stored != x:
            rep.warn("base block checksum mismatch")
        h = Hive(data, rep)
        h.minor = minor
        # hbins + free cells
        hbins, free, free_bytes = [], 0, 0
        pos = 4096
        while pos + 32 <= len(data) and data[pos:pos + 4] == b"hbin":
            off, size = struct.unpack_from("<II", data, pos + 4)
            if size < 32 or size % 4096:
                rep.warn(f"hbin at 0x{pos:x} has bad size {size}")
                break
            hbins.append({"file_offset": pos, "offset": off, "size": size, "timestamp": filetime(struct.unpack_from("<Q", data, pos + 20)[0])})
            c = pos + 32
            end = min(pos + size, len(data))
            while c + 4 <= end:
                csz, = struct.unpack_from("<i", data, c)
                if csz == 0:
                    break
                if csz > 0:
                    free += 1
                    free_bytes += csz
                    if free <= MAX_FREE_BLOBS and data[c + 4:c + csz].strip(b"\0"):
                        rep.unparsed.append(Blob(data[c:c + csz], c, f"free cell (hive offset 0x{c - 4096:x})"))
                c += abs(csz)
            pos += size
        if pos < len(data):
            rep.unparsed.append(Blob(data[pos:], pos, "data after the last hbin"))
        try:
            tree = h.key(root)
        except (HiveError, struct.error) as e:
            tree = {"error": str(e)}
            rep.errors.append({"converter": self.id, "error": f"root key: {e}"})
        rep.data = {"base_block": header, "hbins": hbins, "root": tree}
        rep.summary = {"root_key": tree.get("name"), "embedded_filename": fname, "version": header["version"],
                       "last_written": header["last_written"], "keys": h.keys, "values": h.values, "hbins": len(hbins),
                       "free_cells": free, "free_bytes": free_bytes, "checksum_ok": header["checksum_ok"]}
        lines: list[str] = []
        _md_tree(tree, "", lines)
        rep.markdown_sections.append(("Keys and values", "\n".join(lines)))
