"""Command line interface: `a2t convert FILE --format json|md|both`."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__
from .core import Options
from .markdown import render
from .registry import all_converters, convert_file, pick


def _opts(a) -> Options:
    return Options(
        blob_mode=a.blob_mode,
        max_blob_bytes=a.max_blob,
        md_preview_bytes=a.md_preview,
        md_max_rows=a.md_max_rows,
        use_bridge=not a.no_bridge,
        extract_dir=a.extract,
    )


def _write(rep, fmt: str, opts: Options, out_dir: str | None, pretty: bool, src: str) -> list[str]:
    written = []
    outputs = []
    if fmt in ("json", "both"):
        outputs.append(("json", json.dumps(rep.to_json(opts), ensure_ascii=False, indent=2 if pretty else None)))
    if fmt in ("md", "both"):
        outputs.append(("md", render(rep, opts)))
    for ext, text in outputs:
        if out_dir is None:
            sys.stdout.write(text)
            if not text.endswith("\n"):
                sys.stdout.write("\n")
        else:
            os.makedirs(out_dir, exist_ok=True)
            p = os.path.join(out_dir, os.path.basename(src) + "." + ext)
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
            written.append(p)
    return written


def cmd_convert(a) -> int:
    opts = _opts(a)
    rc = 0
    files = []  # (path, output name)
    for p in a.files:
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
    for p, name in files:
        rep = convert_file(p, opts, forced=a.converter)
        if rep.errors:
            rc = 1
        written = _write(rep, a.format, opts, a.output, a.pretty, name)
        for w in written:
            print(f"wrote {w}", file=sys.stderr)
    return rc


def cmd_formats(a) -> int:
    for c in all_converters():
        print(f"{c.id:12} {', '.join(c.extensions) or '-':40} {c.name}")
    return 0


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
    sub = ap.add_subparsers(dest="cmd")

    c = sub.add_parser("convert", help="convert files (or directories)")
    c.add_argument("files", nargs="+")
    c.add_argument("-f", "--format", choices=["json", "md", "both"], default="md")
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
    c.set_defaults(func=cmd_convert)

    f = sub.add_parser("formats", help="list converters")
    f.set_defaults(func=cmd_formats)
    s = sub.add_parser("sniff", help="show which converter a file would use")
    s.add_argument("files", nargs="+")
    s.set_defaults(func=cmd_sniff)

    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    return a.func(a)


if __name__ == "__main__":
    raise SystemExit(main())
