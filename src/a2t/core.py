"""Core data model shared by every converter.

Lossless principle: a converter decodes what it understands into structured
data, and anything it does not understand is still carried as raw bytes
(a :class:`Blob`, with its file offset) so no information is dropped.
"""
from __future__ import annotations

import base64
import hashlib
import math
import struct
from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any, Iterable


@dataclass
class Options:
    """How a report is serialised.

    blob_mode: "base64" (default, compact, lossless), "hex" (lossless), or
    "summary" (length + sha256 + preview only; NOT lossless, opt-in).
    max_blob_bytes: blobs larger than this are summarised even in lossless
    modes (None = no limit). md_preview_bytes: bytes shown in Markdown.
    """

    blob_mode: str = "base64"
    max_blob_bytes: int | None = None
    md_preview_bytes: int = 64
    md_max_rows: int = 2000
    md_max_depth: int = 12
    use_bridge: bool = True  # allow native helper programs (e.g. q0dump)
    extract_dir: str | None = None  # write embedded blobs as files here
    max_table_rows: int | None = 100000  # SQLite: rows dumped per table (None = all)
    passwords: tuple = ()  # extra passwords to try on encrypted documents (Office 97-2003 + 2007+, PDF); defaults are always tried


class Blob:
    """Raw bytes that were not (or not only) semantically decoded."""

    __slots__ = ("data", "offset", "label", "note")

    def __init__(self, data: bytes, offset: int | None = None, label: str | None = None, note: str | None = None):
        self.data = bytes(data)
        self.offset = offset
        self.label = label
        self.note = note

    def __len__(self) -> int:
        return len(self.data)

    def __repr__(self) -> str:
        return f"Blob({len(self.data)} bytes @ {self.offset})"

    def to_json(self, opts: Options) -> dict:
        d: dict[str, Any] = {"$blob": True, "length": len(self.data)}
        if self.offset is not None:
            d["offset"] = self.offset
        if self.label:
            d["label"] = self.label
        if self.note:
            d["note"] = self.note
        d["sha256"] = hashlib.sha256(self.data).hexdigest()
        too_big = opts.max_blob_bytes is not None and len(self.data) > opts.max_blob_bytes
        if opts.blob_mode == "summary" or too_big:
            d["preview_hex"] = self.data[:32].hex()
            d["truncated"] = True
        elif opts.blob_mode == "hex":
            d["hex"] = self.data.hex()
        else:
            d["base64"] = base64.b64encode(self.data).decode("ascii")
        return d


class Coverage:
    """Tracks which byte ranges of a buffer a parser has explained."""

    def __init__(self, size: int):
        self.size = size
        self.ranges: list[tuple[int, int, str]] = []

    def mark(self, start: int, length: int, label: str = "") -> None:
        if length > 0:
            self.ranges.append((start, start + length, label))

    def gaps(self) -> list[tuple[int, int]]:
        spans = sorted((a, b) for a, b, _ in self.ranges)
        out, pos = [], 0
        for a, b in spans:
            if a > pos:
                out.append((pos, a))
            pos = max(pos, b)
        if pos < self.size:
            out.append((pos, self.size))
        return out

    def covered_bytes(self) -> int:
        return self.size - sum(b - a for a, b in self.gaps())


@dataclass
class Report:
    """The result of converting one file."""

    format_id: str
    format_name: str
    source: dict = field(default_factory=dict)
    summary: dict = field(default_factory=dict)
    data: Any = field(default_factory=dict)
    unparsed: list = field(default_factory=list)  # list[Blob] of bytes not decoded
    warnings: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    markdown_sections: list = field(default_factory=list)  # list[(title, markdown_text)]
    children: list = field(default_factory=list)  # nested reports (archives etc.)
    _md_skip_full: bool = False  # converter already rendered every detail in markdown_sections

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)

    def to_json(self, opts: Options | None = None) -> dict:
        from . import __version__

        opts = opts or Options()
        d = {
            "anything2text": __version__,
            "format": {"id": self.format_id, "name": self.format_name},
            "source": self.source,
            "summary": self.summary,
            "warnings": self.warnings,
            "errors": self.errors,
            "stats": self.stats,
            "data": self.data,
            "unparsed": self.unparsed,
        }
        if self.children:
            d["children"] = [c.to_json(opts) for c in self.children]
        return jsonable(d, opts)


def jsonable(obj: Any, opts: Options) -> Any:
    """Recursively turn converter output into JSON-safe values."""
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        if math.isnan(obj):
            return "NaN"
        if math.isinf(obj):
            return "Infinity" if obj > 0 else "-Infinity"
        return obj
    if isinstance(obj, Blob):
        return obj.to_json(opts)
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return Blob(bytes(obj)).to_json(opts)
    if isinstance(obj, dict):
        return {str(k): jsonable(v, opts) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [jsonable(v, opts) for v in obj]
    if isinstance(obj, Report):
        return obj.to_json(opts)
    if is_dataclass(obj):
        return {f.name: jsonable(getattr(obj, f.name), opts) for f in fields(obj)}
    if hasattr(obj, "to_json"):
        return jsonable(obj.to_json(), opts)
    return repr(obj)


class EOFError_(Exception):
    pass


class BinReader:
    """Little/big-endian binary reader with offset tracking."""

    def __init__(self, data: bytes, pos: int = 0, end: int | None = None, big: bool = False):
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else end
        self.big = big

    @property
    def remaining(self) -> int:
        return self.end - self.pos

    def eof(self) -> bool:
        return self.pos >= self.end

    def read(self, n: int) -> bytes:
        if n < 0 or self.pos + n > self.end:
            raise EOFError_(f"need {n} bytes at offset {self.pos}, only {self.end - self.pos} left")
        b = self.data[self.pos : self.pos + n]
        self.pos += n
        return b

    def peek(self, n: int) -> bytes:
        return self.data[self.pos : min(self.pos + n, self.end)]

    def skip(self, n: int) -> None:
        self.read(n)

    def _unpack(self, fmt: str, n: int):
        return struct.unpack(("<" if not self.big else ">") + fmt, self.read(n))[0]

    def u8(self) -> int:
        return self.read(1)[0]

    def i8(self) -> int:
        return self._unpack("b", 1)

    def u16(self) -> int:
        return self._unpack("H", 2)

    def i16(self) -> int:
        return self._unpack("h", 2)

    def u24(self) -> int:
        b = self.read(3)
        return int.from_bytes(b, "big" if self.big else "little")

    def u32(self) -> int:
        return self._unpack("I", 4)

    def i32(self) -> int:
        return self._unpack("i", 4)

    def u64(self) -> int:
        return self._unpack("Q", 8)

    def i64(self) -> int:
        return self._unpack("q", 8)

    def f32(self) -> float:
        return self._unpack("f", 4)

    def f64(self) -> float:
        return self._unpack("d", 8)

    def leb128(self, max_bits: int = 64) -> int:
        value, shift = 0, 0
        while True:
            b = self.u8()
            value |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                return value
            if shift >= max_bits + 7:
                raise ValueError(f"varint too long at {self.pos}")

    def zigzag(self) -> int:
        v = self.leb128(32)
        return (v >> 1) ^ -(v & 1)

    def vlq_be(self) -> int:
        """MIDI-style big-endian 7-bit variable length quantity."""
        value = 0
        for _ in range(4):
            b = self.u8()
            value = (value << 7) | (b & 0x7F)
            if not b & 0x80:
                return value
        raise ValueError(f"VLQ longer than 4 bytes at {self.pos}")

    def cstr(self, encoding: str = "latin-1") -> str:
        i = self.data.index(b"\0", self.pos, self.end)
        s = self.data[self.pos : i].decode(encoding, "replace")
        self.pos = i + 1
        return s


def hexdump(data: bytes, base: int = 0, width: int = 16, limit: int | None = None) -> str:
    """Classic offset/hex/ascii dump."""
    lines = []
    view = data if limit is None else data[:limit]
    for i in range(0, len(view), width):
        chunk = view[i : i + width]
        hx = " ".join(f"{b:02x}" for b in chunk)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{base + i:08x}  {hx:<{width * 3 - 1}}  |{asc}|")
    if limit is not None and len(data) > limit:
        lines.append(f"... ({len(data) - limit} more bytes)")
    return "\n".join(lines)


def printable_ratio(data: bytes) -> float:
    if not data:
        return 1.0
    good = sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13))
    return good / len(data)


def decode_text(data: bytes) -> tuple[str, str] | None:
    """Best-effort text decode: returns (text, encoding) or None for binary."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace"), "utf-8-sig"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace"), "utf-16"
    if b"\0" in data[:4096]:
        # Might be UTF-16 without BOM
        if len(data) >= 4 and data[1] == 0 and data[3] == 0 and data[0] != 0:
            try:
                t = data.decode("utf-16-le")
                if printable_ratio(t[:2000].encode("utf-8", "ignore")) > 0.9:
                    return t, "utf-16-le"
            except UnicodeDecodeError:
                pass
        return None
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    if printable_ratio(data[:65536]) > 0.95:
        return data.decode("cp1252", "replace"), "cp1252"
    return None


def iter_strings(data: bytes, min_len: int = 4) -> Iterable[tuple[int, str, str]]:
    """Yield (offset, encoding, text) for ASCII and UTF-16LE runs (maximal runs of >= min_len
    printable characters; all ASCII runs first, then UTF-16LE). Regex-based: linear at C speed."""
    import re
    for m in re.finditer(rb"[\x20-\x7e]{%d,}" % min_len, data):
        yield m.start(), "ascii", m.group().decode("ascii")
    for m in re.finditer(rb"(?:[\x20-\x7e]\x00){%d,}" % min_len, data):
        yield m.start(), "utf-16le", m.group().decode("utf-16-le")


def partial_convert(fn):
    """Decorator for ``convert(self, rep, data, path, opts)``: on damaged input keep what was decoded,
    record the error on the report (no generic fallback) and keep the whole file as one raw blob."""
    import functools

    @functools.wraps(fn)
    def convert(self, data, path, opts):
        rep = Report(self.id, self.name)
        try:
            fn(self, rep, data, path, opts)
        except Exception as e:  # noqa: BLE001
            rep.errors.append({"converter": self.id, "error": f"{type(e).__name__}: {e}", "partial": True})
            rep.warn(f"{self.name}: damaged or unsupported structure, partial result; whole file kept raw")
            rep.unparsed = [Blob(data, 0, "file (damaged; raw)")]
        return rep
    return convert
