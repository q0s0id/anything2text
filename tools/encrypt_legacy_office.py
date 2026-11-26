"""Dev tool: encrypt legacy Office test samples ([MS-OFFCRYPTO] RC4 / RC4 CryptoAPI / XOR method 1) so the
decryption paths in a2t can be round-tripped without third-party files.

  encrypt_xls(workbook_stream, method, password) -> Workbook stream with FILEPASS + encrypted record data
  encrypt_doc(streams, method, password) -> streams (WordDocument + table stream must carry room for the header)
  encrypt_ppt(streams, password) -> streams (CryptSession10Container + new edit appended, persist objects encrypted)
method: "rc4" | "cryptoapi" | "cryptoapi40" | "xor" (xls only). Salts are fixed (deterministic samples).
"""
import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from a2t import msocrypt  # noqa: E402

SALT = bytes(range(0x10, 0x20))
VERIFIER = bytes(range(0xA0, 0xB0))


def encryption_info(method: str, password: str) -> tuple[bytes, msocrypt.Rc4Cipher]:
    if method == "rc4":
        ci = msocrypt.Rc4Cipher("rc4", SALT, b"", b"")
        base = ci._base(password)
        enc = rc4_block0(ci, base, VERIFIER + hashlib.md5(VERIFIER).digest())
        blob = struct.pack("<HH", 1, 1) + SALT + enc
    else:
        bits = 40 if method == "cryptoapi40" else 128
        ci = msocrypt.Rc4Cipher("cryptoapi", SALT, b"", b"", bits)
        base = ci._base(password)
        enc = rc4_block0(ci, base, VERIFIER + hashlib.sha1(VERIFIER).digest())
        csp = "Microsoft Enhanced Cryptographic Provider v1.0\0".encode("utf-16-le")
        hdr = struct.pack("<IIIIIIII", 0x04, 0, 0x6801, 0x8004, bits, 1, 0, 0) + csp
        ver = struct.pack("<I", 16) + SALT + enc[:16] + struct.pack("<I", 20) + enc[16:]
        blob = struct.pack("<HHII", 4, 2, 0x04, len(hdr)) + hdr + ver
    ci.base = base
    return blob, ci


def rc4_block0(ci, base, data):
    return msocrypt.rc4(ci.block_key(0, base), data)


def _ks_xor(data: bytes, ks: bytes, start: int, end: int, buf: bytearray):
    buf[start:end] = bytes(a ^ b for a, b in zip(data[start:end], ks[start:end]))


def encrypt_xls(wb: bytes, method: str, password: str) -> bytes:
    recs, p = [], 0
    while p + 4 <= len(wb):
        t, ln = struct.unpack_from("<HH", wb, p)
        recs.append([t, bytearray(wb[p + 4:p + 4 + ln])])
        p += 4 + ln
    if method == "xor":
        k, v = msocrypt.xor_key(password), msocrypt.xor_verifier(password)
        fp = struct.pack("<HHH", 0, k, v)
        ci = msocrypt.XorCipher(k, v)
        assert ci.unlock([password])
    else:
        blob, ci = encryption_info(method, password)
        fp = struct.pack("<H", 1) + blob
    shift = 4 + len(fp)
    for r in recs:
        if r[0] == 0x0085:
            struct.pack_into("<I", r[1], 0, struct.unpack_from("<I", r[1], 0)[0] + shift)
    recs.insert(1, [0x002F, bytearray(fp)])
    out = bytearray()
    for t, d in recs:
        out += struct.pack("<HH", t, len(d)) + d
    plain = bytes(out)
    ks = ci.keystream(len(plain), 1024) if method != "xor" else None
    p = 0
    for i, (t, d) in enumerate(recs):
        ds, de = p + 4, p + 4 + len(d)
        if i > 1 and t not in (0x0809, 0x002F, 0x00E1, 0x0194, 0x0195, 0x0196, 0x0138):
            s0 = ds + 4 if t == 0x0085 else ds
            if ks is not None:
                _ks_xor(plain, ks, s0, de, out)
            else:  # inverse of XorCipher.decrypt_record: xor, then rotate right 3
                a, n = ci.array, len(d)
                for j in range(s0, de):
                    x = plain[j] ^ a[(ds + n + (j - ds)) & 15]
                    out[j] = ((x >> 3) | (x << 5)) & 0xFF
        p = de
    return bytes(out)


def encrypt_doc(streams: dict, method: str, password: str) -> dict:
    """The table stream must start with len(encryption header) reserved bytes (FIB fc's already account for them)."""
    blob, ci = encryption_info(method, password)
    w = bytearray(streams["WordDocument"])
    tname = "1Table" if struct.unpack_from("<H", w, 10)[0] & 0x0200 else "0Table"
    t = bytearray(streams[tname])
    t[:len(blob)] = blob
    flags = struct.unpack_from("<H", w, 10)[0] | 0x0100
    struct.pack_into("<H", w, 10, flags)
    struct.pack_into("<I", w, 14, len(blob))
    out = dict(streams)
    ew = ci.decrypt_stream(bytes(w), 512)
    out["WordDocument"] = bytes(w[:68]) + ew[68:]
    et = ci.decrypt_stream(bytes(t), 512)
    out[tname] = bytes(t[:len(blob)]) + et[len(blob):]
    if "Data" in streams:
        out["Data"] = ci.decrypt_stream(streams["Data"], 512)
    return out


def encrypt_ppt(streams: dict, password: str, method: str = "cryptoapi") -> dict:
    b = bytearray(streams["PowerPoint Document"])
    cu = bytearray(streams["Current User"])
    off_edit = struct.unpack_from("<I", cu, 16)[0]
    # walk the edit chain (newest first): persist id -> offset, newest wins
    pmap, off, last = {}, off_edit, None
    while off:
        d = b[off + 8:off + 8 + struct.unpack_from("<I", b, off + 4)[0]]
        if last is None:
            last = bytes(d)
        prev, pdir = struct.unpack_from("<II", d, 8)
        q, end = pdir + 8, pdir + 8 + struct.unpack_from("<I", b, pdir + 4)[0]
        while q < end:
            w = struct.unpack_from("<I", b, q)[0]
            q += 4
            for k in range(w >> 20):
                pmap.setdefault((w & 0xFFFFF) + k, struct.unpack_from("<I", b, q)[0])
                q += 4
        off = prev
    blob, ci = encryption_info(method, password)
    for pid, o in pmap.items():
        ln = struct.unpack_from("<I", b, o + 4)[0]
        b[o:o + 8 + ln] = ci.decrypt_block(bytes(b[o:o + 8 + ln]), pid)
    esid = max(pmap) + 1
    so = len(b)
    b += struct.pack("<HHI", 0xF, 0x2F14, len(blob)) + blob
    pd = len(b)
    b += struct.pack("<HHI", 0, 6002, 8) + struct.pack("<II", esid | (1 << 20), so)
    ne = len(b)
    last_slide, ver, minv, majv, _prev, _pdir, docref, seed, lastview = struct.unpack_from("<IHBBIIIIH", last, 0)
    b += struct.pack("<HHI", 0, 4085, 32) + struct.pack("<IHBBIIIIHHI", last_slide, ver, minv, majv, off_edit, pd, docref,
                                                       esid + 1, lastview, 0, esid)
    struct.pack_into("<II", cu, 12, 0xF3D1C4DF, ne)
    out = dict(streams)
    out["PowerPoint Document"] = bytes(b)
    out["Current User"] = bytes(cu)
    return out
