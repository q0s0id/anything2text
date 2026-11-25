"""UDF (ECMA-167 / OSTA UDF 1.02-2.60) file systems on optical images.

Anchor (sector 256, else N-256 / N-1), main volume descriptor sequence (primary volume,
implementation use, partition, logical volume with type-1 partition maps, unallocated space,
terminator; descriptor tag checksum + CRC-CCITT verified), file set descriptor, and the
directory tree from the root ICB: File Entries and Extended File Entries (uid/gid/permissions,
link count, size, times, file type), short/long/embedded allocation descriptors with
continuation extents, File Identifier Descriptors (OSTA CS0 8/16-bit names, hidden/deleted/
parent flags). Used by the ISO 9660 converter for bridge discs (listing + coverage) and as
its own converter for UDF-only images (files become child reports). Metadata partitions
(UDF 2.50+ type-2 maps), VAT and sparable maps are reported but not followed.
"""
from __future__ import annotations

import struct

from ..core import Blob, Coverage, Report
from ..markdown import table
from ..registry import register

SECTOR = 2048
MAX_FILES = 20000
MAX_DEPTH = 64
TAGS = {1: "Primary Volume Descriptor", 2: "Anchor Volume Descriptor Pointer", 3: "Volume Descriptor Pointer",
        4: "Implementation Use Volume Descriptor", 5: "Partition Descriptor", 6: "Logical Volume Descriptor",
        7: "Unallocated Space Descriptor", 8: "Terminating Descriptor", 9: "Logical Volume Integrity Descriptor",
        256: "File Set Descriptor", 257: "File Identifier Descriptor", 258: "Allocation Extent Descriptor",
        259: "Indirect Entry", 260: "Terminal Entry", 261: "File Entry", 262: "Extended Attribute Header Descriptor",
        263: "Unallocated Space Entry", 264: "Space Bitmap Descriptor", 265: "Partition Integrity Entry",
        266: "Extended File Entry"}
FILE_TYPES = {0: "unspecified", 1: "unallocated space entry", 2: "partition integrity", 3: "indirect", 4: "directory", 5: "file",
              6: "block device", 7: "char device", 8: "extended attributes", 9: "fifo", 10: "socket", 11: "terminal entry",
              12: "symlink", 13: "stream directory", 248: "VAT", 249: "real-time file", 250: "metadata file",
              251: "metadata mirror file", 252: "metadata bitmap file"}


class UdfError(ValueError):
    pass


def crc_ccitt(b: bytes) -> int:
    crc = 0
    for x in b:
        crc ^= x << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def read_tag(d: bytes, off: int, warnings: list | None = None, expect: int | None = None):
    if off < 0 or off + 16 > len(d):
        return None
    tid, ver, csum, _r, serial, crc, crclen, loc = struct.unpack_from("<HHBBHHHI", d, off)
    calc = (sum(d[off:off + 4]) + sum(d[off + 5:off + 16])) & 0xFF
    t = {"id": tid, "name": TAGS.get(tid, f"tag {tid}"), "version": ver, "serial": serial, "location": loc,
         "checksum_ok": calc == csum}
    if crclen and off + 16 + crclen <= len(d):
        t["crc_ok"] = crc_ccitt(d[off + 16:off + 16 + crclen]) == crc
    elif crclen:
        t["crc_ok"] = False
    if expect is not None and tid != expect:
        return None
    if warnings is not None and (not t["checksum_ok"] or t.get("crc_ok") is False) and tid in TAGS:
        warnings.append(f"UDF {t['name']} @ {off}: tag {'checksum' if not t['checksum_ok'] else 'CRC'} mismatch")
    return t


def cs0(b: bytes) -> str:
    if not b:
        return ""
    if b[0] == 8:
        return b[1:].decode("latin-1")
    if b[0] == 16:
        return b[1:len(b) - ((len(b) - 1) % 2)].decode("utf-16-be", "replace")
    return b.decode("latin-1", "replace")


def dstring(b: bytes) -> str:
    n = b[-1] if b else 0
    return cs0(b[:n]) if n else ""


def timestamp(b: bytes):
    if len(b) < 12:
        return None
    tt, year, mo, day, h, mi, s, cs, hus, us = struct.unpack("<HhBBBBBBBB", b[:12])
    if not year and not mo:
        return None
    tz = tt & 0xFFF
    if tz & 0x800:
        tz -= 0x1000
    z = "" if (tt >> 12) != 1 or tz == -2047 else f"{'+' if tz >= 0 else '-'}{abs(tz) // 60:02d}:{abs(tz) % 60:02d}"
    return f"{year:04d}-{mo:02d}-{day:02d}T{h:02d}:{mi:02d}:{s:02d}.{cs:02d}{z}"


def udf_perms(p: int) -> str:
    """UDF permission bits (5 per class: x w r chattr delete; other/group/owner) -> rwxrwxrwx."""
    out = ""
    for shift in (10, 5, 0):
        out += ("r" if p >> (shift + 2) & 1 else "-") + ("w" if p >> (shift + 1) & 1 else "-") + ("x" if p >> shift & 1 else "-")
    return out


def regid(b: bytes) -> str:
    return b[1:24].rstrip(b"\0").decode("latin-1", "replace")


def find_anchor(d: bytes):
    n = len(d) // SECTOR
    for s in (256, n - 256, n - 1):
        if s > 0 and read_tag(d, s * SECTOR, expect=2):
            return s
    return None


def parse_udf(d: bytes, cov: Coverage | None = None) -> dict:
    warnings: list = []
    a = find_anchor(d)
    if a is None:
        raise UdfError("no UDF anchor volume descriptor pointer at sector 256 / N-256 / N-1")
    mark = (lambda off, n, lab: cov.mark(off, n, lab)) if cov is not None else (lambda *x: None)  # noqa: E731
    ap = a * SECTOR
    read_tag(d, ap, warnings)
    mlen, mloc, rlen, rloc = struct.unpack_from("<IIII", d, ap + 16)
    mark(ap, SECTOR, "UDF anchor")
    out = {"anchor_sector": a, "main_vds": {"sector": mloc, "length": mlen}, "reserve_vds": {"sector": rloc, "length": rlen},
           "descriptors": [], "partitions": {}, "partition_maps": []}
    lvd = None
    seen = set()
    s, end = mloc, mloc + max(1, mlen // SECTOR)
    hops = 0
    while s < end and hops < 256:
        hops += 1
        off = s * SECTOR
        t = read_tag(d, off, warnings)
        if t is None or t["id"] == 0:
            break
        mark(off, SECTOR, f"UDF {t['name']}")
        desc = {"sector": s, "tag": t["name"], "checksum_ok": t["checksum_ok"], "crc_ok": t.get("crc_ok")}
        b = d[off:off + SECTOR]
        if t["id"] == 1:
            desc.update({"volume_id": dstring(b[24:56]), "volume_set_id": dstring(b[72:200]), "application_id": regid(b[344:376]),
                         "recorded": timestamp(b[376:388]), "implementation_id": regid(b[388:420])})
            out["primary_volume"] = desc
        elif t["id"] == 5:
            flags, num = struct.unpack_from("<HH", b, 20)
            acc, start, length = struct.unpack_from("<III", b, 184)
            desc.update({"partition_number": num, "contents": regid(b[24:56]), "access_type": acc, "start_sector": start,
                         "length_sectors": length, "implementation_id": regid(b[196:228])})
            out["partitions"][num] = {"start": start, "length": length, "contents": desc["contents"]}
        elif t["id"] == 6:
            bs = struct.unpack_from("<I", b, 212)[0]
            mtl, nmaps = struct.unpack_from("<II", b, 264)
            fsd_len, fsd_lbn, fsd_pref = struct.unpack_from("<IIH", b, 248)
            desc.update({"logical_volume_id": dstring(b[84:212]), "logical_block_size": bs, "domain_id": regid(b[216:248]),
                         "file_set_descriptor": {"lbn": fsd_lbn, "partition_ref": fsd_pref, "length": fsd_len & 0x3FFFFFFF},
                         "partition_maps": nmaps, "implementation_id": regid(b[272:304])})
            q = 440
            for _k in range(min(nmaps, 64)):
                if q + 2 > len(b):
                    break
                mt, ml = b[q], b[q + 1]
                if ml < 2:
                    break
                if mt == 1:
                    vsn, pn = struct.unpack_from("<HH", b, q + 2)
                    out["partition_maps"].append({"type": 1, "partition_number": pn, "volume_sequence": vsn})
                else:
                    ident = regid(b[q + 4:q + 36])
                    pn = struct.unpack_from("<H", b, q + 38)[0] if ml >= 40 else None
                    out["partition_maps"].append({"type": mt, "identifier": ident, "partition_number": pn})
                    warnings.append(f"UDF partition map type {mt} ({ident}) not followed")
                q += ml
            lvd = desc
            out["logical_volume"] = desc
            il, iloc = struct.unpack_from("<II", b, 432)
            if il:
                desc["integrity_sequence"] = {"sector": iloc, "length": il}
        elif t["id"] == 3:
            nl, nloc = struct.unpack_from("<II", b, 20)
            if nloc not in seen:
                seen.add(nloc)
                s, end = nloc, nloc + max(1, nl // SECTOR)
                out["descriptors"].append(desc)
                continue
        elif t["id"] == 8:
            out["descriptors"].append(desc)
            break
        out["descriptors"].append(desc)
        s += 1
    if lvd is None:
        raise UdfError("UDF: no logical volume descriptor")
    n_sec = len(d) // SECTOR

    def mark_tagged(start, count, label):
        found = []
        for k in range(start, min(start + count, n_sec)):
            t = read_tag(d, k * SECTOR)
            if t and t["id"] in TAGS and t["checksum_ok"]:
                mark(k * SECTOR, SECTOR, label)
                found.append(t["name"])
        return found
    out["reserve_vds"]["descriptors"] = mark_tagged(rloc, max(1, rlen // SECTOR), "UDF reserve VDS")
    if "integrity_sequence" in lvd:
        isq = lvd["integrity_sequence"]
        isq["descriptors"] = mark_tagged(isq["sector"], max(1, isq["length"] // SECTOR), "UDF integrity sequence")
    out["backup_anchors"] = [k for k in (n_sec - 256, n_sec - 1) if k > 256 and k != a and read_tag(d, k * SECTOR, expect=2)]
    for k in out["backup_anchors"]:
        mark(k * SECTOR, SECTOR, "UDF backup anchor")
    bs = lvd["logical_block_size"] or SECTOR
    if bs != SECTOR:
        warnings.append(f"UDF logical block size {bs}")
    maps = out["partition_maps"]

    def phys(pref: int, lbn: int):
        if pref >= len(maps) or maps[pref]["type"] != 1:
            return None
        p = out["partitions"].get(maps[pref]["partition_number"])
        if p is None:
            return None
        return (p["start"] + lbn) * bs

    fsd = lvd["file_set_descriptor"]
    fo = phys(fsd["partition_ref"], fsd["lbn"])
    if fo is None or read_tag(d, fo, warnings, expect=256) is None:
        out["warnings"] = warnings + ["UDF: file set descriptor not found"]
        out["files"], out["dirs"] = [], []
        return out
    fb = d[fo:fo + 512]
    mark(fo, bs, "UDF File Set Descriptor")
    nt = read_tag(d, fo + bs)
    if nt and nt["id"] == 8 and nt["checksum_ok"]:
        mark(fo + bs, bs, "UDF file set terminator")
    root_len, root_lbn, root_pref = struct.unpack_from("<IIH", fb, 400)
    out["file_set"] = {"recorded": timestamp(fb[16:28]), "logical_volume_id": dstring(fb[112:240]), "file_set_id": dstring(fb[304:336]),
                       "domain_id": regid(fb[416:448]) if len(fb) >= 448 else None, "root_icb": {"lbn": root_lbn, "partition_ref": root_pref}}
    files, dirs = [], []
    visited = set()

    def read_ads(b, ad_off, l_ad, ad_type, pref, depth=0):
        """Returns list of (phys_offset or None, length, kind) extents."""
        exts, q = [], ad_off
        size = 8 if ad_type == 0 else 16
        while q + size <= ad_off + l_ad and q + size <= len(b):
            if ad_type == 0:
                ln, pos = struct.unpack_from("<II", b, q)
                p2 = pref
            else:
                ln, pos, p2 = struct.unpack_from("<IIH", b, q)
            q += size
            kind, ln = ln >> 30, ln & 0x3FFFFFFF
            if ln == 0:
                break
            po = phys(p2, pos)
            if kind == 3:  # continuation: next extent of allocation descriptors
                if po is not None and depth < 16 and read_tag(d, po, expect=258):
                    lad = struct.unpack_from("<I", d, po + 20)[0]
                    mark(po, bs, "UDF Allocation Extent Descriptor")
                    exts += read_ads(d[po:po + bs], 24, lad, ad_type, pref, depth + 1)
                break
            exts.append((po if kind == 0 else None, ln, kind))
        return exts

    def entry(pref, lbn):
        off = phys(pref, lbn)
        if off is None:
            return None
        t = read_tag(d, off, warnings)
        if t is None or t["id"] not in (261, 266):
            warnings.append(f"UDF: no file entry at partition {pref} block {lbn}")
            return None
        b = d[off:off + bs]
        ext = t["id"] == 266
        icb_flags = struct.unpack_from("<H", b, 34)[0]
        ftype = b[27]
        uid, gid, perm = struct.unpack_from("<III", b, 36)
        links = struct.unpack_from("<H", b, 48)[0]
        size = struct.unpack_from("<Q", b, 56)[0]
        if ext:
            mtime, ctime = timestamp(b[92:104]), timestamp(b[104:116])
            l_ea, l_ad = struct.unpack_from("<II", b, 208)
            base = 216
        else:
            mtime, ctime = timestamp(b[84:96]), None
            l_ea, l_ad = struct.unpack_from("<II", b, 168)
            base = 176
        mark(off, bs, "UDF file entry")
        e = {"entry_offset": off, "entry": "Extended File Entry" if ext else "File Entry", "file_type": FILE_TYPES.get(ftype, ftype),
             "uid": uid, "gid": gid, "permissions": udf_perms(perm), "permission_bits": perm, "links": links, "size": size, "modified": mtime}
        if ctime:
            e["created"] = ctime
        adt = icb_flags & 7
        if adt == 3:
            e["embedded"] = True
            e["_data"] = b[base + l_ea:base + l_ea + l_ad][:size]
            e["_extents"] = []
        elif adt in (0, 1):
            e["_extents"] = read_ads(b, base + l_ea, l_ad, adt, pref)
            e["_data"] = None
        else:
            warnings.append(f"UDF: allocation descriptor type {adt} not supported (entry @ {off})")
            e["_extents"], e["_data"] = [], b""
        return e

    def content(e):
        if e["_data"] is not None:
            return e["_data"]
        parts = []
        for po, ln, kind in e["_extents"]:
            if po is None:
                parts.append(bytes(ln))  # allocated-not-recorded / sparse: zeros
            else:
                if po + ln > len(d):
                    warnings.append(f"UDF extent @ {po}+{ln} past end of image")
                parts.append(d[po:po + ln])
        return b"".join(parts)[:e["size"]]

    def walk(pref, lbn, path, depth):
        if (pref, lbn) in visited or depth > MAX_DEPTH:
            if depth > MAX_DEPTH:
                warnings.append("UDF directory tree too deep")
            return
        visited.add((pref, lbn))
        e = entry(pref, lbn)
        if e is None:
            return
        data = content(e)
        for po, ln, kind in e["_extents"]:
            if po is not None:
                mark(po, ln, f"UDF directory {path or '/'}")
        dirs.append({"path": path or "/", **{k: v for k, v in e.items() if not k.startswith("_")}})
        q = 0
        while q + 38 <= len(data):
            t = read_tag(data, q)
            if t is None or t["id"] != 257:
                if data[q:].strip(b"\0"):
                    warnings.append(f"UDF: bad file identifier descriptor in {path or '/'} at {q}")
                break
            chars, lfi = data[q + 18], data[q + 19]
            ilen, ilbn, ipref = struct.unpack_from("<IIH", data, q + 20)
            liu = struct.unpack_from("<H", data, q + 36)[0]
            name = cs0(data[q + 38 + liu:q + 38 + liu + lfi])
            q += (38 + liu + lfi + 3) & ~3
            if chars & 0x08 or chars & 0x04:
                continue  # parent / deleted
            full = f"{path}/{name}"
            if chars & 0x02:
                walk(ipref, ilbn, full, depth + 1)
                continue
            fe = entry(ipref, ilbn)
            if fe is None:
                continue
            item = {"path": full, **{k: v for k, v in fe.items() if not k.startswith("_")}}
            if chars & 0x01:
                item["hidden"] = True
            item["_extents"], item["_data_obj"] = fe["_extents"], fe
            files.append(item)
            if len(files) >= MAX_FILES:
                warnings.append(f"UDF: more than {MAX_FILES} files; listing capped")
                return

    walk(root_pref, root_lbn, "", 0)
    for f in files:
        f["extents"] = [{"offset": po, "length": ln, "recorded": k == 0} for po, ln, k in f.pop("_extents")]
        f["_content"] = (lambda fe=f.pop("_data_obj"): content(fe))
        if f["extents"] and f["extents"][0]["offset"] is not None:
            f["offset"] = f["extents"][0]["offset"]
    out["files"] = sorted(files, key=lambda x: x["path"])
    out["dirs"] = sorted(dirs, key=lambda x: x["path"])
    out["warnings"] = warnings
    return out


def sniff_udf_only(head: bytes) -> bool:
    return len(head) >= 17 * SECTOR + 6 and head[16 * SECTOR + 1:16 * SECTOR + 6] in (b"BEA01",) and \
        any(head[k * SECTOR + 1:k * SECTOR + 6] in (b"NSR02", b"NSR03") for k in range(17, 20) if len(head) >= k * SECTOR + 6)


@register
class UdfConverter:
    id = "udf"
    name = "UDF disc image"
    extensions = (".iso", ".udf", ".img")
    description = "UDF-only optical images (DVD/BD style): volume descriptors, partitions, file set, full directory tree from (Extended) File Entries; files as children."

    def sniff(self, head, path):
        return 0.92 if sniff_udf_only(head) else 0.0

    def convert(self, data, path, opts) -> Report:
        from .containers import MAX_MEMBERS, convert_child
        rep = Report(self.id, self.name)
        cov = Coverage(len(data))
        try:
            u = parse_udf(data, cov)
        except (UdfError, struct.error, IndexError) as e:
            rep.errors.append({"converter": self.id, "error": str(e)})
            rep.data = {"raw": Blob(data, 0, "not decodable as UDF")}
            return rep
        cov.mark(0, 16 * SECTOR, "system area")
        for k in range(16, 32):
            if data[k * SECTOR + 1:k * SECTOR + 6] in (b"BEA01", b"NSR02", b"NSR03", b"TEA01", b"BOOT2"):
                cov.mark(k * SECTOR, SECTOR, "UDF volume recognition sequence")
        for w in u.pop("warnings"):
            rep.warn(w)
        listing = []
        for i, f in enumerate(u["files"]):
            body = f.pop("_content")()
            for x in f["extents"]:
                if x["offset"] is not None:
                    cov.mark(x["offset"], x["length"], f"file {f['path']}")
            if i < MAX_MEMBERS and f.get("file_type") == "file":
                ch = convert_child(body, f"{path}!/{f['path'].lstrip('/')}", opts)
                f["child"], f["detected"] = len(rep.children), ch.format_id
                rep.children.append(ch)
            elif f.get("file_type") != "directory":
                f["raw"] = Blob(body, f.get("offset"), f["path"])
            listing.append(f)
        u["files"] = listing
        sysarea = data[:16 * SECTOR]
        if sysarea.strip(b"\0"):
            u["system_area"] = Blob(sysarea, 0, "system area")
        rep.data = u
        for a, b in cov.gaps():
            chunk = data[a:b]
            rep.unparsed.append(Blob(chunk, a, "zero padding" if not chunk.strip(b"\0") else "bytes outside UDF structures"))
        rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(data)}"
        pv = u.get("primary_volume", {})
        rep.summary = {"volume_id": pv.get("volume_id"), "logical_volume_id": u["logical_volume"].get("logical_volume_id"),
                       "domain": u["logical_volume"].get("domain_id"), "file_set_id": (u.get("file_set") or {}).get("file_set_id"),
                       "files": len(listing), "directories": len(u["dirs"]), "total_file_bytes": sum(f.get("size", 0) for f in listing),
                       "partitions": len(u["partitions"])}
        rep.markdown_sections.append(("Files", table([{k: f.get(k) for k in ("path", "size", "permissions", "modified", "detected")} for f in listing], opts)))
        return rep
