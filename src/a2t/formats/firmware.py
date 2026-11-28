"""Archive / firmware pieces met inside unknown binaries (and as files): cpio (newc / crc / odc / old binary),
Microsoft Cabinet (.cab; stored + MSZIP + LZX folders decompressed, Quantum listed), flattened device tree
(.dtb / .dtbo: header, memory reservations, node tree with decoded properties, DTS text) and SquashFS 4
images (superblock here; tables, file tree and file data in a2t.formats.squashfs_fs). Stdlib only. The ``*_walk`` / ``*_length``
helpers are shared with the binary carver (a2t.formats.binscan)."""
from __future__ import annotations

import struct
import time
import zlib

from .. import budget
from ..core import Blob, Report
from ..markdown import table
from ..registry import register
from .containers import convert_child

MAX_MEMBERS = 20000
MAX_DT_NODES = 50000
MAX_DT_DEPTH = 64


class FwError(ValueError):
    pass


def _utc(t):
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else None
    except (OverflowError, OSError, ValueError):
        return None


# ---------------------------------------------------------------- cpio

FILE_TYPES = {0o140000: "socket", 0o120000: "symlink", 0o100000: "file", 0o060000: "block device", 0o040000: "directory",
              0o020000: "char device", 0o010000: "fifo"}


def cpio_walk(d: bytes, o: int = 0, max_members: int = MAX_MEMBERS):
    """-> (members, end offset, variant, trailer_found). Raises FwError when the first header is invalid."""
    members = []
    p = o
    variant = None
    trailer = False
    while p < len(d) and len(members) < max_members:
        m6 = d[p:p + 6]
        if m6 in (b"070701", b"070702"):
            h = d[p:p + 110]
            if len(h) < 110:
                break
            try:
                f = [int(h[6 + 8 * i:14 + 8 * i], 16) for i in range(13)]
            except ValueError:
                break
            ino, mode, uid, gid, nlink, mtime, size, dmaj, dmin, rmaj, rmin, nsz, chk = f
            name_at = p + 110
            data_at = (name_at + nsz + 3) & ~3 if (name_at + nsz - o) % 4 else name_at + nsz
            data_at = o + ((data_at - o + 3) & ~3)
            nxt = o + ((data_at + size - o + 3) & ~3)
            m = {"ino": ino, "mode": mode, "uid": uid, "gid": gid, "nlink": nlink, "mtime": mtime, "size": size,
                 "dev": f"{dmaj}:{dmin}", "rdev": f"{rmaj}:{rmin}"}
            if m6 == b"070702":
                m["check"] = chk
            v = "newc" if m6 == b"070701" else "crc"
        elif m6 == b"070707":
            h = d[p:p + 76]
            if len(h) < 76:
                break
            try:
                dev, ino, mode, uid, gid, nlink, rdev = (int(h[6 + 6 * i:12 + 6 * i], 8) for i in range(7))
                mtime, nsz, size = int(h[48:59], 8), int(h[59:65], 8), int(h[65:76], 8)
            except ValueError:
                break
            name_at = p + 76
            data_at = name_at + nsz
            nxt = data_at + size
            m = {"ino": ino, "mode": mode, "uid": uid, "gid": gid, "nlink": nlink, "mtime": mtime, "size": size,
                 "dev": dev, "rdev": rdev}
            v = "odc"
        elif m6[:2] in (b"\xc7\x71", b"\x71\xc7"):
            e = "<" if m6[:2] == b"\xc7\x71" else ">"
            if p + 26 > len(d):
                break
            f = struct.unpack_from(e + "13H", d, p)
            dev, ino, mode, uid, gid, nlink, rdev = f[1:8]
            mtime, nsz, size = (f[8] << 16) | f[9], f[10], (f[11] << 16) | f[12]
            name_at = p + 26
            data_at = name_at + nsz + (nsz & 1)
            nxt = data_at + size + (size & 1)
            m = {"ino": ino, "mode": mode, "uid": uid, "gid": gid, "nlink": nlink, "mtime": mtime, "size": size,
                 "dev": dev, "rdev": rdev}
            v = "binary (little-endian)" if e == "<" else "binary (big-endian)"
        else:
            break
        if not members:
            variant = v
        if nsz == 0 or nsz > 4096 or name_at + nsz > len(d):
            if not members:
                raise FwError("bad cpio name size")
            break
        name = d[name_at:name_at + nsz].split(b"\0")[0].decode("utf-8", "replace")
        if data_at + size > len(d):
            m["problem"] = f"data runs past the end ({len(d) - data_at} of {size} bytes)"
        m.update(name=name, header_offset=p, data_offset=data_at, type=FILE_TYPES.get(mode & 0o170000, oct(mode & 0o170000)),
                 permissions=oct(mode & 0o7777))
        members.append(m)
        p = min(nxt, len(d))
        if name == "TRAILER!!!":
            trailer = True
            break
    if not members:
        raise FwError("no cpio header")
    return members, p, variant, trailer


@register
class CpioConverter:
    id = "cpio"
    name = "cpio archive"
    extensions = (".cpio", ".cpgz")
    description = ("cpio newc / crc / odc / old-binary headers for every member (mode, type, owner, mtime, inode, devices, "
                   "crc check), symlink targets, converted child per regular file, data after TRAILER!!! kept raw.")

    def sniff(self, head, path):
        if head[:6] in (b"070701", b"070702", b"070707"):
            return 0.9
        if head[:2] in (b"\xc7\x71", b"\x71\xc7") and path.lower().endswith(".cpio"):
            return 0.8
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            members, end, variant, trailer = cpio_walk(data)
        except FwError as ex:
            rep.errors.append({"converter": self.id, "error": str(ex)})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        out = []
        for m in members:
            if m["name"] == "TRAILER!!!":
                continue
            body = data[m["data_offset"]:m["data_offset"] + m["size"]]
            r = {k: m[k] for k in ("name", "type", "permissions", "size", "uid", "gid", "nlink", "ino", "dev", "rdev",
                                   "header_offset") if k in m}
            r["mtime"] = m["mtime"]
            r["mtime_utc"] = _utc(m["mtime"])
            if "check" in m:
                r["check"] = m["check"]
                if m["type"] == "file":
                    r["check_ok"] = (sum(body) & 0xFFFFFFFF) == m["check"]
                    if not r["check_ok"]:
                        rep.warn(f"cpio crc mismatch for {m['name']}")
            if m.get("problem"):
                r["problem"] = m["problem"]
                rep.warn(f"{m['name']}: {m['problem']}")
            if m["type"] == "symlink":
                r["link_target"] = body.decode("utf-8", "replace")
            elif m["type"] == "file" and m["size"]:
                r["child"] = len(rep.children)
                ch = convert_child(body, f"{path}!/{m['name']}", opts)
                r["detected"] = ch.format_id
                rep.children.append(ch)
            elif m["size"]:
                rep.unparsed.append(Blob(body, m["data_offset"], f"data of {m['type']} {m['name']}"))
            out.append(r)
        if not trailer:
            rep.warn("no TRAILER!!! entry (archive truncated or damaged)")
        rep.data = {"variant": variant, "members": out, "trailer": trailer, "archive_length": end}
        if end < len(data):
            tail = data[end:]
            rep.data["after_trailer"] = "zero padding" if not tail.strip(b"\0") else "data"
            if tail.strip(b"\0"):
                rep.unparsed.append(Blob(tail, end, "bytes after the cpio trailer"))
        rep.summary = {"kind": f"cpio ({variant})", "members": len(out), "files": sum(1 for m in out if m["type"] == "file"),
                       "directories": sum(1 for m in out if m["type"] == "directory"), "total_bytes": sum(m["size"] for m in out)}
        rep.markdown_sections.append(("Members", table([{k: m.get(k) for k in ("name", "type", "permissions", "size", "mtime_utc",
                                                                                  "link_target", "detected") if k in m} for m in out], opts)))
        return rep


# ---------------------------------------------------------------- Microsoft Cabinet

CAB_COMP = {0: "none", 1: "MSZIP", 2: "Quantum", 3: "LZX"}


def _cab_str(d, p):
    e = d.index(b"\0", p)
    return d[p:e], e + 1


def cab_header(d: bytes, o: int = 0):
    if d[o:o + 4] != b"MSCF" or len(d) < o + 36:
        raise FwError("not a cabinet")
    r1, cb, r2, coff, r3, vmin, vmaj, nfold, nfile, flags, setid, icab = struct.unpack_from("<IIIIIBBHHHHH", d, o + 4)
    if r1 or vmaj != 1 or cb < 36 or not nfold or coff < 36 or coff >= cb:
        raise FwError("bad cabinet header")
    return {"cbCabinet": cb, "coffFiles": coff, "version": f"{vmaj}.{vmin}", "folders": nfold, "files": nfile, "flags": flags,
            "setID": setid, "iCabinet": icab}


def _dos_dt(dd, tt):
    try:
        return f"{1980 + (dd >> 9):04d}-{(dd >> 5) & 15:02d}-{dd & 31:02d}T{tt >> 11:02d}:{(tt >> 5) & 63:02d}:{(tt & 31) * 2:02d}"
    except Exception:
        return None


def cab_parse(d: bytes):
    h = cab_header(d)
    p = 36
    cfh = cff = cfd = 0
    if h["flags"] & 4:
        cfh, cff, cfd = struct.unpack_from("<HBB", d, p)
        p += 4
        h["reserve"] = {"header": cfh, "folder": cff, "data": cfd}
        if cfh:
            h["header_reserve_hex"] = d[p:p + cfh].hex()
        p += cfh
    if h["flags"] & 1:
        a, p = _cab_str(d, p)
        b, p = _cab_str(d, p)
        h["previous_cabinet"], h["previous_disk"] = a.decode("latin-1"), b.decode("latin-1")
    if h["flags"] & 2:
        a, p = _cab_str(d, p)
        b, p = _cab_str(d, p)
        h["next_cabinet"], h["next_disk"] = a.decode("latin-1"), b.decode("latin-1")
    folders = []
    for i in range(h["folders"]):
        start, ndata, comp = struct.unpack_from("<IHH", d, p)
        p += 8 + cff
        t = comp & 0xF
        f = {"index": i, "data_offset": start, "data_blocks": ndata, "compression": CAB_COMP.get(t, t)}
        if t == 2:
            f["quantum_level"], f["quantum_window_bits"] = (comp >> 4) & 0xF, (comp >> 8) & 0x1F
        elif t == 3:
            f["lzx_window_bits"] = (comp >> 8) & 0x1F
        folders.append(f)
    p = h["coffFiles"]
    files = []
    for _ in range(min(h["files"], MAX_MEMBERS)):
        size, ufs, ifold, dd, tt, att = struct.unpack_from("<IIHHHH", d, p)
        nm, p = _cab_str(d, p + 16)
        name = nm.decode("utf-8" if att & 0x80 else "cp437", "replace")
        files.append({"name": name, "size": size, "folder": ifold, "folder_offset": ufs, "datetime": _dos_dt(dd, tt),
                      "attributes": [n for b, n in ((1, "readonly"), (2, "hidden"), (4, "system"), (0x20, "archive"),
                                                    (0x40, "exec"), (0x80, "utf8_name")) if att & b]})
    return h, folders, files, cfd


def cab_checksum(b: bytes, seed: int = 0) -> int:
    """CFDATA checksum (MS-CAB): XOR of little-endian 32-bit words; the 1-3 tail bytes are packed first-byte-highest."""
    import array
    import functools
    import operator
    n4 = len(b) & ~3
    a = array.array("I", b[:n4])
    if array.array("I", b"\x01\0\0\0")[0] != 1:
        a.byteswap()
    c = functools.reduce(operator.xor, a, seed)
    ul = 0
    for x in b[n4:]:
        ul = (ul << 8) | x
    return c ^ ul


def cab_verify_checksums(d: bytes, f: dict, cfd: int) -> dict:
    """Check every CFDATA checksum of a folder -> {"verified", "mismatched", "absent", "first_bad"}."""
    p = f["data_offset"]
    res = {"verified": 0, "mismatched": 0, "absent": 0}
    for i in range(f["data_blocks"]):
        if p + 8 > len(d):
            break
        csum, cb, ucb = struct.unpack_from("<IHH", d, p)
        blk = d[p + 8 + cfd:p + 8 + cfd + cb]
        if len(blk) < cb:
            break
        if not csum:
            res["absent"] += 1
        elif cab_checksum(d[p + 4:p + 8], cab_checksum(blk)) == csum:
            res["verified"] += 1
        else:
            res["mismatched"] += 1
            res.setdefault("first_bad", i)
        p += 8 + cfd + cb
    return res


def cab_folder_data(d: bytes, f: dict, cfd: int, max_out: int):
    """Decompress a stored / MSZIP / LZX folder -> bytes (raises FwError)."""
    p = f["data_offset"]
    if f["compression"] == "LZX":
        return _cab_lzx(d, f, cfd, max_out)
    out = bytearray()
    window = b""
    for i in range(f["data_blocks"]):
        csum, cb, ucb = struct.unpack_from("<IHH", d, p)
        p += 8 + cfd
        blk = d[p:p + cb]
        p += cb
        if len(blk) < cb:
            raise FwError(f"data block {i} truncated")
        if f["compression"] == "none":
            out += blk
        elif f["compression"] == "MSZIP":
            if blk[:2] != b"CK":
                raise FwError(f"MSZIP block {i} without CK signature")
            dec = zlib.decompressobj(-15, zdict=window) if window else zlib.decompressobj(-15)
            try:
                piece = dec.decompress(blk[2:], ucb + 1)
            except zlib.error as ex:
                raise FwError(f"MSZIP block {i}: {ex}")
            if len(piece) != ucb:
                raise FwError(f"MSZIP block {i}: {len(piece)} bytes, header says {ucb}")
            out += piece
            window = bytes(out[-32768:])
        else:
            raise FwError(f"{f['compression']} not decoded")
        if len(out) > max_out:
            raise FwError("folder larger than the decompression budget")
    return bytes(out)


def _cab_lzx(d: bytes, f: dict, cfd: int, max_out: int):
    """LZX folder: the bitstream runs on across CFDATA blocks; each block's uncompressed size adds to the output."""
    from .. import lzx
    p = f["data_offset"]
    parts, total = [], 0
    for i in range(f["data_blocks"]):
        if p + 8 > len(d):
            raise FwError(f"data block {i} header truncated")
        csum, cb, ucb = struct.unpack_from("<IHH", d, p)
        p += 8 + cfd
        blk = d[p:p + cb]
        p += cb
        if len(blk) < cb:
            raise FwError(f"data block {i} truncated")
        if ucb > 32768:
            raise FwError(f"data block {i} claims {ucb} uncompressed bytes (max 32768)")
        parts.append(blk)
        total += ucb
    if total > max_out:
        raise FwError("folder larger than the decompression budget")
    try:
        return lzx.decompress(b"".join(parts), total, f.get("lzx_window_bits", 0))
    except lzx.LzxError as ex:
        raise FwError(f"LZX: {ex}")


@register
class CabConverter:
    id = "cab"
    name = "Microsoft Cabinet"
    extensions = (".cab",)
    description = ("Cabinet header (size, version, set, chained cabinets, reserves), folders (compression, data blocks), files "
                   "(name, size, DOS time, attributes), data block checksums verified; stored, MSZIP and LZX (clean-room decoder) "
                   "folders decompressed -> "
                   "converted child per file (Quantum listed, data kept raw).")

    def sniff(self, head, path):
        try:
            cab_header(head)
            return 0.95
        except (FwError, struct.error):
            return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            h, folders, files, cfd = cab_parse(data)
        except (FwError, struct.error, ValueError) as ex:
            rep.errors.append({"converter": self.id, "error": f"bad cabinet: {ex}"})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        cache = {}
        kept_raw = False
        for f in folders:
            try:
                f["checksums"] = cab_verify_checksums(data, f, cfd)
                if f["checksums"]["mismatched"]:
                    rep.warn(f"folder {f['index']}: {f['checksums']['mismatched']} data block checksum mismatch(es), "
                             f"first in block {f['checksums']['first_bad']}")
            except struct.error:
                pass
            try:
                cache[f["index"]] = cab_folder_data(data, f, cfd, budget.inflate_cap())
                budget.charge(len(cache[f["index"]]))
                f["uncompressed_bytes"] = len(cache[f["index"]])
            except (FwError, struct.error) as ex:
                f["problem"] = str(ex)
                kept_raw = True
        for fi in files:
            body = cache.get(fi["folder"])
            if body is None:
                continue
            piece = body[fi["folder_offset"]:fi["folder_offset"] + fi["size"]]
            if len(piece) != fi["size"]:
                fi["problem"] = "outside the folder data"
                continue
            fi["child"] = len(rep.children)
            ch = convert_child(piece, f"{path}!/{fi['name'].replace(chr(92), '/')}", opts)
            fi["detected"] = ch.format_id
            rep.children.append(ch)
        if kept_raw or any(f.get("problem") for f in files):
            rep.unparsed.append(Blob(data, 0, "cabinet (some folders not decompressed)"))
            for f in folders:
                if f.get("problem"):
                    rep.warn(f"folder {f['index']} ({f['compression']}): {f['problem']}")
        if h["cbCabinet"] < len(data) and data[h["cbCabinet"]:].strip(b"\0"):
            rep.unparsed.append(Blob(data[h["cbCabinet"]:], h["cbCabinet"], "bytes after the cabinet"))
        rep.data = {"header": h, "folders": folders, "files": files}
        rep.summary = {"kind": "Microsoft Cabinet", "files": len(files), "folders": len(folders),
                       "compression": sorted({str(f["compression"]) for f in folders}),
                       "total_bytes": sum(f["size"] for f in files)}
        rep.markdown_sections.append(("Files", table([{k: f.get(k) for k in ("name", "size", "datetime", "folder", "detected", "problem")
                                                       if k in f} for f in files], opts)))
        return rep


# ---------------------------------------------------------------- flattened device tree

def dtb_header(d: bytes, o: int = 0):
    if d[o:o + 4] != b"\xd0\x0d\xfe\xed" or len(d) < o + 40:
        raise FwError("not a device tree blob")
    f = struct.unpack_from(">9I", d, o + 4)
    h = dict(zip(("totalsize", "off_dt_struct", "off_dt_strings", "off_mem_rsvmap", "version", "last_comp_version",
                  "boot_cpuid_phys", "size_dt_strings", "size_dt_struct"), f))
    ts = h["totalsize"]
    if not (40 <= ts) or h["version"] > 64 or h["last_comp_version"] > h["version"] or h["version"] < 1:
        raise FwError("bad device tree header")
    for k in ("off_dt_struct", "off_dt_strings", "off_mem_rsvmap"):
        if h[k] > ts or h[k] < 28 or (h[k] == ts and k != "off_dt_strings"):  # an empty strings block may sit at the end
            raise FwError(f"{k} outside the blob")
    if h["version"] >= 17 and (h["off_dt_struct"] + h["size_dt_struct"] > ts or h["off_dt_strings"] + h["size_dt_strings"] > ts):
        raise FwError("blocks outside the blob")
    return h


def _dt_value(v: bytes):
    if not v:
        return True
    if v[-1] == 0 and all(32 <= c < 127 for c in v[:-1].replace(b"\0", b"")) and b"\0\0" not in v and v[0] != 0:
        parts = v[:-1].split(b"\0")
        s = [x.decode("ascii") for x in parts]
        return s[0] if len(s) == 1 else s
    if len(v) % 4 == 0:
        return ["0x%x" % x for x in struct.unpack(f">{len(v) // 4}I", v)]
    return {"bytes": v.hex()}


def dtb_parse(d: bytes):
    h = dtb_header(d)
    rsv = []
    p = h["off_mem_rsvmap"]
    while p + 16 <= len(d) and len(rsv) < 1024:
        a, s = struct.unpack_from(">QQ", d, p)
        p += 16
        if not a and not s:
            break
        rsv.append({"address": hex(a), "size": hex(s)})
    sp, ss = h["off_dt_struct"], h["off_dt_strings"]
    send = ss + (h["size_dt_strings"] if h["version"] >= 3 else len(d) - ss)

    def sname(off):
        q = ss + off
        if q >= send:
            return f"<bad name offset {off}>"
        e = d.find(b"\0", q, send)
        return d[q:e if e >= 0 else send].decode("latin-1")
    root = None
    stack = []
    nodes = 0
    p = sp
    end = sp + h["size_dt_struct"] if h["version"] >= 17 else len(d)
    problems = []
    while p + 4 <= end:
        tok = struct.unpack_from(">I", d, p)[0]
        p += 4
        if tok == 1:
            e = d.find(b"\0", p, end)
            if e < 0:
                problems.append("unterminated node name")
                break
            n = {"name": d[p:e].decode("latin-1") or "/", "properties": {}, "children": []}
            p = (e + 4) & ~3
            nodes += 1
            if nodes > MAX_DT_NODES or len(stack) > MAX_DT_DEPTH:
                problems.append("node budget / depth exceeded")
                break
            if stack:
                stack[-1]["children"].append(n)
            elif root is None:
                root = n
            else:
                problems.append("second root node")
                break
            stack.append(n)
        elif tok == 2:
            if not stack:
                problems.append("END_NODE without node")
                break
            stack.pop()
        elif tok == 3:
            ln, no = struct.unpack_from(">II", d, p)
            p += 8
            v = d[p:p + ln]
            p = (p + ln + 3) & ~3
            if not stack:
                problems.append("property outside a node")
                break
            stack[-1]["properties"][sname(no)] = _dt_value(v)
        elif tok == 4:
            continue
        elif tok == 9:
            break
        else:
            problems.append(f"unknown token {tok:#x} at {p - 4}")
            break
    if stack:
        problems.append("unclosed nodes")
    return h, rsv, root, nodes, problems


def _dts(n, ind=0):
    pad = "\t" * ind
    out = [f"{pad}{n['name']} {{"]
    for k, v in n["properties"].items():
        if v is True:
            out.append(f"{pad}\t{k};")
        elif isinstance(v, str):
            out.append(f'{pad}\t{k} = "{v}";')
        elif isinstance(v, list) and v and str(v[0]).startswith("0x"):
            out.append(f"{pad}\t{k} = <{' '.join(v)}>;")
        elif isinstance(v, list):
            out.append(f"{pad}\t{k} = " + ", ".join(f'"{x}"' for x in v) + ";")
        else:
            b = v["bytes"]
            out.append(f"{pad}\t{k} = [{' '.join(b[i:i + 2] for i in range(0, len(b), 2))}];")
    for c in n["children"]:
        out.extend(_dts(c, ind + 1))
    out.append(f"{pad}}};")
    return out


@register
class DtbConverter:
    id = "dtb"
    name = "Flattened device tree (DTB)"
    extensions = (".dtb", ".dtbo")
    description = "FDT header, memory reservation map, full node tree with decoded properties (strings / cells / bytes) and DTS text."

    def sniff(self, head, path):
        return 0.95 if head[:4] == b"\xd0\x0d\xfe\xed" else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            h, rsv, root, nodes, problems = dtb_parse(data)
        except (FwError, struct.error) as ex:
            rep.errors.append({"converter": self.id, "error": str(ex)})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        for pr in problems:
            rep.warn(pr)
        dts = "/dts-v1/;\n" + "".join(f"/memreserve/ {r['address']} {r['size']};\n" for r in rsv) + (
            "\n".join(_dts(root)) if root else "")
        rep.data = {"header": h, "memory_reservations": rsv, "tree": root, "dts": dts}
        props = (root or {}).get("properties", {})
        rep.summary = {"kind": "device tree" + (" overlay" if root and any(c["name"] == "__fixups__" for c in root["children"]) else ""),
                       "version": h["version"], "nodes": nodes, "model": props.get("model"), "compatible": props.get("compatible")}
        if h["totalsize"] < len(data):
            tail = data[h["totalsize"]:]
            if tail.strip(b"\0"):
                rep.unparsed.append(Blob(tail, h["totalsize"], "bytes after the device tree"))
        rep.markdown_sections.append(("Device tree source", "```dts\n" + dts[:200000] + "\n```"))
        return rep


# ---------------------------------------------------------------- SquashFS superblock

SQ_COMP = {1: "gzip", 2: "lzma", 3: "lzo", 4: "xz", 5: "lz4", 6: "zstd"}
SQ_FLAGS = [(1, "uncompressed inodes"), (2, "uncompressed data"), (4, "check"), (8, "uncompressed fragments"),
            (0x10, "no fragments"), (0x20, "always fragments"), (0x40, "duplicates"), (0x80, "exportable"),
            (0x100, "uncompressed xattrs"), (0x200, "no xattrs"), (0x400, "compressor options"), (0x800, "uncompressed ids")]


def squashfs_super(d: bytes, o: int = 0):
    m = d[o:o + 4]
    if m not in (b"hsqs", b"sqsh") or len(d) < o + 96:
        raise FwError("not a SquashFS superblock")
    e = "<" if m == b"hsqs" else ">"
    major, minor = struct.unpack_from(e + "HH", d, o + 28)
    if major != 4:
        # v1-3: only the common fields (bytes_used is a u32 at 8 in v3: [inodes u32][bytes_used_2 u32]... -> s_major 28)
        raise FwError(f"SquashFS {major}.{minor} (only 4.x decoded)")
    inodes, mk, bs, frags, comp, blog, flags, nids = struct.unpack_from(e + "IIIIHHHH", d, o + 4)
    root, used, idt, xat, inot, dirt, fragt, expt = struct.unpack_from(e + "8Q", d, o + 32)
    if bs != 1 << blog or not 12 <= blog <= 20 or comp not in SQ_COMP or used < 96:
        raise FwError("bad SquashFS 4 superblock")
    nope = 0xFFFFFFFFFFFFFFFF
    for v in (idt, inot, dirt):
        if v >= used:
            raise FwError("table offsets outside bytes_used")
    return {"endianness": "little" if e == "<" else "big", "version": f"{major}.{minor}", "inodes": inodes,
            "mkfs_time": mk, "mkfs_time_utc": _utc(mk), "block_size": bs, "fragments": frags,
            "compression": SQ_COMP[comp], "flags": [n for b, n in SQ_FLAGS if flags & b], "ids": nids,
            "root_inode": {"block": root >> 16, "offset": root & 0xFFFF}, "bytes_used": used,
            "tables": {"id": idt, "xattr_id": None if xat == nope else xat, "inode": inot, "directory": dirt,
                       "fragment": None if fragt == nope else fragt, "export": None if expt == nope else expt}}


@register
class SquashfsConverter:
    id = "squashfs"
    name = "SquashFS image"
    extensions = (".squashfs", ".sqsh", ".sfs", ".snap")
    description = ("SquashFS 4.x: superblock, compressor options, id / fragment / export / xattr tables, full file tree (path, "
                   "mode, uid/gid, mtime, size, symlink target, device numbers, xattrs, hard links) from the inode + directory "
                   "tables, file data (blocks, sparse blocks, fragments) converted as children; gzip / xz / lzma / lz4 / zstd / "
                   "lzo decoded.")

    def sniff(self, head, path):
        try:
            squashfs_super(head)
            return 0.95
        except (FwError, struct.error):
            return 0.0

    def convert(self, data, path, opts) -> Report:
        from .squashfs_fs import Sqfs, MODE_BITS, mode_string
        rep = Report(self.id, self.name)
        try:
            sb = squashfs_super(data)
        except (FwError, struct.error) as ex:
            rep.errors.append({"converter": self.id, "error": str(ex)})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        used = min(sb["bytes_used"], len(data))
        if sb["bytes_used"] > len(data):
            rep.warn(f"image truncated: bytes_used {sb['bytes_used']}, file {len(data)}")
        e = "<" if sb["endianness"] == "little" else ">"
        flags = struct.unpack_from(e + "H", data, 24)[0]
        fs = Sqfs(data, sb, 0, flags)
        tables = {}
        fs.load_tables(tables)
        try:
            nodes = fs.walk()
        except RecursionError as ex:  # pragma: no cover - walk is iterative
            fs.problem(f"tree walk: {ex}")
            nodes = []
        tree = []
        by_inode = {}
        extracted = failed = 0
        for n in nodes:
            kind = n["kind"]
            r = {"path": n["path"], "type": kind}
            if "perm" in n:
                r["mode"] = oct(MODE_BITS.get(kind, 0) | n["perm"])
                r["mode_string"] = mode_string(kind, n["perm"])
                r["uid"], r["gid"] = fs.id_of(n["uid_index"]), fs.id_of(n["gid_index"])
                if r["uid"] is None or r["gid"] is None:
                    r["id_problem"] = f"uid/gid index {n['uid_index']}/{n['gid_index']} outside the id table ({len(fs.ids)})"
                r["mtime"] = n["mtime"]
                r["mtime_utc"] = _utc(n["mtime"])
                r["nlink"] = n.get("nlink")
            r["inode"] = n.get("inode")
            r["inode_type"] = (("extended " if n.get("extended") else "basic ") + kind) if "perm" in n else None
            if kind == "file" and "size" in n:
                r["size"] = n["size"]
                r["blocks"] = len(n["block_sizes"])
                if n["frag"] != 0xFFFFFFFF:
                    r["fragment"] = {"index": n["frag"], "offset": n["frag_offset"]}
                if n.get("sparse"):
                    r["sparse_bytes"] = n["sparse"]
                sparse_blocks = sum(1 for b in n["block_sizes"] if not b & 0xFFFFFF)
                if sparse_blocks:
                    r["sparse_blocks"] = sparse_blocks
            elif kind == "directory" and "dir_size" in n:
                r["size"] = n["dir_size"]
                if n.get("dir_index"):
                    r["directory_index_entries"] = len(n["dir_index"])
            elif kind == "symlink" and "target" in n:
                r["size"] = len(n["target"].encode())
                r["link_target"] = n["target"]
            elif "major" in n:
                r["device"] = {"major": n["major"], "minor": n["minor"]}
            elif kind in ("fifo", "socket") and "perm" in n:
                r["size"] = 0
            if "xattr_index" in n:
                x = fs.xattrs(n["xattr_index"])
                if x is not None:
                    r["xattrs"] = x
            if n.get("problem"):
                r["problem"] = n["problem"]
            if kind == "file" and "size" in n:
                first = by_inode.get(n["inode"])
                if first is not None:
                    r["hard_link_to"] = first["path"]
                    if "child" in first:
                        r["child"] = first["child"]
                        r["detected"] = first.get("detected")
                else:
                    by_inode[n["inode"]] = r
                    if n["size"] and not fs.unsupported:
                        cap = budget.inflate_cap()
                        try:
                            body = fs.file_data(n, cap)
                        except (FwError, struct.error, ValueError) as ex:
                            r["problem"] = str(ex)
                            if "budget" in str(ex):
                                budget.note(rep, "SquashFS file extraction", cap, file=n["path"])
                            else:
                                fs.problem(f"{n['path']}: {ex}")
                            failed += 1
                        else:
                            r["child"] = len(rep.children)
                            ch = convert_child(body, f"{path}!{n['path']}", opts)
                            r["detected"] = ch.format_id
                            rep.children.append(ch)
                            extracted += 1
                    elif n["size"]:
                        failed += 1
            tree.append(r)
        if fs.unsupported:
            rep.warn(f"SquashFS compressor {fs.unsupported} is not supported (no pure-Python decoder): compressed tables "
                     "and file data were not decoded; image kept raw")
        exp = getattr(fs, "export", None)
        if exp is not None:
            tables["export_table"] = {"entries": len(exp)}
            bad = [n["path"] for n in nodes if "perm" in n and not (0 < n["inode"] <= len(exp) and exp[n["inode"] - 1] == n["ref"])]
            if bad:
                fs.problem(f"export table disagrees with {len(bad)} inode(s), e.g. {bad[0]}")
            tables["export_table"]["consistent"] = not bad
        for p in fs.problems:
            if not (fs.unsupported and "decompression not supported" in p):
                rep.warn(p)
        rep.data = {"superblock": sb, **tables, "tree": tree}
        if fs.problems or fs.unsupported or failed:
            rep.unparsed.append(Blob(data[:used], 0, "SquashFS image (not fully decoded)"))
        if used < len(data):
            tail = data[used:]
            rep.data["padding_after_bytes_used"] = len(tail)
            if tail.strip(b"\0"):
                rep.unparsed.append(Blob(tail, used, "bytes after bytes_used"))
        kinds = {}
        for r in tree:
            kinds[r["type"]] = kinds.get(r["type"], 0) + 1
        rep.summary = {"kind": f"SquashFS {sb['version']}", "compression": sb["compression"], "inodes": sb["inodes"],
                       "block_size": sb["block_size"], "bytes_used": sb["bytes_used"], "mkfs_time_utc": sb["mkfs_time_utc"],
                       "entries": len(tree), "by_type": kinds, "files_extracted": extracted,
                       "total_file_bytes": sum(r.get("size", 0) for r in tree if r["type"] == "file" and "hard_link_to" not in r)}
        if failed:
            rep.summary["files_not_extracted"] = failed
        rep.markdown_sections.append(("File tree", table([{k: r.get(k) for k in ("path", "mode_string", "uid", "gid", "size",
                                                                                 "mtime_utc", "link_target", "device", "detected",
                                                                                 "problem") if k in r} for r in tree], opts)))
        return rep
