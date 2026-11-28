"""lzop (.lzo / .tzo) files: header (version, library version, version needed, method, level, flags, filter, mode,
mtime, name, header checksum, extra field), every block (sizes, adler32 / crc32 of the uncompressed and compressed
data, verified), LZO1X blocks decoded with the clean-room ``a2t.lzo`` decoder, payload converted as a child.

Layout (big-endian, from lzop's documented/observed file format): magic 89 'LZO' 00 0D 0A 1A 0A; u16 version;
u16 lib_version; [u16 version_needed if version >= 0x0940]; u8 method; [u8 level if version >= 0x0940]; u32 flags;
[u32 filter if F_H_FILTER]; u32 mode; u32 mtime_low; [u32 mtime_high if version >= 0x0940]; u8 name_len + name;
u32 header checksum (adler32, or crc32 with F_H_CRC32, over everything after the magic); [u32 len + extra + u32
checksum if F_H_EXTRA_FIELD]. Blocks: u32 dst_len (0 = end), u32 src_len, [u32 adler32(data) if F_ADLER32_D],
[u32 crc32(data) if F_CRC32_D], and when src_len < dst_len [u32 adler32(comp) if F_ADLER32_C] [u32 crc32(comp) if
F_CRC32_C]; then src_len bytes (stored when src_len == dst_len)."""
from __future__ import annotations

import hashlib
import os
import struct
import time
import zlib

from .. import budget
from ..core import Blob, Report
from ..lzo import LzoError, LzoOutputLimit, decompress as lzo_decompress
from ..markdown import table
from ..registry import register
from .containers import convert_child

MAGIC = b"\x89LZO\x00\r\n\x1a\n"
MAX_BLOCK = 64 << 20
F_ADLER32_D, F_ADLER32_C, F_STDIN, F_STDOUT, F_NAME_DEFAULT, F_DOSISH = 0x1, 0x2, 0x4, 0x8, 0x10, 0x20
F_H_EXTRA_FIELD, F_H_GMTDIFF, F_CRC32_D, F_CRC32_C, F_MULTIPART, F_H_FILTER, F_H_CRC32, F_H_PATH = (
    0x40, 0x80, 0x100, 0x200, 0x400, 0x800, 0x1000, 0x2000)
FLAG_NAMES = [(F_ADLER32_D, "ADLER32_D"), (F_ADLER32_C, "ADLER32_C"), (F_STDIN, "STDIN"), (F_STDOUT, "STDOUT"),
              (F_NAME_DEFAULT, "NAME_DEFAULT"), (F_DOSISH, "DOSISH"), (F_H_EXTRA_FIELD, "H_EXTRA_FIELD"),
              (F_H_GMTDIFF, "H_GMTDIFF"), (F_CRC32_D, "CRC32_D"), (F_CRC32_C, "CRC32_C"), (F_MULTIPART, "MULTIPART"),
              (F_H_FILTER, "H_FILTER"), (F_H_CRC32, "H_CRC32"), (F_H_PATH, "H_PATH")]
KNOWN_FLAGS = 0x3FFF
METHODS = {1: "LZO1X-1", 2: "LZO1X-1(15)", 3: "LZO1X-999", 0x1A: "NRV1A", 0x1B: "NRV1B", 0x2A: "NRV2A",
           0x2B: "NRV2B", 0x2D: "NRV2D", 0x80: "zlib"}
LZO_METHODS = (1, 2, 3)
OS_NAMES = {0: "FAT", 1: "Amiga", 2: "VMS", 3: "Unix", 4: "VM/CMS", 5: "Atari", 6: "OS/2", 7: "Mac OS 9",
            8: "Z-System", 9: "CP/M", 10: "TOPS-20", 11: "NTFS", 12: "QDOS", 13: "Acorn", 14: "VFAT", 15: "MFS",
            16: "BeOS", 17: "Tandem"}
CHARSETS = {0: "native", 1: "latin-1", 2: "DOS", 3: "Win32", 4: "Win16", 5: "UTF-8"}


class LzopError(ValueError):
    pass


def _adler(b):
    return zlib.adler32(b) & 0xFFFFFFFF


def _crc(b):
    return zlib.crc32(b) & 0xFFFFFFFF


def _utc(t):
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    except (OverflowError, OSError, ValueError):
        return None


def parse_header(d, o: int = 0) -> tuple[dict, int]:
    """-> (header dict, offset of the first block header). Raises LzopError / struct.error."""
    if d[o:o + 9] != MAGIC:
        raise LzopError("no lzop magic")
    p = o + 9
    ver, libver = struct.unpack_from(">HH", d, p)
    p += 4
    h = {"version": f"0x{ver:04x}",
         "lib_version": f"0x{libver:04x}"}
    if ver < 0x0900:
        raise LzopError(f"lzop version 0x{ver:04x} too old / not lzop")
    if ver >= 0x0940:
        h["version_needed"] = f"0x{struct.unpack_from('>H', d, p)[0]:04x}"
        p += 2
    method = d[p]
    p += 1
    h["method"] = METHODS.get(method, f"unknown ({method})")
    h["method_id"] = method
    if ver >= 0x0940:
        h["level"] = d[p]
        p += 1
    flags, = struct.unpack_from(">I", d, p)
    p += 4
    h["flags"] = f"0x{flags:08x}"
    h["flag_names"] = [n for b, n in FLAG_NAMES if flags & b]
    h["os"] = OS_NAMES.get(flags >> 24, flags >> 24)
    h["charset"] = CHARSETS.get((flags >> 20) & 0xF, (flags >> 20) & 0xF)
    if flags & 0x000FC000:
        h["unknown_flag_bits"] = f"0x{flags & 0x000FC000:08x}"
    h["_flags"] = flags
    if flags & F_H_FILTER:
        h["filter"] = struct.unpack_from(">I", d, p)[0]
        p += 4
    mode, mlo = struct.unpack_from(">II", d, p)
    p += 8
    mhi = 0
    if ver >= 0x0940:
        mhi, = struct.unpack_from(">I", d, p)
        p += 4
    h["mode"] = oct(mode) if mode else None
    mtime = mlo | (mhi << 32)
    h["mtime"] = mtime or None
    h["mtime_utc"] = _utc(mtime) if mtime else None
    nl = d[p]
    p += 1
    if p + nl > len(d):
        raise LzopError("header truncated (name)")
    name = bytes(d[p:p + nl])
    p += nl
    try:
        h["name"] = name.decode("utf-8") if nl else None
    except UnicodeDecodeError:
        h["name"] = name.decode("latin-1")
        h["name_hex"] = name.hex()
    stored, = struct.unpack_from(">I", d, p)
    calc = (_crc if flags & F_H_CRC32 else _adler)(bytes(d[o + 9:p]))
    h["header_checksum"] = {"type": "crc32" if flags & F_H_CRC32 else "adler32", "stored": f"{stored:08x}",
                            "ok": stored == calc}
    p += 4
    if flags & F_H_EXTRA_FIELD:
        xl, = struct.unpack_from(">I", d, p)
        if p + 4 + xl + 4 > len(d):
            raise LzopError("header truncated (extra field)")
        extra = bytes(d[p + 4:p + 4 + xl])
        xs, = struct.unpack_from(">I", d, p + 4 + xl)
        xc = (_crc if flags & F_H_CRC32 else _adler)(bytes(d[p:p + 4 + xl]))
        h["extra_field"] = {"length": xl, "hex": extra[:4096].hex(), "checksum_ok": xs == xc}
        p += 8 + xl
    h["header_length"] = p - o
    return h, p


def block_header(d, p: int, flags: int):
    """-> (dst_len, src_len, {checksums}, data offset) or (0, 0, {}, p + 4) at the end marker."""
    dst, = struct.unpack_from(">I", d, p)
    if dst == 0:
        return 0, 0, {}, p + 4
    src, = struct.unpack_from(">I", d, p + 4)
    p += 8
    sums = {}
    if flags & F_ADLER32_D:
        sums["adler32_d"] = struct.unpack_from(">I", d, p)[0]
        p += 4
    if flags & F_CRC32_D:
        sums["crc32_d"] = struct.unpack_from(">I", d, p)[0]
        p += 4
    if src < dst:
        if flags & F_ADLER32_C:
            sums["adler32_c"] = struct.unpack_from(">I", d, p)[0]
            p += 4
        if flags & F_CRC32_C:
            sums["crc32_c"] = struct.unpack_from(">I", d, p)[0]
            p += 4
    return dst, src, sums, p


def walk(d, o: int = 0):
    """Structural walk (no decompression): -> (total length, info). Used by carving. Raises LzopError / struct.error."""
    h, p = parse_header(d, o)
    if not h["header_checksum"]["ok"]:
        raise LzopError("header checksum mismatch")
    flags = h["_flags"]
    blocks = usize = 0
    while True:
        dst, src, _, q = block_header(d, p, flags)
        if dst == 0:
            return q - o, {"method": h["method"], "name": h["name"], "blocks": blocks, "uncompressed_size": usize}
        if dst > MAX_BLOCK or src == 0 or src > dst or q + src > len(d):
            raise LzopError(f"bad block at {p}")
        blocks += 1
        usize += dst
        p = q + src


def _check(sums, key, fn, buf, problems, label):
    if key not in sums:
        return None
    ok = fn(buf) == sums[key]
    if not ok:
        problems.append(f"{label}: {key} mismatch (stored {sums[key]:08x}, computed {fn(buf):08x})")
    return ok


@register
class LzopConverter:
    id = "lzop"
    name = "lzop compressed file (.lzo)"
    extensions = (".lzo", ".tzo", ".lzop")
    description = ("lzop header (version, method, level, flags, OS, mode, mtime, name, header checksum, extra field), every "
                   "block with adler32 / crc32 checks, LZO1X blocks decoded by a clean-room pure-Python decoder, payload "
                   "converted as a child.")

    def sniff(self, head, path):
        return 0.95 if head[:9] == MAGIC else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        base = os.path.basename(path)
        low = base.lower()
        inner = base[:-4] + ".tar" if low.endswith(".tzo") else (base.rsplit(".", 1)[0] if "." in base else base + ".out")
        out = bytearray()
        members = []
        pos = 0
        cap = budget.inflate_cap()
        stop = False
        while not stop and data[pos:pos + 9] == MAGIC:
            try:
                h, p = parse_header(data, pos)
            except (LzopError, struct.error, IndexError) as ex:
                rep.errors.append({"converter": self.id, "error": f"lzop header at {pos} damaged: {ex}"})
                rep.unparsed.append(Blob(data[pos:], pos, "undecodable lzop header"))
                break
            flags = h.pop("_flags")
            if not h["header_checksum"]["ok"]:
                rep.warn(f"lzop header at {pos}: {h['header_checksum']['type']} mismatch")
            if h.get("extra_field") and not h["extra_field"]["checksum_ok"]:
                rep.warn(f"lzop header at {pos}: extra field checksum mismatch")
            if "filter" in h:
                rep.warn(f"lzop filter {h['filter']} is not reversed (payload is the filtered data)")
            m = {"offset": pos, "header": h, "blocks": []}
            members.append(m)
            if h.get("name"):
                inner = h["name"].replace("\\", "/").rsplit("/", 1)[-1] or inner
            problems = []
            mstart = len(out)
            while True:
                try:
                    dst, src, sums, q = block_header(data, p, flags)
                except struct.error:
                    rep.warn(f"lzop file truncated at {p} (no end-of-file block)")
                    m["truncated"] = True
                    if p < len(data):
                        rep.unparsed.append(Blob(data[p:], p, "truncated lzop block header"))
                    p = len(data)
                    stop = True
                    break
                if dst == 0:
                    p = q
                    break
                b = {"offset": p, "uncompressed": dst, "compressed": src, "stored": src == dst}
                b.update({k: f"{v:08x}" for k, v in sums.items()})
                bad = None
                if dst > MAX_BLOCK:
                    bad = f"block size {dst} above lzop's 64 MiB maximum"
                elif src == 0 or src > dst:
                    bad = f"compressed size {src} invalid for uncompressed size {dst}"
                elif q + src > len(data):
                    bad = f"block data truncated ({len(data) - q} of {src} bytes)"
                if bad:
                    b["problem"] = bad
                    m["blocks"].append(b)
                    rep.errors.append({"converter": self.id, "error": f"lzop block at {p}: {bad}"})
                    rep.unparsed.append(Blob(data[p:], p, "undecodable lzop block(s)"))
                    p = len(data)
                    stop = True
                    break
                comp = data[q:q + src]
                if len(out) + dst > cap:
                    m["blocks"].append(b)
                    budget.note(rep, "decompressed bytes per stream / per conversion", cap, inflated=len(out),
                                block_offset=p, kept="partial payload converted; remaining blocks kept raw")
                    rep.unparsed.append(Blob(data[p:], p, "lzop blocks not decompressed (budget)"))
                    m["truncated"] = True
                    p = len(data)
                    stop = True
                    break
                if src < dst:
                    b["checksum_c_ok"] = _check(sums, "adler32_c", _adler, comp, problems, f"block at {p}")
                    c2 = _check(sums, "crc32_c", _crc, comp, problems, f"block at {p}")
                    if c2 is not None:
                        b["checksum_c_ok"] = c2 and b["checksum_c_ok"] is not False
                    if h["method_id"] not in LZO_METHODS:
                        bad = f"method {h['method']} not supported (only LZO1X)"
                    else:
                        try:
                            blk, used = lzo_decompress(comp, dst)
                            if used != src:
                                problems.append(f"block at {p}: {src - used} byte(s) after the LZO end marker")
                            if len(blk) != dst:
                                bad = f"LZO data decoded to {len(blk)} bytes, header says {dst}"
                        except LzoOutputLimit as ex:
                            bad = f"LZO data decodes past {dst} bytes: {ex}"
                        except LzoError as ex:
                            bad = f"LZO data damaged: {ex}"
                    if bad:
                        b["problem"] = bad
                        m["blocks"].append(b)
                        rep.errors.append({"converter": self.id, "error": f"lzop block at {p}: {bad}"})
                        rep.unparsed.append(Blob(data[p:], p, "undecodable lzop block(s)"))
                        p = len(data)
                        stop = True
                        break
                else:
                    blk = bytes(comp)
                budget.charge(len(blk))
                okd = [_check(sums, k, fn, blk, problems, f"block at {p}") for k, fn in (("adler32_d", _adler), ("crc32_d", _crc))]
                okd = [x for x in okd if x is not None]
                if okd:
                    b["checksum_d_ok"] = all(okd)
                out += blk
                m["blocks"].append(b)
                p = q + src
            for pr in problems[:20]:
                rep.warn(pr)
            if len(problems) > 20:
                rep.warn(f"... {len(problems) - 20} further checksum problems")
            m["uncompressed_size"] = len(out) - mstart
            m["length"] = p - pos
            pos = p
        if not members:
            rep.errors.append({"converter": self.id, "error": "no lzop magic"})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        if pos < len(data):
            tail = data[pos:]
            if tail.strip(b"\0"):
                rep.warn(f"{len(tail)} byte(s) after the lzop end-of-file block")
                rep.unparsed.append(Blob(tail, pos, "bytes after the lzop data"))
        payload = bytes(out)
        h0 = members[0]["header"]
        nblocks = sum(len(m["blocks"]) for m in members)
        rep.data = {"container": "lzop", "header": h0, "members": members, "payload_sha256": hashlib.sha256(payload).hexdigest()}
        rep.summary = {"container": "lzop", "method": h0["method"], "level": h0.get("level"), "name": h0.get("name"),
                       "mtime_utc": h0.get("mtime_utc"), "members": len(members), "blocks": nblocks,
                       "compressed_bytes": len(data), "decompressed_bytes": len(payload),
                       "ratio": round(len(data) / len(payload), 4) if payload else None, "inner_name": inner}
        rows = [{"member": i, **{k: b.get(k) for k in ("offset", "uncompressed", "compressed", "stored", "checksum_d_ok",
                                                       "checksum_c_ok", "problem")}}
                for i, m in enumerate(members) for b in m["blocks"][:500]]
        rep.markdown_sections.append(("Blocks", table(rows, opts)))
        if payload or not rep.errors:
            rep.children.append(convert_child(payload, f"{path}!/{inner}", opts))
            rep.summary["inner_format"] = rep.children[0].format_id
        return rep
