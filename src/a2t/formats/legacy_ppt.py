"""PowerPoint 97-2003 binary presentations (.ppt/.pps/.pot) on the own CFB reader ([MS-PPT]); stdlib only.

* "Current User" stream (CurrentUserAtom: edit offset, user name, encryption token);
* record tree of the "PowerPoint Document" stream (containers/atoms with names, offsets, lengths; budgeted);
* persist directory: UserEditAtom chain (newest edit first, incremental saves), PersistDirectoryAtoms ->
  persist id -> stream offset; falls back to a scan for the last UserEditAtom / top-level containers;
* DocumentContainer: slide size, SlideListWithText for slides (order of the SlidePersistAtoms), masters and notes;
  per slide: SlideAtom (layout, master, notes id), hidden flag (SSSlideInfoAtom), text of every shape in drawing
  order (ClientTextbox TextHeaderAtom + TextCharsAtom UTF-16 / TextBytesAtom 8-bit, OutlineTextRefAtom resolved
  against the SlideListWithText texts), placeholder kind, title (title/center-title text), notes text from the
  notes slide, outline-only texts kept too;
* hyperlinks (ExHyperlink), embedded OLE objects (ExOleObjStg, zlib-compressed or not) and pictures ("Pictures"
  stream BLIPs) as children; Summary/DocumentSummary properties; every stream kept raw.
Not decoded (kept raw): text styles/bullets/indent levels (StyleTextPropAtom), animations, sounds/movies, VBA,
tables as structure (cells come out as separate shape texts), encrypted presentations whose password is unknown (reported;
RC4 CryptoAPI files are decrypted with supplied passwords or the "/01Hannes Ruescher/01" default, Pictures too).
"""
from __future__ import annotations

import struct

from .. import budget
from ..core import Report
from ..markdown import esc, table
from ..registry import register
from .legacy_common import (Streams, add_picture_children, blip_payload, cfb_fallback, flat_props, generic_fallback, has_stream, u16, u32)

MAX_RECORDS = 1_000_000
MAX_TREE_RECORDS = 20_000
MAX_SLIDES = 10_000
MAX_MD_CHARS = 4 << 20
MAX_EDITS = 10_000

RT = {1000: "Document", 1001: "DocumentAtom", 1002: "EndDocumentAtom", 1006: "Slide", 1007: "SlideAtom", 1008: "Notes", 1009: "NotesAtom",
      1010: "Environment", 1011: "SlidePersistAtom", 1016: "MainMaster", 1017: "SlideShowSlideInfoAtom", 1018: "SlideViewInfo",
      1019: "GuideAtom", 1021: "ViewInfoAtom", 1022: "SlideViewInfoAtom", 1023: "VbaInfo", 1024: "VbaInfoAtom", 1025: "SlideShowDocInfoAtom",
      1026: "Summary", 1030: "DocRoutingSlip", 1031: "OutlineViewInfo", 1032: "SorterViewInfo", 1033: "ExObjList", 1034: "ExObjListAtom",
      1035: "PPDrawingGroup", 1036: "PPDrawing", 1038: "RoundTripTheme12Atom", 1040: "NamedShows", 1041: "NamedShow",
      1042: "NamedShowSlidesAtom", 1052: "OriginalMainMasterId", 1053: "CompositeMasterId", 1054: "RoundTripContentMasterInfo12",
      1055: "RoundTripShapeId12", 1056: "RoundTripHFPlaceholder12", 1058: "RoundTripContentMasterId12", 1059: "RoundTripOArtTextStyles12",
      1060: "RoundTripHeaderFooterDefaults12Atom", 1061: "RoundTripDocFlags12", 1062: "RoundTripShapeCheckSumForCL12",
      1063: "RoundTripNotesMasterTextStyles12", 1064: "RoundTripCustomTableStyles12",
      2000: "List", 2005: "FontCollection", 2017: "ListPlaceholder", 2019: "BookmarkCollection", 2020: "SoundCollection",
      2021: "SoundCollectionAtom", 2022: "Sound", 2023: "SoundDataBlob", 2025: "BookmarkSeedAtom", 2026: "GuideList",
      2031: "Int4ArrayAtom", 2032: "ColorSchemeAtom",
      3009: "ExObjRefAtom", 3011: "OEPlaceholderAtom", 3998: "OutlineTextRefAtom", 3999: "TextHeaderAtom",
      4000: "TextCharsAtom", 4001: "StyleTextPropAtom", 4002: "MasterTextPropAtom", 4003: "TxMasterStyleAtom", 4004: "TxCFStyleAtom",
      4005: "TxPFStyleAtom", 4006: "TextRulerAtom", 4007: "TextBookmarkAtom", 4008: "TextBytesAtom", 4009: "TxSIStyleAtom",
      4010: "TextSpecialInfoAtom", 4011: "DefaultRulerAtom", 4012: "StyleTextProp9Atom", 4023: "FontEntityAtom",
      4024: "FontEmbedDataBlob", 4026: "CString", 4033: "MetaFile", 4035: "ExOleObjAtom", 4041: "Handout", 4044: "ExOleEmbed",
      4045: "ExOleEmbedAtom", 4046: "ExOleLink", 4048: "BookmarkEntityAtom", 4049: "ExOleLinkAtom", 4051: "ExHyperlinkAtom",
      4055: "ExHyperlink", 4056: "SlideNumberMCAtom", 4057: "HeadersFooters", 4058: "HeadersFootersAtom",
      4063: "TextInteractiveInfoAtom", 4068: "ExHyperlink9", 4071: "RecolorInfoAtom", 4078: "ExControl", 4080: "SlideListWithText",
      4082: "InteractiveInfo", 4083: "InteractiveInfoAtom", 4085: "UserEditAtom", 4086: "CurrentUserAtom", 4087: "DateTimeMCAtom",
      4088: "GenericDateMCAtom", 4089: "HeaderMCAtom", 4090: "FooterMCAtom", 4091: "ExControlAtom", 4100: "ExMediaAtom",
      4101: "ExVideoContainer", 4102: "ExAviMovie", 4103: "ExMCIMovie", 4109: "ExMIDIAudio", 4110: "ExCDAudio",
      4111: "ExWAVAudioEmbedded", 4112: "ExWAVAudioLink", 4113: "ExOleObjStg", 4116: "AnimationInfoAtom", 4118: "RtfDateTimeMCAtom",
      5000: "ProgTags", 5001: "ProgStringTag", 5002: "ProgBinaryTag", 5003: "BinaryTagDataBlob", 6000: "PrintOptionsAtom",
      6001: "PersistDirectoryAtom", 6002: "PersistDirectoryAtom", 6010: "PresentationAdvisorFlags9Atom", 7000: "HtmlDocInfo9Atom",
      12052: "CryptSession10Container"}
TEXT_TYPES = {0: "title", 1: "body", 2: "notes", 3: "not_used", 4: "other", 5: "center_body", 6: "center_title", 7: "half_body",
              8: "quarter_body"}
PLACEHOLDERS = {0: None, 1: "master_title", 2: "master_body", 3: "master_center_title", 4: "master_subtitle", 5: "master_notes_image",
                6: "master_notes_body", 7: "master_date", 8: "master_slide_number", 9: "master_footer", 10: "master_header",
                11: "notes_slide_image", 12: "notes_body", 13: "title", 14: "body", 15: "center_title", 16: "subtitle",
                17: "vertical_title", 18: "vertical_body", 19: "object", 20: "graph", 21: "table", 22: "clip_art", 23: "org_chart",
                24: "media", 25: "vertical_object", 26: "picture"}


class PptError(ValueError):
    pass


def hdr(b, o):
    if o + 8 > len(b):
        return None
    vi, t, ln = struct.unpack_from("<HHI", b, o)
    return vi & 0xF, vi >> 4, t, ln


class Ppt:
    def __init__(self, st: Streams, rep: Report, path: str, opts):
        self.st, self.rep, self.path, self.opts = st, rep, path, opts
        b = st.get("PowerPoint Document", "presentation records")
        if b is None:
            raise PptError("no 'PowerPoint Document' stream")
        self.b = b
        self.nrec = 0
        self.decryption = None
        self.cipher = None

    # -- encryption ([MS-PPT] 2.3.7 / [MS-OFFCRYPTO] 2.3.5)
    def try_decrypt(self, pmap, esid) -> bool:
        """CryptSession10Container (persist object `esid`) holds an RC4 CryptoAPI EncryptionInfo; every other persist
        object is one RC4 run keyed with its persist id (UserEditAtom / PersistDirectoryAtom stay plain). The default
        password "/01Hannes Ruescher/01" (PowerPoint write protection) is tried with the supplied ones."""
        from .. import msocrypt
        so = pmap.get(esid) if esid else None
        h = hdr(self.b, so) if so is not None else None
        if h is None or h[2] != 0x2F14:
            so = next((o for o in pmap.values() if (hdr(self.b, o) or (0, 0, 0))[2] == 0x2F14), None)
            h = hdr(self.b, so) if so is not None else None
        if h is None:
            self.decryption = {"status": "CryptSession10Container not found"}
            return False
        try:
            ci = msocrypt.parse_encryption_info(self.b[so + 8:so + 8 + h[3]], 0)
        except msocrypt.CryptoError as ex:
            self.decryption = {"status": "unsupported", "error": str(ex)}
            return False
        info = ci.describe()
        if not ci.unlock(msocrypt.password_list(self.opts) + ["/01Hannes Ruescher/01"]):
            self.decryption = {**info, "status": "password required (supply with --password)"}
            return False
        b = bytearray(self.b)
        for pid, off in pmap.items():
            if off == so or off + 8 > len(b):
                continue
            ln = struct.unpack_from("<I", ci.decrypt_block(bytes(b[off:off + 8]), pid), 4)[0]
            end = min(len(b), off + 8 + ln)
            b[off:end] = ci.decrypt_block(bytes(b[off:end]), pid)
        self.b = bytes(b)
        self.cipher = ci
        pw = ci.password
        self.decryption = {**info, "status": "decrypted",
                           "password": "(empty)" if pw == "" else "/01Hannes Ruescher/01 (PowerPoint default: write-protected only)"
                           if pw == "/01Hannes Ruescher/01" else "VelvetSweatshop" if pw == "VelvetSweatshop" else "(supplied)",
                           "persist_objects_decrypted": len(pmap) - 1}
        self.rep.warn(f"presentation was encrypted ({info['method']}); decrypted with {self.decryption['password']} password")
        return True

    def decrypt_pictures(self, pics: bytes) -> bytes:
        """Pictures stream of an encrypted file: each BLIP field is its own RC4 run with block key 0."""
        ci = self.cipher
        b = bytearray(pics)

        def run(o, n):
            if n > 0 and o + n <= len(b):
                b[o:o + n] = ci.decrypt_block(bytes(b[o:o + n]), 0)

        o = 0
        while o + 8 <= len(b):
            run(o, 8)
            vi, rtype, rlen = struct.unpack_from("<HHI", b, o)
            inst = vi >> 4
            o += 8
            end = min(len(b), o + rlen)
            if rtype == 0xF007:
                for part in (1, 1, 16, 2, 4, 4, 4, 1, 1, 1, 1):
                    run(o, part)
                    o += part
                cb = b[o - 3] if o - 3 < len(b) else 0
                run(o, cb)
                o += cb
                if o >= end:
                    o = end
                    continue
                run(o, 8)
                vi, rtype = struct.unpack_from("<HH", b, o)
                inst = vi >> 4
                o += 8
            for _ in range(2 if inst in (0x217, 0x3D5, 0x46B, 0x543, 0x6E1, 0x6E3, 0x6E5, 0x7A9) else 1):
                run(o, 16)
                o += 16
            k = 34 if rtype in (0xF01A, 0xF01B, 0xF01C) else 1
            run(o, k)
            o += k
            run(o, end - o)
            o = end
        return bytes(b)

    # -- records
    def children(self, o, end, depth=0):
        """[(type, inst, ver, offset, length)] of the records inside [o, end)."""
        out = []
        b = self.b
        end = min(end, len(b))
        while o + 8 <= end:
            ver, inst, t, ln = hdr(b, o)
            if o + 8 + ln > end:
                if ver == 0xF:
                    ln = end - o - 8  # truncated container: walk what is there
                else:
                    break
            out.append((t, inst, ver, o, ln))
            o += 8 + ln
            self.nrec += 1
            if self.nrec > MAX_RECORDS:
                budget.note(self.rep, "PowerPoint records walked", MAX_RECORDS, kept="raw stream")
                break
        return out

    def tree(self, o, end, depth=0, counter=None):
        counter = counter if counter is not None else [0]
        out = []
        for t, inst, ver, ro, ln in self.children(o, end):
            counter[0] += 1
            if counter[0] > MAX_TREE_RECORDS:
                if counter[0] == MAX_TREE_RECORDS + 1:
                    budget.note(self.rep, "record tree entries listed", MAX_TREE_RECORDS, kept="raw stream (records still decoded)")
                break
            name = RT.get(t)
            if name is None and t >= 0xF000:
                from .legacy_common import ART_NAMES
                name = ART_NAMES.get(t)
            r = {"type": t, "name": name, "inst": inst, "offset": ro, "length": ln}
            if ver == 0xF and depth < budget.MAX_TREE_DEPTH:
                r["children"] = self.tree(ro + 8, ro + 8 + ln, depth + 1, counter)
            out.append(r)
        return out

    def find(self, o, end, types, depth=0, out=None):
        """All records of the given types below [o, end) in document order (recursive through containers)."""
        out = [] if out is None else out
        if depth > budget.MAX_TREE_DEPTH:
            return out
        for t, inst, ver, ro, ln in self.children(o, end):
            if t in types:
                out.append((t, inst, ver, ro, ln))
            if ver == 0xF:
                self.find(ro + 8, ro + 8 + ln, types, depth + 1, out)
        return out

    # -- persist directory
    def current_user(self):
        cu = self.st.get("Current User", "CurrentUserAtom")
        if not cu or len(cu) < 8 + 20:
            return None
        h = hdr(cu, 0)
        if h is None or h[2] != 4086:
            return None
        size, token, off_edit, ln_user, docver = struct.unpack_from("<IIIHH", cu, 8)
        maj, minr = cu[24], cu[25]
        user = cu[28:28 + ln_user].decode("latin-1", "replace") if ln_user < 256 else None
        out = {"token": f"0x{token:08X}", "encrypted": token == 0xF3D1C4DF, "offset_to_current_edit": off_edit, "doc_file_version": docver,
               "major": maj, "minor": minr, "user_name": user}
        q = 28 + ln_user
        if q + 4 <= len(cu):
            out["rel_version"] = u32(cu, q)
            q += 4
            if q + 2 * ln_user <= len(cu) and ln_user:
                out["user_name_unicode"] = cu[q:q + 2 * ln_user].decode("utf-16-le", "replace")
        return out

    def persist(self, cu):
        b = self.b
        edits, pmap = [], {}
        off = cu["offset_to_current_edit"] if cu else None
        if off is None or not self.is_user_edit(off):
            off = self.scan_last_user_edit()
            if off is not None:
                self.rep.warn("Current User stream missing or stale; using the last UserEditAtom found in the stream")
        seen = set()
        while off is not None and off not in seen and len(edits) < MAX_EDITS:
            seen.add(off)
            if not self.is_user_edit(off):
                self.rep.warn(f"UserEditAtom expected at {off}; edit chain stops")
                break
            d = b[off + 8:off + 8 + hdr(b, off)[3]]
            last_slide, ver, minv, majv, prev, pdir, docref, seed, lastview = struct.unpack_from("<IHBBIIIIH", d, 0)
            e = {"offset": off, "last_slide_id": last_slide, "version": ver, "prev_edit": prev, "persist_directory": pdir,
                 "document_persist_id": docref, "persist_id_seed": seed, "last_view": lastview}
            if len(d) >= 32:
                e["encrypt_session_persist_id"] = u32(d, 28)
            edits.append(e)
            h = hdr(b, pdir)
            if h and h[2] in (6002, 6001):
                q, end = pdir + 8, pdir + 8 + h[3]
                while q + 4 <= min(end, len(b)):
                    w = u32(b, q)
                    pid, cnt = w & 0xFFFFF, w >> 20
                    q += 4
                    for k in range(cnt):
                        if q + 4 > len(b):
                            break
                        pmap.setdefault(pid + k, u32(b, q))  # the newest edit wins
                        q += 4
            else:
                self.rep.warn(f"PersistDirectoryAtom expected at {pdir}")
            off = prev or None
        self.scanned_dirs = False
        return edits, pmap

    def fill_from_scan(self, pmap, ids):
        """Persist ids the edit chain does not resolve (broken chain): take them from every PersistDirectoryAtom in the
        stream, the last one in stream order winning."""
        missing = [i for i in ids if i not in pmap]
        if not missing or self.scanned_dirs:
            return
        self.scanned_dirs = True
        found = {}
        for t, inst, ver, o, ln in self.children(0, len(self.b)):
            if t in (6001, 6002):
                q, end = o + 8, o + 8 + ln
                while q + 4 <= end:
                    w = u32(self.b, q)
                    pid, cnt = w & 0xFFFFF, w >> 20
                    q += 4
                    for k in range(cnt):
                        if q + 4 > end:
                            break
                        found[pid + k] = u32(self.b, q)
                        q += 4
        got = [i for i in missing if i in found]
        for i in got:
            pmap[i] = found[i]
        if got:
            self.rep.warn(f"edit chain does not reach persist ids {got[:10]}; offsets taken from a scan of all PersistDirectoryAtoms")

    def is_user_edit(self, off):
        h = hdr(self.b, off) if off is not None else None
        return bool(h and h[2] == 4085 and h[3] >= 28 and off + 8 + h[3] <= len(self.b))

    def scan_last_user_edit(self):
        last = None
        for t, inst, ver, o, ln in self.children(0, len(self.b)):
            if t == 4085:
                last = o
        return last

    # -- text
    def text_of(self, t, o, ln):
        d = self.b[o + 8:o + 8 + ln]
        if t == 4000:
            return d[:len(d) & ~1].decode("utf-16-le", "replace")
        return d.decode("latin-1")

    def slwt(self, o, ln):
        """SlideListWithText -> [(persist atom dict, [ {type, text} ])]."""
        out = []
        cur = None
        pending_type = None
        for t, inst, ver, ro, rl in self.children(o + 8, o + 8 + ln):
            d = self.b[ro + 8:ro + 8 + rl]
            if t == 1011 and len(d) >= 16:
                pid, fl, ctexts, sid = struct.unpack_from("<IIiI", d, 0)
                cur = ({"persist_id": pid, "flags": fl, "texts_declared": ctexts, "slide_id": sid, "offset": ro}, [])
                out.append(cur)
                pending_type = None
            elif t == 3999 and len(d) >= 4:
                pending_type = u32(d, 0)
            elif t in (4000, 4008) and cur is not None:
                cur[1].append({"type": TEXT_TYPES.get(pending_type, pending_type), "text": clean(self.text_of(t, ro, rl)), "offset": ro})
        return out

    def shapes_text(self, o, ln, outline_texts):
        """Texts of a slide/notes/master container in drawing order (ClientTextbox) + placeholder kinds."""
        out = []
        drawings = self.find(o + 8, o + 8 + ln, {1036})
        for t, inst, ver, ro, rl in drawings:
            for sp in self.find(ro + 8, ro + 8 + rl, {0xF004}):
                kids = self.children(sp[3] + 8, sp[3] + 8 + sp[4])
                ph = None
                for kt, ki, kv, ko, kl in kids:
                    if kt in (0xF00B, 0xF122):  # OfficeArt FOPT: WordArt text (gtextUNICODE, pid 0xC0)
                        wa = fopt_string(self.b[ko + 8:ko + 8 + kl], ki, 0xC0)
                        if wa:
                            out.append({"type": "wordart", "text": clean(wa), "shape_offset": sp[3]})
                    if kt == 0xF011:  # ClientData -> OEPlaceholderAtom
                        for pt, pi, pv, po, pl in self.children(ko + 8, ko + 8 + kl):
                            if pt == 3011 and pl >= 8:
                                ph = PLACEHOLDERS.get(self.b[po + 8 + 4], self.b[po + 8 + 4])
                    if kt == 0xF00D:  # ClientTextbox
                        ttype = None
                        for ct, ci, cv, co, cl in self.children(ko + 8, ko + 8 + kl):
                            dd = self.b[co + 8:co + 8 + cl]
                            if ct == 3999 and len(dd) >= 4:
                                ttype = u32(dd, 0)
                            elif ct in (4000, 4008):
                                out.append({"type": TEXT_TYPES.get(ttype, ttype), "text": clean(self.text_of(ct, co, cl)), "shape_offset": sp[3]})
                            elif ct == 3998 and len(dd) >= 4:
                                idx = u32(dd, 0)
                                if 0 <= idx < len(outline_texts):
                                    tx = outline_texts[idx]
                                    out.append({"type": tx["type"], "text": tx["text"], "shape_offset": sp[3], "outline_ref": idx})
                                    tx["_used"] = True
                if ph and out and out[-1].get("shape_offset") == sp[3]:
                    out[-1]["placeholder"] = ph
        return out

    def run(self):
        rep = self.rep
        cu = self.current_user()
        model = {"current_user": cu}
        edits, pmap = self.persist(cu)
        model["edits"] = edits
        model["persist_objects"] = len(pmap)
        esid = edits[0].get("encrypt_session_persist_id") if edits else None
        if (cu and cu["encrypted"]) or esid:
            if not self.try_decrypt(pmap, esid):
                st = (self.decryption or {}).get("status")
                rep.warn("presentation is encrypted (CryptSession10Container); slide text not decoded, streams kept raw"
                         + (f" ({st})" if st else ""))
                model["encrypted"] = True
                model["encryption"] = self.decryption
                return model
            model["encryption"] = self.decryption
        doc_off = pmap.get(edits[0]["document_persist_id"]) if edits else None
        if doc_off is None or not hdr(self.b, doc_off) or hdr(self.b, doc_off)[2] != 1000:
            docs = [r for r in self.children(0, len(self.b)) if r[0] == 1000]
            if not docs:
                raise PptError("no DocumentContainer found")
            doc_off = docs[-1][3]
            rep.warn("DocumentContainer located by scanning (persist directory unusable)")
        dh = hdr(self.b, doc_off)
        dlen = dh[3]
        model["document_offset"] = doc_off
        lists = {0: [], 1: [], 2: []}
        hyperlinks, ole = [], []
        for t, inst, ver, ro, rl in self.children(doc_off + 8, doc_off + 8 + dlen):
            d = self.b[ro + 8:ro + 8 + rl]
            if t == 1001 and len(d) >= 8:
                w, h = struct.unpack_from("<ii", d, 0)
                model["slide_size_master_units"] = [w, h]
                model["slide_size_inches"] = [round(w / 576, 3), round(h / 576, 3)]
                if len(d) >= 40:
                    model["first_slide_number"] = struct.unpack_from("<h", d, 36)[0] if len(d) >= 38 else None
            elif t == 4080:
                lists.setdefault(inst, []).extend(self.slwt(ro, rl))
            elif t == 4057:
                hf = self.headers_footers(ro, rl)
                if hf:
                    model.setdefault("headers_footers", {})[{3: "slides", 4: "notes"}.get(inst, f"inst{inst}")] = hf
            elif t == 1033:
                for et, ei, ev, eo, el in self.children(ro + 8, ro + 8 + rl):
                    if et == 4055:
                        hl = {}
                        for ct, ci, cv, co, cl in self.children(eo + 8, eo + 8 + el):
                            cd = self.b[co + 8:co + 8 + cl]
                            if ct == 4051 and len(cd) >= 4:
                                hl["id"] = u32(cd, 0)
                            elif ct == 4026:
                                hl[{0: "friendly_name", 1: "target", 3: "location"}.get(ci, f"string{ci}")] = cd.decode("utf-16-le", "replace")
                        hyperlinks.append(hl)
                    elif et in (4044, 4046, 4078):
                        ob = {"kind": RT.get(et)}
                        for ct, ci, cv, co, cl in self.find(eo + 8, eo + 8 + el, {4035, 4026}):
                            cd = self.b[co + 8:co + 8 + cl]
                            if ct == 4035 and len(cd) >= 20:
                                ob["object_id"], ob["persist_id"] = u32(cd, 8), u32(cd, 16)
                            elif ct == 4026:
                                ob[{1: "menu_name", 2: "prog_id", 3: "clipboard_name"}.get(ci, f"string{ci}")] = cd.decode("utf-16-le", "replace")
                        ole.append(ob)
        model["hyperlinks"] = hyperlinks
        # slides in order
        slides, masters = [], []
        notes_by_id = {}
        for pa, texts in lists.get(2, []):
            notes_by_id[pa["slide_id"]] = (pa, texts)
        sl = lists.get(0, [])
        if len(sl) > MAX_SLIDES:
            budget.note(rep, "slides decoded", MAX_SLIDES, slides=len(sl), kept="raw stream")
            sl = sl[:MAX_SLIDES]
        self.fill_from_scan(pmap, [pa["persist_id"] for pa, _ in sl + lists.get(1, []) + lists.get(2, [])])
        slide_ids_seen = {}
        for n, (pa, otexts) in enumerate(sl, 1):
            s = {"number": n, "slide_id": pa["slide_id"], "persist_id": pa["persist_id"]}
            off = pmap.get(pa["persist_id"])
            texts = []
            if off is not None and hdr(self.b, off) and hdr(self.b, off)[2] == 1006:
                sh = hdr(self.b, off)
                s["offset"] = off
                for t, inst, ver, ro, rl in self.children(off + 8, off + 8 + sh[3]):
                    d = self.b[ro + 8:ro + 8 + rl]
                    if t == 1007 and len(d) >= 24:
                        geom = u32(d, 0)
                        s["layout_geom"] = geom
                        s["master_id"], s["notes_id"] = u32(d, 12), u32(d, 16)
                        fl = u16(d, 20)
                        s["follows_master"] = {"objects": bool(fl & 1), "scheme": bool(fl & 2), "background": bool(fl & 4)}
                    elif t == 1017 and len(d) >= 12:
                        if u16(d, 10) & 4:
                            s["hidden"] = True
                    elif t == 4057:
                        hf = self.headers_footers(ro, rl)
                        if hf:
                            s["headers_footers"] = hf
                texts = self.shapes_text(off, sh[3], otexts)
            else:
                rep.warn(f"slide {n}: persist id {pa['persist_id']} has no Slide container; outline text only")
            for tx in otexts:
                if not tx.pop("_used", False) and not any(x["text"] == tx["text"] for x in texts):
                    texts.append({"type": tx["type"], "text": tx["text"], "source": "outline"})
            s["texts"] = [x for x in texts if x["text"].strip()]
            s["title"] = next((x["text"] for x in s["texts"] if x["type"] in ("title", "center_title")), None)
            nid = s.get("notes_id")
            if nid and nid in notes_by_id:
                s["notes"] = self.notes_text(notes_by_id[nid], pmap)
            slide_ids_seen[pa["slide_id"]] = s
            slides.append(s)
        # notes linked from NotesAtom.slideIdRef when SlideAtom.notesIdRef is missing
        for sid, (pa, texts) in notes_by_id.items():
            off = pmap.get(pa["persist_id"])
            h = hdr(self.b, off) if off is not None else None
            if h and h[2] == 1008:
                for t, inst, ver, ro, rl in self.children(off + 8, off + 8 + h[3]):
                    if t == 1009 and rl >= 4:
                        ref = u32(self.b, ro + 8)
                        s = slide_ids_seen.get(ref)
                        if s is not None and "notes" not in s:
                            s["notes"] = self.notes_text((pa, texts), pmap)
        top_masters = [r[3] for r in self.children(0, len(self.b)) if r[0] == 1016]
        listed = lists.get(1, [])
        for k, (pa, otexts) in enumerate(listed):
            off = pmap.get(pa["persist_id"])
            if off is None and len(top_masters) == len(listed):
                off = top_masters[k]
                rep.warn(f"master persist id {pa['persist_id']} unresolved; using MainMaster #{k + 1} in stream order")
            m = {"slide_id": pa["slide_id"], "persist_id": pa["persist_id"]}
            h = hdr(self.b, off) if off is not None else None
            if h and h[2] in (1016, 1006):
                for t, inst, ver, ro, rl in self.children(off + 8, off + 8 + h[3]):
                    if t == 4026 and inst == 2:
                        m["name"] = self.b[ro + 8:ro + 8 + rl].decode("utf-16-le", "replace")
                m["texts"] = [x for x in self.shapes_text(off, h[3], otexts) if x["text"].strip()]
            masters.append(m)
        # masters that are not listed (persist objects of type MainMaster)
        model["slides"] = slides
        model["masters"] = masters
        model["ole_objects"] = ole
        return model

    def headers_footers(self, o, ln):
        """HeadersFootersContainer -> {visible flags, date/header/footer strings}."""
        out = {}
        for t, inst, ver, ro, rl in self.children(o + 8, o + 8 + ln):
            d = self.b[ro + 8:ro + 8 + rl]
            if t == 4058 and len(d) >= 4:
                fl = u16(d, 2)
                out["show"] = [k for b, k in ((1, "date"), (2, "today_date"), (4, "user_date"), (8, "slide_number"), (16, "header"),
                                              (32, "footer")) if fl & b]
            elif t == 4026:
                out[{0: "user_date", 1: "header", 2: "footer"}.get(inst, f"string{inst}")] = d[:len(d) & ~1].decode("utf-16-le", "replace")
        return out if any(k != "show" for k in out) else {}

    def notes_text(self, entry, pmap):
        pa, otexts = entry
        off = pmap.get(pa["persist_id"])
        h = hdr(self.b, off) if off is not None else None
        texts = []
        if h and h[2] == 1008:
            texts = self.shapes_text(off, h[3], otexts)
        texts += [t for t in otexts if not t.pop("_used", False) and not any(x["text"] == t["text"] for x in texts)]
        meta = {"master_date", "master_slide_number", "master_footer", "master_header", "notes_slide_image"}
        body = [x["text"] for x in texts if x["type"] == "notes" and x["text"].strip()]
        if not body:  # notes written without a notes-typed text: any body text that is not a header/footer/number field
            body = [x["text"] for x in texts if x["type"] in ("body", "other", None) and x.get("placeholder") not in meta
                    and x["text"].strip() not in ("", "*")]
        return "\n".join(body).strip() or None

    def ole_storages(self):
        """ExOleObjStg records (OLE object storages; compressed with zlib when recInstance == 1)."""
        out = []
        for t, inst, ver, ro, rl in self.find(0, len(self.b), {4113}):
            d = self.b[ro + 8:ro + 8 + rl]
            rec = {"offset": ro, "length": rl, "compressed": inst == 1}
            if inst == 1 and len(d) >= 4:
                size = u32(d, 0)
                rec["decompressed_size"] = size
                try:
                    data = bytes(budget.inflate(d[4:], 15, max_out=size if 0 < size < (256 << 20) else None))
                except Exception as ex:  # noqa: BLE001 - zlib.error: the record stays in the raw stream
                    rec["error"] = f"inflate failed: {ex}"
                    data = b""
            else:
                data = d
            out.append((rec, data))
        return out


def fopt_string(d: bytes, count: int, want: int):
    """Value of one complex (string) property of an OfficeArt FOPT record: fixed 6-byte entries, then the complex data in order."""
    q, comp = 0, 6 * count
    if comp > len(d):
        return None
    for _ in range(count):
        opid, val = struct.unpack_from("<HI", d, q)
        q += 6
        if opid & 0x8000:
            if (opid & 0x3FFF) == want:
                return d[comp:comp + val][:val & ~1].decode("utf-16-le", "replace").rstrip("\x00")
            comp += val
            if comp > len(d):
                return None
    return None


def clean(s: str) -> str:
    return s.replace("\r", "\n").replace("\x0b", "\n").replace("\x00", "")


def ppt_markdown(m) -> str:
    out = []
    for s in m.get("slides", []):
        h = f"### Slide {s['number']}" + (f": {esc(s['title'])}" if s.get("title") else "") + (" _(hidden)_" if s.get("hidden") else "")
        out.append(h + "\n")
        for tx in s.get("texts", []):
            if tx["type"] in ("title", "center_title") and tx["text"] == s.get("title"):
                continue
            bullets = tx["type"] in ("body", "half_body", "quarter_body") or tx.get("placeholder") in ("body", "vertical_body", "object")
            for line in tx["text"].split("\n"):
                if line.strip():
                    out.append("- " + esc(line) if bullets else esc(line) + "\n")  # one PowerPoint paragraph per line
            out.append("")
        if s.get("notes"):
            out.append("> **Notes:** " + "\n> ".join(esc(x) for x in s["notes"].split("\n")) + "\n")
    hf = m.get("headers_footers") or {}
    lines = [f"- {scope} {k}: {esc(v)}" for scope, d in hf.items() for k, v in d.items() if k != "show"]
    lines += [f"- slide {s['number']} {k}: {esc(v)}" for s in m.get("slides", []) for k, v in (s.get("headers_footers") or {}).items() if k != "show"]
    if lines:
        out += ["### Headers and footers\n"] + lines + [""]
    if m.get("hyperlinks"):
        out.append("### Hyperlinks\n")
        for h in m["hyperlinks"]:
            out.append(f"- {esc(h.get('friendly_name') or '')}: {esc(h.get('target') or '')}" + (f" #{esc(h['location'])}" if h.get("location") else ""))
    return "\n".join(out) + "\n"


@register
class PptConverter:
    id = "ppt"
    name = "PowerPoint 97-2003 presentation (.ppt)"
    extensions = (".ppt", ".pps", ".pot")
    description = ("Legacy binary PowerPoint (MS-PPT) on the own CFB reader: record tree, persist directory / incremental edits, slides in "
                   "order with shape texts (TextChars/TextBytes, outline refs), titles, notes, hidden slides, masters, hyperlinks, "
                   "embedded OLE objects + pictures as children, summary properties; every stream kept raw.")

    def sniff(self, head, path):
        if has_stream(head, "PowerPoint Document"):
            return 0.9
        if head[:8] == bytes.fromhex("d0cf11e0a1b11ae1") and path.lower().endswith(self.extensions):
            return 0.62
        return 0.0

    def convert(self, data, path, opts) -> Report:
        from ..cfb import CFBError
        rep = Report(self.id, self.name)
        try:
            st = Streams(data, rep)
        except CFBError as ex:
            return generic_fallback(data, path, opts, f"damaged compound file, presentation structure unavailable: {ex}")
        if "encryptioninfo" in st.root and "encryptedpackage" in st.root:  # password-protected OOXML (stub stream only)
            from .office_crypto import convert_encrypted
            return convert_encrypted(data, path, opts, st.cf)
        if "powerpoint document" not in st.root:
            return cfb_fallback(data, path, opts, "no 'PowerPoint Document' stream; shown as a generic compound file")
        return self.convert_streams(st, path, opts, rep)

    def convert_streams(self, st, path, opts, rep) -> Report:
        from .containers import convert_child
        props = st.properties()
        model = {}
        ppt = None
        work = st
        dual = next((b for n, b in st.storages() if n.lower() == "pp97_dualstorage"), None)
        if dual is not None:
            sub = st.sub(dual, rep)
            if "powerpoint document" in sub.root:
                work = sub  # PowerPoint 95 file saved with a PowerPoint 97 copy: decode the 97 copy
                model["dual_storage"] = "/".join(dual)
        try:
            ppt = Ppt(work, rep, path, opts)
            model.update(ppt.run())
        except (PptError, struct.error, IndexError) as ex:
            tc = st.get("Text_Content", "PowerPoint 95 plain text")
            if tc is not None:  # PowerPoint 95 (or earlier) record format is not decoded; its plain-text stream is
                rep.warn(f"PowerPoint 95 or older record format ({ex}); slide text taken from the Text_Content stream, records kept raw")
                model.update({"format": "PowerPoint 95 or older", "text_content": tc.decode("cp1252", "replace").replace("\r", "\n")})
            else:
                rep.errors.append({"converter": self.id, "error": f"{type(ex).__name__}: {ex}"})
                rep.warn(f"presentation structure not decoded ({ex}); streams kept raw")
                model["error"] = str(ex)
        if work is not st:
            st.used.update(work.used)
        if ppt is not None:
            model["records"] = ppt.tree(0, len(ppt.b))
            if not model.get("encrypted"):
                objs = []
                for rec, data in ppt.ole_storages():
                    if data:
                        c = convert_child(data, f"{path}!/ExOleObjStg@{rec['offset']}", opts)
                        rec["child"], rec["detected"] = len(rep.children), c.format_id
                        rep.children.append(c)
                    objs.append(rec)
                model["ole_storages"] = objs
        pics_stream = work.get("Pictures", "Pictures stream (BLIP records -> children)")
        if pics_stream and ppt is not None and ppt.cipher is not None:
            pics_stream = ppt.decrypt_pictures(pics_stream)
        pics = []
        if pics_stream:
            blips, o = [], 0
            while o + 8 <= len(pics_stream) and len(blips) < 5000:
                r = blip_payload(pics_stream, o)
                h = hdr(pics_stream, o)
                if h is None or o + 8 + h[3] > len(pics_stream):
                    break
                if r:
                    blips.append(r)
                o += 8 + h[3]
            pics = add_picture_children(blips, rep, path, opts, "Pictures")
            model["pictures"] = pics
        if work is not st:
            st.used.update(work.used)
        rep.data = {"properties": props, "presentation": model, "streams": st.listing()}
        fp = flat_props(props)
        slides = model.get("slides", [])
        rep.summary = {k: v for k, v in {
            "kind": "ppt", "title": fp.get("title"), "author": fp.get("author"), "last_author": fp.get("last_author"),
            "created": fp.get("created"), "last_saved": fp.get("last_saved"), "application": fp.get("application"),
            "encrypted": model.get("encrypted"),
            "decrypted": (model.get("encryption") or {}).get("method") if (model.get("encryption") or {}).get("status") == "decrypted" else None,
            "slides": len(slides) if "slides" in model else None,
            "hidden_slides": sum(1 for s in slides if s.get("hidden")) or None,
            "with_notes": sum(1 for s in slides if s.get("notes")) or None,
            "edits": len(model.get("edits", [])) or None, "pictures": len(pics) or None,
            "ole_objects": len(model.get("ole_storages", [])) or None, "hyperlinks": len(model.get("hyperlinks", [])) or None,
        }.items() if v is not None}
        if model.get("text_content"):
            rep.markdown_sections.append(("Text (Text_Content stream)", "```text\n" + model["text_content"][:MAX_MD_CHARS].replace("```", "`\u200b``") + "\n```\n"))
        if "slides" in model:
            md = ppt_markdown(model)
            if len(md) > MAX_MD_CHARS:
                budget.note(rep, "markdown characters per presentation", MAX_MD_CHARS, kept="full model in JSON")
                md = md[:MAX_MD_CHARS] + "\n\n_(markdown truncated by budget; the JSON has everything)_\n"
            rep.markdown_sections.append(("Presentation", md))
        if fp:
            rep.markdown_sections.append(("Properties", table([{"property": k, "value": v} for k, v in fp.items()], opts)))
        if pics:
            rep.markdown_sections.append(("Pictures", table([{k: p.get(k) for k in ("offset", "type", "bytes", "detected", "child")} for p in pics], opts)))
        rep.markdown_sections.append(("Streams", table([{k: s.get(k) for k in ("path", "size", "decoded", "role")} for s in rep.data["streams"]], opts)))
        rep._md_skip_full = True
        return rep
