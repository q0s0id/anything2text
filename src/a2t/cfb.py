"""Microsoft Compound File Binary (OLE2 / CFB) reader — own implementation of [MS-CFB].

Used for legacy binary .fla (Flash 5..CS4/CS6 binary), and generically for .doc/.xls/.ppt/.msi/.msg etc.
API is a small olefile-compatible subset (listdir / exists / openstream / get_size / close) so vendored
code written against olefile works unchanged. Tolerant: broken chains produce warnings, not crashes.
"""
from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
OLD_MAGIC = bytes.fromhex("0e11fc0dd0cf11e0")  # beta format, very rare
FREESECT, ENDOFCHAIN, FATSECT, DIFSECT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFC
NOSTREAM = 0xFFFFFFFF
TYPES = {0: "unallocated", 1: "storage", 2: "stream", 3: "lockbytes", 4: "property", 5: "root"}


class CFBError(ValueError):
    pass


def filetime(v: int) -> str | None:
    if not v:
        return None
    try:
        return (datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=v // 10)).isoformat().replace("+00:00", "Z")
    except (OverflowError, ValueError):
        return None


def clsid_str(b: bytes) -> str:
    if b == bytes(16):
        return ""
    d1, d2, d3 = struct.unpack("<IHH", b[:8])
    return f"{d1:08X}-{d2:04X}-{d3:04X}-{b[8:10].hex().upper()}-{b[10:].hex().upper()}"


@dataclass
class Entry:
    sid: int
    name: str
    type: int
    color: int
    left: int
    right: int
    child: int
    clsid: str
    state_bits: int
    created: str | None
    modified: str | None
    start: int
    size: int
    path: list[str] = field(default_factory=list)
    in_mini: bool = False
    chain: list[int] = field(default_factory=list)

    @property
    def type_name(self):
        return TYPES.get(self.type, f"type_{self.type}")

    def to_json(self):
        return {"sid": self.sid, "path": "/".join(self.path), "name": self.name, "type": self.type_name,
                "size": self.size, "start_sector": self.start, "in_ministream": self.in_mini,
                "sector_count": len(self.chain), "clsid": self.clsid or None, "state_bits": self.state_bits,
                "created": self.created, "modified": self.modified, "color": "black" if self.color else "red",
                "left": None if self.left == NOSTREAM else self.left, "right": None if self.right == NOSTREAM else self.right,
                "child": None if self.child == NOSTREAM else self.child}


class CompoundFile:
    def __init__(self, data: bytes):
        self.data = data
        self.warnings: list[str] = []
        if len(data) < 512 or data[:8] not in (MAGIC, OLD_MAGIC):
            raise CFBError("not a compound file (bad magic)")
        h = struct.unpack_from("<8s16sHHHHH6sIIIIIIIII", data, 0)
        (_, clsid, minor, major, bom, sshift, mshift, _r, ndir, nfat, dir_start, _tx, cutoff,
         minifat_start, nminifat, difat_start, ndifat) = h
        if bom != 0xFFFE:
            self.warnings.append(f"byte order mark {bom:#06x} != 0xFFFE")
        if sshift not in (9, 12):
            self.warnings.append(f"unusual sector shift {sshift}")
            if not 7 <= sshift <= 16:
                raise CFBError(f"invalid sector shift {sshift}")
        self.sector_size = 1 << sshift
        self.mini_size = 1 << mshift if 0 < mshift < sshift else 64
        self.cutoff = cutoff or 4096
        self.header = {"clsid": clsid_str(clsid) or None, "minor_version": minor, "major_version": major,
                       "byte_order": f"{bom:#06x}", "sector_size": self.sector_size, "mini_sector_size": self.mini_size,
                       "directory_sectors": ndir, "fat_sectors": nfat, "first_directory_sector": dir_start,
                       "mini_stream_cutoff": cutoff, "first_minifat_sector": minifat_start,
                       "minifat_sectors": nminifat, "first_difat_sector": difat_start, "difat_sectors": ndifat}
        self.nsectors = max(0, (len(data) - self.sector_size) // self.sector_size + (1 if (len(data) - self.sector_size) % self.sector_size else 0))
        if (len(data) - self.sector_size) % self.sector_size:
            self.warnings.append("file size is not a whole number of sectors (truncated or padded)")
        # DIFAT -> FAT sector list
        difat = list(struct.unpack_from("<109I", data, 76))
        sect, seen = difat_start, set()
        per = self.sector_size // 4 - 1
        while sect not in (ENDOFCHAIN, FREESECT) and sect < self.nsectors and sect not in seen:
            seen.add(sect)
            vals = struct.unpack_from(f"<{per + 1}I", self._sector(sect))
            difat.extend(vals[:per])
            sect = vals[per]
        fat_sectors = [s for s in difat if s not in (FREESECT, ENDOFCHAIN)][:max(nfat, 0) or None]
        if len(fat_sectors) != nfat:
            self.warnings.append(f"header says {nfat} FAT sectors, DIFAT lists {len(fat_sectors)}")
        fat = []
        for s in fat_sectors:
            if s >= self.nsectors:
                self.warnings.append(f"FAT sector {s} beyond end of file")
                continue
            fat.extend(struct.unpack_from(f"<{self.sector_size // 4}I", self._sector(s)))
        self.fat = fat
        self.fat_sectors = fat_sectors
        # directory
        dir_bytes = self._read_chain(dir_start, self.fat, self.sector_size, self._sector, "directory")[0]
        self.entries: list[Entry] = []
        for i in range(len(dir_bytes) // 128):
            e = dir_bytes[i * 128:(i + 1) * 128]
            nlen = struct.unpack_from("<H", e, 64)[0]
            name = e[:max(0, min(nlen, 64) - 2)].decode("utf-16le", "replace")
            typ, color, left, right, child = struct.unpack_from("<BBIII", e, 66)
            clsid_b = e[80:96]
            state, ctime, mtime, start, size = struct.unpack_from("<IQQIQ", e, 96)
            if major == 3:
                size &= 0xFFFFFFFF
            self.entries.append(Entry(i, name, typ, color, left, right, child, clsid_str(clsid_b), state,
                                      filetime(ctime), filetime(mtime), start, size))
        if not self.entries or self.entries[0].type != 5:
            raise CFBError("missing root directory entry")
        root = self.entries[0]
        # mini FAT + mini stream
        mf = self._read_chain(minifat_start, self.fat, self.sector_size, self._sector, "minifat")[0] if nminifat else b""
        self.minifat = list(struct.unpack_from(f"<{len(mf) // 4}I", mf)) if mf else []
        self.ministream, root.chain = self._read_chain(root.start, self.fat, self.sector_size, self._sector, "ministream") \
            if root.start not in (ENDOFCHAIN, FREESECT) else (b"", [])
        # tree walk
        self._walk(root.child, [], set())
        root.path = []
        self.by_path = {"/".join(e.path).lower(): e for e in self.entries if e.path}

    # -- low level
    def _sector(self, n: int) -> bytes:
        off = (n + 1) * self.sector_size
        b = self.data[off:off + self.sector_size]
        return b + bytes(self.sector_size - len(b))

    def _mini(self, n: int) -> bytes:
        off = n * self.mini_size
        return self.ministream[off:off + self.mini_size]

    def _read_chain(self, start, table, ssize, getter, what, size=None):
        out, chain, seen, s = [], [], set(), start
        limit = len(table)
        while s not in (ENDOFCHAIN, FREESECT):
            if s in seen:
                self.warnings.append(f"{what}: sector chain loop at {s}")
                break
            if s >= limit:
                self.warnings.append(f"{what}: sector {s} outside allocation table ({limit})")
                break
            seen.add(s)
            chain.append(s)
            out.append(getter(s))
            if size is not None and len(chain) * ssize >= size:
                nxt = table[s]
                if nxt not in (ENDOFCHAIN, FREESECT):
                    self.warnings.append(f"{what}: chain longer than stream size")
                break
            s = table[s]
        data = b"".join(out)
        if size is not None:
            if len(data) < size:
                self.warnings.append(f"{what}: stream truncated ({len(data)} of {size} bytes)")
            data = data[:size]
        return data, chain

    def _walk(self, sid, parent, seen):
        stack = [sid]
        while stack:
            s = stack.pop()
            if s == NOSTREAM or s >= len(self.entries) or s in seen:
                if s != NOSTREAM and s in seen:
                    self.warnings.append(f"directory tree revisits entry {s}")
                continue
            seen.add(s)
            e = self.entries[s]
            e.path = parent + [e.name]
            stack.extend([e.left, e.right])
            if e.type == 1:
                self._walk(e.child, e.path, seen)

    # -- olefile-like API
    def walk(self):
        return [e for e in self.entries if e.path]

    def listdir(self, streams=True, storages=False):
        return [list(e.path) for e in self.walk()
                if (streams and e.type == 2) or (storages and e.type == 1)]

    def _find(self, name) -> Entry | None:
        key = "/".join(name) if isinstance(name, (list, tuple)) else str(name).replace("\\", "/")
        return self.by_path.get(key.lower())

    def exists(self, name) -> bool:
        return self._find(name) is not None

    def get_size(self, name) -> int:
        e = self._find(name)
        if e is None:
            raise KeyError(name)
        return e.size

    def read(self, e: Entry) -> bytes:
        if e.type != 2:
            return b""
        if e.size < self.cutoff:
            e.in_mini = True
            data, e.chain = self._read_chain(e.start, self.minifat, self.mini_size, self._mini, "/".join(e.path), e.size)
        else:
            data, e.chain = self._read_chain(e.start, self.fat, self.sector_size, self._sector, "/".join(e.path), e.size)
        return data

    def openstream(self, name):
        e = self._find(name)
        if e is None:
            raise KeyError(name)
        return io.BytesIO(self.read(e))

    def close(self):
        pass


def open_cfb(src) -> CompoundFile:
    if isinstance(src, (bytes, bytearray, memoryview)):
        return CompoundFile(bytes(src))
    with open(src, "rb") as f:
        return CompoundFile(f.read())


def read_property_set(data: bytes) -> dict:
    """Decode a \\x05SummaryInformation / DocumentSummaryInformation property set ([MS-OLEPS])."""
    out = {"sections": []}
    if len(data) < 28:
        return out
    bo, ver, sysid, clsid, nsec = struct.unpack_from("<HHI16sI", data, 0)
    out.update(byte_order=f"{bo:#06x}", version=ver, system=sysid, clsid=clsid_str(clsid) or None)
    for i in range(min(nsec, 8)):
        fmtid, off = struct.unpack_from("<16sI", data, 28 + i * 20)
        if off + 8 > len(data):
            break
        size, n = struct.unpack_from("<II", data, off)
        props = {}
        codepage = 1252
        entries = [struct.unpack_from("<II", data, off + 8 + j * 8) for j in range(min(n, 4096)) if off + 16 + j * 8 <= len(data)]
        for pid, poff in entries:
            p = off + poff
            if p + 4 > len(data):
                continue
            vt = struct.unpack_from("<I", data, p)[0] & 0xFFFF
            v = None
            try:
                if vt == 2:
                    v = struct.unpack_from("<h", data, p + 4)[0]
                elif vt == 3:
                    v = struct.unpack_from("<i", data, p + 4)[0]
                elif vt == 0x13:
                    v = struct.unpack_from("<I", data, p + 4)[0]
                elif vt == 0xB:
                    v = bool(struct.unpack_from("<h", data, p + 4)[0])
                elif vt == 0x1E:
                    ln = struct.unpack_from("<I", data, p + 4)[0]
                    enc = "utf-8" if codepage == 65001 else f"cp{codepage}" if codepage > 0 else "latin-1"
                    try:
                        v = data[p + 8:p + 8 + ln].split(b"\0")[0].decode(enc, "replace")
                    except LookupError:
                        v = data[p + 8:p + 8 + ln].split(b"\0")[0].decode("latin-1")
                elif vt == 0x1F:
                    ln = struct.unpack_from("<I", data, p + 4)[0]
                    v = data[p + 8:p + 8 + ln * 2].decode("utf-16le", "replace").rstrip("\0")
                elif vt == 0x40:
                    v = filetime(struct.unpack_from("<Q", data, p + 4)[0])
                else:
                    v = {"vt": vt, "raw_hex": data[p + 4:p + 20].hex()}
            except struct.error:
                v = None
            if pid == 1 and isinstance(v, int):
                codepage = v & 0xFFFF
            props[pid] = v
        out["sections"].append({"fmtid": clsid_str(fmtid), "properties": props})
    return out


SUMMARY_NAMES = {2: "title", 3: "subject", 4: "author", 5: "keywords", 6: "comments", 7: "template",
                 8: "last_author", 9: "revision", 10: "edit_time", 11: "last_printed", 12: "created",
                 13: "last_saved", 14: "pages", 15: "words", 16: "chars", 18: "application", 19: "security", 1: "codepage"}
