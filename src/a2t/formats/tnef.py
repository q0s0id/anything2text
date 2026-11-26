"""TNEF — Transport Neutral Encapsulation Format ([MS-OXTNEF]): winmail.dat / application/ms-tnef parts.

Outlook/Exchange wraps a MAPI message (subject, sender, recipients, plain/HTML/compressed-RTF body, attachments
with their MAPI properties, embedded messages) into one binary attachment. Layout: signature 0x223E9F78, legacy key,
then attributes {level (1 message / 2 attachment), id (low word = attribute, high word = attribute type), length,
data, checksum}. attMsgProps / attAttachment / attRecipTable carry MAPI property lists (named properties with
GUID + LID/name, multi-valued, variable-length values padded to 4 bytes).

Decoded: every attribute (offset, level, name, type, length, checksum check, typed value), message envelope
(attFrom triples, subject, dates, class, ids, priority, status), MAPI properties (names shared with the .msg
converter), recipient table, bodies (attBody, PR_BODY, PR_HTML, PR_RTF_COMPRESSED -> LZFu -> RTF converter, RTF
de-encapsulated HTML), attachments (rendering data, titles, transport/long file names, MIME tag, content id,
dates, data -> child report, metafile icon -> child, PT_OBJECT IID_IMessage -> nested TNEF message parsed
recursively, other objects -> child). Unknown attributes and trailing bytes are kept raw.
"""
from __future__ import annotations

import datetime as _dt
import struct

from .. import budget
from ..core import Blob, Report
from ..markdown import esc, table
from ..registry import register

SIGNATURE = 0x223E9F78
MAX_ATTRS = 200_000
MAX_PROPS = 50_000
MAX_DEPTH = 8
IID_IMESSAGE = bytes.fromhex("0703020000000000c000000000000046")

ATTR_NAMES = {0x0000: "attOwner", 0x0001: "attSentFor", 0x0002: "attDelegate", 0x0006: "attDateStart", 0x0007: "attDateEnd",
              0x0008: "attAidOwner", 0x0009: "attRequestRes", 0x8000: "attFrom", 0x8004: "attSubject", 0x8005: "attDateSent",
              0x8006: "attDateRecd", 0x8007: "attMessageStatus", 0x8008: "attMessageClass", 0x8009: "attMessageID",
              0x800A: "attParentID", 0x800B: "attConversationID", 0x800C: "attBody", 0x800D: "attPriority", 0x800F: "attAttachData",
              0x8010: "attAttachTitle", 0x8011: "attAttachMetaFile", 0x8012: "attAttachCreateDate", 0x8013: "attAttachModifyDate",
              0x8020: "attDateModified", 0x9001: "attAttachTransportFilename", 0x9002: "attAttachRendData", 0x9003: "attMsgProps",
              0x9004: "attRecipTable", 0x9005: "attAttachment", 0x9006: "attTnefVersion", 0x9007: "attOemCodepage",
              0x0600: "attOriginalMessageClass"}
ATTR_TYPES = {0: "triples", 1: "string", 2: "text", 3: "date", 4: "short", 5: "long", 6: "byte", 7: "word", 8: "dword", 9: "max"}
STRING_ATTRS = {0x8004, 0x8008, 0x8009, 0x800A, 0x800B, 0x8010, 0x0600}
DATE_ATTRS = {0x0006, 0x0007, 0x8005, 0x8006, 0x8012, 0x8013, 0x8020}
PRIORITY = {1: "high", 2: "normal", 3: "low"}
FIXED = {0x0002: 4, 0x0003: 4, 0x0004: 4, 0x0005: 8, 0x0006: 8, 0x0007: 8, 0x000A: 4, 0x000B: 4, 0x0014: 8, 0x0040: 8, 0x0048: 16, 0x0001: 4}
VARIABLE = {0x000D, 0x001E, 0x001F, 0x0102}


class TnefError(ValueError):
    pass


def tnef_date(b: bytes):
    if len(b) < 12:
        return None
    y, mo, d, h, mi, s = struct.unpack_from("<6H", b)
    try:
        return _dt.datetime(y, mo, d, h, mi, s).isoformat()
    except ValueError:
        return {"raw_hex": b.hex()}


def _pad4(n):
    return (n + 3) & ~3


class Props:
    """MAPI property list decoder (attMsgProps / attAttachment / recipient rows)."""

    def __init__(self, codepage: str):
        self.codepage = codepage

    def parse(self, b: bytes, p: int = 0, count: int | None = None):
        from .mail import PROP_NAMES, PROP_TYPES, PS, MsgReader, _guid
        fixed_decoder = MsgReader._fixed
        if count is None:
            count = struct.unpack_from("<I", b, p)[0]
            p += 4
        out = []
        for i in range(count):
            if i >= MAX_PROPS:
                raise TnefError("property budget")
            if p + 4 > len(b):
                raise TnefError(f"property list truncated after {i} of {count} properties")
            pt, pid = struct.unpack_from("<HH", b, p)
            p += 4
            rec = {"tag": f"{(pid << 16) | pt:08X}"}
            if pid >= 0x8000:
                g = _guid(b[p:p + 16])
                kind = struct.unpack_from("<I", b, p + 16)[0]
                p += 20
                nm = {"guid": PS.get(g.upper().strip("{}"), g)}
                if kind == 0:
                    nm["lid"] = f"0x{struct.unpack_from('<I', b, p)[0]:04X}"
                    p += 4
                else:
                    ln = struct.unpack_from("<I", b, p)[0]
                    nm["name"] = b[p + 4:p + 4 + ln].decode("utf-16-le", "replace").rstrip("\0")
                    p += 4 + _pad4(ln)
                rec["named"] = nm
                rec["name"] = f"{nm['guid']}:{nm.get('name') or nm.get('lid')}"
            else:
                rec["name"] = PROP_NAMES.get(pid, f"0x{pid:04X}")
            base = pt & 0x0FFF
            rec["type"] = PROP_TYPES.get(base, f"0x{base:04X}") + ("[]" if pt & 0x1000 else "")
            mv = bool(pt & 0x1000)
            n = 1
            if mv or base in VARIABLE:
                n = struct.unpack_from("<I", b, p)[0]
                p += 4
                if n > len(b):
                    raise TnefError(f"value count {n} out of range")
            vals = []
            for _ in range(n):
                if base in VARIABLE:
                    ln = struct.unpack_from("<I", b, p)[0]
                    if p + 4 + ln > len(b):
                        raise TnefError("property value truncated")
                    raw = b[p + 4:p + 4 + ln]
                    p += 4 + _pad4(ln)
                    if base == 0x001F:
                        vals.append(raw.decode("utf-16-le", "replace").rstrip("\0"))
                    elif base == 0x001E:
                        vals.append(raw.split(b"\0")[0].decode(self.codepage, "replace"))
                    else:
                        vals.append(raw)
                else:
                    sz = FIXED.get(base)
                    if sz is None:
                        raise TnefError(f"unknown property type 0x{pt:04X}")
                    raw = b[p:p + sz]
                    if len(raw) < sz:
                        raise TnefError("property value truncated")
                    p += sz
                    vals.append(_guid(raw) if base == 0x0048 else fixed_decoder(None, base, raw.ljust(8, b"\0")))
            rec["value"] = vals if mv else (vals[0] if vals else None)
            if mv:
                rec["multi"] = True
            out.append((pid, pt, rec))
        return out, p


class TnefReader:
    def __init__(self, data: bytes, rep: Report, opts, path: str, depth: int = 0, prefix: str = ""):
        self.data, self.rep, self.opts, self.path, self.depth, self.prefix = data, rep, opts, path, depth, prefix
        self.codepage = "cp1252"

    def child(self, data: bytes, name: str):
        from .containers import convert_child
        ch = convert_child(data, f"{self.path}!/{self.prefix}{name}", self.opts)
        self.rep.children.append(ch)
        return len(self.rep.children) - 1, ch.format_id

    def attributes(self):
        b = self.data
        sig, key = struct.unpack_from("<IH", b, 0)
        if sig != SIGNATURE:
            raise TnefError(f"bad TNEF signature 0x{sig:08X}")
        p, n, out = 6, len(b), []
        while p < n:
            if len(out) >= MAX_ATTRS:
                budget.note(self.rep, "TNEF attributes", MAX_ATTRS, kept="raw remainder")
                break
            if p + 9 > n:
                break
            lvl, aid, ln = struct.unpack_from("<BII", b, p)
            if p + 9 + ln + 2 > n:
                self.rep.warn(f"{self.prefix or ''}attribute at {p} declares {ln} bytes, {n - p - 11} left: truncated")
                self.rep.errors.append({"converter": "tnef", "error": "truncated attribute", "offset": p})
                out.append((p, lvl, aid, b[p + 9:], None, False))
                p = n
                break
            d = b[p + 9:p + 9 + ln]
            ck = struct.unpack_from("<H", b, p + 9 + ln)[0]
            out.append((p, lvl, aid, d, ck, (sum(d) & 0xFFFF) == ck))
            p += 11 + ln
        return key, out, p

    def run(self) -> dict:
        key, attrs, end = self.attributes()
        msg_attrs, atts, cur = [], [], None
        listing = []
        recipients, props, bad_ck = [], [], 0
        for off, lvl, aid, d, ck, ok in attrs:
            a_id, a_type = aid & 0xFFFF, aid >> 16
            rec = {"offset": off, "level": {1: "message", 2: "attachment"}.get(lvl, lvl), "id": f"0x{aid:08X}",
                   "name": ATTR_NAMES.get(a_id, f"0x{a_id:04X}"), "type": ATTR_TYPES.get(a_type, a_type), "length": len(d)}
            if ok is False and ck is not None:
                rec["checksum_ok"] = False
                bad_ck += 1
            listing.append(rec)
            if a_id == 0x9002:  # attAttachRendData starts an attachment
                cur = {"index": len(atts), "_attrs": []}
                atts.append(cur)
            if lvl == 2:
                if cur is None:
                    cur = {"index": len(atts), "_attrs": []}
                    atts.append(cur)
                cur["_attrs"].append((a_id, a_type, d, rec))
            else:
                msg_attrs.append((a_id, a_type, d, rec))
        if bad_ck:
            self.rep.warn(f"{self.prefix}{bad_ck} TNEF attribute checksum(s) do not match")
        # codepage first (strings depend on it)
        for a_id, _, d, rec in msg_attrs:
            if a_id == 0x9007 and len(d) >= 4:
                cp = struct.unpack_from("<I", d)[0]
                rec["value"] = cp
                self.codepage = _codec(cp)
        message: dict = {"envelope": {}}
        env = message["envelope"]
        bodies = []
        for a_id, a_type, d, rec in msg_attrs:
            v = self.simple_value(a_id, a_type, d)
            if v is not None and "value" not in rec:
                rec["value"] = v
            if a_id == 0x8000:
                env["from"] = [_trp_addr(v)] if isinstance(v, dict) else []
            elif a_id == 0x8004:
                env["subject"] = v
            elif a_id == 0x8005:
                env["date"] = v
            elif a_id == 0x8006:
                env["date_received"] = v
            elif a_id == 0x8008:
                env["message_class"] = v
            elif a_id == 0x8009:
                env["message_id"] = v
            elif a_id == 0x800A:
                env["parent_id"] = v
            elif a_id == 0x800B:
                env["conversation_id"] = v
            elif a_id == 0x800D:
                env["priority"] = v
            elif a_id == 0x800C:
                txt = d.decode(self.codepage, "replace").rstrip("\0")
                rec["value"] = f"{len(txt)} chars (see bodies)"
                if txt.strip():
                    bodies.append({"path": "attBody", "type": "plain", "text": txt.replace("\r\n", "\n")})
            elif a_id == 0x9006 and len(d) >= 4:
                rec["value"] = f"0x{struct.unpack_from('<I', d)[0]:08X}"
            elif a_id == 0x9003:
                plist = self.props(d, rec)
                props += plist
            elif a_id == 0x9004:
                recipients = self.recipients(d, rec)
            elif "value" not in rec and a_id not in (0x9007,):
                rec["raw"] = Blob(d, None, rec["name"])
        message["properties"] = _unique(props)
        named = {r["name"]: r["value"] for pid, _, r in props if "named" in r}
        if named:
            message["named_properties"] = named
        by = {pid: r for pid, _, r in props}
        self.envelope_from_props(env, by, recipients)
        bodies += self.bodies(by, message, "")
        message["recipients"] = recipients
        message["attachments"] = [self.attachment(a) for a in atts]
        message["bodies"] = [{"path": x["path"], "type": x["type"], "chars": len(x["text"])} for x in bodies]
        message["_bodies"] = bodies
        message["envelope"] = {k: v for k, v in env.items() if v not in (None, "", [])}
        out = {"legacy_key": f"0x{key:04X}", "codepage": self.codepage, "attributes": listing, "message": message}
        if end < len(self.data):
            out["trailing"] = Blob(self.data[end:], end, "bytes after the last attribute")
            self.rep.unparsed.append(out["trailing"])
        return out

    def simple_value(self, a_id, a_type, d):
        if a_id in STRING_ATTRS or a_type in (1, 2) and a_id not in (0x800C,):
            return d.split(b"\0")[0].decode(self.codepage, "replace")
        if a_id in DATE_ATTRS or a_type == 3:
            return tnef_date(d)
        if a_id == 0x8000 and len(d) >= 8:
            return _triple(d, self.codepage)
        if a_id == 0x800D and len(d) >= 2:
            pv = struct.unpack_from("<H", d)[0]
            return PRIORITY.get(pv, pv)
        if a_id == 0x8007 and d:
            return {"flags": f"0x{d[0]:02X}"}
        if a_id == 0x9002 and len(d) >= 14:
            t, pos, w, h, fl = struct.unpack_from("<HIhhI", d)
            return {"type": {1: "file", 2: "ole"}.get(t, t), "position": pos, "width": w, "height": h, "flags": f"0x{fl:08X}"}
        if a_type in (4, 7) and len(d) >= 2 and a_id not in (0x8008,):
            return struct.unpack_from("<H", d)[0]
        if a_type in (5, 8) and len(d) >= 4 and a_id not in (0x9006, 0x9007):
            return struct.unpack_from("<I", d)[0]
        return None

    def props(self, d, rec):
        try:
            plist, _ = Props(self.codepage).parse(d)
        except (TnefError, struct.error) as ex:
            self.rep.warn(f"{self.prefix}{rec['name']} at {rec['offset']}: {ex}")
            rec["error"] = str(ex)
            rec["raw"] = Blob(d, None, rec["name"])
            return []
        rec["properties"] = len(plist)
        rec["value"] = f"{len(plist)} MAPI properties"
        return plist

    def recipients(self, d, rec):
        from .mail import RECIPIENT_TYPE
        out = []
        try:
            rows = struct.unpack_from("<I", d)[0]
            p = 4
            pr = Props(self.codepage)
            for _ in range(min(rows, 100_000)):
                cnt = struct.unpack_from("<I", d, p)[0]
                plist, p = pr.parse(d, p + 4, cnt)
                by = {pid: r["value"] for pid, _, r in plist}
                rt = by.get(0x0C15)
                out.append({"type": RECIPIENT_TYPE.get(rt, rt), "name": by.get(0x3001), "email": by.get(0x39FE) or by.get(0x3003),
                            "addrtype": by.get(0x3002), "properties": _unique(plist)})
        except (TnefError, struct.error) as ex:
            self.rep.warn(f"{self.prefix}attRecipTable: {ex}")
            rec["error"] = str(ex)
            rec["raw"] = Blob(d, None, "attRecipTable")
        rec["value"] = f"{len(out)} recipients"
        return out

    def envelope_from_props(self, env, by, recipients):
        from .mail import fmt_addr

        def v(pid, *types):
            x = (by.get(pid) or {}).get("value")
            return x if isinstance(x, types or (str,)) else None
        if not env.get("subject") and v(0x0037):
            env["subject"] = v(0x0037)
        sname, semail = v(0x0C1A) or v(0x0042), v(0x5D01) or v(0x0C1F) or v(0x0065)
        if (sname or semail) and not env.get("from"):
            env["from"] = [fmt_addr({"name": sname or "", "address": semail or ""})]
        for r in recipients:
            if r["type"] in ("to", "cc", "bcc"):
                env.setdefault(r["type"], []).append(fmt_addr({"name": r["name"] or "", "address": r["email"] or ""}))
        for k, pid in (("to", 0x0E04), ("cc", 0x0E03), ("bcc", 0x0E02)):
            if v(pid) and not env.get(k):
                env[k] = [x.strip() for x in v(pid).split(";") if x.strip()]
        if not env.get("date") and v(0x0039):
            env["date"] = v(0x0039)
        for k, pid in (("message_class", 0x001A), ("internet_message_id", 0x1035), ("conversation_topic", 0x0070)):
            if v(pid) and not env.get(k):
                env[k] = v(pid)

    def bodies(self, by, holder, where):
        from .mail import RtfCompressedError, decompress_rtf
        from ..htmlmd import html_bytes_to_markdown, html_to_markdown
        out = []

        def v(pid):
            return (by.get(pid) or {}).get("value")
        body = v(0x1000)
        if isinstance(body, bytes):
            body = body.decode(self.codepage, "replace")
        if isinstance(body, str) and body.strip():
            out.append({"path": "PR_BODY", "type": "plain", "text": body.replace("\r\n", "\n").rstrip("\0")})
        html = v(0x1013)
        if html:
            cp = v(0x3FDE)
            hb = html if isinstance(html, bytes) else html.encode("utf-8")
            doc = html_bytes_to_markdown(hb, _codec(cp) if isinstance(cp, int) and cp not in (65001, 1200) else ("utf-8" if cp == 65001 else None))
            md = doc.pop("markdown")
            doc.pop("truncated", None)
            holder["html"] = doc
            out.append({"path": "PR_HTML", "type": "html", "text": md, "doc": doc})
            ch = self.child(hb, f"{where}body.html")
            holder["html"]["child"], holder["html"]["detected"] = ch
        rtfc = v(0x1009)
        if isinstance(rtfc, bytes) and rtfc:
            try:
                rtf, info = decompress_rtf(rtfc)
                holder["rtf_compressed"] = info
                if info.get("crc_ok") is False:
                    self.rep.warn(f"{self.prefix}compressed RTF CRC mismatch")
                from .rtf import RtfDoc, doc_markdown
                rd = RtfDoc(rtf.rstrip(b"\0"), self.rep).run()
                if rd.html is not None:
                    hd = html_to_markdown("".join(rd.html))
                    md = hd.pop("markdown")
                    hd.pop("truncated", None)
                    out.append({"path": "PR_RTF_COMPRESSED (HTML)", "type": "html", "text": md, "doc": hd})
                else:
                    out.append({"path": "PR_RTF_COMPRESSED", "type": "rtf", "text": doc_markdown(rd)})
                holder["rtf_compressed"]["child"], holder["rtf_compressed"]["detected"] = self.child(rtf, f"{where}body.rtf")
            except RtfCompressedError as ex:
                holder["rtf_compressed"] = {"error": str(ex)}
                self.rep.warn(f"{self.prefix}{ex}")
        prev = v(0x3FD9)  # PR_PREVIEW: only a body when nothing else carries the text
        if isinstance(prev, str) and prev.strip() and not any(x["text"].strip() for x in out):
            out.append({"path": "PR_PREVIEW", "type": "plain", "text": prev.replace("\r\n", "\n")})
        return out

    def attachment(self, a):
        from .mail import ATTACH_METHOD
        out = {"index": a["index"], "attributes": []}
        data = meta = None
        plist = []
        for a_id, a_type, d, rec in a.pop("_attrs"):
            v = self.simple_value(a_id, a_type, d)
            if v is not None:
                rec["value"] = v
            out["attributes"].append(rec)
            if a_id == 0x8010:
                out["title"] = v
            elif a_id == 0x9001:
                out["transport_filename"] = d.split(b"\0")[0].decode(self.codepage, "replace")
            elif a_id == 0x8012:
                out["created"] = v
            elif a_id == 0x8013:
                out["modified"] = v
            elif a_id == 0x9002:
                out["rendering"] = v
            elif a_id == 0x800F:
                data = d
                rec["value"] = f"{len(d)} bytes (attachment data -> child report)"
            elif a_id == 0x8011:
                meta = d
                rec["value"] = f"{len(d)} bytes (icon metafile -> child report)"
            elif a_id == 0x9005:
                plist = self.props(d, rec)
            elif v is None:
                rec["raw"] = Blob(d, None, rec["name"])
        by = {pid: r for pid, _, r in plist}

        def pv(pid, typ=str):
            x = (by.get(pid) or {}).get("value")
            return x if isinstance(x, typ) else None
        out["properties"] = _unique(plist)
        out["long_filename"] = pv(0x3707) or pv(0x3704)
        out["filename"] = out["long_filename"] or out.get("transport_filename") or out.get("title") or f"attachment{a['index'] + 1}"
        out["mime_type"] = pv(0x370E)
        out["content_id"] = pv(0x3712)
        m = pv(0x3705, int)
        out["method"] = ATTACH_METHOD.get(m, m) if m is not None else None
        obj = pv(0x3701, bytes)
        base = f"attachment{a['index'] + 1}/"
        if data is not None:
            out["bytes"] = len(data)
            out["child"], out["detected"] = self.child(data, base + _safe(out["filename"]))
        elif obj is not None:
            if obj[:16] == IID_IMESSAGE and self.depth < MAX_DEPTH:
                out["bytes"] = len(obj) - 16
                sub = TnefReader(obj[16:], self.rep, self.opts, self.path, self.depth + 1, f"{self.prefix}{base}")
                try:
                    out["embedded_message"] = sub.run()["message"]
                    out["detected"] = "tnef message"
                except (TnefError, struct.error) as ex:
                    self.rep.warn(f"{self.prefix}{base}: embedded message: {ex}")
                    out["child"], out["detected"] = self.child(obj[16:], base + "embedded.tnef")
            else:
                out["bytes"] = len(obj)
                out["object_iid"] = _iid(obj[:16])
                out["child"], out["detected"] = self.child(obj[16:] if obj[:16] != b"\0" * 16 else obj, base + _safe(out["filename"]))
        if meta:
            out["metafile"] = {"bytes": len(meta)}
            out["metafile"]["child"], out["metafile"]["detected"] = self.child(meta, base + "icon.wmf")
        return {k: v for k, v in out.items() if v is not None}


def _unique(plist) -> dict:
    """Property dict keyed by tag; named properties (TNEF often reuses one local id for all of them) and duplicates stay distinct."""
    out = {}
    for _, _, r in plist:
        k = f"{r['tag']} {r['name']}" if "named" in r else r["tag"]
        base, i = k, 2
        while k in out:
            k = f"{base}#{i}"
            i += 1
        out[k] = r
    return out


def _iid(b):
    from .mail import _guid
    return _guid(b)


def _safe(name: str) -> str:
    import re
    return re.sub(r"[\\/\x00-\x1f]", "_", name or "attachment")[:200] or "attachment"


def _codec(cp) -> str:
    import codecs
    name = {65001: "utf-8", 1200: "utf-16-le", 20127: "ascii", 28591: "latin-1"}.get(cp, f"cp{cp}")
    try:
        codecs.lookup(name)
        return name
    except LookupError:
        return "cp1252"


def _triple(d: bytes, cp: str):
    """TRP: trpid, cbgrtrp, cch, cb, then display name (cch bytes) and address (cb bytes, often 'SMTP:x' or 'EX:/o=...')."""
    trpid, cbg, cch, cb = struct.unpack_from("<4H", d)
    name = d[8:8 + cch].split(b"\0")[0].decode(cp, "replace")
    addr = d[8 + cch:8 + cch + cb].split(b"\0")[0].decode(cp, "replace")
    addrtype, _, email = addr.partition(":") if ":" in addr else ("", "", addr)
    return {"trpid": trpid, "name": name, "address": email, "addrtype": addrtype}


def _trp_addr(t):
    from .mail import fmt_addr
    return fmt_addr({"name": t.get("name") or "", "address": t.get("address") or ""})


def _strip(msg):
    msg.pop("_bodies", None)
    for a in msg.get("attachments", []):
        if a.get("embedded_message"):
            _strip(a["embedded_message"])


def tnef_markdown(msg, heading=""):
    from .mail import message_markdown
    flat = [{"filename": a.get("filename"), "size": a.get("bytes", 0), "detected": a.get("detected") or a.get("method") or "?"} for a in msg["attachments"]]
    md = message_markdown({"envelope": msg["envelope"], "body": {}}, [dict(b, message="") for b in msg.get("_bodies", [])], flat, heading)
    cls = msg["envelope"].get("message_class")
    if cls and cls != "IPM.Microsoft Mail.Note" and cls != "IPM.Note":
        md = f"**Class:** {esc(cls)}  \n" + md
    for a in msg["attachments"]:
        if a.get("embedded_message"):
            inner = tnef_markdown(a["embedded_message"])
            md += "\n\n> **Attached message (" + esc(a.get("filename", "")) + ")**\n" + "\n".join("> " + l if l else ">" for l in inner.split("\n"))
    return md


@register
class TnefConverter:
    id = "tnef"
    name = "TNEF / winmail.dat (application/ms-tnef)"
    extensions = (".tnef",)
    description = ("Outlook TNEF (winmail.dat): attributes with checksums, message envelope, MAPI + named properties, recipient table, "
                   "plain/HTML/compressed-RTF bodies (LZFu -> RTF), attachments (data, MIME, names, dates, icons) and embedded messages as children.")

    def sniff(self, head, path):
        return 0.97 if len(head) >= 6 and struct.unpack_from("<I", head)[0] == SIGNATURE else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        r = TnefReader(data, rep, opts, path)
        try:
            d = r.run()
        except (TnefError, struct.error) as ex:
            from ..registry import get
            g = get("generic").convert(data, path, opts)
            g.warn(f"not a decodable TNEF stream: {ex}")
            return g
        msg = d["message"]
        md = tnef_markdown(msg)
        _strip(msg)
        rep.data = d
        env = msg["envelope"]
        rep.summary = {k: v for k, v in {"subject": env.get("subject"), "from": env.get("from"), "to": env.get("to"), "date": env.get("date"),
                                         "message_class": env.get("message_class"), "attributes": len(d["attributes"]),
                                         "properties": len(msg["properties"]), "recipients": len(msg["recipients"]),
                                         "attachments": len(msg["attachments"]), "bodies": [b["path"] for b in msg["bodies"]] or None}.items()
                       if v not in (None, "", [])}
        rep.markdown_sections.append(("Message", md))
        if msg["attachments"]:
            rep.markdown_sections.append(("Attachments", table([{k: a.get(k) for k in ("index", "filename", "mime_type", "bytes", "detected", "child", "modified")}
                                                                for a in msg["attachments"]], opts)))
        if msg["recipients"]:
            rep.markdown_sections.append(("Recipients", table([{k: x.get(k) for k in ("type", "name", "email", "addrtype")} for x in msg["recipients"]], opts)))
        rows = [{"offset": a["offset"], "level": a["level"], "attribute": a["name"], "type": a["type"], "length": a["length"],
                 "value": (str(a["value"])[:200] if "value" in a else "")} for a in d["attributes"]]
        rep.markdown_sections.append(("TNEF attributes", table(rows, opts)))
        prow = [{"tag": k, "name": v["name"], "type": v["type"], "value": (f"{len(v['value'])} bytes" if isinstance(v["value"], bytes) else str(v["value"])[:200])}
                for k, v in msg["properties"].items()]
        if prow:
            rep.markdown_sections.append(("MAPI properties", table(prow, opts)))
        rep._md_skip_full = True
        return rep
