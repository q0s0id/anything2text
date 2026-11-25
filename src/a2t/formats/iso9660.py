"""ISO 9660 disc images (+ Joliet, Rock Ridge / SUSP, El Torito; UDF detected).

Volume descriptors (boot record, primary, supplementary/Joliet, partition, terminator; every
both-endian field cross-checked), path tables (L and M, compared with the directory tree),
the full directory tree of the primary volume (Rock Ridge: NM long names, PX modes/uid/gid,
TF times, SL symlinks, PN devices, CL/PL/RE relocation, CE continuation areas, ER/SP/RR/ZF)
and of the Joliet volume (UTF-16BE names) matched by extent; multi-extent files joined;
El Torito boot catalog (validation entry checksum, default + section entries) with boot
images. Every file is converted through the registry as a child (like ZIP members), the
system area / boot images are kept, and bytes no structure explains are kept as raw blobs
with offsets. Raw 2352-byte sector images (MODE1/MODE2 .bin) are handled by extracting the
2048-byte user data of each sector first (offsets in the report then refer to that view).
UDF bridge discs: the UDF tree (src/a2t/formats/udf.py) is decoded too and matched to the ISO 9660
files by data offset; UDF-only images are handled by the separate ``udf`` converter.
"""
from __future__ import annotations

import collections
import hashlib
import struct

from ..core import Blob, Coverage, Report
from ..markdown import table
from ..registry import register

SECTOR = 2048
MAX_FILES = 20000
MAX_DEPTH = 64
VD_TYPES = {0: "boot record", 1: "primary", 2: "supplementary", 3: "partition", 255: "terminator"}
JOLIET_ESC = {b"%/@": 1, b"%/C": 2, b"%/E": 3}
PLATFORM = {0: "80x86", 1: "PowerPC", 2: "Mac", 0xEF: "EFI"}
MEDIA = {0: "no emulation", 1: "1.2M floppy", 2: "1.44M floppy", 3: "2.88M floppy", 4: "hard disk"}


class IsoError(ValueError):
    pass


def _both32(b, p, warn=None, what=""):
    le, be = struct.unpack_from("<I", b, p)[0], struct.unpack_from(">I", b, p + 4)[0]
    if le != be and warn is not None:
        warn(f"{what}: little-endian {le} != big-endian {be}")
    return le


def _both16(b, p, warn=None, what=""):
    le, be = struct.unpack_from("<H", b, p)[0], struct.unpack_from(">H", b, p + 2)[0]
    if le != be and warn is not None:
        warn(f"{what}: little-endian {le} != big-endian {be}")
    return le


def _a(b: bytes) -> str:
    return b.decode("latin-1").rstrip(" \0")


def _j(b: bytes) -> str:
    return b.decode("utf-16-be", "replace").rstrip(" \0")


def dec_datetime(b: bytes):
    """17-byte volume descriptor date."""
    if not b.strip(b"0\0 ") and b[16:17] in (b"\0", b""):
        return None
    s = b[:16].decode("latin-1")
    tz = struct.unpack("b", b[16:17])[0] * 15
    return f"{s[0:4]}-{s[4:6]}-{s[6:8]}T{s[8:10]}:{s[10:12]}:{s[12:14]}.{s[14:16]}{_tz(tz)}"


def _tz(minutes: int) -> str:
    sign = "+" if minutes >= 0 else "-"
    m = abs(minutes)
    return f"{sign}{m // 60:02d}:{m % 60:02d}"


def rec_datetime(b: bytes):
    if len(b) < 7 or not any(b[:6]):
        return None
    y, mo, d, h, mi, s = b[:6]
    tz = struct.unpack("b", b[6:7])[0] * 15
    return f"{1900 + y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:{s:02d}{_tz(tz)}"


def raw_to_cooked(data: bytes):
    """2352-byte raw sectors -> (2048-byte user data image, mode) or None."""
    sync = b"\x00" + b"\xff" * 10 + b"\x00"
    if data[:12] != sync or len(data) < 17 * 2352:
        return None
    s16 = 16 * 2352
    mode = data[s16 + 15]
    off = 16 if mode == 1 else 24 if mode == 2 else None
    if off is None or data[s16 + off + 1:s16 + off + 6] != b"CD001":
        return None
    n = len(data) // 2352
    return b"".join(data[i * 2352 + off:i * 2352 + off + 2048] for i in range(n)), mode


class _Img:
    def __init__(self, data: bytes, bs: int, warnings: list, cov: Coverage | None = None):
        self.d, self.bs, self.warnings, self.cov = data, bs, warnings, cov

    def extent(self, lba: int, size: int, what: str) -> bytes:
        off = lba * self.bs
        if off + size > len(self.d):
            self.warnings.append(f"{what}: extent {lba} (+{size} bytes) runs past the end of the image ({len(self.d)} bytes)")
        return self.d[off:off + size]


def parse_volume_descriptors(d: bytes, warnings: list) -> list:
    vds = []
    for k in range(16, 16 + 256):
        p = k * SECTOR
        if p + SECTOR > len(d):
            warnings.append("volume descriptor set ends without a terminator (image truncated)")
            break
        typ, ident, ver = d[p], d[p + 1:p + 6], d[p + 6]
        if ident != b"CD001":
            if ident in (b"BEA01", b"NSR02", b"NSR03", b"TEA01", b"BOOT2", b"CDW02"):
                break
            warnings.append(f"sector {k}: no CD001 identifier; volume descriptor set ends without a terminator")
            break
        vd = {"sector": k, "offset": p, "type": typ, "type_name": VD_TYPES.get(typ, f"type {typ}"), "version": ver}
        b = d[p:p + SECTOR]
        w = lambda m, k=k: warnings.append(f"VD @ sector {k}: {m}")  # noqa: E731
        if typ in (1, 2):
            esc = b[88:120]
            joliet = next((lvl for e, lvl in JOLIET_ESC.items() if e in esc), None) if typ == 2 else None
            txt = _j if joliet else _a
            vd.update({
                "flags": b[7] if typ == 2 else None,
                "system_id": txt(b[8:40]), "volume_id": txt(b[40:72]),
                "volume_space_size": _both32(b, 80, w, "volume space size"),
                "escape_sequences": esc.rstrip(b"\0").decode("latin-1") if typ == 2 else None,
                "joliet_level": joliet,
                "volume_set_size": _both16(b, 120, w, "volume set size"), "volume_sequence_number": _both16(b, 124, w, "volume sequence number"),
                "logical_block_size": _both16(b, 128, w, "logical block size"), "path_table_size": _both32(b, 132, w, "path table size"),
                "type_l_path_table": struct.unpack_from("<I", b, 140)[0], "opt_type_l_path_table": struct.unpack_from("<I", b, 144)[0],
                "type_m_path_table": struct.unpack_from(">I", b, 148)[0], "opt_type_m_path_table": struct.unpack_from(">I", b, 152)[0],
                "volume_set_id": txt(b[190:318]), "publisher_id": txt(b[318:446]), "data_preparer_id": txt(b[446:574]),
                "application_id": txt(b[574:702]), "copyright_file": txt(b[702:739]), "abstract_file": txt(b[739:776]),
                "bibliographic_file": txt(b[776:813]),
                "created": dec_datetime(b[813:830]), "modified": dec_datetime(b[830:847]), "expires": dec_datetime(b[847:864]),
                "effective": dec_datetime(b[864:881]), "file_structure_version": b[881]})
            au = b[883:1395]
            if au.strip(b"\0 "):
                vd["application_use"] = Blob(au, p + 883, "application use")
            vd["_root"] = b[156:190]
            if typ == 1 and ver != 1:
                w(f"version {ver} (expected 1)")
            if b[882] or (b[1395:2048].strip(b"\0") and typ == 1):
                vd["reserved_nonzero"] = True
        elif typ == 0:
            vd["boot_system_id"] = _a(b[7:39])
            vd["boot_id"] = _a(b[39:71])
            if vd["boot_system_id"].startswith("EL TORITO SPECIFICATION"):
                vd["el_torito_catalog_sector"] = struct.unpack_from("<I", b, 71)[0]
            else:
                vd["boot_system_use"] = Blob(b[71:], p + 71, "boot system use")
        elif typ == 3:
            vd.update({"system_id": _a(b[8:40]), "partition_id": _a(b[40:72]),
                       "partition_location": _both32(b, 72, w, "partition location"), "partition_size": _both32(b, 80, w, "partition size")})
        elif typ != 255:
            vd["raw"] = Blob(b[7:], p + 7, "unknown volume descriptor body")
        vds.append(vd)
        if typ == 255:
            break
    return vds


def detect_udf(d: bytes, start_sector: int) -> dict | None:
    seq = []
    for k in range(start_sector, start_sector + 32):
        p = k * SECTOR
        if p + 6 > len(d):
            break
        ident = d[p + 1:p + 6]
        if ident in (b"BEA01", b"NSR02", b"NSR03", b"TEA01", b"BOOT2", b"CDW02"):
            seq.append({"sector": k, "id": ident.decode()})
            if ident == b"TEA01":
                break
        elif seq:
            break
    if not any(s["id"] in ("NSR02", "NSR03") for s in seq):
        return None
    out = {"recognition_sequence": seq, "revision": "UDF (NSR03 = 2.00+)" if any(s["id"] == "NSR03" for s in seq) else "UDF 1.x (NSR02)"}
    p = 256 * SECTOR
    if p + 32 <= len(d) and struct.unpack_from("<H", d, p)[0] == 2:
        ml, mloc, rl, rloc = struct.unpack_from("<IIII", d, p + 16)
        out["anchor"] = {"sector": 256, "main_vds": {"sector": mloc, "length": ml}, "reserve_vds": {"sector": rloc, "length": rl}}
    out["note"] = "UDF file system not decoded (the ISO 9660 view of a bridge disc is used)"
    return out


# ------------------------------------------------------------------ SUSP / Rock Ridge
def parse_susp(su: bytes, img: _Img, warnings: list, skip: int = 0, depth: int = 0) -> list:
    out, p = [], skip
    while p + 4 <= len(su):
        sig, ln, ver = su[p:p + 2], su[p + 2], su[p + 3]
        if ln < 4 or p + ln > len(su):
            if su[p:].strip(b"\0"):
                warnings.append(f"SUSP entry {sig!r} has bad length {ln}")
            break
        body = su[p + 4:p + ln]
        out.append((sig.decode("latin-1"), ver, body))
        if sig == b"ST":
            break
        if sig == b"CE" and len(body) >= 24 and depth < 8:
            blk, off, size = _both32(body, 0), _both32(body, 8), _both32(body, 16)
            cont = img.extent(blk, off + size, "SUSP continuation area")[off:off + size]
            if img.cov is not None:
                img.cov.mark(blk * img.bs + off, len(cont), "SUSP continuation area")
            out.extend(parse_susp(cont, img, warnings, 0, depth + 1))
        p += ln
    return out


def rock_ridge(entries: list) -> dict:
    rr: dict = {}
    nm = []
    for sig, ver, b in entries:
        if sig == "NM":
            if b and b[0] & 0x02:
                nm.append(".")
            elif b and b[0] & 0x04:
                nm.append("..")
            else:
                nm.append(b[1:].decode("utf-8", "replace"))
        elif sig == "PX" and len(b) >= 32:
            mode = _both32(b, 0)
            rr.update({"mode": f"{mode:o}", "nlink": _both32(b, 8), "uid": _both32(b, 16), "gid": _both32(b, 24)})
            if len(b) >= 40:
                rr["ino"] = _both32(b, 32)
        elif sig == "TF" and b:
            fl, q = b[0], 1
            size = 17 if fl & 0x80 else 7
            for bit, name in ((1, "created"), (2, "modified"), (4, "accessed"), (8, "attributes"), (16, "backup"), (32, "expiration"), (64, "effective")):
                if fl & bit:
                    v = b[q:q + size]
                    rr.setdefault("times", {})[name] = dec_datetime(v) if size == 17 else rec_datetime(v)
                    q += size
        elif sig == "SL" and b:
            comps, q, cur = [], 1, ""
            while q + 2 <= len(b):
                cf, cl = b[q], b[q + 1]
                txt = b[q + 2:q + 2 + cl].decode("utf-8", "replace")
                if cf & 0x02:
                    txt = "."
                elif cf & 0x04:
                    txt = ".."
                elif cf & 0x08:
                    txt = ""  # root
                cur += txt
                if not cf & 0x01:
                    comps.append(cur); cur = ""
                q += 2 + cl
            prev = rr.get("_sl", [])
            rr["_sl"] = prev + comps
        elif sig == "PN" and len(b) >= 16:
            rr["device"] = {"high": _both32(b, 0), "low": _both32(b, 8)}
        elif sig == "CL" and len(b) >= 8:
            rr["child_link"] = _both32(b, 0)
        elif sig == "PL" and len(b) >= 8:
            rr["parent_link"] = _both32(b, 0)
        elif sig == "RE":
            rr["relocated"] = True
        elif sig == "ER" and len(b) >= 4:
            li, ld, ls = b[0], b[1], b[2]
            rr.setdefault("extensions", []).append({"id": b[4:4 + li].decode("latin-1"), "descriptor": b[4 + li:4 + li + ld].decode("latin-1"),
                                                    "source": b[4 + li + ld:4 + li + ld + ls].decode("latin-1"), "version": b[3]})
        elif sig == "SP" and len(b) >= 3:
            rr["susp_skip"] = b[2]
            rr["susp"] = b[:2] == b"\xbe\xef"
        elif sig == "RR" and b:
            rr["rr_flags"] = b[0]
        elif sig == "ZF" and len(b) >= 12:
            rr["zisofs"] = {"algorithm": b[:2].decode("latin-1"), "header_size": b[2] * 4, "block_size": 1 << b[3], "uncompressed_size": _both32(b, 4)}
    if nm:
        rr["name"] = "".join(nm)
    if "_sl" in rr:
        comps = rr.pop("_sl")
        rr["symlink"] = "/".join(comps) if comps and comps[0] != "" else "/" + "/".join(comps[1:])
    rr["entries"] = [sig for sig, _v, _b in entries]
    return rr


# ------------------------------------------------------------------ directory records
def parse_record(b: bytes, p: int, joliet: bool) -> dict:
    ln, ear = b[p], b[p + 1]
    lba, size = _both32(b, p + 2), _both32(b, p + 10)
    flags = b[p + 25]
    nl = b[p + 32]
    raw_name = b[p + 33:p + 33 + nl]
    if raw_name in (b"\0", b"\1"):
        name = "." if raw_name == b"\0" else ".."
    elif joliet:
        name = _j(raw_name)
    else:
        name = raw_name.decode("latin-1")
    su_start = p + 33 + nl + (0 if nl % 2 else 1)
    r = {"length": ln, "ext_attr_length": ear, "extent": lba, "size": size, "recorded": rec_datetime(b[p + 18:p + 25]), "flags": flags,
         "is_dir": bool(flags & 2), "name": name, "file_unit_size": b[p + 26], "interleave_gap": b[p + 27],
         "volume_sequence_number": _both16(b, p + 28), "_su": b[su_start:p + ln]}
    if flags & 1:
        r["hidden"] = True
    if flags & 0x80:
        r["multi_extent"] = True
    if flags & 0x10:
        r["protection"] = True
    return r


def walk_tree(img: _Img, root_rec: bytes, joliet: bool, warnings: list, cov: Coverage, rr_skip: int | None, label: str) -> tuple:
    """Returns (files, dirs) with full paths; RR applied when rr_skip is not None."""
    files, dirs = [], []
    root = parse_record(root_rec, 0, joliet)
    seen = set()
    stack = [(root["extent"], root["size"], "", 0)]
    use_rr = rr_skip is not None
    relocated = {}
    while stack:
        lba, size, path, depth = stack.pop()
        if lba in seen:
            warnings.append(f"{label}: directory extent {lba} visited twice (loop?)")
            continue
        seen.add(lba)
        if depth > MAX_DEPTH:
            warnings.append(f"{label}: directory tree deeper than {MAX_DEPTH}")
            continue
        data = img.extent(lba, size, f"{label} directory {path or '/'}")
        cov.mark(lba * img.bs, len(data), f"{label} directory {path or '/'}")
        dirs.append({"path": path or "/", "extent": lba, "size": size})
        p = 0
        pending = None
        while p < len(data):
            ln = data[p]
            if ln == 0:
                p = (p // img.bs + 1) * img.bs
                continue
            if ln < 34 or p + ln > len(data):
                warnings.append(f"{label}: bad directory record length {ln} at {lba * img.bs + p}")
                break
            try:
                r = parse_record(data, p, joliet)
            except (struct.error, IndexError) as e:
                warnings.append(f"{label}: directory record at {lba * img.bs + p}: {e}")
                break
            r["record_offset"] = lba * img.bs + p
            p += ln
            su = r.pop("_su")
            if use_rr and su:
                rr = rock_ridge(parse_susp(su, img, warnings, rr_skip))
                if rr.get("entries"):
                    r["rock_ridge"] = rr
            if r["name"] in (".", ".."):
                continue
            rr = r.get("rock_ridge", {})
            if rr.get("relocated"):
                continue  # shown where its CL entry points
            iso_name = r["name"]
            name = rr.get("name") or (iso_name if joliet else iso_name.split(";")[0].rstrip(".") if not r["is_dir"] else iso_name)
            r["iso_name"] = iso_name
            full = f"{path}/{name}"
            r["path"] = full
            if "child_link" in rr:
                # relocated directory: real extent is in RR_MOVED; its own "." record has the size
                d2 = img.extent(rr["child_link"], img.bs, "relocated directory")
                if len(d2) >= 34:
                    dot = parse_record(d2, 0, joliet)
                    relocated[rr["child_link"]] = full
                    r["is_dir"], r["extent"], r["size"] = True, rr["child_link"], dot["size"]
            if r["is_dir"]:
                stack.append((r["extent"], r["size"], full, depth + 1))
                continue
            if pending is not None and pending["iso_name"] == iso_name:
                pending["extents"].append((r["extent"], r["size"]))
                pending["size"] += r["size"]
                if not r.get("multi_extent"):
                    pending = None
                continue
            r["extents"] = [(r["extent"], r["size"])]
            files.append(r)
            pending = r if r.get("multi_extent") else None
            if len(files) >= MAX_FILES:
                warnings.append(f"{label}: more than {MAX_FILES} files; listing capped")
                return files, dirs
    dirs.sort(key=lambda x: x["path"])
    files.sort(key=lambda x: x["path"])
    return files, dirs


def parse_path_table(b: bytes, big: bool, joliet: bool) -> list:
    out, p, e = [], 0, ">" if big else "<"
    while p + 8 <= len(b):
        nl, ear = b[p], b[p + 1]
        if nl == 0:
            break
        lba, parent = struct.unpack_from(e + "IH", b, p + 2)
        name = b[p + 8:p + 8 + nl]
        item = {"name": "/" if name == b"\0" else (_j(name) if joliet else name.decode("latin-1")), "extent": lba, "parent": parent}
        if ear:
            item["ext_attr_length"] = ear
        out.append(item)
        p += 8 + nl + (nl & 1)
    return out


def el_torito(img: _Img, sector: int, warnings: list) -> dict:
    b = img.extent(sector, SECTOR, "El Torito boot catalog")
    out = {"sector": sector, "entries": []}
    if len(b) < 64:
        warnings.append("El Torito boot catalog truncated")
        return out
    hid, plat = b[0], b[1]
    words = struct.unpack_from("<16H", b, 0)
    out["validation"] = {"header_id": hid, "platform": PLATFORM.get(plat, plat), "id_string": _a(b[4:28]),
                         "checksum_ok": sum(words) & 0xFFFF == 0, "key_ok": b[30:32] == b"\x55\xaa"}
    if hid != 1 or b[30:32] != b"\x55\xaa":
        warnings.append("El Torito validation entry invalid")
    if sum(words) & 0xFFFF:
        warnings.append("El Torito validation entry checksum mismatch")

    def entry(q, section=None):
        bi, media, seg, st, cnt, rba = b[q], b[q + 1], struct.unpack_from("<H", b, q + 2)[0], b[q + 4], struct.unpack_from("<H", b, q + 6)[0], struct.unpack_from("<I", b, q + 8)[0]
        e = {"offset": sector * img.bs + q, "bootable": bi == 0x88, "media": MEDIA.get(media & 0x0F, media), "load_segment": seg or 0x7C0,
             "system_type": st, "sector_count": cnt, "load_rba": rba}
        if section is not None:
            e["section"] = section
        return e
    out["entries"].append(entry(32))
    q, sec = 64, 0
    while q + 32 <= len(b) and b[q] in (0x90, 0x91):
        last = b[q] == 0x91
        n = struct.unpack_from("<H", b, q + 2)[0]
        sec += 1
        hdr = {"platform": PLATFORM.get(b[q + 1], b[q + 1]), "id": _a(b[q + 4:q + 32])}
        q += 32
        for _ in range(n):
            if q + 32 > len(b):
                break
            e = entry(q, sec)
            e["section_platform"] = hdr["platform"]
            out["entries"].append(e)
            q += 32
        if last:
            break
    return out


def parse_iso(d: bytes) -> dict:
    warnings: list = []
    if len(d) < 17 * SECTOR or d[16 * SECTOR + 1:16 * SECTOR + 6] != b"CD001":
        raise IsoError("no ISO 9660 volume descriptor at sector 16")
    vds = parse_volume_descriptors(d, warnings)
    pvd = next((v for v in vds if v["type"] == 1), None)
    if pvd is None:
        raise IsoError("no primary volume descriptor")
    bs = pvd["logical_block_size"] or SECTOR
    if bs not in (512, 1024, 2048):
        warnings.append(f"unusual logical block size {bs}; using 2048")
        bs = SECTOR
    cov = Coverage(len(d))
    img = _Img(d, bs, warnings, cov)
    sysarea = d[:16 * SECTOR]
    cov.mark(0, len(sysarea), "system area")
    for v in vds:
        cov.mark(v["offset"], SECTOR, f"volume descriptor ({v['type_name']})")
    expected = pvd["volume_space_size"] * bs
    if expected > len(d):
        warnings.append(f"image is truncated: volume space size {pvd['volume_space_size']} blocks = {expected} bytes, file has {len(d)}")
    # Rock Ridge detection: SP entry in the root "." record of the primary tree
    root_data = img.extent(parse_record(pvd["_root"], 0, False)["extent"], bs, "root directory")
    rr_skip = None
    rr_ext = []
    if len(root_data) >= 34 and root_data[0] >= 34:
        dot = parse_record(root_data, 0, False)
        su = dot["_su"]
        if su[:2] == b"SP" and su[4:6] == b"\xbe\xef":
            ents = parse_susp(su, img, warnings, 0)
            rr0 = rock_ridge(ents)
            rr_skip = rr0.get("susp_skip", 0)
            rr_ext = rr0.get("extensions", [])
    files, dirs = walk_tree(img, pvd["_root"], False, warnings, cov, rr_skip, "primary")
    # path tables
    pts = {}
    for key, big in (("type_l_path_table", False), ("type_m_path_table", True)):
        loc = pvd[key]
        if loc:
            b = img.extent(loc, pvd["path_table_size"], f"primary {key}")
            cov.mark(loc * bs, len(b), f"primary {key}")
            pts[key] = parse_path_table(b, big, False)
    for key in ("opt_type_l_path_table", "opt_type_m_path_table"):
        if pvd[key]:
            cov.mark(pvd[key] * bs, pvd["path_table_size"], f"primary {key}")
    if pts.get("type_l_path_table") is not None and pts.get("type_m_path_table") is not None:
        if [(x["extent"], x["parent"]) for x in pts["type_l_path_table"]] != [(x["extent"], x["parent"]) for x in pts["type_m_path_table"]]:
            warnings.append("L and M path tables differ")
    if "type_l_path_table" in pts:
        pt_ext = sorted(x["extent"] for x in pts["type_l_path_table"])
        tree_ext = sorted(x["extent"] for x in dirs)
        if pt_ext != tree_ext:
            warnings.append(f"path table lists {len(pt_ext)} directories, tree walk found {len(tree_ext)}"
                            + (" (Rock Ridge relocation)" if rr_skip is not None else ""))
    # Joliet
    joliet = None
    for v in vds:
        if v["type"] == 2 and v.get("joliet_level"):
            jf, jd = walk_tree(img, v["_root"], True, warnings, cov, None, "joliet")
            for key in ("type_l_path_table", "type_m_path_table", "opt_type_l_path_table", "opt_type_m_path_table"):
                if v[key]:
                    cov.mark(v[key] * bs, v["path_table_size"], f"joliet {key}")
            joliet = {"level": v["joliet_level"], "files": jf, "dirs": jd}
            break
    # El Torito
    boot = None
    br = next((v for v in vds if v["type"] == 0 and "el_torito_catalog_sector" in v), None)
    if br:
        boot = el_torito(img, br["el_torito_catalog_sector"], warnings)
        cov.mark(br["el_torito_catalog_sector"] * bs, SECTOR, "El Torito boot catalog")
    term = next((v["sector"] for v in vds if v["type"] == 255), 16 + len(vds))
    udf = detect_udf(d, term + 1)
    if udf:
        for s in udf["recognition_sequence"]:
            cov.mark(s["sector"] * SECTOR, SECTOR, f"UDF {s['id']}")
    for v in vds:
        v.pop("_root", None)
    return {"volume_descriptors": vds, "pvd": pvd, "block_size": bs, "files": files, "dirs": dirs, "path_tables": pts,
            "rock_ridge": {"extensions": rr_ext, "susp_skip": rr_skip} if rr_skip is not None else None,
            "joliet": joliet, "el_torito": boot, "udf": udf, "warnings": warnings, "_cov": cov, "_img": img}


@register
class IsoConverter:
    id = "iso9660"
    name = "ISO 9660 disc image (Joliet / Rock Ridge / El Torito)"
    extensions = (".iso", ".cdr", ".toast", ".img", ".bin")
    description = ("Volume descriptors, path tables, full directory tree (Rock Ridge names/modes/symlinks/relocation, Joliet names), "
                   "El Torito boot catalog + images, every file converted as a child; raw 2352-byte sector images; UDF detected.")

    def sniff(self, head, path):
        if len(head) >= 16 * SECTOR + 6 and head[16 * SECTOR + 1:16 * SECTOR + 6] == b"CD001":
            return 0.9
        if head[:12] == b"\x00" + b"\xff" * 10 + b"\x00" and len(head) >= 16 * 2352 + 30:
            s = 16 * 2352
            if b"CD001" in head[s + 16:s + 30]:
                return 0.9
        return 0.0

    def convert(self, data, path, opts) -> Report:
        from .containers import MAX_MEMBERS, convert_child
        rep = Report(self.id, self.name)
        view, raw_mode = data, None
        cooked = raw_to_cooked(data)
        if cooked:
            view, raw_mode = cooked
            rep.warn(f"raw 2352-byte sector image (mode {raw_mode}); offsets below refer to the 2048-byte user-data view")
        try:
            iso = parse_iso(view)
        except (IsoError, struct.error, IndexError) as e:
            rep.errors.append({"converter": self.id, "error": str(e)})
            rep.data = {"raw": Blob(data, 0, "not decodable as ISO 9660")}
            return rep
        for w in iso.pop("warnings"):
            rep.warn(w)
        cov, img = iso.pop("_cov"), iso.pop("_img")
        bs = iso["block_size"]
        pvd = iso["pvd"]
        jmap = {}
        if iso["joliet"]:
            for f in iso["joliet"]["files"]:
                jmap[f["extent"]] = f["path"]
        listing = []
        converted = 0
        boot_cat = iso["el_torito"]["sector"] if iso["el_torito"] else None
        from .psp import KEEP_BODIES, psp_disc_info
        psp_bodies = {}
        for f in iso["files"]:
            body = b"".join(img.extent(lba, size, f["path"]) for lba, size in f["extents"])
            if f["path"].upper() in KEEP_BODIES:
                psp_bodies[f["path"].upper()] = body
            for lba, size in f["extents"]:
                cov.mark(lba * bs, size, f"file {f['path']}")
            item = {"path": f["path"], "size": f["size"], "extent": f["extent"], "offset": f["extent"] * bs, "recorded": f["recorded"],
                    "iso_name": f["iso_name"]}
            if f["extent"] in jmap:
                item["joliet_path"] = jmap[f["extent"]]
            if len(f["extents"]) > 1:
                item["extents"] = f["extents"]
            for k in ("hidden", "multi_extent"):
                if f.get(k):
                    item[k] = True
            rr = f.get("rock_ridge") or {}
            for k in ("mode", "uid", "gid", "nlink", "symlink", "times", "device", "zisofs"):
                if k in rr:
                    item[k] = rr[k]
            if len(body) < f["size"]:
                item["truncated"] = True
            if boot_cat is not None and f["extent"] == boot_cat:
                item["el_torito_boot_catalog"] = True
            if f["path"].upper() == "/PSP_GAME/SYSDIR/BOOT.BIN" and body and body.count(0) == len(body):
                item["zero_filled"] = True
            if "symlink" in rr or f["size"] == 0:
                listing.append(item)
                continue
            if converted < MAX_MEMBERS:
                child = convert_child(body, f"{path}!/{f['path'].lstrip('/')}", opts)
                item["child"] = len(rep.children)
                item["detected"] = child.format_id
                rep.children.append(child)
                converted += 1
            else:
                item["raw"] = Blob(body, f["extent"] * bs, f["path"])
            listing.append(item)
        if converted >= MAX_MEMBERS:
            rep.warn(f"only the first {MAX_MEMBERS} files were converted as children (the rest kept raw)")
        # boot images
        boot = iso["el_torito"]
        if boot:
            for e in boot["entries"]:
                n = e["sector_count"] * 512 if e["sector_count"] else SECTOR
                b = img.extent(e["load_rba"], n, "El Torito boot image")
                e["image_sha256"] = hashlib.sha256(b).hexdigest()
                e["image_size"] = len(b)
                owner = next((x["path"] for x in listing if x["extent"] == e["load_rba"]), None)
                if owner:
                    e["file"] = owner
                else:
                    e["image"] = Blob(b, e["load_rba"] * bs, "boot image")
                    cov.mark(e["load_rba"] * bs, len(b), "El Torito boot image")
        if iso["udf"]:
            from .udf import UdfError, parse_udf
            try:
                u = parse_udf(view, cov)
                for w in u.pop("warnings"):
                    rep.warn(w)
                by_off = {x["offset"]: x["path"] for x in listing}
                ufiles = []
                for f in u.pop("files"):
                    f.pop("_content", None)
                    if f.get("offset") in by_off:
                        f["iso9660_path"] = by_off[f["offset"]]
                    ufiles.append(f)
                iso["udf"].update(u)
                iso["udf"]["files"] = ufiles
                iso["udf"]["note"] = "UDF tree decoded; file contents are converted once, via the ISO 9660 view (see iso9660_path)"
                only_udf = [f["path"] for f in ufiles if "iso9660_path" not in f and f.get("file_type") == "file"]
                if only_udf:
                    rep.warn(f"{len(only_udf)} UDF files have no ISO 9660 twin (listed under udf.files, not converted): {only_udf[:5]}")
            except (UdfError, struct.error, IndexError) as e:
                rep.warn(f"UDF: {e}")
        sysarea = view[:16 * SECTOR]
        data_out = {"volume_descriptors": iso["volume_descriptors"], "path_tables": iso["path_tables"], "directories": iso["dirs"],
                    "files": listing, "rock_ridge": iso["rock_ridge"], "el_torito": boot, "udf": iso["udf"]}
        if iso["joliet"]:
            data_out["joliet"] = {"level": iso["joliet"]["level"], "directories": iso["joliet"]["dirs"],
                                  "files": [{"path": f["path"], "extent": f["extent"], "size": f["size"]} for f in iso["joliet"]["files"]]}
        if sysarea.strip(b"\0"):
            data_out["system_area"] = Blob(sysarea, 0, "system area (sectors 0-15)")
            if sysarea[510:512] == b"\x55\xaa":
                data_out["system_area_note"] = "MBR boot signature present (isohybrid / hybrid disk image)"
        psp = psp_disc_info(pvd, listing, psp_bodies, iso["dirs"])
        if psp:
            data_out["psp"] = psp
        rep.data = data_out
        for a, b in cov.gaps():
            chunk = view[a:b]
            rep.unparsed.append(Blob(chunk, a, "zero padding" if not chunk.strip(b"\0") else "bytes outside ISO 9660 structures"))
        rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(view)}"
        names = {"system_id", "volume_id", "volume_set_id", "publisher_id", "data_preparer_id", "application_id", "created", "modified"}
        rep.summary = {**{k: pvd.get(k) for k in sorted(names) if pvd.get(k)},
                       "volume_space_size": pvd["volume_space_size"], "block_size": bs, "image_bytes_expected": pvd["volume_space_size"] * bs,
                       "files": len(listing), "directories": len(iso["dirs"]), "total_file_bytes": sum(x["size"] for x in listing),
                       "extensions": [x for x, on in (("Rock Ridge", iso["rock_ridge"] is not None), (f"Joliet level {iso['joliet']['level']}" if iso["joliet"] else "Joliet", bool(iso["joliet"])),
                                                      ("El Torito", bool(boot)), ("UDF" if iso["udf"] and "files" in iso["udf"] else "UDF (not decoded)", bool(iso["udf"]))) if on],
                       "formats": dict(sorted(collections.Counter(c.format_id for c in rep.children).items()))}
        if raw_mode:
            rep.summary["raw_sector_mode"] = raw_mode
        if psp:
            rep.summary["psp"] = psp["summary"]
            for c in psp["checks"]:
                rep.warn(f"PSP: {c}")
            rep.markdown_sections.insert(0, ("PSP disc", "\n".join(f"- **{k}**: {v}" for k, v in psp["summary"].items()) + "\n\n"
                                             + table(psp["layout"], opts)))
        if boot:
            rep.summary["boot"] = [{k: e.get(k) for k in ("bootable", "media", "sector_count", "load_rba", "file") if e.get(k) is not None} for e in boot["entries"]]
        rows = [{k: x.get(k) for k in ("path", "size", "offset", "mode", "symlink", "joliet_path", "detected") if k in x} for x in listing]
        rep.markdown_sections.append(("Files", table(rows, opts)))
        rep.markdown_sections.append(("Volume descriptors", table([{k: v.get(k) for k in ("sector", "type_name", "volume_id", "joliet_level", "boot_system_id") if v.get(k) is not None}
                                                                   for v in iso["volume_descriptors"]], opts)))
        return rep
