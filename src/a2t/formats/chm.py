"""Microsoft Compiled HTML Help (.chm, ITSF/ITSS) — written from the publicly documented container layout
(Matthew T. Russotto's "Microsoft's HTML Help (.chm) format" notes and the LZX format description used by a2t.lzx).

* ITSF header (version 2/3: language id, timestamp, header sections), header section 0 (file size), ITSP directory
  header (chunk size, quickref density, index depth, chunk counts) and every PMGL listing chunk (ENCINT-coded entries:
  name, content section, offset, length);
* content section 0 (stored) and section 1 "MSCompressed" (LZXC control data: version, reset interval, window size;
  reset table: uncompressed / compressed lengths + per-frame offsets); the LZX stream is decoded one reset span at a
  time with the clean-room decoder, so a damaged span only loses its own 64 KiB-ish range;
* #SYSTEM (title, default topic, contents / index file, compiler, LCID, default window/font, ...), #STRINGS,
  #TOPICS + #URLTBL + #URLSTR (topic titles and local paths), the .hhc contents sitemap (nested TOC) and the .hhk
  keyword index;
* every user file becomes a converted child (HTML pages -> text, images, CSS, ...), TOC pages first in TOC order."""
from __future__ import annotations

import html.parser
import struct

from .. import budget, lzx
from ..core import Blob, Report
from ..markdown import table
from ..registry import register
from .containers import convert_child

MAX_ENTRIES = 200000
LZX_GUID = "{7FC28940-9D31-11D0-9B27-00A0C91E9C7C}"
SEC1 = "::DataSpace/Storage/MSCompressed/"


class ChmError(ValueError):
    pass


def _guid(b):
    a, b2, c = struct.unpack_from("<IHH", b, 0)
    return "{%08X-%04X-%04X-%s-%s}" % (a, b2, c, b[8:10].hex().upper(), b[10:16].hex().upper())


def _encint(d, p, end):
    v = 0
    while True:
        if p >= end:
            raise ChmError("ENCINT runs past the chunk")
        c = d[p]
        p += 1
        v = (v << 7) | (c & 0x7F)
        if not c & 0x80:
            return v, p
        if v > 1 << 56:
            raise ChmError("ENCINT too large")


def itsf_header(d: bytes):
    if d[:4] != b"ITSF" or len(d) < 0x58:
        raise ChmError("not an ITSF file")
    ver, hlen, _u, ts, lcid = struct.unpack_from("<IIIII", d, 4)
    if ver not in (2, 3) or hlen < 0x58 or hlen > len(d):
        raise ChmError(f"unsupported ITSF version {ver} / header length {hlen}")
    s0off, s0len, s1off, s1len = struct.unpack_from("<QQQQ", d, 0x38)
    h = {"version": ver, "header_length": hlen, "timestamp_raw": struct.unpack_from(">I", d, 0x10)[0],
         "language_id": f"0x{lcid:04x}", "guid1": _guid(d[0x18:0x28]), "guid2": _guid(d[0x28:0x38]),
         "header_section0": {"offset": s0off, "length": s0len}, "directory": {"offset": s1off, "length": s1len}}
    content = struct.unpack_from("<Q", d, 0x58)[0] if ver >= 3 and hlen >= 0x60 else s1off + s1len
    h["content_offset"] = content
    if s0off + 0x18 <= len(d) and struct.unpack_from("<I", d, s0off)[0] == 0x1FE:
        h["file_size"] = struct.unpack_from("<Q", d, s0off + 8)[0]
    return h


def directory(d: bytes, h: dict, warn):
    o = h["directory"]["offset"]
    if d[o:o + 4] != b"ITSP" or o + 0x54 > len(d):
        raise ChmError("ITSP directory header missing")
    ver, hl, _u, csz, dens, depth, root, first, last, _m1, nchunks, lcid = struct.unpack_from("<IIIIIiiiiiII", d, o + 4)
    if not 0x14 < csz <= 1 << 20 or hl < 0x20:
        raise ChmError(f"bad directory chunk size {csz}")
    info = {"version": ver, "chunk_size": csz, "quickref_density": dens, "index_depth": depth, "root_index_chunk": root,
            "first_listing_chunk": first, "last_listing_chunk": last, "chunks": nchunks, "language_id": f"0x{lcid:04x}"}
    base = o + hl
    entries = []
    pmgl = pmgi = 0
    for ci in range(min(nchunks, (len(d) - base) // csz + 1)):
        c = base + ci * csz
        if c + csz > len(d):
            warn(f"directory chunk {ci} truncated")
            break
        tag = d[c:c + 4]
        if tag == b"PMGI":
            pmgi += 1
            continue
        if tag != b"PMGL":
            warn(f"directory chunk {ci}: unknown tag {tag!r}")
            continue
        pmgl += 1
        free = struct.unpack_from("<I", d, c + 4)[0]
        end = c + csz - min(free, csz - 0x14)
        p = c + 0x14
        try:
            while p < end and len(entries) < MAX_ENTRIES:
                n, p = _encint(d, p, end)
                if p + n > end:
                    raise ChmError("name past the chunk")
                name = d[p:p + n].decode("utf-8", "replace")
                p += n
                sec, p = _encint(d, p, end)
                off, p = _encint(d, p, end)
                ln, p = _encint(d, p, end)
                entries.append({"name": name, "section": sec, "offset": off, "length": ln})
        except ChmError as ex:
            warn(f"directory chunk {ci}: {ex}")
    info["listing_chunks_read"], info["index_chunks"] = pmgl, pmgi
    return info, entries


def _u32s(b):
    return struct.unpack_from(f"<{len(b) // 4}I", b, 0)


def section1(d, h, by_name, warn, cap):
    """-> (decompressed bytes or None, info dict, set of damaged byte ranges)."""
    def sec0(name):
        e = by_name.get(name)
        if not e or e["section"] != 0:
            return None
        a = h["content_offset"] + e["offset"]
        return d[a:a + e["length"]]
    ctl = sec0(SEC1 + "ControlData")
    rt = sec0(SEC1 + "Transform/" + LZX_GUID + "/InstanceData/ResetTable")
    content = sec0(SEC1 + "Content")
    if ctl is None or rt is None or content is None:
        return None, {"problem": "MSCompressed control data / reset table / content missing"}, []
    if len(ctl) < 24 or ctl[4:8] != b"LZXC":
        return None, {"problem": "ControlData is not LZXC"}, []
    _n, _sig, ver, ri, ws, cache = struct.unpack_from("<I4sIIII", ctl, 0)
    if ver == 2:
        ri, ws = ri * 0x8000, ws * 0x8000
    info = {"lzxc_version": ver, "reset_interval": ri, "window_size": ws, "cache_size": cache}
    if len(rt) < 0x28:
        return None, dict(info, problem="reset table truncated"), []
    rver, nent, esz, toff, ulen, clen, blen = struct.unpack_from("<IIIIQQQ", rt, 0)
    info.update({"uncompressed_length": ulen, "compressed_length": clen, "frame_length": blen, "reset_table_entries": nent})
    wb = ws.bit_length() - 1
    if ws != 1 << wb or not 15 <= wb <= 21:
        return None, dict(info, problem=f"unsupported LZX window size {ws}"), []
    if blen != 0x8000 or not ri or ri % 0x8000:
        return None, dict(info, problem=f"unsupported frame length {blen} / reset interval {ri}"), []
    if esz != 8 or toff + 8 * nent > len(rt):
        return None, dict(info, problem="reset table entries truncated"), []
    offs = list(struct.unpack_from(f"<{nent}Q", rt, toff))
    want = min(ulen, cap)
    if want < ulen:
        want -= want % ri
        warn(f"MSCompressed section is {ulen} bytes; only the first {want} decoded (decompression budget)")
    # frames per reset span: reset_interval / 32 KiB (libmspack's reading); chmlib instead resets every
    # reset_interval / (window / 2) * cache_size frames. Both agree for the usual 64 KiB window, cache 1; when
    # they differ the other reading is tried if the first one leaves damaged spans.
    cands = [ri // 0x8000]
    alt = ri // (ws // 2) * cache if cache else 0
    if alt and alt not in cands:
        cands.append(alt)
    best = None
    for fpr in cands:
        out, damaged, msgs = _decode_spans(content, offs, fpr, want, wb)
        if best is None or len(damaged) < len(best[1]):
            best = (out, damaged, msgs, fpr)
        if not damaged:
            break
    out, damaged, msgs, fpr = best
    for m in msgs[:20]:
        warn(m)
    if len(msgs) > 20:
        warn(f"{len(msgs) - 20} more damaged LZX span(s)")
    info["frames_per_reset"] = fpr
    info["decoded_bytes"] = len(out)
    info["damaged_spans"] = len(damaged)
    return bytes(out), info, damaged


def _decode_spans(content, offs, fpr, want, wb):
    spans = offs[::fpr]
    span_bytes = fpr * 0x8000
    out = bytearray()
    damaged, msgs = [], []
    k = 0
    while len(out) < want:
        start = len(out)
        n = min(span_bytes, want - start)
        if k >= len(spans):
            msgs.append(f"reset table ends at {start} of {want} bytes")
            damaged.append((start, want))
            out += bytes(want - start)
            break
        a = spans[k]
        b = spans[k + 1] if k + 1 < len(spans) else len(content)
        fo = [x - a for x in offs[k * fpr:(k + 1) * fpr]]
        try:
            piece = lzx.decompress(content[a:b], n, wb, frame_offsets=fo)
        except lzx.LzxError as ex:
            damaged.append((start, start + n))
            msgs.append(f"LZX span at uncompressed {start} (compressed {a}): {ex}")
            piece = bytes(n)
        out += piece
        k += 1
    return out, damaged, msgs


SYSTEM_CODES = {0: "contents_file", 1: "index_file", 2: "default_topic", 3: "title", 4: "lcid_info", 5: "default_window",
                6: "compiled_file", 7: "binary_index_dword", 8: "abbreviation_info", 9: "compiler", 10: "timestamp",
                11: "binary_toc_dword", 12: "info_types", 13: "idxhdr", 14: "msoffice_window", 15: "info_type_checksum",
                16: "default_font"}
_STR_CODES = {0, 1, 2, 3, 5, 6, 9, 14, 16}


def parse_system(b: bytes):
    if len(b) < 4:
        raise ChmError("#SYSTEM truncated")
    out = {"version": struct.unpack_from("<I", b, 0)[0]}
    p = 4
    other = []
    while p + 4 <= len(b):
        code, ln = struct.unpack_from("<HH", b, p)
        v = b[p + 4:p + 4 + ln]
        p += 4 + ln
        name = SYSTEM_CODES.get(code, f"code_{code}")
        if code in _STR_CODES:
            out[name] = v.split(b"\0")[0].decode("cp1252", "replace")
        elif code == 4 and len(v) >= 28:
            lcid, dbcs, fts, klinks, alinks, ft = struct.unpack_from("<IIIIIQ", v, 0)
            out["lcid"] = f"0x{lcid:04x}"
            out["dbcs"], out["full_text_search"], out["klinks"], out["alinks"] = bool(dbcs), bool(fts), bool(klinks), bool(alinks)
        elif code == 10 and len(v) >= 8:
            out["timestamp_filetime"] = struct.unpack_from("<Q", v, 0)[0]
        elif code in (7, 11, 12, 15) and len(v) >= 4:
            out[name] = struct.unpack_from("<I", v, 0)[0]
        else:
            other.append({"code": code, "hex": v[:256].hex(), "length": ln})
    if other:
        out["other_entries"] = other
    return out


def _cstr_at(b, off, enc="cp1252"):
    if off < 0 or off >= len(b):
        return None
    e = b.find(b"\0", off)
    return b[off:e if e >= 0 else len(b)].decode(enc, "replace")


def topics(files):
    t, ut, us, st = (files.get(n) for n in ("/#TOPICS", "/#URLTBL", "/#URLSTR", "/#STRINGS"))
    if not t or ut is None or us is None:
        return None
    out = []
    for i in range(min(len(t) // 16, MAX_ENTRIES)):
        tocidx, soff, uoff, inc, _x = struct.unpack_from("<IiIHH", t, i * 16)
        rec = {"index": i}
        if st is not None and soff >= 0:
            rec["title"] = _cstr_at(st, soff)
        if uoff + 12 <= len(ut):
            _u, _ti, usoff = struct.unpack_from("<III", ut, uoff)
            if usoff + 8 <= len(us):
                rec["local"] = _cstr_at(us, usoff + 8)
        rec["in_contents"] = bool(inc)
        out.append(rec)
    return out


class _Sitemap(html.parser.HTMLParser):
    """.hhc / .hhk sitemap -> nested [{name, local, ..., children}]."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = []
        self.stack = [self.root]
        self.cur = None
        self.last = None
        self.props = {}

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "ul":
            if self.last is not None:
                self.stack.append(self.last.setdefault("children", []))
            else:
                self.stack.append(self.stack[-1])
        elif tag == "object" and a.get("type", "").lower() == "text/sitemap":
            self.cur = {}
        elif tag == "object" and a.get("type", "").lower() == "text/site properties":
            self.cur = self.props
        elif tag == "param" and self.cur is not None:
            k = a.get("name", "").strip().lower()
            v = a.get("value", "")
            if k:
                if k in self.cur and self.cur is not self.props:
                    k2 = k
                    i = 2
                    while k2 in self.cur:
                        k2 = f"{k}_{i}"
                        i += 1
                    k = k2
                self.cur[k] = v

    def handle_endtag(self, tag):
        if tag == "ul":
            if len(self.stack) > 1:
                self.stack.pop()
            self.last = None
        elif tag == "object" and self.cur is not None:
            if self.cur is not self.props:
                self.stack[-1].append(self.cur)
                self.last = self.cur
            self.cur = None


def parse_sitemap(b: bytes):
    p = _Sitemap()
    txt = b.decode("utf-8") if b.startswith(b"\xef\xbb\xbf") or _is_utf8(b) else b.decode("cp1252", "replace")
    p.feed(txt.lstrip("\ufeff"))
    p.close()
    return p.root, p.props


def _is_utf8(b):
    try:
        b.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _walk(nodes, depth=0):
    for n in nodes:
        yield depth, n
        yield from _walk(n.get("children", []), depth + 1)


def _norm(local):
    s = (local or "").split("#")[0].strip().replace("\\", "/")
    if "::" in s:  # ms-its:other.chm::/page.htm
        s = s.split("::", 1)[1]
    return ("/" + s.lstrip("/")).lower() if s else ""


@register
class ChmConverter:
    id = "chm"
    name = "Microsoft Compiled HTML Help (CHM)"
    extensions = (".chm", ".chw", ".chi", ".its")
    description = ("ITSF/ITSP headers, full directory listing, section 0 + LZX-compressed section 1 (clean-room LZX, "
                   "per-reset-span recovery), #SYSTEM (title, default topic, ...), topic table, contents TOC tree and "
                   "keyword index; every page/image converted as a child, TOC order first.")

    def sniff(self, head, path):
        return 0.97 if head[:4] == b"ITSF" and len(head) >= 8 and head[4:8] in (b"\x02\0\0\0", b"\x03\0\0\0") else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            h = itsf_header(data)
            dinfo, entries = directory(data, h, rep.warn)
        except (ChmError, struct.error) as ex:
            rep.errors.append({"converter": self.id, "error": f"bad CHM: {ex}"})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        by_name = {e["name"]: e for e in entries}
        need1 = any(e["section"] == 1 and e["length"] for e in entries)
        s1, s1info, damaged = (None, {}, [])
        if need1:
            s1, s1info, damaged = section1(data, h, by_name, rep.warn, budget.inflate_cap())
            if s1 is not None:
                budget.charge(len(s1))
            elif s1info.get("problem"):
                rep.warn(f"MSCompressed section not decoded: {s1info['problem']}")
        files = {}
        raw_sections = False
        for e in entries:
            if e["name"].endswith("/") or not e["length"] and e["section"] == 0:
                if e["name"].endswith("/"):
                    e["kind"] = "directory"
                    continue
            if e["section"] == 0:
                a = h["content_offset"] + e["offset"]
                b = data[a:a + e["length"]]
            elif e["section"] == 1 and s1 is not None:
                b = s1[e["offset"]:e["offset"] + e["length"]]
                if any(x < e["offset"] + e["length"] and e["offset"] < y for x, y in damaged):
                    e["problem"] = "inside a damaged LZX span (zero-filled)"
            else:
                e["problem"] = "content section not decoded"
                raw_sections = True
                continue
            if len(b) != e["length"]:
                e["problem"] = "outside the file / section"
                continue
            files[e["name"]] = b
        system = None
        if "/#SYSTEM" in files:
            try:
                system = parse_system(files["/#SYSTEM"])
            except (ChmError, struct.error) as ex:
                rep.warn(f"#SYSTEM: {ex}")
        tops = None
        try:
            tops = topics(files)
        except struct.error as ex:
            rep.warn(f"topic tables: {ex}")
        # contents / index sitemaps
        def find(ext, key):
            nm = (system or {}).get(key)
            if nm and "/" + nm.lstrip("/") in files:
                return "/" + nm.lstrip("/")
            c = [n for n in files if n.lower().endswith(ext) and not n.startswith("/#") and not n.startswith("::")]
            return c[0] if c else None
        toc_name, idx_name = find(".hhc", "contents_file"), find(".hhk", "index_file")
        toc = idx = None
        props = {}
        if toc_name:
            toc, props = parse_sitemap(files[toc_name])
        if idx_name:
            idx, _ = parse_sitemap(files[idx_name])
        # children: user files, TOC order first
        user = [e for e in entries if e["name"] in files and e["name"].startswith("/")
                and not e["name"].startswith(("/#", "/$"))]
        lower = {e["name"].lower(): e for e in user}
        order, seen = [], set()
        for _dep, n in _walk(toc or []):
            e = lower.get(_norm(n.get("local")))
            if e and e["name"] not in seen:
                seen.add(e["name"])
                order.append(e)
        order += [e for e in user if e["name"] not in seen]
        for e in order:
            ch = convert_child(files[e["name"]], f"{path}!{e['name']}", opts)
            e["child"] = len(rep.children)
            e["detected"] = ch.format_id
            rep.children.append(ch)
        # internal files not decoded above -> unparsed
        decoded_internal = {"/#SYSTEM", "/#TOPICS", "/#URLTBL", "/#URLSTR", "/#STRINGS", "::DataSpace/NameList",
                            SEC1 + "ControlData", SEC1 + "SpanInfo", SEC1 + "Transform/List",
                            SEC1 + "Transform/" + LZX_GUID + "/InstanceData/ResetTable"}
        dataspace = {}
        try:
            nl = files.get("::DataSpace/NameList")
            if nl and len(nl) >= 4:
                cnt = struct.unpack_from("<H", nl, 2)[0]
                q, names = 4, []
                for _ in range(min(cnt, 64)):
                    ln = struct.unpack_from("<H", nl, q)[0]
                    names.append(nl[q + 2:q + 2 + 2 * ln].decode("utf-16-le", "replace"))
                    q += 2 + 2 * ln + 2
                dataspace["sections"] = names
            si = files.get(SEC1 + "SpanInfo")
            if si and len(si) >= 8:
                dataspace["span_uncompressed_length"] = struct.unpack_from("<Q", si, 0)[0]
            tl = files.get(SEC1 + "Transform/List")
            if tl:
                dataspace["transforms"] = [s for s in tl.decode("utf-16-le", "replace").split("\0") if s]
        except struct.error as ex:
            rep.warn(f"::DataSpace tables: {ex}")
        for e in entries:
            n = e["name"]
            if n in files and n not in decoded_internal and (n.startswith(("/#", "/$")) or n.startswith("::")) \
                    and not n.startswith(SEC1 + "Content"):
                if files[n]:
                    rep.unparsed.append(Blob(files[n], None, f"internal file {n}"))
        if raw_sections:
            rep.unparsed.append(Blob(data, 0, "CHM (compressed section not decoded)"))
        strings = None
        if "/#STRINGS" in files:
            strings = [s.decode("cp1252", "replace") for s in files["/#STRINGS"].split(b"\0") if s]
        rep.data = {"header": h, "directory": dinfo, "compressed_section": s1info or None,
                    "dataspace": dataspace or None, "system": system,
                    "contents_file": toc_name, "contents_properties": props or None, "toc": toc, "index_file": idx_name,
                    "index": idx, "topics": tops, "strings": strings,
                    "files": [{k: e[k] for k in ("name", "section", "offset", "length", "child", "detected", "problem", "kind")
                               if k in e} for e in entries]}
        title = (system or {}).get("title")
        if not title and tops:  # no #SYSTEM title: the default topic's title from the topic table
            dt = _norm((system or {}).get("default_topic"))
            title = next((x.get("title") for x in tops if dt and _norm(x.get("local")) == dt and x.get("title")), None)
        rep.summary = {"kind": "Compiled HTML Help", "title": title, "default_topic": (system or {}).get("default_topic"),
                       "files": len(entries), "pages": sum(1 for e in user if e["name"].lower().endswith((".htm", ".html"))),
                       "toc_entries": sum(1 for _ in _walk(toc or [])), "index_entries": sum(1 for _ in _walk(idx or [])),
                       "compressed_section_ok": None if not need1 else (s1 is not None and not damaged)}
        if toc:
            lines = []
            for dep, n in _walk(toc):
                nm = n.get("name", "?")
                loc = n.get("local")
                lines.append("  " * dep + f"- {nm}" + (f" (`{loc}`)" if loc else ""))
            rep.markdown_sections.append(("Contents", "\n".join(lines)))
        if idx:
            lines = []
            for dep, n in _walk(idx):
                lines.append("  " * dep + f"- {n.get('name', '?')}" + (f" (`{n['local']}`)" if n.get("local") else ""))
            rep.markdown_sections.append(("Index", "\n".join(lines)))
        rep.markdown_sections.append(("Files", table([{k: e.get(k) for k in ("name", "section", "length", "detected", "problem")
                                                       if k in e} for e in entries if e.get("kind") != "directory"], opts)))
        return rep
