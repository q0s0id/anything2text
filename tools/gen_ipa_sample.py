#!/usr/bin/env python3
"""Build synthetic iOS samples from scratch (no Xcode / Mach-O linker on the box).

Writes tests/samples/ios/:
- hello.ipa: Payload/Hello.app with a binary Info.plist, a fat (armv7 + arm64) main executable,
  embedded.mobileprovision (real CMS SignedData made with `cryptography`, DER), _CodeSignature/
  CodeResources (XML, real file hashes), Frameworks/A2TKit.framework (arm64 MH_DYLIB, ad-hoc
  signed), PlugIns/Widget.appex (binary Info.plist + thin arm64 executable), an icon PNG, a
  .strings file, iTunesMetadata.plist + iTunesArtwork at the archive root.
- Every Mach-O is hand-built with struct: header, segments + sections, LC_DYLD_CHAINED_FIXUPS /
  LC_DYLD_EXPORTS_TRIE (arm64) or LC_DYLD_INFO_ONLY with rebase/bind/lazy-bind opcodes + export
  trie (armv7), symtab/dysymtab, dylibs, rpath, UUID, build version / version-min, source
  version, LC_MAIN or LC_UNIXTHREAD, encryption info, function starts, data in code, and a
  code signature SuperBlob: CodeDirectory (sha1, plus an alternate sha256 one) with real page
  hashes and special-slot hashes (Info.plist, Requirements, CodeResources, Entitlements, DER
  entitlements), a designated Requirement, XML + DER entitlements, and a hand-assembled CMS
  SignedData (detached, signed attributes incl. the Apple CDHashes plist), signed with RSA.
- hello_fat64.macho (fat64: x86_64 + arm64), hello_ppc.macho (32-bit big-endian PowerPC with
  LC_UNIXTHREAD), embedded_ber.mobileprovision (`openssl cms -stream`: BER indefinite lengths),
  all_types.bplist (hand-written bplist00: null, fill, bools, 1/2/4/8/16-byte ints, real32/64,
  dates, data, ASCII/UTF-16 strings, UID, array, set, ordered set, dict, extended counts, an
  unreachable object), cert/key used for signing (PEM).
Keys are generated fresh each run, so hashes differ between runs; the tests only check structure.
"""
import datetime
import hashlib
import io
import os
import plistlib
import struct
import subprocess
import tempfile
import zipfile
import zlib

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "ios")
TEAM = "ABCDE12345"
BUNDLE = "com.example.hello"
PAGE = 0x1000


def al(n, a):
    return (n + a - 1) // a * a


def pad(b, a):
    return b + bytes(al(len(b), a) - len(b))


def uleb(v):
    out = bytearray()
    while True:
        x = v & 0x7F; v >>= 7
        out.append(x | (0x80 if v else 0))
        if not v:
            return bytes(out)


# ------------------------------------------------------------------ DER helpers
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


def der_int(v):
    return der(0x02, v.to_bytes(max(1, (v.bit_length() + 8) // 8), "big"))


def der_ent_value(v):
    if isinstance(v, bool):
        return der(0x01, b"\xff" if v else b"\0")
    if isinstance(v, int):
        return der_int(v)
    if isinstance(v, str):
        return der(0x0C, v.encode())
    if isinstance(v, list):
        return der(0x30, b"".join(der_ent_value(x) for x in v))
    if isinstance(v, dict):
        return der(0xB0, b"".join(der(0x30, der(0x0C, k.encode()) + der_ent_value(x)) for k, x in sorted(v.items())))
    raise TypeError(v)


def der_entitlements(d):
    return der(0x70, der_int(1) + der_ent_value(d))


# ------------------------------------------------------------------ certificates
def make_certs():
    rkey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    lkey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nb, na = datetime.datetime(2026, 1, 1), datetime.datetime(2027, 11, 25)
    rname = x509.Name([x509.NameAttribute(NameOID.COUNTRY_NAME, "US"), x509.NameAttribute(NameOID.ORGANIZATION_NAME, "A2T Fake Apple"),
                       x509.NameAttribute(NameOID.COMMON_NAME, "A2T Fake Worldwide Developer Relations")])
    lname = x509.Name([x509.NameAttribute(NameOID.USER_ID, TEAM + ".dev"),
                       x509.NameAttribute(NameOID.COMMON_NAME, f"Apple Development: A2T Tester ({TEAM})"),
                       x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, TEAM),
                       x509.NameAttribute(NameOID.ORGANIZATION_NAME, "A2T Test Team"), x509.NameAttribute(NameOID.COUNTRY_NAME, "US")])
    root = (x509.CertificateBuilder().subject_name(rname).issuer_name(rname).public_key(rkey.public_key()).serial_number(0x1001)
            .not_valid_before(nb).not_valid_after(datetime.datetime(2036, 1, 1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(rkey, hashes.SHA256()))
    leaf = (x509.CertificateBuilder().subject_name(lname).issuer_name(rname).public_key(lkey.public_key()).serial_number(0x5EED)
            .not_valid_before(nb).not_valid_after(na).sign(rkey, hashes.SHA256()))
    return root, leaf, lkey


def cms_detached(content: bytes, leaf, lkey, root, cdhashes_plist: bytes | None, cdhash256: bytes | None):
    """Hand-assembled CMS SignedData (detached) with Apple-style signed attributes."""
    sha = oid("2.16.840.1.101.3.4.2.1")
    alg = der(0x30, sha + b"\x05\x00")

    def attr(o, val):
        return der(0x30, oid(o) + der(0x31, val))
    attrs = [attr("1.2.840.113549.1.9.3", oid("1.2.840.113549.1.7.1")),
             attr("1.2.840.113549.1.9.5", der(0x17, b"261125120000Z")),
             attr("1.2.840.113549.1.9.4", der(0x04, hashlib.sha256(content).digest()))]
    if cdhashes_plist is not None:
        attrs.append(attr("1.2.840.113635.100.9.1", der(0x04, cdhashes_plist)))
    if cdhash256 is not None:
        attrs.append(attr("1.2.840.113635.100.9.2", der(0x30, sha + der(0x04, cdhash256))))
    attrs.sort()  # DER SET OF ordering
    signed_set = der(0x31, b"".join(attrs))
    sig = lkey.sign(signed_set, padding.PKCS1v15(), hashes.SHA256())
    leaf_der = leaf.public_bytes(serialization.Encoding.DER)
    root_der = root.public_bytes(serialization.Encoding.DER)
    issuer = leaf.issuer.public_bytes()
    si = der(0x30, der_int(1) + der(0x30, issuer + der_int(leaf.serial_number)) + alg + b"\xa0" + signed_set[1:] +
             der(0x30, oid("1.2.840.113549.1.1.1") + b"\x05\x00") + der(0x04, sig))
    sd = der(0x30, der_int(1) + der(0x31, alg) + der(0x30, oid("1.2.840.113549.1.7.1")) + der(0xA0, leaf_der + root_der) + der(0x31, si))
    return der(0x30, oid("1.2.840.113549.1.7.2") + der(0xA0, sd))


# ------------------------------------------------------------------ code signature
def blob(magic, body):
    return struct.pack(">II", magic, 8 + len(body)) + body


def req_data(b):
    return struct.pack(">I", len(b)) + pad(b, 4)


def designated_requirement(ident, cn):
    and_ = lambda a, b: struct.pack(">I", 6) + a + b  # noqa: E731
    ident_ = struct.pack(">I", 2) + req_data(ident.encode())
    generic = struct.pack(">I", 15)
    certfield = struct.pack(">Ii", 11, 0) + req_data(b"subject.CN") + struct.pack(">I", 1) + req_data(cn.encode())
    certgen = struct.pack(">Ii", 14, 1) + req_data(oid("1.2.840.113635.100.6.2.1")[2:]) + struct.pack(">I", 0)
    expr = and_(ident_, and_(generic, and_(certfield, certgen)))
    req = blob(0xFADE0C00, struct.pack(">I", 1) + expr)
    return blob(0xFADE0C01, struct.pack(">III", 1, 3, 20) + req)


def code_directory(image: bytes, ident: str, team: str | None, htype: int, specials: dict, flags: int, exec_seg_limit: int):
    hsize = {1: 20, 2: 32}[htype]
    hf = {1: hashlib.sha1, 2: hashlib.sha256}[htype]
    nspecial = max(specials) if specials else 0
    ncode = (len(image) + PAGE - 1) // PAGE
    hdr_len = 88
    ident_b = ident.encode() + b"\0"
    team_b = (team.encode() + b"\0") if team else b""
    ident_off = hdr_len
    team_off = ident_off + len(ident_b) if team else 0
    hash_off = hdr_len + len(ident_b) + len(team_b) + nspecial * hsize
    length = hash_off + ncode * hsize
    out = struct.pack(">7I2I4BI", 0xFADE0C02, length, 0x20400, flags, hash_off, ident_off, nspecial, ncode, len(image),
                      hsize, htype, 0, 12, 0)
    out += struct.pack(">II", 0, team_off) + struct.pack(">IQ", 0, 0) + struct.pack(">3Q", 0, exec_seg_limit, 1)
    assert len(out) == hdr_len
    out += ident_b + team_b
    for k in range(nspecial, 0, -1):
        out += hf(specials[k]).digest() if k in specials else bytes(hsize)
    for k in range(ncode):
        out += hf(image[k * PAGE:(k + 1) * PAGE]).digest()
    assert len(out) == length
    return out


def superblob(image, ident, team, info_plist, code_resources, entitlements, signer, adhoc, exec_seg_limit):
    reqs = designated_requirement(ident, f"Apple Development: A2T Tester ({TEAM})") if not adhoc else blob(0xFADE0C01, struct.pack(">I", 0))
    specials = {2: reqs}
    if info_plist is not None:
        specials[1] = info_plist
    if code_resources is not None:
        specials[3] = code_resources
    ent_blob = der_blob = None
    if entitlements is not None:
        ent_blob = blob(0xFADE7171, plistlib.dumps(entitlements, fmt=plistlib.FMT_XML))
        der_blob = blob(0xFADE7172, der_entitlements(entitlements))
        specials[5], specials[7] = ent_blob, der_blob
    flags = 0x2 if adhoc else 0
    cd1 = code_directory(image, ident, None if adhoc else team, 1, specials, flags, exec_seg_limit)
    cd2 = code_directory(image, ident, None if adhoc else team, 2, specials, flags, exec_seg_limit)
    if signer and not adhoc:
        root, leaf, lkey = signer
        h1, h2 = hashlib.sha1(cd1).digest(), hashlib.sha256(cd2).digest()
        cdplist = plistlib.dumps({"cdhashes": [h1, h2[:20]]}, fmt=plistlib.FMT_XML)
        cms = blob(0xFADE0B01, cms_detached(cd1, leaf, lkey, root, cdplist, h2))
    else:
        cms = blob(0xFADE0B01, b"")
    items = [(0, cd1), (2, reqs)]
    if ent_blob:
        items += [(5, ent_blob), (7, der_blob)]
    items += [(0x1000, cd2), (0x10000, cms)]
    off = 12 + 8 * len(items)
    index, body = b"", b""
    for typ, b in items:
        index += struct.pack(">II", typ, off + len(body))
        body += b
    total = 12 + len(index) + len(body)
    return struct.pack(">III", 0xFADE0CC0, total, len(items)) + index + body


# ------------------------------------------------------------------ Mach-O builder
CPU = {"arm64": (0x0100000C, 0, 64), "armv7": (12, 9, 32), "x86_64": (0x01000007, 3, 64), "ppc": (18, 0, 32)}
LC_SEGMENT, LC_SEGMENT_64 = 0x1, 0x19


def lc_str_cmd(cmd, s, extra=b"", hdr_extra=0, bits=64):
    """Command with an lc_str at offset 8 + len(extra) fields... (generic: name offset first)."""
    fixed = 12 + len(extra)
    a = 8 if bits == 64 else 4
    body = s.encode() + b"\0"
    body += bytes(al(fixed + len(body), a) - fixed - len(body))
    return lambda e: struct.pack(e + "III", cmd, fixed + len(body), fixed) + extra + body


def build_macho(arch="arm64", filetype=2, ident=BUNDLE, dylib_id=None, info_plist=None, code_resources=None, entitlements=None,
                signer=None, adhoc=False, be=False, encrypted=False, sign=True, extra_dylibs=(), uuid_seed=b"hello"):
    ct, st, bits = CPU[arch]
    e = ">" if be else "<"
    is64 = bits == 64
    modern = is64  # arm64/x86_64: chained fixups + exports trie; 32-bit: dyld info opcodes
    base_vm = 0x100000000 if is64 and filetype == 2 else (0x4000 if not is64 and filetype == 2 else 0)
    ptr = "Q" if is64 else "I"
    segcmd = LC_SEGMENT_64 if is64 else LC_SEGMENT
    seg_hdr = 72 if is64 else 56
    sect_sz = 80 if is64 else 68

    text_code = (b"\x1f\x20\x03\xd5" * 8 + b"\xc0\x03\x5f\xd6") if arch == "arm64" else (b"\x90" * 32 + b"\xc3")
    cstrings = b"Hello, A2T!\0%s %d\0com.example.hello\0"
    if modern:  # DYLD_CHAINED_PTR_64_OFFSET binds: import 0 (next = 2 * 4 bytes), import 1 (end of chain)
        data_bytes = struct.pack(e + "4Q", (1 << 63) | (2 << 51) | 0, (1 << 63) | 1, 0x800, 0)
    else:
        data_bytes = struct.pack(e + ptr * 4, 0, 0, base_vm + 0x800, 0)

    def segment(name, vm, vmsize, fileoff, filesize, maxprot, initprot, sects):
        n = len(sects)
        out = struct.pack(e + "II16s", segcmd, seg_hdr + n * sect_sz, name.encode())
        if is64:
            out += struct.pack(e + "4Q4I", vm, vmsize, fileoff, filesize, maxprot, initprot, n, 0)
        else:
            out += struct.pack(e + "8I", vm, vmsize, fileoff, filesize, maxprot, initprot, n, 0)
        for sn, sg, addr, size, off, align, flags in sects:
            if is64:
                out += struct.pack(e + "16s16s2Q8I", sn.encode(), sg.encode(), addr, size, off, align, 0, 0, flags, 0, 0, 0)
            else:
                out += struct.pack(e + "16s16s9I", sn.encode(), sg.encode(), addr, size, off, align, 0, 0, flags, 0, 0)
        return out

    def build(L):
        """L = layout dict; returns (load command bytes, ncmds)."""
        cmds = []
        if filetype == 2:
            cmds.append(segment("__PAGEZERO", 0, base_vm if base_vm else 0x1000, 0, 0, 0, 0, []))
        cmds.append(segment("__TEXT", base_vm, PAGE, 0, PAGE, 5, 5, [
            ("__text", "__TEXT", base_vm + L["text_off"], len(text_code), L["text_off"], 2, 0x80000400),
            ("__cstring", "__TEXT", base_vm + L["cstr_off"], len(cstrings), L["cstr_off"], 0, 0x2)]))
        cmds.append(segment("__DATA", base_vm + PAGE, PAGE, PAGE, PAGE, 3, 3, [
            ("__data", "__DATA", base_vm + PAGE, len(data_bytes), PAGE, 3, 0),
            ("__bss", "__DATA", base_vm + PAGE + 0x100, 0x40, 0, 3, 0x1)]))
        cmds.append(segment("__LINKEDIT", base_vm + 2 * PAGE, al(L["le_size"], PAGE), 2 * PAGE, L["le_size"], 1, 1, []))
        le = 2 * PAGE
        if modern:
            cmds.append(struct.pack(e + "4I", 0x80000034, 16, le + L["cf_off"], L["cf_size"]))
            cmds.append(struct.pack(e + "4I", 0x80000033, 16, le + L["et_off"], L["et_size"]))
        else:
            cmds.append(struct.pack(e + "12I", 0x80000022, 48, le + L["rb_off"], L["rb_size"], le + L["bd_off"], L["bd_size"], 0, 0,
                                    le + L["lb_off"], L["lb_size"], le + L["et_off"], L["et_size"]))
        cmds.append(struct.pack(e + "6I", 0x2, 24, le + L["sym_off"], L["nsyms"], le + L["str_off"], L["str_size"]))
        cmds.append(struct.pack(e + "20I", 0xB, 80, 0, 1, 1, 2, 3, 2, 0, 0, 0, 0, 0, 0, le + L["ind_off"], 2, 0, 0, 0, 0))
        if filetype == 2:
            cmds.append(lc_str_cmd(0xE, "/usr/lib/dyld", bits=bits)(e))
        if dylib_id:
            cmds.append(lc_str_cmd(0xD, dylib_id, struct.pack(e + "3I", 2, 0x010203, 0x010000), bits=bits)(e))
        u = hashlib.md5(uuid_seed + arch.encode()).digest()
        cmds.append(struct.pack(e + "II", 0x1B, 24) + u)
        if modern:
            cmds.append(struct.pack(e + "6I", 0x32, 32, 2, 0x000F0000, 0x00110000, 1) + struct.pack(e + "II", 3, 0x03BC0000))
        else:
            cmds.append(struct.pack(e + "4I", 0x25, 16, 0x00090000, 0x000A0300))
        cmds.append(struct.pack(e + "IIQ", 0x2A, 16, (12 << 40) | (3 << 30) | (1 << 20)))
        if filetype == 2:
            if modern:
                cmds.append(struct.pack(e + "IIQQ", 0x80000028, 24, L["text_off"], 0))
            else:
                if arch == "ppc":
                    state = [0] * 40; state[0] = base_vm + L["text_off"]
                    cmds.append(struct.pack(e + "4I", 0x5, 16 + 160, 1, 40) + struct.pack(e + "40I", *state))
                else:
                    state = [0] * 17; state[15] = base_vm + L["text_off"]
                    cmds.append(struct.pack(e + "4I", 0x5, 16 + 68, 1, 17) + struct.pack(e + "17I", *state))
        if is64:
            cmds.append(struct.pack(e + "6I", 0x2C, 24, L["text_off"], PAGE - L["text_off"], 1 if encrypted else 0, 0))
        elif arch != "ppc":
            cmds.append(struct.pack(e + "5I", 0x21, 20, L["text_off"], PAGE - L["text_off"], 1 if encrypted else 0))
        libs = [("/usr/lib/libSystem.B.dylib", 0xC), ("/usr/lib/libobjc.A.dylib", 0xC)] + list(extra_dylibs)
        for name, cmd in libs:
            cmds.append(lc_str_cmd(cmd, name, struct.pack(e + "3I", 2, 0x05000000 | 0x0201, 0x010000), bits=bits)(e))
        if filetype == 2 and arch != "ppc":
            cmds.append(lc_str_cmd(0x8000001C, "@executable_path/Frameworks", bits=bits)(e))
        cmds.append(struct.pack(e + "4I", 0x26, 16, le + L["fs_off"], L["fs_size"]))
        cmds.append(struct.pack(e + "4I", 0x29, 16, le + L["dic_off"], L["dic_size"]))
        if sign:
            cmds.append(struct.pack(e + "4I", 0x1D, 16, le + L["sig_off"], L["sig_size"]))
        return b"".join(cmds), len(cmds)

    # ---------------- linkedit contents
    le_parts = []
    L = {}

    def add(name, b, align=8):
        cur = sum(len(x) for x in le_parts)
        if cur % align:
            le_parts.append(bytes(align - cur % align)); cur = al(cur, align)
        L[name + "_off"], L[name + "_size"] = cur, len(b)
        le_parts.append(b)

    imports = ["_printf", "_objc_msgSend"]
    if modern:
        syms_pool = b"\0" + b"".join(s.encode() + b"\0" for s in imports)
        nseg = 4 if filetype == 2 else 3
        data_seg_index = 2 if filetype == 2 else 1
        starts = struct.pack("<I", nseg) + b"".join(struct.pack("<I", (4 + 4 * nseg) if k == data_seg_index else 0) for k in range(nseg))
        seg_starts = struct.pack("<IHHQIHH", 24, PAGE, 6, PAGE, 0, 1, 0)
        starts_blob = pad(starts + seg_starts, 4)
        imports_off = 32 + len(starts_blob)
        imp = struct.pack("<I", 1 | (1 << 9)) + struct.pack("<I", 2 | (1 << 8) | ((1 + len(imports[0]) + 1) << 9))
        cf = struct.pack("<7I", 0, 32, imports_off, imports_off + len(imp), len(imports), 1, 0) + bytes(4) + starts_blob + imp + syms_pool
        add("cf", cf)
    else:
        rebase = bytes([0x11, 0x22]) + uleb(0x8) + bytes([0x51, 0x00])
        bind = bytes([0x11, 0x40]) + b"_printf\0" + bytes([0x51, 0x72]) + uleb(0) + bytes([0x90, 0x00])
        lazy = bytes([0x72]) + uleb(0x4) + bytes([0x12, 0x40]) + b"_objc_msgSend\0" + bytes([0x90, 0x00])
        add("rb", pad(rebase, 4), 4); L["rb_size"] = len(rebase)
        add("bd", pad(bind, 4), 4); L["bd_size"] = len(bind)
        add("lb", pad(lazy, 4), 4); L["lb_size"] = len(lazy)
    # placeholder layout values for the first pass
    lc0, _ = build({**{k: 0 for k in ("text_off", "cstr_off", "le_size", "cf_off", "cf_size", "et_off", "et_size", "rb_off", "rb_size",
                                       "bd_off", "bd_size", "lb_off", "lb_size", "sym_off", "nsyms", "str_off", "str_size", "ind_off",
                                       "fs_off", "fs_size", "dic_off", "dic_size", "sig_off", "sig_size")}})
    hdr_size = 32 if is64 else 28
    L["text_off"] = al(hdr_size + len(lc0), 16)
    L["cstr_off"] = L["text_off"] + len(text_code)
    entry_name = "_main" if filetype == 2 else "_a2t_kit_version"
    # export trie: root -> "_" -> {"_mh_execute_header" | "main"}
    mh = "__mh_execute_header" if filetype == 2 else "__mh_dylib_header"
    nodeB = uleb(len(b"\0" + uleb(0))) + b"\0" + uleb(0) + b"\0"
    nodeC_term = b"\0" + uleb(L["text_off"])
    nodeC = uleb(len(nodeC_term)) + nodeC_term + b"\0"
    root_len = 1 + 1 + 2 + 1  # term 0, 1 child, "_\0", offset
    a_len = len(mh) + len(entry_name) + 4
    offA = root_len
    offB = offA + a_len
    offC = offB + len(nodeB)
    root = b"\0\x01_\0" + bytes([offA])
    nodeA = b"\0\x02" + mh[1:].encode() + b"\0" + bytes([offB]) + entry_name[1:].encode() + b"\0" + bytes([offC])
    assert len(root) == root_len and len(nodeA) == a_len
    trie = root + nodeA + nodeB + nodeC
    add("et", pad(trie, 8)); L["et_size"] = len(trie)
    fs = pad(uleb(L["text_off"]) + uleb(0x10) + uleb(0x10) + b"\0", 8)
    add("fs", fs)
    add("dic", struct.pack(e + "IHH", L["text_off"] + 0x20, 4, 1))
    names = ["_helper", mh, entry_name] + imports
    strtab = b" \0"
    strx = []
    for n in names:
        strx.append(len(strtab)); strtab += n.encode() + b"\0"
    strtab = pad(strtab, 8)
    nl = []
    for k, n in enumerate(names):
        if k == 0:
            ty, sect, desc, val = 0x0E, 1, 0, base_vm + L["text_off"] + 0x10
        elif k in (1, 2):
            ty, sect, desc, val = 0x0F, 1, 0x10 if k == 1 else 0, base_vm + (0 if k == 1 else L["text_off"])
        else:
            ty, sect, desc, val = 0x01, 0, (k - 2) << 8, 0
        nl.append(struct.pack(e + ("IBBhQ" if is64 else "IBBhI"), strx[k], ty, sect, desc, val))
    add("sym", b"".join(nl)); L["nsyms"] = len(names)
    add("ind", struct.pack(e + "II", 3, 4))
    add("str", strtab)
    L["le_size_nosig"] = sum(len(x) for x in le_parts)
    L["sig_off"] = al(L["le_size_nosig"], 16)
    # pass 2 with a provisional signature size

    def image(sig_size):
        L["sig_size"] = sig_size
        L["le_size"] = L["sig_off"] + sig_size if sign else L["le_size_nosig"]
        lc, n = build(L)
        assert len(lc) == len(lc0)
        flags = 0x00200085 if filetype == 2 else 0x00100085
        hdr = struct.pack(e + "7I", 0xFEEDFACF if is64 else 0xFEEDFACE, ct, st, filetype, n, len(lc), flags) + (b"\0" * 4 if is64 else b"")
        f = bytearray(hdr + lc)
        f += bytes(L["text_off"] - len(f)) + text_code + cstrings
        f += bytes(PAGE - len(f)) + data_bytes
        f += bytes(2 * PAGE - len(f)) + b"".join(le_parts)
        f += bytes(2 * PAGE + L["sig_off"] - len(f))
        return bytes(f)

    if not sign:
        return image(0)
    est = superblob(bytes(2 * PAGE + L["sig_off"]), ident, TEAM, info_plist, code_resources, entitlements,
                    signer, adhoc, PAGE)
    size = al(len(est) + 1024, 16)
    img = image(size)
    sb = superblob(img, ident, TEAM, info_plist, code_resources, entitlements, signer, adhoc, PAGE)
    assert len(sb) <= size, (len(sb), size)
    return img + sb + bytes(size - len(sb))


def fat(slices, fat64=False, align_log2=14):
    n = len(slices)
    esz = 32 if fat64 else 20
    hdr = struct.pack(">II", 0xCAFEBABF if fat64 else 0xCAFEBABE, n)
    off = al(8 + n * esz, 1 << align_log2)
    table, body = b"", b""
    cur = off
    for arch, data in slices:
        ct, st, _ = CPU[arch]
        if fat64:
            table += struct.pack(">IIQQII", ct, st, cur, len(data), align_log2, 0)
        else:
            table += struct.pack(">5I", ct, st, cur, len(data), align_log2)
        body += data
        end_last = cur + len(data)
        nxt = al(cur + len(data), 1 << align_log2)
        body += bytes(nxt - cur - len(data))
        cur = nxt
    out = hdr + table
    return out + bytes(off - len(out)) + body[:len(body) - (cur - end_last)]


# ------------------------------------------------------------------ bplist writer (all types)
class Raw:
    def __init__(self, b):
        self.b = b


def all_types_bplist():
    objs = []

    def add(b):
        objs.append(b); return len(objs) - 1

    def cnt(marker, n):
        return bytes([marker | n]) if n < 15 else bytes([marker | 0xF]) + intobj(n)

    def intobj(v):
        for k, w in ((0, 1), (1, 2), (2, 4)):
            if 0 <= v < (1 << (8 * w)):
                return bytes([0x10 | k]) + v.to_bytes(w, "big")
        if -(1 << 63) <= v < (1 << 63):
            return b"\x13" + v.to_bytes(8, "big", signed=True)
        return b"\x14" + v.to_bytes(16, "big", signed=True)

    def string(s):
        try:
            b = s.encode("ascii"); return cnt(0x50, len(s)) + b
        except UnicodeEncodeError:
            b = s.encode("utf-16-be"); return cnt(0x60, len(b) // 2) + b

    def ref(i):
        return struct.pack(">H", i)
    # leaves
    keys, vals = [], []

    def kv(k, vbytes):
        keys.append(add(string(k))); vals.append(add(vbytes))
    kv("null", b"\x00")
    kv("fill", b"\x0f")
    kv("true", b"\x09")
    kv("false", b"\x08")
    kv("int8", intobj(200))
    kv("int16", intobj(40000))
    kv("int32", intobj(3000000000))
    kv("int64_neg", intobj(-42))
    kv("int128", intobj(1 << 100))
    kv("real32", b"\x22" + struct.pack(">f", 1.5))
    kv("real64", b"\x23" + struct.pack(">d", -2.25))
    kv("date", b"\x33" + struct.pack(">d", 813124800.0))  # 2026-10-08T...
    kv("data", cnt(0x40, 20) + bytes(range(20)))
    kv("ascii", string("hello"))
    kv("utf16", string("Привет ✓"))
    kv("uid", b"\x81\x01\x2c")  # UID 300 (2 bytes)
    a = [add(intobj(i)) for i in range(16)]
    kv("array16", cnt(0xA0, 16) + b"".join(ref(i) for i in a))
    s1, s2 = add(string("x")), add(string("y"))
    kv("set", cnt(0xC0, 2) + ref(s1) + ref(s2))
    kv("ordset", cnt(0xB0, 2) + ref(s2) + ref(s1))
    kv("nested", cnt(0xD0, 1) + ref(add(string("k"))) + ref(add(string("v"))))
    top = add(cnt(0xD0, len(keys)) + b"".join(ref(k) for k in keys) + b"".join(ref(v) for v in vals))
    unreachable = add(string("orphan object"))
    body = b"bplist00"
    offsets = []
    for o in objs:
        offsets.append(len(body)); body += o
    ot = len(body)
    osz = 2
    body += b"".join(struct.pack(">H", x) for x in offsets)
    body += bytes(5) + bytes([0, osz, 2]) + struct.pack(">QQQ", len(objs), top, ot)
    return body, unreachable


def png():
    chunk = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b) & 0xFFFFFFFF)  # noqa: E731
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"\0\x33\x66\x99")) + chunk(b"IEND", b"")


def main():
    os.makedirs(OUT, exist_ok=True)
    root, leaf, lkey = make_certs()
    signer = (root, leaf, lkey)
    with open(os.path.join(OUT, "signer_cert.pem"), "wb") as f:
        f.write(leaf.public_bytes(serialization.Encoding.PEM) + root.public_bytes(serialization.Encoding.PEM))
    keypem = lkey.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())

    entitlements = {"application-identifier": f"{TEAM}.{BUNDLE}", "com.apple.developer.team-identifier": TEAM,
                    "get-task-allow": True, "keychain-access-groups": [f"{TEAM}.*"], "aps-environment": "development"}
    info = {"CFBundleIdentifier": BUNDLE, "CFBundleName": "Hello", "CFBundleDisplayName": "Hello A2T", "CFBundleExecutable": "Hello",
            "CFBundleShortVersionString": "1.2.3", "CFBundleVersion": "45", "CFBundlePackageType": "APPL", "MinimumOSVersion": "15.0",
            "UIDeviceFamily": [1, 2], "CFBundleSupportedPlatforms": ["iPhoneOS"], "DTPlatformName": "iphoneos",
            "DTSDKName": "iphoneos17.0", "DTXcode": "1500", "UIRequiredDeviceCapabilities": ["arm64"],
            "CFBundleURLTypes": [{"CFBundleURLName": "com.example.hello.url", "CFBundleURLSchemes": ["hello", "a2t"]}],
            "LSApplicationQueriesSchemes": ["fb", "twitter"],
            "NSCameraUsageDescription": "Scan QR codes", "NSLocationWhenInUseUsageDescription": "Show nearby things",
            "NSPhotoLibraryUsageDescription": "Pick a picture",
            "UISupportedInterfaceOrientations": ["UIInterfaceOrientationPortrait"],
            "NSAppTransportSecurity": {"NSAllowsArbitraryLoads": False},
            "CFBundleIcons": {"CFBundlePrimaryIcon": {"CFBundleIconFiles": ["AppIcon60x60"]}}}
    info_b = plistlib.dumps(info, fmt=plistlib.FMT_BINARY)

    # provisioning profile (XML plist inside CMS, like Apple's)
    prof = {"AppIDName": "Hello A2T", "ApplicationIdentifierPrefix": [TEAM], "CreationDate": datetime.datetime(2026, 11, 25, 12, 0, 0),
            "Platform": ["iOS"], "IsXcodeManaged": False,
            "DeveloperCertificates": [leaf.public_bytes(serialization.Encoding.DER)],
            "DER-Encoded-Profile": b"\x30\x03\x02\x01\x01",
            "Entitlements": entitlements, "ExpirationDate": datetime.datetime(2027, 11, 25, 12, 0, 0), "Name": "A2T Hello Development",
            "ProvisionedDevices": ["00008030-001A2B3C4D5E6F70", "00008101-000A1B2C3D4E5F60", "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"],
            "TeamIdentifier": [TEAM], "TeamName": "A2T Test Team", "TimeToLive": 365, "UUID": "2C5A8E1F-0B7D-4C3A-9E61-A2T000000001",
            "Version": 1}
    prof_xml = plistlib.dumps(prof, fmt=plistlib.FMT_XML)
    mp = (pkcs7.PKCS7SignatureBuilder().set_data(prof_xml).add_signer(leaf, lkey, hashes.SHA256()).add_certificate(root)
          .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.Binary]))
    # BER (indefinite length) variant via openssl -stream
    with tempfile.TemporaryDirectory() as td:
        for n, b in (("c.pem", leaf.public_bytes(serialization.Encoding.PEM)), ("k.pem", keypem), ("p.plist", prof_xml)):
            with open(os.path.join(td, n), "wb") as f:
                f.write(b)
        subprocess.run(["openssl", "cms", "-sign", "-binary", "-nodetach", "-stream", "-in", os.path.join(td, "p.plist"),
                        "-signer", os.path.join(td, "c.pem"), "-inkey", os.path.join(td, "k.pem"), "-outform", "DER",
                        "-out", os.path.join(OUT, "embedded_ber.mobileprovision")], check=True)

    # framework (ad-hoc signed dylib)
    kit_info = plistlib.dumps({"CFBundleIdentifier": "com.example.A2TKit", "CFBundleExecutable": "A2TKit", "CFBundlePackageType": "FMWK",
                               "CFBundleShortVersionString": "0.9", "CFBundleVersion": "9", "MinimumOSVersion": "15.0"}, fmt=plistlib.FMT_XML)
    kit = build_macho("arm64", filetype=6, ident="com.example.A2TKit", dylib_id="@rpath/A2TKit.framework/A2TKit", info_plist=kit_info,
                      adhoc=True, uuid_seed=b"kit")
    widget_info = plistlib.dumps({"CFBundleIdentifier": BUNDLE + ".widget", "CFBundleExecutable": "Widget", "CFBundlePackageType": "XPC!",
                                  "CFBundleShortVersionString": "1.2.3", "CFBundleVersion": "45",
                                  "NSExtension": {"NSExtensionPointIdentifier": "com.apple.widgetkit-extension"}}, fmt=plistlib.FMT_BINARY)
    widget = build_macho("arm64", ident=BUNDLE + ".widget", info_plist=widget_info, signer=signer, uuid_seed=b"widget")
    app = "Payload/Hello.app/"
    files = {app + "Info.plist": info_b, app + "embedded.mobileprovision": mp, app + "AppIcon60x60@2x.png": png(),
             app + "en.lproj/Localizable.strings": '"hello" = "Hello";\n"bye" = "Bye";\n'.encode("utf-16"),
             app + "Frameworks/A2TKit.framework/A2TKit": kit, app + "Frameworks/A2TKit.framework/Info.plist": kit_info,
             app + "PlugIns/Widget.appex/Info.plist": widget_info, app + "PlugIns/Widget.appex/Widget": widget}
    # CodeResources over everything except the main executable and _CodeSignature itself
    f1, f2 = {}, {}
    for n, b in sorted(files.items()):
        rel = n[len(app):]
        if rel == "Info.plist":
            f1[rel] = hashlib.sha1(b).digest()
            continue
        f1[rel] = hashlib.sha1(b).digest()
        f2[rel] = {"hash": hashlib.sha1(b).digest(), "hash2": hashlib.sha256(b).digest()}
    cr = plistlib.dumps({"files": f1, "files2": f2, "rules": {"^.*": True, "^.*\\.lproj/": {"optional": True, "weight": 1000.0}},
                         "rules2": {"^.*": True, "^Info\\.plist$": {"omit": True, "weight": 20.0}}}, fmt=plistlib.FMT_XML)
    files[app + "_CodeSignature/CodeResources"] = cr
    arm64 = build_macho("arm64", info_plist=info_b, code_resources=cr, entitlements=entitlements, signer=signer,
                        extra_dylibs=[("@rpath/A2TKit.framework/A2TKit", 0xC), ("/System/Library/Frameworks/UIKit.framework/UIKit", 0x80000018)])
    armv7 = build_macho("armv7", info_plist=info_b, code_resources=cr, entitlements=entitlements, signer=signer, encrypted=True)
    main_exe = fat([("armv7", armv7), ("arm64", arm64)])
    files[app + "Hello"] = main_exe
    meta = plistlib.dumps({"itemName": "Hello A2T", "softwareVersionBundleId": BUNDLE, "bundleShortVersionString": "1.2.3",
                           "artistName": "A2T Test Team", "genre": "Utilities"}, fmt=plistlib.FMT_XML)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("iTunesMetadata.plist", meta)
        z.writestr("iTunesArtwork", png())
        z.writestr("Payload/", b"")
        z.writestr(app, b"")
        for n in sorted(files):
            z.writestr(n, files[n])
    with open(os.path.join(OUT, "hello.ipa"), "wb") as f:
        f.write(buf.getvalue())
    with open(os.path.join(OUT, "Hello.macho"), "wb") as f:
        f.write(main_exe)
    x86 = build_macho("x86_64", sign=False, uuid_seed=b"fat64")
    a64 = build_macho("arm64", adhoc=True, uuid_seed=b"fat64")
    with open(os.path.join(OUT, "hello_fat64.macho"), "wb") as f:
        f.write(fat([("x86_64", x86), ("arm64", a64)], fat64=True, align_log2=12))
    with open(os.path.join(OUT, "hello_ppc.macho"), "wb") as f:
        f.write(build_macho("ppc", be=True, sign=False, uuid_seed=b"ppc"))
    bp, _ = all_types_bplist()
    with open(os.path.join(OUT, "all_types.bplist"), "wb") as f:
        f.write(bp)
    print("wrote", sorted(os.listdir(OUT)))


if __name__ == "__main__":
    main()
