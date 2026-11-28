"""Containers and common media: ZIP, gzip/bzip2/xz, tar, generic OLE2, PNG, GIF, JPEG, RIFF (WAV/AVI/WEBP).

Archives produce one child report per member (recursively, depth-limited), so a zip of
MIDI files becomes a zip report with fully decoded MIDI children. Images get chunk/segment
listings, metadata, decoded pixels where feasible (PNG, GIF) with colour stats and an ASCII
preview; WAV gets format, duration and per-channel peak/RMS. Everything else is kept raw.
"""
from __future__ import annotations

import bz2
import contextvars
import lzma
import math
import os
import struct
import zlib

from .. import budget
from ..core import Blob, Report
from ..imaging import stats_and_preview
from ..markdown import esc, table
from ..registry import convert_bytes, register

_DEPTH = contextvars.ContextVar("a2t_depth", default=0)
MAX_DEPTH = 6
MAX_MEMBERS = 5000


def convert_child(data: bytes, name: str, opts) -> Report:
    d = _DEPTH.get()
    if d >= MAX_DEPTH:
        r = Report("generic", "Generic file (nesting limit reached)")
        r.data = {"raw": Blob(data, 0, name)}
        r.source = {"path": name, "size": len(data)}
        r.warn(f"nesting depth {MAX_DEPTH} reached; member kept raw")
        return r
    if not budget.take_child():
        r = Report("generic", "Generic file (child budget spent)")
        r.data = {"raw": Blob(data, 0, name)}
        r.source = {"path": name, "size": len(data)}
        budget.note(r, "nested child reports per conversion", budget.MAX_CHILD_REPORTS, kept="raw bytes")
        return r
    tok = _DEPTH.set(d + 1)
    try:
        return convert_bytes(data, name, opts)
    finally:
        _DEPTH.reset(tok)


# ------------------------------------------------------------------ archives

@register
class ZipConverter:
    id = "zip"
    name = "ZIP archive"
    extensions = (".zip", ".jar", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".whl", ".nupkg", ".vsix")
    description = "Every entry with metadata (method, sizes, CRC, times) and a fully converted child report per file."

    def sniff(self, head, path):
        if head[:4] in (b"PK\x03\x04", b"PK\x05\x06") or head[:8] in (b"PK\x07\x08PK\x03\x04", b"PK00PK\x03\x04"):
            return 0.9  # (a spanning marker first: split archive that fit in one part, or the first part)
        if path and path.lower().endswith(".zip") and os.path.isfile(os.path.splitext(path)[0] + ".z01"):
            return 0.9  # last part of a split archive: starts mid-data
        if self.part_of_set(path):
            return 0.7  # a later piece of a split set (no signature of its own)
        return 0.0

    @staticmethod
    def part_of_set(path):
        """``name.zNN`` next to ``name.zip`` (Info-ZIP split) or ``name.NNN`` (N > 1) next to a ``name.001`` that starts
        with a local header (7-Zip raw split) -> (kind, file to open for the whole archive, part number) or None."""
        import re
        if not path or "!/" in path:
            return None
        m = re.search(r"\.[zZ](\d{2,})$", path)
        if m:
            stem = path[:m.start()]
            target = next((stem + e for e in (".zip", ".ZIP") if os.path.isfile(stem + e)), None)
            return ("split", target, int(m.group(1))) if target and int(m.group(1)) >= 1 else None
        m = re.search(r"\.(\d{3,})$", path)
        if m and int(m.group(1)) > 1:
            first = f"{path[:m.start()]}.{1:0{len(m.group(1))}d}"
            try:
                with open(first, "rb") as f:
                    if f.read(4) == b"PK\x03\x04":
                        return ("raw", first, int(m.group(1)))
            except OSError:
                return None
        return None

    @staticmethod
    def split_parts(data, path):
        """Split / spanned ZIP opened at its last part (name.zip, end record with a disk number > 0): the earlier parts
        name.z01 .. name.zNN from the same directory -> (joined bytes, part starts, part list) or None."""
        i = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
        if i < 0 or i + 22 > len(data) or not path or not os.path.isfile(path):
            return None
        disk = struct.unpack_from("<H", data, i + 4)[0]
        if disk == 0 or disk == 0xFFFF:
            return None
        base = os.path.splitext(path)[0]
        parts, starts, chunks, pos = [], [], [], 0
        for k in range(1, disk + 1):
            cand = [base + ext for ext in (f".z{k:02d}", f".Z{k:02d}", f".z{k}")]
            fn = next((c for c in cand if os.path.isfile(c)), None)
            size = os.path.getsize(fn) if fn else 0
            if fn is None or pos + size > budget.inflate_cap():
                parts.append({"name": os.path.basename(cand[0]), "missing": fn is None} if fn is None else
                             {"name": os.path.basename(fn), "size": size, "not_read": "over the decompression budget"})
                starts.append(None)  # entries in this part are not found
                continue
            with open(fn, "rb") as f:
                b = f.read()
            parts.append({"name": os.path.basename(fn), "size": len(b)})
            starts.append(pos)
            chunks.append(b)
            pos += len(b)
        if not chunks:
            return None  # no earlier part next to it (or a writer that fills in a bogus disk number): read as is
        parts.append({"name": os.path.basename(path) + " (this file)", "size": len(data)})
        starts.append(pos)
        chunks.append(data)
        return b"".join(chunks), starts, parts

    @staticmethod
    def raw_split_parts(data, path):
        """7-Zip-style raw split (name.zip.001, .002, ...: one archive cut into pieces) opened at the first piece, which
        has no end record: the following pieces from the same directory -> (joined bytes, part list) or None."""
        import re
        m = re.search(r"\.(0*1)$", path or "")
        if not m or "!/" in path or not os.path.isfile(path) or data.rfind(b"PK\x05\x06", max(0, len(data) - 65557)) >= 0:
            return None
        width, stem = len(m.group(1)), path[:m.start()]
        chunks, parts, total, k = [data], [{"name": os.path.basename(path) + " (this file)", "size": len(data)}], len(data), 2
        while True:
            fn = f"{stem}.{k:0{width}d}"
            if not os.path.isfile(fn) or k > 9999:
                break
            size = os.path.getsize(fn)
            if total + size > budget.inflate_cap():
                parts.append({"name": os.path.basename(fn), "size": size, "not_read": "over the decompression budget"})
                break
            with open(fn, "rb") as f:
                chunks.append(f.read())
            parts.append({"name": os.path.basename(fn), "size": len(chunks[-1])})
            total += len(chunks[-1])
            k += 1
        return (b"".join(chunks), parts) if len(chunks) > 1 else None

    def _part_report(self, data, path, kind, target, num):
        """A later piece of a split set: where it belongs and which entries' bytes it holds; its bytes stay raw."""
        from ..zipread import ZipArchive
        rep = Report(self.id, "ZIP archive (split part)")
        with open(target, "rb") as f:
            tdata = f.read(budget.inflate_cap() + 1)
        joined = self.split_parts(tdata, target) if kind == "split" else self.raw_split_parts(tdata, target)
        me = os.path.basename(path)
        rep.summary = {"kind": "ZIP split part", "part": num, "whole_archive_in": os.path.basename(target)}
        rep.data = {"note": f"piece {num} of a split ZIP; the whole archive (every entry converted) is in the report of "
                            f"{os.path.basename(target)}", "raw": Blob(data, 0, me)}
        if not joined:
            rep.warn(f"could not join the set from {os.path.basename(target)}; this piece is kept raw")
            return rep
        if kind == "split":
            jdata, starts, parts = joined
            z = ZipArchive(jdata, disk_starts=starts)
        else:
            jdata, parts = joined
            starts, pos = [], 0
            for p in parts:
                starts.append(pos if "not_read" not in p else None)
                pos += p.get("size", 0) if "not_read" not in p else 0
            z = ZipArchive(jdata)
        names = [p["name"].replace(" (this file)", "") for p in parts]
        idx = next((i for i, n in enumerate(names) if n == me), None)
        for p in parts:
            p["name"] = p["name"].replace(" (this file)", "")
            if p["name"] == me:
                p["name"] += " (this file)"
        rep.summary.update({"part": (idx + 1) if idx is not None else num, "parts": len(parts)})
        rep.data["parts"] = parts
        if idx is None or starts[idx] is None:
            rep.warn("this piece was not part of the joined set (missing or over budget)")
            return rep
        lo = starts[idx]
        hi = lo + len(data)
        inside = []
        for e in z.entries[:MAX_MEMBERS]:
            z.raw(e)
            a = e.local_offset
            b = (e.data_offset or a) + max(e.csize, 0)
            if a < hi and b > lo:
                inside.append({"name": e.name, "starts_in_this_part": lo <= a < hi,
                               "offset_in_part": max(a, lo) - lo, "bytes_in_part": min(b, hi) - max(a, lo),
                               "compressed_size": e.csize, "size": e.usize})
        rep.summary["entries_touching_part"] = len(inside)
        rep.data["entries"] = inside
        return rep

    def convert(self, data, path, opts) -> Report:
        from ..zipread import ZipArchive
        part = self.part_of_set(path)
        opened_from = None
        if part and (part[0] == "raw" or part[2] > 1 or data[:4] not in (b"PK\x07\x08", b"PK00", b"PK\x03\x04")):
            return self._part_report(data, path, *part)
        split = None
        if part:  # name.z01: open the whole set through name.zip
            with open(part[1], "rb") as f:
                split = self.split_parts(f.read(budget.inflate_cap() + 1), part[1])
            if split:
                opened_from = os.path.basename(path)
                for p in split[2]:
                    p["name"] = p["name"].replace(" (this file)", "")
                    if p["name"] == opened_from:
                        p["name"] += " (this file)"
        rep = Report(self.id, self.name)
        split = split or self.split_parts(data, path)
        raw_split = None if split else self.raw_split_parts(data, path)
        if raw_split:
            data, rparts = raw_split
            split = (data, None, rparts)
        parts = None
        if split:
            data, starts, parts = split
            z = ZipArchive(data, disk_starts=starts) if starts else ZipArchive(data)
            missing = [p["name"] for p in parts if p.get("missing")]
            if missing:
                rep.warn(f"split ZIP: part(s) {', '.join(missing)} not found next to the last part; their entries are not read")
        else:
            z = ZipArchive(data)
        for w in z.warnings:
            rep.warn(w)
        pws = tuple(p for p in (getattr(opts, "passwords", ()) or ()) if p)
        entries = []
        by_local: dict = {}  # local header offset -> first entry using it (overlapping entries = zip-bomb pattern)
        overlaps = 0
        for i, e in enumerate(z.entries[:MAX_MEMBERS]):
            info = e.info()
            first = by_local.setdefault(e.local_offset, i) if not e.is_dir else i
            if not e.is_dir and first != i:
                overlaps += 1
                info["same_data_as_entry"] = first
                if "child" in entries[first]:
                    info["child"] = entries[first]["child"]
                    info["detected"] = entries[first].get("detected")
                entries.append(info)
                continue
            if not e.is_dir:
                b = z.read(e, passwords=pws)
                info = e.info()
                if b is None:
                    info["raw"] = Blob(z.raw(e), e.data_offset, e.name,
                                       "decompression budget exceeded" if e.budget_hit else
                                       "encrypted, not decrypted" if e.encrypted and e.password != "ok" else "could not decompress")
                    if e.budget_hit:
                        bh = dict(e.budget_hit)
                        budget.note(rep, bh.pop("what"), bh.pop("limit"), **bh)
                else:
                    child = convert_child(b, f"{path}!/{e.name}", opts)
                    info["child"] = len(rep.children)
                    info["detected"] = child.format_id
                    rep.children.append(child)
            if e.warnings:
                info["warnings"] = e.warnings
                for w in e.warnings:
                    rep.warn(f"{e.name}: {w}")
            entries.append(info)
        if overlaps:
            rep.warn(f"{overlaps} central-directory entries point at the local data of an earlier entry (overlapping entries, "
                     "a zip-bomb pattern); their data is shown once, at the first entry")
        if len(z.entries) > MAX_MEMBERS:
            rep.warn(f"only the first {MAX_MEMBERS} of {len(z.entries)} entries were expanded")
        kind = "ZIP"
        names = {e.name for e in z.entries}
        if "[Content_Types].xml" in names:
            kind = "Office Open XML (" + ("Word" if any(n.startswith("word/") for n in names) else "Excel" if any(n.startswith("xl/") for n in names)
                                         else "PowerPoint" if any(n.startswith("ppt/") for n in names) else "?") + ")"
        elif "META-INF/MANIFEST.MF" in names:
            kind = "Java archive (JAR/APK)" if "AndroidManifest.xml" not in names else "Android package (APK)"
        elif "mimetype" in names:
            mt = z.read(z.get("mimetype")) or b""
            kind = f"OpenDocument/EPUB ({mt.decode('ascii', 'replace').strip()})"
        rep.data = {"archive_comment": z.comment, "entries": entries}
        if parts:
            rep.data["parts"] = parts
        if opened_from:
            rep.data["opened_from_part"] = opened_from
        rep.summary = {"kind": kind, "entries": len(z.entries), "files": sum(1 for e in z.entries if not e.is_dir),
                       "uncompressed_bytes": sum(e.usize for e in z.entries), "compressed_bytes": sum(e.csize for e in z.entries)}
        if parts:
            rep.summary["split_parts"] = len(parts)
        enc = [e for e in z.entries[:MAX_MEMBERS] if e.encrypted and not e.is_dir]
        if enc:
            states = {e.password for e in enc if e.password}
            rep.summary["encrypted_entries"] = len(enc)
            rep.summary["encryption"] = sorted({e.encryption for e in enc if e.encryption})
            rep.summary["password"] = ("ok" if states == {"ok"} else "partly ok" if "ok" in states else
                                       "wrong" if "wrong" in states else "not given" if states else None)
        rows = [{k: e.get(k) for k in ("name", "method", "size", "compressed_size", "crc32", "modified", "encryption", "password", "detected") if k in e} for e in entries]
        rep.markdown_sections.append(("Entries", table(rows, opts)))
        rep._md_skip_full = True
        return rep


GZ_OS = {0: "FAT", 1: "Amiga", 2: "VMS", 3: "Unix", 4: "VM/CMS", 5: "Atari TOS", 6: "HPFS", 7: "Macintosh", 8: "Z-System",
         9: "CP/M", 10: "TOPS-20", 11: "NTFS", 12: "QDOS", 13: "Acorn RISCOS", 255: "unknown"}


@register
class CompressedConverter:
    id = "compressed"
    name = "Compressed stream (gzip / bzip2 / xz / lzma / zstd / brotli / lz4 frame + legacy / zlib)"
    extensions = (".gz", ".tgz", ".bz2", ".xz", ".lzma", ".z", ".zst", ".tzst", ".zstd", ".br", ".tlz4")
    description = "Header fields (gzip: name, mtime, OS, comment, extra), every member, decompressed child report."

    def sniff(self, head, path):
        if head[:2] == b"\x1f\x8b" or head[:3] == b"BZh" or head[:6] == b"\xfd7zXZ\x00":
            return 0.9
        if head[:4] == b"\x28\xb5\x2f\xfd" and not path.lower().endswith((".blend", ".blend1")):
            return 0.85
        if head[:4] == b"\x04\x22\x4d\x18":
            return 0.9
        if head[:4] == b"\x02\x21\x4c\x18" and len(head) >= 8:  # LZ4 legacy frame: first block size must be plausible
            sz = struct.unpack_from("<I", head, 4)[0]
            return 0.85 if 0 < sz <= (8 << 20) + (8 << 20) // 255 + 16 else 0.0
        if head[:1] == b"\x5d" and path.lower().endswith(".lzma"):
            return 0.7
        if path.lower().endswith(".br"):  # Brotli has no magic: try the first bytes
            from .. import brotli as _b
            try:
                _b.decompress(head, max_output=4096)
                return 0.8
            except _b.BrotliBudgetError:
                return 0.8
            except _b.BrotliError as e:
                return 0.6 if len(head) >= 65536 and "truncated" in str(e) else 0.4
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        base = os.path.basename(path)
        inner = base.rsplit(".", 1)[0] if "." in base else base + ".out"
        if base.lower().endswith(".tgz"):
            inner = base[:-4] + ".tar"
        elif base.lower().endswith(".tzst"):
            inner = base[:-5] + ".tar"
        is_br = (base.lower().endswith(".br") and data[:2] != b"\x1f\x8b" and data[:3] != b"BZh"
                 and data[:6] != b"\xfd7zXZ\x00" and data[:4] != b"\x28\xb5\x2f\xfd")
        if is_br:
            from .. import brotli as _b
            try:
                payload = budget.decompress_brotli(data)
            except _b.BrotliError as ex:
                rep.errors.append({"error": f"brotli decompression failed: {ex}"})
                rep.data = {"container": "brotli", "raw": Blob(data, 0, "undecodable Brotli stream")}
                return rep
            rep.data = {"container": "brotli"}
            try:
                rep.data["window_bits"] = _b.window_bits(data)
            except _b.BrotliError:
                pass
            if payload.truncated:
                budget.note(rep, "decompressed bytes per stream / per conversion", payload.cap, inflated=len(payload),
                            kept="partial payload converted; whole compressed stream kept raw")
                rep.data["truncated"] = True
                rep.data["raw"] = Blob(data, 0, "brotli stream (not fully decompressed: budget)")
            elif payload.unused_data:
                rep.warn(f"{len(payload.unused_data)} byte(s) after the end of the Brotli stream")
                rep.unparsed.append(Blob(payload.unused_data, len(data) - len(payload.unused_data), "bytes after the Brotli stream"))
            payload = bytes(payload)
        elif data[:4] == b"\x04\x22\x4d\x18":
            from .. import lz4frame
            if base.lower().endswith(".tlz4"):
                inner = base[:-5] + ".tar"
            cap = budget.inflate_cap()
            try:
                payload, frames, used, trunc = lz4frame.decompress(data, max_out=cap)
            except (lz4frame.Lz4FrameError, struct.error, IndexError) as ex:
                rep.errors.append({"error": f"lz4 frame decompression failed: {ex}"})
                rep.data = {"container": "lz4", "raw": Blob(data, 0, "undecodable LZ4 frame")}
                return rep
            budget.charge(len(payload))
            rep.data = {"container": "lz4", "frames": frames}
            if trunc:
                budget.note(rep, "decompressed bytes per stream / per conversion", cap, inflated=len(payload),
                            kept="partial payload converted; whole compressed stream kept raw")
                rep.data["truncated"] = True
                rep.data["raw"] = Blob(data, 0, "lz4 stream (not fully decompressed: budget)")
            elif used < len(data):
                rep.warn(f"{len(data) - used} byte(s) after the last LZ4 frame")
                rep.unparsed.append(Blob(data[used:], used, "bytes after the LZ4 frames"))
            for f in frames:
                if f.get("content_checksum_ok") is False:
                    rep.warn(f"LZ4 frame at {f['offset']}: content checksum mismatch")
        elif data[:4] == b"\x02\x21\x4c\x18":
            from .. import lz4frame
            if base.lower().endswith(".tlz4"):
                inner = base[:-5] + ".tar"
            cap = budget.inflate_cap()
            try:
                payload, info, used, trunc = lz4frame.decompress_legacy(data, max_out=cap)
            except (lz4frame.Lz4FrameError, struct.error, IndexError) as ex:
                rep.errors.append({"error": f"lz4 legacy frame decompression failed: {ex}"})
                rep.data = {"container": "lz4-legacy", "raw": Blob(data, 0, "undecodable LZ4 legacy frame")}
                return rep
            budget.charge(len(payload))
            rep.data = {"container": "lz4-legacy", "frames": [info]}
            if trunc:
                budget.note(rep, "decompressed bytes per stream / per conversion", cap, inflated=len(payload),
                            kept="partial payload converted; whole compressed stream kept raw")
                rep.data["truncated"] = True
                rep.data["raw"] = Blob(data, 0, "lz4 legacy stream (not fully decompressed: budget)")
            elif used < len(data):
                tail = data[used:]
                if len(tail) == 4:  # Linux kernel images append the uncompressed size
                    rep.data["trailing_size_word"] = struct.unpack("<I", tail)[0]
                    if rep.data["trailing_size_word"] != len(payload):
                        rep.warn(f"trailing size word {rep.data['trailing_size_word']} != decoded {len(payload)} bytes")
                else:
                    rep.warn(f"{len(tail)} byte(s) after the LZ4 legacy stream")
                    rep.unparsed.append(Blob(tail, used, "bytes after the LZ4 legacy stream"))
            if len(info.get("short_blocks", [])) > info["frames"]:
                rep.warn(f"LZ4 legacy: {len(info['short_blocks'])} blocks shorter than 8 MiB (expected only the last "
                         f"of each frame)")
        elif data[:2] == b"\x1f\x8b":
            members, out, pos = [], bytearray(), 0
            while pos < len(data) and data[pos:pos + 2] == b"\x1f\x8b":
                h = {"offset": pos}
                try:
                    cm, flg = data[pos + 2], data[pos + 3]
                    mtime = struct.unpack_from("<I", data, pos + 4)[0]
                    h.update(method="deflate" if cm == 8 else cm, flags=flg, mtime=mtime or None,
                             mtime_utc=__import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime(mtime)) if mtime else None, extra_flags=data[pos + 8], os=GZ_OS.get(data[pos + 9], data[pos + 9]))
                    p = pos + 10
                    if flg & 4:
                        xl = struct.unpack_from("<H", data, p)[0]
                        h["extra_hex"] = data[p + 2:p + 2 + xl].hex()
                        p += 2 + xl
                    if flg & 8:
                        e = data.index(b"\0", p)
                        h["original_name"] = data[p:e].decode("latin-1")
                        p = e + 1
                    if flg & 16:
                        e = data.index(b"\0", p)
                        h["comment"] = data[p:e].decode("latin-1")
                        p = e + 1
                    if flg & 2:
                        h["header_crc16"] = struct.unpack_from("<H", data, p)[0]
                        p += 2
                except (struct.error, IndexError, ValueError) as ex:
                    rep.errors.append({"converter": "compressed", "error": f"gzip header at {pos} damaged: {type(ex).__name__}: {ex}"})
                    rep.unparsed.append(Blob(data[pos:], pos, "undecodable gzip member header"))
                    break
                try:
                    chunk, q = budget.inflate_at(data, p, -15, max_out=budget.inflate_cap() - len(out))
                except zlib.error as ex:
                    rep.errors.append({"error": f"deflate error in member at {pos}: {ex}"})
                    rep.unparsed.append(Blob(data[pos:], pos, "undecodable gzip member"))
                    break
                if chunk.truncated:
                    h["size"] = len(chunk)
                    h["truncated"] = True
                    members.append(h)
                    out += chunk
                    budget.note(rep, "decompressed bytes per stream / per conversion", budget.MAX_INFLATE_STREAM, member_offset=pos,
                                inflated=len(out), kept="partial payload converted; whole compressed member kept raw")
                    rep.unparsed.append(Blob(data[pos:], pos, "gzip member(s) not fully inflated (budget)"))
                    break
                if len(data) - q >= 8:
                    crc, isize = struct.unpack_from("<II", data, q)
                    h["crc32"] = f"{crc:08x}"
                    h["isize"] = isize
                    h["crc_ok"] = (zlib.crc32(chunk) & 0xFFFFFFFF) == crc
                    if not h["crc_ok"]:
                        rep.warn(f"gzip member at {pos}: CRC mismatch")
                    q += 8
                else:
                    rep.warn("gzip trailer missing (truncated)")
                h["size"] = len(chunk)
                members.append(h)
                out += chunk
                pos = q
                if h.get("original_name"):
                    inner = h["original_name"]
                if data[pos:pos + 2] != b"\x1f\x8b":
                    if data[pos:].strip(b"\0"):
                        rep.unparsed.append(Blob(data[pos:], pos, "bytes after the last gzip member"))
                    break
            rep.data = {"container": "gzip", "members": members}
            payload = bytes(out)
        else:
            kind = ("bzip2" if data[:3] == b"BZh" else "xz" if data[:6] == b"\xfd7zXZ\x00"
                    else "zstd" if data[:4] == b"\x28\xb5\x2f\xfd" else "lzma")
            try:
                payload = (budget.decompress_bz2(data) if kind == "bzip2" else budget.decompress_zstd(data) if kind == "zstd"
                           else budget.decompress_lzma(data))
            except Exception as ex:
                rep.errors.append({"error": f"{kind} decompression failed: {ex}"})
                rep.data = {"container": kind, "raw": Blob(data, 0)}
                return rep
            rep.data = {"container": kind}
            if payload.truncated:
                budget.note(rep, "decompressed bytes per stream / per conversion", payload.cap, inflated=len(payload),
                            kept="partial payload converted; whole compressed stream kept raw")
                rep.data["truncated"] = True
                rep.data["raw"] = Blob(data, 0, f"{kind} stream (not fully decompressed: budget)")
            payload = bytes(payload)
            if kind == "zstd":
                from .. import zstd as _z
                try:
                    rep.data["frames"] = _z.frames(data)[:64]
                except _z.ZstdError:
                    pass
            if kind == "bzip2":
                rep.data["block_size_100k"] = int(chr(data[3])) if data[3:4].isdigit() else None
        rep.summary = {"container": rep.data["container"], "compressed_bytes": len(data), "decompressed_bytes": len(payload),
                       "ratio": round(len(data) / len(payload), 4) if payload else None, "inner_name": inner}
        rep.children.append(convert_child(payload, f"{path}!/{inner}", opts))
        rep.summary["inner_format"] = rep.children[0].format_id
        return rep


@register
class TarConverter:
    id = "tar"
    name = "tar archive"
    extensions = (".tar",)
    description = "ustar/pax/GNU headers for every member (mode, owner, times, links) and converted child per file."

    def sniff(self, head, path):
        return 0.9 if len(head) >= 512 and head[257:262] == b"ustar" else (0.4 if path.lower().endswith(".tar") else 0.0)

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        pos, members = 0, []
        longname = None
        pax: dict = {}
        types = {b"0": "file", b"\0": "file", b"1": "hardlink", b"2": "symlink", b"3": "char device", b"4": "block device",
                 b"5": "directory", b"6": "fifo", b"7": "contiguous", b"x": "pax header", b"g": "pax global", b"L": "GNU long name",
                 b"K": "GNU long link"}

        def num(b):
            b = b.strip(b"\0 ")
            if not b:
                return 0
            if b[0] & 0x80:
                return int.from_bytes(b, "big") & ~(0x80 << (8 * (len(b) - 1)))
            try:
                return int(b, 8)
            except ValueError:
                return None
        while pos + 512 <= len(data):
            h = data[pos:pos + 512]
            if h == bytes(512):
                break
            name = h[0:100].split(b"\0")[0].decode("utf-8", "replace")
            size = num(h[124:136]) or 0
            t = h[156:157]
            chk = num(h[148:156])
            calc = sum(h[:148]) + 32 * 8 + sum(h[156:])
            prefix = h[345:500].split(b"\0")[0].decode("utf-8", "replace") if h[257:262] == b"ustar" else ""
            if prefix:
                name = prefix + "/" + name
            body = data[pos + 512:pos + 512 + size]
            if t in (b"L",):
                longname = body.split(b"\0")[0].decode("utf-8", "replace")
                pos += 512 + (size + 511) // 512 * 512
                continue
            if t in (b"x",):
                for line in body.decode("utf-8", "replace").split("\n"):
                    if " " in line and "=" in line:
                        k, v = line.split(" ", 1)[1].split("=", 1)
                        pax[k] = v
                pos += 512 + (size + 511) // 512 * 512
                continue
            m = {"name": pax.pop("path", None) or longname or name, "type": types.get(t, t.decode("latin-1")), "size": size,
                 "mode": oct(num(h[100:108]) or 0), "uid": num(h[108:116]), "gid": num(h[116:124]), "mtime": num(h[136:148]),
                 "uname": h[265:297].split(b"\0")[0].decode("utf-8", "replace"), "gname": h[297:329].split(b"\0")[0].decode("utf-8", "replace"),
                 "offset": pos, "checksum_ok": chk == calc}
            if t in (b"1", b"2"):
                m["link_target"] = h[157:257].split(b"\0")[0].decode("utf-8", "replace")
            if pax:
                m["pax"] = dict(pax)
                pax.clear()
            longname = None
            if not m["checksum_ok"]:
                rep.warn(f"header checksum mismatch at {pos}")
            if t in (b"0", b"\0", b"7") and len(members) < MAX_MEMBERS:
                m["child"] = len(rep.children)
                child = convert_child(body, f"{path}!/{m['name']}", opts)
                m["detected"] = child.format_id
                rep.children.append(child)
            members.append(m)
            pos += 512 + (size + 511) // 512 * 512
        rep.data = {"members": members}
        if pos < len(data) and data[pos:].strip(b"\0"):
            rep.unparsed.append(Blob(data[pos:], pos, "trailing bytes"))
        rep.summary = {"members": len(members), "files": sum(1 for m in members if m["type"] == "file"),
                       "total_bytes": sum(m["size"] for m in members)}
        rep.markdown_sections.append(("Members", table([{k: m.get(k) for k in ("name", "type", "size", "mode", "uname", "mtime", "link_target", "detected") if k in m} for m in members], opts)))
        rep._md_skip_full = True
        return rep


@register
class CfbConverter:
    id = "cfb"
    name = "OLE2 compound file (doc/xls/ppt/msi/msg/…)"
    extensions = (".doc", ".xls", ".ppt", ".msg", ".pub", ".vsd", ".mpp", ".db", ".max")
    description = "Directory tree, every stream (raw), summary-information property sets, strings per stream."

    def sniff(self, head, path):
        return 0.6 if head[:8] == bytes.fromhex("d0cf11e0a1b11ae1") else 0.0

    def convert(self, data, path, opts) -> Report:
        from ..cfb import SUMMARY_NAMES, open_cfb, read_property_set
        from ..core import iter_strings
        from ..cfb import CFBError
        rep = Report(self.id, self.name)
        try:
            cf = open_cfb(data)
        except CFBError as ex:  # damaged header/directory: an expected condition, not a converter bug
            from .legacy_common import generic_fallback
            return generic_fallback(data, path, opts, f"damaged compound file: {ex}")
        root_names = {e.name for e in cf.walk() if len(e.path) == 1}
        from .office_crypto import convert_encrypted, is_encrypted_ooxml
        if is_encrypted_ooxml(root_names) and not getattr(opts, "_cfb_plain", False):
            return convert_encrypted(data, path, opts, cf)  # password-protected .docx/.xlsx/.pptx (directory beyond the sniff window)
        if "__properties_version1.0" in root_names and any(n.startswith("__substg1.0_") for n in root_names) and not getattr(opts, "_cfb_plain", False):
            from ..registry import get
            return get("msg").convert(data, path, opts)  # an Outlook message whose directory was beyond the sniff window
        if "\u4840\u3f3f\u4577\u446c\u3e6a\u44b2\u482f" in root_names and not getattr(opts, "_cfb_plain", False):
            from ..registry import get
            return get("msi").convert(data, path, opts)  # Windows Installer database (encoded "!_StringPool" stream)
        if not getattr(opts, "_cfb_plain", False):  # legacy Office file whose directory was beyond the sniff window
            low = {n.lower() for n in root_names}
            for stream, fid in (("worddocument", "doc"), ("workbook", "xls"), ("book", "xls"), ("powerpoint document", "ppt")):
                if stream in low:
                    from ..registry import get
                    return get(fid).convert(data, path, opts)
        for w in cf.warnings:
            rep.warn(w)
        streams, props = [], {}
        for e in cf.walk():
            if e.type != 2:
                continue
            b = cf.read(e)
            s = {"path": "/".join(e.path), "size": len(b), "raw": Blob(b, None, "/".join(e.path))}
            if e.name.lstrip("\x05") in ("SummaryInformation", "DocumentSummaryInformation"):
                props[e.name.lstrip("\x05")] = s["property_set"] = read_property_set(b)
            strs = [{"offset": o, "encoding": enc, "text": t} for o, enc, t in iter_strings(b, 6)][:2000]
            if strs:
                s["strings"] = strs
            streams.append(s)
        kinds = {"WordDocument": "Word 97-2003", "Workbook": "Excel 97-2003", "Book": "Excel 5", "PowerPoint Document": "PowerPoint 97-2003",
                 "__substg1.0_0037001F": "Outlook message", "Contents": "possibly binary FLA / other"}
        names = {s["path"].split("/")[-1] for s in streams}
        app = next((v for k, v in kinds.items() if k in names), "unknown application")
        rep.data = {"header": cf.header, "directory": [e.to_json() for e in cf.entries], "streams": streams, "property_sets": props}
        summ = {}
        for sec in props.get("SummaryInformation", {}).get("sections", []):
            for pid, v in sec["properties"].items():
                if pid in SUMMARY_NAMES and v not in (None, ""):
                    summ[SUMMARY_NAMES[pid]] = v
        rep.summary = {"application": app, "streams": len(streams), "storages": sum(1 for e in cf.entries if e.type == 1), **summ}
        rep.markdown_sections.append(("Streams", table([{"path": esc(s["path"]), "size": s["size"], "strings": len(s.get("strings", []))} for s in streams], opts)))
        for s in streams:
            if s.get("strings"):
                rep.markdown_sections.append((f"Strings in {esc(s['path'])}", "\n".join(f"- @{x['offset']} ({x['encoding']}): `{esc(x['text'][:300])}`" for x in s["strings"][:300])))
        rep._md_skip_full = True
        return rep


# ------------------------------------------------------------------ images

PNG_COLOR = {0: "grayscale", 2: "RGB", 3: "palette", 4: "grayscale+alpha", 6: "RGBA"}


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else (b if pb <= pc else c)


def png_pixels(ihdr: dict, raw: bytes, palette, trns) -> bytes:
    w, h, bd, ct = ihdr["width"], ihdr["height"], ihdr["bit_depth"], ihdr["color_type"]
    ch = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ct]
    bpp_bits = ch * bd
    stride = (w * bpp_bits + 7) // 8
    bpp = max(1, bpp_bits // 8)
    out = bytearray(w * h * 4)
    prev = bytearray(stride)
    p = 0
    for y in range(h):
        f = raw[p]
        line = bytearray(raw[p + 1:p + 1 + stride])
        p += 1 + stride
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 255
            elif f == 4:
                line[i] = (line[i] + _paeth(a, b, c)) & 255
        prev = line
        for x in range(w):
            if bd < 8:
                bitpos = x * bd
                v = (line[bitpos // 8] >> (8 - bd - bitpos % 8)) & ((1 << bd) - 1)
                samples = [v]
            elif bd == 8:
                samples = list(line[x * ch:(x + 1) * ch])
            else:
                samples = [line[(x * ch + k) * 2] for k in range(ch)]  # high byte of 16-bit
            if ct == 3:
                r_, g, b_ = palette[samples[0]] if samples[0] < len(palette) else (0, 0, 0)
                a_ = trns[samples[0]] if trns and samples[0] < len(trns) else 255
            elif ct in (0, 4):
                v = samples[0] * 255 // ((1 << bd) - 1) if bd < 8 else samples[0]
                r_ = g = b_ = v
                a_ = samples[1] if ct == 4 else 255
            else:
                r_, g, b_ = samples[:3]
                a_ = samples[3] if ct == 6 else 255
            o = (y * w + x) * 4
            out[o:o + 4] = bytes((r_, g, b_, a_))
    return bytes(out)


PNG_MAX_TEXT_CHUNK = 8 << 20  # inflated zTXt/iTXt/iCCP chunk (real ones are KiB)


def _png_inflate(z: bytes, rep, what: str, max_out: int | None = PNG_MAX_TEXT_CHUNK, floor: int | None = None) -> "budget.Inflated":
    """zlib.decompress semantics (raises on damage) under the decompression budget."""
    out = budget.inflate(z, 15, max_out=max_out, strict=True, floor=floor)
    if out.truncated:
        budget.note(rep, "inflated PNG chunk bytes" if max_out else "decompressed bytes per stream / per conversion", out.cap,
                    stream=what, inflated=len(out), kept="compressed chunk bytes raw")
    return out


def _png_expected(ihdr) -> int | None:
    """Exact inflated IDAT size of a non-interlaced image (filter byte + packed row, per row)."""
    try:
        ch = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ihdr["color_type"]]
        return ihdr["height"] * (1 + (ihdr["width"] * ch * ihdr["bit_depth"] + 7) // 8)
    except (KeyError, TypeError):
        return None


@register
class PngConverter:
    id = "png"
    name = "PNG image"
    extensions = (".png", ".apng")
    description = "Every chunk (CRC-checked), IHDR/PLTE/tRNS/text/time/phys/colour chunks decoded, APNG frames, pixels → stats + ASCII preview."

    def sniff(self, head, path):
        return 1.0 if head[:8] == b"\x89PNG\r\n\x1a\n" else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        pos, chunks, idat = 8, [], bytearray()
        ihdr, palette, trns, texts = None, [], None, []
        while pos + 12 <= len(data):
            ln, typ = struct.unpack_from(">I4s", data, pos)
            body = data[pos + 8:pos + 8 + ln]
            crc = struct.unpack_from(">I", data, pos + 8 + ln)[0] if pos + 12 + ln <= len(data) else None
            t = typ.decode("latin-1")
            c = {"offset": pos, "type": t, "length": ln, "crc_ok": crc == (zlib.crc32(typ + body) & 0xFFFFFFFF),
                 "critical": t[0].isupper(), "public": t[1].isupper()}
            try:
                if t == "IHDR":
                    w, h, bd, ct, cm, fm, il = struct.unpack(">IIBBBBB", body)
                    ihdr = dict(width=w, height=h, bit_depth=bd, color_type=ct, color=PNG_COLOR.get(ct), compression=cm, filter=fm, interlace="Adam7" if il else "none")
                    c["decoded"] = ihdr
                elif t == "PLTE":
                    palette = [tuple(body[i:i + 3]) for i in range(0, len(body) - 2, 3)]
                    c["decoded"] = {"entries": len(palette), "colors": ["#%02X%02X%02X" % p for p in palette]}
                elif t == "tRNS":
                    trns = list(body)
                    c["decoded"] = {"alpha": trns} if ihdr and ihdr["color_type"] == 3 else {"raw_hex": body.hex()}
                elif t == "IDAT":
                    idat += body
                    c["decoded"] = None
                elif t == "tEXt":
                    k, _, v = body.partition(b"\0")
                    texts.append({"keyword": k.decode("latin-1"), "text": v.decode("latin-1")})
                    c["decoded"] = texts[-1]
                elif t == "zTXt":
                    k, _, v = body.partition(b"\0")
                    zt = _png_inflate(v[1:], rep, f"zTXt chunk at {pos}")
                    texts.append({"keyword": k.decode("latin-1"), "text": zt.decode("latin-1"), "compressed": True, **({"truncated": True} if zt.truncated else {})})
                    c["decoded"] = texts[-1]
                    if zt.truncated:
                        c["raw"] = Blob(body, pos + 8, t)
                elif t == "iTXt":
                    k, _, rest = body.partition(b"\0")
                    cf, cmth = rest[0], rest[1]
                    lang, _, rest = rest[2:].partition(b"\0")
                    tk, _, txt = rest.partition(b"\0")
                    trunc = False
                    if cf:
                        txt = _png_inflate(txt, rep, f"iTXt chunk at {pos}")
                        trunc = txt.truncated
                    texts.append({"keyword": k.decode("latin-1"), "language": lang.decode("latin-1"), "translated_keyword": tk.decode("utf-8", "replace"),
                                  "text": txt.decode("utf-8", "replace"), "compressed": bool(cf), **({"truncated": True} if trunc else {})})
                    c["decoded"] = texts[-1]
                    if trunc:
                        c["raw"] = Blob(body, pos + 8, t)
                elif t == "tIME":
                    y, mo, d, hh, mi, ss = struct.unpack(">HBBBBB", body)
                    c["decoded"] = {"modified": f"{y:04d}-{mo:02d}-{d:02d}T{hh:02d}:{mi:02d}:{ss:02d}Z"}
                elif t == "pHYs":
                    x, y, u = struct.unpack(">IIB", body)
                    c["decoded"] = {"x_ppu": x, "y_ppu": y, "unit": "metre" if u == 1 else "unknown", **({"dpi": [round(x * 0.0254, 2), round(y * 0.0254, 2)]} if u == 1 else {})}
                elif t == "gAMA":
                    c["decoded"] = {"gamma": struct.unpack(">I", body)[0] / 100000}
                elif t == "sRGB":
                    c["decoded"] = {"rendering_intent": ["perceptual", "relative colorimetric", "saturation", "absolute colorimetric"][body[0]] if body and body[0] < 4 else body.hex()}
                elif t == "cHRM":
                    v = [x / 100000 for x in struct.unpack(">8I", body)]
                    c["decoded"] = {"white": v[0:2], "red": v[2:4], "green": v[4:6], "blue": v[6:8]}
                elif t == "iCCP":
                    k, _, v = body.partition(b"\0")
                    prof = _png_inflate(v[1:], rep, f"iCCP chunk at {pos}")
                    c["decoded"] = {"profile_name": k.decode("latin-1"), "profile_size": len(prof), "profile": Blob(prof, None, "ICC profile")}
                    if prof.truncated:
                        c["decoded"]["profile_truncated"] = True
                        c["raw"] = Blob(body, pos + 8, t)
                elif t == "bKGD":
                    c["decoded"] = {"raw_hex": body.hex()}
                elif t == "acTL":
                    n, plays = struct.unpack(">II", body)
                    c["decoded"] = {"frames": n, "plays": plays or "infinite"}
                elif t == "fcTL":
                    seq, w, h, x, y, dn, dd, dop, bop = struct.unpack(">IIIIIHHBB", body)
                    c["decoded"] = {"sequence": seq, "width": w, "height": h, "x": x, "y": y, "delay_s": round(dn / (dd or 100), 4),
                                    "dispose": ["none", "background", "previous"][dop] if dop < 3 else dop, "blend": ["source", "over"][bop] if bop < 2 else bop}
                elif t == "IEND":
                    c["decoded"] = None
                else:
                    c["raw"] = Blob(body, pos + 8, t)
            except Exception as ex:
                c["decode_error"] = str(ex)
                c["raw"] = Blob(body, pos + 8, t)
            if not c["crc_ok"]:
                rep.warn(f"chunk {t} at {pos}: CRC mismatch")
            chunks.append(c)
            pos += 12 + ln
            if t == "IEND":
                break
        if pos < len(data):
            rep.unparsed.append(Blob(data[pos:], pos, "bytes after IEND"))
            rep.warn(f"{len(data) - pos} bytes after IEND")
        image: dict = {}
        if ihdr:
            try:
                exp = _png_expected(ihdr) if ihdr["width"] * ihdr["height"] <= budget.MAX_DECODE_PIXELS else None
                raw = _png_inflate(bytes(idat), rep, "IDAT stream", max_out=None, floor=exp)
                image["decompressed_bytes"] = len(raw)
                if raw.truncated:
                    image["decompressed_truncated"] = True
                image["idat_compressed_bytes"] = len(idat)
                if raw.truncated:
                    image["note"] = "IDAT inflation stopped by the decompression budget: pixel preview skipped (IDAT kept raw)"
                elif ihdr["interlace"] == "none" and ihdr["width"] * ihdr["height"] <= budget.MAX_DECODE_PIXELS:
                    image.update(stats_and_preview(ihdr["width"], ihdr["height"], png_pixels(ihdr, raw, palette, trns)))
                elif ihdr["interlace"] != "none":
                    image["note"] = "Adam7 interlaced: pixel preview not implemented"
                else:
                    image["note"] = "pixel preview skipped: image larger than the pixel-decode budget (IDAT kept raw)"
                    budget.note(rep, "decoded image pixels", budget.MAX_DECODE_PIXELS, pixels=ihdr["width"] * ihdr["height"])
            except Exception as ex:
                image["error"] = f"pixel decode failed: {ex}"
                rep.warn(image["error"])
        rep.data = {"ihdr": ihdr, "chunks": chunks, "text": texts, "image": image, "idat": Blob(bytes(idat), None, "concatenated IDAT (zlib)")}
        rep.summary = {"size": f"{ihdr['width']}×{ihdr['height']}" if ihdr else None, "color": ihdr and ihdr["color"], "bit_depth": ihdr and ihdr["bit_depth"],
                       "interlace": ihdr and ihdr["interlace"], "chunks": [c["type"] for c in chunks], "text_entries": len(texts),
                       "animated": any(c["type"] == "acTL" for c in chunks)}
        rep.markdown_sections.append(("Chunks", table([{"offset": c["offset"], "type": c["type"], "length": c["length"], "crc_ok": c["crc_ok"],
                                                       "decoded": ", ".join(f"{k}={v}" for k, v in (c.get("decoded") or {}).items() if not isinstance(v, (list, Blob)))[:300]} for c in chunks], opts)))
        if texts:
            rep.markdown_sections.append(("Text", "\n".join(f"- **{esc(t['keyword'])}**: {esc(t['text'])}" for t in texts)))
        if image.get("ascii_preview"):
            rep.markdown_sections.append(("Preview", "Top colours: " + ", ".join(f"{c['rgba']} ({c['share']:.0%})" for c in image["top_colors"][:6])
                                          + f"\n\n```text\n{image['ascii_preview']}\n```"))
        rep._md_skip_full = True
        return rep


def lzw_decode(data: bytes, min_code: int, npix: int) -> bytes:
    clear, end = 1 << min_code, (1 << min_code) + 1
    size = min_code + 1
    dic = [bytes([i]) for i in range(clear)] + [b"", b""]
    out = bytearray()
    prev = None
    bitbuf = bits = 0
    i = 0
    while i < len(data) and len(out) < npix:
        bitbuf |= data[i] << bits
        bits += 8
        i += 1
        while bits >= size:
            code = bitbuf & ((1 << size) - 1)
            bitbuf >>= size
            bits -= size
            if code == clear:
                size = min_code + 1
                dic = dic[:clear + 2]
                prev = None
                continue
            if code == end:
                return bytes(out)
            if code < len(dic):
                entry = dic[code]
                if prev is not None:
                    dic.append(prev + entry[:1])
            elif prev is not None:
                entry = prev + prev[:1]
                dic.append(entry)
            else:
                return bytes(out)
            out += entry
            prev = entry
            if len(dic) == (1 << size) and size < 12:
                size += 1
    return bytes(out)


@register
class GifConverter:
    id = "gif"
    name = "GIF image"
    extensions = (".gif",)
    description = "Header, palettes, every extension block (GCE, comments, app/NETSCAPE loop), every frame; first frame pixels → preview."

    def sniff(self, head, path):
        return 1.0 if head[:6] in (b"GIF87a", b"GIF89a") else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        if len(data) < 13:
            rep.errors.append({"converter": self.id, "error": f"GIF header truncated ({len(data)} of 13 bytes)"})
            rep.data = {"raw": Blob(data, 0, "truncated GIF header")}
            rep.summary = {"version": data[:6].decode("latin-1"), "frames": 0}
            return rep
        w, h, flags, bg, aspect = struct.unpack_from("<HHBBB", data, 6)
        p = 13
        gct = []
        if flags & 0x80:
            n = 2 << (flags & 7)
            gct = [tuple(data[p + i * 3:p + i * 3 + 3]) for i in range(n)]
            p += 3 * n
        blocks, frames, comments = [], [], []
        gce = None
        first_rgba = None
        try:
            while p < len(data):
                b = data[p]
                if b == 0x3B:
                    blocks.append({"offset": p, "type": "trailer"})
                    p += 1
                    break
                if b == 0x21:
                    label = data[p + 1]
                    q = p + 2
                    subs = []
                    while q < len(data) and data[q]:
                        subs.append(data[q + 1:q + 1 + data[q]])
                        q += 1 + data[q]
                    q += 1
                    blk = {"offset": p, "type": {0xF9: "graphic control", 0xFE: "comment", 0xFF: "application", 0x01: "plain text"}.get(label, f"ext 0x{label:02x}")}
                    if label == 0xF9 and subs and len(subs[0]) >= 4:
                        pf, delay, ti = struct.unpack_from("<BHB", subs[0])
                        gce = {"delay_s": delay / 100, "disposal": (pf >> 2) & 7, "user_input": bool(pf & 2), "transparent_index": ti if pf & 1 else None}
                        blk.update(gce)
                    elif label == 0xFE:
                        txt = b"".join(subs).decode("latin-1")
                        comments.append(txt)
                        blk["text"] = txt
                    elif label == 0xFF and subs:
                        blk["application"] = subs[0].decode("latin-1")
                        if subs[0][:8] in (b"NETSCAPE", b"ANIMEXTS") and len(subs) > 1 and len(subs[1]) >= 3:
                            blk["loop_count"] = struct.unpack_from("<H", subs[1], 1)[0] or "infinite"
                        else:
                            blk["data"] = Blob(b"".join(subs[1:]), None, "application data")
                    else:
                        blk["data"] = Blob(b"".join(subs), None)
                    blocks.append(blk)
                    p = q
                    continue
                if b == 0x2C:
                    x, y, fw, fh, f2 = struct.unpack_from("<HHHHB", data, p + 1)
                    q = p + 10
                    lct = None
                    if f2 & 0x80:
                        n = 2 << (f2 & 7)
                        lct = [tuple(data[q + i * 3:q + i * 3 + 3]) for i in range(n)]
                        q += 3 * n
                    mcs = data[q]
                    q += 1
                    lzw = bytearray()
                    while q < len(data) and data[q]:
                        lzw += data[q + 1:q + 1 + data[q]]
                        q += 1 + data[q]
                    q += 1
                    fr = {"offset": p, "x": x, "y": y, "width": fw, "height": fh, "interlaced": bool(f2 & 0x40), "local_palette": len(lct) if lct else 0,
                          "lzw_min_code_size": mcs, "lzw_bytes": len(lzw), **(gce or {})}
                    if first_rgba is None and fw * fh <= 4_000_000:
                        try:
                            idx = lzw_decode(bytes(lzw), mcs, fw * fh)
                            pal = lct or gct
                            ti = (gce or {}).get("transparent_index")
                            rgba = bytearray(fw * fh * 4)
                            rows = list(range(fh))
                            if f2 & 0x40:
                                rows = list(range(0, fh, 8)) + list(range(4, fh, 8)) + list(range(2, fh, 4)) + list(range(1, fh, 2))
                            for r_i, yy in enumerate(rows):
                                for xx in range(fw):
                                    k = r_i * fw + xx
                                    v = idx[k] if k < len(idx) else 0
                                    c = pal[v] if v < len(pal) else (0, 0, 0)
                                    o = (yy * fw + xx) * 4
                                    rgba[o:o + 4] = bytes((*c, 0 if v == ti else 255))
                            first_rgba = (fw, fh, bytes(rgba))
                            fr["decoded_pixels"] = len(idx)
                        except Exception as ex:
                            fr["decode_error"] = str(ex)
                    elif first_rgba is None:
                        fr["note"] = "pixel preview skipped: frame larger than the GIF pixel-decode budget (LZW data kept)"
                        budget.note(rep, "decoded GIF frame pixels", 4_000_000, pixels=fw * fh)
                    frames.append(fr)
                    blocks.append({"offset": p, "type": "image", "frame": len(frames) - 1})
                    gce = None
                    p = q
                    continue
                rep.warn(f"unknown block 0x{b:02x} at {p}")
                rep.unparsed.append(Blob(data[p:], p, "unparsed tail"))
                break
        except (struct.error, IndexError) as ex:
            rep.errors.append({"converter": "gif", "error": f"GIF block structure damaged at offset {p}: {type(ex).__name__}: {ex}"})
            rep.unparsed.append(Blob(data[p:], p, "GIF data from the damaged block on"))
        image = stats_and_preview(*first_rgba) if first_rgba else {}
        total_delay = sum(f.get("delay_s", 0) for f in frames)
        rep.data = {"version": data[:6].decode(), "screen": {"width": w, "height": h, "background_index": bg, "aspect": aspect,
                    "color_resolution_bits": ((flags >> 4) & 7) + 1, "global_palette": ["#%02X%02X%02X" % tuple(c) if len(c) == 3 else "#" + bytes(c).hex().upper() + " (truncated)" for c in gct]},
                    "blocks": blocks, "frames": frames, "comments": comments, "first_frame": image}
        rep.summary = {"version": data[:6].decode(), "size": f"{w}×{h}", "frames": len(frames), "animated": len(frames) > 1,
                       "duration_s": round(total_delay, 3), "global_palette_colors": len(gct), "comments": len(comments)}
        rep.markdown_sections.append(("Frames", table([{k: v for k, v in f.items() if k != "offset"} for f in frames], opts)))
        if image.get("ascii_preview"):
            rep.markdown_sections.append(("First frame preview", f"```text\n{image['ascii_preview']}\n```"))
        rep._md_skip_full = True
        return rep


JPEG_MARKERS = {0xC0: "SOF0 baseline", 0xC1: "SOF1 extended", 0xC2: "SOF2 progressive", 0xC3: "SOF3 lossless", 0xC4: "DHT", 0xDB: "DQT",
                0xC5: "SOF5 differential sequential", 0xC6: "SOF6 differential progressive", 0xC7: "SOF7 differential lossless",
                0xC9: "SOF9 extended, arithmetic", 0xCA: "SOF10 progressive, arithmetic", 0xCB: "SOF11 lossless, arithmetic",
                0xCC: "DAC", 0xCD: "SOF13 differential sequential, arithmetic", 0xCE: "SOF14 differential progressive, arithmetic",
                0xCF: "SOF15 differential lossless, arithmetic", 0xDC: "DNL", 0xDE: "DHP", 0xDF: "EXP",
                0xDA: "SOS", 0xDD: "DRI", 0xFE: "COM", 0xD8: "SOI", 0xD9: "EOI", **{0xE0 + i: f"APP{i}" for i in range(16)}}
EXIF_TAGS = {0x010F: "Make", 0x0110: "Model", 0x0112: "Orientation", 0x011A: "XResolution", 0x011B: "YResolution", 0x0128: "ResolutionUnit",
             0x0131: "Software", 0x0132: "DateTime", 0x013B: "Artist", 0x8298: "Copyright", 0x8769: "ExifIFD", 0x8825: "GPSIFD",
             0x829A: "ExposureTime", 0x829D: "FNumber", 0x8827: "ISO", 0x9003: "DateTimeOriginal", 0x9004: "DateTimeDigitized",
             0x920A: "FocalLength", 0xA002: "PixelXDimension", 0xA003: "PixelYDimension", 0xA434: "LensModel", 0x9209: "Flash",
             0x0001: "GPSLatitudeRef", 0x0002: "GPSLatitude", 0x0003: "GPSLongitudeRef", 0x0004: "GPSLongitude", 0x0006: "GPSAltitude",
             0x010E: "ImageDescription", 0xA420: "ImageUniqueID", 0x9286: "UserComment"}


EXIF_TEXT_UNDEFINED = {"ExifVersion", "FlashpixVersion", "InteroperabilityVersion", "GPSProcessingMethod"}


def parse_tiff_ifds(t: bytes, ifd1: dict | None = None) -> dict:
    """Exif / TIFF tags of IFD0 + its Exif and GPS IFDs as one flat {name: value} dict (tag names from the TIFF / Exif /
    GPS tables, unknown tags as 0xNNNN). Pass a dict as `ifd1` to also get the next IFD (IFD1, the thumbnail IFD:
    JPEGInterchangeFormat / ...Length) without it overwriting IFD0's values."""
    if len(t) < 8:
        return {}
    from .tiff import GPS_TAGS, TAGS
    bo = "<" if t[:2] == b"II" else ">"
    out: dict = {}

    def val(typ, cnt, off_or_val, raw4):
        size = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 8: 2, 9: 4, 10: 8}.get(typ, 1) * cnt
        b = raw4[:size] if size <= 4 else t[off_or_val:off_or_val + size]
        if typ == 2:
            return b.split(b"\0")[0].decode("latin-1", "replace")
        if typ in (3, 8):
            v = list(struct.unpack(bo + f"{len(b) // 2}{'H' if typ == 3 else 'h'}", b[:len(b) // 2 * 2]))
        elif typ in (4, 9):
            v = list(struct.unpack(bo + f"{len(b) // 4}{'I' if typ == 4 else 'i'}", b[:len(b) // 4 * 4]))
        elif typ in (5, 10):
            nums = struct.unpack(bo + f"{len(b) // 8 * 2}{'I' if typ == 5 else 'i'}", b[:len(b) // 8 * 8])
            v = [round(nums[i] / nums[i + 1], 6) if nums[i + 1] else None for i in range(0, len(nums), 2)]
        elif typ == 1:
            v = list(b)
        else:
            return b.hex()[:200]
        if not v:
            return None
        return v[0] if len(v) == 1 else v

    def ifd(off, depth=0, kind="main", dst=out):
        if off + 2 > len(t) or depth > 4:
            return 0
        n = struct.unpack_from(bo + "H", t, off)[0]
        for i in range(min(n, 500)):
            e = off + 2 + i * 12
            if e + 12 > len(t):
                break
            tag, typ, cnt = struct.unpack_from(bo + "HHI", t, e)
            raw4 = t[e + 8:e + 12]
            ov = struct.unpack_from(bo + "I", raw4)[0]
            if kind == "gps":
                name = GPS_TAGS.get(tag) or EXIF_TAGS.get(tag) or f"GPS 0x{tag:04X}"
            else:
                name = (EXIF_TAGS.get(tag) if tag > 6 else None) or TAGS.get(tag) or f"0x{tag:04X}"
            if name in ("ExifIFD", "GPSIFD") and kind != "gps":
                ifd(ov, depth + 1, "gps" if name == "GPSIFD" else "exif", dst)
                continue
            try:
                v = val(typ, cnt, ov, raw4)
                if typ == 7 and name in EXIF_TEXT_UNDEFINED and cnt <= 64:
                    v = bytes.fromhex(v).rstrip(b"\0").decode("latin-1")
            except Exception:
                v = None
            if not (isinstance(v, list) and len(v) > 64):
                dst[name] = v
        nxt = off + 2 + n * 12
        return struct.unpack_from(bo + "I", t, nxt)[0] if nxt + 4 <= len(t) and n <= 500 else 0
    first = struct.unpack_from(bo + "I", t, 4)[0]
    nxt = ifd(first)
    if ifd1 is not None and nxt and nxt != first:
        ifd(nxt, 1, "ifd1", ifd1)
    return out


MPF_TYPES = {0x030000: "baseline MP primary image", 0x010001: "large thumbnail (VGA)", 0x010002: "large thumbnail (full HD)",
             0x020001: "multi-frame panorama", 0x020002: "multi-frame disparity (stereo)", 0x020003: "multi-frame multi-angle",
             0x000000: "undefined (e.g. an Ultra HDR gain map or a depth map)"}


def parse_mpf(t: bytes, base: int) -> dict:
    """CIPA DC-007 Multi-Picture Format index (APP2 'MPF\\0'): version, image count and the MP entries (type, size,
    absolute file offset; offsets in the file are relative to the MPF TIFF header at `base`, the first image is 0)."""
    if len(t) < 8 or t[:4] not in (b"II*\0", b"MM\0*"):
        return {"error": "no TIFF header"}
    bo = "<" if t[:2] == b"II" else ">"
    off = struct.unpack_from(bo + "I", t, 4)[0]
    if off + 2 > len(t):
        return {"error": "index IFD outside the segment"}
    n = struct.unpack_from(bo + "H", t, off)[0]
    out: dict = {"byte_order": "little-endian" if bo == "<" else "big-endian"}
    for i in range(min(n, 64)):
        e = off + 2 + i * 12
        if e + 12 > len(t):
            break
        tag, typ, cnt = struct.unpack_from(bo + "HHI", t, e)
        ov = struct.unpack_from(bo + "I", t, e + 8)[0]
        if tag == 0xB000:
            out["version"] = t[e + 8:e + 12].decode("latin-1")
        elif tag == 0xB001:
            out["number_of_images"] = ov
        elif tag == 0xB002:
            ents = []
            for k in range(min(cnt // 16, 256)):
                q = ov + k * 16
                if q + 16 > len(t):
                    break
                attr, size, ioff, d1, d2 = struct.unpack_from(bo + "IIIHH", t, q)
                ents.append({"index": k + 1, "type": MPF_TYPES.get(attr & 0xFFFFFF, f"0x{attr & 0xFFFFFF:06X}"),
                             "type_code": f"0x{attr & 0xFFFFFF:06X}", "dependent_parent": bool(attr >> 31 & 1),
                             "dependent_child": bool(attr >> 30 & 1), "representative": bool(attr >> 29 & 1),
                             "format": "JPEG" if (attr >> 24 & 7) == 0 else attr >> 24 & 7, "size": size,
                             "file_offset": base + ioff if ioff else 0, "dependent_images": [d1, d2]})
            out["entries"] = ents
        elif tag == 0xB003:
            out["image_uid_list_offset"] = ov
        elif tag == 0xB004:
            out["total_frames"] = ov
        else:
            out[f"0x{tag:04X}"] = ov
    return out


def exif_thumbnail(t: bytes, ifd1: dict) -> bytes | None:
    """The JPEG thumbnail IFD1 points at (offsets relative to the TIFF header), when it is there and looks like one."""
    off, ln = ifd1.get("JPEGInterchangeFormat"), ifd1.get("JPEGInterchangeFormatLength")
    if isinstance(off, int) and isinstance(ln, int) and 0 < off < len(t) and ln > 4:
        b = t[off:off + ln]
        if b[:3] == b"\xff\xd8\xff":
            return b
    return None


@register
class JpegConverter:
    id = "jpeg"
    name = "JPEG image"
    extensions = (".jpg", ".jpeg", ".jpe", ".jfif")
    description = ("Every marker segment, frame header (size, components, sampling), JFIF/Exif (incl. GPS)/comments; "
                   "baseline / progressive pixels decoded in pure Python (identical to libjpeg-turbo) -> colour stats + "
                   "ASCII preview; scan data kept raw.")

    def sniff(self, head, path):
        return 1.0 if head[:3] == b"\xff\xd8\xff" else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        p, segs, frame, exif, comments = 2, [{"offset": 0, "marker": "SOI"}], None, {}, []
        thumb = mpf = None
        while p + 2 <= len(data):
            if data[p] != 0xFF:
                nxt = data.find(b"\xff", p)
                if nxt < 0:
                    break
                p = nxt
                continue
            m = data[p + 1]
            if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7 or m == 0xFF:
                p += 1 if m == 0xFF else 2
                continue
            if m == 0xD9:
                segs.append({"offset": p, "marker": "EOI"})
                p += 2
                break
            if p + 4 > len(data):
                break
            ln = struct.unpack_from(">H", data, p + 2)[0]
            body = data[p + 4:p + 2 + ln]
            s = {"offset": p, "marker": JPEG_MARKERS.get(m, f"0xFF{m:02X}"), "length": ln}
            if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF) and len(body) >= 6:
                prec, hh, ww, nc = struct.unpack_from(">BHHB", body)
                comps = [{"id": body[6 + i * 3], "h_sampling": body[7 + i * 3] >> 4, "v_sampling": body[7 + i * 3] & 15, "quant_table": body[8 + i * 3]} for i in range(min(nc, (len(body) - 6) // 3))]
                frame = {"process": s["marker"], "precision": prec, "width": ww, "height": hh, "components": comps}
                s["decoded"] = frame
            elif m == 0xCC:  # arithmetic conditioning (T.81 B.2.4.3)
                s["decoded"] = [{"table": f"{'AC' if body[i] >> 4 else 'DC'}{body[i] & 15}",
                                 **({"K": body[i + 1]} if body[i] >> 4 else {"L": body[i + 1] & 15, "U": body[i + 1] >> 4})}
                                for i in range(0, len(body) - 1, 2)]
            elif m == 0xE0 and body[:5] == b"JFIF\0":
                v1, v2, u, xd, yd = struct.unpack_from(">BBBHH", body, 5)
                s["decoded"] = {"jfif": f"{v1}.{v2:02d}", "density_unit": ["none", "dpi", "dpcm"][u] if u < 3 else u, "x_density": xd, "y_density": yd}
            elif m == 0xE1 and body[:6] == b"Exif\0\0":
                ifd1: dict = {}
                exif = parse_tiff_ifds(body[6:], ifd1)
                s["decoded"] = {"exif_tags": len(exif)}
                if ifd1:
                    s["decoded"]["ifd1"] = ifd1
                    tb = exif_thumbnail(body[6:], ifd1)
                    if tb and thumb is None:
                        thumb = (tb, p + 10 + ifd1["JPEGInterchangeFormat"])
            elif m == 0xE1 and body.startswith(b"http://ns.adobe.com/xap/1.0/\0"):
                s["decoded"] = {"xmp": body[29:].decode("utf-8", "replace")}
            elif m == 0xFE:
                comments.append(body.decode("latin-1"))
                s["decoded"] = {"comment": comments[-1]}
            elif m == 0xEE and body[:5] == b"Adobe":
                s["decoded"] = {"adobe_transform": body[11] if len(body) > 11 else None}
            elif m == 0xE2 and body[:4] == b"MPF\0":
                s["decoded"] = {"mpf": parse_mpf(body[4:], p + 8)}
                if mpf is None:
                    mpf = s["decoded"]["mpf"]
            elif m == 0xE2 and body[:12] == b"ICC_PROFILE\0":
                s["decoded"] = {"icc_chunk": body[12], "of": body[13]}
            elif m == 0xDA and body and len(body) >= 4 + 2 * body[0]:
                ns = body[0]
                ss_, se_, a_ = body[1 + 2 * ns], body[2 + 2 * ns], body[3 + 2 * ns]
                sc_ = {"components": [{"id": body[1 + 2 * i], "dc_table": body[2 + 2 * i] >> 4,
                                       "ac_table": body[2 + 2 * i] & 15} for i in range(ns)]}
                if frame and frame["process"].startswith(("SOF3 ", "SOF7 ", "SOF11 ", "SOF15 ")):
                    sc_.update(predictor=ss_, point_transform=a_ & 15)
                    for c_ in sc_["components"]:
                        del c_["ac_table"]
                else:
                    sc_.update(spectral=[ss_, se_], successive_approximation=[a_ >> 4, a_ & 15])
                s["decoded"] = sc_
            if m not in (0xC4, 0xDB, 0xDA) and "decoded" not in s:
                s["raw"] = Blob(body, p + 4)
            segs.append(s)
            p += 2 + ln
            if m == 0xDA:  # entropy-coded data until next non-RST marker
                q = p
                while True:
                    q = data.find(b"\xff", q)
                    if q < 0 or q + 1 >= len(data):
                        q = len(data)
                        break
                    if data[q + 1] == 0 or 0xD0 <= data[q + 1] <= 0xD7:
                        q += 2
                        continue
                    break
                segs.append({"offset": p, "marker": "scan data", "length": q - p})
                p = q
        extra = _after_eoi(data, p, mpf, path, opts, rep)
        image = _jpeg_pixels(data, frame, rep, exif.get("Orientation"))
        thumb_info = None
        if thumb:
            tb, toff = thumb
            thumb_info = {"offset": toff, "length": len(tb), "child": f"{path}!/exif_thumbnail.jpg"}
            if not image.get("ascii_preview"):
                _thumbnail_preview(tb, image, exif.get("Orientation"))
                if image.get("preview_source"):
                    thumb_info["used_for_preview"] = True
            rep.children.append(convert_child(tb, f"{path}!/exif_thumbnail.jpg", opts))
        rep.data = {"frame": frame, "segments": segs, "exif": exif, "comments": comments, "image": image,
                    **({"exif_thumbnail": thumb_info} if thumb_info else {}),
                    **({"mpf": mpf} if mpf else {}), **({"after_eoi": extra} if extra else {}),
                    "raw": Blob(data, 0, "whole file")}
        rep.summary = {"size": f"{frame['width']}×{frame['height']}" if frame else None, "process": frame and frame["process"],
                       "components": frame and len(frame["components"]), "exif": {k: exif[k] for k in ("Make", "Model", "DateTimeOriginal", "Orientation") if k in exif},
                       "comments": comments, "segments": len(segs)}
        rep.markdown_sections.append(("Segments", table([{"offset": s["offset"], "marker": s["marker"], "length": s.get("length", ""),
                                                         "decoded": str(s.get("decoded", ""))[:300]} for s in segs], opts)))
        if exif:
            rep.markdown_sections.append(("Exif", table([{"tag": k, "value": v} for k, v in exif.items()], opts)))
        if extra:
            rep.markdown_sections.append(("Images after the primary image", table(
                [{"offset": e["offset"], "length": e["length"], "what": e["what"], "child": e["child"]} for e in extra], opts)))
        if image.get("ascii_preview"):
            lead = (f"{image['preview_source']} ({esc(image.get('note', ''))}); thumbnail decoded as {image['decoded_as']}"
                    if image.get("preview_source")
                    else f"Decoded as {image['decoded_as']}")
            rep.markdown_sections.append(("Preview", lead
                                          + (f", scale {image['scale'].split(':')[0]}" if image.get("scale") else "")
                                          + (", upright per Exif Orientation" if image.get("orientation") else "") + ". Top colours: "
                                          + ", ".join(f"{c['rgba']} ({c['share']:.0%})" for c in image["top_colors"][:6])
                                          + f"\n\n```text\n{image['ascii_preview']}\n```"))
        elif image.get("note"):
            rep.markdown_sections.append(("Preview", esc(image["note"])))
        rep._md_skip_full = True
        return rep


def _after_eoi(data: bytes, p: int, mpf, path: str, opts, rep) -> list:
    """Images stored after the primary image's EOI: the Multi-Picture Format entries (phone / camera previews, stereo
    pairs, Ultra HDR gain maps, depth maps) and plain appended JPEGs become children; the bytes in between stay in
    `unparsed` as 'bytes after EOI'."""
    found = []
    for e in (mpf or {}).get("entries", []):
        o, n = e.get("file_offset", 0), e.get("size", 0)
        if o >= p and n > 0 and o + n <= len(data) and data[o:o + 3] == b"\xff\xd8\xff":
            found.append((o, n, f"mpf_image{e['index']}.jpg", f"MPF entry {e['index']}: {e['type']}"))
    found.sort()
    out, pos, fi = [], p, 0
    while pos < len(data):
        while fi < len(found) and found[fi][0] < pos:  # overlapping / bogus entries
            fi += 1
        if fi < len(found) and found[fi][0] == pos:
            o, n, name, what = found[fi]
            fi += 1
        else:
            nxt = found[fi][0] if fi < len(found) else len(data)
            gap = data[pos:nxt]
            j = gap.find(b"\xff\xd8\xff")
            if j < 0 or gap[:j].strip(b"\0\xff"):
                rep.unparsed.append(Blob(gap, pos, "bytes after EOI"))
                pos = nxt
                continue
            if j:
                rep.unparsed.append(Blob(gap[:j], pos, "padding after EOI"))
            o, what, name = pos + j, "JPEG appended after the primary image", f"appended{len(out) + 1}.jpg"
            end = data.find(b"\xff\xd9\xff\xd8\xff", o + 3, nxt)  # the next appended stream starts a new child
            n = (end + 2 if end > 0 else nxt) - o
        child = f"{path}!/{name}"
        out.append({"offset": o, "length": n, "what": what, "child": child})
        rep.children.append(convert_child(data[o:o + n], child, opts))
        pos = o + n
    return out


def _thumbnail_preview(tb: bytes, image: dict, orientation=None) -> None:
    """Fallback preview from the Exif thumbnail when the main image is not decoded (over the budget, arithmetic /
    lossless / 12-bit): stats + ASCII preview of the thumbnail, upright per the main image's Orientation."""
    from .. import jpegdec
    from ..imaging import ORIENTATION, apply_orientation
    try:
        w, h, mode, px = jpegdec.Decoder(tb).decode()
    except Exception:
        return
    rgba = jpegdec.to_rgba(w, h, mode, px)
    if isinstance(orientation, list):
        orientation = orientation[0] if orientation else None
    if orientation in (2, 3, 4, 5, 6, 7, 8):
        w, h, rgba = apply_orientation(w, h, rgba, orientation)
        image["orientation"] = (f"Exif Orientation {orientation} ({ORIENTATION[orientation]}) applied to the "
                                f"thumbnail preview ({w}x{h})")
    st = stats_and_preview(w, h, rgba)
    if st:
        image["preview_source"] = f"Preview from the Exif thumbnail ({w}x{h}), the main image is not decoded"
        image["decoded_as"] = {"L": "grayscale", "RGB": "RGB", "CMYK": "CMYK (shown as RGB without ICC)"}[mode]
        image.update(st)


def _jpeg_pixels(data: bytes, frame, rep, orientation=None) -> dict:
    """Pixel stats + ASCII preview through the pure-Python decoder (a2t.jpegdec, identical to libjpeg-turbo's output);
    images over its budget or in undecoded processes get a note instead (the file stays raw in `raw` either way)."""
    from .. import jpegdec
    if not frame:
        return {"note": "no frame header: pixels not decoded"}
    w, h = frame["width"], frame["height"]
    dc_only = w * h > jpegdec.MAX_PIXELS
    proc = frame["process"]
    if dc_only and proc.startswith("SOF3 "):
        return {"note": f"pixel preview skipped: {w}x{h} lossless JPEG is over the pure-Python decode budget "
                        f"({jpegdec.MAX_PIXELS} pixels; lossless data has no cheap reduced-size decode)"}
    if dc_only:
        cap = (jpegdec.MAX_DC_PROGRESSIVE_PIXELS if proc.startswith(("SOF2 ", "SOF10 "))
               else jpegdec.MAX_DC_ARITH_PIXELS if proc.startswith("SOF9 ") else jpegdec.MAX_DC_PIXELS)
        if w * h > cap:
            return {"note": f"pixel preview skipped: {w}x{h} is over the pure-Python JPEG decode budget "
                            f"({jpegdec.MAX_PIXELS} pixels full size, {cap} pixels for the 1/8-scale DC preview)"}
    try:
        dec = jpegdec.Decoder(data, max_pixels=max(jpegdec.MAX_PIXELS, w * h), dc_only=dc_only)
        w, h, mode, px = dec.decode()
    except jpegdec.JpegError as ex:
        return {"note": f"pixels not decoded: {ex}"}
    except Exception as ex:  # damaged data the decoder did not anticipate
        rep.warn(f"JPEG pixel decode failed: {type(ex).__name__}: {ex}")
        return {"note": f"pixels not decoded: {type(ex).__name__}: {ex}"}
    for n in dict.fromkeys(dec.notes):
        rep.warn(f"JPEG pixels: {n}")
    image = {"decoded_as": {"L": "grayscale", "RGB": "RGB", "CMYK": "CMYK (shown as RGB without ICC)"}[mode]}
    if dec.full and dec.precision != 8:
        _mode, prec, full = dec.full
        nc = 1 if mode == "L" else 3 if mode == "RGB" else 4
        image["precision"] = (f"{prec}-bit samples ({'lossless JPEG' if dec.lossless else 'DCT'}); the preview and "
                              "colour statistics are scaled to 8 bits")
        image["sample_range"] = {ch: [min(full[i::nc]), max(full[i::nc])]
                                 for i, ch in enumerate({1: "Y", 3: "RGB", 4: "CMYK"}[nc])}
    if dc_only:
        image["scale"] = (f"1/8 ({w}x{h}): DC coefficients only, one sample per 8x8 block (the full-size decode is over "
                          f"the {jpegdec.MAX_PIXELS}-pixel pure-Python budget); subsampled chroma box-upsampled")
    rgba = jpegdec.to_rgba(w, h, mode, px)
    if isinstance(orientation, list):
        orientation = orientation[0] if orientation else None
    if orientation in (2, 3, 4, 5, 6, 7, 8):
        from ..imaging import ORIENTATION, apply_orientation
        w, h, rgba = apply_orientation(w, h, rgba, orientation)
        image["orientation"] = (f"Exif Orientation {orientation} ({ORIENTATION[orientation]}) applied: the preview is "
                                f"upright as viewers show it ({w}x{h}); the stored pixels are not rotated")
    image.update(stats_and_preview(w, h, rgba))
    return image


# ------------------------------------------------------------------ RIFF

WAVE_FORMATS = {1: "PCM", 2: "MS ADPCM", 3: "IEEE float", 6: "A-law", 7: "µ-law", 0x11: "IMA ADPCM", 0x55: "MP3",
                0x0270: "ATRAC3", 0xFFFE: "extensible"}
# WAVEFORMATEXTENSIBLE SubFormat: on-disk GUID is Data1/Data2/Data3 little-endian, Data4 raw.
_MS_GUID_TAIL = bytes.fromhex("00001000800000aa00389b71")  # {xxxxxxxx-0000-0010-8000-00AA00389B71}
WAVE_SUBFORMATS = {
    bytes.fromhex("01000000") + _MS_GUID_TAIL: "PCM",
    bytes.fromhex("03000000") + _MS_GUID_TAIL: "IEEE float",
    bytes.fromhex("06000000") + _MS_GUID_TAIL: "A-law",
    bytes.fromhex("07000000") + _MS_GUID_TAIL: "µ-law",
    bytes.fromhex("70020000") + _MS_GUID_TAIL: "ATRAC3",
    # Sony ATRAC3plus {E923AABF-CB58-4471-A119-FFFA01E4CE62}
    bytes.fromhex("bfaa23e958cb7144a119fffa01e4ce62"): "ATRAC3plus",
}
INFO_TAGS = {"INAM": "title", "IART": "artist", "IPRD": "album", "ICMT": "comment", "ICRD": "date", "IGNR": "genre", "ISFT": "software",
             "ICOP": "copyright", "ITRK": "track", "IENG": "engineer", "ISBJ": "subject", "IKEY": "keywords"}


def guid_string(g: bytes) -> str:
    d1, d2, d3 = struct.unpack_from("<IHH", g)
    return f"{{{d1:08X}-{d2:04X}-{d3:04X}-{g[8:10].hex().upper()}-{g[10:16].hex().upper()}}}"


def decode_extensible_fmt(body: bytes) -> dict:
    """WAVEFORMATEXTENSIBLE starting at the 18-byte WAVEFORMATEX (body[16] is already bits; extra at 18)."""
    union, mask = struct.unpack_from("<HI", body, 18)
    guid = body[24:40]
    name = WAVE_SUBFORMATS.get(guid)
    out = {"channel_mask": f"{mask:#x}", "subformat_guid": guid_string(guid)}
    if name:
        out["subformat"] = name
    if guid[4:] == _MS_GUID_TAIL:
        tag = struct.unpack_from("<I", guid)[0]
        out["subformat_ms_tag"] = tag
        out["subformat"] = out.get("subformat") or WAVE_FORMATS.get(tag, f"0x{tag:04x}")
    codec = out.get("subformat")
    bits = struct.unpack_from("<H", body, 14)[0]
    # The union is wValidBitsPerSample for PCM, wSamplesPerBlock for compressed (ATRAC3/plus uses 1024 or 2048).
    if codec in ("ATRAC3", "ATRAC3plus") or (bits == 0 and union >= 256):
        out["samples_per_block"] = union
    else:
        out["valid_bits"] = union
    extra = body[40:]
    if extra:
        if codec == "ATRAC3plus" and len(extra) >= 4:
            unk, cfg = struct.unpack_from("<HH", extra)
            tail = {"unknown": unk, "config": f"0x{cfg:04x}"}
            if extra[4:]:
                tail["reserved"] = extra[4:].hex() if extra[4:].strip(b"\0") else "0" * (len(extra) - 4) * 2
                if not extra[4:].strip(b"\0"):
                    tail["reserved_bytes"] = len(extra) - 4
            out["atrac3plus"] = tail
        else:
            out["fmt_extra"] = extra.hex()
    return out


def wav_audio_label(fmt: dict) -> str:
    """Keep PCM labels stable ('PCM 8000 Hz, 16-bit, 2 ch'); omit '0-bit' for compressed codecs."""
    name = fmt.get("subformat") or fmt["format"]
    bits = fmt.get("bits_per_sample") or 0
    parts = [f"{name} {fmt['sample_rate']} Hz"]
    if bits:
        parts.append(f"{bits}-bit")
    parts.append(f"{fmt['channels']} ch")
    if fmt.get("samples_per_block"):
        parts.append(f"{fmt['samples_per_block']} samples/block")
    return parts[0] + (", " + ", ".join(parts[1:]) if parts[1:] else "")


def wav_duration(fmt: dict, data_len: int, fact: dict | None) -> dict:
    sr = fmt.get("sample_rate") or 0
    br = fmt.get("byte_rate") or 0
    align = fmt.get("block_align") or 0
    spb = fmt.get("samples_per_block")
    out = {}
    if br:
        out["duration_from_byte_rate_s"] = round(data_len / br, 6)
    if spb and align and sr:
        blocks = data_len // align
        out["data_blocks"] = blocks
        out["samples_from_blocks"] = blocks * spb
        out["duration_from_blocks_s"] = round(blocks * spb / sr, 6)
        if data_len % align:
            out["data_trailing_bytes"] = data_len % align
    if fact and fact.get("sample_frames") and sr:
        out["duration_s"] = round(fact["sample_frames"] / sr, 6)
        if fact.get("skip_samples"):
            out["skip_samples"] = fact["skip_samples"]
            out["duration_after_skip_s"] = round(max(fact["sample_frames"] - fact["skip_samples"], 0) / sr, 6)
    elif "duration_from_blocks_s" in out:
        out["duration_s"] = out["duration_from_blocks_s"]
    elif "duration_from_byte_rate_s" in out:
        out["duration_s"] = out["duration_from_byte_rate_s"]
    return out


def pcm_stats(fmt: dict, data: bytes) -> dict:
    ch, bits, tag = fmt["channels"], fmt["bits_per_sample"], fmt["format_tag"]
    if tag == 0xFFFE:
        tag = fmt.get("subformat_ms_tag") or 0
    if tag not in (1, 3) or bits not in (8, 16, 24, 32) or not ch:
        return {}
    bps = bits // 8
    frame = bps * ch
    n = len(data) // frame
    step = max(1, n // 200000)
    peaks, sums, cnt = [0.0] * ch, [0.0] * ch, 0
    env = []
    win = max(1, n // 64)
    for i in range(0, n, step):
        for c in range(ch):
            o = i * frame + c * bps
            s = data[o:o + bps]
            if tag == 3:
                v = struct.unpack("<f", s)[0] if bits == 32 else 0.0
            elif bits == 8:
                v = (s[0] - 128) / 128
            elif bits == 16:
                v = struct.unpack("<h", s)[0] / 32768
            elif bits == 24:
                v = int.from_bytes(s, "little", signed=True) / 8388608
            else:
                v = struct.unpack("<i", s)[0] / 2147483648
            a = abs(v)
            peaks[c] = max(peaks[c], a)
            sums[c] += v * v
        cnt += 1
    db = lambda x: round(20 * math.log10(x), 2) if x > 0 else None
    # 64-bucket loudness envelope of channel 0 → sparkline
    blocks = "▁▂▃▄▅▆▇█"
    for b0 in range(0, n, win):
        mx = 0.0
        for i in range(b0, min(n, b0 + win), max(1, win // 200)):
            o = i * frame
            s = data[o:o + bps]
            if bits == 16:
                v = abs(struct.unpack("<h", s)[0]) / 32768
            elif bits == 8:
                v = abs(s[0] - 128) / 128
            elif bits == 24:
                v = abs(int.from_bytes(s, "little", signed=True)) / 8388608
            elif tag == 3:
                v = abs(struct.unpack("<f", s)[0])
            else:
                v = abs(struct.unpack("<i", s)[0]) / 2147483648
            mx = max(mx, v)
        env.append(mx)
    spark = "".join(blocks[min(7, int(e * 8))] for e in env)
    return {"frames": n, "peak": [round(p, 6) for p in peaks], "peak_dbfs": [db(p) for p in peaks],
            "rms_dbfs": [db(math.sqrt(s / cnt)) if cnt else None for s in sums], "sampled_every_n_frames": step,
            "envelope_sparkline": spark, "silent": all(p == 0 for p in peaks)}


@register
class RiffConverter:
    id = "riff"
    name = "RIFF container (WAV / AVI / WEBP / other)"
    extensions = (".wav", ".wave", ".at3", ".avi", ".webp", ".rmi", ".sf2", ".dls")
    description = "Chunk tree with offsets; WAV fmt/fact/cue/smpl/LIST INFO decoded (incl. WAVEFORMATEXTENSIBLE + ATRAC3/ATRAC3plus), duration, per-channel peak/RMS, loudness sparkline."

    def sniff(self, head, path):
        if head[:4] in (b"RIFF", b"RIFX", b"RF64") and head[8:12] != b"RMID":
            return 0.9
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        form = data[8:12].decode("latin-1")
        info: dict = {}
        fmt = None
        audio = None
        fact = None

        def walk(start, end, depth=0):
            nonlocal fmt, audio, fact
            out, p = [], start
            while p + 8 <= end:
                cid = data[p:p + 4].decode("latin-1")
                ln = struct.unpack_from("<I", data, p + 4)[0]
                body = data[p + 8:p + 8 + ln]
                c = {"offset": p, "id": cid, "length": ln}
                if p + 8 + ln > end:
                    rep.warn(f"chunk {cid!r} at {p} overruns its parent ({ln} bytes declared)")
                if cid in ("LIST", "RIFF") and len(body) >= 4 and depth >= budget.MAX_TREE_DEPTH:
                    c["list_type"] = body[:4].decode("latin-1")
                    c["data"] = Blob(body[4:], p + 12, "list body not walked (nesting budget)")
                    budget.note(rep, "RIFF list nesting depth", budget.MAX_TREE_DEPTH, offset=p, kept="list body raw")
                elif cid in ("LIST", "RIFF") and len(body) >= 4:
                    c["list_type"] = body[:4].decode("latin-1")
                    c["children"] = walk(p + 12, min(end, p + 8 + ln), depth + 1)
                    if c["list_type"] == "INFO":
                        for ch in c["children"]:
                            info[INFO_TAGS.get(ch["id"], ch["id"])] = ch.get("text")
                elif cid == "fmt " and len(body) >= 16:
                    tag, chn, sr, br, align, bits = struct.unpack_from("<HHIIHH", body)
                    fmt = {"format_tag": tag, "format": WAVE_FORMATS.get(tag, f"0x{tag:04x}"), "channels": chn, "sample_rate": sr,
                           "byte_rate": br, "block_align": align, "bits_per_sample": bits}
                    if tag == 0xFFFE and len(body) >= 40:
                        fmt.update(decode_extensible_fmt(body))
                        if fmt.get("subformat"):
                            fmt["format"] = fmt["subformat"]
                    elif tag == 0x0270 and len(body) > 16:
                        fmt["samples_per_block"] = 1024
                        if len(body) > 18:
                            fmt["fmt_extra"] = body[18:].hex()
                    c["decoded"] = fmt
                elif cid == "data":
                    c["data"] = Blob(body, p + 8, "sample data")
                    if fmt:
                        audio = {**wav_duration(fmt, len(body), fact), **pcm_stats(fmt, body)}
                        c["decoded"] = audio
                elif cid == "fact" and len(body) >= 4:
                    fact = {"sample_frames": struct.unpack_from("<I", body)[0]}
                    if len(body) >= 8:
                        # 8-byte ATRAC fact (typical PSP): sample count + skip/delay (often 1024 or 2048).
                        fact["skip_samples"] = struct.unpack_from("<I", body, 4)[0]
                    if len(body) >= 12:
                        # 12-byte late ATRAC fact: sample count, unused/base skip, skip with implicit 184.
                        fact["base_skip_samples"] = fact["skip_samples"]
                        fact["skip_samples"] = struct.unpack_from("<I", body, 8)[0]
                    if len(body) > 12:
                        fact["trailing"] = body[12:].hex()
                    c["decoded"] = fact
                elif cid == "cue " and len(body) >= 4:
                    n = struct.unpack_from("<I", body)[0]
                    c["decoded"] = {"cues": [dict(zip(("id", "position", "chunk", "chunk_start", "block_start", "sample_offset"),
                                                      struct.unpack_from("<II4sIII", body, 4 + 24 * i))) for i in range(min(n, (len(body) - 4) // 24))]}
                    for q in c["decoded"]["cues"]:
                        q["chunk"] = q["chunk"].decode("latin-1")
                elif cid == "smpl" and len(body) >= 36:
                    v = struct.unpack_from("<9I", body)
                    loops = [dict(zip(("id", "type", "start", "end", "fraction", "play_count"), struct.unpack_from("<6I", body, 36 + 24 * i))) for i in range(min(v[7], (len(body) - 36) // 24))]
                    c["decoded"] = {"manufacturer": v[0], "product": v[1], "sample_period_ns": v[2], "midi_unity_note": v[3], "pitch_fraction": v[4],
                                    "smpte_format": v[5], "smpte_offset": v[6], "loops": loops}
                elif cid == "bext" and len(body) >= 348:
                    c["decoded"] = {"description": body[:256].split(b"\0")[0].decode("latin-1"), "originator": body[256:288].split(b"\0")[0].decode("latin-1"),
                                    "date": body[320:330].decode("latin-1"), "time": body[330:338].decode("latin-1"),
                                    "time_reference": struct.unpack_from("<Q", body, 338)[0]}
                elif depth and all(32 <= x < 127 or x == 0 for x in body[:200]) and body:
                    c["text"] = body.split(b"\0")[0].decode("latin-1")
                elif cid == "avih" and len(body) >= 40:
                    v = struct.unpack_from("<10I", body)
                    c["decoded"] = {"us_per_frame": v[0], "fps": round(1e6 / v[0], 3) if v[0] else None, "total_frames": v[4], "streams": v[6], "width": v[8], "height": v[9]}
                elif cid == "strh" and len(body) >= 48:
                    c["decoded"] = {"type": body[:4].decode("latin-1"), "handler": body[4:8].decode("latin-1", "replace"),
                                    "rate": struct.unpack_from("<I", body, 24)[0] / max(1, struct.unpack_from("<I", body, 20)[0]),
                                    "length": struct.unpack_from("<I", body, 32)[0]}
                elif cid in ("VP8 ", "VP8L", "VP8X") and form == "WEBP":
                    if cid == "VP8X" and len(body) >= 10:
                        c["decoded"] = {"flags": body[0], "width": 1 + int.from_bytes(body[4:7], "little"), "height": 1 + int.from_bytes(body[7:10], "little")}
                    elif cid == "VP8L" and len(body) >= 5:
                        b = int.from_bytes(body[1:5], "little")
                        c["decoded"] = {"width": (b & 0x3FFF) + 1, "height": ((b >> 14) & 0x3FFF) + 1, "lossless": True}
                    elif cid == "VP8 " and len(body) >= 10:
                        c["decoded"] = {"width": struct.unpack_from("<H", body, 6)[0] & 0x3FFF, "height": struct.unpack_from("<H", body, 8)[0] & 0x3FFF}
                    c["data"] = Blob(body, p + 8)
                else:
                    c["data"] = Blob(body, p + 8)
                out.append(c)
                p += 8 + ln + (ln & 1)
            if p < end and depth == 0:
                rep.unparsed.append(Blob(data[p:end], p, "trailing bytes inside RIFF"))
            return out
        riff_len = struct.unpack("<I", data[4:8].ljust(4, b"\0"))[0]
        end = min(len(data), 8 + riff_len)
        chunks = walk(12, end)
        if end < len(data):
            rep.unparsed.append(Blob(data[end:], end, "bytes after the RIFF chunk"))
            rep.warn(f"{len(data) - end} bytes after the RIFF chunk")
        rep.data = {"form": form, "riff_length": riff_len, "chunks": chunks, "info": info}
        rep.summary = {"form": form, "chunks": [c["id"] for c in chunks], **({"title": info["title"]} if info.get("title") else {})}
        # If 'fact' followed 'data', recompute duration now that fact is known.
        if fmt and fact and audio is not None:
            data_len = next((c["length"] for c in chunks if c["id"] == "data"), 0)
            audio.update(wav_duration(fmt, data_len, fact))
            for c in chunks:
                if c["id"] == "data" and isinstance(c.get("decoded"), dict):
                    c["decoded"].update({k: audio[k] for k in audio if k != "envelope_sparkline"})
                    break
        if fmt:
            rep.summary.update({"audio": wav_audio_label(fmt)})
        if audio:
            keep = ("duration_s", "duration_from_blocks_s", "duration_after_skip_s", "data_blocks",
                    "skip_samples", "peak_dbfs", "rms_dbfs")
            rep.summary.update({k: audio[k] for k in keep if k in audio})
        def rows(cs, d=0):
            for c in cs:
                yield {"offset": c["offset"], "chunk": "  " * d + c["id"] + (f" ({c['list_type']})" if "list_type" in c else ""), "length": c["length"],
                       "decoded": (c.get("text") or ", ".join(f"{k}={v}" for k, v in (c.get("decoded") or {}).items() if not isinstance(v, (list, dict))))[:300]}
                yield from rows(c.get("children", []), d + 1)
        rep.markdown_sections.append(("Chunks", table(list(rows(chunks)), opts)))
        if audio and audio.get("envelope_sparkline"):
            rep.markdown_sections.append(("Loudness envelope (channel 1, 64 buckets)", f"`{audio['envelope_sparkline']}`"))
        rep._md_skip_full = True
        return rep
