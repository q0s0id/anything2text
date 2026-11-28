"""Resource budgets for hostile input (decompression bombs, huge header-declared sizes, cyclic structures).

Every limit is far above what a valid file of the sample corpus needs, so real files convert
exactly as before; hostile files finish in bounded time/memory and say what was cut:
``rep.warnings`` gets a ``"budget exceeded: ..."`` line and ``rep.stats["budget_exceeded"]`` a
``{"what", "limit", ...}`` record. Data is never dropped silently: whatever is not decoded stays
as raw bytes (the compressed input is still in the report).

One budget state is shared by a top-level conversion and all its nested child conversions
(contextvar, created by ``registry.convert_bytes``).
"""
from __future__ import annotations

import bz2
import contextlib
import contextvars
import lzma
import zlib

# one decompressed stream (zip member, gzip/bz2/xz payload, PNG IDAT, zlib chunk...); a caller that knows the
# exact valid size from validated header fields (PNG IDAT of an image under MAX_DECODE_PIXELS) may raise it
# for that stream with ``floor`` up to MAX_INFLATE_EXPECTED
MAX_INFLATE_STREAM = 128 << 20
MAX_INFLATE_EXPECTED = 160 << 20
# all decompressed streams of one top-level conversion, nested children included
MAX_INFLATE_TOTAL = 512 << 20
# nested child reports (archive members, embedded images...) of one top-level conversion
MAX_CHILD_REPORTS = 20000
# pixels decoded by the pure-Python image decoders (PNG/GIF previews, FLA/SWF bitmaps)
MAX_DECODE_PIXELS = 16_000_000
# recursion depth of tree walkers (MP4 boxes, EBML masters, RIFF lists, ISO/UDF directories, SWF sprites)
MAX_TREE_DEPTH = 64
# entries materialised from one header-declared count (sample tables, index arrays, ...)
MAX_TABLE_ENTRIES = 2_000_000
# events decoded in full detail per file (MIDI all tracks, FLP event stream); the rest stays raw bytes
MAX_EVENTS = 500_000
# native helper programs (q0dump bridge): wall clock, address space, captured stdout
BRIDGE_TIMEOUT_S = 300
BRIDGE_MAX_MEMORY = 4 << 30
BRIDGE_MAX_OUTPUT = 1 << 30
# budget records kept per report (further hits are only counted in stats["budget_exceeded_more"])
MAX_NOTES = 50


class _State:
    __slots__ = ("inflated", "children")

    def __init__(self):
        self.inflated = 0
        self.children = 0


_STATE: contextvars.ContextVar = contextvars.ContextVar("a2t_budget", default=None)


@contextlib.contextmanager
def scope():
    """Open a budget for a top-level conversion (no-op when one is already open)."""
    if _STATE.get() is not None:
        yield _STATE.get()
        return
    tok = _STATE.set(_State())
    try:
        yield _STATE.get()
    finally:
        _STATE.reset(tok)


def _state() -> _State:
    s = _STATE.get()
    if s is None:  # direct use of a converter without the registry: private budget per call
        s = _State()
    return s


def note(rep, what: str, limit, **extra) -> None:
    """Record a budget hit on a report (warning line + structured stats record)."""
    rec = {"what": what, "limit": limit, **extra}
    lst = rep.stats.setdefault("budget_exceeded", [])
    if len(lst) >= MAX_NOTES:
        rep.stats["budget_exceeded_more"] = rep.stats.get("budget_exceeded_more", 0) + 1
        return
    if rec not in lst:
        lst.append(rec)
        rep.warn(f"budget exceeded: {what} (limit {limit})" + "".join(f"; {k}={v}" for k, v in extra.items()))


def inflate_cap(max_out: int | None = None, floor: int | None = None) -> int:
    """Output cap for the next stream: min(stream cap, caller cap, remaining total budget).
    ``floor``: header-validated expected size that may lift the stream cap (up to MAX_INFLATE_EXPECTED)."""
    s = _state()
    stream = max(MAX_INFLATE_STREAM, min(floor or 0, MAX_INFLATE_EXPECTED))
    cap = min(stream, MAX_INFLATE_TOTAL - s.inflated)
    if max_out is not None:
        cap = min(cap, max_out)
    return max(cap, 0)


def remaining() -> int:
    """Bytes left in the per-conversion decompression total."""
    return max(MAX_INFLATE_TOTAL - _state().inflated, 0)


def charge(n: int) -> None:
    _state().inflated += n


class Inflated(bytes):
    """Decompressed bytes + ``truncated`` (budget hit with more output pending), ``eof``, ``unused_data``."""
    truncated: bool = False
    eof: bool = True
    unused_data: bytes = b""
    cap: int = 0
    budget_hit: bool = False  # truncated by the budget (not by the caller's own max_out)


def _result(out, cap, eof, truncated, unused=b"", max_out=None) -> Inflated:
    r = Inflated(out)
    r.cap, r.eof, r.truncated, r.unused_data = cap, bool(eof), bool(truncated), unused
    r.budget_hit = r.truncated and (max_out is None or cap < max_out)
    charge(len(out))
    return r


def inflate(data: bytes, wbits: int = 15, max_out: int | None = None, strict: bool = False, floor: int | None = None) -> Inflated:
    """zlib/deflate decompress with a budget. ``strict``: behave like ``zlib.decompress`` (raise
    zlib.error on a stream that ends early) unless the stop was the budget/``max_out`` cap.
    Damaged data raises zlib.error as before."""
    cap = inflate_cap(max_out, floor)
    d = zlib.decompressobj(wbits)
    if cap <= 0:
        return _result(b"", 0, False, bool(data), max_out=max_out)
    out = d.decompress(data, cap)
    truncated = False
    if not d.eof and len(out) >= cap:
        try:
            truncated = bool(d.copy().decompress(d.unconsumed_tail, 1))
        except zlib.error:
            truncated = False
    if strict and not d.eof and not truncated:
        raise zlib.error("Error -5 while decompressing data: incomplete or truncated stream")
    return _result(out, cap, d.eof, truncated, d.unused_data, max_out)


def inflate_at(buf: bytes, start: int, wbits: int = -15, max_out: int | None = None, feed: int = 1 << 16):
    """Inflate one stream that starts at ``buf[start]`` without copying the rest of the buffer
    (linear in the stream size even with 100k concatenated members). Returns (Inflated, end_offset)
    where end_offset is the absolute offset just after the deflate stream (or where input ran out)."""
    cap = inflate_cap(max_out)
    d = zlib.decompressobj(wbits)
    mv = memoryview(buf)
    out = bytearray()
    p = start
    while p < len(buf) and not d.eof and len(out) < cap:
        piece = mv[p:p + feed]
        out += d.decompress(piece, cap - len(out))
        if d.eof:
            p += len(piece) - len(d.unused_data)
        else:
            p += len(piece) - len(d.unconsumed_tail)
    truncated = False
    if not d.eof and len(out) >= cap:
        try:
            truncated = bool(d.copy().decompress(bytes(mv[p:p + feed]), 1))
        except zlib.error:
            truncated = False
    return _result(bytes(out), cap, d.eof, truncated, b"", max_out), p


def decompress_bz2(data: bytes, max_out: int | None = None) -> Inflated:
    """``bz2.decompress`` (multi-stream, same errors) with a budget."""
    cap = inflate_cap(max_out)
    out = bytearray()
    first = True
    truncated = eof = False
    while data:
        if len(out) >= cap:
            truncated = True
            break
        dec = bz2.BZ2Decompressor()
        try:
            out += dec.decompress(data, cap - len(out))
        except OSError:
            if not first:
                break
            raise
        first = False
        if not dec.eof:
            if len(out) >= cap:
                truncated = True
                break
            raise ValueError("Compressed data ended before the end-of-stream marker was reached")
        eof = True
        data = dec.unused_data
    return _result(bytes(out), cap, eof and not truncated, truncated, max_out=max_out)


def decompress_lzma(data: bytes, max_out: int | None = None, fmt=lzma.FORMAT_AUTO, filters=None) -> Inflated:
    """``lzma.decompress`` (multi-stream, same errors) with a budget. FORMAT_RAW: one decompressor,
    no end-of-stream check (the way zip/SWF LZMA payloads are read)."""
    cap = inflate_cap(max_out)
    if fmt == lzma.FORMAT_RAW:
        dec = lzma.LZMADecompressor(fmt, filters=filters)
        out = dec.decompress(data, cap) if cap > 0 else b""
        return _result(out, cap, dec.eof, not dec.eof and len(out) >= cap and not dec.needs_input, max_out=max_out)
    out = bytearray()
    first = True
    truncated = False
    while True:
        if len(out) >= cap:
            truncated = True
            break
        dec = lzma.LZMADecompressor(fmt, filters=filters)
        try:
            out += dec.decompress(data, cap - len(out))
        except lzma.LZMAError:
            if not first:
                break
            raise
        first = False
        if not dec.eof:
            if len(out) >= cap:
                truncated = True
                break
            raise lzma.LZMAError("Compressed data ended before the end-of-stream marker was reached")
        data = dec.unused_data
        if not data:
            break
    return _result(bytes(out), cap, not truncated, truncated, max_out=max_out)


def take_child() -> bool:
    """Reserve one nested child report; False when the per-conversion child budget is spent."""
    s = _state()
    if s.children >= MAX_CHILD_REPORTS:
        return False
    s.children += 1
    return True


def decompress_zstd(data: bytes, max_out: int | None = None) -> Inflated:
    """Pure-Python zstd (all frames, skippable frames skipped, checksums verified) with a budget.
    Damaged data raises ``a2t.zstd.ZstdError`` (a ValueError)."""
    from . import zstd
    cap = inflate_cap(max_out)
    try:
        out = zstd.decompress(data, max_output=cap)
    except zstd.ZstdBudgetError as e:
        return _result(e.partial, cap, False, True, max_out=max_out)
    return _result(out, cap, True, False, max_out=max_out)


def _native_brotli():
    """The ``brotli`` / ``brotlicffi`` module when installed and able to cap its output (process(...,
    output_buffer_limit=)); None otherwise. Only an accelerator: results equal the pure-Python decoder's."""
    for name in ("brotli", "brotlicffi"):
        try:
            mod = __import__(name)
            dec = mod.Decompressor()
            dec.process(b"", output_buffer_limit=1)
            return mod
        except Exception:
            continue
    return None


def decompress_brotli(data: bytes, max_out: int | None = None) -> Inflated:
    """Brotli (RFC 7932) with a budget: the pure-Python ``a2t.brotli`` decoder, or the native module when
    installed (faster; damaged streams are re-run through the pure decoder for the error message).
    Damaged data raises ``a2t.brotli.BrotliError`` (a ValueError). ``unused_data``: bytes after the stream."""
    from . import brotli
    cap = inflate_cap(max_out)
    if cap <= 0:
        return _result(b"", 0, False, bool(data), max_out=max_out)
    mod = _native_brotli() if len(data) > (64 << 10) else None
    if mod is not None:
        try:
            dec = mod.Decompressor()
            out = bytearray(dec.process(data, output_buffer_limit=cap + 1))
            while len(out) <= cap and not dec.is_finished() and not dec.can_accept_more_data():
                out += dec.process(b"", output_buffer_limit=cap + 1 - len(out))
            if len(out) > cap:
                return _result(bytes(out[:cap]), cap, False, True, max_out=max_out)
            if dec.is_finished():
                return _result(bytes(out), cap, True, False, max_out=max_out)
        except Exception:
            pass  # fall through: the pure decoder gives the precise error (or trailing-data handling)
    try:
        out, used, _info = brotli.decompress_ex(data, max_output=cap)
    except brotli.BrotliBudgetError as e:
        return _result(e.partial, cap, False, True, max_out=max_out)
    return _result(out, cap, True, False, bytes(data[used:]), max_out)
