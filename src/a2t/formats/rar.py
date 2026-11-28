"""RAR archives (RAR 1.5 - 4.x and RAR 5.0+ / 7.x): every block header with its CRC checked, archive flags (volume,
solid, locked, recovery record, comment, encrypted headers), file / service records (name - incl. RAR 1.5 - 4.x
Unicode name encoding -, sizes, host OS, attributes, DOS / Unix / Windows times with the extended-time fractions,
CRC32 or BLAKE2sp hash, compression method + dictionary size, solid / split flags, encryption parameters,
redirections (symlinks, junctions, hard links, file copies), Unix owner, file versions), quick-open / recovery
locators and the end-of-archive record.

Data: stored members (method 0 / "m0") are converted as children with their CRC32 verified; RAR 5 stored members that
are AES-256 encrypted are decrypted with --password (PBKDF2-HMAC-SHA256 key, password check value verified), and so
are RAR 5 archives with encrypted headers (file names). RAR 5 compressed members (algorithm 0, solid or not, AES
encrypted too) are decompressed by ``a2t.rar5unpack``, RAR 2.9 / 3.x / 4.x members (LZ + PPMd + VM standard filters,
solid too) by ``a2t.rar3unpack``, RAR 3.x / 4.x AES-128 members and encrypted headers are decrypted with --password
(SHA-1 key schedule, 2^18 rounds; RAR has no password check value, so the password whose output passes the CRC32 is
the right one). RAR 1.5 members (unpack version 15, solid via the archive flag) are decompressed by
``a2t.rar15unpack``, RAR 2.0 members (versions 20 / 26: LZ + multimedia / audio blocks, solid too) by
``a2t.rar2unpack``; the RAR 1.5 and RAR 2.0 ciphers are decrypted with --password (``a2t.rar15unpack``,
``a2t.rar20crypt``; CRC32 decides). RAR 1.5 - 2.x comments embedded in the archive / file headers are decoded.
The RAR 1.3 cipher and the RAR 7 large-dictionary algorithm are not decoded: such members are listed with their
packed bytes kept raw.

Layouts from RARLAB's published format descriptions ("RAR 5.0 archive format" and the RAR 1.5 - 4.x technote)."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import struct
import time
import zlib

from ..core import Blob, Report
from ..markdown import table
from ..registry import register
from .containers import convert_child

SIG4 = b"Rar!\x1a\x07\x00"
SIG5 = b"Rar!\x1a\x07\x01\x00"
MAX_BLOCKS = 1_000_000
HOST4 = {0: "MS-DOS", 1: "OS/2", 2: "Windows", 3: "Unix", 4: "Mac OS", 5: "BeOS"}
HOST5 = {0: "Windows", 1: "Unix"}
METHOD4 = {0x30: "store", 0x31: "fastest", 0x32: "fast", 0x33: "normal", 0x34: "good", 0x35: "best"}
METHOD5 = {0: "store", 1: "fastest", 2: "fast", 3: "normal", 4: "good", 5: "best"}
REDIR = {1: "unix symlink", 2: "windows symlink", 3: "windows junction", 4: "hard link", 5: "file copy"}
TYPE4 = {0x72: "marker", 0x73: "archive", 0x74: "file", 0x75: "old comment", 0x76: "old authenticity",
         0x77: "old subblock", 0x78: "old recovery", 0x79: "old authenticity 2", 0x7A: "service", 0x7B: "end of archive"}
TYPE5 = {1: "main", 2: "file", 3: "service", 4: "encryption", 5: "end of archive"}


class RarError(ValueError):
    pass


def _dos_time(v: int):
    t, d = v & 0xFFFF, v >> 16
    y, mo, da = 1980 + (d >> 9), (d >> 5) & 15, d & 31
    if not (1 <= mo <= 12 and 1 <= da <= 31):
        return None
    return f"{y:04d}-{mo:02d}-{da:02d}T{t >> 11:02d}:{(t >> 5) & 63:02d}:{(t & 31) * 2:02d}"


def _unix(t, ns=None):
    try:
        s = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t))
    except (OverflowError, OSError, ValueError):
        return None
    if ns:
        s += f".{ns:09d}".rstrip("0")
    return s + "Z"


def _filetime(v):
    if not v:
        return None
    secs, frac = divmod(v - 116444736000000000, 10_000_000)
    s = _unix(secs)
    if s and frac:
        s = s[:-1] + f".{frac:07d}".rstrip("0") + "Z"
    return s


def _attrs(a, host):
    if a is None:
        return None
    v = {"value": f"0x{a:x}"}
    if host in ("Unix",):
        v["unix_mode"] = oct(a & 0xFFFF)
    else:
        v["flags"] = [n for b, n in ((1, "READONLY"), (2, "HIDDEN"), (4, "SYSTEM"), (0x10, "DIRECTORY"),
                                     (0x20, "ARCHIVE")) if a & b]
    return v


def decode_unicode_name(name: bytes, enc: bytes) -> str:
    """RAR 1.5 - 4.x Unicode file name (FHD_UNICODE): the bytes after the 0 separator encode UTF-16 code units,
    partly as references to the 8-bit name before it."""
    if not enc:
        return name.decode("latin-1")
    high = enc[0]
    pos, bits, flags = 1, 0, 0
    out = []
    try:
        while pos < len(enc):
            if bits == 0:
                flags = enc[pos]
                pos += 1
                bits = 8
            bits -= 2
            t = (flags >> bits) & 3
            if t == 0:
                out.append(enc[pos])
                pos += 1
            elif t == 1:
                out.append(enc[pos] | (high << 8))
                pos += 1
            elif t == 2:
                out.append(enc[pos] | (enc[pos + 1] << 8))
                pos += 2
            else:
                n = enc[pos]
                pos += 1
                if n & 0x80:
                    corr = enc[pos]
                    pos += 1
                    for _ in range((n & 0x7F) + 2):
                        if len(out) >= len(name):
                            break
                        out.append(((name[len(out)] + corr) & 0xFF) | (high << 8))
                else:
                    for _ in range(n + 2):
                        if len(out) >= len(name):
                            break
                        out.append(name[len(out)])
    except IndexError:
        pass
    return bytes(b for c in out for b in struct.pack("<H", c & 0xFFFF)).decode("utf-16-le", "replace")


# ------------------------------------------------------------------ RAR 1.5 - 4.x

def _ext_time4(d: bytes, p: int, mtime_dos: int):
    flags, = struct.unpack_from("<H", d, p)
    p += 2
    out = {}
    for i, key in enumerate(("mtime", "ctime", "atime", "arctime")):
        rmode = flags >> ((3 - i) * 4)
        if not rmode & 8:
            continue
        if i == 0:
            dos = mtime_dos
        else:
            dos, = struct.unpack_from("<I", d, p)
            p += 4
        count = rmode & 3
        rem = 0
        for k in range(count):
            rem |= d[p] << ((k + 3 - count) * 8)
            p += 1
        base = _dos_time(dos)
        if base:
            if rmode & 4:
                base = base[:-2] + f"{int(base[-2:]) + 1:02d}"
            out[key] = base + (f".{rem:07d}".rstrip("0") if rem else "")
    return out, p


_KEY3 = {}


def rar3_key(password: str, salt: bytes):
    """RAR 2.9 - 4.x AES-128 key + IV: SHA-1 over 2^18 rounds of UTF-16LE password + salt + 3-byte round counter.
    Passwords over 28 characters would need RAR 2.9's in-place SHA-1 variant: None for those."""
    k = (password, salt)
    if k in _KEY3:
        return _KEY3[k]
    raw = password.encode("utf-16-le") + salt
    if len(password) > 28:
        return None
    h = hashlib.sha1()
    iv = bytearray(16)
    for i in range(0x40000):
        h.update(raw)
        h.update(bytes((i & 0xFF, (i >> 8) & 0xFF, i >> 16)))
        if not i & 0x3FFF:
            iv[i >> 14] = h.copy().digest()[19]
    dg = h.digest()
    key = b"".join(dg[i:i + 4][::-1] for i in range(0, 16, 4))
    if len(_KEY3) > 256:
        _KEY3.clear()
    _KEY3[k] = (key, bytes(iv))
    return _KEY3[k]


def _decrypt_header4(d, p, passwords):
    """Encrypted RAR 3.x block at p (8-byte salt + AES header padded to 16) -> (header bytes, data start, password)
    or None when no password gives a header with a valid CRC."""
    from .. import aes
    if p + 8 + 16 > len(d):
        return None
    salt = d[p:p + 8]
    for pw in passwords:
        kv = rar3_key(pw, salt)
        if kv is None:
            continue
        first = aes.cbc_decrypt(kv[0], kv[1], d[p + 8:p + 24])
        size = struct.unpack_from("<H", first, 5)[0]
        if size < 7:
            continue
        padded = (size + 15) // 16 * 16
        if p + 8 + padded > len(d):
            continue
        hdr = aes.cbc_decrypt(kv[0], kv[1], d[p + 8:p + 8 + padded])[:size]
        if zlib.crc32(hdr[2:]) & 0xFFFF == struct.unpack_from("<H", hdr)[0]:
            return hdr, p + 8 + padded, pw
    return None


def _old_comment(hdr: bytes, q: int):
    """RAR 1.5 - 2.x comment block embedded in an archive / file header: CRC, 0x75, flags, size, unpacked size,
    unpack version, method, CRC16 of the text, then the (usually compressed) comment."""
    if q + 13 > len(hdr) or hdr[q + 2] != 0x75:
        return {"damaged": True}
    csize, usize, ver, meth, ccrc = struct.unpack_from("<HHBBH", hdr, q + 5)
    return {"unpacked_size": usize, "version_needed": f"{ver // 10}.{ver % 10}", "method": METHOD4.get(meth, f"0x{meth:02x}"),
            "_ver": ver, "_stored": meth == 0x30, "_crc16": ccrc, "_data": bytes(hdr[q + 13:q + csize])}


def parse4(d: bytes, start: int, passwords=()):
    blocks, files, arch = [], [], {}
    p = start + 7
    blocks.append({"offset": start, "type": "marker", "size": 7})
    problems = []
    end_seen = False
    henc = None
    pws = [x for x in passwords if x]
    while p + 7 <= len(d) and len(blocks) < MAX_BLOCKS:
        if henc is not None:
            r = _decrypt_header4(d, p, [henc["_pw"]] if henc.get("_pw") else pws)
            if r is None:
                if henc.get("_pw"):
                    problems.append(f"encrypted header at {p} does not decrypt (damaged)")
                else:
                    henc["password"] = "wrong" if pws else "not given"
                break
            buf, data_start, pw = r
            henc["password"] = "ok"
            henc["_pw"] = pw
            hp = 0
        else:
            buf, hp = d, p
        crc, typ, flags, size = struct.unpack_from("<HBHH", buf, hp)
        if size < 7 or hp + size > len(buf):
            problems.append(f"block at {p}: header size {size} invalid / truncated")
            break
        add = struct.unpack_from("<I", buf, hp + 7)[0] if flags & 0x8000 and size >= 11 else 0
        hdr = buf[hp:hp + size]
        calc = zlib.crc32(hdr[2:]) & 0xFFFF
        old_comment = None
        if typ == 0x73 and flags & 2 and size > 13:
            # RAR 1.5 - 2.x: the archive comment is embedded in the header; the CRC covers the fixed part only
            calc = zlib.crc32(hdr[2:13]) & 0xFFFF
            old_comment = _old_comment(hdr, 13)
        elif typ == 0x74 and flags & 8 and size >= 32:
            nsize = struct.unpack_from("<H", hdr, 26)[0]
            q = 32 + nsize + (8 if flags & 0x100 else 0)
            if q < size:  # RAR 1.5 - 2.x file comment after the name, outside the CRC
                calc = zlib.crc32(hdr[2:q]) & 0xFFFF
                old_comment = _old_comment(hdr, q)
        elif typ == 0x77 and hp + size + add <= len(buf):
            calc = zlib.crc32(buf[hp + 2:hp + size + add]) & 0xFFFF  # old subblocks: CRC over header + data
        if henc is None:
            data_start = p + size
        b = {"offset": p, "type": TYPE4.get(typ, f"0x{typ:02x}"), "flags": f"0x{flags:04x}", "header_size": size,
             "crc_ok": calc == crc}
        if henc is not None:
            b["encrypted_header"] = True
        if add:
            b["data_size"] = add
        if calc != crc and typ != 0x74:
            problems.append(f"{b['type']} block at {p}: header CRC mismatch")
        if typ == 0x73:
            arch = {"volume": bool(flags & 1), "comment": bool(flags & 2), "locked": bool(flags & 4),
                    "solid": bool(flags & 8), "new_volume_naming": bool(flags & 0x10), "authenticity": bool(flags & 0x20),
                    "recovery_record": bool(flags & 0x40), "headers_encrypted": bool(flags & 0x80),
                    "first_volume": bool(flags & 0x100)}
            if old_comment:
                arch["old_comment"] = old_comment
            blocks.append(b)
            p = data_start
            if flags & 0x80 and henc is None:
                henc = {"cipher": "AES-128 (RAR 3.x)", "password": "not given" if not pws else "wrong"}
            continue
        if typ in (0x74, 0x7A):
            f = _file4(buf, hp, flags, size, typ)
            f["header_crc_ok"] = calc == crc
            if calc != crc:
                problems.append(f"{'file' if typ == 0x74 else 'service'} header at {p} ({f.get('name')}): CRC mismatch")
            f["data_offset"] = data_start
            if old_comment:
                f["old_comment"] = old_comment
            add = f["packed_size"]
            b["data_size"] = add
            if typ == 0x74:
                files.append(f)
            else:
                b["service"] = f.get("name")
                f["service"] = True
                files.append(f)
        if typ == 0x77 and size >= 13:
            sub = struct.unpack_from("<H", buf, hp + 11)[0]
            b["subtype"] = f"0x{sub:04x}"
            if sub == 0x101 and size >= 18:  # UO_HEAD: Unix owner of the preceding file
                on, gn = struct.unpack_from("<HH", buf, hp + 14)
                own = d[data_start:data_start + on + gn] if henc is None else b""
                if len(own) == on + gn:
                    b["unix_owner"] = {"user": own[:on].decode("utf-8", "replace"), "group": own[on:].decode("utf-8", "replace")}
                    if files:
                        files[-1]["unix_owner"] = b["unix_owner"]
        blocks.append(b)
        if typ == 0x7B:
            end_seen = True
            p = data_start
            break
        p = data_start + add
    if henc is not None:
        henc.pop("_pw", None)
    return {"archive": arch, "blocks": blocks, "files": files, "end": p, "end_seen": end_seen, "problems": problems,
            "header_encryption": henc}


def _file4(d, p, flags, size, typ):
    q = p + 7
    packed, unp, host, fcrc, ftime, ver, meth, nsize, attr = struct.unpack_from("<IIBIIBBHI", d, q)
    q += 25
    if flags & 0x100:
        hp, hu = struct.unpack_from("<II", d, q)
        packed |= hp << 32
        unp |= hu << 32
        q += 8
    raw = d[q:q + nsize]
    q += nsize
    if flags & 0x200 and b"\0" in raw:
        a, _, enc = raw.partition(b"\0")
        name = decode_unicode_name(a, enc)
    elif flags & 0x200:
        name = raw.decode("utf-8", "replace")
    else:
        name = raw.decode("cp437" if host in (0, 2) else "utf-8", "replace") if raw.isascii() is False else raw.decode("ascii")
    hostn = HOST4.get(host, f"host {host}")
    f = {"name": name.replace("\\", "/"), "packed_size": packed, "size": unp, "host_os": hostn, "crc32": f"{fcrc:08x}",
         "_crc": fcrc, "_flags": flags, "mtime": _dos_time(ftime), "version_needed": f"{ver // 10}.{ver % 10}", "_unp_ver": ver,
         "method": METHOD4.get(meth, f"0x{meth:02x}"), "stored": meth == 0x30, "attributes": _attrs(attr, hostn),
         "directory": (flags & 0xE0) == 0xE0 or bool(attr & 0x10 and host in (0, 2)) or
         (host == 3 and (attr & 0xF000) == 0x4000)}
    if not f["directory"]:
        f["dictionary_kb"] = 64 << ((flags >> 5) & 7)
    for bit, key in ((1, "split_before"), (2, "split_after"), (4, "encrypted"), (8, "has_comment"), (0x10, "solid")):
        if flags & bit:
            f[key] = True
    try:
        if flags & 0x400:
            f["salt"] = d[q:q + 8].hex()
            q += 8
        if flags & 0x1000 and q + 2 <= p + size:
            times, q = _ext_time4(d, q, ftime)
            f.update(times)
    except (struct.error, IndexError):
        f["ext_time_damaged"] = True
    if host == 3 and (attr & 0xF000) == 0xA000:
        f["symlink"] = True
    if typ == 0x7A:
        f["service_data_hex"] = d[q:p + size][:256].hex() if q < p + size else None
    return f


# ------------------------------------------------------------------ RAR 5

class _V:
    def __init__(self, d, p, end):
        self.d, self.p, self.end = d, p, end

    def vint(self):
        v = sh = 0
        for _ in range(10):
            if self.p >= self.end:
                raise RarError("vint past the header end")
            b = self.d[self.p]
            self.p += 1
            v |= (b & 0x7F) << sh
            if not b & 0x80:
                return v
            sh += 7
        raise RarError("vint too long")

    def take(self, n):
        if n < 0 or self.p + n > self.end:
            raise RarError("field past the header end")
        b = self.d[self.p:self.p + n]
        self.p += n
        return b

    def u32(self):
        return struct.unpack("<I", self.take(4))[0]

    def u64(self):
        return struct.unpack("<Q", self.take(8))[0]


def _rar5_keys(password: str, salt: bytes, count_log: int):
    pw = password.encode("utf-8")
    n = 1 << count_log
    key = hashlib.pbkdf2_hmac("sha256", pw, salt, n, 32)
    v2 = hashlib.pbkdf2_hmac("sha256", pw, salt, n + 32, 32)
    check = bytearray(8)
    for i, b in enumerate(v2):
        check[i % 8] ^= b
    hash_key = hashlib.pbkdf2_hmac("sha256", pw, salt, n + 16, 32)
    return key, bytes(check), hash_key


def _check_value_ok(cv: bytes) -> bool:
    return len(cv) == 12 and hashlib.sha256(cv[:8]).digest()[:4] == cv[8:12]


def _file_extra5(v: _V, f: dict, host: str):
    while v.p < v.end:
        size = v.vint()
        rend = v.p + size
        if rend > v.end:
            raise RarError("extra record past the header end")
        r = _V(v.d, v.p, rend)
        t = r.vint()
        if t == 1:
            ver, fl, cnt = r.vint(), r.vint(), r.take(1)[0]
            salt, iv = r.take(16), r.take(16)
            e = {"version": ver, "kdf_log2_rounds": cnt, "salt_hex": salt.hex(), "iv_hex": iv.hex(),
                 "uses_mac_checksums": bool(fl & 2), "_salt": salt, "_iv": iv, "_count": cnt}
            if fl & 1:
                cv = r.take(12)
                e["password_check"] = cv.hex()
                e["check_value_ok"] = _check_value_ok(cv)
                e["_check"] = cv
            f["encryption"] = e
        elif t == 2:
            ht = r.vint()
            f["hash"] = {"type": "BLAKE2sp" if ht == 0 else f"type {ht}", "hex": r.take(32).hex() if ht == 0 else None}
        elif t == 3:
            fl = r.vint()
            unix = fl & 1
            for bit, key in ((2, "mtime"), (4, "ctime"), (8, "atime")):
                if fl & bit:
                    f[key + "_raw"] = r.u32() if unix else r.u64()
            for bit, key in ((2, "mtime"), (4, "ctime"), (8, "atime")):
                if fl & bit:
                    ns = r.u32() if unix and fl & 0x10 else None
                    raw = f.pop(key + "_raw")
                    f[key] = _unix(raw, ns) if unix else _filetime(raw)
        elif t == 4:
            r.vint()
            f["file_version"] = r.vint()
        elif t == 5:
            rt, fl, ln = r.vint(), r.vint(), r.vint()
            f["redirection"] = {"type": REDIR.get(rt, f"type {rt}"), "target": r.take(ln).decode("utf-8", "replace"),
                                "target_is_directory": bool(fl & 1)}
        elif t == 6:
            fl = r.vint()
            o = {}
            if fl & 1:
                o["user"] = r.take(r.vint()).decode("utf-8", "replace")
            if fl & 2:
                o["group"] = r.take(r.vint()).decode("utf-8", "replace")
            if fl & 4:
                o["uid"] = r.vint()
            if fl & 8:
                o["gid"] = r.vint()
            f["owner"] = o
        elif t == 7:
            f["service_data_hex"] = v.d[r.p:rend][:256].hex()
        else:
            f.setdefault("unknown_extra", []).append({"type": t, "hex": v.d[r.p:rend][:256].hex()})
        v.p = rend


def _block5(d: bytes, p: int, limit: int):
    """-> (block dict, header end, data size). Raises RarError / struct.error."""
    crc, = struct.unpack_from("<I", d, p)
    v = _V(d, p + 4, min(limit, p + 4 + 3))
    v.end = limit
    hsize = v.vint()
    hstart = v.p
    if hsize > (2 << 20) or hstart + hsize > limit:
        raise RarError(f"header size {hsize} invalid / truncated")
    hend = hstart + hsize
    v.end = hend
    ok = zlib.crc32(d[p + 4:hend]) == crc
    typ, flags = v.vint(), v.vint()
    extra = v.vint() if flags & 1 else 0
    data = v.vint() if flags & 2 else 0
    b = {"offset": p, "type": TYPE5.get(typ, f"type {typ}"), "_type": typ, "flags": flags, "header_size": hend - p,
         "crc_ok": ok, "_v": v, "_extra_start": hend - extra, "data_size": data}
    for bit, key in ((4, "skip_if_unknown"), (8, "split_before"), (0x10, "split_after"), (0x20, "depends_on_previous"),
                     (0x40, "preserve_child")):
        if flags & bit:
            b[key] = True
    return b, hend, data


def _file5(b, d):
    v = b["_v"]
    xs = b["_extra_start"]
    fl = v.vint()
    unp = v.vint()
    attr = v.vint()
    f = {}
    if fl & 2:
        f["mtime"] = _unix(v.u32())
    if fl & 4:
        f["_crc"] = v.u32()
        f["crc32"] = f"{f['_crc']:08x}"
    comp = v.vint()
    host = HOST5.get(v.vint(), "other")
    nl = v.vint()
    name = v.take(nl).decode("utf-8", "replace")
    algo, solid, meth, dbits = comp & 0x3F, bool(comp & 0x40), (comp >> 7) & 7, (comp >> 10) & 0x1F
    frac = (comp >> 15) & 0x1F
    dict_size = (128 << 10 << (dbits & 0xF)) if algo == 0 else ((128 << 10 << dbits) + (frac * ((128 << 10 << dbits) // 32)))
    f.update({"name": name, "size": None if fl & 8 else unp, "packed_size": b["data_size"], "host_os": host,
              "attributes": _attrs(attr, host), "directory": bool(fl & 1),
              "method": METHOD5.get(meth, f"m{meth}"), "stored": meth == 0,
              "format_version": "RAR 5.0" if algo == 0 else ("RAR 7.0" if algo == 1 else f"algorithm {algo}"),
              **({"solid": True} if solid else {})})
    if not f["directory"]:
        f["dictionary_size"] = dict_size
    f = {k: f[k] for k in ["name"] + [k for k in f if k != "name"]}
    v.p = max(v.p, xs) if xs >= v.p else v.p
    if xs < b["_v"].end:
        v.p = xs
        try:
            _file_extra5(v, f, host)
        except (RarError, struct.error, IndexError) as ex:
            f["extra_area_damaged"] = str(ex)
    if b.get("split_before"):
        f["split_before"] = True
    if b.get("split_after"):
        f["split_after"] = True
    return f


def parse5(d: bytes, start: int, passwords):
    out = {"archive": {}, "blocks": [], "files": [], "problems": [], "end_seen": False, "header_encryption": None}
    p = start + 8
    out["blocks"].append({"offset": start, "type": "signature", "size": 8})
    hkey = None
    n = 0
    while p < len(d) and n < MAX_BLOCKS:
        n += 1
        if hkey is not None:
            from .. import aes
            if p + 16 + 16 > len(d):
                break
            iv = d[p:p + 16]
            # decrypt the first block to learn the header size, then the whole header (padded to 16)
            first = aes.cbc_decrypt(hkey, iv, d[p + 16:p + 32])
            v = _V(first, 4, 16)
            try:
                hs = v.vint()
            except RarError:
                out["problems"].append(f"encrypted header at {p} does not decrypt")
                break
            total = (v.p + hs + 15) // 16 * 16
            if p + 16 + total > len(d):
                out["problems"].append(f"encrypted header at {p} truncated")
                break
            plain = aes.cbc_decrypt(hkey, iv, d[p + 16:p + 16 + total])
            try:
                b, hend, data = _block5(plain, 0, len(plain))
            except (RarError, struct.error) as ex:
                out["problems"].append(f"encrypted header at {p}: {ex}")
                break
            b["offset"] = p
            b["encrypted_header"] = True
            src, base = plain, p + 16 + total
            hdr_end_abs = base
        else:
            try:
                b, hend, data = _block5(d, p, len(d))
            except (RarError, struct.error) as ex:
                out["problems"].append(f"block at {p}: {ex}")
                break
            src, hdr_end_abs = d, hend
        if not b["crc_ok"]:
            out["problems"].append(f"{b['type']} header at {p}: CRC mismatch")
        typ = b["_type"]
        try:
            if typ == 1:
                v = b["_v"]
                af = v.vint()
                a = {"volume": bool(af & 1), "solid": bool(af & 4), "recovery_record": bool(af & 8), "locked": bool(af & 0x10)}
                if af & 2:
                    a["volume_number"] = v.vint()
                if b["_extra_start"] < v.end:
                    v.p = b["_extra_start"]
                    while v.p < v.end:
                        size = v.vint()
                        rend = v.p + size
                        r = _V(src, v.p, rend)
                        t = r.vint()
                        if t == 1:
                            lf = r.vint()
                            if lf & 1:
                                a["quick_open_offset"] = r.vint()
                            if lf & 2:
                                a["recovery_record_offset"] = r.vint()
                        elif t == 2:
                            mf = r.vint()
                            if mf & 1:
                                a["original_name"] = r.take(r.vint()).decode("utf-8", "replace")
                            if mf & 2:
                                a["original_time"] = _unix(r.u32()) if mf & 4 else _filetime(r.u64())
                        v.p = rend
                out["archive"] = a
            elif typ in (2, 3):
                f = _file5(b, src)
                f["header_crc_ok"] = b["crc_ok"]
                f["data_offset"] = hdr_end_abs
                if typ == 3:
                    f["service"] = True
                out["files"].append(f)
            elif typ == 4:
                v = b["_v"]
                ver, fl, cnt = v.vint(), v.vint(), v.take(1)[0]
                salt = v.take(16)
                he = {"version": ver, "kdf_log2_rounds": cnt, "salt_hex": salt.hex()}
                cv = v.take(12) if fl & 1 else None
                if cv:
                    he["password_check"] = cv.hex()
                out["header_encryption"] = he
                pws = [x for x in passwords if x]
                he["password"] = "not given" if not pws else "wrong"
                if cnt > 24:
                    he["password"] = "not tried (KDF rounds above 2^24)"
                    pws = []
                for pw in pws:
                    key, check, _ = _rar5_keys(pw, salt, cnt)
                    if cv is None or check == cv[:8]:
                        hkey = key
                        he["password"] = "ok"
                        break
                b["encryption"] = he
                if hkey is None:
                    out["blocks"].append({k: x for k, x in b.items() if not k.startswith("_")})
                    out["end"] = hend
                    return out
            elif typ == 5:
                v = b["_v"]
                ef = v.vint()
                b["more_volumes"] = bool(ef & 1)
                out["end_seen"] = True
        except (RarError, struct.error, IndexError) as ex:
            out["problems"].append(f"{b['type']} header at {p}: {ex}")
        out["blocks"].append({k: x for k, x in b.items() if not k.startswith("_")})
        p = hdr_end_abs + data
        if typ == 5:
            break
    out["end"] = p
    return out


def blake2sp(data: bytes) -> bytes:
    """BLAKE2sp (8 parallel BLAKE2s leaves over 64-byte stripes + a root node), RAR 5's file hash."""
    leaves = [hashlib.blake2s(digest_size=32, fanout=8, depth=2, node_offset=i, node_depth=0, inner_size=32,
                              last_node=(i == 7)) for i in range(8)]
    mv = memoryview(data)
    for k in range(0, len(data), 64):
        leaves[(k >> 6) & 7].update(mv[k:k + 64])
    root = hashlib.blake2s(digest_size=32, fanout=8, depth=2, node_offset=0, node_depth=1, inner_size=32, last_node=True)
    for leaf in leaves:
        root.update(leaf.digest())
    return root.digest()


def _mac_crc(crc: int, hash_key: bytes) -> int:
    """RAR 5 'use MAC for checksums': the stored CRC32 is HMAC-SHA256(hash key, crc LE) folded to 32 bits."""
    d = hmac.new(hash_key, struct.pack("<I", crc), hashlib.sha256).digest()
    v = 0
    for i, b in enumerate(d):
        v ^= b << ((i & 3) * 8)
    return v


def _decrypt5_stored(f, raw, passwords):
    from .. import aes
    e = f["encryption"]
    if e["_count"] > 24:
        return None, "not tried (KDF rounds above 2^24)"
    pws = [x for x in passwords if x]
    if not pws:
        return None, "not given"
    for pw in pws:
        key, check, _hk = _rar5_keys(pw, e["_salt"], e["_count"])
        if "_check" in e and check != e["_check"][:8]:
            continue
        if len(raw) % 16:
            return None, "ok"  # damaged
        e["_hash_key"] = _hk
        return aes.cbc_decrypt(key, e["_iv"], bytes(raw)), "ok"
    return None, "wrong"


# ------------------------------------------------------------------ multi-volume

def next_volumes(path: str) -> list:
    """Volume files after ``path`` (a first volume): name.partN.rar -> partN+1 ... (same digit width), or the old
    naming name.rar -> name.r00, name.r01 ...; stops at the first missing file."""
    if "!/" in path or not os.path.isfile(path):
        return []
    out = []
    m = re.search(r"\.part(\d+)\.rar$", path, re.I)
    if m:
        w, n = len(m.group(1)), int(m.group(1))
        stem, ext = path[:m.start()], path[m.end() - 4:]
        while len(out) < 9999:
            n += 1
            v = f"{stem}.part{n:0{w}d}{ext}"
            if not os.path.isfile(v):
                break
            out.append(v)
        return out
    if path.lower().endswith(".rar"):
        stem = path[:-4]
        for k in range(0, 1000):
            v = f"{stem}.{'r' if k < 100 else chr(ord('r') + k // 100)}{k % 100:02d}"
            if not os.path.isfile(v):
                v2 = f"{stem}.{'R' if k < 100 else chr(ord('R') + k // 100)}{k % 100:02d}"
                if not os.path.isfile(v2):
                    break
                v = v2
            out.append(v)
    return out


def merge_volumes(first_data: bytes, info: dict, fmt: str, vols: list, pws) -> tuple:
    """Parse the following volumes and join split members: -> (files, volume list, problems)."""
    files = []
    for f in info["files"]:
        f["_vol"] = 0
        f["_raw"] = first_data[f["data_offset"]:f["data_offset"] + f["packed_size"]]
        files.append(f)
    vlist = [{"index": 0, "name": None, "size": len(first_data)}]
    problems = []
    for i, v in enumerate(vols, 1):
        with open(v, "rb") as fh:
            d = fh.read()
        vi = parse5(d, 0, pws) if fmt == "RAR 5" and d[:8] == SIG5 else parse4(d, 0, pws) if d[:7] == SIG4 else None
        vlist.append({"index": i, "name": os.path.basename(v), "size": len(d)})
        if vi is None:
            problems.append(f"volume {os.path.basename(v)}: not a {fmt} archive")
            break
        problems += [f"volume {os.path.basename(v)}: {p}" for p in vi["problems"]]
        for f in vi["files"]:
            f["_vol"] = i
            f["_raw"] = d[f["data_offset"]:f["data_offset"] + f["packed_size"]]
            prev = next((x for x in reversed(files) if x.get("service") == f.get("service")), None)
            if f.get("split_before") and prev is not None and prev.get("split_after") and prev["name"] == f["name"]:
                prev["_raw"] = prev["_raw"] + f["_raw"]
                prev["packed_size"] += f["packed_size"]
                prev.setdefault("_parts", [prev["_vol"]]).append(i)
                for k in ("_crc", "crc32", "hash"):  # the last part carries the whole file's checksum
                    if k in f:
                        prev[k] = f[k]
                if not f.get("split_after"):
                    prev.pop("split_after", None)
                    if not prev.get("split_before"):
                        prev["volumes"] = [vlist[j]["name"] or "(this file)" for j in prev.pop("_parts")]
                continue
            files.append(f)
    return files, vlist, problems


# ------------------------------------------------------------------ converter

@register
class RarConverter:
    id = "rar"
    name = "RAR archive"
    extensions = (".rar", ".r00", ".cbr")
    description = ("RAR 1.5 - 4.x and RAR 5 / 7: block headers with CRCs, archive flags, every file / service record "
                   "(names, sizes, times, attributes, hashes, method, dictionary, encryption, links, owner), stored "
                   "members converted as children, RAR 5 compressed members decompressed (AES with --password, encrypted "
                   "headers too), RAR 1.5, 2.0 and 2.9 - 4.x compressed members decompressed (LZ, audio, PPMd, VM filters), RAR 1.5 / 2.0 ciphers and "
                   "RAR 3.x / 4.x AES-128 with --password, RAR 1.5 - 2.x embedded comments.")
    CRYPT20_LIMIT = 4 << 20  # the pure-Python RAR 2.0 cipher runs at roughly 0.4 MB/s (RAR 1.5 cipher: same budget)

    def sniff(self, head, path):
        return 0.95 if head[:7] == SIG4 or head[:8] == SIG5 else 0.0

    @staticmethod
    def _unpack5(f, e, raw, pws, unp, rep):
        """RAR 5 compressed member -> (body or None, note, decoder state for the next solid member)."""
        from .. import budget
        from ..rar5unpack import Rar5Error, Rar5Unpacker
        if f.get("format_version") != "RAR 5.0":
            return None, f"compressed with {f.get('format_version')} (not supported)", None
        if f.get("solid") and unp is None:
            return None, "solid member whose preceding members could not be decoded", None
        size = f.get("size")
        if size is None:
            return None, "unpacked size unknown", None
        cap = budget.inflate_cap(floor=size)
        if size > cap:
            budget.note(rep, "decompressed bytes per stream / per conversion", cap, member=f["name"], kept="packed bytes")
            return None, "decompression budget exceeded", None
        if "encryption" in f:
            plain, st = _decrypt5_stored(f, raw, pws)
            e["password"] = st
            if plain is None:
                return None, f"encrypted (password {st})", None
            raw = plain
        if not f.get("solid"):
            unp = Rar5Unpacker(f.get("dictionary_size") or (4 << 20))
        try:
            body = unp.unpack(raw, size)
        except (Rar5Error, IndexError, ValueError) as ex:
            return None, f"RAR 5 data does not decode: {ex}", None
        budget.charge(len(body))
        fl = getattr(unp, "stats", {}).get("filters")
        if fl:
            e["decoder"] = {"filters": dict(fl)}
        return body, None, unp

    @staticmethod
    def _unpack4(f, raw, unp, rep):
        """RAR 1.5 - 4.x compressed member -> (body or None, note, decoder state for the next solid member)."""
        from .. import budget
        from ..rar3unpack import Rar3Error, Rar3Unpacker
        from ..rar2unpack import Rar2Error, Rar2Unpacker
        from ..rar15unpack import Rar15Error, Rar15Unpacker
        ver = f.get("_unp_ver")
        if ver not in (15, 20, 26, 29, 36):
            return None, f"compressed with the RAR {ver // 10}.{ver % 10} algorithm (not supported yet)", None
        algo = Rar15Unpacker if ver == 15 else Rar2Unpacker if ver in (20, 26) else Rar3Unpacker
        solid = bool(f.get("solid"))
        if solid and (unp is None or not isinstance(unp, algo)):
            return None, "solid member whose preceding members could not be decoded", None
        size = f.get("size") or 0
        cap = budget.inflate_cap(floor=size)
        if size > cap:
            budget.note(rep, "decompressed bytes per stream / per conversion", cap, member=f["name"], kept="packed bytes")
            return None, "decompression budget exceeded", None
        if not solid or unp is None:
            unp = Rar15Unpacker((f.get("dictionary_kb") or 64) * 1024) if algo is Rar15Unpacker else Rar2Unpacker() \
                if algo is Rar2Unpacker else Rar3Unpacker((f.get("dictionary_kb") or 4096) * 1024)
        an = {Rar15Unpacker: "RAR 1.5", Rar2Unpacker: "RAR 2.0"}.get(algo, "RAR 2.9")
        try:
            body = unp.unpack(raw, size, solid=solid)
        except (Rar3Error, Rar2Error, Rar15Error, ValueError, IndexError, ZeroDivisionError, MemoryError) as ex:
            return None, f"{an} data does not decode: {ex}", None
        budget.charge(len(body))
        if len(body) < size:
            return None, f"{an} data ended after {len(body)} of {size} bytes", None
        st = unp.stats
        if algo is not Rar3Unpacker:
            f["_unpack_stats"] = dict(st)
            return body, None, unp
        f["_unpack_stats"] = {"lz_blocks": st["lz_blocks"], "ppm_blocks": st["ppm_blocks"]}
        if st.get("ppm_order"):
            f["_unpack_stats"]["ppm_order"] = st["ppm_order"]
            f["_unpack_stats"]["ppm_memory_mb"] = st["ppm_memory_mb"]
        if st["filters"]:
            f["_unpack_stats"]["filters"] = dict(st["filters"])
        return body, None, unp

    def _decrypt4(self, f, raw, pws, unp, rep):
        """RAR 1.5 / 2.0 cipher / RAR 2.9 - 4.x AES-128 member -> (body or None, note, solid decoder state, password status). RAR has no
        password check value: the password whose output passes the CRC32 is the right one."""
        import copy
        from .. import aes
        ver = f.get("_unp_ver") or 0
        if ver < 15:
            return None, "encrypted with the RAR 1.3 cipher (not supported)", None, "not tried"
        if not pws:
            return None, "encrypted (password not given)", None, "not given"
        if ver < 29 and len(raw) > self.CRYPT20_LIMIT:
            return None, f"encrypted with the RAR {ver // 10}.{ver % 10} cipher; member over the pure-Python decryption budget", None, \
                "not tried"
        salt = bytes.fromhex(f.get("salt") or "")
        data = bytes(raw if ver < 20 else raw[:len(raw) // 16 * 16])  # the RAR 1.5 cipher is a byte stream
        tried = 0
        for pw in pws:
            if ver < 20:
                from ..rar15unpack import rar15_decrypt
                tried += 1
                plain = rar15_decrypt(pw, data)
            elif ver < 29:
                from ..rar20crypt import Rar20Cipher
                tried += 1
                plain = Rar20Cipher(pw).decrypt(data)
            else:
                kv = rar3_key(pw, salt)
                if kv is None:
                    continue
                tried += 1
                plain = aes.cbc_decrypt(kv[0], kv[1], data) if data else b""
            if f["stored"]:
                body = plain[:f["size"]]
                if zlib.crc32(body) == f["_crc"]:
                    return body, None, unp, "ok"
                continue
            state = copy.deepcopy(unp) if unp is not None and len(pws) > 1 else unp
            body, note, state = self._unpack4(f, plain, state, rep)
            if body is not None and zlib.crc32(body) == f["_crc"]:
                return body, None, state, "ok"
            if note and ("not supported" in note or "budget" in note or "preceding" in note):
                return None, note, None, "not checked"
        if not tried:
            return None, "encrypted (passwords over 28 characters are not supported)", None, "not tried"
        return None, "encrypted (password wrong)", None, "wrong"

    @staticmethod
    def _old_comment_view(c):
        """Decode a RAR 1.5 - 2.x embedded comment -> the JSON view (text when it decodes and its CRC16 matches)."""
        if not c:
            return None
        v = {k: x for k, x in c.items() if not k.startswith("_")}
        if c.get("damaged"):
            return v
        raw, text = c["_data"], None
        try:
            if c["_stored"]:
                text = raw[:c["unpacked_size"]]
            elif c["_ver"] == 15:
                from ..rar15unpack import Rar15Unpacker
                text = Rar15Unpacker().unpack(raw, c["unpacked_size"])
            elif c["_ver"] in (20, 26):
                from ..rar2unpack import Rar2Unpacker
                text = Rar2Unpacker().unpack(raw, c["unpacked_size"])
            elif c["_ver"] in (29, 36):
                from ..rar3unpack import Rar3Unpacker
                text = Rar3Unpacker().unpack(raw, c["unpacked_size"])
            else:
                v["note"] = f"compressed with the RAR {v['version_needed']} algorithm (not supported yet)"
        except ValueError as ex:
            v["note"] = f"does not decode: {ex}"
        if text is not None:
            v["crc_ok"] = zlib.crc32(text) & 0xFFFF == c["_crc16"]
            v["text"] = text.decode("cp437" if not text.isascii() else "ascii", "replace")
        else:
            v["packed_hex"] = raw[:512].hex()
        return v

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        pws = [p for p in (getattr(opts, "passwords", ()) or ()) if p]
        if data[:8] == SIG5:
            fmt = "RAR 5"
            info = parse5(data, 0, pws)
        elif data[:7] == SIG4:
            fmt = "RAR 1.5 - 4.x"
            info = parse4(data, 0, pws)
        else:
            rep.errors.append({"converter": self.id, "error": "no RAR signature"})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        volumes = None
        if info["archive"].get("volume") and not info["archive"].get("volume_number") and \
                (fmt == "RAR 5" or info["archive"].get("first_volume") or not re.search(r"\.part0*[2-9]\d*\.rar$", path, re.I)):
            vols = next_volumes(path)
            if vols:
                files, volumes, vprob = merge_volumes(data, info, fmt, vols, pws)
                info["files"] = files
                info["problems"] += vprob
                volumes[0]["name"] = os.path.basename(path)
        for pr in info["problems"][:30]:
            rep.warn(pr)
        entries = []
        crc_bad = 0
        n_child = 0
        undecoded = 0
        unp = None  # RAR 5 decoder state (carries over between solid members)
        unp3 = None  # RAR 2.9 decoder state (same)
        if fmt != "RAR 5" and info["archive"].get("solid"):
            # RAR 1.5 members carry no per-file solid flag: every file after the first continues the stream
            first = True
            for f in info["files"]:
                if f.get("service") or f.get("directory"):
                    continue
                if not first and f.get("_unp_ver") == 15:
                    f["solid"] = True
                first = False
        for f in info["files"]:
            raw = f["_raw"] if "_raw" in f else data[f["data_offset"]:f["data_offset"] + f["packed_size"]]
            e = {k: v for k, v in f.items() if not k.startswith("_") and k not in ("encryption", "old_comment")}
            if f.get("old_comment"):
                e["comment_block"] = self._old_comment_view(f["old_comment"])
                if "text" in e["comment_block"]:
                    e["comment"] = e["comment_block"]["text"]
            if "encryption" in f:
                e["encryption"] = {k: v for k, v in f["encryption"].items() if not k.startswith("_")}
            if len(raw) < f["packed_size"]:
                e["truncated"] = True
                rep.warn(f"{f['name']}: data truncated ({len(raw)} of {f['packed_size']} bytes)")
            body = None
            note = None
            if f.get("directory") or f.get("service") and f["name"] in ("QO", "RR"):
                pass
            elif "redirection" in f and not f["packed_size"]:
                e["link"] = True  # symlink / hard link / file copy: the target is in the record, no data
            elif f.get("split_before") or f.get("split_after"):
                note = "split across volumes"
            elif f.get("encrypted") and fmt != "RAR 5":
                body, note, unp3, st = self._decrypt4(f, raw, pws, unp3, rep)
                e["password"] = st
                if body is not None and f.get("_unpack_stats"):
                    e["decoder"] = f["_unpack_stats"]
            elif not f["stored"] and fmt != "RAR 5":
                body, note, unp3 = self._unpack4(f, raw, unp3, rep)
                if body is not None and f.get("_unpack_stats"):
                    e["decoder"] = f["_unpack_stats"]
            elif not f["stored"]:
                body, note, unp = self._unpack5(f, e, raw, pws, unp, rep)
            elif "encryption" in f:
                plain, st = _decrypt5_stored(f, raw, pws)
                e["password"] = st
                if plain is None:
                    note = f"encrypted (password {st})"
                else:
                    body = plain[:f["size"]] if f.get("size") is not None else plain
            else:
                body = bytes(raw[:f["size"]]) if f.get("size") is not None else bytes(raw)
            if body is not None and not f["stored"]:
                e["decompressed"] = True
            if body is not None and f["stored"] and f.get("size") is not None and len(body) != f["size"] \
                    and not e.get("truncated") and not (f.get("symlink") and f["host_os"] == "Unix"):
                rep.warn(f"{f['name']}: stored size {len(body)} != unpacked size {f['size']}")
            if body is not None and "_crc" in f:
                c = zlib.crc32(body)
                enc = f.get("encryption") or {}
                if enc.get("uses_mac_checksums") and enc.get("_hash_key"):
                    c = _mac_crc(c, enc["_hash_key"])
                    e["crc_is_mac"] = True
                e["crc_ok"] = c == f["_crc"]
                if not e["crc_ok"]:
                    crc_bad += 1
            if body is not None and (f.get("hash") or {}).get("type") == "BLAKE2sp" and f["hash"].get("hex"):
                dg = blake2sp(body)
                enc = f.get("encryption") or {}
                if enc.get("uses_mac_checksums") and enc.get("_hash_key"):
                    dg = hmac.new(enc["_hash_key"], dg, hashlib.sha256).digest()
                e["hash_ok"] = dg.hex() == f["hash"]["hex"]
                if not e["hash_ok"]:
                    crc_bad += 1
            if body is not None and f.get("service"):
                e["service_data"] = Blob(body, f["data_offset"], f"service {f['name']}")
                if f["name"] == "CMT":
                    e["comment"] = body.decode("utf-8", "replace")
            elif body is not None and not f.get("directory"):
                child = convert_child(body, f"{path}!/{f['name']}", opts)
                if f.get("_vol"):
                    e["volume"] = f["_vol"]
                e["child"] = len(rep.children)
                e["detected"] = child.format_id
                rep.children.append(child)
                n_child += 1
            elif raw and not f.get("directory"):
                e["decoded"] = False
                if note:
                    e["note"] = note
                if not f.get("service") or f["name"] not in ("QO", "RR"):
                    undecoded += 1
                rep.unparsed.append(Blob(raw, f["data_offset"] if not f.get("_vol") and "volumes" not in f else None,
                                         f"{f['name']}: {note or 'packed data'}"))
            elif raw:
                rep.unparsed.append(Blob(raw, f["data_offset"], f"{f['name']} data"))
            entries.append(e)
        end = info.get("end", len(data))
        he = info.get("header_encryption")
        locked = bool(he and he["password"] != "ok")
        if end < len(data) and not locked:
            tail = data[end:]
            if tail.strip(b"\0"):
                rep.warn(f"{len(tail)} byte(s) after the RAR end")
            rep.unparsed.append(Blob(tail, end, "bytes after the RAR archive"))
        # written by RAR 1.5 - 2.x: no RAR 2.9+ algorithm, no service blocks, no Unicode name / salt / extended time
        old_format = fmt != "RAR 5" and info["files"] and all(
            (f.get("_unp_ver") or 0) < 29 and not f.get("service") and not (f.get("_flags") or 0) & 0x1600
            for f in info["files"])
        if not info["end_seen"] and not locked:
            if old_format and end >= len(data) and not info.get("problems") and not info["archive"].get("volume"):
                # RAR 1.5 - 2.x writers end the archive after the last file block (no ENDARC block)
                info["archive"]["end_block"] = "none (RAR 1.5 - 2.x archives end after the last file block)"
            else:
                rep.warn("no end-of-archive block (truncated archive or a volume)")
        if crc_bad:
            rep.warn(f"{crc_bad} member(s) fail their CRC32 / BLAKE2sp check")
        if undecoded:
            rep.warn(f"{undecoded} member(s) not decoded (compressed / encrypted / split); packed bytes kept raw")
        if he and he["password"] != "ok":
            rep.warn(f"{'RAR 5' if fmt == 'RAR 5' else 'RAR 3.x / 4.x'} headers are encrypted (file names too); "
                     f"password {he['password']}" + ("; give it with --password" if he["password"] == "not given" else ""))
            rep.unparsed.append(Blob(data[info["end"]:], info["end"], "encrypted RAR headers + data"))
        arch = dict(info["archive"])
        if arch.get("old_comment"):
            arch["comment_block"] = self._old_comment_view(arch.pop("old_comment"))
        rep.data = {"format": fmt, "archive": arch, "header_encryption": he, "volumes": volumes,
                    "blocks": info["blocks"], "entries": entries}
        files = [e for e in entries if not e.get("service")]
        rep.summary = {"container": "rar", "format": fmt, "files": sum(1 for e in files if not e.get("directory")),
                       "directories": sum(1 for e in files if e.get("directory")),
                       "solid": bool(info["archive"].get("solid")), "volume": bool(info["archive"].get("volume")),
                       "methods": sorted({e["method"] for e in files if not e.get("directory")}),
                       "unpacked_bytes": sum(e.get("size") or 0 for e in files),
                       "packed_bytes": sum(e.get("packed_size") or 0 for e in files),
                       "converted": n_child, "not_decoded": undecoded}
        if volumes:
            rep.summary["volumes"] = len(volumes)
        if he:
            rep.summary["headers_encrypted"] = True
            rep.summary["password"] = he["password"]
        if any(e.get("encryption") or e.get("encrypted") for e in files):
            rep.summary["encrypted_members"] = sum(1 for e in files if e.get("encryption") or e.get("encrypted"))
        if crc_bad:
            rep.summary["crc_failures"] = crc_bad
        comments = [e["comment"] for e in entries if e.get("comment") and e.get("service")]
        if (arch.get("comment_block") or {}).get("text"):
            comments.insert(0, arch["comment_block"]["text"])
        if comments:
            rep.summary["comment"] = comments[0][:2000]
        rows = [{"name": e["name"], "type": "dir" if e.get("directory") else ("service" if e.get("service") else "file"),
                 "size": e.get("size"), "packed": e.get("packed_size"), "method": e.get("method"),
                 "mtime": e.get("mtime"), "crc32": e.get("crc32"), "crc_ok": e.get("crc_ok"),
                 "detected": e.get("detected"), "note": e.get("note")} for e in entries]
        rep.markdown_sections.append(("Entries", table(rows, opts)))
        return rep
