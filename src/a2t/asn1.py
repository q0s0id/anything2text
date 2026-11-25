"""Minimal BER/DER walker (definite and indefinite lengths) + CMS/PKCS#7 SignedData decoding.

Used by the iOS converters (embedded.mobileprovision, Mach-O code-signature CMS blob,
DER entitlements). Certificates are summarised with the X.509 reader from
``a2t.formats.android`` (subject / issuer / serial / validity / sha256).
"""
from __future__ import annotations

import datetime as _dt
import hashlib

from .core import Blob

MAX_NODES = 200000


class Asn1Error(ValueError):
    pass


class TLV:
    __slots__ = ("cls", "constructed", "tag", "off", "hdr", "start", "end", "total_end", "indefinite")

    def __init__(self, cls, constructed, tag, off, hdr, start, end, total_end, indefinite):
        self.cls, self.constructed, self.tag = cls, constructed, tag
        self.off, self.hdr, self.start, self.end, self.total_end, self.indefinite = off, hdr, start, end, total_end, indefinite

    @property
    def ident(self) -> int:
        """Single-byte identifier when tag < 31 (0x30 = SEQUENCE, 0xA0 = [0] constructed, ...)."""
        return (self.cls << 6) | (0x20 if self.constructed else 0) | (self.tag if self.tag < 31 else 31)

    def __repr__(self):
        return f"TLV(0x{self.ident:02x} @{self.off} {self.start}..{self.end})"


def read_tlv(b: bytes, p: int, limit: int | None = None, depth: int = 0) -> TLV:
    limit = len(b) if limit is None else limit
    if p + 2 > limit:
        raise Asn1Error(f"TLV header truncated at {p}")
    first = b[p]
    cls, constructed, tag = first >> 6, bool(first & 0x20), first & 0x1F
    q = p + 1
    if tag == 31:
        tag = 0
        while True:
            if q >= limit:
                raise Asn1Error(f"long tag truncated at {p}")
            x = b[q]; q += 1
            tag = (tag << 7) | (x & 0x7F)
            if not x & 0x80:
                break
    if q >= limit:
        raise Asn1Error(f"length truncated at {p}")
    ln = b[q]; q += 1
    if ln == 0x80:
        if not constructed:
            raise Asn1Error(f"indefinite length on primitive at {p}")
        if depth > 64:
            raise Asn1Error("BER nesting too deep")
        s = q
        while True:
            if q + 2 > limit:
                raise Asn1Error(f"indefinite-length value at {p} has no end-of-contents")
            if b[q] == 0 and b[q + 1] == 0:
                return TLV(cls, constructed, tag, p, s - p, s, q, q + 2, True)
            q = read_tlv(b, q, limit, depth + 1).total_end
    if ln & 0x80:
        n = ln & 0x7F
        if n > 8 or q + n > limit:
            raise Asn1Error(f"bad length-of-length {n} at {p}")
        ln = int.from_bytes(b[q:q + n], "big"); q += n
    if q + ln > limit:
        raise Asn1Error(f"value at {p} ({ln} bytes) overruns its container (ends {limit})")
    return TLV(cls, constructed, tag, p, q - p, q, q + ln, q + ln, False)


def children(b: bytes, t: TLV) -> list:
    out, p = [], t.start
    while p < t.end:
        c = read_tlv(b, p, t.end)
        out.append(c)
        p = c.total_end
    return out


def oid_str(raw: bytes) -> str:
    if not raw:
        return ""
    v, parts = 0, []
    for x in raw:
        v = (v << 7) | (x & 0x7F)
        if not x & 0x80:
            parts.append(v); v = 0
    first = parts[0]
    a = 0 if first < 40 else 1 if first < 80 else 2
    return ".".join(map(str, [a, first - 40 * a] + parts[1:]))


def octets(b: bytes, t: TLV) -> bytes:
    """Content of an OCTET STRING, joining BER constructed chunks."""
    if not t.constructed:
        return b[t.start:t.end]
    return b"".join(octets(b, c) for c in children(b, t))


def parse_time(b: bytes, t: TLV) -> str:
    s = b[t.start:t.end].decode("ascii", "replace")
    try:
        if t.tag == 23:  # UTCTime
            d = _dt.datetime.strptime(s.rstrip("Z"), "%y%m%d%H%M%S")
        else:
            d = _dt.datetime.strptime(s.rstrip("Z")[:14], "%Y%m%d%H%M%S")
        return d.isoformat() + "Z"
    except ValueError:
        return s


OIDS = {
    "1.2.840.113549.1.7.1": "data", "1.2.840.113549.1.7.2": "signedData", "1.2.840.113549.1.9.3": "contentType",
    "1.2.840.113549.1.9.4": "messageDigest", "1.2.840.113549.1.9.5": "signingTime", "1.2.840.113549.1.9.15": "smimeCapabilities",
    "1.2.840.113549.1.9.16.2.47": "signingCertificateV2", "1.2.840.113635.100.9.1": "appleCodeSigningHashAgility (CDHashes plist)",
    "1.2.840.113635.100.9.2": "appleCodeSigningHashAgilityV2 (CDHashes)", "2.16.840.1.101.3.4.2.1": "sha256",
    "2.16.840.1.101.3.4.2.2": "sha384", "2.16.840.1.101.3.4.2.3": "sha512", "1.3.14.3.2.26": "sha1",
    "1.2.840.113549.1.1.1": "rsaEncryption", "1.2.840.113549.1.1.5": "sha1WithRSAEncryption",
    "1.2.840.113549.1.1.11": "sha256WithRSAEncryption", "1.2.840.113549.1.1.12": "sha384WithRSAEncryption",
    "1.2.840.10045.4.3.2": "ecdsa-with-SHA256", "1.2.840.10045.4.3.3": "ecdsa-with-SHA384", "1.2.840.10045.2.1": "ecPublicKey",
}


def oid_name(o: str) -> str:
    return OIDS.get(o, o)


def _alg(b, t) -> str:
    k = children(b, t)
    return oid_name(oid_str(b[k[0].start:k[0].end])) if k and k[0].ident == 0x06 else "?"


def tree(b: bytes, t: TLV | None = None, depth: int = 0, max_depth: int = 12, budget: list | None = None) -> dict:
    """Generic TLV tree (offsets, tag, length) for display."""
    budget = budget if budget is not None else [2000]
    if t is None:
        t = read_tlv(b, 0)
    budget[0] -= 1
    names = {0x02: "INTEGER", 0x03: "BIT STRING", 0x04: "OCTET STRING", 0x05: "NULL", 0x06: "OID", 0x0C: "UTF8String",
             0x13: "PrintableString", 0x16: "IA5String", 0x17: "UTCTime", 0x18: "GeneralizedTime", 0x30: "SEQUENCE", 0x31: "SET",
             0x01: "BOOLEAN", 0x24: "OCTET STRING (constructed)"}
    d = {"offset": t.off, "tag": names.get(t.ident, (["UNIVERSAL", "APPLICATION", "CONTEXT", "PRIVATE"][t.cls] + f" [{t.tag}]") + (" constructed" if t.constructed else "")),
         "length": t.end - t.start}
    if t.indefinite:
        d["indefinite"] = True
    if t.ident == 0x06:
        d["value"] = oid_name(oid_str(b[t.start:t.end]))
    elif t.ident in (0x0C, 0x13, 0x16):
        d["value"] = b[t.start:t.end].decode("utf-8", "replace")
    elif t.ident in (0x17, 0x18):
        d["value"] = parse_time(b, t)
    elif t.ident == 0x02 and t.end - t.start <= 8:
        d["value"] = int.from_bytes(b[t.start:t.end], "big", signed=True)
    if t.constructed and depth < max_depth and budget[0] > 0:
        try:
            d["children"] = [tree(b, c, depth + 1, max_depth, budget) for c in children(b, t)]
        except Asn1Error as e:
            d["error"] = str(e)
    return d


def parse_cms(b: bytes, base: int = 0) -> dict:
    """CMS ContentInfo(SignedData). Returns content type, digest algs, encapsulated content
    (bytes), certificates (summaries + DER), signer infos (sid, algorithms, signed attributes)."""
    from .formats.android import parse_cert

    top = read_tlv(b, 0)
    out: dict = {"length": top.total_end, "ber_indefinite": top.indefinite, "warnings": []}
    if top.total_end < len(b):
        out["trailing_bytes"] = len(b) - top.total_end
    ci = children(b, top)
    if not ci or ci[0].ident != 0x06:
        raise Asn1Error("ContentInfo without contentType OID")
    ct = oid_str(b[ci[0].start:ci[0].end])
    out["content_type"] = oid_name(ct)
    if ct != "1.2.840.113549.1.7.2":
        return out
    if len(ci) < 2 or ci[1].ident != 0xA0:
        raise Asn1Error("signedData without [0] content")
    sdw = children(b, ci[1])
    sd = children(b, sdw[0])
    out["version"] = int.from_bytes(b[sd[0].start:sd[0].end], "big")
    out["digest_algorithms"] = [_alg(b, a) for a in children(b, sd[1])]
    enc = children(b, sd[2])
    out["encap_content_type"] = oid_name(oid_str(b[enc[0].start:enc[0].end]))
    content = None
    if len(enc) > 1 and enc[1].ident == 0xA0:
        inner = children(b, enc[1])
        if inner:
            content = octets(b, inner[0])
            out["encap_content_offset"] = base + inner[0].start
    out["detached"] = content is None
    out["content"] = content
    certs, crls, signers = [], 0, []
    for t in sd[3:]:
        if t.ident == 0xA0:
            for c in children(b, t):
                der = b[c.off:c.total_end]
                info = parse_cert(der)
                info["offset"] = base + c.off
                info["der"] = Blob(der, base + c.off, "certificate (DER)")
                certs.append(info)
        elif t.ident == 0xA1:
            crls = len(children(b, t))
        elif t.ident == 0x31:
            for s in children(b, t):
                signers.append(_signer(b, s, base))
    out["certificates"] = certs
    out["crls"] = crls
    out["signer_infos"] = signers
    return out


def _signer(b, s, base) -> dict:
    k = children(b, s)
    d = {"offset": base + s.off, "version": int.from_bytes(b[k[0].start:k[0].end], "big")}
    sid = k[1]
    if sid.ident == 0x30:
        ias = children(b, sid)
        d["sid_serial"] = b[ias[1].start:ias[1].end].hex() if len(ias) > 1 else None
        d["sid_issuer_sha256"] = hashlib.sha256(b[ias[0].off:ias[0].total_end]).hexdigest()
    else:
        d["sid_subject_key_id"] = b[sid.start:sid.end].hex()
    d["digest_algorithm"] = _alg(b, k[2])
    j = 3
    if j < len(k) and k[j].ident == 0xA0:
        attrs = []
        for a in children(b, k[j]):
            ak = children(b, a)
            o = oid_str(b[ak[0].start:ak[0].end])
            vals = children(b, ak[1]) if len(ak) > 1 else []
            item = {"oid": o, "name": oid_name(o)}
            if vals:
                v = vals[0]
                if o == "1.2.840.113549.1.9.3":
                    item["value"] = oid_name(oid_str(b[v.start:v.end]))
                elif o == "1.2.840.113549.1.9.4":
                    item["value"] = b[v.start:v.end].hex()
                elif o == "1.2.840.113549.1.9.5":
                    item["value"] = parse_time(b, v)
                elif o == "1.2.840.113635.100.9.1":
                    item["value_bytes"] = octets(b, v)
                elif o == "1.2.840.113635.100.9.2":
                    hs = []
                    for vv in vals:
                        try:
                            kk = children(b, vv)
                            hs.append({"algorithm": oid_name(oid_str(b[kk[0].start:kk[0].end])), "hash": b[kk[1].start:kk[1].end].hex()})
                        except (Asn1Error, IndexError):
                            pass
                    item["value"] = hs
                else:
                    item["value_der"] = b[v.off:v.total_end]
            attrs.append(item)
        d["signed_attributes"] = attrs
        j += 1
    if j < len(k):
        d["signature_algorithm"] = _alg(b, k[j]); j += 1
    if j < len(k):
        d["signature_length"] = k[j].end - k[j].start
        d["signature"] = Blob(b[k[j].start:k[j].end], base + k[j].start, "signature value"); j += 1
    if j < len(k) and k[j].ident == 0xA1:
        d["unsigned_attributes"] = len(children(b, k[j]))
    return d


# ------------------------------------------------------------------ Apple DER entitlements
def der_entitlements(b: bytes) -> object:
    """Decode Apple's DER entitlements encoding (APPLICATION 16 { INTEGER version, [16] dict })."""
    t = read_tlv(b, 0)
    if t.cls == 1 and t.tag == 16:
        k = children(b, t)
        if len(k) >= 2:
            return _der_value(b, k[1])
    return _der_value(b, t)


def _der_value(b, t, depth=0):
    if depth > 64:
        raise Asn1Error("DER entitlements nested too deep")
    i = t.ident
    raw = b[t.start:t.end]
    if i == 0x01:
        return raw != b"\0"
    if i == 0x02:
        return int.from_bytes(raw, "big", signed=True)
    if i in (0x0C, 0x13, 0x16):
        return raw.decode("utf-8", "replace")
    if i == 0x04:
        return bytes(raw)
    if i == 0x30:
        return [_der_value(b, c, depth + 1) for c in children(b, t)]
    if t.cls == 2 and t.tag == 16 and t.constructed:  # dictionary: SET/SEQUENCE OF {key, value}
        d = {}
        for c in children(b, t):
            kv = children(b, c)
            if len(kv) == 2:
                d[str(_der_value(b, kv[0], depth + 1))] = _der_value(b, kv[1], depth + 1)
        return d
    if i == 0x31:
        return [_der_value(b, c, depth + 1) for c in children(b, t)]
    return {"$der": raw.hex(), "tag": i}
