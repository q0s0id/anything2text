"""Fallback converter for any file: type sniffing, text, strings, hexdump.

Lossless: text files keep their full text; binary files keep every byte as a
blob, plus extracted strings and statistics to help a reader.
"""
from __future__ import annotations

import math
from collections import Counter

from ..core import Blob, Report, decode_text, hexdump, iter_strings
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
        ent = entropy(data)
        strings = [{"offset": o, "encoding": e, "text": s} for o, e, s in iter_strings(data, 5)]
        rep.summary.update({
            "kind": "binary", "size": len(data), "entropy_bits_per_byte": round(ent, 4),
            "entropy_hint": "compressed/encrypted" if ent > 7.5 else ("structured binary" if ent > 4 else "sparse/low entropy"),
            "strings_found": len(strings),
        })
        rep.data = {"strings": strings[:20000]}
        rep.unparsed.append(Blob(data, 0, "file"))
        rep.markdown_sections.append(("Hex preview", "```text\n" + hexdump(data, limit=512) + "\n```"))
        return rep
