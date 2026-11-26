"""Fallback converter for any file: type sniffing, text, strings, hexdump.

Lossless: text files keep their full text; binary files keep every byte as a
blob, plus extracted strings and statistics to help a reader.
"""
from __future__ import annotations

import math
from collections import Counter

from ..core import Blob, Report, decode_text, hexdump, iter_strings
from .. import budget
from ..markdown import esc
from ..registry import register

# (offset, magic bytes, description)
SIGNATURES = [
    (0, b"\x89PNG\r\n\x1a\n", "PNG image"),
    (0, b"\xff\xd8\xff", "JPEG image"),
    (0, b"GIF87a", "GIF image"), (0, b"GIF89a", "GIF image"),
    (0, b"RIFF", "RIFF container (WAV/AVI/WEBP)"),
    (0, b"PK\x03\x04", "ZIP archive"), (0, b"PK\x05\x06", "ZIP archive (empty)"),
    (0, b"\x1f\x8b", "gzip"), (0, b"BZh", "bzip2"), (0, b"\xfd7zXZ\x00", "xz"),
    (0, b"7z\xbc\xaf\x27\x1c", "7-Zip"), (0, b"Rar!\x1a\x07", "RAR"),
    (0, b"%PDF", "PDF document"), (0, b"\x7fELF", "ELF executable"),
    (0, b"MZ", "DOS/Windows executable"), (0, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "OLE2 compound file"),
    (0, b"MThd", "Standard MIDI file"), (0, b"FLhd", "FL Studio project"),
    (0, b"Q0S\0", "q0idmation q0s movie"), (0, b"Q1S\0", "q0idmation q1s project"),
    (0, b"QVM\0", "q0vm bytecode"), (0, b"OggS", "Ogg"), (0, b"fLaC", "FLAC"),
    (0, b"ID3", "MP3 (ID3)"), (0, b"FWS", "SWF (uncompressed)"), (0, b"CWS", "SWF (zlib)"),
    (0, b"ZWS", "SWF (LZMA)"), (4, b"ftyp", "ISO media (MP4/MOV)"), (0, b"\x1aE\xdf\xa3", "Matroska/WebM"),
    (0, b"SQLite format 3\0", "SQLite database"), (0, b"wOFF", "WOFF font"), (0, b"OTTO", "OpenType font"),
    (0, b"\x00\x01\x00\x00", "TrueType font (or other)"), (0, b"BM", "BMP image"),
    (0, b"8BPS", "Photoshop PSD"), (0, b"\xca\xfe\xba\xbe", "Java class / Mach-O fat"),
]


def sniff_magic(data: bytes) -> list[str]:
    return [d for off, m, d in SIGNATURES if data[off : off + len(m)] == m]


def entropy(data: bytes) -> float:
    if not data:
        return 0.0
    c = Counter(data)
    n = len(data)
    return -sum(v / n * math.log2(v / n) for v in c.values())


def text_report(rep: Report, text: str, enc: str) -> None:
    lines = text.splitlines()
    rep.summary.update({
        "kind": "text", "encoding": enc, "characters": len(text), "lines": len(lines),
        "line_endings": "CRLF" if "\r\n" in text else ("CR" if "\r" in text else "LF"),
    })
    rep.data = {"text": text}
    fence = "````" if "```" in text else "```"
    rep.markdown_sections.append(("Content", f"{fence}text\n{text}\n{fence}"))


@register
class GenericConverter:
    id = "generic"
    name = "Generic file"
    extensions = ()
    description = "Any file: text extraction, magic sniffing, strings, entropy, full raw bytes."

    def sniff(self, head: bytes, path: str) -> float:
        return 0.01

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        magic = sniff_magic(data)
        if magic:
            rep.summary["detected_type"] = magic
        t = decode_text(data)
        if t is not None:
            text_report(rep, *t)
            rep.stats["coverage"] = "100% (text)"
            return rep
        analyse_binary(rep, data, path, opts)
        return rep


def analyse_binary(rep: Report, data: bytes, path: str, opts, carve_children: bool = True) -> None:
    """Unknown-binary analysis: carving (children + raw gaps), entropy map, histogram,
    structure hints, strings, media hints. Every byte stays in the report (gaps as raw blobs,
    carved payloads as child reports, or the whole file as one blob when nothing was carved)."""
    from . import binscan
    ent = binscan.entropy(data)
    strs, total_strings = binscan.strings(data, 5)
    rep.summary.update({
        "kind": "binary", "size": len(data), "entropy_bits_per_byte": round(ent, 4),
        "entropy_hint": "compressed/encrypted" if ent > 7.5 else ("structured binary" if ent > 4 else "sparse/low entropy"),
        "strings_found": total_strings,
    })
    emap = binscan.entropy_map(data)
    hints = binscan.structure_hints(data)
    media = binscan.media_hints(data, path)
    hits, cstats = binscan.carve(data) if carve_children else ([], {})
    rep.data = {"strings": strs, "entropy_map": emap, "byte_histogram": binscan.histogram(data),
                "structure_hints": hints}
    if media:
        rep.data["media_hints"] = media
        rep.summary["media_hints"] = [m["kind"] for m in media]
    if len(strs) < total_strings:
        budget.note(rep, "strings listed", len(strs), total=total_strings, kept="all bytes in raw blobs")
    rep.summary["regions"] = emap["bytes_per_class"]
    if "record_size_guess" in hints:
        rep.summary["record_size_guess"] = hints["record_size_guess"]
    if hints.get("endianness_guess", {}).get("guess") not in (None, "unclear"):
        rep.summary["endianness_guess"] = hints["endianness_guess"]["guess"]
    if hits:
        from .containers import convert_child
        carved = []
        pos = 0
        for h in hits:
            off, end = h["offset"], h["end"]
            if off > pos:
                rep.unparsed.append(Blob(data[pos:off], pos, "gap (not carved)"))
            payload = data[off:end]
            entry = {k: h[k] for k in ("offset", "length", "kind", "extension", "length_source")}
            entry.update(h["info"])
            child_bytes, name = payload, f"{path}@0x{off:x}.{h['extension']}"
            if h["extension"] == "zlib":
                try:
                    inf = budget.inflate(payload)
                    child_bytes, name = bytes(inf), f"{path}@0x{off:x}.zlib.inflated"
                    rep.unparsed.append(Blob(payload, off, "zlib stream (compressed form; inflated child)"))
                except Exception as e:
                    entry["inflate_error"] = str(e)
            child = convert_child(child_bytes, name, opts)
            child.source.setdefault("carved_offset", off)
            child.source.setdefault("carved_length", len(payload))
            entry["child"] = len(rep.children)
            entry["detected"] = child.format_id
            rep.children.append(child)
            carved.append(entry)
            pos = end
        if pos < len(data):
            rep.unparsed.append(Blob(data[pos:], pos, "gap (not carved)"))
        rep.data["carved"] = carved
        rep.summary["embedded_payloads"] = len(carved)
        rep.summary["embedded_kinds"] = dict(Counter(e["kind"] for e in carved))
        rep.stats["carve"] = cstats
        if cstats.get("hit_budget_exhausted"):
            budget.note(rep, "carved payloads", binscan.MAX_HITS, kept="rest as raw gap")
        rows = [f"| 0x{e['offset']:x} | {e['length']} | {esc(e['kind'])} | {e['length_source']} | {e['detected']} |"
                for e in carved[:200]]
        rep.markdown_sections.append(("Embedded payloads (carved)", "| offset | length | kind | length from | converted as |\n"
                                      "|---|---|---|---|---|\n" + "\n".join(rows)))
    else:
        rep.unparsed.append(Blob(data, 0, "file"))
    runs = emap["runs"]
    rows = [f"| 0x{r['offset']:x} | {r['length']} | {r['class']} | {r['entropy_mean']} |" for r in runs[:200]]
    rep.markdown_sections.append(("Entropy map", f"block size {emap['block_size']}\n\n| offset | length | class | mean entropy |\n"
                                  "|---|---|---|---|\n" + "\n".join(rows)))
    hl = [f"- endianness guess: {hints.get('endianness_guess', {}).get('guess', 'n/a')}"]
    if hints.get("record_size_candidates"):
        hl.append("- repeating record size candidates (autocorrelation): " +
                  ", ".join(f"{c['lag']} ({c['match_ratio']})" for c in hints["record_size_candidates"]))
    for t in hints.get("offset_tables", [])[:10]:
        hl.append(f"- possible offset table ({t['type']}) at 0x{t['offset']:x}: {t['entries']} entries {t['first']}..{t['last']}")
    for m in media:
        hl.append(f"- {m['kind']} " + ", ".join(f"{k}={v}" for k, v in m.items() if k != "kind"))
    rep.markdown_sections.append(("Structure hints", "\n".join(hl)))
    if strs:
        rep.markdown_sections.append(("Strings (first 200)", "\n".join(
            f"- 0x{s['offset']:x} [{s['encoding']}] {esc(s['text'][:200])}" for s in strs[:200])))
    rep.markdown_sections.append(("Hex preview", "```text\n" + hexdump(data, limit=512) + "\n```"))
