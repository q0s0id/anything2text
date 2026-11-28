"""Windows bitmaps and icons — written from the documented BITMAPFILEHEADER / BITMAPINFOHEADER family (CORE, INFO,
V2/V3 masks, V4 colour space, V5 ICC profile) and the ICONDIR / CURSORDIR layout.

* ``bmp`` (.bmp/.dib/.rle): file header, every DIB header field, palette, bit masks, colour space / ICC profile;
  pixels decoded for 1/2/4/8/16/24/32 bpp, BI_RGB / BI_BITFIELDS / BI_ALPHABITFIELDS / BI_RLE8 / BI_RLE4 (deltas,
  absolute runs), bottom-up and top-down -> colour statistics + ASCII preview; embedded JPEG/PNG (BI_JPEG/BI_PNG) as a
  child; the pixel array is kept as a blob.
* ``ico`` (.ico/.cur): directory (sizes, colours, planes / hotspots, bit counts), every image: PNG ones as PNG children,
  DIB ones decoded (XOR bitmap + AND transparency mask, 32-bpp alpha) -> lossless PNG children; raw image bytes kept."""
from __future__ import annotations

import struct

from ..core import Blob, Report
from ..imaging import encode_png_rgba, stats_and_preview
from ..markdown import table
from ..registry import register
from .containers import convert_child

DIB_SIZES = {12: "BITMAPCOREHEADER", 40: "BITMAPINFOHEADER", 52: "BITMAPV2INFOHEADER", 56: "BITMAPV3INFOHEADER",
             64: "OS22XBITMAPHEADER", 108: "BITMAPV4HEADER", 124: "BITMAPV5HEADER"}
COMP = {0: "BI_RGB", 1: "BI_RLE8", 2: "BI_RLE4", 3: "BI_BITFIELDS", 4: "BI_JPEG", 5: "BI_PNG", 6: "BI_ALPHABITFIELDS",
        11: "BI_CMYK", 12: "BI_CMYKRLE8", 13: "BI_CMYKRLE4"}
CSTYPE = {0: "LCS_CALIBRATED_RGB", 0x73524742: "LCS_sRGB", 0x57696E20: "LCS_WINDOWS_COLOR_SPACE",
          0x4C494E4B: "PROFILE_LINKED", 0x4D424544: "PROFILE_EMBEDDED"}
MAX_PIXELS = 1 << 26


class BmpError(ValueError):
    pass


def dib_header(d: bytes, o: int):
    if o + 4 > len(d):
        raise BmpError("DIB header truncated")
    hs = struct.unpack_from("<I", d, o)[0]
    if hs not in DIB_SIZES or o + hs > len(d):
        raise BmpError(f"unknown DIB header size {hs}")
    h = {"header_size": hs, "header_type": DIB_SIZES[hs]}
    if hs == 12:
        w, ht, planes, bpp = struct.unpack_from("<HHHH", d, o + 4)
        h.update(width=w, height=ht, planes=planes, bit_count=bpp, compression=0)
    else:
        w, ht, planes, bpp, comp, simg, xp, yp, used, imp = struct.unpack_from("<iiHHIIiiII", d, o + 4)
        h.update(width=w, height=ht, planes=planes, bit_count=bpp, compression=comp, size_image=simg,
                 x_pels_per_meter=xp, y_pels_per_meter=yp, colors_used=used, colors_important=imp)
        if hs >= 52:
            h["masks"] = list(struct.unpack_from("<III", d, o + 40)) + ([struct.unpack_from("<I", d, o + 52)[0]] if hs >= 56 else [])
        if hs >= 108:
            cs = struct.unpack_from("<I", d, o + 56)[0]
            h["cs_type"] = CSTYPE.get(cs, f"0x{cs:08x}")
            h["endpoints"] = list(struct.unpack_from("<9i", d, o + 60))
            h["gamma"] = list(struct.unpack_from("<3I", d, o + 96))
        if hs >= 124:
            intent, pdata, psize, _r = struct.unpack_from("<IIII", d, o + 108)
            h.update(intent=intent, profile_data=pdata, profile_size=psize)
    h["compression_name"] = COMP.get(h["compression"], str(h["compression"]))
    return h


def _mask_shift(m):
    if not m:
        return 0, 0
    s = (m & -m).bit_length() - 1
    return s, (m >> s).bit_length()


def decode_dib(d: bytes, o: int, pixel_off: int | None = None, icon: bool = False):
    """-> (header dict, width, height, rgba bytes, palette list, pixel array (start, end))."""
    h = dib_header(d, o)
    w, ht, bpp, comp = h["width"], h["height"], h["bit_count"], h["compression"]
    top_down = ht < 0
    ht = abs(ht)
    if icon:
        ht //= 2
    if w <= 0 or ht <= 0 or w * ht > MAX_PIXELS:
        raise BmpError(f"bad dimensions {w}x{ht}")
    p = o + h["header_size"]
    masks = h.get("masks")
    if comp in (3, 6) and h["header_size"] == 40:
        n = 4 if comp == 6 else 3
        masks = list(struct.unpack_from(f"<{n}I", d, p))
        p += 4 * n
        h["masks"] = masks
    pal = []
    if bpp <= 8:
        n = h.get("colors_used") or (1 << bpp)
        n = min(n, 1 << bpp)
        es = 3 if h["header_size"] == 12 else 4
        for i in range(n):
            if p + es > len(d):
                raise BmpError("palette truncated")
            b, g, r = d[p], d[p + 1], d[p + 2]
            pal.append((r, g, b))
            p += es
    elif h.get("colors_used") and h["header_size"] != 12:
        p += 4 * h["colors_used"]  # optional palette for >8 bpp (optimisation hint)
    start = pixel_off if pixel_off is not None else p
    stride = ((w * bpp + 31) // 32) * 4
    out = bytearray(w * ht * 4)
    if comp in (1, 2):
        idx = _rle(d, start, w, ht, comp == 2, h.get("size_image") or len(d) - start)
        end = idx[1]
        for y in range(ht):
            ry = y if top_down else ht - 1 - y
            for x in range(w):
                v = idx[0][ry * w + x]
                if v < 0:  # skipped by a delta: transparent
                    continue
                r, g, b = pal[v] if v < len(pal) else (0, 0, 0)
                q = (y * w + x) * 4
                out[q:q + 4] = bytes((r, g, b, 255))
        return h, w, ht, bytes(out), pal, (start, end)
    if comp not in (0, 3, 6):
        raise BmpError(f"compression {h['compression_name']} not decoded here")
    need = stride * ht
    if start + need > len(d):
        raise BmpError("pixel array truncated")
    if comp == 0 and bpp == 16:
        masks = [0x7C00, 0x03E0, 0x001F, 0]
    if comp == 0 and bpp == 32:
        masks = [0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000]
    alpha_seen = False
    for y in range(ht):
        ry = y if top_down else ht - 1 - y
        row = d[start + ry * stride:start + (ry + 1) * stride]
        q = y * w * 4
        if bpp == 24:
            for x in range(w):
                b, g, r = row[3 * x:3 * x + 3]
                out[q:q + 4] = bytes((r, g, b, 255))
                q += 4
        elif bpp in (16, 32):
            sh = [_mask_shift(m) for m in (masks + [0] * 4)[:4]]
            size = bpp // 8
            for x in range(w):
                v = int.from_bytes(row[size * x:size * x + size], "little")
                px = []
                for k, (s, bits) in enumerate(sh):
                    if not bits:
                        px.append(255 if k == 3 else 0)
                        continue
                    c = (v >> s) & ((1 << bits) - 1)
                    px.append(c * 255 // ((1 << bits) - 1))
                if sh[3][1] and px[3]:
                    alpha_seen = True
                out[q:q + 4] = bytes(px)
                q += 4
        elif bpp in (1, 2, 4, 8):
            per = 8 // bpp
            mask = (1 << bpp) - 1
            for x in range(w):
                v = (row[x // per] >> ((per - 1 - x % per) * bpp)) & mask
                r, g, b = pal[v] if v < len(pal) else (0, 0, 0)
                out[q:q + 4] = bytes((r, g, b, 255))
                q += 4
        else:
            raise BmpError(f"unsupported bit count {bpp}")
    if bpp == 32 and comp == 0 and not alpha_seen and not icon:
        out[3::4] = b"\xff" * (w * ht)  # BI_RGB 32-bit: the 4th byte is unused unless any pixel sets it
    h["alpha_channel_used"] = alpha_seen if bpp in (16, 32) else False
    return h, w, ht, bytes(out), pal, (start, start + need)


def _rle(d, p, w, ht, four, limit):
    idx = [-1] * (w * ht)
    x = y = 0
    end = min(len(d), p + limit)
    while p + 1 < end:
        n, c = d[p], d[p + 1]
        p += 2
        if n:
            for k in range(n):
                if x < w and y < ht:
                    idx[y * w + x] = ((c >> 4) if k % 2 == 0 else (c & 15)) if four else c
                x += 1
            continue
        if c == 0:
            x, y = 0, y + 1
        elif c == 1:
            break
        elif c == 2:
            if p + 2 > end:
                break
            x += d[p]
            y += d[p + 1]
            p += 2
        else:
            nb = (c + 1) // 2 if four else c
            for k in range(c):
                v = (d[p + k // 2] >> 4 if k % 2 == 0 else d[p + k // 2] & 15) if four else d[p + k]
                if x < w and y < ht:
                    idx[y * w + x] = v
                x += 1
            p += nb + (nb & 1)
        if y >= ht:
            break
    return idx, p



def icon_dib_rgba(b: bytes):
    """An icon/cursor DIB (XOR bitmap + AND mask, height doubled) -> (header, w, h, straight RGBA, palette, mask_ok).
    32-bpp images with a used alpha channel keep their alpha; otherwise AND-mask bits make pixels transparent."""
    h, w, ht, rgba, pal, span = decode_dib(b, 0, icon=True)
    if h["bit_count"] == 32 and h.get("alpha_channel_used"):
        return h, w, ht, rgba, pal, True
    rgba = bytearray(rgba)
    if h["bit_count"] == 32:
        rgba[3::4] = b"\xff" * (w * ht)
    stride = ((w + 31) // 32) * 4
    m0 = span[1]
    if m0 + stride * ht > len(b):
        return h, w, ht, bytes(rgba), pal, False
    for y in range(ht):
        row = b[m0 + (ht - 1 - y) * stride:m0 + (ht - y) * stride]
        for x in range(w):
            if (row[x >> 3] >> (7 - (x & 7))) & 1:
                rgba[(y * w + x) * 4 + 3] = 0
    return h, w, ht, bytes(rgba), pal, True

def _palette_hex(pal):
    return ["#%02X%02X%02X" % c for c in pal]


@register
class BmpConverter:
    id = "bmp"
    name = "Windows bitmap (BMP/DIB)"
    extensions = (".bmp", ".dib", ".rle")
    description = ("File + DIB header (CORE/INFO/V2-V5: masks, colour space, ICC profile), palette, pixels decoded "
                   "(1-32 bpp, RGB / bit fields / RLE8 / RLE4) -> colour stats + ASCII preview; pixel array kept.")

    def sniff(self, head, path):
        if head[:2] != b"BM" or len(head) < 18:
            return 0.0
        return 0.85 if struct.unpack_from("<I", head, 14)[0] in DIB_SIZES else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            fsize, r1, r2, off = struct.unpack_from("<IHHI", data, 2)
            fh = {"file_size": fsize, "reserved1": r1, "reserved2": r2, "pixel_offset": off}
            if fsize != len(data):
                rep.warn(f"file header says {fsize} bytes, file has {len(data)}")
            h = dib_header(data, 14)
            img = {}
            if h["compression"] in (4, 5):
                body = data[off:off + (h.get("size_image") or len(data) - off)]
                ch = convert_child(body, f"{path}!/embedded.{'jpg' if h['compression'] == 4 else 'png'}", opts)
                rep.children.append(ch)
                pal, span = [], (off, off + len(body))
            else:
                h, w, ht, rgba, pal, span = decode_dib(data, 14, off)
                img = stats_and_preview(w, ht, rgba)
        except (BmpError, struct.error, IndexError) as ex:
            rep.errors.append({"converter": self.id, "error": f"bitmap not decodable: {ex}"})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        if h.get("profile_size") and h.get("cs_type") == "PROFILE_EMBEDDED":
            a = 14 + h["profile_data"]
            h["icc_profile"] = Blob(data[a:a + h["profile_size"]], a, "ICC profile")
        rep.data = {"file_header": fh, "dib_header": h, "palette": _palette_hex(pal) if pal else None, "image": img,
                    "pixels": Blob(data[span[0]:span[1]], span[0], "pixel array")}
        if span[1] < len(data) and data[span[1]:].strip(b"\0") and not h.get("icc_profile"):
            rep.unparsed.append(Blob(data[span[1]:], span[1], "bytes after the pixel array"))
        rep.summary = {"width": h["width"], "height": abs(h["height"]), "bit_count": h["bit_count"],
                       "compression": h["compression_name"], "top_down": h["height"] < 0, "header": h["header_type"],
                       "palette_colors": len(pal)}
        return rep


@register
class IcoConverter:
    id = "ico"
    name = "Windows icon / cursor (ICO/CUR)"
    extensions = (".ico", ".cur")
    description = "Icon directory, every image (PNG or DIB with AND mask, cursor hotspots) as a lossless PNG child."

    def sniff(self, head, path):
        try:
            ents = self._dir(head)
        except (BmpError, struct.error):
            return 0.0
        e = ents[0]
        b = head[e["offset"]:e["offset"] + 8]
        ok = b[:8] == b"\x89PNG\r\n\x1a\n" or (len(b) >= 4 and struct.unpack_from("<I", b)[0] == 40)
        if not ok and e["offset"] + 8 <= len(head):
            return 0.0
        return 0.8 if path.lower().endswith((".ico", ".cur")) or ok else 0.0

    @staticmethod
    def _dir(d):
        if len(d) < 6:
            raise BmpError("short")
        r, typ, n = struct.unpack_from("<HHH", d, 0)
        if r or typ not in (1, 2) or not 0 < n <= 512 or 6 + 16 * n > len(d):
            raise BmpError("not an icon directory")
        out = []
        for i in range(n):
            w, h, cc, res, a, b, size, off = struct.unpack_from("<BBBBHHII", d, 6 + 16 * i)
            if off < 6 + 16 * n or not size:
                raise BmpError("bad icon entry")
            e = {"index": i, "width": w or 256, "height": h or 256, "color_count": cc, "reserved": res, "size": size, "offset": off}
            if typ == 1:
                e.update(planes=a, bit_count=b)
            else:
                e.update(hotspot_x=a, hotspot_y=b)
            out.append(e)
        return out

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            ents = self._dir(data)
        except (BmpError, struct.error) as ex:
            rep.errors.append({"converter": self.id, "error": str(ex)})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        kind = "cursor" if struct.unpack_from("<H", data, 2)[0] == 2 else "icon"
        best = None
        for e in ents:
            b = data[e["offset"]:e["offset"] + e["size"]]
            if len(b) < e["size"]:
                e["problem"] = "image runs past the end of the file"
            if b[:8] == b"\x89PNG\r\n\x1a\n":
                e["format"] = "png"  # the PNG child report holds every byte of it
                ch = convert_child(b, f"{path}!/image{e['index']}.png", opts)
            else:
                e["format"] = "dib"
                e["raw"] = Blob(b, e["offset"], f"image {e['index']} (DIB: XOR bitmap + AND mask)")
                try:
                    h, w, ht, rgba, pal, mask_ok = icon_dib_rgba(b)
                    if not mask_ok:
                        e["problem"] = "AND mask missing / truncated"
                    e["dib"] = {k: h[k] for k in ("header_type", "width", "height", "bit_count", "compression_name") if k in h}
                    if pal:
                        e["palette"] = _palette_hex(pal)
                    if best is None or w * ht > best[0] * best[1]:
                        best = (w, ht, rgba)
                    ch = convert_child(encode_png_rgba(w, ht, rgba), f"{path}!/image{e['index']}_{w}x{ht}.png", opts)
                except (BmpError, struct.error, IndexError) as ex:
                    e["problem"] = f"DIB not decodable: {ex}"
                    continue
            e["child"] = len(rep.children)
            rep.children.append(ch)
        rep.data = {"type": kind, "images": ents}
        if best:
            rep.data["largest_dib_image"] = stats_and_preview(*best)
        rep.summary = {"type": kind, "images": len(ents), "sizes": [f"{e['width']}x{e['height']}" for e in ents],
                       "formats": sorted({e.get("format", "?") for e in ents})}
        rep.markdown_sections.append(("Images", table([{k: e.get(k) for k in ("index", "width", "height", "bit_count", "hotspot_x",
                                                                             "hotspot_y", "format", "size", "problem") if k in e}
                                                      for e in ents], opts)))
        return rep
