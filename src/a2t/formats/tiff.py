"""TIFF / BigTIFF / DNG (and other TIFF-based raw files): every IFD in the chain, SubIFDs, Exif / GPS / Interop
IFDs, all tags with names and typed values, plus strip / tile decoding (none, LZW, Deflate, PackBits; horizontal
predictor) of 8-bit gray / RGB(A) / palette and 1-bit bilevel images into pixel stats + a PNG child."""
from __future__ import annotations

import struct
import zlib
from array import array

from .. import ccitt, jpegdec, zstd
from ..core import Blob, Report
from ..imaging import ORIENTATION, apply_orientation, encode_png_rgba, stats_and_preview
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
    # more Exif 2.32 tags (IFD0 / Exif IFD)
    34852: "SpectralSensitivity", 34856: "OECF", 34866: "RecommendedExposureIndex", 36881: "OffsetTimeOriginal",
    36882: "OffsetTimeDigitized", 37122: "CompressedBitsPerPixel", 37379: "BrightnessValue", 37382: "SubjectDistance",
    37396: "SubjectArea", 37521: "SubSecTimeOriginal", 37522: "SubSecTimeDigitized", 40091: "XPTitle",
    40092: "XPComment", 40093: "XPAuthor", 40094: "XPKeywords", 40095: "XPSubject", 41483: "FlashEnergy",
    41486: "FocalPlaneXResolution", 41487: "FocalPlaneYResolution", 41488: "FocalPlaneResolutionUnit",
    41492: "SubjectLocation", 41493: "ExposureIndex", 41495: "SensingMethod", 41728: "FileSource", 41729: "SceneType",
    41730: "CFAPatternExif", 41985: "CustomRendered", 41988: "DigitalZoomRatio", 41991: "GainControl",
    41992: "Contrast", 41993: "Saturation", 41994: "Sharpness", 41995: "DeviceSettingDescription",
    41996: "SubjectDistanceRange", 42037: "LensSerialNumber", 42080: "CompositeImage", 50341: "PrintImageMatching",
    59932: "Padding", 59933: "OffsetSchema",
}
GPS_TAGS = {0: "GPSVersionID", 1: "GPSLatitudeRef", 2: "GPSLatitude", 3: "GPSLongitudeRef", 4: "GPSLongitude",
            5: "GPSAltitudeRef", 6: "GPSAltitude", 7: "GPSTimeStamp", 8: "GPSSatellites", 9: "GPSStatus",
            10: "GPSMeasureMode", 11: "GPSDOP", 12: "GPSSpeedRef", 13: "GPSSpeed", 14: "GPSTrackRef", 15: "GPSTrack",
            16: "GPSImgDirectionRef", 17: "GPSImgDirection", 18: "GPSMapDatum", 19: "GPSDestLatitudeRef",
            20: "GPSDestLatitude", 21: "GPSDestLongitudeRef", 22: "GPSDestLongitude", 23: "GPSDestBearingRef",
            24: "GPSDestBearing", 25: "GPSDestDistanceRef", 26: "GPSDestDistance", 27: "GPSProcessingMethod",
            28: "GPSAreaInformation", 29: "GPSDateStamp", 30: "GPSDifferential", 31: "GPSHPositioningError"}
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
            raw[tag] = (typ, cnt, full, vb)  # vb: the value's bytes (UNDEFINED values are shown as capped hex)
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


def _unpack(buf: bytes, n: int, bits: int, fmt: int, bo: str) -> list:
    """n samples from a row buffer: MSB-first packing below 8 bits, file byte order for 16 / 32 / 64 bits."""
    if bits == 8:
        v = list(buf[:n])
        return [x - 256 if x > 127 else x for x in v] if fmt == 2 else v
    if bits < 8:
        per, mask = 8 // bits, (1 << bits) - 1
        return [(buf[i // per] >> (8 - bits * (i % per + 1))) & mask for i in range(n)]
    if fmt == 1 and 8 < bits < 16:  # DNG / camera raws: 10 / 12 / 14-bit samples packed MSB first
        mask, out, step = (1 << bits) - 1, [], bits  # `bits` bytes hold exactly 8 samples
        shifts = [bits * (7 - j) for j in range(8)]
        for p in range(0, (n * bits + 7) // 8, step):
            chunk = buf[p:p + step]
            v = int.from_bytes(chunk.ljust(step, b"\0"), "big")
            out.extend([(v >> s) & mask for s in shifts])
        return out[:n]
    code = {(16, 1): "H", (16, 2): "h", (32, 1): "I", (32, 2): "i", (32, 3): "f", (64, 3): "d"}[(bits, fmt)]
    return list(struct.unpack(f"{bo}{n}{code}", buf[:n * bits // 8]))


def _fp_unshuffle(row: bytearray, wc: int, bps: int, stride: int) -> bytes:
    """Predictor 3 (floating point, libtiff fpAcc): byte-wise horizontal sums, then the byte planes (most significant
    first) are interleaved back into big-endian samples."""
    for i in range(stride, wc * bps):
        row[i] = (row[i] + row[i - stride]) & 255
    return bytes(row[k * wc + c] for c in range(wc) for k in range(bps))


def decode_samples(t: Tiff, raw: dict, notes: dict | None = None):
    """The image's samples at full precision -> (w, h, spp, bits, sample format, photometric, flat chunky array);
    raises ValueError with the reason when the layout is not decoded. Damaged CCITT strips / tiles are decoded as far
    as they go; the reasons land in notes["problems"] when a notes dict is passed."""
    g = lambda tag, dflt=None: raw[tag][2] if tag in raw else dflt
    w, h = g(256), g(257)
    if not isinstance(w, int) or not isinstance(h, int) or w <= 0 or h <= 0:
        raise ValueError("no image size")
    if w * h > MAX_PIXELS:
        raise ValueError(f"{w}x{h} exceeds the pixel budget")
    comp, phot = g(259, 1), g(262)
    spp, bps = g(277, 1), _ints(g(258, 1))
    pred, planar = g(317, 1), g(284, 1)
    fmt = _ints(g(339, 1))[0]
    if comp not in (1, 2, 3, 4, 5, 7, 8, 32946, 32773, 50000):
        raise ValueError(f"compression {COMPRESSION.get(comp, comp)} not decoded")
    if comp in (2, 3, 4) and (spp != 1 or _ints(g(258, 1)) != [1]):
        raise ValueError(f"{COMPRESSION[comp]} with {spp} samples of {g(258, 1)} bits (bilevel only)")
    if planar not in (1, 2):
        raise ValueError(f"planar configuration {planar} not decoded")
    bits = bps[0]
    lossless = comp == 7 and _lossless_jpeg_pieces(t, raw)
    if lossless:  # DNG / lossless-JPEG TIFF: 2 – 16-bit samples straight from the JPEG decoder
        if any(b != bits for b in bps) or not 2 <= bits <= 16 or fmt != 1 or planar != 1 or \
                phot not in (0, 1, 2, 32803, 34892) or (phot == 2 and spp < 3):
            raise ValueError(f"lossless JPEG with photometric {PHOTOMETRIC.get(phot, phot)} / {spp} x {bps}-bit "
                             "samples not decoded")
    elif any(b != bits for b in bps) or (bits, fmt) not in ((1, 1), (2, 1), (4, 1), (8, 1), (8, 2), (16, 1), (16, 2),
                                                            (32, 1), (32, 2), (32, 3), (64, 3)) and \
            not (comp == 7 and (bits, fmt) == (12, 1)) and not (fmt == 1 and 8 < bits < 16 and comp != 7):
        raise ValueError(f"bits per sample {bps} (sample format {fmt}) not decoded")
    if comp == 7 and not lossless:
        if bits not in (8, 12) or fmt != 1 or planar != 1 or (phot, spp) not in ((0, 1), (1, 1), (2, 3), (6, 3), (5, 4)):
            raise ValueError(f"JPEG with photometric {PHOTOMETRIC.get(phot, phot)} / {spp} x {bits}-bit samples not decoded")
    elif phot == 6 and comp != 7:  # uncompressed / LZW / Deflate ... YCbCr: libtiff's packed data units
        if bits != 8 or fmt != 1 or spp != 3 or planar != 1 or pred != 1:
            raise ValueError(f"YCbCr with {spp} x {bps}-bit samples (planar {planar}, predictor {pred}) not decoded")
        sub = _ints(g(530, [2, 2]))
        if len(sub) < 2 or sub[0] not in (1, 2, 4) or sub[1] not in (1, 2, 4) or sub[1] > sub[0]:
            raise ValueError(f"YCbCrSubSampling {sub} not decoded")
    elif not lossless and phot not in (0, 1, 2, 3, 5, 32803, 34892) or (phot == 32803 and spp != 1) or (phot == 2 and spp < 3) or (phot == 5 and (spp < 4 or g(332, 1) != 1)):
        raise ValueError(f"photometric {PHOTOMETRIC.get(phot, phot)} / {spp} samples not decoded")
    if phot == 3 and (spp != 1 or bits > 16 or fmt != 1):
        raise ValueError("palette image with more than one sample / over 16 bits")
    if fmt == 3 and pred not in (1, 3) or fmt != 3 and pred not in (1, 2):
        raise ValueError(f"predictor {pred} not decoded for sample format {fmt}")
    if 322 in raw:
        tw, th = g(322), g(323)
        if not isinstance(tw, int) or not isinstance(th, int) or tw <= 0 or th <= 0 or tw * th > MAX_PIXELS:
            raise ValueError(f"tile size {tw}x{th} is not usable (empty or over the pixel budget)")
        offs, cnts = _ints(g(324)), _ints(g(325))
        across, down = (w + tw - 1) // tw, (h + th - 1) // th
        per_plane = across * down
        geo = lambda i: ((i % across) * tw, (i // across) * th, tw, th)
    else:
        rps = min(g(278, h) or h, h)
        offs, cnts = _ints(g(273)), _ints(g(279))
        per_plane = (h + rps - 1) // rps
        geo = lambda i: (0, i * rps, w, min(rps, h - i * rps))
    nps = spp if planar == 1 else 1  # samples per pixel inside one piece
    # typed array instead of a list: 1 / 2 / 4 / 8 bytes per sample (a 4096x4096 RGBA image would be ~540 MB as a list)
    if lossless or comp == 7:
        tc = "B" if bits <= 8 else "H"
    else:
        tc = {1: "B", 2: "b"}[fmt] if bits <= 8 else "H" if bits < 16 else {(16, 1): "H", (16, 2): "h", (32, 1): "I", (32, 2): "i",
                                                       (32, 3): "f", (64, 3): "d"}[(bits, fmt)]
    if array(tc).itemsize * 8 < max(bits, 8):
        tc = {"I": "L", "i": "l"}[tc]
    vals = array(tc, bytes(array(tc).itemsize * w * h * spp))
    for i in range(min(len(offs), len(cnts), per_plane * (spp if planar == 2 else 1))):
        plane, k = divmod(i, per_plane) if planar == 2 else (0, i)
        x0, y0, pw, ph = geo(k)
        if y0 >= h or x0 >= w:
            continue
        src = t.d[t.base + offs[i]:t.base + offs[i] + cnts[i]]
        rb = (pw * nps * bits + 7) // 8
        need = rb * min(ph, h - y0)  # rows past the image are never read
        if phot == 6 and comp != 7:  # data units of sh x sv Y + Cb + Cr per block
            sh, sv = sub[0], sub[1]
            need = -(-pw // sh) * -(-min(ph, h - y0) // sv) * (sh * sv + 2)
        if comp == 1:
            buf = src
        elif comp == 5:
            buf = lzw_decode(src, need)
        elif comp == 32773:
            buf = packbits_decode(src, need)
        elif comp in (2, 3, 4):
            buf, problem = ccitt.decode(bytes(src), comp, pw, ph, _ints(g(292, 0))[0], _ints(g(293, 0))[0],
                                        g(266, 1) == 2)
            if problem and notes is not None:
                notes.setdefault("problems", []).append(f"{'tile' if 322 in raw else 'strip'} {i}: {problem}")
        elif comp == 50000:
            buf = zstd.decompress(bytes(src), max_output=need)
        elif lossless:
            _lossless_piece(bytes(src), raw[347][3] if 347 in raw else None, vals, w, h, x0, y0, pw, ph, spp,
                            (1 << bits) - 1, notes, i)
            continue
        elif comp == 7 and bits == 12:
            _jpeg12_piece(bytes(src), raw[347][3] if 347 in raw else None, phot, vals, w, h, x0, y0, pw, ph, spp,
                          notes, f"{'tile' if 322 in raw else 'strip'} {i}")
            continue
        elif comp == 7:
            buf = _jpeg_piece(bytes(src), raw[347][3] if 347 in raw else None, phot, pw, ph, nps, notes)
        else:
            buf = zlib.decompressobj().decompress(src, need)
        buf = bytearray(buf[:need].ljust(need, b"\0"))
        if phot == 6 and comp != 7:
            _ycbcr_units(buf, sub[0], sub[1], pw, ph, vals, w, h, x0, y0, _ycbcr_tables(raw))
            continue
        for y in range(min(ph, h - y0)):
            row = buf[y * rb:(y + 1) * rb]
            if pred == 3:
                v = list(struct.unpack(f">{pw * nps}{'f' if bits == 32 else 'd'}",
                                       _fp_unshuffle(bytearray(row), pw * nps, bits // 8, nps)))
            else:
                v = _unpack(bytes(row), pw * nps, bits, fmt, t.bo)
                if pred == 2:
                    m = (1 << bits) - 1
                    for j in range(nps, len(v)):
                        v[j] = (v[j] + v[j - nps]) & m
                    if fmt == 2:
                        v = [x - (1 << bits) if x >= 1 << (bits - 1) else x for x in v]
            n = min(pw, w - x0)
            base = ((y0 + y) * w + x0) * spp
            if planar == 1:
                vals[base:base + n * spp] = array(tc, v[:n * spp])
            else:
                vals[base + plane:base + n * spp:spp] = array(tc, v[:n])
    if phot in (32803, 34892) and 50712 in raw and fmt == 1:
        lut = _ints(g(50712))
        if lut and max(lut) < 65536:  # DNG LinearizationTable: stored codes -> linear values (beyond the end: last)
            last = len(lut) - 1
            vals = array("H", [lut[v] if v <= last else lut[last] for v in vals])
            nb = max(bits, max(lut).bit_length())
            if notes is not None:
                notes["linearization"] = (f"DNG LinearizationTable ({len(lut)} entries) applied: stored {bits}-bit codes "
                                          f"-> linear values 0..{max(lut)} (as dng_validate / LibRaw)")
            bits = nb
    return w, h, spp, bits, fmt, 2 if phot == 6 else phot, vals


def _f32(x):
    return struct.unpack("f", struct.pack("f", x))[0]


def _ycbcr_tables(raw):
    """libtiff's TIFFYCbCrToRGBInit (tif_color.c) in float32 arithmetic: YCbCrCoefficients (default 0.299 / 0.587 /
    0.114) and ReferenceBlackWhite (default 0 255 128 255 128 255) -> (Y, Cr->R, Cb->B, Cr->G, Cb->G) tables."""
    def flt(tag, dflt):
        v = raw[tag][2] if tag in raw else dflt
        v = v if isinstance(v, list) else [v]
        return [_f32(x if x is not None else 0.0) for x in v] if len(v) >= len(dflt) else [_f32(x) for x in dflt]
    lr, lg, lb = flt(529, [0.299, 0.587, 0.114])[:3]
    rbw = flt(532, [0.0, 255.0, 128.0, 255.0, 128.0, 255.0])[:6]
    clamp = lambda f, lo, hi: lo if f < lo else hi if f > hi else f
    fix = lambda f: int(f * 65536.0 + 0.5)  # (int32)((float * 65536) + 0.5 double)
    f1 = _f32(2 - _f32(2 * lr))
    f2 = _f32(_f32(lr * f1) / lg) if lg else 0.0
    f3 = _f32(2 - _f32(2 * lb))
    f4 = _f32(_f32(lb * f3) / lg) if lg else 0.0
    d1, d2, d3, d4 = fix(clamp(f1, 0.0, 2.0)), -fix(clamp(f2, 0.0, 2.0)), fix(clamp(f3, 0.0, 2.0)), -fix(clamp(f4, 0.0, 2.0))

    def code2v(c, rb, rw, cr):
        den = _f32(rw - rb)
        return _f32(_f32((c - int(rb)) * cr) / (den if den != 0 else 1.0))
    cb_lo, cb_hi = _f32(rbw[2] - 128.0), _f32(rbw[3] - 128.0)
    cr_lo, cr_hi = _f32(rbw[4] - 128.0), _f32(rbw[5] - 128.0)
    ytab, crr, cbb, crg, cbg = [], [], [], [], []
    for i in range(256):
        x = i - 128
        cr = int(clamp(code2v(x, cr_lo, cr_hi, 127.0), -4096.0, 4096.0))
        cb = int(clamp(code2v(x, cb_lo, cb_hi, 127.0), -4096.0, 4096.0))
        crr.append((d1 * cr + 32768) >> 16)
        cbb.append((d3 * cb + 32768) >> 16)
        crg.append(d2 * cr)
        cbg.append(d4 * cb + 32768)
        ytab.append(int(clamp(code2v(x + 128, rbw[0], rbw[1], 255.0), -4096.0, 4096.0)))
    return ytab, crr, cbb, crg, cbg


def _ycbcr_units(buf, sh, sv, pw, ph, vals, w, h, x0, y0, tabs):
    """One strip / tile of packed YCbCr data units (sh x sv luma samples, then Cb, Cr) -> RGB in vals, chroma
    replicated over its block and converted as libtiff's TIFFRGBAImage does (TIFFYCbCrtoRGB, no interpolation)."""
    ytab, crr, cbb, crg, cbg = tabs
    lim = lambda v: 0 if v < 0 else 255 if v > 255 else v
    across, n = -(-pw // sh), sh * sv + 2
    for by in range(-(-min(ph, h - y0) // sv)):
        for bx in range(across):
            u = (by * across + bx) * n
            cb, cr = buf[u + n - 2], buf[u + n - 1]
            rr, bb, gg = crr[cr], cbb[cb], cbg[cb] + crg[cr]
            for j in range(sv):
                y = by * sv + j
                if y >= ph or y0 + y >= h:
                    break
                for i in range(sh):
                    x = bx * sh + i
                    if x >= pw or x0 + x >= w:
                        break
                    yy = ytab[buf[u + j * sh + i]]
                    o = ((y0 + y) * w + x0 + x) * 3
                    vals[o] = lim(yy + rr)
                    vals[o + 1] = lim(yy + (gg >> 16))
                    vals[o + 2] = lim(yy + bb)


def _lossless_jpeg_pieces(t: Tiff, raw: dict) -> bool:
    """True when the first strip / tile of a compression-7 image is a lossless (SOF3) JPEG, as in DNG raws."""
    offs = _ints(raw[324][2] if 324 in raw else raw[273][2] if 273 in raw else [])
    cnts = _ints(raw[325][2] if 325 in raw else raw[279][2] if 279 in raw else [])
    if not offs or not cnts:
        return False
    head = bytes(t.d[t.base + offs[0]:t.base + offs[0] + min(cnts[0], 4096)])
    sos = head.find(b"\xff\xda")
    return head[:2] == b"\xff\xd8" and b"\xff\xc3" in head[:sos if sos > 0 else len(head)]


def _lossless_piece(src, tables, vals, w, h, x0, y0, pw, ph, spp, maxv, notes, idx):
    """One lossless-JPEG strip / tile -> its samples written into vals (chunky, full precision). The JPEG raster
    (width x components samples per row, e.g. DNG's two-component LJ92 tiles) is the piece's row-major sample order."""
    dec = jpegdec.Decoder(src, tables=bytes(tables) if tables else None, max_pixels=MAX_PIXELS)
    try:
        dec.decode("RGB")  # no colour conversion: the samples as stored
    except jpegdec.JpegError as ex:
        if notes is not None:
            notes.setdefault("problems", []).append(f"piece {idx}: lossless JPEG: {ex}")
        return
    if notes is not None:
        for n in dict.fromkeys(dec.notes):
            if "interleaved" not in n:
                notes.setdefault("problems", []).append(f"piece {idx}: JPEG: {n}")
    full = dec.full[2]
    rowlen = pw * spp
    for y in range(min(ph, h - y0)):
        row = full[y * rowlen:(y + 1) * rowlen]
        n = min(pw, w - x0) * spp
        if len(row) < n:
            row = row + [0] * (n - len(row))
        base = ((y0 + y) * w + x0) * spp
        vals[base:base + n] = array(vals.typecode, [min(v, maxv) for v in row[:n]])


def _jpeg_piece(src: bytes, tables, phot: int, pw: int, ph: int, nps: int, notes) -> bytes:
    """One JPEG-compressed strip / tile (+ the JPEGTables stream) -> chunky 8-bit samples, YCbCr converted to RGB the
    way libtiff's JPEGCOLORMODE_RGB does."""
    dec = jpegdec.Decoder(src, tables=bytes(tables) if tables else None, max_pixels=MAX_PIXELS)
    w, h, mode, px = dec.decode({6: "YCbCr", 2: "RGB", 5: "CMYK"}.get(phot))
    if notes is not None:
        for n in dict.fromkeys(dec.notes):
            notes.setdefault("problems", []).append(f"JPEG: {n}")
    if (w, h) == (pw, ph):
        return px
    rb, n = pw * nps, min(w, pw) * nps
    rows = [px[y * w * nps:y * w * nps + n].ljust(rb, b"\0") for y in range(min(h, ph))]
    return b"".join(rows)


def _jpeg12_piece(src, tables, phot, vals, w, h, x0, y0, pw, ph, spp, notes, where):
    """One 12-bit DCT JPEG strip / tile (BitsPerSample 12, compression 7) -> its 12-bit samples written into vals,
    YCbCr converted to RGB with libjpeg's 12-bit tables (as libtiff's JPEGCOLORMODE_RGB). A damaged piece decodes as
    far as the data goes (libjpeg pads the rest); a piece that does not decode at all stays zero, with the reason."""
    dec = jpegdec.Decoder(src, tables=bytes(tables) if tables else None, max_pixels=MAX_PIXELS)
    try:
        dw, dh, _mode, _px = dec.decode({6: "YCbCr", 2: "RGB", 5: "CMYK"}.get(phot))
    except jpegdec.JpegError as ex:
        if notes is not None:
            notes.setdefault("problems", []).append(f"{where}: JPEG: {ex}")
        return
    if notes is not None:
        for n in dict.fromkeys(dec.notes):
            notes.setdefault("problems", []).append(f"{where}: JPEG: {n}")
    if dec.full is None or dec.full[1] != 12:
        if notes is not None:
            notes.setdefault("problems", []).append(
                f"{where}: BitsPerSample 12 but the JPEG stream has {dec.precision}-bit precision (left blank)")
        return
    full, nc = dec.full[2], {"L": 1, "RGB": 3, "CMYK": 4}[dec.full[0]]
    if nc != spp:
        if notes is not None:
            notes.setdefault("problems", []).append(
                f"{where}: JPEG has {nc} components, the IFD {spp} samples per pixel (left blank)")
        return
    n = min(pw, w - x0, dw)
    for y in range(min(ph, h - y0, dh)):
        base = ((y0 + y) * w + x0) * spp
        vals[base:base + n * spp] = array(vals.typecode, full[y * dw * spp:(y * dw + n) * spp])


def _interchange_jpeg(t: Tiff, raw: dict):
    """Old-style JPEG (compression 6) / thumbnail IFDs whose JPEGInterchangeFormat (513) points at a complete JPEG
    stream (Exif IFD1 thumbnails, DNG / NEF / CR2 previews): decoded through a2t.jpegdec, 1/8 DC scale when the full
    decode is over its budget."""
    off, ln = raw[513][2], raw[514][2] if 514 in raw else None
    if not isinstance(off, int) or off <= 0:
        raise ValueError("JPEGInterchangeFormat without a usable offset")
    start = t.base + off
    src = bytes(t.d[start:start + ln] if isinstance(ln, int) and ln > 0 else t.d[start:])
    if src[:2] != b"\xff\xd8":
        raise ValueError("old-style JPEG: JPEGInterchangeFormat does not point at a JPEG stream (SOI)")
    dec = jpegdec.Decoder(src, max_pixels=jpegdec.MAX_PIXELS)
    notes = {"source": f"JPEGInterchangeFormat stream at offset {off}, {len(src)} bytes, decoded as a whole JPEG"}
    try:
        w, h, mode, px = dec.decode()
    except jpegdec.JpegError as ex:
        if "exceeds" not in str(ex):
            raise ValueError(f"old-style JPEG: {ex}")
        dec = jpegdec.Decoder(src, max_pixels=jpegdec.MAX_DC_PIXELS // 64, dc_only=True)
        try:
            w, h, mode, px = dec.decode()
        except jpegdec.JpegError as ex2:
            raise ValueError(f"old-style JPEG: {ex2}")
        notes["scale"] = f"1/8 ({w}x{h}): DC coefficients only (the full-size decode is over the pure-Python budget)"
    for n in dict.fromkeys(dec.notes):
        notes.setdefault("problems", []).append(f"JPEG: {n}")
    return w, h, jpegdec.to_rgba(w, h, mode, px), notes


def decode_image(t: Tiff, raw: dict):
    """Return (width, height, rgba, notes) or raise ValueError with the reason it is not decoded."""
    g = lambda tag, dflt=None: raw[tag][2] if tag in raw else dflt
    if 513 in raw and (g(259, 6) == 6 or 273 not in raw and 324 not in raw):
        return _interchange_jpeg(t, raw)
    notes = {}
    w, h, spp, bits, fmt, phot, vals = decode_samples(t, raw, notes)
    if phot == 32803:
        notes["cfa"] = ("colour filter array mosaic shown as grey, not demosaiced (the statistics are of the raw "
                        "sensor samples)")
        phot = 1
    elif phot == 34892:
        phot = 1 if spp < 3 else 2
    # display mapping to 8 bits
    if bits == 8 and fmt == 1:
        disp = vals
    elif fmt == 1 and bits < 8:
        disp = vals if phot == 3 else [x * 255 // ((1 << bits) - 1) for x in vals]
    elif phot == 3:
        disp = vals
    else:
        lo, hi = min(vals), max(vals)
        notes["sample_range"] = [lo, hi]
        if fmt == 3:
            if not all(x == x and abs(x) != float("inf") for x in (lo, hi)):
                fin = [x for x in vals if x == x and abs(x) != float("inf")]
                lo, hi = (min(fin), max(fin)) if fin else (0.0, 1.0)
            span = (hi - lo) or 1.0
            disp = [0 if x != x else max(0, min(255, int((x - lo) * 255 / span + 0.5))) for x in vals]
            notes["display_mapping"] = f"float samples scaled linearly from [{lo}, {hi}] to 0..255"
        else:
            off = (1 << (bits - 1)) if fmt == 2 else 0
            sh = bits - 8
            disp = [(x + off) >> sh for x in vals]
            notes["display_mapping"] = f"{bits}-bit {'signed' if fmt == 2 else 'unsigned'} samples >> {sh} for the 8-bit preview"
    rgba = bytearray(w * h * 4)
    if phot == 3:
        cmap = _ints(g(320, []))
        nc = 1 << bits
        if len(cmap) < 3 * nc:
            raise ValueError("palette image without a full ColorMap")
        lut = [bytes((cmap[i] >> 8, cmap[nc + i] >> 8, cmap[2 * nc + i] >> 8, 255)) for i in range(nc)]
        rgba = b"".join(lut[i] for i in disp)
        return w, h, bytes(rgba), notes
    if phot in (0, 1):
        gray = disp[0::spp] if spp > 1 else disp
        if phot == 0:
            gray = [255 - x for x in gray]
        rgba[0::4] = rgba[1::4] = rgba[2::4] = bytes(gray)
        rgba[3::4] = bytes(disp[1::spp]) if spp > 1 else b"\xff" * (w * h)
    elif phot == 2:
        for c in range(3):
            rgba[c::4] = bytes(disp[c::spp])
        rgba[3::4] = bytes(disp[3::spp]) if spp > 3 else b"\xff" * (w * h)
    else:  # CMYK -> RGB as Pillow does (nk - c * nk / 255, rounded)
        def mul(a, b):
            t_ = a * b + 128
            return ((t_ >> 8) + t_) >> 8
        for i in range(w * h):
            c, m, y_, k = disp[i * spp:i * spp + 4]
            nk = 255 - k
            rgba[4 * i:4 * i + 4] = bytes((nk - mul(c, nk), nk - mul(m, nk), nk - mul(y_, nk), 255))
        notes["display_mapping"] = "CMYK converted to RGB (Pillow's formula; no ICC profile applied)"
    if 338 in raw and _ints(g(338))[0] == 1:
        notes["alpha"] = "associated (premultiplied) alpha, kept as stored"
    return w, h, bytes(rgba), notes


@register
class TiffConverter:
    id = "tiff"
    name = "TIFF / BigTIFF / DNG image"
    extensions = (".tif", ".tiff", ".dng", ".btf", ".tf8", ".nef", ".cr2", ".arw", ".pef", ".orf", ".srw", ".3fr", ".erf")
    description = ("Every IFD (chain, SubIFDs, Exif / GPS / Interop) with all tags, typed values and names (baseline, "
                   "Exif, DNG); strips / tiles (chunky or planar) of 1/2/4/8/16/32-bit integer and 32/64-bit float gray, "
                   "RGB(A), YCbCr (JPEG or packed, subsampled), palette and CMYK images (none / LZW / Deflate / PackBits / zstd / 8- and 12-bit JPEG, lossless JPEG "
                   "(DNG raw tiles: CFA mosaics / LinearRaw, 2 – 16 bits), predictors 2 and 3; bilevel "
                   "CCITT RLE, T.4 / Group 3 1-D and 2-D, T.6 / Group 4 fax; old-style JPEG / thumbnail IFDs through "
                   "JPEGInterchangeFormat) decoded to pixel stats + 8-bit PNG children.")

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
            if kind in ("main", "subifd") and (256 in raw or 513 in raw):
                g = lambda k, dflt=None: raw[k][2] if k in raw else dflt
                info = {"width": g(256), "height": g(257), "bits_per_sample": g(258, 1), "samples_per_pixel": g(277, 1),
                        "compression": COMPRESSION.get(g(259, 1), g(259, 1)),
                        "photometric": PHOTOMETRIC.get(g(262), g(262)), "tiled": 322 in raw,
                        "new_subfile_type": g(254, 0)}
                ifd["image"] = info
                try:
                    w, h, rgba, notes = decode_image(t, raw)
                    if info["width"] is None or "source" in notes:
                        info["width"], info["height"] = (info["width"] or w), (info["height"] or h)
                    o = _ints(raw[274][2])[0] if 274 in raw and _ints(raw[274][2]) else 1
                    if o in (2, 3, 4, 5, 6, 7, 8):
                        pw, ph, prgba = apply_orientation(w, h, rgba, o)
                        info["pixels"] = stats_and_preview(pw, ph, prgba)
                        info["pixels"]["orientation"] = (f"Orientation {o} ({ORIENTATION[o]}) applied: the preview is "
                                                         f"upright as viewers show it ({pw}x{ph}); the PNG child keeps "
                                                         f"the stored pixel order")
                    else:
                        info["pixels"] = stats_and_preview(w, h, rgba)
                    if notes:
                        info["decode_notes"] = notes
                    for pr in notes.get("problems", []):
                        rep.warn(f"{label} pixels: {pr} (decoded as far as the data goes, the rest left blank)")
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
