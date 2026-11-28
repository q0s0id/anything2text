"""Windows Imaging (WIM / SWM / ESD) files: header (version, flags, chunk size, GUID, part numbers, image count, boot
index), XML data (per-image name, description, counts, sizes, times, Windows info), blob table (resource headers,
part numbers, reference counts, SHA-1), every image's metadata resource (security descriptors with owner / group
SIDs, the dentry tree: names, short names, attributes, times, security ids, hard-link groups, reparse tags +
symlink / junction targets, named data streams) and the integrity table; resources decompressed (stored, XPRESS
Huffman via ``a2t.xpress``, LZX via ``a2t.lzx`` in its WIM variant; solid resources too) and checked against their
SHA-1; every file's data converted as a child (one child per unique blob). LZMS (ESD default) is listed, not decoded.

Layout (little-endian, from Microsoft's WIM format documentation "Windows Imaging File Format (WIM)" and the open
format notes shipped with wimlib; no wimlib code was copied):

* header (208 bytes): "MSWIM\\0\\0\\0", u32 header size, u32 version (0x10d00; 0xe00 = solid-capable), u32 flags,
  u32 chunk size, 16-byte GUID, u16 part number, u16 total parts, u32 image count, resource headers of the blob
  ("offset") table, XML data and boot metadata, u32 boot index, resource header of the integrity table;
* resource header (24 bytes): 7-byte stored size + 1 flag byte (1 free, 2 metadata, 4 compressed, 8 spanned,
  0x10 solid), u64 offset, u64 original size;
* compressed (non-solid) resource: chunk table of (chunks - 1) u32 offsets (u64 when the original size >= 4 GiB),
  relative to the table end, then the chunks; a chunk whose stored size equals its original size is stored raw;
* solid resource: u64 original size, u32 chunk size, u32 compression (1 XPRESS, 2 LZX, 3 LZMS), one u32
  compressed size per chunk, chunks; blobs inside it have the solid flag, offset = offset in the uncompressed data;
* blob table entry (50 bytes): resource header, u16 part number, u32 reference count, 20-byte SHA-1;
* metadata resource: security data (u32 total length, u32 count, u64 sizes, descriptors), 8-aligned dentry tree:
  u64 length, u32 attributes, s32 security id, u64 subdirectory offset, 16 unused bytes, 3 FILETIMEs, SHA-1, u32,
  reparse tag + flags or hard-link group id (8 bytes), u16 extra stream count, u16 short name bytes, u16 name bytes,
  UTF-16LE names; extra stream entries (u64 length, u64, SHA-1, u16 name bytes, name) follow; a directory's
  children are a list ended by a zero length."""
from __future__ import annotations

import hashlib
import struct
import time
import xml.etree.ElementTree as ET

from .. import budget, lzx, xpress
from ..core import Blob, Report
from ..markdown import table
from ..registry import register
from .containers import convert_child

MAGIC = b"MSWIM\0\0\0"
HDR_FLAGS = [(0x1, "RESERVED"), (0x2, "COMPRESSION"), (0x4, "READONLY"), (0x8, "SPANNED"), (0x10, "RESOURCE_ONLY"),
             (0x20, "METADATA_ONLY"), (0x40, "WRITE_IN_PROGRESS"), (0x80, "RP_FIX"), (0x10000, "COMPRESS_RESERVED"),
             (0x20000, "COMPRESS_XPRESS"), (0x40000, "COMPRESS_LZX"), (0x80000, "COMPRESS_LZMS"),
             (0x200000, "COMPRESS_XPRESS2")]
RES_FREE, RES_METADATA, RES_COMPRESSED, RES_SPANNED, RES_SOLID = 1, 2, 4, 8, 0x10
SOLID_MAGIC = 0x100000000
SOLID_COMP = {0: "none", 1: "XPRESS", 2: "LZX", 3: "LZMS"}
ATTRS = [(0x1, "READONLY"), (0x2, "HIDDEN"), (0x4, "SYSTEM"), (0x10, "DIRECTORY"), (0x20, "ARCHIVE"),
         (0x40, "DEVICE"), (0x80, "NORMAL"), (0x100, "TEMPORARY"), (0x200, "SPARSE_FILE"), (0x400, "REPARSE_POINT"),
         (0x800, "COMPRESSED"), (0x1000, "OFFLINE"), (0x2000, "NOT_CONTENT_INDEXED"), (0x4000, "ENCRYPTED"),
         (0x8000, "INTEGRITY_STREAM"), (0x10000, "VIRTUAL"), (0x20000, "NO_SCRUB_DATA")]
REPARSE_TAGS = {0xA000000C: "SYMLINK", 0xA0000003: "MOUNT_POINT", 0x80000017: "WOF", 0x8000001B: "APPEXECLINK",
                0x80000013: "DEDUP", 0x9000001A: "CLOUD", 0x80000014: "NFS", 0x8000000A: "DFS", 0x80000012: "DFSR"}
SD_CONTROL = [(0x1, "OWNER_DEFAULTED"), (0x2, "GROUP_DEFAULTED"), (0x4, "DACL_PRESENT"), (0x8, "DACL_DEFAULTED"),
              (0x10, "SACL_PRESENT"), (0x20, "SACL_DEFAULTED"), (0x400, "DACL_AUTO_INHERITED"),
              (0x800, "SACL_AUTO_INHERITED"), (0x1000, "DACL_PROTECTED"), (0x2000, "SACL_PROTECTED"),
              (0x8000, "SELF_RELATIVE")]
ZERO_HASH = bytes(20)
MAX_DENTRIES = 1_000_000
MAX_DEPTH = 256
MAX_CHUNK = 1 << 26


class WimError(ValueError):
    pass


def _names(v, table_):
    return [n for b, n in table_ if v & b]


def filetime(ft):
    if not ft:
        return None
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ft / 1e7 - 11644473600)) + f".{ft % 10000000:07d}Z"
    except (OverflowError, OSError, ValueError):
        return f"raw:{ft}"


def reshdr(d, o):
    v = int.from_bytes(d[o:o + 7], "little")
    flags = d[o + 7]
    off, orig = struct.unpack_from("<QQ", d, o + 8)
    return {"size_in_wim": v, "flags": flags, "flag_names": _names(flags, [(1, "FREE"), (2, "METADATA"), (4, "COMPRESSED"),
                                                                           (8, "SPANNED"), (16, "SOLID")]),
            "offset": off, "original_size": orig}


def parse_header(d) -> dict:
    if d[:8] != MAGIC:
        raise WimError("no MSWIM magic")
    if len(d) < 208:
        raise WimError("header truncated")
    hsize, ver, flags, chunk = struct.unpack_from("<IIII", d, 8)
    if hsize < 208 or hsize > 4096:
        raise WimError(f"header size {hsize} invalid")
    part, parts, nimg = struct.unpack_from("<HHI", d, 40)
    h = {"header_size": hsize, "version": f"0x{ver:x}", "solid_capable": ver == 0xE00, "flags": f"0x{flags:x}",
         "flag_names": _names(flags, HDR_FLAGS), "chunk_size": chunk, "guid": bytes(d[24:40]).hex(),
         "part_number": part, "total_parts": parts, "image_count": nimg,
         "blob_table": reshdr(d, 48), "xml_data": reshdr(d, 72), "boot_metadata": reshdr(d, 96),
         "boot_index": struct.unpack_from("<I", d, 120)[0], "integrity_table": reshdr(d, 124)}
    if flags & 0x80000:
        h["compression"] = "LZMS"
    elif flags & 0x40000:
        h["compression"] = "LZX"
    elif flags & 0x20000 or flags & 0x200000:
        h["compression"] = "XPRESS"
    else:
        h["compression"] = "none"
    h["_flags"] = flags
    return h


def _chunk_decode(comp, raw, usize, chunk_size):
    if len(raw) == usize:
        return bytes(raw)
    if comp == "XPRESS":
        try:
            return xpress.decompress(raw, usize)
        except xpress.XpressError as ex:
            raise WimError(f"XPRESS chunk damaged: {ex}") from None
    if comp == "LZX":
        wb = max(15, (chunk_size - 1).bit_length())
        if wb > 21:
            raise WimError(f"LZX chunk size {chunk_size} above 2 MiB")
        try:
            out = lzx.decompress(raw, usize, wb, wim=True)
        except lzx.LzxError as ex:
            raise WimError(f"LZX chunk damaged: {ex}") from None
        if len(out) != usize:
            raise WimError(f"LZX chunk decoded to {len(out)} bytes, expected {usize}")
        return out
    raise WimError(f"{comp} compression is not supported")


def read_resource(d, rh, comp, chunk_size, cap) -> bytes:
    """Uncompressed bytes of a non-solid resource."""
    off, size, orig = rh["offset"], rh["size_in_wim"], rh["original_size"]
    if off + size > len(d):
        raise WimError(f"resource at {off} (+{size}) runs past the end of the file")
    if orig > cap:
        raise budget_error(orig, cap)
    if not rh["flags"] & RES_COMPRESSED:
        if size != orig:
            raise WimError(f"uncompressed resource stored size {size} != original size {orig}")
        return bytes(d[off:off + size])
    if comp == "none":
        raise WimError("compressed resource in a WIM without a compression type")
    if not chunk_size or chunk_size > MAX_CHUNK or chunk_size & (chunk_size - 1):
        raise WimError(f"chunk size {chunk_size} invalid")
    if orig == 0:
        return b""
    n = -(-orig // chunk_size)
    es = 8 if orig > 0xFFFFFFFF else 4
    tsize = (n - 1) * es
    if tsize > size:
        raise WimError("chunk table larger than the resource")
    offs = [0] + [int.from_bytes(d[off + i * es:off + i * es + es], "little") for i in range(n - 1)]
    data_start = off + tsize
    data_len = size - tsize
    offs.append(data_len)
    out = bytearray()
    for i in range(n):
        a, b = offs[i], offs[i + 1]
        if not (0 <= a <= b <= data_len):
            raise WimError(f"chunk {i}: bad chunk table offsets {a}..{b}")
        usize = min(chunk_size, orig - i * chunk_size)
        if b - a > usize:
            raise WimError(f"chunk {i}: stored size {b - a} above its original size {usize}")
        out += _chunk_decode(comp, d[data_start + a:data_start + b], usize, chunk_size)
    return bytes(out)


def solid_header(d, rh) -> dict:
    off, size = rh["offset"], rh["size_in_wim"]
    if off + size > len(d) or size < 16:
        raise WimError(f"solid resource at {off} (+{size}) outside the file")
    orig, chunk, cf = struct.unpack_from("<QII", d, off)
    return {"offset": off, "stored_size": size, "original_size": orig, "chunk_size": chunk,
            "compression": SOLID_COMP.get(cf, f"unknown ({cf})")}


def read_solid(d, info, cap) -> bytes:
    off, size, orig, chunk = info["offset"], info["stored_size"], info["original_size"], info["chunk_size"]
    if orig > cap:
        raise budget_error(orig, cap)
    if not chunk or chunk > MAX_CHUNK or chunk & (chunk - 1):
        raise WimError(f"solid chunk size {chunk} invalid")
    n = -(-orig // chunk) if orig else 0
    if 16 + 4 * n > size:
        raise WimError("solid chunk table larger than the resource")
    sizes = struct.unpack_from(f"<{n}I", d, off + 16)
    info["chunks"] = n
    p = off + 16 + 4 * n
    end = off + size
    out = bytearray()
    for i, cs in enumerate(sizes):
        usize = min(chunk, orig - i * chunk)
        if p + cs > end or cs > usize:
            raise WimError(f"solid chunk {i}: bad compressed size {cs}")
        out += _chunk_decode(info["compression"], d[p:p + cs], usize, chunk)
        p += cs
    return bytes(out)


class _Budget(WimError):
    pass


def budget_error(n, cap):
    return _Budget(f"resource of {n} bytes above the decompression budget ({cap})")


def parse_blob_table(raw) -> list:
    out = []
    for i in range(len(raw) // 50):
        o = i * 50
        e = reshdr(raw, o)
        e["part_number"], e["refcount"] = struct.unpack_from("<HI", raw, o + 24)
        e["sha1"] = bytes(raw[o + 30:o + 50]).hex()
        out.append(e)
    return out


def _sid(b, o):
    if o + 8 > len(b):
        return None
    rev, cnt = b[o], b[o + 1]
    auth = int.from_bytes(b[o + 2:o + 8], "big")
    if o + 8 + 4 * cnt > len(b):
        return None
    subs = struct.unpack_from(f"<{cnt}I", b, o + 8)
    return "S-%d-%d" % (rev, auth) + "".join(f"-{s}" for s in subs)


def parse_sd(b) -> dict:
    r = {"size": len(b), "sha256": hashlib.sha256(b).hexdigest()}
    if len(b) < 20:
        r["problem"] = "too short"
        return r
    rev, _, ctl, o_own, o_grp, o_sacl, o_dacl = struct.unpack_from("<BBHIIII", b, 0)
    r.update({"revision": rev, "control": _names(ctl, SD_CONTROL)})
    if o_own:
        r["owner"] = _sid(b, o_own)
    if o_grp:
        r["group"] = _sid(b, o_grp)
    for k, o in (("dacl", o_dacl), ("sacl", o_sacl)):
        if o and o + 8 <= len(b):
            r[k + "_aces"] = struct.unpack_from("<H", b, o + 4)[0]
    r["hex"] = b.hex()
    return r


def _u16name(b, o, n):
    return bytes(b[o:o + n]).decode("utf-16-le", "surrogatepass").encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def parse_reparse(tag, b) -> dict:
    r = {"tag": REPARSE_TAGS.get(tag, f"0x{tag:08x}"), "tag_value": f"0x{tag:08x}", "data_size": len(b), "hex": b.hex()}
    try:
        if tag in (0xA000000C, 0xA0000003):
            so, sl, po, pl = struct.unpack_from("<HHHH", b, 0)
            base = 8
            if tag == 0xA000000C:
                r["relative"] = bool(struct.unpack_from("<I", b, 8)[0] & 1)
                base = 12
            r["substitute_name"] = _u16name(b, base + so, sl)
            r["print_name"] = _u16name(b, base + po, pl)
    except struct.error:
        r["problem"] = "reparse data truncated"
    return r


def parse_metadata(m, problems) -> tuple[list, dict]:
    """-> (security descriptors, root dentry dict)."""
    total, cnt = struct.unpack_from("<II", m, 0)
    sec = []
    if total:
        if total < 8 + 8 * cnt or total > len(m):
            raise WimError(f"security data length {total} invalid for {cnt} descriptors")
        sizes = struct.unpack_from(f"<{cnt}Q", m, 8)
        p = 8 + 8 * cnt
        for s in sizes:
            if p + s > total:
                problems.append("security descriptor past the security data")
                break
            sec.append(parse_sd(bytes(m[p:p + s])))
            p += s
    root_off = (max(total, 8) + 7) & ~7
    count = [0]
    seen = set()

    def dentry(o, depth):
        if o + 102 > len(m):
            raise WimError(f"dentry at {o} truncated")
        ln, attr, secid, sub = struct.unpack_from("<QIiQ", m, o)
        if ln < 102 or o + ln > len(m):
            raise WimError(f"dentry at {o}: length {ln} invalid")
        ct, at, wt = struct.unpack_from("<QQQ", m, o + 40)
        h = bytes(m[o + 64:o + 84])
        unk, = struct.unpack_from("<I", m, o + 84)
        nstreams, snb, nb = struct.unpack_from("<HHH", m, o + 96)
        p = o + 102
        if p + nb + snb > o + ln:
            raise WimError(f"dentry at {o}: names past the entry")
        name = _u16name(m, p, nb)
        p += nb + (2 if nb else 0)
        short = _u16name(m, p, snb)
        p += snb + (2 if snb else 0)
        e = {"name": name, "attributes": f"0x{attr:x}", "attribute_names": _names(attr, ATTRS), "security_id": secid,
             "created": filetime(ct), "accessed": filetime(at), "modified": filetime(wt), "_hash": h, "_offset": o}
        if short:
            e["short_name"] = short
        if unk:
            e["unknown_0x54"] = unk
        if attr & 0x400:
            e["_reparse_tag"], e["reparse_flags"] = struct.unpack_from("<IxxH", m, o + 88)
        else:
            g, = struct.unpack_from("<Q", m, o + 88)
            if g:
                e["hard_link_group"] = f"0x{g:x}"
        tail = bytes(m[(p + 7) & ~7:o + ln]) if (p + 7) & ~7 < o + ln else b""
        if tail.strip(b"\0"):
            e["tagged_items_hex"] = tail.hex()
        q = (o + ln + 7) & ~7
        streams = []
        for _ in range(nstreams):
            if q + 38 > len(m):
                raise WimError(f"stream entry at {q} truncated")
            sl, = struct.unpack_from("<Q", m, q)
            if sl < 38 or q + sl > len(m):
                raise WimError(f"stream entry at {q}: length {sl} invalid")
            sh = bytes(m[q + 16:q + 36])
            snl, = struct.unpack_from("<H", m, q + 36)
            streams.append({"name": _u16name(m, q + 38, snl), "_hash": sh})
            q = (q + sl + 7) & ~7
        e["_streams"] = streams
        e["_end"] = q
        count[0] += 1
        if count[0] > MAX_DENTRIES:
            raise WimError("too many dentries")
        if attr & 0x10 and sub:
            if sub in seen or depth > MAX_DEPTH:
                problems.append(f"directory loop / depth limit at {name!r}")
            else:
                seen.add(sub)
                kids = []
                c = sub
                while c + 8 <= len(m):
                    cl, = struct.unpack_from("<Q", m, c)
                    if cl < 8:
                        break
                    k = dentry(c, depth + 1)
                    kids.append(k)
                    c = k["_end"]
                e["children"] = kids
        return e

    root = dentry(root_off, 0)
    return sec, root


def parse_xml(raw) -> tuple[str, list, dict]:
    if raw[:2] == b"\xff\xfe":
        raw = raw[2:]
    text = bytes(raw).decode("utf-16-le", "replace").rstrip("\0")
    root = ET.fromstring(text)

    def walk(el):
        kids = list(el)
        if not kids:
            return (el.text or "").strip()
        if {k.tag for k in kids} == {"HIGHPART", "LOWPART"}:
            try:
                return filetime(int(el.findtext("HIGHPART"), 16) << 32 | int(el.findtext("LOWPART"), 16))
            except ValueError:
                pass
        d = {}
        multi = set()
        for k in kids:
            v = walk(k)
            if k.attrib:
                v = {"@" + a: b for a, b in k.attrib.items()} | (v if isinstance(v, dict) else {"#text": v})
            if k.tag in multi:
                d[k.tag].append(v)
            elif k.tag in d:
                d[k.tag] = [d[k.tag], v]
                multi.add(k.tag)
            else:
                d[k.tag] = v
        return d
    images = []
    other = {}
    for k in root:
        if k.tag == "IMAGE":
            v = walk(k)
            v = v if isinstance(v, dict) else {"#text": v}
            images.append({"@INDEX": k.get("INDEX")} | v)
        else:
            other[k.tag] = walk(k)
    return text, images, other


def check_integrity(d, h) -> dict:
    rh = h["integrity_table"]
    r = {"present": bool(rh["offset"])}
    if not rh["offset"]:
        return r
    o = rh["offset"]
    size, n, cs = struct.unpack_from("<III", d, o)
    r.update({"entries": n, "chunk_size": cs})
    if not cs or 12 + 20 * n > rh["size_in_wim"]:
        r["ok"] = False
        r["problem"] = "integrity table header invalid"
        return r
    start = h["header_size"]
    bt = h["blob_table"]
    end = bt["offset"] + bt["size_in_wim"]
    bad = []
    for i in range(n):
        a = start + i * cs
        b = min(a + cs, end)
        if hashlib.sha1(d[a:b]).digest() != d[o + 12 + 20 * i:o + 32 + 20 * i]:
            bad.append(i)
    r["covered"] = [start, end]
    r["ok"] = not bad and -(-(end - start) // cs) == n
    if bad:
        r["bad_chunks"] = bad[:50]
    return r


@register
class WimConverter:
    id = "wim"
    name = "Windows Imaging Format (WIM)"
    extensions = (".wim", ".swm", ".esd")
    description = ("WIM header, XML image info, blob table, per-image dentry trees (names, attributes, times, security "
                   "descriptors, reparse / symlink targets, named streams), integrity table; stored / XPRESS / LZX "
                   "(incl. solid) resources decompressed and SHA-1 verified, files converted as children (LZMS listed).")

    def sniff(self, head, path):
        if head[:8] != MAGIC:
            return 0.0
        try:
            parse_header(head)
            return 0.95
        except (WimError, struct.error):
            return 0.5

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            h = parse_header(data)
        except (WimError, struct.error) as ex:
            rep.errors.append({"converter": self.id, "error": f"bad WIM header: {ex}"})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        flags = h.pop("_flags")
        comp, chunk = h["compression"], h["chunk_size"]
        cap = budget.inflate_cap()
        if h["total_parts"] > 1:
            rep.warn(f"split WIM part {h['part_number']} of {h['total_parts']}: resources in other parts are not available")
        if flags & 0x40:
            rep.warn("WRITE_IN_PROGRESS flag set: the WIM may be incomplete")
        # XML
        xml_text, images_xml, xml_other = None, [], {}
        try:
            xraw = read_resource(data, h["xml_data"], comp, chunk, cap) if h["xml_data"]["offset"] else b""
            if xraw:
                xml_text, images_xml, xml_other = parse_xml(xraw)
        except (WimError, ET.ParseError, ValueError, struct.error) as ex:
            rep.warn(f"XML data not decoded: {ex}")
        # blob table
        try:
            braw = read_resource(data, h["blob_table"], comp, chunk, cap)
            blobs = parse_blob_table(braw)
        except (WimError, struct.error) as ex:
            rep.errors.append({"converter": self.id, "error": f"blob table not readable: {ex}"})
            rep.unparsed.append(Blob(data, 0, "WIM (blob table unreadable)"))
            rep.data = {"header": h, "xml": xml_text, "images_xml": images_xml}
            return rep
        by_hash = {}
        metas = []
        # solid runs: consecutive solid entries; blob offsets index the concatenated uncompressed data of the run's
        # solid resources (wimlib appends write a second resource whose blobs continue the offsets)
        solid_groups = []  # [(resource headers, [blob entries])]
        prev_solid = False
        for e in blobs:
            if e["flags"] & RES_SOLID:
                if not prev_solid:
                    solid_groups.append(([], []))
                prev_solid = True
                if e["original_size"] == SOLID_MAGIC:
                    solid_groups[-1][0].append(e)
                    e["kind"] = "solid resource"
                    continue
                if not solid_groups[-1][0]:
                    e["problem"] = "solid blob without a solid resource"
                    continue
                solid_groups[-1][1].append(e)
            else:
                prev_solid = False
            if e["flags"] & RES_METADATA:
                metas.append(e)
            elif e["sha1"] != "00" * 20:
                by_hash.setdefault(e["sha1"], e)
        cache = {}
        problems = []
        undecoded = []
        solid_info = []

        def blob_bytes(e):
            k = id(e)
            if k in cache:
                return cache[k]
            if e.get("problem"):
                raise WimError(e["problem"])
            if e["part_number"] != h["part_number"]:
                raise WimError(f"blob is in part {e['part_number']}")
            raw = read_resource(data, e, comp, chunk, cap)
            budget.charge(len(raw))
            cache[k] = raw
            return raw

        for ress, members in solid_groups:
            spans = []  # (start, end, info, bytes or WimError)
            at = 0
            for rh in ress:
                try:
                    info = solid_header(data, rh)
                except (WimError, struct.error) as ex:
                    undecoded.append(rh)
                    rep.warn(f"solid resource at {rh['offset']}: {ex}")
                    info = {"offset": rh["offset"], "original_size": 0, "problem": str(ex)}
                    solid_info.append(info)
                    continue
                solid_info.append(info)
                try:
                    raw = read_solid(data, info, cap)
                    budget.charge(len(raw))
                except WimError as ex:
                    raw = ex
                    info["problem"] = str(ex)
                    undecoded.append(rh)
                    rep.warn(f"solid resource at {rh['offset']} ({info['compression']}): {ex}")
                spans.append((at, at + info["original_size"], raw))
                at += info["original_size"]
            for e in members:
                a, b = e["offset"], e["offset"] + e["size_in_wim"]
                parts = []
                for s0, s1, raw in spans:
                    if s1 <= a or s0 >= b:
                        continue
                    if isinstance(raw, Exception):
                        e["problem"] = f"solid resource not decoded: {raw}"
                        break
                    parts.append(raw[max(a, s0) - s0:min(b, s1) - s0])
                if "problem" in e:
                    continue
                piece = b"".join(parts)
                if len(piece) != b - a:
                    e["problem"] = "outside the solid resource data"
                else:
                    cache[id(e)] = piece
        # verify blob hashes
        verified = mism = 0
        for e in blobs:
            if e.get("kind") == "solid resource":
                continue
            try:
                raw = blob_bytes(e)
            except WimError as ex:
                e.setdefault("problem", str(ex))
                continue
            ok = hashlib.sha1(raw).hexdigest() == e["sha1"]
            e["sha1_ok"] = ok
            if ok:
                verified += 1
            else:
                mism += 1
                problems.append(f"blob at {e['offset']}: SHA-1 mismatch")
        undec = [e for e in blobs if e.get("problem")]
        for e in undec[:20]:
            rep.warn(f"blob {e['sha1'][:12]} at {e['offset']}: {e['problem']}")
        # images
        images = []
        rows = []
        child_of = {}
        multi = len(metas) > 1
        for idx, me in enumerate(metas, 1):
            img = {"index": idx, "metadata": {k: me[k] for k in ("offset", "size_in_wim", "original_size", "sha1")}}
            if idx <= len(images_xml):
                img["xml"] = images_xml[idx - 1]
            images.append(img)
            try:
                mraw = blob_bytes(me)
                sec, root = parse_metadata(mraw, problems)
            except (WimError, struct.error) as ex:
                img["problem"] = f"metadata not decoded: {ex}"
                rep.warn(f"image {idx}: {img['problem']}")
                continue
            img["security_descriptors"] = sec
            files = []
            img["counts"] = {"directories": 0, "files": 0, "reparse_points": 0, "named_streams": 0}

            def visit(e, parent):
                p = f"{parent}/{e['name']}" if e is not root else ""
                e.pop("_offset", None)
                e.pop("_end", None)
                h_ = e.pop("_hash")
                streams = e.pop("_streams")
                tag = e.pop("_reparse_tag", None)
                is_rp = tag is not None
                unnamed = h_
                named = []
                rp_hash = None
                if is_rp:
                    rp_hash = h_
                    unnamed = ZERO_HASH
                for s in streams:
                    if not s["name"]:
                        if is_rp and rp_hash == ZERO_HASH:
                            rp_hash = s["_hash"]
                        elif is_rp:
                            unnamed = s["_hash"]
                        else:
                            unnamed = s["_hash"] if unnamed == ZERO_HASH else unnamed
                    else:
                        named.append(s)
                item = {"path": p or "/", **e}
                item.pop("children", None)
                if is_rp:
                    img["counts"]["reparse_points"] += 1
                    rb = None
                    if rp_hash != ZERO_HASH and rp_hash.hex() in by_hash:
                        try:
                            rb = blob_bytes(by_hash[rp_hash.hex()])
                        except WimError:
                            rb = None
                    item["reparse"] = parse_reparse(tag, rb) if rb is not None else {
                        "tag": REPARSE_TAGS.get(tag, f"0x{tag:08x}"), "tag_value": f"0x{tag:08x}", "data": "missing"}
                    if rp_hash != ZERO_HASH:
                        item["reparse"]["sha1"] = rp_hash.hex()
                isdir = "DIRECTORY" in e["attribute_names"]
                img["counts"]["directories" if isdir else "files"] += 1
                item["streams"] = []
                for sname, sh in [("", unnamed)] + [(s["name"], s["_hash"]) for s in named]:
                    if sname:
                        img["counts"]["named_streams"] += 1
                    if sh == ZERO_HASH:
                        if not isdir and not sname:
                            item["size"] = 0
                        continue
                    be = by_hash.get(sh.hex())
                    st = {"name": sname, "sha1": sh.hex(), "size": be["original_size"] or be["size_in_wim"] if be else None}
                    if not sname:
                        item["size"] = st["size"]
                    if be is None:
                        st["problem"] = "blob not in the blob table"
                    else:
                        cpath = f"{path}!/" + (f"{idx}/" if multi else "") + p.lstrip("/") + (f":{sname}" if sname else "")
                        if id(be) in child_of:
                            ci = child_of[id(be)]
                            st["child"] = ci
                            st["detected"] = rep.children[ci].format_id
                            st["same_data_as"] = rep.children[ci].source.get("path")
                        else:
                            try:
                                raw = blob_bytes(be)
                            except WimError as ex:
                                st["problem"] = str(ex)
                            else:
                                ch = convert_child(raw, cpath, opts)
                                child_of[id(be)] = len(rep.children)
                                st["child"] = len(rep.children)
                                st["detected"] = ch.format_id
                                rep.children.append(ch)
                    item["streams"].append(st)
                files.append(item)
                rows.append({"image": idx, "path": item["path"], "size": item.get("size"),
                             "attributes": ",".join(a for a in e["attribute_names"]) or e["attributes"],
                             "modified": e["modified"], "detected": next((s.get("detected") for s in item["streams"]
                                                                         if "detected" in s), None),
                             "target": item.get("reparse", {}).get("print_name")})
                for k in e.get("children", []):
                    visit(k, p)
            visit(root, "")
            img["files"] = files
        for pr in problems[:20]:
            rep.warn(pr)
        integ = check_integrity(data, h)
        if integ.get("present") and not integ.get("ok"):
            rep.warn("integrity table does not match the file")
        if undecoded or undec:
            rep.unparsed.append(Blob(data, 0, "WIM (some resources not decoded)"))
        comps = sorted({comp} | {s["compression"] for s in solid_info}) if blobs else [comp]
        rep.data = {"header": h, "blob_table": blobs, "solid_resources": solid_info, "images": images,
                    "xml_other": xml_other, "integrity": integ, "xml": xml_text}
        rep.summary = {"container": "WIM", "version": h["version"], "images": len(metas), "compression": comps,
                       "chunk_size": chunk, "blobs": len(blobs), "blobs_sha1_verified": verified,
                       "blobs_sha1_mismatched": mism, "blobs_not_decoded": len(undec),
                       "integrity_ok": integ.get("ok") if integ["present"] else None,
                       "boot_index": h["boot_index"], "part": f"{h['part_number']}/{h['total_parts']}",
                       "image_names": [(i.get("xml") or {}).get("NAME") for i in images]}
        rep.markdown_sections.append(("Images", table([{"index": i["index"], "name": (i.get("xml") or {}).get("NAME"),
                                                        **i.get("counts", {}), "problem": i.get("problem")}
                                                       for i in images], opts)))
        rep.markdown_sections.append(("Files", table(rows[:5000], opts)))
        return rep
