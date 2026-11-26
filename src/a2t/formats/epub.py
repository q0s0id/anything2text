"""EPUB 2/3 e-books (stdlib only): ``mimetype`` + ``META-INF/container.xml`` -> OPF package document
(metadata incl. EPUB 3 ``refines`` / EPUB 2 ``opf:role``/``opf:file-as``, manifest, spine in reading order,
guide), table of contents from the EPUB 3 navigation document (``toc`` / ``landmarks`` / ``page-list``) and/or
the NCX (navMap, pageList), and every spine XHTML chapter converted to readable Markdown (:mod:`a2t.htmlmd`)
in reading order. Images, fonts, CSS and other parts are child reports; obfuscated fonts (IDPF and Adobe
algorithms in ``encryption.xml``) are de-obfuscated first; DRM-encrypted parts are kept raw.

Lossless: every zip entry is listed; decoded parts keep their bytes as raw blobs, all others are children.
"""
from __future__ import annotations

import hashlib
import posixpath
import re
import urllib.parse

from .. import budget
from ..core import Blob, Report
from ..htmlmd import html_bytes_to_markdown
from ..markdown import esc, table
from ..registry import register
from .office import Package, at, kid, kids, ln, parse_xml

MAX_CHAPTERS = 10000
MAX_TOC = 50000
MAX_MD_CHARS = 8 << 20
MAX_NAV_DEPTH = 32
XHTML_TYPES = ("application/xhtml+xml", "text/html", "application/x-dtbook+xml", "text/x-oeb1-document")
IDPF_OBF = "http://www.idpf.org/2008/embedding"
ADOBE_OBF = "http://ns.adobe.com/pdf/enc#RC"


def resolve(base_dir: str, href: str) -> str:
    href = urllib.parse.unquote(href.split("#", 1)[0])
    if not href:
        return ""
    if href.startswith("/"):
        return posixpath.normpath(href.lstrip("/"))
    return posixpath.normpath(posixpath.join(base_dir, href)) if base_dir else posixpath.normpath(href)


def text_of(el) -> str:
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


def deobfuscate(data: bytes, algorithm: str, uid: str) -> bytes | None:
    if algorithm == IDPF_OBF:
        key = hashlib.sha1(re.sub(r"[\x20\x09\x0d\x0a]", "", uid).encode("utf-8")).digest()
        n = 1040
    elif algorithm == ADOBE_OBF:
        h = re.sub(r"[^0-9a-fA-F]", "", uid.replace("urn:uuid:", ""))
        if len(h) < 32:
            return None
        key = bytes.fromhex(h[:32])
        n = 1024
    else:
        return None
    head = bytes(b ^ key[i % len(key)] for i, b in enumerate(data[:n]))
    return head + data[n:]


_ENT = re.compile(rb"&([A-Za-z][A-Za-z0-9]{1,31});")


def _num_entities(raw: bytes) -> bytes:
    """XHTML named entities (``&nbsp;`` ...) are not XML: turn them into numeric references."""
    from html.entities import name2codepoint

    def sub(m):
        n = m.group(1).decode("ascii")
        if n in ("amp", "lt", "gt", "quot", "apos") or n not in name2codepoint:
            return m.group()
        return b"&#%d;" % name2codepoint[n]
    return _ENT.sub(sub, raw)


class Epub:
    def __init__(self, pkg: Package, rep: Report, opts):
        self.pkg, self.rep, self.opts = pkg, rep, opts
        self.toc_count = 0
        self._xml_cache: dict = {}

    def xml(self, name, role):
        """Like Package.xml, but a plain DOCTYPE (always present in NCX / XHTML) is dropped silently and
        HTML named entities are accepted; ENTITY declarations still raise the warning."""
        from .office import MAX_PART_XML, _DOCTYPE
        name = name.lstrip("/")
        if name in self._xml_cache:
            return self._xml_cache[name]
        b = self.pkg.read(name)
        root = None
        if b is not None and len(b) <= MAX_PART_XML:
            if b"<!ENTITY" not in b[:65536]:
                b = _DOCTYPE.sub(b"", b[:8192], count=1) + b[8192:]
            root = parse_xml(_num_entities(b), self.rep, name)
            if root is not None:
                self.pkg.decoded.setdefault(name, role)
        elif b is not None:
            budget.note(self.rep, "XML part size parsed semantically", MAX_PART_XML, part=name, kept="child report")
        self._xml_cache[name] = root
        return root

    # ---------------------------------------------------------------- package
    def run(self) -> dict | None:
        pkg, rep = self.pkg, self.rep
        out: dict = {}
        mt = pkg.read("mimetype")
        if mt is not None:
            pkg.decoded["mimetype"] = "mimetype"
            out["mimetype"] = mt.decode("ascii", "replace").strip()
            first = pkg.z.entries[0] if pkg.z.entries else None
            if first is None or first.name != "mimetype":
                rep.warn("mimetype is not the first zip entry (OCF requirement)")
            elif first.method != 0:
                rep.warn("mimetype entry is compressed (OCF requires stored)")
            if out["mimetype"] != "application/epub+zip":
                rep.warn(f"mimetype is {out['mimetype']!r}, not application/epub+zip")
        else:
            rep.warn("no mimetype entry")
        rootfiles = []
        cont = self.xml("META-INF/container.xml", "OCF container")
        if cont is not None:
            for rf in cont.iter():
                if ln(rf.tag) == "rootfile":
                    rootfiles.append({"full_path": at(rf, "full-path", ""), "media_type": at(rf, "media-type")})
        else:
            rep.warn("META-INF/container.xml missing or unreadable; searching for an .opf")
        out["rootfiles"] = rootfiles
        opf_path = next((r["full_path"] for r in rootfiles if r["full_path"].lstrip("/") in pkg.entries), None)
        if opf_path is None:
            opf_path = next((n for n in pkg.entries if n.lower().endswith(".opf")), None)
        if opf_path is None:
            return None
        opf_path = opf_path.lstrip("/")
        out["opf_path"] = opf_path
        root = self.xml(opf_path, "OPF package document")
        if root is None:
            return None
        self.base = posixpath.dirname(opf_path)
        out["version"] = at(root, "version")
        out["unique_identifier_id"] = at(root, "unique-identifier")
        out["dir"] = at(root, "dir")
        out["prefix"] = at(root, "prefix")
        out["metadata"] = self.metadata(kid(root, "metadata"), out["unique_identifier_id"])
        out["manifest"] = self.manifest(kid(root, "manifest"))
        spine = kid(root, "spine")
        out["spine"] = {"toc": at(spine, "toc"), "page_progression_direction": at(spine, "page-progression-direction"),
                        "itemrefs": [{"idref": at(i, "idref"), "linear": at(i, "linear", "yes") != "no",
                                      **({"properties": at(i, "properties")} if at(i, "properties") else {})}
                                     for i in kids(spine, "itemref")]}
        guide = kid(root, "guide")
        if guide is not None:
            out["guide"] = [{"type": at(r, "type"), "title": at(r, "title"), "href": at(r, "href"),
                             "path": resolve(self.base, at(r, "href", ""))} for r in kids(guide, "reference")]
        bindings = kid(root, "bindings")
        if bindings is not None:
            out["bindings"] = [dict(b.attrib) for b in bindings]
        coll = [c for c in root if ln(c.tag) == "collection"]
        if coll:
            out["collections"] = [{"role": at(c, "role"), "links": [at(l, "href") for l in c.iter() if ln(l.tag) == "link"]} for c in coll]
        self.by_id = {m["id"]: m for m in out["manifest"] if m.get("id")}
        self.by_path = {m["path"]: m for m in out["manifest"]}
        out["encryption"] = self.encryption(out["metadata"])
        out["toc"] = self.toc(out)
        out["chapters"] = self.chapters(out)
        return out

    def metadata(self, md, uid_id) -> dict:
        items, by_id = [], {}
        if md is None:
            self.rep.warn("OPF has no <metadata>")
            return {"items": []}
        for el in md.iter():
            if el is md:
                continue
            name = ln(el.tag)
            if name in ("metadata", "dc-metadata", "x-metadata"):
                continue
            rec = {"element": name if "purl.org/dc" not in el.tag else "dc:" + name, "value": text_of(el)}
            for k, v in el.attrib.items():
                rec[ln(k) if "}" in k else k] = v
            items.append(rec)
            if rec.get("id"):
                by_id[rec["id"]] = rec
        for rec in items:  # EPUB 3 refinements
            r = rec.get("refines")
            if r and r.startswith("#") and r[1:] in by_id and rec.get("property"):
                by_id[r[1:]].setdefault("refinements", {})[rec["property"]] = rec["value"]
        out: dict = {"items": items}

        def vals(n):
            return [r for r in items if r["element"] == n]

        def role(r):
            return r.get("role") or r.get("refinements", {}).get("role")

        t = vals("dc:title")
        if t:
            main = next((x for x in t if x.get("refinements", {}).get("title-type") == "main"), t[0])
            out["title"] = main["value"]
            subs = [x["value"] for x in t if x is not main]
            if subs:
                out["other_titles"] = subs
        for key, el in (("creators", "dc:creator"), ("contributors", "dc:contributor")):
            v = vals(el)
            if v:
                out[key] = [{"name": x["value"], **({"role": role(x)} if role(x) else {}),
                             **({"file_as": x.get("file-as") or x.get("refinements", {}).get("file-as")}
                                if x.get("file-as") or x.get("refinements", {}).get("file-as") else {})} for x in v]
        for key, el in (("language", "dc:language"), ("publisher", "dc:publisher"), ("date", "dc:date"), ("rights", "dc:rights"),
                        ("source", "dc:source"), ("type", "dc:type")):
            v = vals(el)
            if v:
                out[key] = v[0]["value"]
        d = vals("dc:description")
        if d:
            out["description"] = " ".join(html_bytes_to_markdown(d[0]["value"].encode("utf-8"), "utf-8")["markdown"].split()) if "<" in d[0]["value"] else d[0]["value"]
        s = vals("dc:subject")
        if s:
            out["subjects"] = [x["value"] for x in s]
        ids = vals("dc:identifier")
        if ids:
            out["identifiers"] = [{"value": x["value"], **({"scheme": x.get("scheme") or x.get("refinements", {}).get("identifier-type")}
                                                           if x.get("scheme") or x.get("refinements", {}).get("identifier-type") else {})} for x in ids]
            uid = next((x for x in ids if x.get("id") == uid_id), ids[0])
            out["unique_identifier"] = uid["value"]
        for r in items:
            if r["element"] == "meta":
                if r.get("property") == "dcterms:modified" and not r.get("refines"):
                    out["modified"] = r["value"]
                if r.get("name") == "cover":
                    out["cover_id"] = r.get("content")
                if r.get("name") == "calibre:series":
                    out["series"] = r.get("content")
                if r.get("property") == "belongs-to-collection":
                    out["series"] = r["value"]
                if r.get("property") == "rendition:layout":
                    out["layout"] = r["value"]
        return out

    def manifest(self, man) -> list:
        out = []
        for it in kids(man, "item"):
            href = at(it, "href", "")
            rec = {"id": at(it, "id"), "href": href, "path": resolve(self.base, href), "media_type": at(it, "media-type")}
            for k in ("properties", "fallback", "media-overlay"):
                if at(it, k):
                    rec[k] = at(it, k)
            rec["present"] = rec["path"] in self.pkg.entries
            out.append(rec)
        missing = [m["href"] for m in out if not m["present"] and not re.match(r"^[a-z]+:", m["href"])]
        if missing:
            self.rep.warn(f"{len(missing)} manifest item(s) missing from the zip: {', '.join(missing[:5])}")
        return out

    def encryption(self, md) -> list:
        root = self.xml("META-INF/encryption.xml", "OCF encryption")
        if root is None:
            return []
        out = []
        uid = md.get("unique_identifier", "")
        for ed in root.iter():
            if ln(ed.tag) != "EncryptedData":
                continue
            alg = next((at(e, "Algorithm") for e in ed.iter() if ln(e.tag) == "EncryptionMethod"), None)
            uri = next((at(e, "URI") for e in ed.iter() if ln(e.tag) == "CipherReference"), None)
            if not uri:
                continue
            p = posixpath.normpath(urllib.parse.unquote(uri).lstrip("/"))
            rec = {"path": p, "algorithm": alg}
            raw = self.pkg.read(p)
            if raw is not None and alg in (IDPF_OBF, ADOBE_OBF):
                dec = deobfuscate(raw, alg, uid)
                if dec is not None:
                    self.pkg.cache[p] = dec
                    rec["deobfuscated"] = True
                    rec["obfuscated_sha256"] = hashlib.sha256(raw).hexdigest()
            elif raw is not None:
                rec["deobfuscated"] = False
                self.rep.warn(f"{p}: encrypted with {alg} (DRM); kept raw")
            out.append(rec)
        if any(n.startswith("META-INF/rights.xml") for n in self.pkg.entries):
            self.rep.warn("META-INF/rights.xml present (Adobe ADEPT DRM); encrypted parts are not decrypted")
        return out

    # ---------------------------------------------------------------- toc
    def toc(self, out) -> dict:
        res: dict = {}
        nav = next((m for m in out["manifest"] if "nav" in (m.get("properties") or "").split()), None)
        if nav and nav["present"]:
            root = self.xml(nav["path"], "EPUB navigation document")
            if root is not None:
                base = posixpath.dirname(nav["path"])
                res["nav_path"] = nav["path"]
                for el in root.iter():
                    if ln(el.tag) == "nav":
                        kind = at(el, "type") or at(el, "role") or "nav"
                        lst = kid(el, "ol")
                        head = next((text_of(h) for h in el if ln(h.tag) in ("h1", "h2", "h3", "h4", "h5", "h6")), None)
                        entries = self._nav_ol(lst, base, 0)
                        res.setdefault("nav", {})[kind.replace("doc-", "")] = {"heading": head, "entries": entries}
        ncx_id = out["spine"].get("toc")
        ncx = self.by_id.get(ncx_id) if ncx_id else next((m for m in out["manifest"] if m.get("media_type") == "application/x-dtbncx+xml"), None)
        if ncx and ncx["present"]:
            root = self.xml(ncx["path"], "NCX table of contents")
            if root is not None:
                base = posixpath.dirname(ncx["path"])
                res["ncx_path"] = ncx["path"]
                res["ncx"] = {"doc_title": text_of(kid(kid(root, "docTitle"), "text")) or None,
                              "meta": {at(m, "name"): at(m, "content") for m in kids(kid(root, "head"), "meta")},
                              "nav_map": self._ncx_points(kid(root, "navMap"), base, 0)}
                pl = kid(root, "pageList")
                if pl is not None:
                    res["ncx"]["page_list"] = [{"label": text_of(kid(kid(p, "navLabel"), "text")), "value": at(p, "value"),
                                                "path": resolve(base, at(kid(p, "content"), "src", ""))} for p in kids(pl, "pageTarget")]
        return res

    def _entry(self, label, href, base):
        self.toc_count += 1
        if self.toc_count == MAX_TOC:
            budget.note(self.rep, "table-of-contents entries", MAX_TOC)
        e = {"label": label}
        if href:
            e["href"] = href
            e["path"] = resolve(base, href)
            if "#" in href:
                e["fragment"] = href.split("#", 1)[1]
        return e

    def _nav_ol(self, ol, base, depth):
        out = []
        if ol is None or depth > MAX_NAV_DEPTH or self.toc_count > MAX_TOC:
            return out
        for li in kids(ol, "li"):
            a = next((c for c in li if ln(c.tag) in ("a", "span")), None)
            e = self._entry(text_of(a), at(a, "href") if a is not None and ln(a.tag) == "a" else None, base)
            sub = self._nav_ol(kid(li, "ol"), base, depth + 1)
            if sub:
                e["children"] = sub
            out.append(e)
        return out

    def _ncx_points(self, parent, base, depth):
        out = []
        if parent is None or depth > MAX_NAV_DEPTH or self.toc_count > MAX_TOC:
            return out
        for np_ in kids(parent, "navPoint"):
            e = self._entry(text_of(kid(kid(np_, "navLabel"), "text")), at(kid(np_, "content"), "src"), base)
            if at(np_, "playOrder"):
                e["play_order"] = at(np_, "playOrder")
            sub = self._ncx_points(np_, base, depth + 1)
            if sub:
                e["children"] = sub
            out.append(e)
        return out

    # ---------------------------------------------------------------- chapters
    def chapters(self, out) -> list:
        res = []
        labels = {}
        seen_paths: dict = {}
        for e in flat_toc(toc_entries(out["toc"])):
            if e.get("path") and e["path"] not in labels:
                labels[e["path"]] = e["label"]
        for n, ref in enumerate(out["spine"]["itemrefs"]):
            if n >= MAX_CHAPTERS:
                budget.note(self.rep, "spine chapters converted", MAX_CHAPTERS, kept="parts as raw/children")
                break
            m = self.by_id.get(ref["idref"])
            ch = {"n": n + 1, "idref": ref["idref"], "linear": ref["linear"]}
            if m is None:
                ch["error"] = "idref not in manifest"
                self.rep.warn(f"spine itemref {ref['idref']!r} not in the manifest")
                res.append(ch)
                continue
            ch.update({"path": m["path"], "media_type": m["media_type"]})
            seen = set()
            while m.get("media_type") not in XHTML_TYPES and m.get("fallback") in self.by_id and m["id"] not in seen:
                seen.add(m["id"])
                m = self.by_id[m["fallback"]]
                ch["fallback_used"] = m["path"]
            raw = self.pkg.read(m["path"]) if m["present"] or m["path"] in self.pkg.entries else None
            if raw is None:
                ch["error"] = "part missing"
                res.append(ch)
                continue
            if m.get("media_type") not in XHTML_TYPES and not m["path"].lower().endswith((".xhtml", ".html", ".htm")):
                ch["note"] = "not an XHTML content document; see the part's child report"
                res.append(ch)
                continue
            if m["path"] in seen_paths:  # the same content document referenced again by the spine
                ch["same_as_chapter"] = seen_paths[m["path"]]
                res.append(ch)
                continue
            seen_paths[m["path"]] = n + 1
            doc = html_bytes_to_markdown(raw)
            self.pkg.decoded.setdefault(m["path"], "chapter")
            md = doc.pop("markdown")
            if doc.pop("truncated"):
                budget.note(self.rep, "markdown characters per chapter", len(md), kept="chapter part bytes")
            base = posixpath.dirname(m["path"])
            for im in doc.get("images", []):
                if im.get("src") and not re.match(r"^[a-z]+:", im["src"]):
                    im["path"] = resolve(base, im["src"])
            for ln_ in doc.get("links", []):
                if ln_.get("href") and not re.match(r"^[a-z]+:", ln_["href"]) and not ln_["href"].startswith("#"):
                    ln_["path"] = resolve(base, ln_["href"])
            ch["title"] = labels.get(m["path"]) or (doc["headings"][0]["text"] if doc.get("headings") else None) or doc.get("title")
            ch["words"] = len(md.split())
            ch["markdown"] = md
            ch["document"] = {k: v for k, v in doc.items() if v not in (None, [], {}, 0, "")}
            res.append(ch)
        return res


def toc_entries(toc: dict) -> list:
    if toc.get("nav", {}).get("toc"):
        return toc["nav"]["toc"]["entries"]
    if toc.get("ncx"):
        return toc["ncx"]["nav_map"]
    return []


def flat_toc(entries, depth=0, out=None):
    out = [] if out is None else out
    for e in entries:
        out.append({**{k: v for k, v in e.items() if k != "children"}, "depth": depth})
        flat_toc(e.get("children", []), depth + 1, out)
    return out


def book_markdown(b: dict, rep: Report) -> str:
    md = b["metadata"]
    lines = [f"# {esc(md.get('title') or '(untitled)')}", ""]
    if md.get("creators"):
        lines.append("**By:** " + esc(", ".join(c["name"] + (f" ({c['role']})" if c.get("role") else "") for c in md["creators"])) + "  ")
    for k, lab in (("publisher", "Publisher"), ("date", "Date"), ("language", "Language"), ("unique_identifier", "Identifier"), ("series", "Series")):
        if md.get(k):
            lines.append(f"**{lab}:** {esc(md[k])}  ")
    if md.get("subjects"):
        lines.append("**Subjects:** " + esc(", ".join(md["subjects"])) + "  ")
    if md.get("description"):
        lines += ["", "> " + esc(md["description"])[:4000]]
    toc = flat_toc(toc_entries(b["toc"]))
    if toc:
        lines += ["", "## Contents", ""]
        lines += [f"{'  ' * e['depth']}- {esc(e['label'])}" + (f" (`{esc(e['path'])}`)" if e.get("path") else "") for e in toc[:5000]]
    size = sum(len(l) for l in lines)
    for ch in b["chapters"]:
        if "markdown" not in ch:
            continue
        head = f"\n---\n\n_Chapter {ch['n']} · `{esc(ch.get('fallback_used') or ch['path'])}`" + ("" if ch["linear"] else " · non-linear") + "_\n"
        lines += [head, ch["markdown"]]
        size += len(head) + len(ch["markdown"])
        if size > MAX_MD_CHARS:
            budget.note(rep, "markdown characters per book", MAX_MD_CHARS, kept="every chapter in JSON")
            lines.append("\n_(further chapters omitted from Markdown by budget; JSON has every chapter)_")
            break
    return "\n".join(lines)


@register
class EpubConverter:
    id = "epub"
    name = "EPUB e-book"
    extensions = (".epub", ".kepub", ".epub3")
    description = "EPUB 2/3: OPF metadata, manifest, spine in reading order, nav/NCX table of contents, chapters as Markdown, images/fonts/CSS as children."

    def sniff(self, head, path):
        if head[:4] != b"PK\x03\x04":
            return 0.0
        if head[30:38] == b"mimetype" and b"application/epub+zip" in head[38:100]:
            return 1.2  # OCF signature: wins over ZIP even with a misleading .zip extension (+0.25 hint)
        if path.lower().endswith(self.extensions):
            return 0.92
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        pkg = Package(data, path, rep)
        book = Epub(pkg, rep, opts).run()
        for e in rep.errors:
            if e.get("converter") == "office":
                e["converter"] = self.id
        if book is None:
            from ..registry import get
            zrep = get("zip").convert(data, path, opts)
            zrep.warn("looks like an EPUB but no OPF package document could be read; shown as ZIP")
            zrep.errors.extend(rep.errors)
            return zrep
        rep.data = {"book": book, "parts": self.parts(pkg, path, opts, rep, book)}
        md = book["metadata"]
        lin = [c for c in book["chapters"] if "markdown" in c]
        rep.summary = {k: v for k, v in {
            "title": md.get("title"), "creators": [c["name"] for c in md.get("creators", [])] or None, "language": md.get("language"),
            "identifier": md.get("unique_identifier"), "epub_version": book.get("version"), "chapters": len(lin),
            "spine_items": len(book["spine"]["itemrefs"]), "toc_entries": len(flat_toc(toc_entries(book["toc"]))),
            "words": sum(c["words"] for c in lin), "images": sum(1 for m in book["manifest"] if (m.get("media_type") or "").startswith("image/")),
            "fonts": sum(1 for m in book["manifest"] if "font" in (m.get("media_type") or "") or m["path"].lower().endswith((".ttf", ".otf", ".woff", ".woff2"))),
            "obfuscated_fonts": sum(1 for e in book["encryption"] if e.get("deobfuscated")) or None}.items() if v not in (None, "")}
        rep.markdown_sections.append(("Book", book_markdown(book, rep)))
        rep.markdown_sections.append(("Spine (reading order)", table([{"n": c["n"], "idref": c["idref"], "path": c.get("path"), "linear": c["linear"],
                                                                        "title": c.get("title"), "words": c.get("words")} for c in book["chapters"]], opts)))
        rep.markdown_sections.append(("Manifest", table([{k: m.get(k) for k in ("id", "href", "media_type", "properties")} for m in book["manifest"]], opts)))
        meta_rows = [{"element": i["element"], "value": i["value"][:300], **{k: v for k, v in i.items() if k in ("id", "property", "refines", "name", "content", "role", "scheme")}}
                     for i in md["items"]]
        rep.markdown_sections.append(("Metadata", table(meta_rows, opts)))
        rows = [{k: p.get(k) for k in ("name", "size", "role", "detected") if k in p} for p in rep.data["parts"]]
        rep.markdown_sections.append(("Parts", table(rows, opts)))
        rep._md_skip_full = True
        return rep

    def parts(self, pkg, path, opts, rep, book):
        from .containers import MAX_MEMBERS, convert_child
        enc = {e["path"]: e for e in book.get("encryption", [])}
        out = []
        for i, e in enumerate(pkg.z.entries):
            if i >= MAX_MEMBERS:
                rep.warn(f"only the first {MAX_MEMBERS} of {len(pkg.z.entries)} parts were expanded")
                break
            info = e.info()
            if e.is_dir:
                out.append(info)
                continue
            name = e.name.lstrip("/")
            b = pkg.read(name) if pkg.entries.get(name) is e else pkg.z.read(e)
            if b is None:
                info["raw"] = Blob(pkg.z.raw(e), e.data_offset, e.name, "could not decompress")
            elif name in pkg.decoded:
                info["role"] = pkg.decoded[name]
                info["raw"] = Blob(b, None, name, "decompressed part (decoded into data.book)")
            else:
                if name in enc:
                    info["encryption"] = enc[name]
                    if not enc[name].get("deobfuscated"):
                        info["raw"] = Blob(b, None, name, "encrypted part (not decrypted)")
                        out.append(info)
                        continue
                child = convert_child(b, f"{path}!/{e.name}", opts)
                info["child"] = len(rep.children)
                info["detected"] = child.format_id
                rep.children.append(child)
            if e.warnings:
                info["warnings"] = list(e.warnings)
            out.append(info)
        return out
