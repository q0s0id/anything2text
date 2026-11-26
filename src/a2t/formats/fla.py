"""Adobe Flash / Animate authoring documents (.fla, .xfl).

Two very different containers share the extension:

* XFL (Flash CS5+ / Animate): a ZIP (or a loose folder next to a .xfl file) of
  XML — DOMDocument.xml, LIBRARY/*.xml symbols, PublishSettings.xml,
  META-INF/metadata.xml — plus bin/*.dat media. Every XML element/attribute is
  decoded into the model (see xfl_model); binaries are kept as blobs and decoded
  where the format is known (lossless bitmap .dat, JPEG, SymDepend.cache, SWF).
* Legacy binary FLA (Flash 5 … CS4, optional in CS5/CS6): an OLE2 compound file
  of MFC-serialized object streams (Contents, Page N / P N t, Symbol N / S N t,
  Media N / M N t). Decoded with our own CFB reader plus a vendored copy of
  fla-decoder (MIT, Ed Moore). Every stream is also kept raw, and every Flash
  UTF-16 string (incl. ActionScript) is listed with its offset.
"""
from __future__ import annotations

import io
import os
import re
import struct
import xml.etree.ElementTree as ET
from collections import Counter

from ..cfb import CFBError, open_cfb
from .. import budget
from ..core import Blob, Report
from ..markdown import esc, table
from ..registry import register
from ..zipread import ZipArchive
from . import xfl_model as X

OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
DOC_DEFAULTS = {"width": 550, "height": 400, "frameRate": 24, "backgroundColor": "#FFFFFF"}


# ------------------------------------------------------------------ helpers

class _PartialTree:
    """XMLParser target that keeps whatever was built before a well-formedness error."""

    def __init__(self):
        self.root = None
        self.stack: list = []
        self.last = None

    def start(self, tag, attrib):
        el = ET.Element(tag, attrib)
        if self.stack:
            self.stack[-1].append(el)
        elif self.root is None:
            self.root = el
        self.stack.append(el)
        self.last = None
        return el

    def end(self, tag):
        self.last = self.stack.pop() if self.stack else None
        return self.last

    def data(self, d):
        if self.last is not None:
            self.last.tail = (self.last.tail or "") + d
        elif self.stack:
            self.stack[-1].text = (self.stack[-1].text or "") + d

    def close(self):
        return self.root


def parse_xml(raw: bytes, rep: Report | None = None, what: str = "XML") -> ET.Element:
    """Strict parse; with `rep`, a damaged document yields the partial tree (everything before the
    first well-formedness error) and the error is recorded on the report instead of raised."""
    try:
        return ET.fromstring(raw)
    except ET.ParseError as first:
        # some writers emit stray control chars; strip them and retry
        txt = raw.decode("utf-8", "replace")
        txt = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", txt)
        try:
            return ET.fromstring(txt.encode("utf-8"))
        except ET.ParseError as e:
            if rep is None:
                raise
            tgt = _PartialTree()
            parser = ET.XMLParser(target=tgt)
            try:
                parser.feed(txt.encode("utf-8"))
                parser.close()
            except ET.ParseError:
                pass
            root = tgt.root if tgt.root is not None else ET.Element("damaged")
            msg = f"{what}: not well-formed ({e}); " + ("partial tree up to the error kept" if tgt.root is not None
                                                        else "no root element recovered, document kept as an empty model")
            rep.errors.append({"converter": "fla", "error": msg})
            rep.warn(msg)
            return root


def xml_to_simple(el: ET.Element, _depth: int = 0):
    """Generic XML → dict for settings files (attributes, text, children grouped)."""
    if _depth >= X.MAX_ELEMENT_DEPTH:
        X._depth_hits[0] += 1
        return {"depth_limit": X.MAX_ELEMENT_DEPTH, "raw_xml": X._xml_text(el)}
    kids = list(el)
    attrs = {X.local(k): X.typed(v) for k, v in el.attrib.items()}
    if not kids:
        txt = (el.text or "").strip()
        if attrs:
            if txt:
                attrs["text"] = X.typed(txt)
            return attrs
        return X.typed(txt) if txt else ""
    out: dict = dict(attrs)
    for c in kids:
        k = X.local(c.tag)
        v = xml_to_simple(c, _depth + 1)
        if k in out:
            if not isinstance(out[k], list) or not out.get("_list_" + k):
                out[k] = [out[k]]
                out["_list_" + k] = True
            out[k].append(v)
        else:
            out[k] = v
    return {k: v for k, v in out.items() if not k.startswith("_list_")}


def flatten_settings(d, prefix="") -> dict:
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            out.update(flatten_settings(v, f"{prefix}.{k}" if prefix else k))
    elif isinstance(d, list):
        for i, v in enumerate(d):
            out.update(flatten_settings(v, f"{prefix}[{i}]"))
    else:
        out[prefix] = d
    return out


def decode_symdepend(b: bytes) -> dict:
    """bin/SymDepend.cache: u32 version, SYSTEMTIME, u32 count, {u16 len, bytes}…, 0xADBE."""
    out: dict = {}
    try:
        ver = struct.unpack_from("<I", b, 0)[0]
        y, mo, dow, da, h, mi, s, ms = struct.unpack_from("<8H", b, 4)
        n = struct.unpack_from("<I", b, 20)[0]
        out = {"version": ver, "saved": f"{y:04d}-{mo:02d}-{da:02d}T{h:02d}:{mi:02d}:{s:02d}.{ms:03d}", "count": n, "symbols": []}
        p = 24
        for _ in range(min(n, 100000)):
            ln = struct.unpack_from("<H", b, p)[0]
            raw = b[p + 2:p + 2 + ln]
            out["symbols"].append(raw.split(b"\0")[0].decode("utf-8", "replace"))
            p += 2 + ln
        out["trailer_hex"] = b[p:].hex()
    except struct.error:
        out["decode_error"] = "truncated"
    return out


def _chunks(b: bytes, p: int) -> tuple[bytes, int]:
    raw = bytearray()
    while p + 2 <= len(b):
        ln = struct.unpack_from("<H", b, p)[0]
        p += 2
        if ln == 0:
            break
        raw += b[p:p + ln]
        p += ln
    return bytes(raw), p


from .video import h263_picture_header  # noqa: E402 (shared with the FLV converter)


def decode_video_dat(b: bytes) -> dict | None:
    """Flash embedded video library item (XFL bin/M N t.dat referenced by DOMVideoItem videoDataHRef).

    Measured on the one corpus sample (Sorenson H.263, 4 frames, 207 bytes) and only accepted when
    self-consistent: f64 fps @5, u32 width @29, u32 height @33, f64 duration (s) @37 (all equal the
    DOMVideoItem attributes), frame index from @76 = entries (u32 offset, u32 size, u32, u32, u8 more),
    offsets contiguous, then u32 total size + frame data (each frame starts with the H.263 PSC). Bytes @0-4, 13-28, 45-75 and the
    tail after the frames are kept raw (b[1] = 2 matches FLV's codec id for Sorenson H.263 — likely the
    codec id, unverified on other codecs)."""
    if len(b) < 96 or b[0] != 3:
        return None
    fps = struct.unpack_from("<d", b, 5)[0]
    w, h = struct.unpack_from("<II", b, 29)
    dur = struct.unpack_from("<d", b, 37)[0]
    if not (0 < fps <= 1000 and 0 < w <= 16384 and 0 < h <= 16384 and 0 <= dur < 1e7):
        return None
    p, frames, expect = 76, [], 0
    while True:
        if p + 17 > len(b) or len(frames) > 1_000_000:
            return None
        off, size, f1, f2 = struct.unpack_from("<IIII", b, p)
        more = b[p + 16]
        if off != expect or more > 1:
            return None
        frames.append({"offset_in_data": off, "size": size, "field_8": f1, "field_c": f2})
        expect = off + size
        p += 17
        if not more:
            break
    if p + 4 > len(b):
        return None
    total = struct.unpack_from("<I", b, p)[0]
    data_start = p + 4
    if total != expect or data_start + total > len(b):
        return None
    for fr in frames:
        fr["offset"] = data_start + fr["offset_in_data"]
        hdr = h263_picture_header(b[fr["offset"]:fr["offset"] + fr["size"]]) if b[1] == 2 else None
        if hdr:
            fr["h263"] = hdr
    tail = b[data_start + total:]
    return {"kind": "flash embedded video", "codec_byte": b[1], "codec": "Sorenson H.263" if b[1] == 2 else None,
            "fps": fps, "width": w, "height": h, "duration_s": dur, "frame_count": len(frames), "frames": frames,
            "index_offset": 76, "data_offset": data_start, "data_size": total,
            "raw_header": {"0-4": b[0:5].hex(), "13-28": b[13:29].hex(), "45-75": b[45:76].hex()},
            "tail": {"offset": data_start + total, "hex": tail.hex()} if tail else None}


def video_dat_to_flv(b: bytes, v: dict) -> bytes:
    """Re-wrap the frames of a decoded video .dat as an FLV stream (video-only) for the FLV converter."""
    out = bytearray(b"FLV\x01\x01" + struct.pack(">I", 9) + b"\0\0\0\0")
    for i, fr in enumerate(v["frames"]):
        key = (fr.get("h263") or {}).get("picture_type", "I (key)") == "I (key)"
        body = bytes([(1 if key else 2) << 4 | (v["codec_byte"] & 15)]) + b[fr["offset"]:fr["offset"] + fr["size"]]
        ts = round(i * 1000 / v["fps"])
        out += bytes([9]) + len(body).to_bytes(3, "big") + (ts & 0xFFFFFF).to_bytes(3, "big") + bytes([ts >> 24 & 0xFF]) + b"\0\0\0"
        out += body + struct.pack(">I", 11 + len(body))
    return bytes(out)


def _bitmap_budget_note(rep, d: dict, name: str) -> None:
    bx = d.get("budget_exceeded")
    if bx:
        bx = dict(bx)
        budget.note(rep, bx.pop("what"), bx.pop("limit"), item=name, kept="bitmap bytes raw", **bx)


def decode_bitmap_dat(b: bytes) -> dict:
    """Flash bitmap .dat (XFL bin/ and legacy Media streams) and other embedded media sniffing.

    0x0503 = 32-bit premultiplied ARGB, 0x0303 = palette (8-bit indices) — both zlib, optionally in
    u16-length chunks. Layout from JPEXS LosslessImageBinDataReader / fla-decoder, palette variant
    verified against the matching PNG in a real FLA library."""
    import zlib
    from ..imaging import stats_and_preview
    if b[:2] in (b"\x03\x05", b"\x03\x03") and len(b) >= 28:
        row, w, h = struct.unpack_from("<HHH", b, 2)
        fl, fr, ft, fb = struct.unpack_from("<iiii", b, 8)
        d = {"kind": "flash lossless bitmap " + ("ARGB32" if b[1] == 5 else "palette"), "row_bytes": row, "width": w, "height": h,
             "frame_twips": [fl, ft, fr, fb]}
        rgba = None
        if w * h > budget.MAX_DECODE_PIXELS:
            d["pixels_decoded"] = False
            d["budget_exceeded"] = {"what": "decoded bitmap pixels", "limit": budget.MAX_DECODE_PIXELS, "pixels": w * h}
            return d
        try:
            if b[1] == 5:
                d["has_alpha"] = bool(b[24] & 1)
                d["chunked"] = b[25] == 1
                raw = _chunks(b, 26)[0] if b[25] == 1 else b[26:]
                px = budget.inflate(raw, 15, max_out=w * h * 4 + 1, strict=True)
                out = bytearray(w * h * 4)
                for i in range(w * h):
                    a, r_, g, bb = px[i * 4:i * 4 + 4]
                    if 0 < a < 255:  # undo premultiplication
                        r_, g, bb = (min(255, v * 255 // a) for v in (r_, g, bb))
                    out[i * 4:i * 4 + 4] = bytes((r_, g, bb, a))
                rgba = bytes(out)
            else:
                d["has_alpha"] = bool(b[24] & 1)
                n = struct.unpack_from("<H", b, 25)[0]
                pal = [b[27 + 4 * i:31 + 4 * i] for i in range(n)]  # stored A,R,G,B
                d["palette_argb"] = ["#" + c.hex().upper() for c in pal]
                p = 27 + 4 * n
                d["chunked"] = b[p] == 1
                raw = _chunks(b, p + 1)[0] if b[p] == 1 else b[p + 1:]
                px = budget.inflate(raw, 15, max_out=max(row, w) * h + 1, strict=True)
                out = bytearray(w * h * 4)
                for y in range(h):
                    for x in range(w):
                        idx = px[y * row + x] if y * row + x < len(px) else 0
                        c = pal[idx] if idx < len(pal) else b"\0\0\0\0"
                        out[(y * w + x) * 4:(y * w + x) * 4 + 4] = bytes((c[1], c[2], c[3], c[0]))
                rgba = bytes(out)
            d["pixels_decoded"] = True
            d.update(stats_and_preview(w, h, rgba))
        except Exception as ex:
            d["pixels_decoded"] = False
            d["pixel_error"] = str(ex)
        return d
    if b[:3] == b"\xff\xd8\xff":
        return {"kind": "JPEG"} | jpeg_size(b)
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        if len(b) < 24:
            return {"kind": "PNG", "error": "truncated before IHDR dimensions"}
        w, h = struct.unpack_from(">II", b, 16)
        return {"kind": "PNG", "width": w, "height": h}
    if b[:3] in (b"FWS", b"CWS", b"ZWS") and len(b) >= 8:
        return {"kind": "SWF", "compression": {"F": "none", "C": "zlib", "Z": "lzma"}[chr(b[0])], "swf_version": b[3],
                "uncompressed_length": struct.unpack_from("<I", b, 4)[0]}
    if b[:3] == b"ID3" or b[:2] in (b"\xff\xfb", b"\xff\xfa", b"\xff\xf3"):
        return {"kind": "MP3"}
    if b[:4] == b"FLV\x01":
        return {"kind": "FLV video"}
    return {"kind": "unknown"}


def jpeg_size(b: bytes) -> dict:
    p = 2
    while p + 9 < len(b):
        if b[p] != 0xFF:
            p += 1
            continue
        m = b[p + 1]
        if m in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack_from(">HH", b, p + 5)
            return {"width": w, "height": h}
        ln = struct.unpack_from(">H", b, p + 2)[0]
        p += 2 + ln
    return {}


def flash_strings(b: bytes, min_len: int = 1) -> list[dict]:
    """Flash/MFC Unicode CStrings: FF FE FF, u8 len (FF → u16, FFFF → u32), UTF-16LE."""
    out, p = [], 0
    while True:
        p = b.find(b"\xff\xfe\xff", p)
        if p < 0 or p + 4 > len(b):
            break
        ln, q = b[p + 3], p + 4
        if ln == 0xFF:
            if q + 2 > len(b):
                break
            ln = struct.unpack_from("<H", b, q)[0]; q += 2
            if ln == 0xFFFF:
                ln = struct.unpack_from("<I", b, q)[0]; q += 4
        end = q + ln * 2
        if ln >= min_len and end <= len(b):
            out.append({"offset": p, "length": ln, "text": b[q:end].decode("utf-16le", "replace")})
            p = end
        else:
            p += 3
    return out


def ansi_strings(b: bytes, min_len: int = 3) -> list[dict]:
    """Pre-Unicode (Flash 5/MX) MFC CStrings: u8 length (FF → u16) + cp1252 bytes. Greedy scan."""
    ok = set(range(0x20, 0x7F)) | {9, 10, 13} | set(range(0xA0, 0x100))
    out, p, n = [], 0, len(b)
    while p < n - 1:
        ln, q = b[p], p + 1
        if ln == 0xFF and p + 3 <= n:
            ln, q = struct.unpack_from("<H", b, p + 1)[0], p + 3
        if ln >= min_len and q + ln <= n and all(c in ok for c in b[q:q + ln]):
            txt = b[q:q + ln].decode("cp1252", "replace")
            if any(ch.isalpha() for ch in txt):
                out.append({"offset": p, "length": ln, "text": txt, "encoding": "cp1252"})
                p = q + ln
                continue
        p += 1
    return out


def ansi_library(contents: bytes) -> dict:
    """Flash MX-style library table: CString 'Symbol N' then CString library name, then type byte (+4)."""
    lib = {}
    for m in re.finditer(rb"(?<=[\x07-\x0c])Symbol (\d+)", contents):
        p = m.end()
        ln = contents[p] if p < len(contents) else 0
        name = contents[p + 1:p + 1 + ln]
        if ln and all(32 <= c < 256 for c in name):
            e = {"name": name.decode("cp1252", "replace")}
            t = contents[p + 1 + ln + 4] if p + 5 + ln < len(contents) else None
            e["type"] = {0: "graphic", 1: "button", 2: "movieclip"}.get(t, "unknown")
            lib.setdefault(int(m.group(1)), e)
    return lib


def looks_like_script(s: str) -> bool:
    return ("\n" in s or "\r" in s or ";" in s or "(" in s) and not s.lstrip().startswith("<")


# ------------------------------------------------------------------ XFL

class XflSource:
    """Uniform access to XFL parts, from a zip or a loose folder."""

    def __init__(self, files: dict[str, bytes], entries: list[dict], warnings: list[str], kind: str):
        self.files = files
        self.entries = entries
        self.warnings = warnings
        self.kind = kind

    def get(self, name: str) -> bytes | None:
        if name in self.files:
            return self.files[name]
        low = name.lower().replace("\\", "/")
        for k, v in self.files.items():
            if k.lower() == low:
                return v
        return None


def xfl_from_zip(data: bytes) -> XflSource:
    z = ZipArchive(data)
    files, entries = {}, []
    for e in z.entries:
        info = e.info()
        if not e.is_dir:
            b = z.read(e)
            if b is None:
                info["undecoded"] = True
                files[e.name] = None
                info["raw"] = Blob(z.raw(e), e.data_offset, e.name, "compressed/encrypted bytes")
                if e.budget_hit:
                    info["budget_exceeded"] = dict(e.budget_hit)
            else:
                files[e.name] = b
        if e.warnings:
            info["warnings"] = e.warnings
        entries.append(info)
    return XflSource(files, entries, list(z.warnings), "xfl-zip")


def xfl_from_folder(folder: str) -> XflSource:
    files, entries = {}, []
    for root, dirs, fnames in os.walk(folder):
        dirs.sort()
        for fn in sorted(fnames):
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, folder).replace(os.sep, "/")
            with open(full, "rb") as f:
                files[rel] = f.read()
            entries.append({"name": rel, "size": len(files[rel])})
    return XflSource(files, entries, [], "xfl-folder")


# hostile DOMDocument.xml can list 100k+ <Include>s; each distinct one parses a symbol file
MAX_XFL_SYMBOLS = 20000


def _depth_note(rep, where: str) -> None:
    n = X.depth_hits()
    if n:
        budget.note(rep, f"XFL element nesting in {where} (deeper subtrees kept as raw_xml)", X.MAX_ELEMENT_DEPTH, subtrees=n)


def timeline_rows(tl: dict) -> tuple[list[dict], list[dict]]:
    layers, frames = [], []
    for li, l in enumerate(tl.get("layers", [])):
        if not isinstance(l, dict):
            continue
        fl = [f for f in l.get("frames", []) if isinstance(f, dict)]
        span = max((X.num(f.get("index", 0)) + X.num(f.get("duration", 1), 1) for f in fl), default=0)
        layers.append({"#": li, "name": l.get("name"), "type": l.get("layerType", "normal"), "parent": l.get("parentLayerIndex"),
                       "frames": span, "keyframes": len(fl), "visible": l.get("visible", True), "locked": l.get("locked", False),
                       "outline": l.get("outline", False), "color": l.get("color"),
                       "animation": l.get("animationType")})
        for f in fl:
            idx = X.num(f.get("index", 0))
            dur = X.num(f.get("duration", 1), 1)
            row = {"layer": l.get("name"), "frame": idx + 1, "duration": dur, "span": f"{idx + 1}-{idx + dur}" if dur > 1 else str(idx + 1)}
            if f.get("name"):
                row["label"] = f"{f['name']} ({f.get('labelType', 'name')})"
            if f.get("tweenType"):
                row["tween"] = f["tweenType"] + (f" accel={f['acceleration']}" if "acceleration" in f else "")
            if f.get("soundName"):
                row["sound"] = f"{f['soundName']} sync={f.get('soundSync', 'event')}"
            if f.get("actionscript"):
                row["script"] = " ⏎ ".join(a["script"].strip().replace("\r\n", "\n").replace("\n", " ⏎ ")[:200] for a in f["actionscript"])
            els = [e for e in f.get("elements", []) if isinstance(e, dict)]
            row["elements"] = " ; ".join(X.element_summary(e) for e in els) if els else ""
            extra = {k: v for k, v in f.items() if k not in ("type", "index", "duration", "name", "labelType", "tweenType",
                                                             "acceleration", "soundName", "soundSync", "actionscript", "elements")
                     and not isinstance(v, (dict, list))}
            if extra:
                row["other"] = ", ".join(f"{k}={v}" for k, v in extra.items())
            for k in ("tweens", "motionObjectXML", "SoundEnvelope", "children"):
                if k in f:
                    row.setdefault("other", "")
                    row["other"] = (row["other"] + f"; has {k}").lstrip("; ")
            frames.append(row)
    return layers, frames


def convert_xfl(src: XflSource, rep: Report, opts) -> None:
    data: dict = {"container": src.kind, "archive": {"entries": src.entries, "warnings": src.warnings}}
    for w in src.warnings:
        rep.warn(w)
    for ent in src.entries:
        if ent.get("budget_exceeded"):
            bh = dict(ent["budget_exceeded"])
            budget.note(rep, bh.pop("what"), bh.pop("limit"), **bh)
    raw_doc = src.get("DOMDocument.xml")
    if raw_doc is None:
        rep.errors.append({"error": "DOMDocument.xml missing — not a complete XFL document"})
        doc = {}
    else:
        doc = X.el_to_obj(parse_xml(raw_doc, rep, "DOMDocument.xml"))
        _depth_note(rep, "DOMDocument.xml")
    attrs = {k: v for k, v in doc.items() if not isinstance(v, (dict, list)) and k != "type"}
    document = {"width": attrs.get("width", DOC_DEFAULTS["width"]), "height": attrs.get("height", DOC_DEFAULTS["height"]),
                "frame_rate": attrs.get("frameRate", DOC_DEFAULTS["frameRate"]),
                "background_color": attrs.get("backgroundColor", DOC_DEFAULTS["backgroundColor"]),
                "defaults_applied": [k for k in DOC_DEFAULTS if k not in attrs], "attributes": attrs}
    data["document"] = document
    # scenes
    scenes = []
    for tl in doc.get("timelines", []) or []:
        if isinstance(tl, dict):
            scenes.append({"name": tl.get("name"), **X.timeline_stats(tl), "timeline": tl})
    data["scenes"] = scenes
    # library
    lib: dict = {"folders": doc.get("folders", []), "media": doc.get("media", []), "fonts": doc.get("fonts", []), "symbols": []}
    seen_href: dict[str, int] = {}
    incs = [i for i in (doc.get("symbols", []) or []) if isinstance(i, dict)]
    if len(incs) > MAX_XFL_SYMBOLS:
        budget.note(rep, "XFL library symbol includes (rest dropped)", MAX_XFL_SYMBOLS, includes=len(incs))
        incs = incs[:MAX_XFL_SYMBOLS]
    dups = 0
    for inc in incs:
        href = str(inc.get("href", ""))
        if href in seen_href:
            # hostile/duplicated <Include>: reference the first parse instead of re-parsing the symbol file
            dups += 1
            lib["symbols"].append({"include": inc, "duplicate_of": seen_href[href]})
            continue
        seen_href[href] = len(lib["symbols"])
        raw = src.get("LIBRARY/" + href)
        sym = {"include": inc}
        if raw is None:
            sym["error"] = f"LIBRARY/{href} missing"
            rep.warn(f"symbol file LIBRARY/{href} missing")
        else:
            try:
                item = X.el_to_obj(parse_xml(raw, rep, f"LIBRARY/{href}"))
                _depth_note(rep, f"LIBRARY/{href}")
                sym.update(item)
                if isinstance(item.get("timeline"), dict):
                    sym["stats"] = X.timeline_stats(item["timeline"])
            except ET.ParseError as e:
                sym["error"] = f"XML error: {e}"
                rep.warn(f"LIBRARY/{href}: XML error {e}")
        lib["symbols"].append(sym)
    if dups:
        rep.warn(f"{dups} duplicate library <Include> entries (same href) kept as duplicate_of references")
    data["library"] = lib
    # other document children not modelled above are kept verbatim
    known = {"timelines", "folders", "media", "fonts", "symbols"}
    data["document_other"] = {k: v for k, v in doc.items() if isinstance(v, (dict, list)) and k not in known}
    # settings & metadata
    for fname, key in (("PublishSettings.xml", "publish_settings"), ("MobileSettings.xml", "mobile_settings"),
                       ("META-INF/metadata.xml", "metadata")):
        raw = src.get(fname)
        if raw:
            try:
                data[key] = xml_to_simple(parse_xml(raw, rep, fname))
                _depth_note(rep, fname)
            except ET.ParseError as e:
                data[key] = {"xml_error": str(e)}
            data[key + "_xml"] = raw.decode("utf-8", "replace")
        elif raw is not None:
            data[key] = ""
    # scripts everywhere
    scripts = []
    for s in scenes:
        scripts += X.scripts_in(s["timeline"], f"scene {s['name']!r}")
    for sym in lib["symbols"]:
        if isinstance(sym.get("timeline"), dict):
            scripts += X.scripts_in(sym["timeline"], f"symbol {sym.get('name')!r}")
    data["scripts"] = scripts
    # remaining files: binaries & extra text
    modelled = {"DOMDocument.xml", "PublishSettings.xml", "MobileSettings.xml", "META-INF/metadata.xml"} | \
               {"LIBRARY/" + str(i.get("href", "")) for i in doc.get("symbols", []) or [] if isinstance(i, dict)}
    files = {}
    for name, b in src.files.items():
        if name in modelled or b is None:
            continue
        info: dict = {"size": len(b)}
        ext = os.path.splitext(name)[1].lower()
        if name.endswith("SymDepend.cache"):
            info["decoded"] = decode_symdepend(b)
        elif ext in (".dat", ".swf", ".png", ".jpg", ".jpeg", ".mp3", ".wav", ".flv", ".gif", ".swc"):
            info["decoded"] = decode_bitmap_dat(b)
            _bitmap_budget_note(rep, info["decoded"], name)
            vd = decode_video_dat(b) if ext == ".dat" and info["decoded"].get("kind") == "unknown" else None
            if vd:
                info["decoded"] = vd
                try:  # TODO #2: embedded video -> FLV converter child (frames re-wrapped, bytes unchanged)
                    from .containers import convert_child
                    child = convert_child(video_dat_to_flv(b, vd), name + ".flv", opts)
                    rep.children.append(child)
                    vd["flv_child_index"] = len(rep.children) - 1
                    vd["flv_child_format"] = child.format_id
                except Exception as e:
                    rep.warn(f"{name}: FLV child failed ({e})")
        if ext in (".xfl", ".as", ".xml", ".txt", ".jsfl", ".js", ".html", ".css") or name == "mimetype":
            try:
                info["text"] = b.decode("utf-8")
            except UnicodeDecodeError:
                info["data"] = Blob(b, None, name)
        else:
            info["data"] = Blob(b, None, name)
        files[name] = info
    data["files"] = files
    # media -> bin mapping
    for m in lib["media"]:
        if isinstance(m, dict):
            for k in ("bitmapDataHRef", "soundDataHRef", "videoDataHRef"):
                if m.get(k):
                    f = files.get("bin/" + str(m[k]))
                    m["_bin"] = {"file": "bin/" + str(m[k]), "present": f is not None,
                                 **({"decoded": f["decoded"]} if f and "decoded" in f else {})}
    rep.data = data
    # summary
    sym_types = Counter(str(s.get("symbolType", "graphic")) for s in lib["symbols"] if "duplicate_of" not in s)
    rep.summary = {
        "container": "XFL zip" if src.kind == "xfl-zip" else "XFL folder",
        "creator": attrs.get("creatorInfo") or attrs.get("versionInfo"), "xfl_version": attrs.get("xflVersion"),
        "stage": f"{document['width']}×{document['height']} px", "frame_rate": document["frame_rate"],
        "background": document["background_color"],
        "scenes": [f"{s['name']} ({s['frames']} frames, {s['layers']} layers)" for s in scenes],
        "library_symbols": dict(sym_types), "library_media": len(lib["media"]), "fonts": len(lib["fonts"]),
        "scripts": len(scripts), "archive_entries": len(src.entries),
    }
    rep.stats["xml_elements"] = sum(1 for _ in parse_xml(raw_doc, Report("x", "x")).iter()) if raw_doc else 0
    # markdown
    md = rep.markdown_sections
    md.append(("Document", table([{"property": k, "value": v} for k, v in attrs.items()], opts)))
    for s in scenes:
        layers, frames = timeline_rows(s["timeline"])
        md.append((f"Scene {s['name']!r} — layers", table(layers, opts)))
        md.append((f"Scene {s['name']!r} — keyframes", table(frames, opts) if frames else "_no keyframes_"))
    if lib["symbols"]:
        rows = []
        for sym in lib["symbols"]:
            st = sym.get("stats", {})
            rows.append({"name": sym.get("name"), "type": sym.get("symbolType", "graphic"), "file": sym["include"].get("href"),
                         "linkage": sym.get("linkageClassName") or sym.get("linkageIdentifier") or "",
                         "export_for_AS": sym.get("linkageExportForAS", ""), "layers": st.get("layers"), "frames": st.get("frames"),
                         "item_id": sym.get("itemID"),
                         "error": sym.get("error", "") or (f"duplicate of #{sym['duplicate_of']}" if "duplicate_of" in sym else "")})
        md.append(("Library symbols", table(rows, opts)))
        for sym in lib["symbols"]:
            if isinstance(sym.get("timeline"), dict):
                layers, frames = timeline_rows(sym["timeline"])
                md.append((f"Symbol {sym.get('name')!r} ({sym.get('symbolType', 'graphic')}) — layers", table(layers, opts)))
                md.append((f"Symbol {sym.get('name')!r} — keyframes", table(frames, opts) if frames else "_no keyframes_"))
    if lib["media"]:
        rows = []
        for m in lib["media"]:
            if not isinstance(m, dict):
                continue
            r = {k: (v if not isinstance(v, (dict, list)) else str(v)) for k, v in m.items() if k != "_bin"}
            if "_bin" in m:
                bd = m["_bin"]
                r["bin"] = bd["file"] + ("" if bd["present"] else " (MISSING)")
                if "decoded" in bd:
                    r["bin_decoded"] = ", ".join(f"{k}={v}" for k, v in bd["decoded"].items()
                                                 if not isinstance(v, (list, dict)) and k not in ("ascii_preview", "ascii_preview_note"))
            rows.append(r)
        md.append(("Library media", table(rows, opts)))
    previews = [(n, f["decoded"]) for n, f in files.items() if isinstance(f.get("decoded"), dict) and f["decoded"].get("ascii_preview")]
    if previews:
        md.append(("Bitmap previews", "\n\n".join(
            f"**{n}** — {d['width']}×{d['height']}, top colours: " + ", ".join(f"{c['rgba']} ({c['share']:.0%})" for c in d.get("top_colors", [])[:4])
            + f"\n\n```text\n{d['ascii_preview']}\n```" for n, d in previews)))
    if lib["folders"]:
        md.append(("Library folders", table([{k: v for k, v in f.items() if k != "type"} for f in lib["folders"] if isinstance(f, dict)], opts)))
    if lib["fonts"]:
        md.append(("Fonts", table([{k: v for k, v in f.items() if k != "type"} for f in lib["fonts"] if isinstance(f, dict)], opts)))
    if scripts:
        parts = []
        for s in scripts:
            hdr = f"**{s['location']}**, layer {s['layer']!r}, frame {s['frame']}" + (f", on instance {s['on_instance']!r}" if s.get("on_instance") else "")
            parts.append(hdr + "\n\n```actionscript\n" + s["script"].replace("\r\n", "\n").rstrip() + "\n```")
        md.append(("ActionScript", "\n\n".join(parts)))
    for key, title in (("publish_settings", "Publish settings"), ("mobile_settings", "Mobile settings"), ("metadata", "XMP metadata")):
        if isinstance(data.get(key), dict):
            flat = flatten_settings(data[key])
            md.append((title, table([{"key": k, "value": v} for k, v in flat.items()], opts)))
    other = data["document_other"]
    if other:
        md.append(("Other document data", "\n\n".join(f"**{k}**: `{esc(str(v))[:2000]}`" for k, v in other.items())))
    rows = []
    for e in src.entries:
        r = {k: e.get(k) for k in ("name", "method", "size", "compressed_size", "crc32", "modified") if k in e}
        f = files.get(e.get("name"))
        if f and "decoded" in f:
            r["decoded"] = ", ".join(f"{k}={v}" for k, v in f["decoded"].items() if not isinstance(v, (list, dict)))
        if e.get("warnings"):
            r["warnings"] = "; ".join(e["warnings"])
        rows.append(r)
    md.append(("Archive entries", table(rows, opts)))
    rep._md_skip_full = True


# ------------------------------------------------------------------ legacy binary FLA

STREAM_KIND = [(re.compile(r"^(Page|P) (\d+)"), "page"), (re.compile(r"^(Symbol|S) (\d+)"), "symbol"),
               (re.compile(r"^(Media|M) (\d+)"), "media"), (re.compile(r"^Contents$"), "contents")]


def stream_kind(name: str) -> tuple[str, int | None]:
    for rx, k in STREAM_KIND:
        m = rx.match(name)
        if m:
            return k, int(m.group(2)) if m.groups() and len(m.groups()) > 1 else None
    return "other", None


def _unwrap(n):
    if isinstance(n, dict) and n.get("backref") and isinstance(n.get("child"), dict):
        return n["child"]
    return n


LAYER_TYPES = {0: "normal", 1: "normal", 2: "guide", 3: "mask", 4: "masked", 5: "folder"}


def summarize_tree(node, out=None, depth=0):
    """Pull layers/frames/instances out of a decoded MFC object tree (best effort)."""
    if out is None:
        out = {"layers": [], "classes": Counter(), "instances": []}
    node = _unwrap(node)
    if isinstance(node, dict):
        cls = node.get("class")
        if cls:
            out["classes"][cls] += 1
        if cls == "CPicLayer":
            frames = [_unwrap(c) for c in node.get("children", []) if isinstance(_unwrap(c), dict) and _unwrap(c).get("class") == "CPicFrame"]
            lname = node.get("layer_name")
            if isinstance(lname, str) and any(ord(ch) < 32 or 0x7F <= ord(ch) < 0xA0 or ch == "\ufffd" for ch in lname):
                lname = None  # decoder mis-aligned (seen with Flash MX files); raw bytes remain in the stream blob
            out["layers"].append({"name": lname, "type": LAYER_TYPES.get(node.get("layer_type"), node.get("layer_type")),
                                  "locked": bool(node.get("layer_locked")), "outline": bool(node.get("layer_visible")),
                                  "color": f"#{node['layer_field_8c'] & 0xFFFFFF:06X}" if isinstance(node.get("layer_field_8c"), int) else None,
                                  "keyframes": len(frames)})
            from .fla_timeline import layer_semantics
            out.setdefault("timeline_layers", []).append(layer_semantics(node, frames, lname))
            for fi, fr in enumerate(frames):
                for c in fr.get("children", []):
                    c = _unwrap(c)
                    if not isinstance(c, dict):
                        continue
                    inst = {"layer": lname, "keyframe": fi + 1, "class": c.get("class")}
                    m = c.get("symbol_matrix") or c.get("matrix")
                    if isinstance(m, dict):
                        inst["x"], inst["y"] = m.get("tx"), m.get("ty")
                        if (m.get("a"), m.get("d")) != (1.0, 1.0) or m.get("b") or m.get("c"):
                            inst["matrix"] = [m.get(k) for k in ("a", "b", "c", "d")]
                    for k in ("media_ref", "symbol_name", "text_content", "text_font_name", "bitmap_ref"):
                        if c.get(k) not in (None, ""):
                            inst[k] = c[k]
                    if c.get("text_instance_name"):
                        inst["instance_name"] = c["text_instance_name"]
                    tf = (c.get("_tail") or {}).get("fields") or {}
                    if tf.get("instance_name"):
                        inst["instance_name"] = tf["instance_name"]
                    if tf.get("component_params"):
                        inst["component_params"] = {q["name"]: q.get("value") for q in tf["component_params"]}
                    if tf.get("button_actions"):
                        inst["button_actions"] = tf["button_actions"]
                    sh = c.get("shape")
                    if isinstance(sh, dict) and sh.get("byte_edges"):
                        inst["edges"] = len(sh["byte_edges"])
                        inst["fills"] = len(sh.get("fills", []))
                        inst["lines"] = len(sh.get("lines", []))
                    out["instances"].append(inst)
        for v in node.values():
            if isinstance(v, (dict, list)):
                summarize_tree(v, out, depth + 1)
    elif isinstance(node, list):
        for v in node:
            summarize_tree(v, out, depth + 1)
    return out


def convert_cfb_fla(data: bytes, rep: Report, opts) -> None:
    from ..vendor.fla_decoder import decoder, extract_all

    cf = open_cfb(data)
    for w in cf.warnings:
        rep.warn("CFB: " + w)
    streams = []
    all_scripts = []
    for e in cf.walk():
        if e.type != 2:
            continue
        b = cf.read(e)
        kind, num = stream_kind(e.name)
        s: dict = {"name": "/".join(e.path), "kind": kind, "number": num, "size": len(b)}
        m = re.match(r"^(?:P|S|M) \d+ (\d+)$", e.name)
        if m:
            import datetime as _dt
            s["name_timestamp"] = _dt.datetime.fromtimestamp(int(m.group(1)), _dt.timezone.utc).isoformat().replace("+00:00", "Z")
        if kind in ("page", "symbol") and b:
            try:
                dec = decoder.decode_symbol_stream(b)
                s["root_class"] = dec["root_class"]
                s["consumed_bytes"] = dec["consumed_bytes"]
                s["tree"] = dec["body"]
                if dec.get("recovered_shapes"):
                    s["recovered_shapes"] = dec["recovered_shapes"]
                if dec["consumed_bytes"] < len(b):
                    s["unconsumed_tail"] = Blob(b[dec["consumed_bytes"]:], dec["consumed_bytes"], s["name"], "bytes after the decoded object tree")
                summ = summarize_tree(dec["body"])
                s["layers"] = summ["layers"]
                s["instances"] = summ["instances"]
                s["classes"] = dict(summ["classes"])
                if summ.get("timeline_layers"):
                    s["timeline"] = summ["timeline_layers"]
                from .fla_timeline import object_end_checks
                chk = object_end_checks(dec["body"], b, dec["class_map"])
                s["object_end_check"] = {
                    "objects": chk["objects"], "frames": len(chk["frames"]),
                    "frames_exact": sum(f["exact"] for f in chk["frames"]),
                    "objects_not_ending_at_tag": chk["bad_ends"],
                    "root_ends_at_stream_end": chk["root_ends_at_stream_end"],
                    # byte ranges inside objects whose layout is not established (skipped by the
                    # decoder; the bytes are in the stream's raw blob at these offsets)
                    "undecoded_ranges": [r for r in chk["resyncs"] if r["length"] > 0],
                    # CPicSprite/CPicButton/CPicSwf tails: every byte is an item (decoded UTF-16 string or
                    # raw run with offset), see each object's `_tail`
                    "tails": chk["tails"], "tail_string_bytes": chk["tail_string_bytes"],
                    "tail_raw_bytes": chk["tail_raw_bytes"]}
            except Exception as ex:
                s["decode_error"] = f"{type(ex).__name__}: {ex}"
                rep.warn(f"{s['name']}: object tree decode failed ({ex}); raw bytes kept")
        if kind == "media":
            s["decoded"] = decode_bitmap_dat(b) if b else {"kind": "empty"}
            _bitmap_budget_note(rep, s["decoded"], s["name"])
            if s["decoded"]["kind"] == "unknown" and b:
                s["decoded"]["kind"] = "raw (PCM sound or Flash lossless variant)"
        strs = flash_strings(b)
        if not strs and b:
            strs = ansi_strings(b)
        if strs:
            s["strings"] = strs
            for st in strs:
                if kind in ("page", "symbol") and looks_like_script(st["text"]) and len(st["text"]) > 3:
                    all_scripts.append({"stream": s["name"], "offset": st["offset"], "script": st["text"]})
        s["raw"] = Blob(b, None, s["name"])
        streams.append(s)
    # document-level facts via fla-decoder's Contents heuristics
    try:
        contents_info = extract_all.extract_all(None, ole=cf)
    except Exception as ex:
        contents_info = {"error": f"{type(ex).__name__}: {ex}"}
        rep.warn(f"Contents analysis failed: {ex}")
    if not contents_info.get("library"):
        cs = next((s for s in streams if s["kind"] == "contents"), None)
        if cs:
            al = ansi_library(cs["raw"].data)
            if al:
                contents_info["library"] = al
                contents_info["library_source"] = "a2t ANSI (Flash 5/MX) scan"
    ps = contents_info.get("publish_settings", {})
    _attach_sounds(streams, rep, opts)
    # summary-information property sets
    props = {}
    from ..cfb import SUMMARY_NAMES, read_property_set
    for s in streams:
        if s["name"].lstrip("\x05").endswith("SummaryInformation"):
            ps_ = read_property_set(s["raw"].data)
            props[s["name"].lstrip("\x05")] = ps_
    scenes = [{"stream": s["name"], "number": s["number"], "layers": len(s.get("timeline") or []),
               "frame_count": max([l["frame_count"] for l in s.get("timeline") or []] or [0])}
              for s in sorted((x for x in streams if x["kind"] == "page"), key=lambda x: x["number"] or 0)]
    data_out = {"container": "cfb", "cfb": {"header": cf.header, "entries": [e.to_json() for e in cf.entries], "warnings": cf.warnings},
                "document": {k: contents_info.get(k) for k in ("frame_rate", "background_color") if k in contents_info},
                "contents_analysis": contents_info, "streams": streams, "scripts": all_scripts, "scenes": scenes}
    if props:
        data_out["property_sets"] = props
    w = ps.get("stage_width")
    h = ps.get("stage_height")
    if w:
        data_out["document"]["width"] = w
    if h:
        data_out["document"]["height"] = h
    rep.data = data_out
    kinds = Counter(s["kind"] for s in streams)
    flash_ver = None
    if ps.get("Vector::Version"):
        flash_ver = f"Flash Player {ps['Vector::Version']}, ActionScript {ps.get('Vector::ActionScriptVersion', '?')}"
    if ps.get("PublishProfileProperties::name"):
        flash_ver = f"{flash_ver} (profile {ps['PublishProfileProperties::name']!r})" if flash_ver else ps["PublishProfileProperties::name"]
    rep.summary = {"container": "legacy binary FLA (OLE2 compound file)", "streams": dict(kinds),
                   "stage": f"{w}×{h} px" if w and h else "unknown (not found in publish settings)",
                   "frame_rate": contents_info.get("frame_rate"), "background": contents_info.get("background_color"),
                   "library_symbols": len(contents_info.get("library", {}) or {}),
                   "publish_settings": len(ps), "flash_player_target": flash_ver,
                   "scripts_found": len(all_scripts),
                   "decoded_bytes": f"{sum(s.get('consumed_bytes', 0) for s in streams)} of {sum(s['size'] for s in streams if s['kind'] in ('page', 'symbol'))} page/symbol bytes"}
    md = rep.markdown_sections
    md.append(("Compound file streams", table([{k: s.get(k) for k in ("name", "kind", "size", "root_class", "consumed_bytes", "name_timestamp", "decode_error") if s.get(k) is not None}
                                              for s in streams], opts)))
    lib = contents_info.get("library") or {}
    if lib:
        md.append(("Library (from Contents)", table([{"symbol_stream": k, **v} for k, v in lib.items()], opts)))
    if contents_info.get("folders"):
        md.append(("Library folders", "\n".join(f"- {esc(f)}" for f in contents_info["folders"])))
    for s in streams:
        if s.get("layers") or s.get("classes"):
            parts = []
            if s.get("layers"):
                parts.append(table(s["layers"], opts))
            if s.get("instances"):
                libnames = contents_info.get("library") or {}
                rows = []
                for i in s["instances"]:
                    r = dict(i)
                    if isinstance(r.get("component_params"), dict):
                        r["component_params"] = ", ".join(f"{k}={v}" for k, v in r["component_params"].items())
                    if "media_ref" in r and r["media_ref"] in libnames:
                        r["library_item"] = libnames[r["media_ref"]].get("name")
                    rows.append(r)
                parts.append("Placed objects per keyframe:\n\n" + table(rows, opts))
            if s.get("classes"):
                parts.append("Object classes: " + ", ".join(f"{k}×{v}" for k, v in s["classes"].items()))
            short = [st for st in s.get("strings", []) if not looks_like_script(st["text"]) and len(st["text"]) < 120]
            if short:
                parts.append("Strings: " + ", ".join(f"`{esc(st['text'])}`@{st['offset']}" for st in short[:300]))
            md.append((f"{s['name']} ({s['kind']})", "\n\n".join(parts)))
        if s["kind"] == "media":
            dd = s["decoded"]
            txt = ", ".join(f"{k}={v}" for k, v in dd.items() if not isinstance(v, (list, dict)) and k not in ("ascii_preview", "ascii_preview_note")) + f", {s['size']} bytes"
            if dd.get("ascii_preview"):
                txt += f"\n\n```text\n{dd['ascii_preview']}\n```"
            md.append((f"{s['name']} (media)", txt))
    if all_scripts:
        md.append(("ActionScript and long strings", "\n\n".join(
            f"**{x['stream']}** @ offset {x['offset']}\n\n```actionscript\n{x['script'].replace(chr(13) + chr(10), chr(10)).rstrip()}\n```" for x in all_scripts)))
    if ps:
        md.append(("Publish settings", table([{"key": k, "value": v} for k, v in sorted(ps.items())], opts)))
    for name, p in props.items():
        rows = []
        for sec in p.get("sections", []):
            for pid, v in sec["properties"].items():
                rows.append({"section": sec["fmtid"], "id": pid, "name": SUMMARY_NAMES.get(pid, "") if name == "SummaryInformation" else "", "value": v})
        md.append((name, table(rows, opts)))
    md.append(("Compound file header", table([{"field": k, "value": v} for k, v in cf.header.items()], opts)))
    rep._md_skip_full = True


def _attach_sounds(streams, rep, opts) -> None:
    """CMediaSound records (Contents) + Media N streams -> sound info; WAV/MP3 child reports."""
    from .fla_timeline import describe_sound, sound_records, wav_bytes
    from .containers import convert_child
    cs = next((s for s in streams if s["kind"] == "contents"), None)
    if not cs:
        return
    recs = [r for r in sound_records(cs["raw"].data) if "error" not in r]
    media = {f"Media {s['number']}": s for s in streams if s["kind"] == "media" and s["name"].split("/")[-1].startswith("Media ")}
    for rec in recs:
        s = media.get(rec.get("media_label"))
        if not s or "sound" in s:
            continue
        b = s["raw"].data
        info = describe_sound(rec, b)
        s["sound"] = info
        s["decoded"] = {"kind": f"sound ({info['encoding']})", **{k: v for k, v in info.items() if not isinstance(v, (dict, list))}}
        try:
            if info["encoding"] == "mp3":
                child = convert_child(b, f"{s['name']}.mp3", opts)
            elif info.get("sample_rate") and info.get("channels"):
                child = convert_child(wav_bytes(b, info["sample_rate"], info["channels"], info["bits_per_sample"]), f"{s['name']}.wav", opts)
            else:
                continue
            rep.children.append(child)
            info["child_index"] = len(rep.children) - 1
            info["child_format"] = child.format_id
        except Exception as e:
            rep.warn(f"{s['name']}: sound child failed ({e})")


# ------------------------------------------------------------------ converter

@register
class FlaConverter:
    id = "fla"
    name = "Adobe Flash/Animate document (FLA/XFL)"
    extensions = (".fla", ".xfl")
    description = "XFL zip/folder (DOM, library, scripts, shapes, settings) and legacy OLE2 binary FLA (streams, object trees, scripts)."

    def sniff(self, head, path):
        ext = os.path.splitext(path)[1].lower()
        if head[:2] == b"PK" and (b"DOMDocument.xml" in head or b"PublishSettings.xml" in head or (b"LIBRARY/" in head and ext == ".fla")):
            return 1.0
        if head[:8] == OLE_MAGIC and (ext == ".fla" or "C\x00o\x00n\x00t\x00e\x00n\x00t\x00s".encode() in head[:65536]
                                      and b"P\x00a\x00g\x00e\x00" in head):
            return 0.95
        if ext == ".xfl" or head.startswith(b"PROXY-CS5"):
            return 0.9
        if head.lstrip().startswith(b"<DOMDocument") or head.lstrip().startswith(b"<DOMSymbolItem"):
            return 0.95
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        if data[:8] == OLE_MAGIC:
            try:
                convert_cfb_fla(data, rep, opts)
            except CFBError as e:
                rep.errors.append({"error": f"compound file unreadable: {e}"})
                rep.data = {"raw": Blob(data, 0, "whole file")}
            return rep
        if data[:2] == b"PK":
            convert_xfl(xfl_from_zip(data), rep, opts)
            return rep
        folder = path if os.path.isdir(path) else os.path.dirname(os.path.abspath(path))
        if os.path.exists(os.path.join(folder, "DOMDocument.xml")):
            convert_xfl(xfl_from_folder(folder), rep, opts)
            return rep
        s = data.lstrip()
        if s.startswith(b"<DOMDocument"):
            convert_xfl(XflSource({"DOMDocument.xml": data}, [{"name": "DOMDocument.xml", "size": len(data)}], [], "xfl-folder"), rep, opts)
            rep.warn("standalone DOMDocument.xml: library symbol files not available")
            return rep
        if s.startswith(b"<DOMSymbolItem"):
            item = X.el_to_obj(parse_xml(data))
            _depth_note(rep, "symbol XML")
            rep.data = {"container": "xfl-symbol", "symbol": item}
            rep.summary = {"symbol": item.get("name"), "type": item.get("symbolType", "graphic"),
                           **(X.timeline_stats(item["timeline"]) if isinstance(item.get("timeline"), dict) else {})}
            if isinstance(item.get("timeline"), dict):
                layers, frames = timeline_rows(item["timeline"])
                rep.markdown_sections += [("Layers", table(layers, opts)), ("Keyframes", table(frames, opts))]
            return rep
        rep.errors.append({"error": "not an XFL zip, XFL folder or OLE2 binary FLA"})
        rep.data = {"raw": Blob(data, 0, "whole file")}
        return rep
