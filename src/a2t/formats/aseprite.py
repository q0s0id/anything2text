"""Aseprite sprites (.ase / .aseprite), stdlib only.

Header (size, frames, canvas, colour depth, flags, transparent index, pixel ratio, grid), frames with durations,
every chunk: layers (tree from child levels, flags/visibility, blend mode, opacity, tilemap layers + tileset index,
UUIDs), cels (position, opacity, z-index, raw / linked / zlib image / zlib tilemap; pixels decoded to RGBA for
colour stats + an ASCII preview within a budget), cel extra, tags (frame range, loop direction, repeat), palettes
(new + old 0x0004/0x0011), user data (text/colour; properties kept raw) attached to the chunk it follows, slices
(keys with 9-patch centre and pivot), tilesets (internal/external, tile pixels), colour profile (sRGB / ICC as a
raw blob), external files. A flattened preview of frame 1 (visible image layers, normal alpha-over) is added.
Unknown chunks and undecoded bytes are kept as raw blobs.
"""
from __future__ import annotations

import struct
import zlib

from .. import budget
from ..core import Blob, Report
from ..imaging import stats_and_preview
from ..markdown import esc, table
from ..registry import register

MAX_FRAMES = 20000
MAX_CHUNKS = 200000
MAX_PREVIEWS = 12            # cels that get stats + ASCII preview
MAX_PREVIEW_PIXELS = 4_000_000  # total cel pixels decoded for previews
MAX_PALETTE = 65536
BLEND = ["normal", "multiply", "screen", "overlay", "darken", "lighten", "color dodge", "color burn", "hard light",
         "soft light", "difference", "exclusion", "hue", "saturation", "color", "luminosity", "addition", "subtract", "divide"]
LOOP = {0: "forward", 1: "reverse", 2: "ping-pong", 3: "ping-pong reverse"}
LAYER_FLAGS = {1: "visible", 2: "editable", 4: "lock movement", 8: "background", 16: "prefer linked cels",
               32: "collapsed", 64: "reference layer"}
CHUNK_NAMES = {0x0004: "old palette (0x0004)", 0x0011: "old palette (0x0011)", 0x2004: "layer", 0x2005: "cel",
               0x2006: "cel extra", 0x2007: "color profile", 0x2008: "external files", 0x2016: "mask (deprecated)",
               0x2017: "path", 0x2018: "tags", 0x2019: "palette", 0x2020: "user data", 0x2022: "slice", 0x2023: "tileset"}


class _R:
    def __init__(self, b, p=0):
        self.b, self.p = b, p

    def u(self, fmt):
        v = struct.unpack_from("<" + fmt, self.b, self.p)
        self.p += struct.calcsize("<" + fmt)
        return v if len(v) > 1 else v[0]

    def skip(self, n):
        self.p += n

    def s(self):
        n = self.u("H")
        if self.p + n > len(self.b):
            raise struct.error("string past chunk end")
        v = self.b[self.p:self.p + n].decode("utf-8", "replace")
        self.p += n
        return v


def _flags(v, names):
    return [n for b, n in names.items() if v & b]


def _to_rgba(px, w, h, depth, palette, tindex):
    n = w * h
    if depth == 32:
        return bytes(px[:n * 4])
    out = bytearray(n * 4)
    if depth == 16:
        for i in range(min(n, len(px) // 2)):
            v, a = px[2 * i], px[2 * i + 1]
            out[4 * i:4 * i + 4] = bytes((v, v, v, a))
        return bytes(out)
    for i in range(min(n, len(px))):
        c = px[i]
        if c == tindex:
            continue
        out[4 * i:4 * i + 4] = palette.get(c, (c, c, c, 255)) if palette else (c, c, c, 255)
    return bytes(out)


@register
class AsepriteConverter:
    id = "aseprite"
    name = "Aseprite sprite"
    extensions = (".ase", ".aseprite")
    description = ("Header, frames + durations, layer tree (blend/opacity/visibility/tilemap), cels (position, opacity, "
                   "linked, zlib pixels -> stats + ASCII preview), tags (loop direction, repeat), palette, slices "
                   "(9-patch/pivot), user data, tilesets, colour profile; unknown chunks kept raw.")

    def sniff(self, head, path):
        if len(head) >= 128 and head[4:6] == b"\xe0\xa5":
            ok = head[132:134] == b"\xfa\xf1" if len(head) >= 134 else True
            return 1.0 if ok else 0.6
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            self._convert(data, rep, opts)
        except struct.error as e:
            rep.errors.append({"converter": self.id, "error": f"truncated: {e}"})
        return rep

    def _convert(self, data, rep, opts):
        if len(data) < 128:
            raise struct.error("header shorter than 128 bytes")
        r = _R(data)
        size, magic, nframes, w, h, depth, flags, speed = r.u("IHHHHHIH")
        r.skip(8)
        tindex = r.u("B")
        r.skip(3)
        ncolors, pw, ph, gx, gy, gw, gh = r.u("HBBhhHH")
        hdr = {"file_size": size, "file_size_ok": size == len(data), "magic": hex(magic), "frames": nframes, "width": w,
               "height": h, "color_depth": depth, "color_mode": {32: "RGBA", 16: "grayscale", 8: "indexed"}.get(depth, "?"),
               "flags": flags, "layer_opacity_valid": bool(flags & 1), "layer_uuids": bool(flags & 4),
               "speed_ms_deprecated": speed, "transparent_index": tindex, "colors": ncolors,
               "pixel_ratio": f"{pw}:{ph}" if pw and ph else "1:1", "grid": {"x": gx, "y": gy, "w": gw, "h": gh}}
        rep.data["header"] = hdr
        if data[84:128].strip(b"\0"):
            rep.data["header_reserved"] = Blob(data[84:128], 84, "reserved header bytes (non-zero)")
        layers, frames, tags, slices, tilesets, palette_rows = [], [], [], [], [], []
        palette: dict = {}
        profile = None
        ext_files = []
        raw_chunks = []
        last_target = None
        tag_ud_queue: list = []
        pos, nchunks = 128, 0
        pix_budget = [MAX_PREVIEW_PIXELS, MAX_PREVIEWS]
        cels_pending = []
        for fi in range(min(nframes, MAX_FRAMES)):
            if pos + 16 > len(data):
                rep.warn(f"frame {fi}: file ends before frame header")
                break
            flen, fmag, old_n, dur = struct.unpack_from("<IHHH", data, pos)
            new_n = struct.unpack_from("<I", data, pos + 12)[0]
            fr = {"index": fi, "offset": pos, "bytes": flen, "duration_ms": dur, "cels": []}
            if fmag != 0xF1FA:
                rep.warn(f"frame {fi}: bad magic {fmag:#x}; stopping")
                rep.unparsed.append(Blob(data[pos:], pos, "unparsed tail"))
                break
            if flen < 16:
                rep.warn(f"frame {fi}: frame length {flen} < 16")
                flen = 16
            fend = min(pos + flen, len(data))
            n = new_n if new_n else (old_n if old_n != 0xFFFF else 0)
            cp = pos + 16
            for ci in range(n):
                if cp + 6 > fend:
                    rep.warn(f"frame {fi}: chunk {ci} past frame end")
                    break
                nchunks += 1
                if nchunks > MAX_CHUNKS:
                    budget.note(rep, "aseprite chunks", MAX_CHUNKS, kept="raw bytes")
                    rep.unparsed.append(Blob(data[cp:fend], cp, "chunks over budget"))
                    break
                clen, ctype = struct.unpack_from("<IH", data, cp)
                if clen < 6 or cp + clen > fend:
                    rep.warn(f"frame {fi}: chunk {ci} ({ctype:#06x}) length {clen} invalid")
                    rep.unparsed.append(Blob(data[cp:fend], cp, f"frame {fi} damaged chunk"))
                    break
                body = data[cp + 6:cp + clen]
                cr = _R(body)
                try:
                    if ctype == 0x2004:
                        lf, lt, lvl, _dw, _dh, bm, op = cr.u("HHHHHHB")
                        cr.skip(3)
                        L = {"index": len(layers), "name": cr.s(), "type": {0: "image", 1: "group", 2: "tilemap"}.get(lt, lt),
                             "child_level": lvl, "flags": _flags(lf, LAYER_FLAGS), "visible": bool(lf & 1),
                             "blend_mode": BLEND[bm] if bm < len(BLEND) else bm,
                             "opacity": op if flags & 1 else 255}
                        if lt == 2:
                            L["tileset_index"] = cr.u("I")
                        if flags & 4 and cr.p + 16 <= len(body):
                            L["uuid"] = body[cr.p:cr.p + 16].hex()
                        layers.append(L)
                        last_target = L
                    elif ctype == 0x2005:
                        li, x, y, op, ct, z = cr.u("HhhBHh")
                        cr.skip(5)
                        C = {"frame": fi, "layer": li, "x": x, "y": y, "opacity": op, "z_index": z,
                             "type": {0: "raw image", 1: "linked", 2: "compressed image", 3: "compressed tilemap"}.get(ct, ct)}
                        if ct == 1:
                            C["linked_frame"] = cr.u("H")
                        elif ct in (0, 2):
                            cw, ch = cr.u("HH")
                            C.update({"width": cw, "height": ch})
                            raw = body[cr.p:]
                            if ct == 2:
                                expect = cw * ch * max(1, depth // 8)
                                try:
                                    px = budget.inflate(raw, max_out=expect + 1, floor=expect)
                                    C["compressed_bytes"] = len(raw)
                                    if px.budget_hit:
                                        budget.note(rep, "aseprite cel inflate", px.cap)
                                except zlib.error as e:
                                    rep.warn(f"cel frame {fi} layer {li}: zlib error {e}")
                                    px = b""
                                C["pixels_zlib"] = Blob(raw, cp + 6 + cr.p, f"cel f{fi} l{li} zlib pixels")
                            else:
                                px = raw
                                C["pixels_raw"] = Blob(raw, cp + 6 + cr.p, f"cel f{fi} l{li} raw pixels")
                            C["decoded_bytes"] = len(px)
                            if len(px) < cw * ch * max(1, depth // 8):
                                rep.warn(f"cel frame {fi} layer {li}: {len(px)} pixel bytes < {cw}x{ch}x{depth // 8}")
                            else:
                                cels_pending.append((C, px))
                        elif ct == 3:
                            cw, ch, bpt, idm, xm, ym, dm = cr.u("HHHIIII")
                            cr.skip(10)
                            raw = body[cr.p:]
                            C.update({"width_tiles": cw, "height_tiles": ch, "bits_per_tile": bpt,
                                      "masks": {"tile_id": hex(idm), "x_flip": hex(xm), "y_flip": hex(ym), "diagonal": hex(dm)},
                                      "tiles_zlib": Blob(raw, cp + 6 + cr.p, "tilemap zlib")})
                            try:
                                t = budget.inflate(raw, max_out=cw * ch * 4 + 1)
                                if bpt == 32 and len(t) >= cw * ch * 4:
                                    ids = struct.unpack_from("<%dI" % (cw * ch), t)
                                    C["tile_ids_used"] = sorted({v & idm for v in ids})[:256]
                                    C["flipped_tiles"] = sum(1 for v in ids if v & (xm | ym | dm))
                            except zlib.error as e:
                                rep.warn(f"tilemap cel frame {fi}: zlib error {e}")
                        else:
                            C["data"] = Blob(body[cr.p:], cp + 6 + cr.p, "unknown cel type data")
                        fr["cels"].append(C)
                        last_target = C
                    elif ctype == 0x2006:
                        if fr["cels"]:
                            ef, ex, ey, ew, eh = cr.u("Iiiii")
                            fr["cels"][-1]["extra"] = {"precise_bounds": bool(ef & 1), "x": ex / 65536, "y": ey / 65536,
                                                       "w": ew / 65536, "h": eh / 65536}
                    elif ctype == 0x2007:
                        pt, pf, gamma = cr.u("HHi")
                        cr.skip(8)
                        profile = {"type": {0: "none", 1: "sRGB", 2: "embedded ICC"}.get(pt, pt), "fixed_gamma": bool(pf & 1),
                                   "gamma": round(gamma / 65536, 4)}
                        if pt == 2:
                            n_icc = cr.u("I")
                            profile["icc"] = Blob(body[cr.p:cr.p + n_icc], cp + 6 + cr.p, "ICC profile")
                            profile["icc_bytes"] = n_icc
                        last_target = profile
                    elif ctype == 0x2008:
                        ne = cr.u("I")
                        cr.skip(8)
                        for _ in range(min(ne, 10000)):
                            eid, et = cr.u("IB")
                            cr.skip(7)
                            ext_files.append({"id": eid, "type": {0: "palette", 1: "tileset", 2: "extension properties",
                                                                   3: "extension tile management"}.get(et, et), "name": cr.s()})
                    elif ctype == 0x2018:
                        nt = cr.u("H")
                        cr.skip(8)
                        tag_ud_queue = []
                        for _ in range(nt):
                            a, b, ld, rpt = cr.u("HHBH")
                            cr.skip(6)
                            rgb = body[cr.p:cr.p + 3]
                            cr.skip(4)
                            T = {"name": cr.s(), "from": a, "to": b, "loop": LOOP.get(ld, ld),
                                 "repeat": rpt or "infinite", "color_deprecated": "#" + rgb.hex().upper()}
                            tags.append(T)
                            tag_ud_queue.append(T)
                        last_target = "tags"
                    elif ctype == 0x2019:
                        psz, first, last = cr.u("III")
                        cr.skip(8)
                        for i in range(first, min(last + 1, first + MAX_PALETTE)):
                            ef = cr.u("H")
                            rgba = tuple(cr.u("BBBB"))
                            palette[i] = rgba
                            row = {"index": i, "rgba": "#" + bytes(rgba).hex().upper()}
                            if ef & 1:
                                row["name"] = cr.s()
                            palette_rows.append(row)
                        rep.data["palette_size"] = psz
                    elif ctype in (0x0004, 0x0011):
                        if not palette:
                            npk = cr.u("H")
                            idx = 0
                            for _ in range(npk):
                                skip, nc = cr.u("BB")
                                idx += skip
                                for _ in range(nc or 256):
                                    r_, g_, b_ = cr.u("BBB")
                                    if ctype == 0x0011:
                                        r_, g_, b_ = (r_ * 255 // 63, g_ * 255 // 63, b_ * 255 // 63)
                                    palette[idx] = (r_, g_, b_, 255)
                                    palette_rows.append({"index": idx, "rgba": "#" + bytes((r_, g_, b_, 255)).hex().upper(),
                                                         "source": "old palette"})
                                    idx += 1
                        else:
                            raw_chunks.append({"frame": fi, "type": CHUNK_NAMES[ctype], "note": "superseded by 0x2019 palette",
                                               "data": Blob(body, cp + 6, CHUNK_NAMES[ctype])})
                    elif ctype == 0x2020:
                        uf = cr.u("I")
                        U = {}
                        if uf & 1:
                            U["text"] = cr.s()
                        if uf & 2:
                            U["color"] = "#" + body[cr.p:cr.p + 4].hex().upper()
                            cr.skip(4)
                        if uf & 4:
                            U["properties_raw"] = Blob(body[cr.p:], cp + 6 + cr.p, "user data properties maps")
                        if last_target == "tags":
                            if tag_ud_queue:
                                tag_ud_queue.pop(0)["user_data"] = U
                        elif isinstance(last_target, dict):
                            last_target.setdefault("user_data", U)
                            last_target = None
                        else:
                            rep.data["sprite_user_data"] = U
                    elif ctype == 0x2022:
                        nk, sf, _ = cr.u("III")
                        S = {"name": cr.s(), "nine_patch": bool(sf & 1), "pivot": bool(sf & 2), "keys": []}
                        for _ in range(min(nk, 100000)):
                            kf, kx, ky, kw, kh = cr.u("IiiII")
                            K = {"frame": kf, "x": kx, "y": ky, "w": kw, "h": kh}
                            if sf & 1:
                                K["center"] = dict(zip("xywh", cr.u("iiII")))
                            if sf & 2:
                                K["pivot"] = dict(zip("xy", cr.u("ii")))
                            S["keys"].append(K)
                        slices.append(S)
                        last_target = S
                    elif ctype == 0x2023:
                        tid, tf, ntiles, tw, th, base = cr.u("IIIHHh")
                        cr.skip(14)
                        TS = {"id": tid, "name": cr.s(), "tiles": ntiles, "tile_size": f"{tw}x{th}", "base_index": base,
                              "flags": [n for b, n in {1: "external file", 2: "tiles in file", 4: "tile 0 is empty",
                                                       8: "match x-flip", 16: "match y-flip", 32: "match diagonal"}.items() if tf & b]}
                        if tf & 1:
                            TS["external"] = dict(zip(("file_id", "tileset_id"), cr.u("II")))
                        if tf & 2:
                            zl = cr.u("I")
                            raw = body[cr.p:cr.p + zl]
                            TS["pixels_zlib"] = Blob(raw, cp + 6 + cr.p, f"tileset {tid} pixels")
                            exp = tw * th * ntiles * max(1, depth // 8)
                            try:
                                px = budget.inflate(raw, max_out=exp + 1, floor=exp)
                                TS["decoded_bytes"] = len(px)
                                if len(px) >= exp and exp:
                                    cels_pending.append((TS, px, tw, th * ntiles))
                            except zlib.error as e:
                                rep.warn(f"tileset {tid}: zlib error {e}")
                        tilesets.append(TS)
                        last_target = TS
                    else:
                        raw_chunks.append({"frame": fi, "type": CHUNK_NAMES.get(ctype, f"unknown {ctype:#06x}"),
                                           "data": Blob(body, cp + 6, f"chunk {ctype:#06x}")})
                    if ctype not in (0x2020, 0x2004, 0x2005, 0x2022, 0x2023, 0x2018, 0x2007):
                        if ctype != 0x2006:
                            last_target = None
                except struct.error as e:
                    rep.warn(f"frame {fi}: chunk {ctype:#06x} truncated ({e}); kept raw")
                    raw_chunks.append({"frame": fi, "type": CHUNK_NAMES.get(ctype, hex(ctype)), "data": Blob(body, cp + 6, "truncated chunk")})
                cp += clen
            if cp < fend:
                rep.unparsed.append(Blob(data[cp:fend], cp, f"frame {fi} trailing bytes"))
            frames.append(fr)
            pos = pos + flen
        if nframes > MAX_FRAMES:
            budget.note(rep, "aseprite frames", MAX_FRAMES)
        if pos < len(data):
            rep.unparsed.append(Blob(data[pos:], pos, "bytes after last frame"))
        # layer tree
        stack = []
        for L in layers:
            lvl = L["child_level"]
            while stack and stack[-1]["child_level"] >= lvl:
                stack.pop()
            L["parent"] = stack[-1]["index"] if stack else None
            L["path"] = "/".join([s["name"] for s in stack] + [L["name"]])
            if L["type"] == "group":
                stack.append(L)
        for L in layers:  # effective visibility (hidden parent hides children)
            v, p = L["visible"], L["parent"]
            while v and p is not None and p < len(layers):
                v = layers[p]["visible"]
                p = layers[p]["parent"]
            L["effectively_visible"] = v
        # previews
        for item in cels_pending:
            C, px = item[0], item[1]
            cw, ch = (item[2], item[3]) if len(item) > 2 else (C["width"], C["height"])
            if pix_budget[1] <= 0 or cw * ch > pix_budget[0] or cw * ch > budget.MAX_DECODE_PIXELS:
                C["preview"] = "skipped (preview budget)"
                continue
            pix_budget[0] -= cw * ch
            pix_budget[1] -= 1
            C["pixels"] = stats_and_preview(cw, ch, _to_rgba(px, cw, ch, depth, palette, tindex), 48)
        if len(cels_pending) > MAX_PREVIEWS:
            budget.note(rep, "aseprite cel previews", MAX_PREVIEWS, cels=len(cels_pending))
        comp = self._composite(frames, layers, w, h, depth, palette, tindex, cels_pending)
        if comp:
            rep.data["frame1_composite"] = comp
        rep.data.update({"layers": layers, "frames": frames, "tags": tags, "palette": palette_rows, "slices": slices,
                         "tilesets": tilesets, "color_profile": profile, "external_files": ext_files, "other_chunks": raw_chunks})
        total_ms = sum(f["duration_ms"] for f in frames)
        rep.summary.update({"canvas": f"{w}x{h}", "color_mode": hdr["color_mode"], "frames": len(frames),
                            "duration_ms": total_ms, "layers": len(layers), "cels": sum(len(f["cels"]) for f in frames),
                            "tags": [t["name"] for t in tags], "palette_colors": len(palette_rows), "slices": len(slices),
                            "tilesets": len(tilesets), "color_profile": profile["type"] if profile else None})
        self._md(rep, opts)

    def _composite(self, frames, layers, w, h, depth, palette, tindex, pending):
        if not frames or not w or not h or w * h > 4_000_000:
            return None
        pxmap = {id(it[0]): it[1] for it in pending if len(it) == 2}
        out = bytearray(w * h * 4)
        byframe = {f["index"]: f for f in frames}
        cels = sorted(frames[0]["cels"], key=lambda c: (c["layer"] + c["z_index"], c["z_index"]))
        drawn = 0
        for C in cels:
            src = C
            if C["type"] == "linked":
                lf = byframe.get(C.get("linked_frame"))
                src = next((c for c in (lf["cels"] if lf else []) if c["layer"] == C["layer"]), None)
                if src is None:
                    continue
            L = layers[C["layer"]] if C["layer"] < len(layers) else None
            px = pxmap.get(id(src))
            if not L or L["type"] != "image" or not L["effectively_visible"] or px is None or L.get("flags") and "reference layer" in L["flags"]:
                continue
            cw, ch = src["width"], src["height"]
            rgba = _to_rgba(px, cw, ch, depth, palette, tindex)
            op = C["opacity"] * L["opacity"] / (255 * 255)
            for yy in range(ch):
                ty = C["y"] + yy
                if not 0 <= ty < h:
                    continue
                for xx in range(cw):
                    tx = C["x"] + xx
                    if not 0 <= tx < w:
                        continue
                    s = (yy * cw + xx) * 4
                    a = rgba[s + 3] * op / 255
                    if a <= 0:
                        continue
                    d = (ty * w + tx) * 4
                    da = out[d + 3] / 255
                    oa = a + da * (1 - a)
                    for k in range(3):
                        out[d + k] = int((rgba[s + k] * a + out[d + k] * da * (1 - a)) / oa) if oa else 0
                    out[d + 3] = int(oa * 255)
            drawn += 1
        if not drawn:
            return None
        res = stats_and_preview(w, h, bytes(out), 64)
        res["note"] = "frame 1, visible image layers, normal alpha-over only (blend modes not applied)"
        return res

    def _md(self, rep, opts):
        d = rep.data
        rep.markdown_sections.append(("Layers", table([{"#": L["index"], "path": L["path"], "type": L["type"],
                                                         "visible": L["effectively_visible"], "blend": L["blend_mode"],
                                                         "opacity": L["opacity"], "tileset": L.get("tileset_index", "")}
                                                        for L in d["layers"]], opts)))
        rep.markdown_sections.append(("Frames", table([{"frame": f["index"] + 1, "duration_ms": f["duration_ms"],
                                                         "cels": ", ".join(f"L{c['layer']}@({c['x']},{c['y']}) {c['type']}"
                                                                           + (f"->f{c['linked_frame'] + 1}" if "linked_frame" in c else "")
                                                                           for c in f["cels"])} for f in d["frames"]], opts)))
        if d["tags"]:
            rep.markdown_sections.append(("Tags", table([{"name": t["name"], "frames": f"{t['from'] + 1}-{t['to'] + 1}",
                                                           "loop": t["loop"], "repeat": t["repeat"],
                                                           "user data": (t.get("user_data") or {}).get("text", "")} for t in d["tags"]], opts)))
        if d["slices"]:
            rep.markdown_sections.append(("Slices", table([{"name": s["name"], **{k: v for k, v in s["keys"][0].items()}}
                                                             for s in d["slices"] if s["keys"]], opts)))
        if d.get("frame1_composite"):
            rep.markdown_sections.append(("Frame 1 preview", f"```text\n{d['frame1_composite'].get('ascii_preview', '')}\n```"))
