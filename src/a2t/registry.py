"""Pluggable converter registry.

A converter is a class with:
  id, name, extensions (tuple of ".ext"), description
  sniff(head: bytes, path: str) -> float   (0 = no, 1 = certain)
  convert(data: bytes, path: str, opts: Options) -> Report
"""
from __future__ import annotations

import hashlib
import importlib
import threading
import os
import time
from collections import Counter
from typing import Callable

from .core import Options, Report

_REGISTRY: list = []
_LOADED = False

FORMAT_MODULES = [
    "a2t.formats.q0",
    "a2t.formats.midi",
    "a2t.formats.flp",
    "a2t.formats.fla",
    "a2t.formats.swf",
    "a2t.formats.q0v",
    "a2t.formats.qvs",
    "a2t.formats.qvm",
    "a2t.formats.q7s",
    "a2t.formats.android",
    "a2t.formats.plist",
    "a2t.formats.macho",
    "a2t.formats.ios",
    "a2t.formats.psp",
    "a2t.formats.psp_bin",
    "a2t.formats.iso9660",
    "a2t.formats.udf",
    "a2t.formats.psd",
    "a2t.formats.aseprite",
    "a2t.formats.blend",
    "a2t.formats.pdf",
    "a2t.formats.office",
    "a2t.formats.office_crypto",
    "a2t.formats.legacy_doc",
    "a2t.formats.legacy_xls",
    "a2t.formats.legacy_ppt",
    "a2t.formats.mail",
    "a2t.formats.tnef",
    "a2t.formats.rtf",
    "a2t.formats.epub",
    "a2t.formats.htmldoc",
    "a2t.formats.model3d",
    "a2t.formats.fbx",
    "a2t.formats.mesh3d",
    "a2t.formats.fonts",
    "a2t.formats.fonts_afm",
    "a2t.formats.webp",
    "a2t.formats.containers",
    "a2t.formats.audio",
    "a2t.formats.video",
    "a2t.formats.structured",
    "a2t.formats.sqlite",
    "a2t.formats.executables",
    "a2t.formats.regf",
    "a2t.formats.unity",
    "a2t.formats.crn",
    "a2t.formats.fsb",
    "a2t.formats.rpgmaker",
    "a2t.formats.browser",
    "a2t.formats.gamedata",
    "a2t.formats.firmware",
    "a2t.formats.chm",
    "a2t.formats.msi",
    "a2t.formats.bmpico",
    "a2t.formats.lzop",
    "a2t.formats.wim",
    "a2t.formats.sevenzip",
    "a2t.formats.rar",
    "a2t.formats.ifps",
    "a2t.formats.tiff",
    "a2t.formats.generic",
]


def register(cls):
    _REGISTRY.append(cls())
    return cls


_LOAD_LOCK = threading.RLock()
_LOADING_THREAD: int | None = None


def _load() -> None:
    """Import every format module exactly once, thread-safely.

    _LOADED is set only after all imports finished, so a concurrent caller
    (web UI server threads, cold-start desktop/Android builds) blocks on the
    lock instead of seeing a partial registry. A re-entrant call from the
    loading thread itself (a format module touching the registry at import
    time) returns immediately, as before.
    """
    global _LOADED, _LOADING_THREAD
    if _LOADED:
        return
    me = threading.get_ident()
    if _LOADING_THREAD == me:
        return
    with _LOAD_LOCK:
        if _LOADED or _LOADING_THREAD == me:
            return
        _LOADING_THREAD = me
        try:
            for mod in FORMAT_MODULES:
                importlib.import_module(mod)
            # sniff ties go to the earlier converter, so the order must not depend on which module happened to be
            # imported first (a test or plugin importing a2t.formats.containers early used to put "zip" ahead of
            # "office"): restore FORMAT_MODULES order, keeping registration order inside each module
            rank = {m: i for i, m in enumerate(FORMAT_MODULES)}
            _REGISTRY.sort(key=lambda c: rank.get(type(c).__module__, len(rank)))
            _LOADED = True
        finally:
            _LOADING_THREAD = None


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
    tail = data[-64:] if len(data) > 65536 else b""  # cheap trailer hook (e.g. Q0QIR at the end of an exe/AppImage)
    ext = os.path.splitext(path)[1].lower()
    best, best_score = None, 0.0
    for c in all_converters():
        try:
            score = float(c.sniff(head, path))
            if hasattr(c, "sniff_tail"):
                score = max(score, float(c.sniff_tail(tail or data[-64:], len(data), path)))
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
    except (OSError, ValueError):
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
    from . import budget
    with budget.scope():
        return _convert_bytes(data, path, opts, forced)


def _convert_bytes(data: bytes, path: str, opts: Options, forced: str | None) -> Report:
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


def convert_directory(path: str, opts: Options | None = None, forced: str | None = None) -> Report:
    """A folder: an unpacked XFL document is converted as one FLA; anything else becomes a
    listing plus one child report per file (recursively)."""
    opts = opts or Options()
    if os.path.exists(os.path.join(path, "DOMDocument.xml")):
        return convert_bytes(b"", path, opts, forced or "fla")
    rep = Report("directory", "Directory")
    listing = []
    for root, dirs, files in os.walk(path):
        dirs.sort()
        if os.path.exists(os.path.join(root, "DOMDocument.xml")) and root != path:
            listing.append({"path": os.path.relpath(root, path), "type": "xfl-folder"})
            rep.children.append(convert_bytes(b"", root, opts, "fla"))
            dirs[:] = []
            continue
        for fn in sorted(files):
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, path)
            listing.append({"path": rel, "size": os.path.getsize(full)})
            rep.children.append(convert_file(full, opts, forced))
    rep.data = {"entries": listing}
    rep.summary = {"files": sum(1 for x in listing if "size" in x), "total_bytes": sum(x.get("size", 0) for x in listing),
                   "formats": dict(sorted(Counter(c.format_id for c in rep.children).items()))}
    rep.source = {"path": path, "name": os.path.basename(os.path.abspath(path)), "type": "directory"}
    return rep


def convert_file(path: str, opts: Options | None = None, forced: str | None = None) -> Report:
    if os.path.isdir(path):
        return convert_directory(path, opts, forced)
    with open(path, "rb") as f:
        data = f.read()
    return convert_bytes(data, path, opts, forced)
