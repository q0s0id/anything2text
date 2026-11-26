"""Crunch texture files (.crn, Binomial crunch v1.04 and the Unity / Daemon v1.04U layout); stdlib only.

Header (size / CRCs / dimensions / mip levels / faces / format / user data / palette + table segments / level
offsets, header CRC16 checked), the detected layout (Unity layout for ETC formats; otherwise the decoder that
consumes every mip level exactly), and every mip level / face transcoded (a2t.crunch -> DXT/ETC blocks ->
a2t.texdecode) to a PNG child, top-down as stored. Levels that cannot be decoded keep their bytes as raw blobs.
"""
from __future__ import annotations

from .. import crunch, texdecode
from ..core import Blob, partial_convert as _partial
from ..markdown import esc
from ..registry import register

MAX_TOTAL_PIXELS = 4096 * 4096


@register
class CrnConverter:
    id = "crn"
    name = "Crunch texture (.crn)"
    extensions = (".crn",)
    description = "Crunch header, palettes/tables, mip levels; every level/face transcoded to DXT/ETC and decoded to a PNG child."

    def sniff(self, head, path):
        if head[:2] != b"Hx" or len(head) < 62:
            return 0.0
        h = crunch.header(head)
        if h is None:
            return 0.3 if path.lower().endswith(".crn") else 0.0
        return 0.95 if h["header_crc_ok"] else 0.5

    @_partial
    def convert(self, rep, data, path, opts):
        from .containers import convert_child
        from ..imaging import encode_png_rgba
        h = crunch.header(data)
        if h is None:
            raise ValueError("not a CRN file (bad signature or header size)")
        if not h["header_crc_ok"]:
            rep.warn("header CRC16 mismatch")
        var = crunch.variant(data)
        h["variant"] = var
        h["data_crc_ok"] = crunch._crc16(data[h["header_size"]:h["data_size"]]) == h["data_crc16"] \
            if h["header_size"] <= h["data_size"] <= len(data) else False
        if not h["data_crc_ok"]:
            rep.warn("data CRC16 mismatch")
        levels, budget_px = [], MAX_TOTAL_PIXELS
        ends = h["level_ofs"][1:] + [len(data)]
        for li, (a, e) in enumerate(zip(h["level_ofs"], ends)):
            w, ht = max(h["width"] >> li, 1), max(h["height"] >> li, 1)
            lv = {"level": li, "width": w, "height": ht, "offset": a, "size": e - a, "faces": []}
            levels.append(lv)
            for f in range(max(h["faces"], 1)):
                fc = {"face": f}
                lv["faces"].append(fc)
                if w * ht * max(h["faces"], 1) > budget_px:
                    fc["note"] = "not decoded (pixel budget)"
                    continue
                try:
                    bfmt, w, ht, blocks = crunch.unpack_level(data, li, f, legacy=var == "legacy")
                except crunch.CrunchError as ex:
                    fc["error"] = str(ex)
                    continue
                budget_px -= w * ht
                png = encode_png_rgba(w, ht, texdecode.decode(bfmt, w, ht, blocks))
                ch = convert_child(png, f"{path}!/level{li}" + (f"_face{f}" if h["faces"] > 1 else "") + ".png", opts)
                fc.update(block_format=bfmt, child=len(rep.children), detected=ch.format_id)
                rep.children.append(ch)
            if not any("child" in fc for fc in lv["faces"]) and 0 <= a < e <= len(data):
                lv["data"] = Blob(data[a:e], a, f"level {li} crunch stream (not decoded)")
        rep.data = {"header": h, "levels": levels}
        if h["data_size"] < len(data):
            rep.unparsed.append(Blob(data[h["data_size"]:], h["data_size"], "bytes after the CRN data"))
        rep.summary = {"format": h["format"], "size": f"{h['width']}×{h['height']}", "levels": h["levels"], "faces": h["faces"],
                       "variant": var, "decoded_levels": sum(any("child" in fc for fc in lv["faces"]) for lv in levels)}
        rows = "\n".join(f"| {lv['level']} | {lv['width']}×{lv['height']} | {lv['offset']} | {lv['size']} | "
                         + esc(", ".join(fc.get("block_format") or fc.get("error") or fc.get("note", "") for fc in lv["faces"])) + " |"
                         for lv in levels)
        rep.markdown_sections.append(("Mip levels", "| level | size | offset | bytes | decoded |\n|---|---|---|---|---|\n" + rows))
