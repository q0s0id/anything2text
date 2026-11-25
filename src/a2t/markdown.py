"""Markdown rendering: a readable summary first, then every detail."""
from __future__ import annotations

import json
from typing import Any

from .core import Blob, Options, Report, hexdump, jsonable


import re

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _ctrl(m) -> str:
    return "\\0" if m.group() == "\0" else f"\\x{ord(m.group()):02x}"


def clean_controls(t: str) -> str:
    """Markdown must stay plain text: control characters become visible escapes (JSON keeps the originals)."""
    return _CTRL.sub(_ctrl, t)


def esc(s: Any) -> str:
    t = clean_controls(str(s))
    return t.replace("|", "\\|").replace("\n", "\\n").replace("\r", "\\r")


def fmt_scalar(v: Any) -> str:
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, str):
        return esc(v) if v else '""'
    if v is None:
        return "null"
    return esc(v)


def is_scalar(v: Any) -> bool:
    return v is None or isinstance(v, (bool, int, float, str))


def blob_md(b: Blob, opts: Options) -> str:
    parts = [f"{len(b)} bytes"]
    if b.offset is not None:
        parts.append(f"@ offset {b.offset} (0x{b.offset:x})")
    if b.label:
        parts.append(f"`{b.label}`")
    if b.note:
        parts.append(b.note)
    head = " ".join(parts)
    if not len(b):
        return head
    dump = hexdump(b.data, base=b.offset or 0, limit=opts.md_preview_bytes)
    return f"{head}\n\n```text\n{dump}\n```"


def table(rows: list[dict], opts: Options) -> str:
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    out = ["| # | " + " | ".join(esc(c) for c in cols) + " |", "|---|" + "---|" * len(cols)]
    for i, r in enumerate(rows[: opts.md_max_rows]):
        cells = []
        for c in cols:
            if c not in r:
                cells.append("")
                continue
            v = r[c]
            if isinstance(v, Blob):
                cells.append(f"<{len(v)} bytes: {v.data[:16].hex()}{'…' if len(v) > 16 else ''}>")
            elif isinstance(v, (bytes, bytearray)):
                cells.append(f"<{len(v)} bytes: {bytes(v[:16]).hex()}{'…' if len(v) > 16 else ''}>")
            elif is_scalar(v):
                cells.append(fmt_scalar(v))
            else:
                cells.append(esc(json.dumps(jsonable(v, Options(blob_mode="summary")), ensure_ascii=False)))
        out.append(f"| {i} | " + " | ".join(cells) + " |")
    if len(rows) > opts.md_max_rows:
        out.append(f"\n_… {len(rows) - opts.md_max_rows} more rows (see JSON output for all)_")
    return "\n".join(out)


def flatten(d: dict, prefix: str = "", depth: int = 0) -> dict | None:
    """Flatten nested scalar-only dicts into dotted keys; None if not possible."""
    out: dict = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if is_scalar(v) or isinstance(v, (Blob, bytes)):
            out[key] = v
        elif isinstance(v, list) and len(v) <= 8 and all(is_scalar(x) for x in v):
            out[key] = v
        elif isinstance(v, dict) and depth < 3:
            sub = flatten(v, key + ".", depth + 1)
            if sub is None:
                return None
            out.update(sub if sub else {key: "{}"})
        else:
            return None
    return out


def flat_dict(d: dict) -> bool:
    return all(is_scalar(v) or isinstance(v, (Blob, bytes)) or (isinstance(v, list) and len(v) <= 8 and all(is_scalar(x) for x in v)) for v in d.values())


def render_value(v: Any, opts: Options, depth: int = 0, title: str | None = None) -> str:
    """Render arbitrary nested data as Markdown."""
    hl = "#" * min(6, depth + 2)
    out: list[str] = []
    if title is not None and not is_scalar(v):
        out.append(f"{hl} {esc(title)}\n")
    if depth > opts.md_max_depth:
        out.append("```json\n" + json.dumps(jsonable(v, Options(blob_mode="summary")), ensure_ascii=False, indent=1)[:20000] + "\n```")
        return "\n".join(out)
    if isinstance(v, Blob):
        return (f"{hl} {esc(title)}\n\n" if title else "") + blob_md(v, opts) + "\n"
    if isinstance(v, (bytes, bytearray)):
        return render_value(Blob(bytes(v)), opts, depth, title)
    if is_scalar(v):
        return f"- **{esc(title)}**: {fmt_scalar(v)}" if title else fmt_scalar(v)
    if isinstance(v, dict):
        scal = [(k, x) for k, x in v.items() if is_scalar(x) or (isinstance(x, list) and len(x) <= 8 and all(is_scalar(y) for y in x))]
        rest = [(k, x) for k, x in v.items() if (k, x) not in scal]
        for k, x in scal:
            if isinstance(x, list):
                out.append(f"- **{esc(k)}**: [{', '.join(fmt_scalar(y) for y in x)}]")
            else:
                out.append(f"- **{esc(k)}**: {fmt_scalar(x)}")
        if scal:
            out.append("")
        for k, x in rest:
            out.append(render_value(x, opts, depth + 1, str(k)))
        return "\n".join(out)
    if isinstance(v, (list, tuple)):
        if not v:
            out.append("_(empty)_\n")
        elif all(is_scalar(x) for x in v):
            shown = v[: opts.md_max_rows * 8]
            out.append(", ".join(fmt_scalar(x) for x in shown) + ("" if len(v) == len(shown) else f" … ({len(v) - len(shown)} more)") + "\n")
        elif all(isinstance(x, dict) and flat_dict(x) for x in v):
            out.append("\n" + table(list(v), opts) + "\n")
        elif all(isinstance(x, dict) for x in v) and None not in (flats := [flatten(x) for x in v]):
            out.append("\n" + table(flats, opts) + "\n")
        else:
            for i, x in enumerate(v[: opts.md_max_rows]):
                label = f"[{i}]"
                if isinstance(x, dict):
                    for key in ("name", "id", "label", "kind", "type", "path"):
                        if key in x and is_scalar(x[key]):
                            label = f"[{i}] {x[key]}"
                            break
                out.append(render_value(x, opts, depth + 1, label))
            if len(v) > opts.md_max_rows:
                out.append(f"_… {len(v) - opts.md_max_rows} more items (see JSON)_")
        return "\n".join(out)
    return esc(repr(v))


def render(rep: Report, opts: Options | None = None, level: int = 1) -> str:
    opts = opts or Options()
    h = "#" * level
    s = rep.source
    out = [f"{h} {esc(s.get('name', 'file'))} — {esc(rep.format_name)}\n"]
    out.append("| Property | Value |\n|---|---|")
    for k in ("path", "size", "sha256", "mtime"):
        if k in s:
            out.append(f"| {k} | {esc(s[k])} |")
    out.append(f"| format | {esc(rep.format_id)} ({esc(rep.format_name)}) |")
    out.append("")
    if rep.errors:
        out.append(f"{h}# Errors\n")
        for e in rep.errors:
            if not isinstance(e, dict):
                e = {"error": e}
            out.append(f"- {esc(e.get('converter', ''))}: {esc(e.get('error', e))}")
        out.append("")
    if rep.warnings:
        out.append(f"{h}# Warnings\n")
        out.extend(f"- {esc(w)}" for w in rep.warnings)
        out.append("")
    if rep.summary:
        out.append(f"{h}# Summary\n")
        out.append(render_value(rep.summary, opts, depth=level))
        out.append("")
    for title, text in rep.markdown_sections:
        out.append(f"{h}# {title}\n\n{text}\n")
    if rep.data not in (None, {}, []) and not getattr(rep, "_md_skip_full", False):
        out.append(f"{h}# Full detail\n")
        out.append(render_value(rep.data, opts, depth=level))
        out.append("")
    if rep.unparsed:
        out.append(f"{h}# Bytes not semantically decoded\n")
        for b in rep.unparsed:
            out.append("- " + blob_md(b, opts) if isinstance(b, Blob) else f"- {esc(b)}")
        out.append("")
    if rep.stats:
        out.append(f"{h}# Conversion stats\n")
        out.append(render_value(rep.stats, opts, depth=level))
    for c in rep.children:
        out.append("\n---\n")
        out.append(render(c, opts, level + 1))
    return clean_controls("\n".join(out).rstrip() + "\n")
