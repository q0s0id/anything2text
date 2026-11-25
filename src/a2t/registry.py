"""Pluggable converter registry.

A converter is a class with:
  id, name, extensions (tuple of ".ext"), description
  sniff(head: bytes, path: str) -> float   (0 = no, 1 = certain)
  convert(data: bytes, path: str, opts: Options) -> Report
"""
from __future__ import annotations

import hashlib
import importlib
import os
import time
from typing import Callable

from .core import Options, Report

_REGISTRY: list = []
_LOADED = False

FORMAT_MODULES = [
    "a2t.formats.q0",
    "a2t.formats.midi",
    "a2t.formats.flp",
    "a2t.formats.fla",
    "a2t.formats.qvs",
    "a2t.formats.containers",
    "a2t.formats.generic",
]


def register(cls):
    _REGISTRY.append(cls())
    return cls


def _load() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    for mod in FORMAT_MODULES:
        importlib.import_module(mod)


def all_converters() -> list:
    _load()
    return list(_REGISTRY)


def get(conv_id: str):
    for c in all_converters():
        if c.id == conv_id:
            return c
    raise KeyError(f"no converter with id {conv_id!r}")


def pick(data: bytes, path: str, forced: str | None = None):
    """Choose the best converter: content sniffing first, extension second."""
    if forced:
        return get(forced)
    head = data[:65536]
    ext = os.path.splitext(path)[1].lower()
    best, best_score = None, 0.0
    for c in all_converters():
        try:
            score = float(c.sniff(head, path))
        except Exception:
            score = 0.0
        if ext and ext in getattr(c, "extensions", ()):  # extension is a hint
            score += 0.25
        if score > best_score:
            best, best_score = c, score
    if best is None or best_score < 0.3:
        return get("generic")
    return best


def source_info(data: bytes, path: str) -> dict:
    st = None
    try:
        st = os.stat(path)
    except OSError:
        pass
    info = {
        "path": path,
        "name": os.path.basename(path),
        "extension": os.path.splitext(path)[1].lower(),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "md5": hashlib.md5(data).hexdigest(),
    }
    if st is not None:
        info["mtime"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime))
    return info


def convert_bytes(data: bytes, path: str = "<bytes>", opts: Options | None = None, forced: str | None = None) -> Report:
    opts = opts or Options()
    conv = pick(data, path, forced)
    t0 = time.perf_counter()
    try:
        rep = conv.convert(data, path, opts)
    except Exception as e:  # never lose the file: fall back to generic
        import traceback

        if conv.id == "generic":
            raise
        rep = get("generic").convert(data, path, opts)
        rep.errors.append(
            {"converter": conv.id, "error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc(limit=6)}
        )
        rep.warn(f"{conv.name} converter failed; generic fallback output below")
    rep.source = {**source_info(data, path), **rep.source}
    rep.stats.setdefault("converter", conv.id)
    rep.stats["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return rep


def convert_file(path: str, opts: Options | None = None, forced: str | None = None) -> Report:
    with open(path, "rb") as f:
        data = f.read()
    return convert_bytes(data, path, opts, forced)
