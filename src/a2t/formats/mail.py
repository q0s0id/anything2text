"""E-mail (stdlib only): RFC 5322 / MIME messages (.eml, .mht/.mhtml web archives, Apple .emlx), mailboxes
(.mbox/.mbx: mboxo/mboxrd/mboxcl), and Outlook .msg (MAPI properties on the own CFB reader, see the
second half of this module).

* Headers: every header line with byte offset, raw (folded) text, unfolded value and RFC 2047 decoded value;
  address headers parsed into name/address pairs (groups, quoted names, comments); dates parsed (ISO + UTC).
* MIME tree with own parser (offsets of every part, header block, body): multipart boundaries (preamble /
  epilogue kept), RFC 2231 parameters (continuations, charset'lang'), transfer encodings (base64, quoted-
  printable, uuencode, 7bit/8bit/binary), charsets (aliases + fallbacks, replacements counted), format=flowed,
  message/rfc822 nested messages, text/html bodies -> Markdown (:mod:`a2t.htmlmd`), attachments and inline
  resources converted recursively as child reports via the registry.
* Mailboxes: ``From `` separator lines, per-message parse with a message cap (index of the rest + budget note),
  ``>From`` unquoting in text bodies.

Lossless: every leaf body keeps its raw (still encoded) bytes as a blob with offset, headers keep their raw
text, preambles/epilogues are kept, and any byte range not covered is listed in ``unparsed``.
"""
from __future__ import annotations

import binascii
import codecs
import hashlib
import re
import struct
from email.utils import parsedate_to_datetime

from .. import budget
from ..core import Blob, Coverage, Report
from ..htmlmd import html_bytes_to_markdown
from ..markdown import esc, table
from ..registry import register

MAX_PARTS = 10000          # MIME parts parsed per message
MAX_HEADERS = 5000         # header lines per header block
MAX_MBOX_MESSAGES = 5000   # messages parsed in full per mailbox (rest: index only)
MAX_MBOX_INDEX = 500_000   # index entries listed for the rest
MAX_MD_CHARS = 4 << 20
MAX_DEPTH = budget.MAX_TREE_DEPTH // 2

KNOWN_HEADERS = {"from", "to", "cc", "bcc", "subject", "date", "message-id", "mime-version", "received", "return-path",
                 "delivered-to", "reply-to", "sender", "content-type", "content-transfer-encoding", "in-reply-to", "references",
                 "x-mailer", "user-agent", "dkim-signature", "authentication-results", "list-id", "x-original-to",
                 "snapshot-content-location", "content-location", "x-mozilla-status", "thread-topic", "x-ms-exchange-organization-scl",
                 "arc-seal", "x-received", "x-google-smtp-source", "importance", "organization", "newsgroups", "path", "status",
                 "x-gm-thrid", "x-gmail-labels", "x-apple-base-url", "x-uniform-type-identifier"}
ADDRESS_HEADERS = {"from", "to", "cc", "bcc", "reply-to", "sender", "resent-from", "resent-to", "resent-cc", "resent-bcc",
                   "return-path", "delivered-to", "x-original-to", "disposition-notification-to", "errors-to", "mail-followup-to"}
DATE_HEADERS = {"date", "resent-date", "delivery-date", "expires"}
CHARSET_ALIASES = {"gb2312": "gb18030", "gbk": "gb18030", "x-gbk": "gb18030", "ks_c_5601-1987": "cp949", "ks_c_5601": "cp949",
                   "x-sjis": "shift_jis", "iso-8859-8-i": "iso-8859-8", "windows-874": "cp874", "unknown-8bit": "latin-1",
                   "x-unknown": "latin-1", "us-ascii": "ascii", "ansi_x3.4-1968": "ascii", "x-mac-roman": "mac_roman",
                   "macintosh": "mac_roman", "x-user-defined": "latin-1", "default": "latin-1", "unicode-1-1-utf-7": "utf-7",
                   "utf8": "utf-8", "x-cp1251": "cp1251", "cp-850": "cp850", "iso-2022-jp-ms": "iso2022_jp_ext"}
_HDR_LINE = re.compile(rb"^([\x21-\x39\x3b-\x7e]+)[ \t]*:")
_EW = re.compile(r"=\?([^?\s]+)\?([BbQq])\?([^?\s]*)\?=")
_EW_GAP = re.compile(r"(=\?[^?\s]+\?[BbQq]\?[^?\s]*\?=)[ \t\r\n]+(?==\?[^?\s]+\?[BbQq]\?[^?\s]*\?=)")


# ------------------------------------------------------------------ text helpers

def norm_charset(cs: str | None) -> str | None:
    if not cs:
        return None
    cs = cs.strip().strip('"').lower().split("*")[0]
    cs = CHARSET_ALIASES.get(cs, cs)
    try:
        return codecs.lookup(cs).name
    except LookupError:
        return None


def decode_bytes(b: bytes, charset: str | None, default: str = "utf-8") -> tuple[str, str, int]:
    """-> (text, charset used, replacement count). Unknown/missing charsets: utf-8, then cp1252."""
    cs = norm_charset(charset)
    tries = [cs] if cs else []
    tries += [default, "cp1252"]
    for c in tries:
        try:
            return b.decode(c), c, 0
        except (UnicodeDecodeError, LookupError):
            continue
    c = cs or "cp1252"
    t = b.decode(c, "replace")
    return t, c, t.count("\ufffd")


def _q_decode(s: str) -> bytes:
    s = s.replace("_", " ")
    return binascii.a2b_qp(s.encode("latin-1", "replace"))


def decode_words(value: str) -> str:
    """RFC 2047 encoded-words (B/Q, any charset, adjacent words joined, RFC 2231 ``*lang``)."""
    if "=?" not in value:
        return value
    value = _EW_GAP.sub(r"\1", value)
    out, pos = [], 0
    pend_bytes, pend_cs = b"", None
    for m in _EW.finditer(value):
        if m.start() > pos:
            if pend_bytes:
                out.append(decode_bytes(pend_bytes, pend_cs)[0])
                pend_bytes = b""
            out.append(value[pos:m.start()])
        cs, enc, txt = m.group(1), m.group(2).upper(), m.group(3)
        try:
            raw = binascii.a2b_base64(txt + "=" * (-len(txt) % 4)) if enc == "B" else _q_decode(txt)
        except (binascii.Error, ValueError):
            if pend_bytes:
                out.append(decode_bytes(pend_bytes, pend_cs)[0])
                pend_bytes = b""
            out.append(m.group())
            pos = m.end()
            continue
        if pend_bytes and pend_cs == cs:  # multi-byte characters may be split across adjacent words
            pend_bytes += raw
        else:
            if pend_bytes:
                out.append(decode_bytes(pend_bytes, pend_cs)[0])
            pend_bytes, pend_cs = raw, cs
        pos = m.end()
    if pend_bytes:
        out.append(decode_bytes(pend_bytes, pend_cs)[0])
    out.append(value[pos:])
    return "".join(out)


def _hdr_text(b: bytes) -> str:
    try:
        return b.decode("utf-8")  # RFC 6532
    except UnicodeDecodeError:
        return b.decode("latin-1")


def unfold(raw: str) -> str:
    return re.sub(r"\r?\n(?=[ \t])", "", raw).rstrip("\r\n")


def parse_addresses(value: str) -> list[dict]:
    """Address list with groups, quoted strings, comments and angle addresses (decoded display names)."""
    out, cur, group = [], [], None
    i, n = 0, len(value)
    toks: list[tuple[str, str]] = []
    while i < n:
        c = value[i]
        if c == '"':
            j, buf = i + 1, []
            while j < n and value[j] != '"':
                if value[j] == "\\" and j + 1 < n:
                    j += 1
                buf.append(value[j])
                j += 1
            toks.append(("q", "".join(buf)))
            i = j + 1
        elif c == "(":
            depth, j, buf = 1, i + 1, []
            while j < n and depth:
                if value[j] == "\\" and j + 1 < n:
                    buf.append(value[j + 1])
                    j += 2
                    continue
                depth += {"(": 1, ")": -1}.get(value[j], 0)
                if depth:
                    buf.append(value[j])
                j += 1
            toks.append(("c", "".join(buf)))
            i = j
        elif c == "<":
            j = value.find(">", i)
            j = n if j < 0 else j
            toks.append(("a", value[i + 1:j].strip()))
            i = j + 1
        elif c in ",;:":
            toks.append((c, c))
            i += 1
        elif c.isspace():
            toks.append(("s", " "))
            i += 1
        else:
            j = i
            while j < n and value[j] not in '",;:<(' and not value[j].isspace():
                j += 1
            toks.append(("w", value[i:j]))
            i = j

    def flush():
        nonlocal cur
        if not any(t != "s" for t, _ in cur):
            cur = []
            return
        addr = next((v for t, v in cur if t == "a"), None)
        comments = [v for t, v in cur if t == "c"]
        words = []
        for t, v in cur:
            if t in ("w", "q"):
                words.append(v)
            elif t == "s" and words and words[-1] != " ":
                words.append(" ")
        phrase = "".join(words).strip()
        if addr is None:
            addr, phrase = phrase.replace(" ", ""), ""
            if comments:
                phrase = comments[0]
        rec = {"name": decode_words(phrase) if phrase else "", "address": addr}
        if comments and rec["name"] != comments[0]:
            rec["comment"] = decode_words(" ".join(comments))
        if group is not None:
            rec["group"] = group
        out.append(rec)
        cur = []

    for t, v in toks:
        if t == ",":
            flush()
        elif t == ":" and not any(x == "a" for x, _ in cur):
            group = decode_words("".join(v2 for t2, v2 in cur if t2 in ("w", "q", "s")).strip())
            cur = []
        elif t == ";":
            flush()
            group = None
        else:
            cur.append((t, v))
    flush()
    return out


def fmt_addr(a: dict) -> str:
    if a.get("name") and a.get("address"):
        return f"{a['name']} <{a['address']}>"
    return a.get("address") or a.get("name") or ""


def parse_date(value: str) -> dict:
    d = {"text": value}
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        dt = None
    if dt is not None:
        d["iso"] = dt.isoformat()
        if dt.tzinfo is not None:
            import datetime as _dt
            try:
                d["utc"] = dt.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except (OverflowError, ValueError):
                pass
    else:
        d["error"] = "unparseable date"
    return d


def parse_params(value: str) -> tuple[str, dict]:
    """``type/sub; a=b; c*=utf-8''x%20y; d*0=..; d*1=..`` -> (lowercased main value, params) (RFC 2045 + 2231)."""
    parts, cur, q, esc_ = [], [], False, False
    for ch in value:
        if esc_:
            cur.append(ch)
            esc_ = False
        elif ch == "\\" and q:
            esc_ = True
        elif ch == '"':
            q = not q
            cur.append(ch)
        elif ch == ";" and not q:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    main = re.sub(r"\(.*?\)", "", parts[0]).strip().lower()
    raw: dict = {}
    for p in parts[1:]:
        if "=" not in p:
            continue
        k, v = p.split("=", 1)
        k, v = k.strip().lower(), v.strip()
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = v[1:-1]
        raw[k] = v
    params: dict = {}
    conts: dict = {}
    for k, v in raw.items():
        m = re.match(r"^([^*]+)\*(\d+)(\*?)$", k)
        if m:
            conts.setdefault(m.group(1), []).append((int(m.group(2)), v, bool(m.group(3))))
        elif k.endswith("*"):
            params[k[:-1]] = _rfc2231(v, True, None)[0]
        else:
            params[k] = decode_words(v)
    for name, segs in conts.items():
        segs.sort()
        cs = None
        buf = b""
        for i, (_, v, enc) in enumerate(segs):
            if enc:
                b, cs2 = _rfc2231(v, i == 0, cs, raw_bytes=True)
                cs = cs2 or cs
                buf += b
            else:
                buf += v.encode("latin-1", "replace")
        params[name] = decode_bytes(buf, cs)[0]
    return main, params


def _rfc2231(v: str, first: bool, cs, raw_bytes: bool = False):
    if first and v.count("'") >= 2:
        cs, _lang, v = v.split("'", 2)
    import urllib.parse
    b = urllib.parse.unquote_to_bytes(v)
    if raw_bytes:
        return b, cs
    return decode_bytes(b, cs)[0], cs


# ------------------------------------------------------------------ transfer encodings

def decode_transfer(body: bytes, cte: str) -> tuple[bytes, str | None]:
    """-> (decoded bytes, problem or None)."""
    cte = (cte or "7bit").strip().lower()
    if cte == "base64":
        clean = re.sub(rb"[^A-Za-z0-9+/]", b"", body)
        problem = None
        if len(clean) % 4 == 1:
            clean, problem = clean[:-1], "base64 length not a multiple of 4 (1 stray character dropped)"
        try:
            return binascii.a2b_base64(clean + b"=" * (-len(clean) % 4)), problem
        except binascii.Error as e:
            return b"", f"base64: {e}"
    if cte in ("quoted-printable", "qp"):
        try:
            return binascii.a2b_qp(body), None
        except (binascii.Error, ValueError) as e:
            return body, f"quoted-printable: {e}"
    if cte in ("x-uuencode", "uuencode", "x-uue", "uue"):
        return uudecode(body)
    if cte not in ("7bit", "8bit", "binary", ""):
        return body, f"unknown transfer encoding {cte!r} (body kept as is)"
    return body, None


def uudecode(body: bytes) -> tuple[bytes, str | None]:
    out, started, problem = bytearray(), False, None
    for line in body.splitlines():
        if not started:
            if line.startswith(b"begin "):
                started = True
            continue
        if line.strip() in (b"end", b"`"):
            if line.strip() == b"end":
                break
            continue
        if not line:
            continue
        try:
            out += binascii.a2b_uu(line)
        except binascii.Error:
            try:
                n = ((line[0] - 32) & 63) * 4 // 3
                out += binascii.a2b_uu(line[:n + 1])
            except (binascii.Error, IndexError):
                problem = "damaged uuencode line(s) skipped"
    return bytes(out), (problem if started else "no uuencode 'begin' line")


def unflow(text: str, delsp: bool) -> str:
    """RFC 3676 format=flowed -> plain paragraphs (soft breaks removed, space-stuffing undone)."""
    out, para = [], ""
    for line in text.split("\n"):
        line = line.rstrip("\r")
        q = len(line) - len(line.lstrip(">"))
        body = line[q:]
        if body.startswith(" "):
            body = body[1:]
        if body.endswith(" ") and body != "-- ":
            para += (body[:-1] if delsp else body)
            continue
        out.append(">" * q + (" " if q else "") + para + body if q else para + body)
        para = ""
    if para:
        out.append(para)
    return "\n".join(out)


# ------------------------------------------------------------------ header block

def parse_header_block(data: bytes, start: int, end: int) -> tuple[list[dict], int, list[dict]]:
    """-> (headers, body_start, invalid lines). Stops at the first empty line (or ``end``)."""
    headers: list[dict] = []
    bad: list[dict] = []
    pos = start
    cur = None
    while pos < end:
        nl = data.find(b"\n", pos, end)
        line_end = end if nl < 0 else nl + 1
        line = data[pos:line_end]
        stripped = line.rstrip(b"\r\n")
        if not stripped:
            if cur:
                headers.append(cur)
            return headers, line_end, bad
        if line[:1] in (b" ", b"\t") and cur is not None:
            cur["_raw"] += line
        else:
            if cur:
                headers.append(cur)
                cur = None
            m = _HDR_LINE.match(stripped)
            if m and len(headers) < MAX_HEADERS:
                cur = {"name": m.group(1).decode("ascii"), "offset": pos, "_raw": line, "_vstart": m.end()}
            elif m:
                if len(bad) < 100:
                    bad.append({"offset": pos, "line": _hdr_text(stripped)[:200], "kind": "header cap"})
            elif not headers and not bad and stripped.startswith(b"From "):
                bad.append({"offset": pos, "line": _hdr_text(stripped)[:500], "kind": "mbox From_ line"})
            else:
                # a non-header line without the blank separator: the body starts here (tolerant)
                return headers, pos, bad + [{"offset": pos, "kind": "body started without blank line" if headers else "no header block"}]
        pos = line_end
    if cur:
        headers.append(cur)
    return headers, end, bad


def finish_headers(headers: list[dict]) -> list[dict]:
    out = []
    for h in headers:
        raw = h.pop("_raw")
        vstart = h.pop("_vstart")
        rawtxt = _hdr_text(raw)
        val = unfold(_hdr_text(raw[vstart:])).strip()
        rec = {"name": h["name"], "offset": h["offset"], "length": len(raw), "value": val}
        if rawtxt.count("\n") > 1 or raw.decode("latin-1") != rawtxt:
            rec["raw"] = raw.decode("latin-1")
        dec = decode_words(val)
        if dec != val:
            rec["decoded"] = dec
        ln = h["name"].lower()
        if ln in ADDRESS_HEADERS:
            rec["addresses"] = parse_addresses(val)
        elif ln in DATE_HEADERS:
            rec["date"] = parse_date(val)
        out.append(rec)
    return out


def hget(headers: list[dict], name: str, default=None):
    name = name.lower()
    for h in headers:
        if h["name"].lower() == name:
            return h.get("decoded", h["value"])
    return default


def hrec(headers, name):
    name = name.lower()
    return next((h for h in headers if h["name"].lower() == name), None)


# ------------------------------------------------------------------ MIME tree

class Mime:
    """Parses one message (header block + MIME tree) inside ``data[start:end]``; attachments become
    children of ``rep`` (named under ``base``)."""

    def __init__(self, data: bytes, rep: Report, opts, base: str, cov: Coverage | None = None, mbox: bool = False):
        self.data, self.rep, self.opts, self.base, self.cov, self.mbox = data, rep, opts, base, cov, mbox
        self.parts = 0
        self.warnings: list[str] = []
        self.attachments: list[dict] = []
        self.bodies: list[dict] = []  # text/plain + text/html body parts (path, type, text/markdown)
        self.msg_stack: list[str] = []

    def warn(self, msg):
        if len(self.warnings) < 200:
            self.warnings.append(msg)

    def message(self, start: int, end: int, path: str = "", depth: int = 0) -> dict:
        hdrs, body_start, bad = parse_header_block(self.data, start, end)
        headers = finish_headers(hdrs)
        if self.cov is not None:
            self.cov.mark(start, body_start - start, "headers")
        msg = {"offset": start, "length": end - start, "headers": headers}
        if bad:
            msg["header_problems"] = bad
            if any(b["kind"] == "header cap" for b in bad):
                budget.note(self.rep, "header lines per header block", MAX_HEADERS, kept="raw header block")
                msg["headers_raw"] = Blob(self.data[start:body_start], start, "header block (over the header cap)")
        msg["envelope"] = envelope(headers)
        self.msg_stack.append(path)
        try:
            msg["body"] = self.entity(headers, body_start, end, path or "1", depth, top=True)
        finally:
            self.msg_stack.pop()
        return msg

    def entity(self, headers, body_start, end, path, depth, top=False) -> dict:
        ct_raw = hget(headers, "content-type") or ""
        ctype, params = parse_params(ct_raw) if ct_raw else ("text/plain", {})
        if "/" not in ctype:
            if ct_raw:
                self.warn(f"part {path}: invalid content-type {ct_raw[:80]!r}, treated as text/plain")
            ctype = "text/plain"
        disp_raw = hget(headers, "content-disposition")
        disp, dparams = parse_params(disp_raw) if disp_raw else (None, {})
        cte = (hget(headers, "content-transfer-encoding") or "7bit").strip().lower()
        fname = dparams.get("filename") or params.get("name")
        part = {"path": path, "content_type": ctype, "params": params, "transfer_encoding": cte,
                "body_offset": body_start, "body_length": end - body_start}
        if disp:
            part["disposition"] = disp
            if {k: v for k, v in dparams.items() if k != "filename"}:
                part["disposition_params"] = dparams
        if fname:
            part["filename"] = fname
        for k in ("content-id", "content-location", "content-description", "content-language"):
            v = hget(headers, k)
            if v:
                part[k.replace("-", "_")] = v
        if not top:
            part["headers"] = headers
        self.parts += 1
        if self.parts > MAX_PARTS:
            budget.note(self.rep, "MIME parts per message", MAX_PARTS, kept="raw part bytes")
            part["raw"] = Blob(self.data[body_start:end], body_start, f"part {path}", "not parsed (part budget)")
            self._mark(body_start, end, "raw")
            return part
        if ctype.startswith("multipart/") and depth < MAX_DEPTH:
            b = params.get("boundary")
            if b:
                self.multipart(part, b, body_start, end, path, depth)
                return part
            self.warn(f"part {path}: {ctype} without boundary; body kept as one part")
        elif ctype.startswith("multipart/"):
            budget.note(self.rep, "MIME nesting depth", MAX_DEPTH, kept="raw part bytes")
        if ctype in ("message/rfc822", "message/global", "message/news") and cte in ("7bit", "8bit", "binary") and depth < MAX_DEPTH:
            part["message"] = self.message(body_start, end, path + ".1", depth + 1)
            return part
        self.leaf(part, body_start, end, depth)
        return part

    def _mark(self, a, b, label):
        if self.cov is not None:
            self.cov.mark(a, b - a, label)

    def multipart(self, part, boundary, start, end, path, depth):
        pat = re.compile(rb"^--" + re.escape(boundary.encode("latin-1", "replace")) + rb"(--)?[ \t]*(\r?\n|$)", re.M)
        delims = []
        pos = start
        while True:
            # ^ must hold at start: the body starts right after a newline (or at file start)
            m = pat.search(self.data, pos, end)
            if m is None:
                break
            if m.start() != 0 and self.data[m.start() - 1:m.start()] != b"\n":
                pos = m.end()
                continue
            delims.append(m)
            if m.group(1):
                break
            pos = m.end()
        if not delims:
            self.warn(f"part {part['path']}: boundary {boundary!r} never found; body kept raw")
            part["raw"] = Blob(self.data[start:end], start, f"part {part['path']}", "multipart body without delimiters")
            self._mark(start, end, "raw")
            return
        pre_end = _strip_crlf(self.data, start, delims[0].start())
        if pre_end > start:
            part["preamble"] = Blob(self.data[start:pre_end], start, "preamble")
        self._mark(start, delims[0].start(), "preamble")
        parts = []
        for i, m in enumerate(delims):
            if m.group(1):
                break
            nxt = delims[i + 1].start() if i + 1 < len(delims) else end
            cend = _strip_crlf(self.data, m.end(), nxt) if i + 1 < len(delims) else end
            self._mark(m.start(), m.end(), "delimiter")
            if i + 1 < len(delims):
                self._mark(cend, nxt, "delimiter")
            hdrs, bstart, bad = parse_header_block(self.data, m.end(), cend)
            headers = finish_headers(hdrs)
            self._mark(m.end(), bstart, "part headers")
            sub = self.entity(headers, bstart, cend, f"{path}.{len(parts) + 1}", depth + 1)
            if bad:
                sub["header_problems"] = bad
            parts.append(sub)
            if self.parts > MAX_PARTS:
                break
        part["parts"] = parts
        last = delims[-1]
        if last.group(1):
            self._mark(last.start(), last.end(), "close delimiter")
            if last.end() < end and self.data[last.end():end].strip():
                part["epilogue"] = Blob(self.data[last.end():end], last.end(), "epilogue")
            self._mark(last.end(), end, "epilogue")
        else:
            self.warn(f"part {part['path']}: closing boundary --{boundary}-- missing (truncated message?)")

    def leaf(self, part, start, end, depth):
        raw = self.data[start:end]
        self._mark(start, end, "body")
        part["raw"] = Blob(raw, start, f"part {part['path']} body ({part['transfer_encoding']})")
        dec, problem = decode_transfer(raw, part["transfer_encoding"])
        if problem:
            part["decode_problem"] = problem
            self.warn(f"part {part['path']}: {problem}")
        part["decoded_length"] = len(dec)
        part["decoded_sha256"] = hashlib.sha256(dec).hexdigest()
        ctype = part["content_type"]
        is_att = part.get("disposition") == "attachment" or (part.get("filename") and not ctype.startswith("text/plain"))
        if ctype.startswith("text/") and not is_att and ctype in ("text/plain", "text/html", "text/enriched", "text/richtext", "text/x-moz-deleted"):
            cs = part["params"].get("charset")
            if ctype == "text/html":
                doc = html_bytes_to_markdown(dec, cs)
                md = doc.pop("markdown")
                if doc.pop("truncated"):
                    budget.note(self.rep, "markdown characters per HTML body", len(md))
                part["charset_used"] = doc.pop("encoding")
                part["html"] = doc
                part["markdown"] = md
                self.bodies.append({"path": part["path"], "type": "html", "text": md, "doc": doc, "message": self.msg_stack[-1] if self.msg_stack else ""})
                if doc.get("images"):
                    for im in doc["images"]:
                        if (im.get("src") or "").startswith("cid:"):
                            im["cid"] = im["src"][4:]
                return
            text, used, rep_n = decode_bytes(dec, cs)
            part["charset_used"] = used
            if rep_n:
                part["replacement_chars"] = rep_n
            if cs and norm_charset(cs) is None:
                part["charset_note"] = f"unknown charset {cs!r}; decoded as {used}"
                self.warn(f"part {part['path']}: unknown charset {cs!r}, decoded as {used}")
            text = text.replace("\r\n", "\n")
            if part["params"].get("format", "").lower() == "flowed":
                text = unflow(text, part["params"].get("delsp", "").lower() == "yes")
            if self.mbox:
                text = re.sub(r"(?m)^>(>*From )", r"\1", text)
            part["text"] = text
            self.bodies.append({"path": part["path"], "type": "plain", "text": text, "message": self.msg_stack[-1] if self.msg_stack else ""})
            return
        # attachment / inline resource / anything else: child report
        from .containers import convert_child
        name = part.get("filename") or part.get("content_location", "").rsplit("/", 1)[-1] or f"part-{part['path']}{_ext_for(ctype)}"
        name = re.sub(r"[\\/\x00-\x1f]", "_", name)[:200] or "attachment"
        ch = convert_child(dec, f"{self.base}!/{name}", self.opts)
        part["child"] = len(self.rep.children)
        part["detected"] = ch.format_id
        self.rep.children.append(ch)
        tn = {}
        if ch.format_id == "tnef":  # Outlook winmail.dat: surface the encapsulated message + its attachments on the EML
            m = ch.data.get("message", {})
            tn = {"tnef": {"subject": m.get("envelope", {}).get("subject"), "message_class": m.get("envelope", {}).get("message_class"),
                           "bodies": [x["path"] for x in m.get("bodies", [])],
                           "attachments": [{"filename": x.get("filename"), "bytes": x.get("bytes"), "detected": x.get("detected")}
                                           for x in m.get("attachments", [])]}}
            part["tnef"] = tn["tnef"]
        self.attachments.append({"path": part["path"], "filename": part.get("filename") or name, "content_type": ctype,
                                 "size": len(dec), "detected": ch.format_id, "child": part["child"], **tn,
                                 **({"content_id": part["content_id"]} if part.get("content_id") else {}),
                                 **({"inline": True} if part.get("disposition") == "inline" or part.get("content_id") else {})})


def _strip_crlf(data, start, end):
    """The CRLF/LF before a delimiter belongs to the delimiter."""
    if end - 2 >= start and data[end - 2:end] == b"\r\n":
        return end - 2
    if end - 1 >= start and data[end - 1:end] == b"\n":
        return end - 1
    return end


def _ext_for(ctype):
    return {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "application/pdf": ".pdf", "text/html": ".html",
            "text/plain": ".txt", "application/zip": ".zip", "message/rfc822": ".eml", "text/calendar": ".ics",
            "application/ms-tnef": ".dat", "text/css": ".css", "image/svg+xml": ".svg", "application/json": ".json",
            "application/xml": ".xml", "text/xml": ".xml", "text/rtf": ".rtf", "application/rtf": ".rtf"}.get(ctype, ".bin")


def envelope(headers) -> dict:
    env = {}
    for k in ("from", "sender", "reply-to", "to", "cc", "bcc"):
        r = hrec(headers, k)
        if r is not None:
            env[k.replace("-", "_")] = [fmt_addr(a) for a in r.get("addresses", [])]
    for k in ("subject", "message-id", "in-reply-to", "references", "x-mailer", "user-agent", "list-id", "organization",
              "importance", "priority", "x-priority", "thread-topic", "newsgroups", "snapshot-content-location"):
        v = hget(headers, k)
        if v:
            env[k.replace("-", "_")] = v
    d = hrec(headers, "date")
    if d is not None:
        env["date"] = d["date"].get("iso", d["value"])
        if d["date"].get("utc"):
            env["date_utc"] = d["date"]["utc"]
    return env


# ------------------------------------------------------------------ rendering

def mime_tree_lines(part, depth=0, out=None):
    out = [] if out is None else out
    if len(out) > 5000:
        return out
    bits = [f"{part['path']} `{part['content_type']}`"]
    if part.get("filename"):
        bits.append(f"“{esc(part['filename'])}”")
    if part.get("params", {}).get("charset"):
        bits.append(part["params"]["charset"])
    if part.get("transfer_encoding") not in (None, "7bit", "8bit"):
        bits.append(part["transfer_encoding"])
    if "decoded_length" in part:
        bits.append(f"{part['decoded_length']} bytes")
    if part.get("detected"):
        bits.append(f"→ child #{part['child']} ({part['detected']})")
    out.append("  " * depth + "- " + " · ".join(bits))
    for p in part.get("parts", []):
        mime_tree_lines(p, depth + 1, out)
    if part.get("message"):
        out.append("  " * (depth + 1) + "- (embedded message) " + esc(part["message"]["envelope"].get("subject", "")))
        mime_tree_lines(part["message"]["body"], depth + 2, out)
    return out


def pick_body(bodies: list[dict], message: str = "") -> dict | None:
    bodies = [b for b in bodies if b.get("message", "") == message]
    plain = next((b for b in bodies if b["type"] == "plain" and b["text"].strip()), None)
    html = next((b for b in bodies if b["type"] == "html" and b["text"].strip()), None)
    rtf = next((b for b in bodies if b["type"] == "rtf" and b["text"].strip()), None)
    return plain or html or rtf


def message_markdown(msg: dict, bodies: list[dict], attachments: list[dict], heading: str = "") -> str:
    env = msg["envelope"]
    lines = [heading] if heading else []
    for k, label in (("from", "From"), ("sender", "Sender"), ("reply_to", "Reply-To"), ("to", "To"), ("cc", "Cc"), ("bcc", "Bcc")):
        if env.get(k):
            lines.append(f"**{label}:** {esc(', '.join(env[k]))}  ")
    if env.get("date"):
        lines.append(f"**Date:** {esc(env['date'])}  ")
    lines.append(f"**Subject:** {esc(env.get('subject', '(no subject)'))}  ")
    if attachments:
        lines.append("**Attachments:** " + esc(", ".join(f"{a['filename']} ({a['size']} B, {a['detected']})" for a in attachments)) + "  ")
    b = pick_body(bodies)
    lines.append("")
    if b is None:
        lines.append("_(no text body)_")
    else:
        if b["type"] == "plain":
            txt = b["text"].strip("\n")
            fence = "````" if "```" in txt else "```"
            lines.append(f"{fence}text\n{txt}\n{fence}")
        else:
            lines.append(b["text"])
        others = [x for x in bodies if x is not b and x["text"].strip() and x.get("message", "") == ""]
        if others:
            lines.append("")
            lines.append("_Alternative bodies: " + ", ".join(f"{x['path']} ({x['type']}, {len(x['text'])} chars)" for x in others)
                         + " — full text in JSON._")
    for sub in nested_messages(msg["body"]):
        lines.append("")
        lines.append(f"> **Attached message ({sub['path']})**")
        inner = message_markdown(sub["message"], [dict(x, message="") for x in bodies if x.get("message") == sub["path"] + ".1"], [])
        lines.extend("> " + l if l else ">" for l in inner.split("\n"))
    return "\n".join(lines)


def nested_messages(part):
    out, stack = [], [part]
    while stack and len(out) < 100:
        p = stack.pop()
        if p.get("message"):
            out.append(p)
        stack.extend(reversed(p.get("parts", [])))
    return out


# ------------------------------------------------------------------ sniffing

def header_score(head: bytes) -> float:
    if not head or b"\0" in head[:2048]:
        return 0.0
    t = head[:8192]
    lines = t.split(b"\n")
    known = total = 0
    for i, ln in enumerate(lines[:80]):
        s = ln.rstrip(b"\r")
        if not s:
            break
        if s[:1] in (b" ", b"\t"):
            if i == 0:
                return 0.0
            continue
        m = _HDR_LINE.match(s)
        if not m:
            if i == 0 and s.startswith(b"From ") and len(lines) > 1:
                continue
            return 0.0 if total < 2 else (0.5 if known >= 2 else 0.0)
        total += 1
        if m.group(1).lower().decode("ascii", "replace") in KNOWN_HEADERS:
            known += 1
    if known >= 2:
        return 0.7
    if known == 1 and total >= 2:
        return 0.35
    return 0.0


def is_mbox(head: bytes) -> bool:
    if not head.startswith(b"From "):
        return False
    nl = head.find(b"\n")
    if nl < 0:
        return False
    nxt = head[nl + 1:nl + 200]
    return bool(_HDR_LINE.match(nxt)) and header_score(head[nl + 1:]) >= 0.35


# ------------------------------------------------------------------ converters

def _finish_cov(rep, data, cov):
    for a, b in cov.gaps():
        if data[a:b].strip():
            rep.unparsed.append(Blob(data[a:b], a, "not covered by the MIME parse"))
    rep.stats["covered_bytes"] = cov.covered_bytes()


def convert_message(data: bytes, path: str, opts, rep: Report, start: int = 0, end: int | None = None) -> dict:
    end = len(data) if end is None else end
    cov = Coverage(len(data))
    if start:
        cov.mark(0, start, "prefix")
    if end < len(data):
        cov.mark(end, len(data) - end, "suffix")
    mp = Mime(data, rep, opts, path, cov)
    msg = mp.message(start, end)
    for w in mp.warnings:
        rep.warn(w)
    _finish_cov(rep, data, cov)
    env = msg["envelope"]
    rep.data = {"message": msg, "attachments": mp.attachments,
                "bodies": [{"path": b["path"], "type": b["type"], "chars": len(b["text"])} for b in mp.bodies]}
    rep.summary = {k: env[k] for k in ("subject", "from", "to", "cc", "date") if env.get(k)}
    rep.summary.update({"parts": mp.parts, "attachments": len(mp.attachments),
                        "body": pick_body(mp.bodies)["type"] if pick_body(mp.bodies) else None})
    rep.markdown_sections.append(("Message", message_markdown(msg, mp.bodies, mp.attachments)))
    for a in mp.attachments:
        if a.get("tnef") and a.get("child") is not None and a["child"] < len(rep.children):
            inner = dict(rep.children[a["child"]].markdown_sections).get("Message", "")
            rep.markdown_sections.append((f"Outlook TNEF ({a['filename']}, child #{a['child']})", inner))
    rep.markdown_sections.append(("MIME structure", "\n".join(mime_tree_lines(msg["body"]))))
    html = [b for b in mp.bodies if b["type"] == "html"]
    if html and pick_body(mp.bodies) is not html[0] and html[0]["doc"].get("links"):
        rep.markdown_sections.append(("Links in HTML body", table([{"text": l["text"][:100], "href": l["href"][:300]} for l in html[0]["doc"]["links"]], opts)))
    rep.markdown_sections.append(("Headers", table([{"offset": h["offset"], "name": h["name"], "value": h.get("decoded", h["value"])[:600]}
                                                    for h in msg["headers"]], opts)))
    rep._md_skip_full = True
    return msg


@register
class EmlConverter:
    id = "eml"
    name = "E-mail message (RFC 5322 / MIME)"
    extensions = (".eml", ".mht", ".mhtml", ".mim", ".mime", ".emlx", ".nws", ".msg822")
    description = ("E-mail / MHTML: decoded headers (RFC 2047, addresses, dates), full MIME tree with offsets, text and HTML bodies "
                   "(HTML -> Markdown), charsets, attachments converted as children.")

    def sniff(self, head, path):
        low = path.lower()
        if low.endswith(".emlx") and re.match(rb"^\s*\d+\s*\n", head[:32]):
            return 0.9
        if is_mbox(head):
            return 0.0
        return header_score(head)

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        start, end = 0, len(data)
        m = re.match(rb"^\s*(\d+)\s*\n", data[:32]) if path.lower().endswith(".emlx") else None
        if m:  # Apple Mail: byte count line, message, XML plist trailer
            start = m.end()
            end = min(len(data), start + int(m.group(1)))
            rep.source["container"] = "emlx"
        msg = convert_message(data, path, opts, rep, start, end)
        if end < len(data) and data[end:].strip():
            from .containers import convert_child
            ch = convert_child(data[end:], f"{path}!/emlx-plist.plist", opts)
            rep.data["emlx_trailer"] = {"offset": end, "child": len(rep.children), "detected": ch.format_id}
            rep.children.append(ch)
        root = msg["body"]
        ct = root["content_type"]
        if ct == "multipart/related" or path.lower().endswith((".mht", ".mhtml")) or hget(msg["headers"], "snapshot-content-location"):
            html_root = _first(root, "text/html")
            if html_root is not None:
                rep.format_id, rep.format_name = "mht", "MHTML web archive (multipart/related)"
                rep.summary["kind"] = "mhtml"
                doc = html_root.get("html", {})
                if doc.get("title"):
                    rep.summary["title"] = doc["title"]
                rep.summary["resources"] = len(rep.data["attachments"])
        return rep


def _first(part, ctype):
    if part.get("content_type") == ctype and "html" in part:
        return part
    for p in part.get("parts", []):
        r = _first(p, ctype)
        if r is not None:
            return r
    return None


_FROM_SEP = re.compile(rb"(?m)^From [^\r\n]*\r?\n")


def mbox_offsets(data: bytes) -> list[int]:
    offs = []
    for m in _FROM_SEP.finditer(data):
        s = m.start()
        if s and data[s - 1:s] != b"\n":
            continue
        nxt = data[m.end():m.end() + 200]
        if s == 0 or _HDR_LINE.match(nxt):
            offs.append(s)
    return offs


@register
class MboxConverter:
    id = "mbox"
    name = "Mailbox (mbox)"
    extensions = (".mbox", ".mbx", ".mbs", ".mmdf")
    description = "Unix mbox mailboxes: message index (From_ lines, offsets), every message parsed like an .eml (cap with notes), attachments as children."

    def sniff(self, head, path):
        if is_mbox(head):
            return 0.85
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        offs = mbox_offsets(data)
        if not offs or offs[0] != 0:
            offs = [0] + offs
        cov = Coverage(len(data))
        messages, index = [], []
        md_parts, md_size = [], 0
        escaped = 0
        for n, s in enumerate(offs):
            e = offs[n + 1] if n + 1 < len(offs) else len(data)
            nl = data.find(b"\n", s, e)
            from_line = data[s:nl if nl >= 0 else e].rstrip(b"\r").decode("latin-1")
            mstart = nl + 1 if nl >= 0 and from_line.startswith("From ") else s
            mend = e
            # the blank line before the next From_ line belongs to the separator
            if n + 1 < len(offs):
                mend = _strip_crlf(data, mstart, e)
            cov.mark(s, mstart - s, "From_ line")
            cov.mark(mend, e - mend, "separator")
            if n >= MAX_MBOX_MESSAGES:
                if n == MAX_MBOX_MESSAGES:
                    budget.note(rep, "messages parsed per mailbox", MAX_MBOX_MESSAGES, kept="index entry + raw message bytes")
                if len(index) < MAX_MBOX_INDEX:
                    hd = data[mstart:min(mend, mstart + 16384)]
                    hdrs, _, _ = parse_header_block(hd, 0, len(hd))
                    hh = finish_headers(hdrs)
                    index.append({"n": n + 1, "offset": s, "length": e - s, "from_line": from_line,
                                  "subject": hget(hh, "subject"), "from": hget(hh, "from"), "date": hget(hh, "date"),
                                  "raw": Blob(data[mstart:mend], mstart, f"message {n + 1}")})
                    cov.mark(mstart, mend - mstart, "raw message")
                continue
            mp = Mime(data, rep, opts, f"{path}!/msg{n + 1}", cov, mbox=True)
            msg = mp.message(mstart, mend)
            escaped += len(re.findall(rb"(?m)^>+From ", data[mstart:mend]))
            for w in mp.warnings:
                rep.warn(f"message {n + 1}: {w}")
            msg["n"] = n + 1
            msg["from_line"] = from_line
            msg["attachments"] = mp.attachments
            msg["bodies"] = [{"path": b["path"], "type": b["type"], "chars": len(b["text"])} for b in mp.bodies]
            messages.append(msg)
            env = msg["envelope"]
            index.append({"n": n + 1, "offset": s, "length": e - s, "date": env.get("date"), "from": ", ".join(env.get("from", [])),
                          "subject": env.get("subject"), "attachments": len(mp.attachments)})
            if md_size < MAX_MD_CHARS:
                t = message_markdown(msg, mp.bodies, mp.attachments, f"### {n + 1}. {esc(env.get('subject', '(no subject)'))}")
                md_parts.append(t)
                md_size += len(t)
                if md_size >= MAX_MD_CHARS:
                    budget.note(rep, "markdown characters per mailbox", MAX_MD_CHARS, kept="every message in JSON")
        _finish_cov(rep, data, cov)
        rep.data = {"messages": messages, "index": index}
        if escaped:
            rep.data["escaped_from_lines"] = escaped
        rep.summary = {"messages": len(offs) if data.strip() else 0, "parsed": len(messages),
                       "attachments": sum(len(m["attachments"]) for m in messages)}
        dates = sorted(m["envelope"].get("date_utc", "") for m in messages if m["envelope"].get("date_utc"))
        if dates:
            rep.summary["first_date_utc"], rep.summary["last_date_utc"] = dates[0], dates[-1]
        rep.markdown_sections.append(("Messages", table([{k: v for k, v in i.items() if k not in ("raw", "length", "from_line")} for i in index], opts)))
        if md_parts:
            rep.markdown_sections.append(("Message bodies", "\n\n---\n\n".join(md_parts)))
        rep._md_skip_full = True
        return rep


# ================================================================== Outlook .msg ([MS-OXMSG] on [MS-CFB])

LZFU_INIT = (b"{\\rtf1\\ansi\\mac\\deff0\\deftab720{\\fonttbl;}{\\f0\\fnil \\froman \\fswiss \\fmodern \\fscript \\fdecor MS Sans Serif"
             b"SymbolArialTimes New RomanCourier{\\colortbl\\red0\\green0\\blue0\r\n\\par \\pard\\plain\\f0\\fs20\\b\\i\\u\\tab\\tx")
MAX_MSG_DEPTH = 8
MAX_PROPS = 20000

PROP_TYPES = {0x0001: "null", 0x0002: "int16", 0x0003: "int32", 0x0004: "float", 0x0005: "double", 0x0006: "currency",
              0x0007: "apptime", 0x000A: "error", 0x000B: "bool", 0x000D: "object", 0x0014: "int64", 0x001E: "string8",
              0x001F: "unicode", 0x0040: "filetime", 0x0048: "clsid", 0x00FB: "svreid", 0x00FD: "restriction",
              0x00FE: "rule_action", 0x0102: "binary"}
PROP_NAMES = {
    0x0002: "alternate_recipient_allowed", 0x0017: "importance", 0x001A: "message_class", 0x0023: "originator_delivery_report_requested",
    0x0026: "priority", 0x0029: "read_receipt_requested", 0x0036: "sensitivity", 0x0037: "subject", 0x0039: "client_submit_time",
    0x003B: "sent_representing_search_key", 0x003D: "subject_prefix", 0x003F: "received_by_entryid", 0x0040: "received_by_name",
    0x0041: "sent_representing_entryid", 0x0042: "sent_representing_name", 0x0043: "rcvd_representing_entryid",
    0x0044: "rcvd_representing_name", 0x004F: "reply_recipient_entries", 0x0050: "reply_recipient_names", 0x0051: "received_by_search_key",
    0x0052: "rcvd_representing_search_key", 0x0057: "message_to_me", 0x0058: "message_cc_me", 0x0064: "sent_representing_addrtype",
    0x0065: "sent_representing_email_address", 0x0070: "conversation_topic", 0x0071: "conversation_index", 0x0075: "received_by_addrtype",
    0x0076: "received_by_email_address", 0x007D: "transport_message_headers", 0x0C15: "recipient_type", 0x0C17: "reply_requested",
    0x0C19: "sender_entryid", 0x0C1A: "sender_name", 0x0C1D: "sender_search_key", 0x0C1E: "sender_addrtype",
    0x0C1F: "sender_email_address", 0x0E01: "delete_after_submit", 0x0E02: "display_bcc", 0x0E03: "display_cc", 0x0E04: "display_to",
    0x0E06: "message_delivery_time", 0x0E07: "message_flags", 0x0E08: "message_size", 0x0E17: "message_status",
    0x0E1B: "has_attachments", 0x0E1D: "normalized_subject", 0x0E1F: "rtf_in_sync", 0x0E20: "attach_size", 0x0E21: "attach_num",
    0x0E28: "primary_send_account", 0x0E29: "next_send_account", 0x0FF4: "access", 0x0FF7: "access_level", 0x0FF9: "record_key",
    0x0FFE: "object_type", 0x0FFF: "entryid", 0x1000: "body", 0x1009: "rtf_compressed", 0x1013: "html", 0x1035: "internet_message_id",
    0x1039: "internet_references", 0x1042: "in_reply_to_id", 0x1043: "list_help", 0x1044: "list_subscribe", 0x1045: "list_unsubscribe",
    0x1080: "icon_index", 0x1081: "last_verb_executed", 0x1082: "last_verb_execution_time", 0x1090: "flag_status",
    0x10F4: "attr_hidden", 0x10F6: "attr_readonly", 0x3001: "display_name", 0x3002: "addrtype", 0x3003: "email_address",
    0x3007: "creation_time", 0x3008: "last_modification_time", 0x300B: "search_key", 0x3701: "attach_data", 0x3702: "attach_encoding",
    0x3703: "attach_extension", 0x3704: "attach_filename", 0x3705: "attach_method", 0x3707: "attach_long_filename",
    0x3708: "attach_pathname", 0x3709: "attach_rendering", 0x370A: "attach_tag", 0x370B: "rendering_position",
    0x370E: "attach_mime_tag", 0x3712: "attach_content_id", 0x3713: "attach_content_location", 0x3714: "attach_flags",
    0x3716: "attach_content_disposition", 0x3900: "display_type", 0x39FE: "smtp_address", 0x39FF: "display_name_printable",
    0x3A00: "account", 0x3A20: "transmittable_display_name", 0x3FDE: "internet_cpid", 0x3FF1: "message_locale_id",
    0x3FF8: "creator_name", 0x3FFA: "last_modifier_name", 0x3FFD: "message_codepage", 0x4022: "creator_entryid",
    0x5D01: "sender_smtp_address", 0x5D02: "sent_representing_smtp_address", 0x5FF6: "recipient_display_name",
    0x5FF7: "recipient_entryid", 0x5FFD: "recipient_flags", 0x5FDF: "recipient_order", 0x7FFA: "attachment_link_id",
    0x7FFD: "attachment_flags", 0x7FFE: "attachment_hidden", 0x7FFF: "attachment_contact_photo", 0x8000: "named_0x8000"}
PS = {"00020329-0000-0000-C000-000000000046": "PS_PUBLIC_STRINGS", "00062008-0000-0000-C000-000000000046": "PSETID_Common",
      "00062004-0000-0000-C000-000000000046": "PSETID_Address", "00062002-0000-0000-C000-000000000046": "PSETID_Appointment",
      "00062003-0000-0000-C000-000000000046": "PSETID_Task", "0006200A-0000-0000-C000-000000000046": "PSETID_Log",
      "0006200B-0000-0000-C000-000000000046": "PSETID_Note", "00020386-0000-0000-C000-000000000046": "PS_INTERNET_HEADERS",
      "6ED8DA90-450B-101B-98DA-00AA003F1305": "PSETID_Meeting", "00062040-0000-0000-C000-000000000046": "PSETID_Sharing",
      "00020328-0000-0000-C000-000000000046": "PS_MAPI", "41F28F13-83F4-4114-A584-EEDB5A6B0BFF": "PSETID_Messaging",
      "71035549-0739-4DCB-9163-00F0580DBBDF": "PSETID_UnifiedMessaging", "23239608-685D-4732-9C55-4C95CB4E8E33": "PSETID_XmlExtractedEntities"}
RECIPIENT_TYPE = {0: "originator", 1: "to", 2: "cc", 3: "bcc"}
ATTACH_METHOD = {0: "none", 1: "by_value", 2: "by_reference", 3: "by_ref_resolve", 4: "by_ref_only", 5: "embedded_message", 6: "ole", 7: "by_webreference"}


class RtfCompressedError(ValueError):
    pass


def lzfu_crc(data: bytes) -> int:
    import zlib
    return zlib.crc32(data, 0xFFFFFFFF) ^ 0xFFFFFFFF


def decompress_rtf(data: bytes, max_out: int | None = None) -> tuple[bytes, dict]:
    """[MS-OXRTFCP] compressed RTF (LZFu, or MELA = stored). -> (rtf bytes, header info)."""
    if len(data) < 16:
        raise RtfCompressedError("compressed RTF shorter than its 16-byte header")
    comp, raw, magic, crc = struct.unpack_from("<IIII", data, 0)
    info = {"comp_size": comp, "raw_size": raw, "type": {0x75465A4C: "LZFu", 0x414C454D: "MELA"}.get(magic, f"{magic:#010x}"), "crc": f"{crc:08x}"}
    body = data[16:4 + comp] if comp + 4 <= len(data) else data[16:]
    if comp + 4 > len(data):
        info["truncated"] = True
    if magic == 0x414C454D:
        return body[:raw], info
    if magic != 0x75465A4C:
        raise RtfCompressedError(f"unknown compressed RTF type {magic:#010x}")
    info["crc_ok"] = lzfu_crc(body) == crc
    cap = budget.inflate_cap(max_out, floor=raw)
    d = bytearray(4096)
    d[:len(LZFU_INIT)] = LZFU_INIT
    w = len(LZFU_INIT)
    out = bytearray()
    p, n = 0, len(body)
    done = False
    while p < n and not done:
        ctrl = body[p]
        p += 1
        for bit in range(8):
            if p >= n:
                break
            if ctrl & (1 << bit):
                if p + 1 >= n:
                    p = n
                    break
                ref = (body[p] << 8) | body[p + 1]
                p += 2
                off, ln_ = ref >> 4, (ref & 15) + 2
                if off == w:
                    done = True
                    break
                for i in range(ln_):
                    c = d[(off + i) & 0xFFF]
                    out.append(c)
                    d[w] = c
                    w = (w + 1) & 0xFFF
            else:
                c = body[p]
                p += 1
                out.append(c)
                d[w] = c
                w = (w + 1) & 0xFFF
            if len(out) >= cap:
                info["budget_hit"] = True
                done = True
                break
    budget.charge(len(out))
    info["end_marker"] = done and not info.get("budget_hit")
    if len(out) != raw:
        info["size_mismatch"] = len(out)
    return bytes(out[:max(raw, 0)] if raw and len(out) > raw else out), info




def _guid(b: bytes) -> str:
    from ..cfb import clsid_str
    return clsid_str(b) if len(b) == 16 else b.hex()


def _filetime(v: int):
    from ..cfb import filetime
    return filetime(v)


def _typed(by: dict):
    """Property getter that only returns values of the expected Python types (type bits may be corrupted)."""
    def val(pid, *types):
        v = (by.get(pid) or {}).get("value")
        if types and not isinstance(v, types):
            return None
        if types and isinstance(v, bool) and bool not in types:
            return None
        return v
    return val


class MsgReader:
    def __init__(self, data: bytes, rep: Report, opts, path: str):
        from ..cfb import open_cfb
        self.cf = open_cfb(data)
        self.rep, self.opts, self.path = rep, opts, path
        for w in self.cf.warnings:
            rep.warn(w)
        self.by_parent: dict = {}
        for e in self.cf.walk():
            parent = "/".join(e.path[:-1])
            self.by_parent.setdefault(parent, []).append(e)
        self.used_streams: set = set()
        self.children_n = 0
        self.named = self.nameid()

    def streams(self, storage: str) -> dict:
        return {e.name: e for e in self.by_parent.get(storage, [])}

    def read(self, e) -> bytes:
        self.used_streams.add("/".join(e.path))
        return self.cf.read(e)

    # ---------------------------------------------------------------- named properties
    def nameid(self) -> dict:
        st = self.streams("__nameid_version1.0")
        if not st:
            return {}
        g = self.read(st["__substg1.0_00020102"]) if "__substg1.0_00020102" in st else b""
        ent = self.read(st["__substg1.0_00030102"]) if "__substg1.0_00030102" in st else b""
        strs = self.read(st["__substg1.0_00040102"]) if "__substg1.0_00040102" in st else b""
        for e in self.by_parent.get("__nameid_version1.0", []):
            self.used_streams.add("/".join(e.path))
        out = {}
        for i in range(0, len(ent) - 7, 8):
            nid, meta = struct.unpack_from("<II", ent, i)
            kind = meta & 1
            gi = (meta >> 1) & 0x7FFF
            idx = meta >> 16
            guid = {1: "PS_MAPI", 2: "PS_PUBLIC_STRINGS"}.get(gi)
            if guid is None and gi >= 3:
                gb = g[(gi - 3) * 16:(gi - 2) * 16]
                gs = _guid(gb)
                guid = PS.get(gs, gs)
            rec = {"guid": guid}
            if kind == 0:
                rec["lid"] = f"0x{nid:04X}"
            else:
                if nid + 4 <= len(strs):
                    ln_ = struct.unpack_from("<I", strs, nid)[0]
                    rec["name"] = strs[nid + 4:nid + 4 + ln_].decode("utf-16-le", "replace")
            out[0x8000 + idx] = rec
        return out

    # ---------------------------------------------------------------- properties
    def props(self, storage: str, header: int) -> dict:
        st = self.streams(storage)
        pe = st.get("__properties_version1.0")
        out: dict = {}
        cp = None
        raw = self.read(pe) if pe is not None else b""
        fixed = {}
        hdr = {}
        if raw:
            if header == 32 and len(raw) >= 32:
                hdr = dict(zip(("next_recipient_id", "next_attachment_id", "recipient_count", "attachment_count"), struct.unpack_from("<IIII", raw, 8)))
            elif header == 24 and len(raw) >= 24:
                hdr = dict(zip(("next_recipient_id", "next_attachment_id", "recipient_count", "attachment_count"), struct.unpack_from("<IIII", raw, 8)))
            for i in range(header, len(raw) - 15, 16):
                if len(fixed) >= MAX_PROPS:
                    budget.note(self.rep, "MAPI properties per object", MAX_PROPS)
                    break
                tag, flags = struct.unpack_from("<II", raw, i)
                fixed[tag] = (flags, raw[i + 8:i + 16])
        for tag, (flags, v) in fixed.items():
            pid, pt = tag >> 16, tag & 0xFFFF
            if pt in (0x001E, 0x001F, 0x0102, 0x000D, 0x0048) or pt & 0x1000:
                continue  # value lives in a stream
            out[tag] = {"value": self._fixed(pt, v), "flags": flags}
        if 0x3FFD0003 in out:
            cp = out[0x3FFD0003]["value"]
        elif 0x3FDE0003 in out:
            cp = out[0x3FDE0003]["value"]
        enc = norm_charset(f"cp{cp}" if cp and cp not in (65001, 1200) else ("utf-8" if cp == 65001 else None)) or "cp1252"
        self.codepage = enc
        for name, e in st.items():
            m = re.match(r"^__substg1\.0_([0-9A-Fa-f]{4})([0-9A-Fa-f]{4})(?:-([0-9A-Fa-f]{8}))?$", name)
            if not m:
                continue
            pid, pt = int(m.group(1), 16), int(m.group(2), 16)
            tag = (pid << 16) | pt
            if e.type != 2:  # storage: embedded object (0x000D)
                out.setdefault(tag, {"value": {"storage": "/".join(e.path)}, "flags": fixed.get(tag, (0, b""))[0]})
                continue
            b = self.read(e)
            if m.group(3):
                lst = out.setdefault(tag, {"value": [], "flags": fixed.get(tag, (0, b""))[0], "multi": True})
                if isinstance(lst["value"], list):
                    lst["value"].append(self._var(pt & 0x0FFF, b, enc))
                continue
            if pt & 0x1000:
                if pt in (0x101E, 0x101F, 0x1102, 0x1048):
                    # the length stream of a multi-valued variable property: values are the -NNNNNNNN streams
                    out.setdefault(tag, {"value": [], "flags": fixed.get(tag, (0, b""))[0], "multi": True})
                else:
                    sz = {0x1002: 2, 0x1003: 4, 0x1004: 4, 0x1005: 8, 0x1006: 8, 0x1007: 8, 0x1014: 8, 0x1040: 8, 0x1048: 16}.get(pt, 0)
                    vals = [self._fixed(pt & 0x0FFF, b[i:i + sz].ljust(8, b"\0")) if sz <= 8 else _guid(b[i:i + 16])
                            for i in range(0, len(b) - sz + 1, sz)] if sz else []
                    out[tag] = {"value": vals, "flags": fixed.get(tag, (0, b""))[0], "multi": True}
                continue
            out[tag] = {"value": self._var(pt, b, enc), "flags": fixed.get(tag, (0, b""))[0]}
        named = {}
        res = {}
        for tag, rec in out.items():
            pid, pt = tag >> 16, tag & 0xFFFF
            key = PROP_NAMES.get(pid)
            if pid >= 0x8000:
                nm = self.named.get(pid)
                if nm:
                    rec["named"] = nm
                    named[f"{nm['guid']}:{nm.get('name') or nm.get('lid')}"] = rec["value"]
                key = f"{nm['guid']}:{nm.get('name') or nm.get('lid')}" if nm else f"named_{pid:04X}"
            res[f"{tag:08X}"] = {"name": key or f"0x{pid:04X}", "type": PROP_TYPES.get(pt & 0x0FFF, f"0x{pt:04X}") + ("[]" if pt & 0x1000 else ""), **rec}
        return {"header": hdr, "properties": res, "named": named, "_by_id": {int(k, 16) >> 16: v for k, v in res.items()}}

    def _fixed(self, pt, v: bytes):
        try:
            if pt == 0x0002:
                return struct.unpack_from("<h", v)[0]
            if pt == 0x0003:
                return struct.unpack_from("<i", v)[0]
            if pt == 0x0004:
                return struct.unpack_from("<f", v)[0]
            if pt == 0x0005:
                return struct.unpack_from("<d", v)[0]
            if pt == 0x0006:
                return struct.unpack_from("<q", v)[0] / 10000
            if pt == 0x0007:
                import datetime as _dt
                d = struct.unpack_from("<d", v)[0]
                try:
                    return (_dt.datetime(1899, 12, 30) + _dt.timedelta(days=d)).isoformat()
                except (OverflowError, ValueError):
                    return d
            if pt == 0x000A:
                return f"0x{struct.unpack_from('<I', v)[0]:08X}"
            if pt == 0x000B:
                return bool(struct.unpack_from("<H", v)[0])
            if pt == 0x0014:
                return struct.unpack_from("<q", v)[0]
            if pt == 0x0040:
                return _filetime(struct.unpack_from("<Q", v)[0])
            if pt == 0x0001:
                return None
        except struct.error:
            pass
        return {"raw_hex": v.hex()}

    def _var(self, pt, b: bytes, enc: str):
        if pt == 0x001F:
            return b.decode("utf-16-le", "replace").rstrip("\0")
        if pt == 0x001E:
            return b.split(b"\0")[0].decode(enc, "replace")
        if pt == 0x0048:
            return _guid(b[:16])
        return b  # binary -> Blob via jsonable

    # ---------------------------------------------------------------- objects
    def message(self, storage: str, depth: int = 0) -> dict:
        p = self.props(storage, 32 if depth == 0 else 24)
        by = p.pop("_by_id")
        val = _typed(by)
        msg = {"storage": storage or "/", "properties": p["properties"], "property_header": p["header"]}
        if p["named"]:
            msg["named_properties"] = p["named"]
        recips, atts = [], []
        for e in sorted(self.by_parent.get(storage, []), key=lambda x: x.name):
            sub = "/".join(e.path)
            if e.type == 1 and e.name.startswith("__recip_version1.0_"):
                rp = self.props(sub, 8)
                rb = rp.pop("_by_id")
                rv = _typed(rb)
                rt = rv(0x0C15, int)
                recips.append({"storage": sub, "type": RECIPIENT_TYPE.get(rt, rt), "name": rv(0x3001, str) or rv(0x5FF6, str),
                               "email": rv(0x39FE, str) or rv(0x3003, str), "addrtype": rv(0x3002, str), "properties": rp["properties"]})
            elif e.type == 1 and e.name.startswith("__attach_version1.0_"):
                atts.append(self.attachment(sub, depth))
        msg["recipients"] = recips
        msg["attachments"] = atts
        env = {"message_class": val(0x001A, str), "subject": val(0x0037, str), "from": [], "to": [], "cc": [], "bcc": []}
        sname, semail = val(0x0C1A, str) or val(0x0042, str), val(0x5D01, str) or val(0x0C1F, str) or val(0x0065, str)
        if sname or semail:
            env["from"] = [fmt_addr({"name": sname or "", "address": semail if isinstance(semail, str) else ""})]
        for r in recips:
            if r["type"] in ("to", "cc", "bcc"):
                env[r["type"]].append(fmt_addr({"name": r["name"] or "", "address": r["email"] or ""}))
        for k, pid in (("display_to", 0x0E04), ("display_cc", 0x0E03), ("display_bcc", 0x0E02)):
            if val(pid, str) and not env[k.split("_")[1]]:
                env[k.split("_")[1]] = [x.strip() for x in val(pid, str).split(";") if x.strip()]
        d = val(0x0039, str) or val(0x0E06, str) or val(0x3007, str)
        if d:
            env["date"] = d
            env["date_utc"] = d
        for k, pid in (("message_id", 0x1035), ("in_reply_to", 0x1042), ("references", 0x1039), ("conversation_topic", 0x0070),
                       ("importance", 0x0017), ("sensitivity", 0x0036)):
            if val(pid, str, int) not in (None, ""):
                env[k] = val(pid, str, int)
        kw = p["named"].get("PS_PUBLIC_STRINGS:Keywords")
        if kw:
            env["categories"] = [str(x) for x in kw] if isinstance(kw, list) else [str(kw)]
        msg["envelope"] = {k: v for k, v in env.items() if v not in (None, [], "")}
        hdrs = val(0x007D, str)
        if isinstance(hdrs, str) and hdrs.strip():
            hb = hdrs.encode("utf-8")
            h, _, _ = parse_header_block(hb, 0, len(hb))
            msg["transport_headers"] = finish_headers(h)
        # bodies
        bodies = []
        body = val(0x1000, str, bytes)
        if isinstance(body, bytes):
            body = body.decode(self.codepage, "replace")
        if isinstance(body, str) and body.strip():
            bodies.append({"path": "PR_BODY", "type": "plain", "text": body.replace("\r\n", "\n").rstrip("\0"), "message": storage})
        html = val(0x1013, str, bytes)
        if html:
            cp = val(0x3FDE, int)
            hb = html if isinstance(html, bytes) else html.encode("utf-8")
            doc = html_bytes_to_markdown(hb, f"cp{cp}" if isinstance(cp, int) and cp not in (65001, 1200) else ("utf-8" if cp == 65001 else None))
            md = doc.pop("markdown")
            doc.pop("truncated", None)
            msg["html"] = doc
            bodies.append({"path": "PR_HTML", "type": "html", "text": md, "doc": doc, "message": storage})
        rtfc = val(0x1009, bytes)
        if isinstance(rtfc, bytes) and rtfc:
            try:
                rtf, info = decompress_rtf(rtfc)
                msg["rtf_compressed"] = info
                if info.get("crc_ok") is False:
                    self.rep.warn(f"{storage or '/'}: compressed RTF CRC mismatch")
                from .rtf import RtfDoc, doc_markdown
                rd = RtfDoc(rtf, self.rep).run()
                if rd.html is not None:
                    from ..htmlmd import html_to_markdown
                    hd = html_to_markdown("".join(rd.html))
                    md = hd.pop("markdown")
                    hd.pop("truncated", None)
                    bodies.append({"path": "PR_RTF_COMPRESSED (HTML)", "type": "html", "text": md, "doc": hd, "message": storage})
                else:
                    bodies.append({"path": "PR_RTF_COMPRESSED", "type": "rtf", "text": doc_markdown(rd), "message": storage})
                ch = self.child(rtf, f"{(storage + '/') if storage else ''}body.rtf")
                if ch:
                    msg["rtf_compressed"]["child"], msg["rtf_compressed"]["detected"] = ch
            except RtfCompressedError as ex:
                msg["rtf_compressed"] = {"error": str(ex)}
                self.rep.warn(f"{storage or '/'}: {ex}")
        msg["bodies"] = [{"path": b["path"], "type": b["type"], "chars": len(b["text"])} for b in bodies]
        msg["_bodies"] = bodies
        return msg

    def child(self, data: bytes, name: str):
        from .containers import convert_child
        ch = convert_child(data, f"{self.path}!/{name}", self.opts)
        self.rep.children.append(ch)
        return len(self.rep.children) - 1, ch.format_id

    def attachment(self, storage: str, depth: int) -> dict:
        p = self.props(storage, 8)
        by = p.pop("_by_id")
        val = _typed(by)
        method = val(0x3705, int)
        name = val(0x3707, str) or val(0x3704, str) or val(0x3001, str) or storage.rsplit("_", 1)[-1]
        a = {"storage": storage, "filename": name, "method": ATTACH_METHOD.get(method, method), "mime_type": val(0x370E, str),
             "content_id": val(0x3712, str), "hidden": val(0x7FFE, bool), "size": val(0x0E20, int), "properties": p["properties"]}
        data = val(0x3701, bytes, dict)
        if isinstance(data, bytes):
            safe = re.sub(r"[\\/\x00-\x1f]", "_", str(name))[:200] or "attachment"
            r = self.child(data, f"{storage}/{safe}")
            a["child"], a["detected"] = r
            a["bytes"] = len(data)
        elif isinstance(data, dict) and data.get("storage"):
            sub = data["storage"]
            if method == 5 or self.streams(sub).get("__properties_version1.0") is not None:
                if depth + 1 >= MAX_MSG_DEPTH:
                    budget.note(self.rep, "embedded message depth", MAX_MSG_DEPTH, kept="streams listing")
                else:
                    a["embedded_message"] = self.message(sub, depth + 1)
                    a["detected"] = "message"
            else:  # OLE storage: convert its streams (Ole10Native package payload unwrapped)
                a["ole_streams"] = []
                for e in self.cf.walk():
                    if e.type == 2 and "/".join(e.path).startswith(sub + "/"):
                        b = self.read(e)
                        rec = {"path": "/".join(e.path), "size": len(b)}
                        if e.name == "\x01Ole10Native" and len(b) > 4:
                            from .rtf import ole1_package
                            pk = ole1_package(b[4:])
                            payload = pk.pop("_data", None)
                            rec["package"] = pk
                            if payload:
                                rec["child"], rec["detected"] = self.child(payload, f"{storage}/{pk.get('label') or 'package.bin'}")
                        else:
                            rec["child"], rec["detected"] = self.child(b, f"{storage}/{e.name.strip(chr(1))}")
                        a["ole_streams"].append(rec)
                        if "child" in rec and ("package" in rec or "child" not in a):
                            a["child"], a["detected"] = rec["child"], rec["detected"]
        return {k: v for k, v in a.items() if v is not None}


def looks_like_msg_cfb(head: bytes) -> bool:
    return head[:8] == bytes.fromhex("d0cf11e0a1b11ae1") and "__substg1.0_".encode("utf-16-le") in head


def _msg_flat_attachments(msg, out=None, prefix=""):
    out = [] if out is None else out
    for a in msg.get("attachments", []):
        out.append({"filename": a.get("filename"), "size": a.get("bytes") or a.get("size") or 0, "detected": a.get("detected") or
                    ("embedded message" if a.get("embedded_message") else a.get("method")), **({"child": a["child"]} if "child" in a else {})})
    return out


def msg_markdown(msg: dict, heading: str = "") -> str:
    bodies = msg.get("_bodies", [])
    md = message_markdown({"envelope": msg["envelope"], "body": {}}, [dict(b, message="") for b in bodies], _msg_flat_attachments(msg), heading)
    if msg["envelope"].get("message_class") and msg["envelope"]["message_class"] != "IPM.Note":
        md = f"**Class:** {esc(msg['envelope']['message_class'])}  \n" + md
    for a in msg.get("attachments", []):
        if a.get("embedded_message"):
            inner = msg_markdown(a["embedded_message"])
            md += "\n\n> **Attached message (" + esc(a.get("filename", "")) + ")**\n" + "\n".join("> " + l if l else ">" for l in inner.split("\n"))
    return md


def _strip_private(msg):
    msg.pop("_bodies", None)
    for a in msg.get("attachments", []):
        if a.get("embedded_message"):
            _strip_private(a["embedded_message"])


@register
class MsgConverter:
    id = "msg"
    name = "Outlook message (.msg)"
    extensions = (".msg", ".oft")
    description = ("Outlook .msg/.oft (MAPI properties on the own CFB reader): subject/sender/recipients/dates, plain/HTML/compressed-RTF "
                   "bodies (LZFu + HTML de-encapsulation), named properties, transport headers, attachments + embedded messages as children.")

    def sniff(self, head, path):
        if looks_like_msg_cfb(head):
            return 0.9
        if head[:8] == bytes.fromhex("d0cf11e0a1b11ae1") and path.lower().endswith(self.extensions):
            return 0.65  # beats the generic CFB view (0.6 + hint); convert() falls back to it if this is not a message
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        from ..cfb import CFBError
        try:
            r = MsgReader(data, rep, opts, path)
        except CFBError as ex:  # header/directory unusable: keep every byte via the generic view (strings incl. UTF-16)
            from ..registry import get
            grep_ = get("generic").convert(data, path, opts)
            grep_.warn(f"damaged compound file, message structure unavailable: {ex}")
            return grep_
        names = {e.name for e in r.by_parent.get("", [])}
        if "__properties_version1.0" not in names and not any(n.startswith("__substg1.0_") for n in names):
            from ..registry import get
            crep = get("cfb").convert(data, path, opts)  # no MAPI streams at the root: the CFB view never dispatches back
            crep.warn("not an Outlook message (no MAPI property streams); shown as a generic compound file")
            return crep
        msg = r.message("")
        env = msg["envelope"]
        md = msg_markdown(msg)
        _strip_private(msg)
        streams = []
        for e in r.cf.walk():
            if e.type == 2:
                p = "/".join(e.path)
                rec = {"path": p, "size": e.size, "decoded": p in r.used_streams}
                if p not in r.used_streams:
                    rec["raw"] = Blob(r.cf.read(e), None, p, "stream not decoded")
                    rep.unparsed.append(rec["raw"])
                streams.append(rec)
        rep.data = {"cfb_header": r.cf.header, "message": msg, "named_property_map": {f"0x{k:04X}": v for k, v in r.named.items()},
                    "streams": streams}
        cls = env.get("message_class") or ""
        kind = {"IPM.Note": "mail", "IPM.Appointment": "appointment", "IPM.Contact": "contact", "IPM.Task": "task",
                "IPM.StickyNote": "note", "IPM.Activity": "journal"}.get(cls.split(".SMIME")[0], "item")
        if cls.startswith(("REPORT.", "IPM.Schedule.Meeting")):
            kind = "report" if cls.startswith("REPORT.") else "meeting"
        rep.summary = {k: v for k, v in {"kind": kind, "message_class": cls or None, "subject": env.get("subject"), "from": env.get("from") or None,
                                         "to": env.get("to") or None, "cc": env.get("cc") or None, "date": env.get("date"),
                                         "attachments": len(msg["attachments"]), "recipients": len(msg["recipients"]),
                                         "bodies": [b["path"] for b in msg["bodies"]] or None,
                                         "properties": len(msg["properties"])}.items() if v not in (None, "")}
        rep.markdown_sections.append(("Message", md))
        if msg["recipients"]:
            rep.markdown_sections.append(("Recipients", table([{k: x.get(k) for k in ("type", "name", "email", "addrtype")} for x in msg["recipients"]], opts)))
        if msg["attachments"]:
            rep.markdown_sections.append(("Attachments", table([{k: a.get(k) for k in ("filename", "method", "mime_type", "bytes", "detected", "child")}
                                                                for a in msg["attachments"]], opts)))
        rows = [{"tag": k, "name": v["name"], "type": v["type"], "value": (v["value"] if not isinstance(v["value"], (bytes, list, dict)) else
                 (f"{len(v['value'])} bytes" if isinstance(v["value"], bytes) else str(v["value"])[:200]))} for k, v in msg["properties"].items()]
        for row in rows:
            if isinstance(row["value"], str) and len(row["value"]) > 300:
                row["value"] = row["value"][:300] + "…"
        rep.markdown_sections.append(("MAPI properties", table(rows, opts)))
        if msg.get("transport_headers"):
            rep.markdown_sections.append(("Transport headers", table([{"name": h["name"], "value": h.get("decoded", h["value"])[:400]} for h in msg["transport_headers"]], opts)))
        rep._md_skip_full = True
        return rep
