"""Small pixel helpers: colour statistics and an ASCII-art preview so an AI can 'see' an image."""
from __future__ import annotations

from collections import Counter

RAMP = " .:-=+*#%@"


def stats_and_preview(w: int, h: int, rgba: bytes, max_cols: int = 64) -> dict:
    """rgba: w*h*4 bytes, straight alpha."""
    if w <= 0 or h <= 0 or len(rgba) < w * h * 4:
        return {}
    cnt: Counter = Counter()
    step = max(1, (w * h) // 250000)
    for i in range(0, w * h, step):
        cnt[rgba[i * 4:i * 4 + 4]] += 1
    top = [{"rgba": "#" + c.hex().upper(), "share": round(n / sum(cnt.values()), 4)} for c, n in cnt.most_common(8)]
    transparent = sum(n for c, n in cnt.items() if c[3] == 0) / max(1, sum(cnt.values()))
    cols = min(max_cols, w)
    sx = w / cols
    sy = sx * 2  # terminal cells are ~2x taller than wide
    rows = max(1, min(48, int(h / sy)))
    sy = h / rows
    lines = []
    for r in range(rows):
        line = []
        for c in range(cols):
            x, y = int(c * sx + sx / 2), int(r * sy + sy / 2)
            p = (min(y, h - 1) * w + min(x, w - 1)) * 4
            R, G, B, A = rgba[p], rgba[p + 1], rgba[p + 2], rgba[p + 3]
            if A < 32:
                line.append(" ")
                continue
            lum = (0.2126 * R + 0.7152 * G + 0.0722 * B) / 255
            line.append(RAMP[min(len(RAMP) - 1, int((1 - lum) * len(RAMP)))])
        lines.append("".join(line).rstrip())
    return {"distinct_colors_sampled": len(cnt), "top_colors": top, "transparent_share": round(transparent, 4),
            "ascii_preview": "\n".join(lines), "ascii_preview_note": "dark=@ light=space; transparent=space"}


def encode_png_rgba(w: int, h: int, rgba: bytes) -> bytes:
    """Minimal lossless PNG writer (8-bit RGBA, filter 0, zlib level 6)."""
    import struct as _st
    import zlib as _z
    stride = w * 4
    raw = b"".join(b"\0" + rgba[y * stride:(y + 1) * stride] for y in range(h))

    def chunk(t, d):
        return _st.pack(">I", len(d)) + t + d + _st.pack(">I", _z.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", _st.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", _z.compress(raw, 6)) + chunk(b"IEND", b""))
