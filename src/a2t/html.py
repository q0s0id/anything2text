"""Self-contained HTML rendering of a Report (single file, no external assets)."""
from __future__ import annotations

import html as _h
import json
from dataclasses import replace
from typing import Any

from .core import Blob, Options, Report, jsonable

CSS = """
body{font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;padding:1.5em;background:#fafafa;color:#222}
h1{font-size:1.4em;margin:.2em 0 .6em}
details{margin:.3em 0 .3em .2em;border-left:3px solid #ddd;padding-left:.7em}
summary{cursor:pointer;font-weight:600;padding:.15em 0}
summary .n{font-weight:400;color:#888;font-size:.9em}
table{border-collapse:collapse;margin:.3em 0}
td,th{border:1px solid #ddd;padding:.15em .5em;vertical-align:top;text-align:left}
th{background:#f0f0f0}
code,pre{font-family:ui-monospace,Consolas,monospace;font-size:12.5px}
pre{background:#fff;border:1px solid #e3e3e3;padding:.6em;overflow:auto;max-height:40em}
.k{color:#05a}.s{color:#a31515}.num{color:#098658}.err{color:#b00}.warn{color:#a60}
.toolbar{margin:.5em 0 1em}.toolbar button{margin-right:.4em}
"""

JS = """
function setAll(o){document.querySelectorAll('details').forEach(function(d){d.open=o})}
"""

MAX_ITEMS = 5000  # per list/dict in the HTML tree; JSON block below always carries everything


def e(s: Any) -> str:
    return _h.escape(str(s), quote=True)


def _scalar(v: Any) -> str:
    if isinstance(v, str):
        return f'<span class="s">{e(v)}</span>'
    if isinstance(v, bool) or v is None:
        return f"<code>{e(json.dumps(v))}</code>"
    if isinstance(v, (int, float)):
        return f'<span class="num">{e(v)}</span>'
    return e(v)


def _tree(v: Any, label: str, depth: int = 0) -> str:
    if isinstance(v, dict):
        if not v:
            return f'<div><span class="k">{e(label)}</span>: <code>{{}}</code></div>'
        items = list(v.items())
        rows = []
        for k, x in items[:MAX_ITEMS]:
            if isinstance(x, (dict, list)) and x:
                rows.append(_tree(x, str(k), depth + 1))
            else:
                rows.append(f'<div><span class="k">{e(k)}</span>: {_scalar(x) if not isinstance(x,(dict,list)) else "<code>"+e(json.dumps(x))+"</code>"}</div>')
        if len(items) > MAX_ITEMS:
            rows.append(f"<div><em>… {len(items) - MAX_ITEMS} more keys (see JSON)</em></div>")
        op = " open" if depth < 1 else ""
        return f'<details{op}><summary>{e(label)} <span class="n">{{{len(items)}}}</span></summary>{"".join(rows)}</details>'
    if isinstance(v, list):
        if not v:
            return f'<div><span class="k">{e(label)}</span>: <code>[]</code></div>'
        if all(isinstance(x, dict) for x in v[:50]) and len({tuple(x) for x in v[:50]}) == 1 and all(
            not isinstance(y, (dict, list)) for x in v[:50] for y in x.values()):
            cols = list(v[0])
            body = "".join("<tr>" + "".join(f"<td>{_scalar(r.get(c))}</td>" for c in cols) + "</tr>" for r in v[:MAX_ITEMS] if isinstance(r, dict))
            more = f"<div><em>… {len(v) - MAX_ITEMS} more rows (see JSON)</em></div>" if len(v) > MAX_ITEMS else ""
            inner = "<table><tr>" + "".join(f"<th>{e(c)}</th>" for c in cols) + "</tr>" + body + "</table>" + more
        else:
            parts = [(_tree(x, f"[{i}]", depth + 1) if isinstance(x, (dict, list)) and x else f'<div><span class="k">[{i}]</span>: {_scalar(x) if not isinstance(x,(dict,list)) else e(json.dumps(x))}</div>') for i, x in enumerate(v[:MAX_ITEMS])]
            if len(v) > MAX_ITEMS:
                parts.append(f"<div><em>… {len(v) - MAX_ITEMS} more items (see JSON)</em></div>")
            inner = "".join(parts)
        return f'<details><summary>{e(label)} <span class="n">[{len(v)}]</span></summary>{inner}</details>'
    return f'<div><span class="k">{e(label)}</span>: {_scalar(v)}</div>'


def _report(rep: Report, opts: Options, level: int = 0) -> str:
    s = rep.source or {}
    out = []
    rows = "".join(f"<tr><th>{e(k)}</th><td>{e(s[k])}</td></tr>" for k in ("path", "size", "sha256", "mtime") if k in s)
    rows += f"<tr><th>format</th><td><b>{e(rep.format_id)}</b> ({e(rep.format_name)})</td></tr>"
    out.append(f"<table>{rows}</table>")
    if rep.errors:
        out.append('<details open><summary class="err">Errors</summary><ul>' + "".join(
            f'<li class="err">{e(x.get("converter", "") if isinstance(x, dict) else "")}: {e(x.get("error", x) if isinstance(x, dict) else x)}</li>' for x in rep.errors) + "</ul></details>")
    if rep.warnings:
        out.append('<details open><summary class="warn">Warnings</summary><ul>' + "".join(f"<li>{e(w)}</li>" for w in rep.warnings) + "</ul></details>")
    j = jsonable({"summary": rep.summary, "data": rep.data, "unparsed": rep.unparsed, "stats": rep.stats}, opts)
    if rep.summary:
        out.append(_tree(j["summary"], "Summary", 0))
    for title, text in rep.markdown_sections:
        out.append(f"<details><summary>{e(title)}</summary><pre>{e(text)}</pre></details>")
    if rep.data not in (None, {}, []):
        out.append(_tree(j["data"], "Full detail", 1))
    if rep.unparsed:
        out.append(_tree(j["unparsed"], "Bytes not semantically decoded", 1))
    if rep.stats:
        out.append(_tree(j["stats"], "Conversion stats", 1))
    for c in rep.children:
        out.append(f'<details><summary>{e((c.source or {}).get("name", "child"))} — {e(c.format_name)}</summary>{_report(c, opts, level + 1)}</details>')
    return "".join(out)


def render_html(rep: Report, opts: Options | None = None, include_json: bool = True) -> str:
    opts = opts or Options()
    name = (rep.source or {}).get("name", "file")
    body = _report(rep, opts)
    js_block = ""
    if include_json:
        raw = json.dumps(rep.to_json(opts), ensure_ascii=False, indent=1).replace("</", "<\\/")
        js_block = f'<details><summary>Complete JSON</summary><pre id="a2t-json">{e(raw)}</pre></details>'
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{e(name)} — a2t</title>'
            f"<style>{CSS}</style></head><body><h1>{e(name)} — {e(rep.format_name)}</h1>"
            f'<div class="toolbar"><button onclick="setAll(true)">Expand all</button><button onclick="setAll(false)">Collapse all</button></div>'
            f"{body}{js_block}<script>{JS}</script></body></html>\n")


def summary_view(rep: Report) -> Report:
    """A copy of the report with only identification, summary, warnings/errors and stats."""
    r = replace(rep, data={}, unparsed=[], markdown_sections=[], children=[summary_view(c) for c in rep.children])
    r._md_skip_full = True
    return r
