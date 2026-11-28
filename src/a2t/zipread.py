"""Tolerant ZIP reader (own implementation of PKWARE APPNOTE essentials).

Why not zipfile? Flash/Animate writes .fla archives whose end-of-central-directory
record states a wrong central-directory size, which makes zipfile refuse them.
This reader trusts the central-directory *offset*, walks records by signature,
and falls back to scanning local headers, so damaged archives still yield entries.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field

LOCAL, CENTRAL, EOCD, EOCD64, LOC64 = b"PK\x03\x04", b"PK\x01\x02", b"PK\x05\x06", b"PK\x06\x06", b"PK\x06\x07"
METHODS = {0: "stored", 1: "shrunk", 6: "imploded", 8: "deflate", 9: "deflate64", 12: "bzip2", 14: "lzma",
           93: "zstd", 95: "xz", 98: "ppmd", 99: "aes"}
HOSTS = {0: "MS-DOS/FAT", 3: "Unix", 7: "Macintosh", 10: "NTFS", 11: "MVS", 19: "OS X"}


def dos_time(t: int, d: int) -> str | None:
    try:
        y, mo, da = 1980 + (d >> 9), (d >> 5) & 15, d & 31
        h, mi, s = t >> 11, (t >> 5) & 63, (t & 31) * 2
        if not (1 <= mo <= 12 and 1 <= da <= 31):
            return None
        return f"{y:04d}-{mo:02d}-{da:02d}T{h:02d}:{mi:02d}:{s:02d}"
    except Exception:
        return None


@dataclass
class ZipEntry:
    name: str
    method: int
    flags: int
    crc: int
    csize: int
    usize: int
    local_offset: int
    mtime: str | None
    extra: bytes = b""
    comment: str = ""
    external_attr: int = 0
    host: int = 0
    version_made: int = 0
    version_needed: int = 0
    from_central: bool = True
    data_offset: int | None = None
    warnings: list = field(default_factory=list)
    budget_hit: dict | None = None  # set by read() when the decompression budget stopped inflation
    dos_time_raw: int = 0  # DOS time word (ZipCrypto check byte when sizes are in a data descriptor)
    encryption: str | None = None  # set by read(passwords=...): ZipCrypto / WinZip AES-n (AE-x) / strong
    password: str | None = None  # "ok" / "wrong" / "not given" (never the password itself)
    aes_auth_ok: bool | None = None
    disk: int | None = None  # part number (0 = .z01) in a split / spanned archive

    @property
    def is_dir(self):
        return self.name.endswith("/")

    @property
    def encrypted(self):
        return bool(self.flags & 1)

    def info(self) -> dict:
        d = {"name": self.name, "method": METHODS.get(self.method, f"method_{self.method}"),
             "compressed_size": self.csize, "size": self.usize, "crc32": f"{self.crc:08x}",
             "modified": self.mtime, "local_header_offset": self.local_offset, "flags": self.flags}
        if self.disk is not None:
            d["part"] = self.disk + 1
        if self.is_dir:
            d["directory"] = True
        if self.encrypted:
            d["encrypted"] = True
            if self.encryption:
                d["encryption"] = self.encryption
            if self.password:
                d["password"] = self.password
            if self.aes_auth_ok is not None:
                d["aes_auth_ok"] = self.aes_auth_ok
        if self.comment:
            d["comment"] = self.comment
        if self.extra:
            d["extra_hex"] = self.extra.hex()
        if self.external_attr:
            d["external_attr"] = f"{self.external_attr:#010x}"
            if self.host == 3:
                d["unix_mode"] = oct(self.external_attr >> 16)
        d["made_by"] = HOSTS.get(self.host, f"host_{self.host}")
        if not self.from_central:
            d["recovered_from_local_header"] = True
        return d


class ZipArchive:
    def __init__(self, data: bytes, disk_starts=None):
        """disk_starts: for a split / spanned archive whose parts (.z01, .z02, ..., .zip) were joined into ``data``,
        the offset of each part in ``data``; central-directory and local-header offsets are relative to their part."""
        self.data = data
        self.disk_starts = list(disk_starts) if disk_starts else None
        self.warnings: list[str] = []
        self.comment = ""
        self.entries: list[ZipEntry] = []
        self.prefix_bytes = 0
        self.disk = self.cd_disk = 0
        self._read()

    def _read(self):
        d = self.data
        i = d.rfind(EOCD, max(0, len(d) - 65557))
        if 0 <= i and i + 22 > len(d):
            self.warnings.append("end-of-central-directory record truncated; scanning local headers")
            i = -2
        if i < 0:
            if i == -1:
                self.warnings.append("no end-of-central-directory record; scanning local headers")
            self._scan_local()
            return
        (_, disk, cd_disk, n_disk, n_total, cd_size, cd_off, clen) = struct.unpack_from("<IHHHHIIH", d, i)
        self.comment = d[i + 22:i + 22 + clen].decode("utf-8", "replace")
        self.disk, self.cd_disk = disk, cd_disk
        ds = self.disk_starts
        if cd_off == 0xFFFFFFFF or n_total == 0xFFFF:
            j = d.rfind(LOC64, 0, i)
            if j >= 0:
                off64 = struct.unpack_from("<Q", d, j + 8)[0]
                k = struct.unpack_from("<I", d, j + 4)[0]
                if ds and 0 <= k < len(ds) and ds[k] is not None:
                    off64 += ds[k]
                if d[off64:off64 + 4] == EOCD64:
                    cd_disk = struct.unpack_from("<I", d, off64 + 20)[0]
                    n_total, cd_size, cd_off = struct.unpack_from("<QQQ", d, off64 + 32)
        if ds:
            if cd_disk >= len(ds) or ds[cd_disk] is None:
                self.warnings.append(f"central directory on part {cd_disk + 1}, which is not present")
            else:
                cd_off += ds[cd_disk]
        # self-extracting / prefixed archives: real CD position = eocd - cd_size
        if d[cd_off:cd_off + 4] != CENTRAL:
            guess = i - cd_size
            if 0 <= guess and d[guess:guess + 4] == CENTRAL:
                self.prefix_bytes = guess - cd_off
                cd_off = guess
            else:
                k = d.find(CENTRAL)
                if k < 0:
                    self.warnings.append("central directory not found; scanning local headers")
                    self._scan_local()
                    return
                self.warnings.append(f"central directory not at stated offset {cd_off}; found at {k}")
                cd_off = k
        pos, end = cd_off, i
        real = 0
        while d[pos:pos + 4] == CENTRAL and pos + 46 <= len(d):
            (vm, vn, fl, m, t, dt, crc, cs, us, nl, el, cl, dn, ia, ea, lho) = struct.unpack_from("<HHHHHHIIIHHHHHII", d, pos + 4)
            raw = d[pos + 46:pos + 46 + nl]
            name = raw.decode("utf-8" if fl & 0x800 else "cp437", "replace")
            extra = d[pos + 46 + nl:pos + 46 + nl + el]
            comment = d[pos + 46 + nl + el:pos + 46 + nl + el + cl].decode("utf-8", "replace")
            if ds and dn == 0xFFFF:
                dn = self._zip64_disk(extra, cs, us, lho, dn)  # before the sizes are replaced by their zip64 values
            if 0xFFFFFFFF in (cs, us, lho):
                cs, us, lho = self._zip64(extra, cs, us, lho)
            if ds:
                lho = ds[dn] + lho if dn < len(ds) and ds[dn] is not None else len(d)  # missing part: header not found
            e = ZipEntry(name, m, fl, crc, cs, us, lho + self.prefix_bytes, dos_time(t, dt), extra, comment, ea, vm >> 8, vm & 0xFF, vn)
            e.dos_time_raw = t
            if ds:
                e.disk = dn
            self.entries.append(e)
            real += 46 + nl + el + cl
            pos += 46 + nl + el + cl
        if real != cd_size:
            self.warnings.append(f"end record says central directory is {cd_size} bytes, actual {real} (writer quirk; ignored)")
        if len(self.entries) != n_total:
            self.warnings.append(f"end record says {n_total} entries, central directory has {len(self.entries)}")

    @staticmethod
    def _zip64(extra, cs, us, lho):
        p = 0
        while p + 4 <= len(extra):
            hid, ln = struct.unpack_from("<HH", extra, p)
            if hid == 1:
                q = p + 4
                if us == 0xFFFFFFFF:
                    us = struct.unpack_from("<Q", extra, q)[0]; q += 8
                if cs == 0xFFFFFFFF:
                    cs = struct.unpack_from("<Q", extra, q)[0]; q += 8
                if lho == 0xFFFFFFFF:
                    lho = struct.unpack_from("<Q", extra, q)[0]
                break
            p += 4 + ln
        return cs, us, lho

    @staticmethod
    def _zip64_disk(extra, cs, us, lho, dn):
        p = 0
        while p + 4 <= len(extra):
            hid, ln = struct.unpack_from("<HH", extra, p)
            if hid == 1:
                q = p + 4 + 8 * sum(1 for v in (us, cs, lho) if v == 0xFFFFFFFF)
                if q + 4 <= p + 4 + ln:
                    return struct.unpack_from("<I", extra, q)[0]
                break
            p += 4 + ln
        return dn

    def _scan_local(self):
        d, pos = self.data, 0
        while True:
            pos = d.find(LOCAL, pos)
            if pos < 0 or pos + 30 > len(d):
                break
            (vn, fl, m, t, dt, crc, cs, us, nl, el) = struct.unpack_from("<HHHHHIIIHH", d, pos + 4)
            name = d[pos + 30:pos + 30 + nl].decode("utf-8" if fl & 0x800 else "cp437", "replace")
            e = ZipEntry(name, m, fl, crc, cs, us, pos, dos_time(t, dt), d[pos + 30 + nl:pos + 30 + nl + el],
                         version_needed=vn, from_central=False)
            e.dos_time_raw = t
            if fl & 8 and cs == 0:  # sizes in data descriptor: find next signature
                start = pos + 30 + nl + el
                nxt = min([x for x in (d.find(LOCAL, start), d.find(CENTRAL, start)) if x >= 0] or [len(d)])
                body = d[start:nxt]
                if body[-16:-12] == b"PK\x07\x08":
                    crc, cs, us = struct.unpack_from("<III", body, len(body) - 12)
                elif len(body) >= 12:
                    crc, cs, us = struct.unpack_from("<III", body, len(body) - 12)
                e.crc, e.csize, e.usize = crc, cs, us
            self.entries.append(e)
            pos += 30 + nl + el + max(e.csize, 0)

    def raw(self, e: ZipEntry) -> bytes:
        d, p = self.data, e.local_offset
        if d[p:p + 4] != LOCAL:
            e.warnings.append("local header missing at stated offset")
            return b""
        nl, el = struct.unpack_from("<HH", d, p + 26)
        e.data_offset = p + 30 + nl + el
        return d[e.data_offset:e.data_offset + e.csize]

    def read(self, e: ZipEntry, passwords=None) -> bytes | None:
        """Decompressed bytes, or None when the method is unsupported / data is encrypted / the
        decompression budget (a2t.budget) stopped inflation (then ``e.budget_hit`` says so).
        ``passwords``: None = encrypted entries are not attempted (old behaviour); a sequence = try them
        (ZipCrypto, WinZip AES) and record ``e.encryption`` / ``e.password`` ("ok" / "wrong" / "not given")."""
        raw = self.raw(e)
        method = e.method
        check_crc = True
        if e.encrypted:
            if passwords is None:
                e.warnings.append("encrypted entry; raw bytes kept")
                return None
            from . import zipcrypt
            pws = [p for p in passwords if p]
            if e.flags & 0x40:
                e.encryption = "PKWARE strong encryption"
                e.warnings.append("PKWARE strong encryption is not supported; raw bytes kept")
                return None
            if method == 99:
                ax = zipcrypt.aes_extra(e.extra)
                if ax is None:
                    e.encryption = "WinZip AES (extra field 0x9901 missing)"
                    e.warnings.append("AES entry without its 0x9901 extra field; raw bytes kept")
                    return None
                e.encryption = f"WinZip AES-{ax['key_bits']} ({ax['vendor_version']})"
                if not pws:
                    e.password = "not given"
                    e.warnings.append(f"encrypted entry ({e.encryption}); give the password with --password; raw bytes kept")
                    return None
                plain, pw, auth = zipcrypt.winzip_aes_decrypt(raw, pws, ax["strength"])
                if plain is None:
                    e.password = "wrong"
                    e.warnings.append(f"none of the given passwords opens this entry ({e.encryption}); raw bytes kept")
                    return None
                e.password, e.aes_auth_ok = "ok", auth
                if not auth:
                    e.warnings.append("WinZip AES authentication code mismatch (data damaged)")
                raw, method = plain, ax["method"]
                check_crc = ax["vendor_version"] != "AE-2"  # AE-2 stores CRC 0 by design
            else:
                e.encryption = "ZipCrypto"
                if not pws:
                    e.password = "not given"
                    e.warnings.append("encrypted entry (ZipCrypto); give the password with --password; raw bytes kept")
                    return None
                by_crc, by_time = e.crc >> 24, (e.dos_time_raw >> 8) & 0xFF
                first, alt = (by_time, by_crc) if e.flags & 8 else (by_crc, by_time)
                plain, pw = zipcrypt.zipcrypto_decrypt(raw, pws, first, alt)
                if plain is None:
                    e.password = "wrong"
                    e.warnings.append("none of the given passwords passes the ZipCrypto check byte; raw bytes kept")
                    return None
                e.password = "ok"
                raw = plain
        out = self._decompress(e, raw, method)
        if out is None:
            if e.encrypted and e.password == "ok" and e.encryption == "ZipCrypto":
                e.warnings.append("the check byte matched but the data does not decode: probably a wrong password (1 in 256 pass the check)")
                e.password = "wrong"
            return None
        out = bytes(out)
        if len(out) != e.usize:
            e.warnings.append(f"size mismatch: header {e.usize}, got {len(out)}")
        if check_crc and (zlib.crc32(out) & 0xFFFFFFFF) != e.crc:
            e.warnings.append("CRC-32 mismatch")
            if e.encryption == "ZipCrypto" and e.password == "ok":
                e.warnings.append("probably a wrong password (the ZipCrypto check byte matches 1 in 256 wrong passwords)")
                e.password = "wrong"
        return out

    def _decompress(self, e: ZipEntry, raw: bytes, method: int):
        from . import budget
        try:
            if method == 0:
                out = raw
            elif method == 8:
                out = budget.inflate(raw, -15)
            elif method == 12:
                out = budget.decompress_bz2(raw)
            elif method == 14:
                import lzma
                # zip LZMA: u16 version, u16 props size, props, stream
                ps = struct.unpack_from("<H", raw, 2)[0]
                props = raw[4:4 + ps]
                filt = lzma._decode_filter_properties(lzma.FILTER_LZMA1, props)
                out = budget.decompress_lzma(raw[4 + ps:], fmt=lzma.FORMAT_RAW, filters=[filt])
            elif method == 9:
                from .inflate64 import inflate64
                cap = budget.inflate_cap(floor=e.usize)
                out = inflate64(raw, min(e.usize, cap) if e.usize else cap)
                budget.charge(len(out))
                if e.usize and len(out) < e.usize and len(out) >= cap:
                    out = budget.Inflated(out)
                    out.budget_hit, out.cap = True, cap
            elif method == 98:
                from .ppmd8 import decode_zip
                cap = budget.inflate_cap(floor=e.usize)
                want = min(e.usize, cap) if e.usize else cap
                out = decode_zip(raw, want, stop_at_end=not e.usize)
                budget.charge(len(out))
                if e.usize and len(out) < e.usize:
                    out = budget.Inflated(out)
                    out.budget_hit, out.cap = True, cap
            elif method == 93:
                out = budget.decompress_zstd(raw, max_out=e.usize if e.usize else None)
            elif method == 95:
                out = budget.decompress_lzma(raw)
            else:
                e.warnings.append(f"unsupported compression {METHODS.get(method, method)}")
                return None
        except Exception as ex:
            e.warnings.append(f"decompression failed: {ex}")
            return None
        if getattr(out, "budget_hit", False):
            e.budget_hit = {"what": "decompressed bytes per stream / per conversion", "limit": out.cap,
                            "entry": e.name, "declared_size": e.usize, "kept": "compressed bytes (raw)"}
            e.warnings.append(f"budget exceeded: stopped inflating after {len(out)} bytes (declared {e.usize}); compressed bytes kept raw")
            return None
        return out

    def get(self, name: str) -> ZipEntry | None:
        for e in self.entries:
            if e.name == name:
                return e
        low = name.lower()
        for e in self.entries:
            if e.name.lower() == low:
                return e
        return None
