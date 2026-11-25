#!/usr/bin/env python3
"""Build a small, structurally valid APK from scratch (no Android SDK on the box).

tests/samples/android/hello.apk contains:
- AndroidManifest.xml: hand-encoded AXML (UTF-16 string pool, resource map, android ns,
  uses-sdk, 2 permissions, application with @string/app_name label + @drawable icon ref,
  launcher activity with intent filter, service, receiver, provider);
- res/layout/main.xml: AXML with a UTF-8 string pool (dimension, color, bool, ref attrs);
- resources.arsc: package com.example.hello, string app_name (default + "ru"), drawable icon path;
- classes.dex: 2 classes (MainActivity extends android.app.Activity, Util), fields, methods,
  code items; correct adler32 checksum + sha1 signature;
- res/drawable/icon.png (tiny PNG), lib/x86_64/liba2t.so (tests/samples/exe ELF);
- META-INF v1 files (MANIFEST.MF, CERT.SF, CERT.RSA = PKCS#7 with a synthetic self-made cert);
- APK Signing Block with a synthetic v2 signer (real digests over nothing meaningful; the
  signature bytes are random-looking filler: structure only, not cryptographically valid),
  a v3 block and verity padding.
Also writes damaged variants: truncated_manifest.apk, bad_dex.dex.
"""
import hashlib
import io
import os
import struct
import zipfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "android")
NS = "http://schemas.android.com/apk/res/android"


# ------------------------------------------------------------------ AXML
def string_pool(strings, utf8=False):
    data = b""
    offs = []
    for s in strings:
        offs.append(len(data))
        if utf8:
            b = s.encode("utf-8")
            assert len(s) < 128 and len(b) < 128
            data += bytes([len(s), len(b)]) + b + b"\0"
        else:
            data += struct.pack("<H", len(s)) + s.encode("utf-16-le") + b"\0\0"
    while len(data) % 4:
        data += b"\0"
    hsz = 28
    sstart = hsz + 4 * len(strings)
    body = struct.pack(f"<{len(strings)}I", *offs) + data
    return struct.pack("<HHIIIIII", 1, hsz, hsz + len(body), len(strings), 0, 0x100 if utf8 else 0, sstart, 0) + body


class Axml:
    def __init__(self, attr_ids, utf8=False):
        # attribute-name strings come first so the resource map indexes them
        self.strings = list(attr_ids)
        self.ids = [attr_ids[k] for k in attr_ids]
        self.utf8 = utf8
        self.chunks = b""

    def s(self, x):
        if x is None:
            return 0xFFFFFFFF
        if x not in self.strings:
            self.strings.append(x)
        return self.strings.index(x)

    def ns(self, start, prefix, uri, line=1):
        self.chunks += struct.pack("<HHIIIII", 0x100 if start else 0x101, 16, 24, line, 0xFFFFFFFF, self.s(prefix), self.s(uri))

    def start(self, tag, attrs, line=1):
        # attrs: list of (ns, name, type, data, raw)
        ab = b""
        for ns, name, t, d, raw in attrs:
            ab += struct.pack("<IIIHBBI", self.s(ns), self.s(name), self.s(raw) if raw is not None else 0xFFFFFFFF, 8, 0, t, d)
        body = struct.pack("<IIHHHHHH", 0xFFFFFFFF, self.s(tag), 20, 20, len(attrs), 0, 0, 0) + ab
        self.chunks += struct.pack("<HHIII", 0x102, 16, 16 + len(body), line, 0xFFFFFFFF) + body

    def end(self, tag, line=1):
        self.chunks += struct.pack("<HHIIIII", 0x103, 16, 24, line, 0xFFFFFFFF, 0xFFFFFFFF, self.s(tag))

    def bytes(self):
        sp = string_pool(self.strings, self.utf8)
        rm = struct.pack("<HHI", 0x180, 8, 8 + 4 * len(self.ids)) + struct.pack(f"<{len(self.ids)}I", *self.ids)
        body = sp + rm + self.chunks
        return struct.pack("<HHI", 3, 8, 8 + len(body)) + body


STR, REF, INT, BOOL, DIM, COLOR = 0x03, 0x01, 0x10, 0x12, 0x05, 0x1c


def manifest():
    ids = {"versionCode": 0x0101021b, "versionName": 0x0101021c, "compileSdkVersion": 0x01010572, "minSdkVersion": 0x0101020c,
           "targetSdkVersion": 0x01010270, "name": 0x01010003, "label": 0x01010001, "icon": 0x01010002, "exported": 0x01010010,
           "authorities": 0x01010018}
    a = Axml(ids)
    A = lambda n, t, d, raw=None: (NS, n, t, d, raw)
    a.ns(True, "android", NS)
    vn = a.s("1.2.3")
    a.start("manifest", [A("versionCode", INT, 42), A("versionName", STR, vn, "1.2.3"), A("compileSdkVersion", INT, 34),
                         (None, "package", STR, a.s("com.example.hello"), "com.example.hello")], 2)
    a.start("uses-sdk", [A("minSdkVersion", INT, 21), A("targetSdkVersion", INT, 34)], 3); a.end("uses-sdk", 3)
    for i, p in enumerate(("android.permission.INTERNET", "android.permission.CAMERA")):
        a.start("uses-permission", [A("name", STR, a.s(p), p)], 4 + i); a.end("uses-permission", 4 + i)
    a.start("application", [A("label", REF, 0x7f020000), A("icon", REF, 0x7f010000)], 6)
    a.start("activity", [A("name", STR, a.s(".MainActivity"), ".MainActivity"), A("exported", BOOL, 0xFFFFFFFF)], 7)
    a.start("intent-filter", [], 8)
    a.start("action", [A("name", STR, a.s("android.intent.action.MAIN"), "android.intent.action.MAIN")], 9); a.end("action", 9)
    a.start("category", [A("name", STR, a.s("android.intent.category.LAUNCHER"), "android.intent.category.LAUNCHER")], 10); a.end("category", 10)
    a.end("intent-filter", 11)
    a.end("activity", 12)
    a.start("service", [A("name", STR, a.s(".SyncService"), ".SyncService"), A("exported", BOOL, 0)], 13); a.end("service", 13)
    a.start("receiver", [A("name", STR, a.s(".BootReceiver"), ".BootReceiver")], 14)
    a.start("intent-filter", [], 15)
    a.start("action", [A("name", STR, a.s("android.intent.action.BOOT_COMPLETED"), "android.intent.action.BOOT_COMPLETED")], 16); a.end("action", 16)
    a.end("intent-filter", 17)
    a.end("receiver", 18)
    a.start("provider", [A("name", STR, a.s(".DataProvider"), ".DataProvider"), A("authorities", STR, a.s("com.example.hello.data"), "com.example.hello.data")], 19)
    a.end("provider", 19)
    a.end("application", 20)
    a.end("manifest", 21)
    a.ns(False, "android", NS)
    return a.bytes()


def layout():
    ids = {"orientation": 0x010100c4, "layout_width": 0x010100f4, "textSize": 0x01010095, "textColor": 0x01010098,
           "text": 0x0101014f, "enabled": 0x0101000e}
    a = Axml(ids, utf8=True)
    A = lambda n, t, d, raw=None: (NS, n, t, d, raw)
    a.ns(True, "android", NS)
    a.start("LinearLayout", [A("orientation", INT, 1), A("layout_width", INT, 0xFFFFFFFF)])
    # 16sp: mantissa 16 << 8, radix 0 (23p0), unit sp=2
    a.start("TextView", [A("textSize", DIM, (16 << 8) | 2), A("textColor", COLOR, 0xFF336699), A("text", REF, 0x7f020000),
                         A("enabled", BOOL, 0)])
    a.end("TextView")
    a.end("LinearLayout")
    a.ns(False, "android", NS)
    return a.bytes()


# ------------------------------------------------------------------ resources.arsc
def arsc():
    gstrings = ["Hello A2T", "Привет A2T", "res/drawable/icon.png"]
    gpool = string_pool(gstrings, utf8=True)
    tpool = string_pool(["drawable", "string"], utf8=True)
    kpool = string_pool(["icon", "app_name"], utf8=True)

    def config(lang=b"\0\0"):
        c = bytearray(64)
        struct.pack_into("<I", c, 0, 64)
        c[8:10] = lang
        return bytes(c)

    def type_chunk(tid, entries, cfg):
        # entries: list of (key, dtype, data)
        hsz = 20 + len(cfg)
        offs, eb = [], b""
        for key, t, dv in entries:
            offs.append(len(eb))
            eb += struct.pack("<HHI", 8, 0, key) + struct.pack("<HBBI", 8, 0, t, dv)
        estart = hsz + 4 * len(entries)
        body = struct.pack(f"<{len(entries)}I", *offs) + eb
        return struct.pack("<HHIBBHII", 0x201, hsz, hsz + len(body), tid, 0, 0, len(entries), estart) + cfg + body

    def spec(tid, n):
        return struct.pack("<HHIBBHI", 0x202, 16, 16 + 4 * n, tid, 0, 0, n) + b"\0\0\0\0" * n

    chunks = spec(1, 1) + type_chunk(1, [(0, STR, 2)], config()) + spec(2, 1) + type_chunk(2, [(1, STR, 0)], config()) + \
        type_chunk(2, [(1, STR, 1)], config(b"ru"))
    hsz = 288
    name = "com.example.hello".encode("utf-16-le").ljust(256, b"\0")
    tso = hsz
    kso = hsz + len(tpool)
    pkg_body = tpool + kpool + chunks
    pkg = struct.pack("<HHII", 0x200, hsz, hsz + len(pkg_body), 0x7f) + name + struct.pack("<IIIII", tso, 2, kso, 2, 0) + pkg_body
    body = gpool + pkg
    return struct.pack("<HHII", 2, 12, 12 + len(body), 1) + body


# ------------------------------------------------------------------ DEX
def uleb(v):
    out = b""
    while True:
        b = v & 0x7F; v >>= 7
        if v:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def dex():
    C1, C2 = "Lcom/example/hello/MainActivity;", "Lcom/example/hello/Util;"
    SUP, OBJ, BUN, STRT = "Landroid/app/Activity;", "Ljava/lang/Object;", "Landroid/os/Bundle;", "Ljava/lang/String;"
    fields = [(C1, STRT, "TAG", 0x19), (C2, "I", "counter", 0x2)]  # public static final / private
    # (class, name, return, params, access, has_code, direct)
    methods = [(C1, "<init>", "V", [], 0x10001, True, True), (C1, "onCreate", "V", [BUN], 0x4, True, False),
               (C2, "<init>", "V", [], 0x10001, True, True), (C2, "add", "I", ["I", "I"], 0x9, True, True),
               (SUP, "onCreate", "V", [BUN], 0, False, None)]
    shorty = lambda r, ps: "".join(("L" if t.startswith(("L", "[")) else t) for t in [r] + ps)
    protos = sorted({(r, tuple(ps)) for _c, _n, r, ps, *_ in methods})
    types = sorted({C1, C2, SUP, OBJ, BUN, STRT, "V", "I"})
    strings = set(types) | {f[2] for f in fields} | {m[1] for m in methods} | {shorty(r, list(ps)) for r, ps in protos} | {"MainActivity.java", "hello"}
    strings = sorted(strings)
    types = sorted(types, key=strings.index)
    protos = sorted(protos, key=lambda p: (types.index(p[0]), [types.index(x) for x in p[1]]))
    fid = sorted(fields, key=lambda f: (types.index(f[0]), strings.index(f[2]), types.index(f[1])))
    mid = sorted(methods, key=lambda m: (types.index(m[0]), strings.index(m[1]), protos.index((m[2], tuple(m[3])))))
    classes = [(C1, SUP, 0x1, "MainActivity.java"), (C2, OBJ, 0x11, None)]
    n_str, n_typ, n_pro, n_fld, n_met, n_cls = len(strings), len(types), len(protos), len(fid), len(mid), len(classes)
    off = 0x70
    so = off; off += 4 * n_str
    to = off; off += 4 * n_typ
    po = off; off += 12 * n_pro
    fo = off; off += 8 * n_fld
    mo = off; off += 8 * n_met
    co = off; off += 32 * n_cls
    data_off = off
    data = bytearray()
    def align4():
        while (data_off + len(data)) % 4:
            data.append(0)
    # type lists
    tl_off = {}
    for r, ps in protos:
        if ps and ps not in tl_off:
            align4()
            tl_off[ps] = data_off + len(data)
            data.extend(struct.pack("<I", len(ps)) + b"".join(struct.pack("<H", types.index(t)) for t in ps))
    # code items: return-void (0x000e) or add-int/2addr+return
    code_off = {}
    for m in mid:
        if m[5]:
            align4()
            code_off[m[:2]] = data_off + len(data)
            if m[1] == "add":
                insns = [0xB021, 0x000F]  # add-int/2addr v0? (illustrative) ; return v0
                data.extend(struct.pack("<HHHHII", 2, 2, 0, 0, 0, len(insns)) + b"".join(struct.pack("<H", i) for i in insns))
            else:
                data.extend(struct.pack("<HHHHII", 1, 1, 0, 0, 0, 1) + struct.pack("<H", 0x000E))
    # class data
    cd_off = {}
    for cls, *_ in classes:
        cd_off[cls] = data_off + len(data)
        sf = [f for f in fid if f[0] == cls and f[3] & 0x8]
        inf = [f for f in fid if f[0] == cls and not f[3] & 0x8]
        dm = [m for m in mid if m[0] == cls and m[6]]
        vm = [m for m in mid if m[0] == cls and m[6] is False]
        b = uleb(len(sf)) + uleb(len(inf)) + uleb(len(dm)) + uleb(len(vm))
        for lst in (sf, inf):
            prev = 0
            for f in lst:
                i = fid.index(f); b += uleb(i - prev) + uleb(f[3]); prev = i
        for lst in (dm, vm):
            prev = 0
            for m in lst:
                i = mid.index(m); b += uleb(i - prev) + uleb(m[4]) + uleb(code_off[m[:2]]); prev = i
        data.extend(b)
    # string data
    sd_off = []
    for s in strings:
        sd_off.append(data_off + len(data))
        data.extend(uleb(len(s)) + s.encode("utf-8") + b"\0")
    align4()
    map_off = data_off + len(data)
    items = [(0x0000, 1, 0), (0x0001, n_str, so), (0x0002, n_typ, to), (0x0003, n_pro, po), (0x0004, n_fld, fo),
             (0x0005, n_met, mo), (0x0006, n_cls, co), (0x2002, n_str, sd_off[0]), (0x1000, 1, map_off)]
    data.extend(struct.pack("<I", len(items)) + b"".join(struct.pack("<HHII", t, 0, n, o) for t, n, o in items))
    total = data_off + len(data)
    body = bytearray()
    body += b"".join(struct.pack("<I", o) for o in sd_off)
    body += b"".join(struct.pack("<I", strings.index(t)) for t in types)
    for r, ps in protos:
        body += struct.pack("<III", strings.index(shorty(r, list(ps))), types.index(r), tl_off.get(ps, 0))
    for c, t, n, _a in fid:
        body += struct.pack("<HHI", types.index(c), types.index(t), strings.index(n))
    for c, n, r, ps, *_ in mid:
        body += struct.pack("<HHI", types.index(c), protos.index((r, tuple(ps))), strings.index(n))
    for cls, sup, acc, src in classes:
        body += struct.pack("<8I", types.index(cls), acc, types.index(sup), 0, strings.index(src) if src else 0xFFFFFFFF, 0, cd_off[cls], 0)
    hdr = bytearray(b"dex\n035\0" + b"\0" * 24)
    hdr += struct.pack("<20I", total, 0x70, 0x12345678, 0, 0, map_off, n_str, so, n_typ, to, n_pro, po, n_fld, fo, n_met, mo,
                       n_cls, co, len(data), data_off)
    d = bytearray(hdr + body + data)
    assert len(d) == total
    d[12:32] = hashlib.sha1(bytes(d[32:])).digest()
    d[8:12] = struct.pack("<I", zlib.adler32(bytes(d[12:])) & 0xFFFFFFFF)
    return bytes(d)


# ------------------------------------------------------------------ DER cert / PKCS#7
def der(tag, body):
    n = len(body)
    if n < 128:
        ln = bytes([n])
    else:
        lb = n.to_bytes((n.bit_length() + 7) // 8, "big"); ln = bytes([0x80 | len(lb)]) + lb
    return bytes([tag]) + ln + body


def oid(s):
    p = [int(x) for x in s.split(".")]
    out = bytes([p[0] * 40 + p[1]])
    for v in p[2:]:
        enc = [v & 0x7F]; v >>= 7
        while v:
            enc.append(0x80 | (v & 0x7F)); v >>= 7
        out += bytes(reversed(enc))
    return der(0x06, out)


def name(cn, o, c):
    rdn = lambda k, v, t=0x0C: der(0x31, der(0x30, oid(k) + der(t, v.encode())))
    return der(0x30, rdn("2.5.4.6", c, 0x13) + rdn("2.5.4.10", o) + rdn("2.5.4.3", cn))


def cert():
    alg = der(0x30, oid("1.2.840.113549.1.1.11") + b"\x05\x00")
    subj = name("A2T Test Signer", "anything2text", "RU")
    tbs = der(0x30, der(0xA0, der(0x02, b"\x02")) + der(0x02, b"\x01\x23\x45") + alg + subj +
              der(0x30, der(0x17, b"260101000000Z") + der(0x17, b"360101000000Z")) + subj +
              der(0x30, der(0x30, oid("1.2.840.113549.1.1.1") + b"\x05\x00") + der(0x03, b"\x00" + b"\x30\x03\x02\x01\x03")))
    return der(0x30, tbs + alg + der(0x03, b"\x00" + bytes(range(32))))


def pkcs7(c):
    sd = der(0x30, der(0x02, b"\x01") + der(0x31, b"") + der(0x30, oid("1.2.840.113549.1.7.1")) + der(0xA0, c) + der(0x31, b""))
    return der(0x30, oid("1.2.840.113549.1.7.2") + der(0xA0, sd))


# ------------------------------------------------------------------ signing block
def lp(b):
    return struct.pack("<I", len(b)) + b


def signer(c, v3):
    digests = lp(lp(struct.pack("<I", 0x0103) + lp(hashlib.sha256(b"a2t").digest())))
    certs = lp(lp(c))
    attrs = lp(b"")
    sd = digests + certs + (struct.pack("<II", 24, 0x7FFFFFFF) if v3 else b"") + attrs
    sigs = lp(lp(struct.pack("<I", 0x0103) + lp(bytes(256))))
    pk = lp(b"\x30\x03\x02\x01\x03")
    return lp(sd) + (struct.pack("<II", 24, 0x7FFFFFFF) if v3 else b"") + sigs + pk


def signing_block(c):
    pairs = b""
    for pid, val in ((0x7109871A, lp(lp(signer(c, False)))), (0xF05368C0, lp(lp(signer(c, True)))), (0x42726577, bytes(64))):
        pairs += struct.pack("<QI", len(val) + 4, pid) + val
    size = len(pairs) + 8 + 16
    return struct.pack("<Q", size) + pairs + struct.pack("<Q", size) + b"APK Sig Block 42"


def insert_block(z: bytes, blk: bytes) -> bytes:
    i = z.rfind(b"PK\x05\x06")
    cd = struct.unpack_from("<I", z, i + 16)[0]
    out = bytearray(z[:cd] + blk + z[cd:])
    j = i + len(blk)
    struct.pack_into("<I", out, j + 16, cd + len(blk))
    return bytes(out)


def png():
    raw = b"\0\xff\0\0\xff\0\xff\0\0\0\xff\xff\xff\xff\xff"  # 2x2 RGB? use 1 row filter + 2 px... keep simple 1x1
    raw = b"\0\x33\x66\x99"
    chunk = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def main():
    os.makedirs(OUT, exist_ok=True)
    c = cert()
    files = {"AndroidManifest.xml": manifest(), "classes.dex": dex(), "resources.arsc": arsc(), "res/layout/main.xml": layout(),
             "res/drawable/icon.png": png()}
    so = os.path.join(ROOT, "tests", "samples", "exe", "liba2t.so")
    with open(so, "rb") as f:
        files["lib/x86_64/liba2t.so"] = f.read()
    mf = "Manifest-Version: 1.0\r\nCreated-By: a2t gen_apk_sample\r\n\r\n" + "".join(
        f"Name: {n}\r\nSHA-256-Digest: {hashlib.sha256(b).hexdigest()}\r\n\r\n" for n, b in files.items())
    sf = "Signature-Version: 1.0\r\nX-Android-APK-Signed: 2, 3\r\nSHA-256-Digest-Manifest: " + hashlib.sha256(mf.encode()).hexdigest() + "\r\n\r\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, b in files.items():
            zi = zipfile.ZipInfo(n, (2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED if n.endswith((".arsc", ".so", ".png")) else zipfile.ZIP_DEFLATED
            z.writestr(zi, b)
        for n, b in (("META-INF/MANIFEST.MF", mf.encode()), ("META-INF/CERT.SF", sf.encode()), ("META-INF/CERT.RSA", pkcs7(c))):
            zi = zipfile.ZipInfo(n, (2026, 1, 1, 0, 0, 0)); zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, b)
    apk = insert_block(buf.getvalue(), signing_block(c))
    with open(os.path.join(OUT, "hello.apk"), "wb") as f:
        f.write(apk)
    with open(os.path.join(OUT, "hello.dex"), "wb") as f:
        f.write(files["classes.dex"])
    with open(os.path.join(OUT, "main_layout.axml"), "wb") as f:
        f.write(files["res/layout/main.xml"])
    print("wrote", OUT, len(apk), "bytes")


if __name__ == "__main__":
    main()
