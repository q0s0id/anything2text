"""Command line interface: `a2t convert FILE --format json|md|html|both|all`, `a2t serve`.

Exit codes: 0 ok, 1 at least one file converted with errors, 2 usage error / missing input,
3 unexpected failure while converting.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__
from .core import Options
from .markdown import render
from .registry import all_converters, convert_file, get, pick


def _opts(a) -> Options:
    return Options(
        blob_mode=a.blob_mode,
        max_blob_bytes=a.max_blob,
        md_preview_bytes=a.md_preview,
        md_max_rows=a.md_max_rows,
        use_bridge=not a.no_bridge,
        extract_dir=a.extract,
        passwords=tuple(a.password or ()),
    )


def truncate_md(text: str, max_bytes: int | None) -> str:
    """Cut Markdown to at most max_bytes UTF-8 bytes (plus an explicit marker line)."""
    if not max_bytes or max_bytes <= 0:
        return text
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    cut = raw[:max_bytes].decode("utf-8", "ignore")
    nl = cut.rfind("\n")
    if nl > max_bytes // 2:
        cut = cut[: nl + 1]
    return (cut.rstrip("\n") + f"\n\n> **[a2t: Markdown TRUNCATED at {len(cut.encode('utf-8'))} of {len(raw)} bytes "
            "(--max-md-bytes); the JSON output is complete]**\n")


def _write(rep, fmt: str, opts: Options, out_dir: str | None, pretty: bool, src: str,
           summary_only: bool = False, max_md_bytes: int | None = None) -> list[str]:
    written = []
    outputs = []
    if summary_only:
        from .html import summary_view
        rep = summary_view(rep)
    if fmt in ("json", "both", "all"):
        outputs.append(("json", json.dumps(rep.to_json(opts), ensure_ascii=False, indent=2 if pretty else None)))
    if fmt in ("md", "both", "all"):
        outputs.append(("md", truncate_md(render(rep, opts), max_md_bytes)))
    if fmt in ("html", "all"):
        from .html import render_html
        outputs.append(("html", render_html(rep, opts)))
    for ext, text in outputs:
        if out_dir is None:
            sys.stdout.write(text)
            if not text.endswith("\n"):
                sys.stdout.write("\n")
        else:
            os.makedirs(out_dir, exist_ok=True)
            p = os.path.join(out_dir, os.path.basename(src) + "." + ext)
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            written.append(p)
    return written


def cmd_convert(a) -> int:
    opts = _opts(a)
    rc = 0
    files = []  # (path, output name)
    for p in a.files:
        if not os.path.exists(p):
            print(f"a2t: error: no such file or directory: {p}", file=sys.stderr)
            return 2
        if os.path.isdir(p) and not a.bundle:
            for root, dirs, names in os.walk(p):
                dirs.sort()
                rel = os.path.relpath(root, p)
                if os.path.exists(os.path.join(root, "DOMDocument.xml")):  # unpacked XFL = one document
                    files.append((root, os.path.basename(os.path.abspath(root)) if rel == "." else rel.replace(os.sep, "__")))
                    dirs[:] = []
                    continue
                for n in sorted(names):
                    files.append((os.path.join(root, n), n if rel == "." else os.path.join(rel, n).replace(os.sep, "__")))
        else:
            files.append((p, os.path.basename(os.path.abspath(p))))
    if a.converter:
        try:
            get(a.converter)
        except KeyError as ex:
            print(f"a2t: error: {ex.args[0]} (see `a2t formats`)", file=sys.stderr)
            return 2
    show = a.progress or (len(files) > 1 and sys.stderr.isatty())
    for i, (p, name) in enumerate(files, 1):
        if show:
            print(f"[{i}/{len(files)}] {name}", file=sys.stderr, flush=True)
        try:
            rep = convert_file(p, opts, forced=a.converter)
        except Exception as ex:
            print(f"a2t: error converting {p}: {type(ex).__name__}: {ex}", file=sys.stderr)
            rc = 3
            continue
        if rep.errors and rc == 0:
            rc = 1
        written = _write(rep, a.format, opts, a.output, a.pretty, name, a.summary_only, a.max_md_bytes)
        for w in written:
            print(f"wrote {w}", file=sys.stderr)
    return rc


def cmd_formats(a) -> int:
    for c in all_converters():
        line = f"{c.id:12} {', '.join(c.extensions) or '-':40} {c.name}"
        desc = getattr(c, "description", "")
        if getattr(a, "verbose", False) and desc:
            line += f" — {desc}"
        print(line)
    return 0


def cmd_serve(a) -> int:
    from .web import serve
    return serve(a.host, a.port, a.max_bytes)


def cmd_sniff(a) -> int:
    for p in a.files:
        with open(p, "rb") as f:
            data = f.read()
        c = pick(data, p)
        print(f"{p}: {c.id} ({c.name})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="a2t", description="anything2text: convert files into complete AI-readable JSON/Markdown")
    ap.add_argument("--version", action="version", version=f"anything2text {__version__}")
    ap.add_argument("--list-formats", action="store_true", help="list converters with extensions and descriptions")
    sub = ap.add_subparsers(dest="cmd")

    c = sub.add_parser("convert", help="convert files (or directories)")
    c.add_argument("files", nargs="+")
    c.add_argument("-f", "--format", choices=["json", "md", "html", "both", "all"], default="md",
                   help="both = json+md, all = json+md+html")
    c.add_argument("--summary-only", action="store_true", help="only identification, summary, warnings, errors, stats")
    c.add_argument("--max-md-bytes", type=int, default=None, metavar="N",
                   help="truncate Markdown to N bytes with an explicit marker (JSON stays complete)")
    c.add_argument("--progress", action="store_true", help="show per-file progress on stderr (auto when stderr is a TTY)")
    c.add_argument("-o", "--output", help="output directory (default: stdout)")
    c.add_argument("--bundle", action="store_true", help="convert a directory into ONE report (children per file)")
    c.add_argument("--pretty", action="store_true", help="indent JSON")
    c.add_argument("-c", "--converter", help="force a converter id (see `a2t formats`)")
    c.add_argument("--blob-mode", choices=["base64", "hex", "summary"], default="base64",
                   help="how raw bytes appear in JSON (summary is NOT lossless)")
    c.add_argument("--max-blob", type=int, default=None, help="summarise blobs larger than N bytes")
    c.add_argument("--md-preview", type=int, default=64, help="hexdump bytes per blob in Markdown")
    c.add_argument("--md-max-rows", type=int, default=2000)
    c.add_argument("--no-bridge", action="store_true", help="do not call native helpers like q0dump")
    c.add_argument("--extract", metavar="DIR", help="also write embedded files/blobs into DIR")
    c.add_argument("--password", action="append", metavar="PW",
                   help="password for encrypted Office files (.docx/.xlsx/.pptx, .doc/.xls/.ppt), PDFs, 7-Zip / ZIP / RAR 5 archives and encrypted Inno Setup installers (repeatable; 'VelvetSweatshop' and '' are always tried)")
    c.set_defaults(func=cmd_convert)

    f = sub.add_parser("formats", help="list converters")
    f.add_argument("-v", "--verbose", action="store_true", help="include descriptions")
    f.set_defaults(func=cmd_formats)
    w = sub.add_parser("serve", help="start the local web UI (stdlib http.server)")
    w.add_argument("--host", default="127.0.0.1")
    w.add_argument("--port", type=int, default=8765)
    w.add_argument("--max-bytes", type=int, default=64 * 1024 * 1024, help="upload size limit")
    w.set_defaults(func=cmd_serve)
    s = sub.add_parser("sniff", help="show which converter a file would use")
    s.add_argument("files", nargs="+")
    s.set_defaults(func=cmd_sniff)

    a = ap.parse_args(argv)
    if a.list_formats:
        a.verbose = True
        return cmd_formats(a)
    if not a.cmd:
        ap.print_help()
        return 2
    return a.func(a)


if __name__ == "__main__":
    raise SystemExit(main())
