"""Vendored copy of fla-decoder (MIT, (c) 2026 Ed Moore) — https://github.com/eddiemoore/fla-decoder
commit 1d368cbb74e2a7b2d17ca4d18941e187b202b6aa. See LICENSE and NOTICE in this folder.

a2t changes: olefile replaced by a2t.cfb (own compound-file reader with the same small API);
extract_all() accepts an already-open compound file. Decoder logic unchanged.
"""
from . import decoder, to_svg  # noqa: F401
