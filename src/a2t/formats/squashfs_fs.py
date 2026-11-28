"""SquashFS 4 filesystem reader (stdlib only): metadata blocks, inode table (basic + extended dir / file / symlink /
block + char device / fifo / socket), directory table (headers + entries, extended-dir indexes), fragment table,
id (uid/gid) table, xattr table (user / trusted / security, out-of-line values), export table, compressor options,
and file data (block lists, sparse blocks, fragments).

Decompressors: gzip (zlib), xz + lzma (stdlib lzma), lz4 (raw blocks via a2t.lz4frame's block decoder), zstd
(pure-Python a2t.zstd), lzo (clean-room pure-Python LZO1X decoder a2t.lzo; bytes after a block's end marker are a
problem, not a failure).

Every damaged structure becomes a ``problems`` entry instead of an exception; ``Sqfs.walk()`` never raises for
malformed images once the superblock parsed."""
from __future__ import annotations

import collections
import lzma
import struct
import zlib

from .. import budget
from ..lz4frame import Lz4FrameError, _block as _lz4_block

META_SIZE = 8192
NOPE = 0xFFFFFFFFFFFFFFFF
MAX_NODES = 200000
MAX_DEPTH = 64
MAX_PROBLEMS = 200

INODE_TYPES = {1: "directory", 2: "file", 3: "symlink", 4: "block device", 5: "char device", 6: "fifo", 7: "socket"}
MODE_BITS = {"directory": 0o040000, "file": 0o100000, "symlink": 0o120000, "block device": 0o060000,
             "char device": 0o020000, "fifo": 0o010000, "socket": 0o140000}
TYPE_CHAR = {"directory": "d", "file": "-", "symlink": "l", "block device": "b", "char device": "c", "fifo": "p",
             "socket": "s"}
XATTR_PREFIX = {0: "user.", 1: "trusted.", 2: "security."}


class SqfsError(ValueError):
    pass


def mode_string(kind, perm):
    s = TYPE_CHAR.get(kind, "?")
    for i, ch in enumerate("rwxrwxrwx"):
        s += ch if perm & (1 << (8 - i)) else "-"
    s = list(s)
    if perm & 0o4000:
        s[3] = "s" if s[3] == "x" else "S"
    if perm & 0o2000:
        s[6] = "s" if s[6] == "x" else "S"
    if perm & 0o1000:
        s[9] = "t" if s[9] == "x" else "T"
    return "".join(s)


class Sqfs:
    def __init__(self, d: bytes, sb: dict, comp_id: int, flags: int):
        self.d = d
        self.sb = sb
        self.e = "<" if sb["endianness"] == "little" else ">"
        self.comp = sb["compression"]
        self.flags = flags
        self.bs = sb["block_size"]
        self.end = min(sb["bytes_used"], len(d))
        self.problems = []
        self._meta = {}      # absolute offset -> (uncompressed bytes, next block offset)
        self._frag_cache = {}
        self.ids = []
        self.frags = []
        self.unsupported = None
        self.inflated = 0

    # ------------------------------------------------------------ helpers
    def problem(self, msg):
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append(msg)
        elif len(self.problems) == MAX_PROBLEMS:
            self.problems.append("... further problems not listed")

    def decompress(self, src: bytes, limit: int) -> bytes:
        c = self.comp
        if budget.remaining() < limit:
            raise SqfsError(f"decompression budget spent ({budget.MAX_INFLATE_TOTAL} bytes per conversion)")
        if c == "gzip":
            dec = zlib.decompressobj(15)
            out = dec.decompress(src, limit + 1)
            if not dec.eof:
                raise SqfsError("gzip block truncated")
        elif c in ("xz", "lzma"):
            dec = lzma.LZMADecompressor(lzma.FORMAT_XZ if c == "xz" else lzma.FORMAT_ALONE)
            out = dec.decompress(src, limit + 1)
            if not dec.eof and c == "xz":
                raise SqfsError("xz block truncated")
        elif c == "lz4":
            o = bytearray()
            _lz4_block(src, o, limit)
            out = bytes(o)
        elif c == "zstd":
            from .. import zstd
            out = zstd.decompress(src, max_output=limit + 1)
        elif c == "lzo":
            from ..lzo import decompress as _lzo
            out, used = _lzo(src, limit)
            if used != len(src):
                self.problem(f"lzo block: {len(src) - used} byte(s) after the end-of-stream marker")
        else:
            self.unsupported = c
            raise SqfsError(f"{c} decompression not supported (no pure-Python decoder)")
        if len(out) > limit:
            raise SqfsError(f"block decompresses past {limit} bytes")
        self.inflated += len(out)
        budget.charge(len(out))
        return out

    def meta_block(self, pos: int):
        """-> (bytes, next block offset) of the metadata block at absolute ``pos``."""
        hit = self._meta.get(pos)
        if hit is not None:
            return hit
        if pos + 2 > self.end:
            raise SqfsError(f"metadata block at {pos} outside the image")
        h, = struct.unpack_from(self.e + "H", self.d, pos)
        size = h & 0x7FFF
        if size == 0 or size > META_SIZE or pos + 2 + size > self.end:
            raise SqfsError(f"bad metadata block header at {pos} (size {size})")
        raw = self.d[pos + 2:pos + 2 + size]
        try:
            out = raw if h & 0x8000 else self.decompress(raw, META_SIZE)
        except SqfsError:
            raise
        except (zlib.error, lzma.LZMAError, Lz4FrameError, ValueError, IndexError) as ex:
            raise SqfsError(f"metadata block at {pos}: {type(ex).__name__}: {ex}")
        r = (out, pos + 2 + size)
        self._meta[pos] = r
        return r

    def meta_read(self, base: int, block: int, offset: int, n: int):
        """Read ``n`` bytes starting at (``base`` + ``block``, ``offset``) -> (bytes, (block, offset) after)."""
        pos = base + block
        buf, nxt = self.meta_block(pos)
        if offset > len(buf):
            raise SqfsError(f"offset {offset} past metadata block at {pos}")
        out = bytearray()
        while True:
            take = buf[offset:offset + n - len(out)]
            out += take
            offset += len(take)
            if len(out) >= n:
                break
            pos, offset = nxt, 0
            buf, nxt = self.meta_block(pos)
        if offset == len(buf):     # normalise to the start of the next block
            pos, offset = nxt, 0
        return bytes(out), (pos - base, offset)

    def indirect_table(self, start, count, entry):
        """Tables stored as an array of u64 pointers to metadata blocks (ids, fragments, export, xattr ids)."""
        total = count * entry
        nblk = (total + META_SIZE - 1) // META_SIZE
        if start + 8 * nblk > self.end:
            raise SqfsError(f"pointer list at {start} runs past the image")
        ptrs = struct.unpack_from(f"{self.e}{nblk}Q", self.d, start)
        out = bytearray()
        for p in ptrs:
            if p >= self.end:
                raise SqfsError(f"table block pointer {p} outside the image")
            buf, _ = self.meta_block(p)
            out += buf[:total - len(out)]
        if len(out) < total:
            raise SqfsError(f"table short: {len(out)} of {total} bytes")
        return bytes(out), list(ptrs)

    # ------------------------------------------------------------ tables
    def load_tables(self, info: dict):
        e, sb, t = self.e, self.sb, self.sb["tables"]
        if self.flags & 0x400:
            try:
                buf, _ = self.meta_block(96)
                info["compressor_options"] = self.comp_options(buf + bytes(8))
            except (SqfsError, struct.error) as ex:
                self.problem(f"compressor options: {ex}")
        try:
            raw, _ = self.indirect_table(t["id"], sb["ids"], 4)
            self.ids = list(struct.unpack_from(f"{e}{sb['ids']}I", raw))
            info["id_table"] = self.ids
        except (SqfsError, struct.error) as ex:
            self.problem(f"id table: {ex}")
        if t["fragment"] is not None and sb["fragments"]:
            try:
                raw, _ = self.indirect_table(t["fragment"], sb["fragments"], 16)
                for i in range(sb["fragments"]):
                    start, size, unused = struct.unpack_from(e + "QII", raw, 16 * i)
                    self.frags.append((start, size))
                info["fragment_table"] = [{"index": i, "start": s, "size": z & 0xFFFFFF,
                                           "compressed": not z & 0x1000000} for i, (s, z) in enumerate(self.frags)]
            except (SqfsError, struct.error) as ex:
                self.problem(f"fragment table: {ex}")
        self.export = None
        if t["export"] is not None:
            try:
                raw, _ = self.indirect_table(t["export"], sb["inodes"], 8)
                self.export = list(struct.unpack_from(f"{e}{sb['inodes']}Q", raw))
            except (SqfsError, struct.error) as ex:
                self.problem(f"export table: {ex}")
        self.xattr_ids = None
        if t["xattr_id"] is not None:
            try:
                if t["xattr_id"] + 16 > self.end:
                    raise SqfsError("xattr id table header outside the image")
                self.xattr_start, n, _ = struct.unpack_from(e + "QII", self.d, t["xattr_id"])
                if n > 1 << 24:
                    raise SqfsError(f"implausible xattr id count {n}")
                raw, _ = self.indirect_table(t["xattr_id"] + 16, n, 16)
                self.xattr_ids = [struct.unpack_from(e + "QII", raw, 16 * i) for i in range(n)]
                info["xattr_ids"] = n
            except (SqfsError, struct.error) as ex:
                self.problem(f"xattr id table: {ex}")

    def comp_options(self, b):
        e, c = self.e, self.comp
        if c == "gzip":
            lvl, win, strat = struct.unpack_from(e + "IHH", b)
            names = [n for bit, n in ((1, "default"), (2, "filtered"), (4, "huffman_only"), (8, "rle"), (16, "fixed"))
                     if strat & bit]
            return {"compression_level": lvl, "window_size": win, "strategies": names}
        if c == "xz":
            dic, filt = struct.unpack_from(e + "II", b)
            names = [n for bit, n in ((1, "x86"), (2, "powerpc"), (4, "ia64"), (8, "arm"), (16, "armthumb"), (32, "sparc"))
                     if filt & bit]
            return {"dictionary_size": dic, "filters": names}
        if c == "lz4":
            ver, fl = struct.unpack_from(e + "II", b)
            return {"version": ver, "flags": ["hc"] if fl & 1 else []}
        if c == "zstd":
            return {"compression_level": struct.unpack_from(e + "I", b)[0]}
        if c == "lzo":
            alg, lvl = struct.unpack_from(e + "II", b)
            return {"algorithm": {0: "lzo1x_1", 1: "lzo1x_1_11", 2: "lzo1x_1_12", 3: "lzo1x_1_15", 4: "lzo1x_999"}.get(alg, alg),
                    "compression_level": lvl}
        return {"raw_hex": b.hex()}

    def xattrs(self, idx):
        if idx == 0xFFFFFFFF or self.xattr_ids is None:
            return None
        if idx >= len(self.xattr_ids):
            self.problem(f"xattr index {idx} past the table ({len(self.xattr_ids)})")
            return None
        ref, count, size = self.xattr_ids[idx]
        e = self.e
        out = {}
        blk, off = ref >> 16, ref & 0xFFFF
        try:
            for _ in range(min(count, 4096)):
                h, (blk, off) = self.meta_read(self.xattr_start, blk, off, 4)
                typ, nsz = struct.unpack(e + "HH", h)
                name, (blk, off) = self.meta_read(self.xattr_start, blk, off, nsz)
                h, (blk, off) = self.meta_read(self.xattr_start, blk, off, 4)
                vsz, = struct.unpack(e + "I", h)
                if vsz > 1 << 24:
                    raise SqfsError(f"xattr value size {vsz}")
                val, (blk, off) = self.meta_read(self.xattr_start, blk, off, vsz)
                if typ & 0x100:      # out-of-line value: u64 reference to [u32 size][value]
                    vref, = struct.unpack(e + "Q", val)
                    h, (b2, o2) = self.meta_read(self.xattr_start, vref >> 16, vref & 0xFFFF, 4)
                    n2, = struct.unpack(e + "I", h)
                    if n2 > 1 << 24:
                        raise SqfsError(f"xattr value size {n2}")
                    val, _ = self.meta_read(self.xattr_start, b2, o2, n2)
                key = XATTR_PREFIX.get(typ & 0xFF, f"type{typ & 0xFF}.") + name.decode("utf-8", "replace")
                try:
                    out[key] = val.decode("utf-8") if val and all(32 <= c < 127 for c in val.rstrip(b"\0")) else {"hex": val.hex()}
                except UnicodeDecodeError:
                    out[key] = {"hex": val.hex()}
        except (SqfsError, struct.error) as ex:
            self.problem(f"xattr {idx}: {ex}")
        return out

    # ------------------------------------------------------------ inodes
    def inode(self, ref: int) -> dict:
        e = self.e
        base = self.sb["tables"]["inode"]
        blk, off = ref >> 16, ref & 0xFFFF
        h, pos = self.meta_read(base, blk, off, 16)
        typ, perm, uidx, gidx, mtime, ino = struct.unpack(e + "HHHHII", h)
        kind = INODE_TYPES.get(typ if typ <= 7 else typ - 7)
        if kind is None:
            raise SqfsError(f"unknown inode type {typ}")
        ext = typ > 7
        n = {"kind": kind, "extended": ext, "perm": perm & 0o7777, "uid_index": uidx, "gid_index": gidx, "mtime": mtime,
             "inode": ino, "ref": ref}
        rd = lambda k: self.meta_read(base, pos[0], pos[1], k)  # noqa: E731
        xidx = 0xFFFFFFFF
        if kind == "directory":
            if not ext:
                b, pos = rd(16)
                n["dir_block"], n["nlink"], n["dir_size"], n["dir_offset"], n["parent"] = struct.unpack(e + "IIHHI", b)
            else:
                b, pos = rd(24)
                n["nlink"], n["dir_size"], n["dir_block"], n["parent"], icount, n["dir_offset"], xidx = \
                    struct.unpack(e + "IIIIHHI", b)
                idx = []
                for _ in range(min(icount, 65536)):
                    b, pos = rd(12)
                    i_index, i_start, i_nsz = struct.unpack(e + "III", b)
                    nm, pos = rd(i_nsz + 1)
                    idx.append({"index": i_index, "start": i_start, "name": nm.decode("utf-8", "replace")})
                if idx:
                    n["dir_index"] = idx
        elif kind == "file":
            if not ext:
                b, pos = rd(16)
                n["blocks_start"], n["frag"], n["frag_offset"], n["size"] = struct.unpack(e + "IIII", b)
                n["nlink"] = 1
            else:
                b, pos = rd(40)
                n["blocks_start"], n["size"], n["sparse"], n["nlink"], n["frag"], n["frag_offset"], xidx = \
                    struct.unpack(e + "QQQIIII", b)
            nb = n["size"] // self.bs if n["frag"] != 0xFFFFFFFF else -(-n["size"] // self.bs)
            if nb * 4 > 1 << 28:
                raise SqfsError(f"implausible block count {nb} for inode {ino}")
            b, pos = rd(4 * nb)
            n["block_sizes"] = list(struct.unpack(f"{e}{nb}I", b))
        elif kind == "symlink":
            b, pos = rd(8)
            n["nlink"], tsz = struct.unpack(e + "II", b)
            if tsz > 65536:
                raise SqfsError(f"symlink target size {tsz}")
            t, pos = rd(tsz)
            n["target"] = t.decode("utf-8", "replace")
            if ext:
                b, pos = rd(4)
                xidx, = struct.unpack(e + "I", b)
        elif kind in ("block device", "char device"):
            b, pos = rd(12 if ext else 8)
            n["nlink"], dev = struct.unpack_from(e + "II", b)
            if ext:
                xidx, = struct.unpack_from(e + "I", b, 8)
            n["major"], n["minor"] = (dev & 0xFFF00) >> 8, (dev & 0xFF) | ((dev >> 12) & 0xFFF00)
        else:
            b, pos = rd(8 if ext else 4)
            n["nlink"], = struct.unpack_from(e + "I", b)
            if ext:
                xidx, = struct.unpack_from(e + "I", b, 4)
        if xidx != 0xFFFFFFFF:
            n["xattr_index"] = xidx
        return n

    def readdir(self, n: dict):
        """-> list of (name, inode ref, type) for a directory inode."""
        e = self.e
        base = self.sb["tables"]["directory"]
        size = n["dir_size"] - 3
        out = []
        if size <= 0:
            return out
        b, o = n["dir_block"], n["dir_offset"]
        data, _ = self.meta_read(base, b, o, size)
        p = 0
        while p + 12 <= len(data) and len(out) < MAX_NODES:
            cnt, start, ino_base = struct.unpack_from(e + "III", data, p)
            p += 12
            cnt += 1
            if cnt > 256:
                raise SqfsError(f"directory header count {cnt} > 256")
            for _ in range(cnt):
                if p + 8 > len(data):
                    raise SqfsError("directory entry truncated")
                off, ino_off, typ, nsz = struct.unpack_from(e + "HhHH", data, p)
                p += 8
                nm = data[p:p + nsz + 1]
                p += nsz + 1
                if len(nm) != nsz + 1:
                    raise SqfsError("directory entry name truncated")
                out.append((nm.decode("utf-8", "replace"), (start << 16) | off, typ, ino_base + ino_off))
        return out

    # ------------------------------------------------------------ file data
    def fragment(self, idx):
        hit = self._frag_cache.get(idx)
        if hit is not None:
            return hit
        if idx >= len(self.frags):
            raise SqfsError(f"fragment index {idx} past the fragment table ({len(self.frags)})")
        start, size = self.frags[idx]
        z = size & 0xFFFFFF
        if start + z > self.end:
            raise SqfsError(f"fragment block {idx} outside the image")
        raw = self.d[start:start + z]
        try:
            out = raw if size & 0x1000000 else self.decompress(raw, self.bs)
        except SqfsError:
            raise
        except (zlib.error, lzma.LZMAError, Lz4FrameError, ValueError, IndexError) as ex:
            raise SqfsError(f"fragment block {idx}: {type(ex).__name__}: {ex}")
        if len(self._frag_cache) > 64:
            self._frag_cache.clear()
        self._frag_cache[idx] = out
        return out

    def file_data(self, n: dict, cap: int) -> bytes:
        size = n["size"]
        if size > cap:
            raise SqfsError(f"file of {size} bytes over the extraction budget ({cap})")
        out = bytearray()
        pos = n["blocks_start"]
        for i, bsz in enumerate(n["block_sizes"]):
            z = bsz & 0xFFFFFF
            want = min(self.bs, size - len(out))
            if z == 0:
                out += bytes(want)
                continue
            if pos + z > self.end:
                raise SqfsError(f"data block {i} at {pos} runs past the image")
            raw = self.d[pos:pos + z]
            pos += z
            if bsz & 0x1000000:
                piece = raw
            else:
                try:
                    piece = self.decompress(raw, self.bs)
                except SqfsError:
                    raise
                except (zlib.error, lzma.LZMAError, Lz4FrameError, ValueError, IndexError) as ex:
                    raise SqfsError(f"data block {i}: {type(ex).__name__}: {ex}")
            if len(piece) < want:
                raise SqfsError(f"data block {i}: {len(piece)} bytes, expected {want}")
            out += piece[:want]
        if n["frag"] != 0xFFFFFFFF and len(out) < size:
            fb = self.fragment(n["frag"])
            tail = fb[n["frag_offset"]:n["frag_offset"] + size - len(out)]
            if len(tail) != size - len(out):
                raise SqfsError(f"fragment {n['frag']} too short for the file tail")
            out += tail
        if len(out) != size:
            raise SqfsError(f"extracted {len(out)} of {size} bytes")
        return bytes(out)

    # ------------------------------------------------------------ tree
    def walk(self):
        """-> list of entry dicts (path, inode fields) in directory order (root first)."""
        root_ref = (self.sb["root_inode"]["block"] << 16) | self.sb["root_inode"]["offset"]
        entries = []
        try:
            root = self.inode(root_ref)
        except (SqfsError, struct.error) as ex:
            self.problem(f"root inode: {ex}")
            return entries
        if root["kind"] != "directory":
            self.problem(f"root inode is a {root['kind']}, not a directory")
        root["path"] = "/"
        entries.append(root)
        seen_dirs = {root_ref}
        stack = collections.deque([(root, "", 0)])
        while stack:
            dn, prefix, depth = stack.popleft()
            if dn["kind"] != "directory":
                continue
            if depth >= MAX_DEPTH:
                self.problem(f"{prefix or '/'}: directory depth limit {MAX_DEPTH}")
                continue
            try:
                listing = self.readdir(dn)
            except (SqfsError, struct.error) as ex:
                self.problem(f"directory {prefix or '/'}: {ex}")
                dn["problem"] = str(ex)
                continue
            for name, ref, dtyp, dino in listing:
                if len(entries) >= MAX_NODES:
                    self.problem(f"entry limit {MAX_NODES} reached")
                    return entries
                path = f"{prefix}/{name}"
                if not name or "/" in name or name in (".", ".."):
                    self.problem(f"{path}: suspicious entry name {name!r}")
                try:
                    n = self.inode(ref)
                except (SqfsError, struct.error) as ex:
                    self.problem(f"{path}: inode: {ex}")
                    entries.append({"path": path, "kind": INODE_TYPES.get(dtyp, str(dtyp)), "ref": ref, "inode": dino,
                                    "problem": str(ex)})
                    continue
                n["path"] = path
                if INODE_TYPES.get(dtyp) != n["kind"]:
                    self.problem(f"{path}: directory says {INODE_TYPES.get(dtyp, dtyp)}, inode is {n['kind']}")
                if dino != n["inode"]:
                    self.problem(f"{path}: directory inode number {dino}, inode says {n['inode']}")
                entries.append(n)
                if n["kind"] == "directory":
                    if ref in seen_dirs:
                        self.problem(f"{path}: directory loop (inode {n['inode']} already visited)")
                        continue
                    seen_dirs.add(ref)
                    stack.append((n, path, depth + 1))
        return entries

    def id_of(self, i):
        if 0 <= i < len(self.ids):
            return self.ids[i]
        return None
