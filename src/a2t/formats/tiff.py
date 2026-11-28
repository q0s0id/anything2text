"""TIFF / BigTIFF / DNG (and other TIFF-based raw files): every IFD in the chain, SubIFDs, Exif / GPS / Interop
IFDs, all tags with names and typed values, plus strip / tile decoding (none, LZW, Deflate, PackBits; horizontal
predictor) of 8-bit gray / RGB(A) / palette and 1-bit bilevel images into pixel stats + a PNG child."""
from __future__ import annotations

import struct
import zlib

from ..core import Blob, Report
from ..imaging import encode_png_rgba, stats_and_preview
from ..registry import register
from .containers import convert_child

TAGS = {
    254: "NewSubfileType", 255: "SubfileType", 256: "ImageWidth", 257: "ImageLength", 258: "BitsPerSample",
    259: "Compression", 262: "PhotometricInterpretation", 263: "Threshholding", 266: "FillOrder", 269: "DocumentName",
    270: "ImageDescription", 271: "Make", 272: "Model", 273: "StripOffsets", 274: "Orientation", 277: "SamplesPerPixel",
    278: "RowsPerStrip", 279: "StripByteCounts", 280: "MinSampleValue", 281: "MaxSampleValue", 282: "XResolution",
    283: "YResolution", 284: "PlanarConfiguration", 285: "PageName", 286: "XPosition", 287: "YPosition",
    290: "GrayResponseUnit", 291: "GrayResponseCurve", 292: "T4Options", 293: "T6Options", 296: "ResolutionUnit",
    297: "PageNumber", 301: "TransferFunction", 305: "Software", 306: "DateTime", 315: "Artist", 316: "HostComputer",
    317: "Predictor", 318: "WhitePoint", 319: "PrimaryChromaticities", 320: "ColorMap", 321: "HalftoneHints",
    322: "TileWidth", 323: "TileLength", 324: "TileOffsets", 325: "TileByteCounts", 330: "SubIFDs", 332: "InkSet",
    333: "InkNames", 338: "ExtraSamples", 339: "SampleFormat", 340: "SMinSampleValue", 341: "SMaxSampleValue",
    347: "JPEGTables", 512: "JPEGProc", 513: "JPEGInterchangeFormat", 514: "JPEGInterchangeFormatLength",
    529: "YCbCrCoefficients", 530: "YCbCrSubSampling", 531: "YCbCrPositioning", 532: "ReferenceBlackWhite",
    700: "XMP", 18246: "Rating", 18249: "RatingPercent", 32781: "ImageID", 33421: "CFARepeatPatternDim",
    33422: "CFAPattern", 33432: "Copyright", 33434: "ExposureTime", 33437: "FNumber", 33723: "IPTC-NAA",
    34377: "Photoshop", 34665: "ExifIFD", 34675: "ICCProfile", 34850: "ExposureProgram", 34853: "GPSIFD",
    34855: "ISOSpeedRatings", 34858: "TimeZoneOffset", 34864: "SensitivityType", 36864: "ExifVersion",
    36867: "DateTimeOriginal", 36868: "DateTimeDigitized", 36880: "OffsetTime", 37121: "ComponentsConfiguration",
    37377: "ShutterSpeedValue", 37378: "ApertureValue", 37380: "ExposureBiasValue", 37381: "MaxApertureValue",
    37383: "MeteringMode", 37384: "LightSource", 37385: "Flash", 37386: "FocalLength", 37500: "MakerNote",
    37510: "UserComment", 37520: "SubSecTime", 40960: "FlashpixVersion", 40961: "ColorSpace",
    40962: "PixelXDimension", 40963: "PixelYDimension", 40965: "InteroperabilityIFD", 41986: "ExposureMode",
    41987: "WhiteBalance", 41989: "FocalLengthIn35mmFilm", 41990: "SceneCaptureType", 42016: "ImageUniqueID",
    42033: "BodySerialNumber", 42034: "LensSpecification", 42035: "LensMake", 42036: "LensModel",
    50706: "DNGVersion", 50707: "DNGBackwardVersion", 50708: "UniqueCameraModel", 50709: "LocalizedCameraModel",
    50710: "CFAPlaneColor", 50711: "CFALayout", 50712: "LinearizationTable", 50713: "BlackLevelRepeatDim",
    50714: "BlackLevel", 50717: "WhiteLevel", 50718: "DefaultScale", 50719: "DefaultCropOrigin",
    50720: "DefaultCropSize", 50721: "ColorMatrix1", 50722: "ColorMatrix2", 50723: "CameraCalibration1",
    50727: "AnalogBalance", 50728: "AsShotNeutral", 50730: "BaselineExposure", 50731: "BaselineNoise",
    50732: "BaselineSharpness", 50733: "BayerGreenSplit", 50734: "LinearResponseLimit", 50735: "CameraSerialNumber",
    50736: "LensInfo", 50739: "ShadowScale", 50740: "DNGPrivateData", 50741: "MakerNoteSafety",
    50778: "CalibrationIlluminant1", 50779: "CalibrationIlluminant2", 50781: "RawDataUniqueID",
    50827: "OriginalRawFileName", 50829: "ActiveArea", 50931: "CameraCalibrationSignature",
    50932: "ProfileCalibrationSignature", 50936: "ProfileName", 50941: "ProfileEmbedPolicy", 50942: "ProfileCopyright",
    50964: "ForwardMatrix1", 50965: "ForwardMatrix2", 51041: "NoiseProfile", 51125: "DefaultUserCrop",
}
GPS_TAGS = {0: "GPSVersionID", 1: "GPSLatitudeRef", 2: "GPSLatitude", 3: "GPSLongitudeRef", 4: "GPSLongitude",
            5: "GPSAltitudeRef", 6: "GPSAltitude", 7: "GPSTimeStamp", 18: "GPSMapDatum", 29: "GPSDateStamp"}
INTEROP_TAGS = {1: "InteroperabilityIndex", 2: "InteroperabilityVersion"}
TYPES = {1: ("BYTE", 1), 2: ("ASCII", 1), 3: ("SHORT", 2), 4: ("LONG", 4), 5: ("RATIONAL", 8), 6: ("SBYTE", 1),
         7: ("UNDEFINED", 1), 8: ("SSHORT", 2), 9: ("SLONG", 4), 10: ("SRATIONAL", 8), 11: ("FLOAT", 4),
         12: ("DOUBLE", 8), 13: ("IFD", 4), 16: ("LONG8", 8), 17: ("SLONG8", 8), 18: ("IFD8", 8)}
COMPRESSION = {1: "none", 2: "CCITT RLE", 3: "CCITT T.4", 4: "CCITT T.6", 5: "LZW", 6: "old JPEG", 7: "JPEG",
               8: "Deflate", 32946: "Deflate (PKZIP)", 32773: "PackBits", 34712: "JPEG 2000", 34892: "lossy JPEG (DNG)",
               50000: "zstd", 50001: "WebP", 52546: "JPEG XL"}
PHOTOMETRIC = {0: "WhiteIsZero", 1: "BlackIsZero", 2: "RGB", 3: "Palette", 4: "TransparencyMask", 5: "CMYK",
               6: "YCbCr", 8: "CIELab", 32803: "CFA", 34892: "LinearRaw"}
IFD_POINTERS = {34665: ("exif", TAGS), 34853: ("gps", GPS_TAGS), 40965: ("interop", INTEROP_TAGS)}
MAX_VALUES = 64
MAX_PIXELS = 4096 * 4096


def lzw_decode(data: bytes, expected: int) -> bytes:
    """TIFF LZW (MSB-first, early change, ClearCode 256, EOI 257)."""
    out = bytearray()
    table = [bytes([i]) for i in range(256)] + [b"", b""]
    width, bitpos, nbits, prev = 9, 0, len(data) * 8, None
    while bitpos + width <= nbits and len(out) < expected:
        b = int.from_bytes(data[bitpos >> 3:(bitpos >> 3) + 3].ljust(3, b"\0"), "big")
        code = (b >> (24 - (bitpos & 7) - width)) & ((1 << width) - 1)
        bitpos += width
        if code == 256:
            table = table[:258]
            width, prev = 9, None
            continue
        if code == 257:
            break
        if prev is None:
            entry = table[code]
        elif code < len(table):
            entry = table[code]
            table.append(prev + entry[:1])
        elif code == len(table):
            entry = prev + prev[:1]
            table.append(entry)
        else:
            raise ValueError(f"LZW code {code} out of range")
        out += entry
        prev = entry
        if len(table) + 1 >= (1 << width) and width < 12:
            width += 1
    return bytes(out)


def packbits_decode(data: bytes, expected: int) -> bytes:
    out, i = bytearray(), 0
    while i < len(data) and len(out) < expected:
        n = data[i]
        i += 1
        if n < 128:
            out += data[i:i + n + 1]
            i += n + 1
        elif n > 128:
            out += data[i:i + 1] * (257 - n)
            i += 1
    return bytes(out)


class Tiff:
    def __init__(self, data: bytes, base: int = 0):
        self.d = data
        self.bo = "<" if data[base:base + 2] == b"II" else ">"
        magic = struct.unpack_from(self.bo + "H", data, base + 2)[0]
        self.big = magic == 43
        if magic not in (42, 43):
            raise ValueError(f"bad TIFF magic {magic}")
        self.base = base
        if self.big:
            bs, _z, self.first = struct.unpack_from(self.bo + "HHQ", data, base + 4)
            if bs != 8:
                raise ValueError("BigTIFF offset size is not 8")
        else:
            self.first = struct.unpack_from(self.bo + "I", data, base + 4)[0]

    def u(self, fmt, off):
        return struct.unpack_from(self.bo + fmt, self.d, self.base + off)

    def value(self, typ, cnt, raw: bytes):
        tname, size = TYPES.get(typ, (f"type {typ}", 1))
        b = raw[:size * cnt]
        if typ == 2:
            parts = b.rstrip(b"\0").split(b"\0")
            s = [p.decode("utf-8", "replace") if not all(c < 128 for c in p) else p.decode("ascii") for p in parts]
            return s[0] if len(s) == 1 else s
        if typ in (1, 7) and typ == 7:
            return {"hex": b[:256].hex(), **({"truncated": True} if len(b) > 256 else {})}
        n = min(cnt, len(b) // size) if size else 0
        fmt = {1: "B", 6: "b", 3: "H", 8: "h", 4: "I", 13: "I", 9: "i", 11: "f", 12: "d", 16: "Q", 18: "Q", 17: "q"}.get(typ)
        if fmt:
            v = list(struct.unpack(self.bo + f"{n}{fmt}", b[:n * size]))
        elif typ in (5, 10):
            nums = struct.unpack(self.bo + f"{2 * n}{'I' if typ == 5 else 'i'}", b[:8 * n])
            v = [(nums[i] / nums[i + 1] if nums[i + 1] else None) for i in range(0, 2 * n, 2)]
            v = [round(x, 9) if x is not None else None for x in v]
        else:
            return {"hex": b[:256].hex()}
        return v[0] if cnt == 1 and v else v

    def read_ifd(self, off, names):
        d = self.d
        if self.big:
            n = self.u("Q", off)[0]
            esz, hdr, inline = 20, 8, 8
        else:
            n = self.u("H", off)[0]
            esz, hdr, inline = 12, 2, 4
        if n > 4096:
            raise ValueError(f"IFD at {off} claims {n} entries")
        entries, raw = [], {}
        for i in range(n):
            e = off + hdr + i * esz
            if self.base + e + esz > len(d):
                raise ValueError(f"IFD at {off} truncated")
            if self.big:
                tag, typ, cnt = self.u("HHQ", e)
                vfield = e + 12
            else:
                tag, typ, cnt = self.u("HHI", e)
                vfield = e + 8
            size = TYPES.get(typ, ("", 1))[1] * cnt
            if size <= inline:
                voff = vfield
            else:
                voff = self.u("Q" if self.big else "I", vfield)[0]
            vb = d[self.base + voff:self.base + voff + size]
            full = self.value(typ, cnt, vb)
            raw[tag] = (typ, cnt, full)
            ent = {"tag": tag, "name": names.get(tag, f"0x{tag:04X}"), "type": TYPES.get(typ, (f"type {typ}",))[0],
                   "count": cnt}
            if size > inline:
                ent["value_offset"] = voff
            if len(vb) < size:
                ent["truncated"] = True
            if isinstance(full, list) and len(full) > MAX_VALUES:
                ent["value"] = full[:MAX_VALUES]
                ent["values_shown"] = MAX_VALUES
            else:
                ent["value"] = full
            if tag == 259 and names is TAGS:
                ent["meaning"] = COMPRESSION.get(full, "unknown")
            elif tag == 262 and names is TAGS:
                ent["meaning"] = PHOTOMETRIC.get(full, "unknown")
            elif tag == 700 and typ in (1, 7):
                ent["value"] = vb.decode("utf-8", "replace")
            entries.append(ent)
        nxt_off = off + hdr + n * esz
        nxt = self.u("Q" if self.big else "I", nxt_off)[0] if self.base + nxt_off + inline <= len(d) else 0
        return entries, raw, nxt


def _ints(v):
    return v if isinstance(v, list) else [v]


def decode_image(t: Tiff, raw: dict):
    """Return (width, height, rgba, notes) or raise ValueError with the reason it is not decoded."""
    g = lambda tag, dflt=None: raw[tag][2] if tag in raw else dflt
    w, h = g(256), g(257)
    if not isinstance(w, int) or not isinstance(h, int) or w <= 0 or h <= 0:
        raise ValueError("no image size")
    if w * h > MAX_PIXELS:
        raise ValueError(f"{w}x{h} exceeds the pixel budget")
    comp, phot = g(259, 1), g(262)
    spp, bps = g(277, 1), _ints(g(258, 1))
    pred, planar = g(317, 1), g(284, 1)
    if comp not in (1, 5, 8, 32946, 32773):
        raise ValueError(f"compression {COMPRESSION.get(comp, comp)} not decoded")
    if planar != 1:
        raise ValueError("planar configuration 2 not decoded")
    if any(b != bps[0] for b in bps) or bps[0] not in (1, 8):
        raise ValueError(f"bits per sample {bps} not decoded")
    bits = bps[0]
    if phot not in (0, 1, 2, 3) or (phot == 2 and spp < 3):
        raise ValueError(f"photometric {PHOTOMETRIC.get(phot, phot)} / {spp} samples not decoded")
    if bits == 1 and (spp != 1 or phot not in (0, 1)):
        raise ValueError("1-bit images only for bilevel gray")
    if 322 in raw:
        tw, th = g(322), g(323)
        offs, cnts = _ints(g(324)), _ints(g(325))
        across = (w + tw - 1) // tw
        pieces = [(offs[i], cnts[i], (i % across) * tw, (i // across) * th, tw, th) for i in range(len(offs))]
    else:
        rps = min(g(278, h) or h, h)
        offs, cnts = _ints(g(273)), _ints(g(279))
        pieces = [(offs[i], cnts[i], 0, i * rps, w, min(rps, h - i * rps)) for i in range(len(offs))]
    row_bytes = lambda pw: (pw * spp * bits + 7) // 8
    img = bytearray(row_bytes(w) * h)
    for off, cnt, x0, y0, pw, ph in pieces:
        if y0 >= h:
            continue
        src = t.d[t.base + off:t.base + off + cnt]
        need = row_bytes(pw) * ph
        if comp == 1:
            buf = src
        elif comp == 5:
            buf = lzw_decode(src, need)
        elif comp == 32773:
            buf = packbits_decode(src, need)
        else:
            buf = zlib.decompressobj().decompress(src, need)
        buf = bytearray(buf[:need].ljust(need, b"\0"))
        rb = row_bytes(pw)
        if pred == 2 and bits == 8:
            for y in range(ph):
                r = y * rb
                for i in range(spp, rb):
                    buf[r + i] = (buf[r + i] + buf[r + i - spp]) & 255
        elif pred not in (1, None):
            raise ValueError(f"predictor {pred} not decoded")
        full_rb = row_bytes(w)
        for y in range(min(ph, h - y0)):
            if bits == 8:
                n = min(pw, w - x0) * spp
                img[(y0 + y) * full_rb + x0 * spp:(y0 + y) * full_rb + x0 * spp + n] = buf[y * rb:y * rb + n]
            else:
                img[(y0 + y) * full_rb:(y0 + y + 1) * full_rb] = buf[y * rb:y * rb + full_rb]
    rgba = bytearray(w * h * 4)
    cmap = _ints(g(320, [])) if phot == 3 else None
    if phot == 3 and len(cmap) < 3 * 256:
        raise ValueError("palette image without a full ColorMap")
    full_rb = row_bytes(w)
    for y in range(h):
        for x in range(w):
            o = (y * w + x) * 4
            if bits == 1:
                bit = (img[y * full_rb + (x >> 3)] >> (7 - (x & 7))) & 1
                v = 255 if bit else 0
                if phot == 0:
                    v = 255 - v
                rgba[o:o + 4] = bytes((v, v, v, 255))
                continue
            p = (y * w + x) * spp
            if phot in (0, 1):
                v = img[p] if phot == 1 else 255 - img[p]
                a = img[p + 1] if spp > 1 else 255
                rgba[o:o + 4] = bytes((v, v, v, a))
            elif phot == 2:
                a = img[p + 3] if spp > 3 else 255
                rgba[o:o + 4] = bytes((img[p], img[p + 1], img[p + 2], a))
            else:
                i = img[p]
                rgba[o:o + 4] = bytes((cmap[i] >> 8, cmap[256 + i] >> 8, cmap[512 + i] >> 8, 255))
    return w, h, bytes(rgba)


@register
class TiffConverter:
    id = "tiff"
    name = "TIFF / BigTIFF / DNG image"
    extensions = (".tif", ".tiff", ".dng", ".btf", ".tf8", ".nef", ".cr2", ".arw", ".pef", ".orf", ".srw", ".3fr", ".erf")
    description = ("Every IFD (chain, SubIFDs, Exif / GPS / Interop) with all tags, typed values and names (baseline, "
                   "Exif, DNG); strips / tiles of 1/8-bit gray, RGB(A), palette images (none / LZW / Deflate / "
                   "PackBits, predictor 2) decoded to pixel stats + PNG children.")

    def sniff(self, head, path):
        if head[:4] in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"):
            return 0.95
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            t = Tiff(data)
        except Exception as ex:
            rep.errors.append({"converter": self.id, "error": f"not a TIFF: {ex}"})
            rep.unparsed.append(Blob(data, 0, "data"))
            return rep
        ifds, seen, images = [], set(), 0
        queue = [(t.first, "IFD0", TAGS, "main")]
        chain_index = 0
        while queue:
            off, label, names, kind = queue.pop(0)
            if not off or off in seen or len(seen) > 1024:
                continue
            seen.add(off)
            try:
                entries, raw, nxt = t.read_ifd(off, names)
            except Exception as ex:
                rep.warn(f"{label} at {off}: {ex}")
                continue
            ifd = {"label": label, "offset": off, "kind": kind, "entries": entries}
            for tag, (sub, snames) in IFD_POINTERS.items():
                if tag in raw and isinstance(raw[tag][2], int):
                    queue.append((raw[tag][2], f"{label}.{sub}", snames, sub))
            if 330 in raw:
                for i, so in enumerate(_ints(raw[330][2])):
                    if isinstance(so, int):
                        queue.append((so, f"{label}.SubIFD{i}", TAGS, "subifd"))
            if kind in ("main", "subifd") and 256 in raw:
                g = lambda k, dflt=None: raw[k][2] if k in raw else dflt
                info = {"width": g(256), "height": g(257), "bits_per_sample": g(258, 1), "samples_per_pixel": g(277, 1),
                        "compression": COMPRESSION.get(g(259, 1), g(259, 1)),
                        "photometric": PHOTOMETRIC.get(g(262), g(262)), "tiled": 322 in raw,
                        "new_subfile_type": g(254, 0)}
                ifd["image"] = info
                try:
                    w, h, rgba = decode_image(t, raw)
                    info["pixels"] = stats_and_preview(w, h, rgba)
                    images += 1
                    rep.children.append(convert_child(encode_png_rgba(w, h, rgba), f"{path}!/{label}.png", opts))
                except Exception as ex:
                    info["pixels_not_decoded"] = str(ex)
            ifds.append(ifd)
            if kind == "main" and nxt:
                chain_index += 1
                queue.append((nxt, f"IFD{chain_index}", TAGS, "main"))
        first = {e["name"]: e["value"] for e in ifds[0]["entries"]} if ifds else {}
        dng = first.get("DNGVersion")
        rep.data = {"byte_order": "little-endian (II)" if t.bo == "<" else "big-endian (MM)",
                    "variant": "BigTIFF" if t.big else "TIFF", "first_ifd_offset": t.first,
                    **({"dng_version": ".".join(map(str, dng)) if isinstance(dng, list) else str(dng)} if dng is not None else {}), "ifds": ifds}
        rep.summary = {"variant": ("DNG " if dng is not None else "") + ("BigTIFF" if t.big else "TIFF"),
                       "pages": sum(1 for i in ifds if i["kind"] == "main"), "ifds": len(ifds),
                       "images_decoded": images,
                       **{k: first[k] for k in ("Make", "Model", "Software", "DateTime", "ImageDescription",
                                                "UniqueCameraModel") if k in first}}
        if ifds and "image" in ifds[0]:
            rep.summary["size"] = f"{ifds[0]['image']['width']}x{ifds[0]['image']['height']}"
        return rep
