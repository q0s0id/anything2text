"""Video containers: ISO BMFF / QuickTime (MP4, MOV, M4A, 3GP), FLV, AVI (RIFF) and Matroska/WebM (EBML).

MP4/MOV: full box tree with offsets/sizes (64-bit and size-0 boxes), key boxes decoded (ftyp, mvhd, tkhd,
mdhd, hdlr, elst, stsd sample entries with avcC/hvcC/esds/av1C/dOps summaries, stts/ctts/stss/stsc/stsz/stco/co64),
per-track sample table rebuilt (offset/size/dts/cts/keyframe per sample, so mdat can be cut back into samples),
iTunes ilst tags, fragmented MP4 (moof/traf/tfhd/tfdt/trun). mdat payloads are reported as offset+size, not dumped.
FLV: header, every tag (audio/video/script), AMF0 onMetaData, codec ids, keyframes, timestamps, PreviousTagSize check.
AVI: the generic RIFF walk plus full strh/strf (BITMAPINFOHEADER/WAVEFORMATEX), idx1 summary, odml/dmlh, indx.
Matroska/WebM: EBML element tree with known IDs, EBML header, Info, Tracks, Tags, Cues and per-track block stats.
"""
from __future__ import annotations

import struct
from collections import Counter

from ..core import Blob, Report
from ..markdown import esc, table
from ..registry import register

MAX_SAMPLES = 200000

# ------------------------------------------------------------------ ISO BMFF / QuickTime

CONTAINERS = {"moov", "trak", "mdia", "minf", "stbl", "dinf", "edts", "udta", "mvex", "moof", "traf", "mfra", "ilst", "tref",
              "sinf", "schi", "gmhd", "clip", "matt", "imap", "wave", "tapt", "meco", "strk", "strd", "iprp", "ipco", "trgr", "rinf"}
VISUAL = {"avc1", "avc2", "avc3", "avc4", "hvc1", "hev1", "mp4v", "av01", "vp08", "vp09", "jpeg", "mjpa", "mjpb", "s263", "h263",
          "apcn", "apch", "apcs", "apco", "ap4h", "ap4x", "rle ", "png ", "raw ", "cvid", "SVQ1", "SVQ3", "dvc ", "dvcp", "encv",
          "dvh1", "dvhe", "mp2v", "avdn", "AVdn", "icod", "smc ", "8BPS", "tiff", "gif ", "dav1", "vvc1", "vvi1"}
AUDIO = {"mp4a", "ac-3", "ec-3", "Opus", "alac", "fLaC", "sowt", "twos", "lpcm", "in24", "in32", "fl32", "fl64", "ulaw", "alaw",
         "ima4", "samr", "sawb", ".mp3", "mp3 ", "raw ", "NONE", "enca", "dtsc", "dtsh", "dtsl", "mha1", "QDM2", "Qclp", "agsm"}
HANDLERS = {"vide": "video", "soun": "audio", "hint": "hint", "meta": "metadata", "text": "text", "sbtl": "subtitle",
            "subt": "subtitle", "tmcd": "timecode", "clcp": "closed captions", "mdir": "iTunes metadata", "alis": "alias", "url ": "url"}
ILST_NAMES = {"\xa9nam": "title", "\xa9ART": "artist", "aART": "album_artist", "\xa9alb": "album", "\xa9day": "date", "\xa9gen": "genre",
              "gnre": "genre_id3", "\xa9too": "encoder", "\xa9cmt": "comment", "\xa9wrt": "composer", "\xa9lyr": "lyrics", "trkn": "track",
              "disk": "disc", "covr": "cover", "cprt": "copyright", "desc": "description", "ldes": "long_description", "tmpo": "bpm",
              "cpil": "compilation", "\xa9grp": "grouping", "sonm": "sort_title", "soar": "sort_artist", "tvsh": "tv_show", "stik": "media_kind"}
AAC_OBJ = {1: "AAC Main", 2: "AAC LC", 3: "AAC SSR", 4: "AAC LTP", 5: "SBR (HE-AAC)", 29: "PS (HE-AACv2)", 23: "ER AAC LD", 39: "ER AAC ELD", 42: "USAC"}
AAC_RATES = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350]
OTI = {0x20: "MPEG-4 Visual", 0x21: "H.264", 0x23: "HEVC", 0x40: "MPEG-4 Audio (AAC)", 0x66: "MPEG-2 AAC Main", 0x67: "MPEG-2 AAC LC",
       0x69: "MPEG-2 Audio (MP3)", 0x6B: "MPEG-1 Audio (MP3)", 0x6C: "JPEG", 0x60: "MPEG-2 Visual", 0x61: "MPEG-2 Visual Main", 0x6A: "MPEG-1 Visual",
       0xA5: "AC-3", 0xA6: "E-AC-3", 0xAD: "Opus", 0xDD: "Vorbis"}
AVC_PROFILES = {66: "Baseline", 77: "Main", 88: "Extended", 100: "High", 110: "High 10", 122: "High 4:2:2", 244: "High 4:4:4"}


def fourcc(b: bytes) -> str:
    return b.decode("latin-1")


def mac_time(t: int):
    import datetime
    if not t:
        return None
    try:
        return (datetime.datetime(1904, 1, 1) + datetime.timedelta(seconds=t)).isoformat() + "Z"
    except OverflowError:
        return None


def fixed16(v: int) -> float:
    return round(v / 65536, 4)


def lang(v: int) -> str:
    if v < 0x400:
        return f"mac:{v}"
    return "".join(chr(((v >> s) & 31) + 0x60) for s in (10, 5, 0))


def _desc_len(b, p):
    n = 0
    for _ in range(4):
        x = b[p]; p += 1
        n = n << 7 | (x & 0x7F)
        if not x & 0x80:
            break
    return n, p


def decode_esds(b: bytes) -> dict:
    out: dict = {}
    p = 4

    def walk(p, end):
        while p + 2 <= end:
            tag = b[p]
            ln, q = _desc_len(b, p + 1)
            body_end = min(end, q + ln)
            if tag == 3:
                out["es_id"] = struct.unpack_from(">H", b, q)[0]
                fl = b[q + 2]; r = q + 3
                if fl & 0x80: r += 2
                if fl & 0x40: r += 1 + b[r]
                if fl & 0x20: r += 2
                walk(r, body_end)
            elif tag == 4 and q + 13 <= len(b):
                oti = b[q]
                out.update(object_type_indication=oti, object_type=OTI.get(oti, f"0x{oti:02x}"), stream_type=b[q + 1] >> 2,
                           buffer_size=int.from_bytes(b[q + 2:q + 5], "big"), max_bitrate=struct.unpack_from(">I", b, q + 5)[0],
                           avg_bitrate=struct.unpack_from(">I", b, q + 9)[0])
                walk(q + 13, body_end)
            elif tag == 5:
                dsi = b[q:body_end]
                out["decoder_specific_info"] = dsi.hex()
                if out.get("object_type_indication") == 0x40 and len(dsi) >= 2:
                    v = int.from_bytes(dsi[:2], "big")
                    ot, fi, cc = v >> 11, (v >> 7) & 15, (v >> 3) & 15
                    out["audio_specific_config"] = {"object_type": ot, "profile": AAC_OBJ.get(ot, str(ot)),
                                                    "sample_rate": AAC_RATES[fi] if fi < len(AAC_RATES) else None, "channel_config": cc}
            elif tag == 6:
                out["sl_config_predefined"] = b[q] if q < len(b) else None
            p = q + ln
    try:
        walk(p, len(b))
    except IndexError:
        out["truncated"] = True
    return out


def decode_avcc(b: bytes) -> dict:
    d = {"version": b[0], "profile_idc": b[1], "profile": AVC_PROFILES.get(b[1], str(b[1])), "compatibility": b[2], "level": b[3] / 10,
         "nal_length_size": (b[4] & 3) + 1}
    p = 6
    sps = []
    for _ in range(b[5] & 31):
        n = struct.unpack_from(">H", b, p)[0]; sps.append(b[p + 2:p + 2 + n].hex()); p += 2 + n
    pps = []
    for _ in range(b[p]):
        n = struct.unpack_from(">H", b, p + 1)[0]; pps.append(b[p + 3:p + 3 + n].hex()); p += 2 + n
    d.update(sps=sps, pps=pps, codec_string=f"avc1.{b[1]:02x}{b[2]:02x}{b[3]:02x}")
    return d


def decode_hvcc(b: bytes) -> dict:
    d = {"version": b[0], "profile_space": b[1] >> 6, "tier": "high" if b[1] & 0x20 else "main", "profile_idc": b[1] & 31,
         "level": b[12] / 30, "chroma_format": b[16] & 3, "bit_depth_luma": (b[17] & 7) + 8, "bit_depth_chroma": (b[18] & 7) + 8,
         "nal_length_size": (b[21] & 3) + 1}
    arrays, p = [], 23
    for _ in range(b[22]):
        t = b[p] & 63; n = struct.unpack_from(">H", b, p + 1)[0]; p += 3
        nals = []
        for _ in range(n):
            ln = struct.unpack_from(">H", b, p)[0]; nals.append(b[p + 2:p + 2 + ln].hex()); p += 2 + ln
        arrays.append({"nal_type": t, "nalus": nals})
    d["arrays"] = arrays
    return d


def decode_av1c(b: bytes) -> dict:
    return {"marker": b[0] >> 7, "version": b[0] & 127, "seq_profile": b[1] >> 5, "seq_level_idx": b[1] & 31, "tier": b[2] >> 7,
            "high_bitdepth": b[2] >> 6 & 1, "twelve_bit": b[2] >> 5 & 1, "monochrome": b[2] >> 4 & 1,
            "chroma_subsampling_x": b[2] >> 3 & 1, "chroma_subsampling_y": b[2] >> 2 & 1, "config_obus": b[4:].hex()}


class Mp4Parser:
    def __init__(self, data: bytes, rep: Report):
        self.d = data
        self.rep = rep
        self.mdat = []
        self.ftyp = None
        self.mvhd = None
        self.tags = {}
        self.fragments = []

    def boxes(self, start: int, end: int, path: str = "") -> list:
        d, out, p = self.d, [], start
        while p < end:
            if end - p < 8:
                if any(d[p:end]):
                    self.rep.warn(f"{end - p} stray bytes at offset {p} inside {path or 'file'} (too short for a box header)")
                    self.rep.unparsed.append(Blob(d[p:end], p, f"stray bytes in {path or 'file'}"))
                break
            size, typ = struct.unpack_from(">I4s", d, p)
            t = fourcc(typ)
            hdr = 8
            box = {"offset": p, "type": t}
            if size == 1:
                if end - p < 16:
                    self.rep.warn(f"box {t!r} at offset {p}: truncated 64-bit size")
                    self.rep.unparsed.append(Blob(d[p:end], p, "truncated box header"))
                    break
                size = struct.unpack_from(">Q", d, p + 8)[0]; hdr = 16; box["large_size"] = True
            elif size == 0:
                size = end - p; box["size_to_end"] = True
            if t == "uuid" and p + hdr + 16 <= end:
                box["uuid"] = d[p + hdr:p + hdr + 16].hex(); hdr += 16
            box["size"] = size
            box["header_size"] = hdr
            if size < hdr:
                self.rep.warn(f"box {t!r} at offset {p} has invalid size {size}; rest of {path or 'file'} kept raw")
                self.rep.unparsed.append(Blob(d[p:end], p, f"undecodable bytes in {path or 'file'}"))
                box["error"] = f"invalid size {size}"
                out.append(box)
                break
            bend = p + size
            if bend > end:
                self.rep.warn(f"box {t!r} at offset {p} declares {size} bytes but only {end - p} remain in {path or 'file'} (truncated)")
                box["truncated"] = True
                box["available"] = end - p
                bend = end
            self.decode(box, p + hdr, bend, f"{path}/{t}")
            out.append(box)
            p = bend
        return out

    def decode(self, box, s, e, path):
        d, t = self.d, box["type"]
        body = d[s:e]
        try:
            if t in CONTAINERS or (t == "meta" and path.endswith("ilst/meta")):
                box["children"] = self.boxes(s, e, path)
                if t == "ilst":
                    self.ilst(box)
            elif t == "meta":
                # ISO meta is a FullBox; QuickTime meta is not
                if e - s >= 8 and d[s + 4:s + 8] in (b"hdlr", b"keys", b"ilst"):
                    box["children"] = self.boxes(s, e, path)
                else:
                    box["version"], box["flags"] = body[0], int.from_bytes(body[1:4], "big")
                    box["children"] = self.boxes(s + 4, e, path)
            elif t == "mdat":
                box["payload"] = {"offset": s, "size": e - s}
                self.mdat.append((s, e - s))
            elif t in ("free", "skip", "wide"):
                if any(body):
                    box["data"] = Blob(body, s)
                else:
                    box["zero_bytes"] = len(body)
            else:
                dec = getattr(self, "box_" + t.replace(" ", "_").replace("-", "_").replace("\xa9", "c_"), None)
                if dec:
                    r = dec(body, s, e, path, box)
                    if r is not None:
                        box["decoded"] = r
                elif path.split("/")[-2:-1] == ["ilst"] or "ilst/" in path:
                    box["children"] = self.boxes(s, e, path)
                else:
                    box["data"] = Blob(body, s)
        except (struct.error, IndexError) as ex:
            self.rep.warn(f"box {t!r} at offset {box['offset']}: could not decode ({ex}); kept raw")
            box["data"] = Blob(body, s)
            box["decode_error"] = str(ex)

    # ---- individual boxes
    def box_ftyp(self, b, s, e, path, box):
        r = {"major_brand": fourcc(b[:4]), "minor_version": struct.unpack_from(">I", b, 4)[0],
             "compatible_brands": [fourcc(b[i:i + 4]) for i in range(8, len(b) - 3, 4)]}
        self.ftyp = self.ftyp or r
        return r
    box_styp = box_ftyp

    def _full(self, b):
        return b[0], int.from_bytes(b[1:4], "big")

    def box_mvhd(self, b, s, e, path, box):
        v, fl = self._full(b)
        if v == 1:
            c, m, ts, dur = struct.unpack_from(">QQIQ", b, 4); p = 32
        else:
            c, m, ts, dur = struct.unpack_from(">IIII", b, 4); p = 20
        rate, vol = struct.unpack_from(">iH", b, p)
        matrix = list(struct.unpack_from(">9i", b, p + 16))
        nxt = struct.unpack_from(">I", b, p + 76)[0]
        r = {"version": v, "flags": fl, "creation_time": mac_time(c), "modification_time": mac_time(m), "timescale": ts, "duration": dur,
             "duration_s": round(dur / ts, 6) if ts else None, "rate": fixed16(rate), "volume": vol / 256, "matrix": matrix, "next_track_id": nxt}
        self.mvhd = self.mvhd or r
        return r

    def box_tkhd(self, b, s, e, path, box):
        v, fl = self._full(b)
        if v == 1:
            c, m, tid, _, dur = struct.unpack_from(">QQIIQ", b, 4); p = 36
        else:
            c, m, tid, _, dur = struct.unpack_from(">IIIII", b, 4); p = 24
        layer, alt, vol = struct.unpack_from(">hhH", b, p + 8)
        matrix = list(struct.unpack_from(">9i", b, p + 16))
        w, h = struct.unpack_from(">II", b, p + 52)
        return {"version": v, "flags": fl, "enabled": bool(fl & 1), "in_movie": bool(fl & 2), "in_preview": bool(fl & 4),
                "creation_time": mac_time(c), "modification_time": mac_time(m), "track_id": tid, "duration": dur, "layer": layer,
                "alternate_group": alt, "volume": vol / 256, "matrix": matrix, "width": fixed16(w), "height": fixed16(h)}

    def box_mdhd(self, b, s, e, path, box):
        v, fl = self._full(b)
        if v == 1:
            c, m, ts, dur = struct.unpack_from(">QQIQ", b, 4); p = 32
        else:
            c, m, ts, dur = struct.unpack_from(">IIII", b, 4); p = 20
        lg = struct.unpack_from(">H", b, p)[0]
        return {"version": v, "creation_time": mac_time(c), "modification_time": mac_time(m), "timescale": ts, "duration": dur,
                "duration_s": round(dur / ts, 6) if ts else None, "language": lang(lg)}

    def box_hdlr(self, b, s, e, path, box):
        name = b[24:]
        if name and name[0] == len(name) - 1 and name[0] > 0:  # QuickTime pascal string
            name = name[1:]
        ht = fourcc(b[8:12])
        return {"component_type": fourcc(b[4:8]), "handler_type": ht, "handler": HANDLERS.get(ht, ht),
                "name": name.split(b"\0")[0].decode("utf-8", "replace")}

    def box_elst(self, b, s, e, path, box):
        v, fl = self._full(b)
        n = struct.unpack_from(">I", b, 4)[0]
        out, p = [], 8
        for _ in range(n):
            if v == 1:
                dur, mt = struct.unpack_from(">Qq", b, p); p += 16
            else:
                dur, mt = struct.unpack_from(">Ii", b, p); p += 8
            rate = struct.unpack_from(">i", b, p)[0]; p += 4
            out.append({"segment_duration": dur, "media_time": mt, "rate": fixed16(rate), **({"empty": True} if mt == -1 else {})})
        return {"version": v, "entries": out}

    def _table(self, b, fmt, names):
        n = struct.unpack_from(">I", b, 4)[0]
        sz = struct.calcsize(">" + fmt)
        n2 = min(n, (len(b) - 8) // sz)
        if n2 < n:
            self.rep.warn(f"sample table declares {n} entries but only {n2} fit")
        rows = [struct.unpack_from(">" + fmt, b, 8 + i * sz) for i in range(n2)]
        return n, rows

    def box_stts(self, b, s, e, path, box):
        n, rows = self._table(b, "II", ())
        box["_rows"] = rows
        return {"entry_count": n, "entries": [{"count": c, "delta": dl} for c, dl in rows[:1000]], "samples": sum(r[0] for r in rows),
                "total_duration": sum(r[0] * r[1] for r in rows)}

    def box_ctts(self, b, s, e, path, box):
        v = b[0]
        n, rows = self._table(b, "Ii" if v else "II", ())
        box["_rows"] = rows
        return {"version": v, "entry_count": n, "entries": [{"count": c, "offset": o} for c, o in rows[:1000]]}

    def box_stss(self, b, s, e, path, box):
        n, rows = self._table(b, "I", ())
        box["_rows"] = [r[0] for r in rows]
        return {"entry_count": n, "sync_samples": box["_rows"][:10000]}
    box_stps = box_stss

    def box_stsc(self, b, s, e, path, box):
        n, rows = self._table(b, "III", ())
        box["_rows"] = rows
        return {"entry_count": n, "entries": [{"first_chunk": a, "samples_per_chunk": c, "sample_description_index": i} for a, c, i in rows[:1000]]}

    def box_stsz(self, b, s, e, path, box):
        v, fl = self._full(b)
        ss, n = struct.unpack_from(">II", b, 4)
        if ss:
            sizes = [ss] * n
        else:
            n2 = min(n, (len(b) - 12) // 4)
            if n2 < n:
                self.rep.warn(f"stsz declares {n} sizes but only {n2} fit")
            sizes = list(struct.unpack_from(f">{n2}I", b, 12))
        box["_rows"] = sizes
        return {"sample_size": ss, "sample_count": n, "total_bytes": sum(sizes), "min": min(sizes, default=0), "max": max(sizes, default=0)}

    def box_stz2(self, b, s, e, path, box):
        fs, n = b[7], struct.unpack_from(">I", b, 8)[0]
        if fs == 16:
            sizes = list(struct.unpack_from(f">{n}H", b, 12))
        elif fs == 8:
            sizes = list(b[12:12 + n])
        else:
            sizes = [x for i in range((n + 1) // 2) for x in (b[12 + i] >> 4, b[12 + i] & 15)][:n]
        box["_rows"] = sizes
        return {"field_size": fs, "sample_count": n, "total_bytes": sum(sizes)}

    def box_stco(self, b, s, e, path, box):
        n, rows = self._table(b, "I", ())
        box["_rows"] = [r[0] for r in rows]
        return {"entry_count": n, "first": box["_rows"][:1], "last": box["_rows"][-1:]}

    def box_co64(self, b, s, e, path, box):
        n, rows = self._table(b, "Q", ())
        box["_rows"] = [r[0] for r in rows]
        return {"entry_count": n, "first": box["_rows"][:1], "last": box["_rows"][-1:]}

    def box_stsd(self, b, s, e, path, box):
        n = struct.unpack_from(">I", b, 4)[0]
        entries = []
        p, end = s + 8, e
        hdlr = getattr(self, "_cur_handler", None)
        for _ in range(n):
            if p + 8 > end:
                self.rep.warn(f"stsd at {box['offset']}: entry list truncated")
                break
            size, typ = struct.unpack_from(">I4s", self.d, p)
            t = fourcc(typ)
            ent = {"offset": p, "type": t, "size": size}
            q = p + 8
            eb = self.d[q:p + size]
            ent["data_reference_index"] = struct.unpack_from(">H", eb, 6)[0]
            child_start = None
            if hdlr == "vide" or (hdlr is None and t in VISUAL):
                w, h = struct.unpack_from(">HH", eb, 24)
                hr, vr = struct.unpack_from(">II", eb, 28)
                fc = struct.unpack_from(">H", eb, 40)[0]
                cn = eb[42:74]
                ent.update(kind="visual", width=w, height=h, horizontal_dpi=fixed16(hr), vertical_dpi=fixed16(vr), frame_count=fc,
                           compressor_name=cn[1:1 + cn[0]].decode("latin-1") if cn and cn[0] < 32 else cn.split(b"\0")[0].decode("latin-1"),
                           depth=struct.unpack_from(">H", eb, 74)[0])
                child_start = q + 78
            elif hdlr == "soun" or (hdlr is None and t in AUDIO):
                ver = struct.unpack_from(">H", eb, 8)[0]
                ch, bits, cid, pk, sr = struct.unpack_from(">HHhHI", eb, 16)
                ent.update(kind="audio", qt_version=ver, channels=ch, sample_size=bits, sample_rate=sr >> 16)
                child_start = q + 28
                if ver == 1:
                    ent.update(zip(("samples_per_packet", "bytes_per_packet", "bytes_per_frame", "bytes_per_sample"), struct.unpack_from(">4I", eb, 28)))
                    child_start += 16
                elif ver == 2:
                    _, srf, ch2 = struct.unpack_from(">IdI", eb, 28)
                    ent.update(sample_rate=srf, channels=ch2)
                    child_start += 36
            if child_start is not None and child_start <= p + size:
                ent["children"] = self.boxes(child_start, min(p + size, end), path + "/" + t)
                for c in ent["children"]:
                    if "decoded" in c:
                        ent.setdefault("codec_config", {})[c["type"]] = c["decoded"]
            else:
                ent["data"] = Blob(eb, q)
            entries.append(ent)
            if size < 8:
                break
            p += size
        return {"entry_count": n, "entries": entries}

    def box_avcC(self, b, *a):
        return decode_avcc(b)

    def box_hvcC(self, b, *a):
        return decode_hvcc(b)

    def box_av1C(self, b, *a):
        return decode_av1c(b)

    def box_esds(self, b, *a):
        return decode_esds(b)

    def box_dOps(self, b, *a):
        return {"version": b[0], "channels": b[1], "pre_skip": struct.unpack_from(">H", b, 2)[0], "input_sample_rate": struct.unpack_from(">I", b, 4)[0],
                "output_gain": struct.unpack_from(">h", b, 8)[0], "channel_mapping_family": b[10]}

    def box_vpcC(self, b, *a):
        return {"version": b[0], "profile": b[4], "level": b[5], "bit_depth": b[6] >> 4, "chroma_subsampling": b[6] >> 1 & 7}

    def box_pasp(self, b, *a):
        return {"h_spacing": struct.unpack_from(">I", b)[0], "v_spacing": struct.unpack_from(">I", b, 4)[0]}

    def box_btrt(self, b, *a):
        return dict(zip(("buffer_size", "max_bitrate", "avg_bitrate"), struct.unpack_from(">III", b)))

    def box_colr(self, b, *a):
        t = fourcc(b[:4])
        if t in ("nclx", "nclc"):
            r = dict(zip(("primaries", "transfer", "matrix"), struct.unpack_from(">HHH", b, 4)))
            if t == "nclx" and len(b) > 10:
                r["full_range"] = bool(b[10] >> 7)
            return {"type": t, **r}
        return {"type": t, "profile_bytes": len(b) - 4}

    def box_fiel(self, b, *a):
        return {"fields": b[0], "detail": b[1]}

    def box_smhd(self, b, *a):
        return {"balance": struct.unpack_from(">h", b, 4)[0] / 256}

    def box_vmhd(self, b, *a):
        return {"graphics_mode": struct.unpack_from(">H", b, 4)[0], "opcolor": list(struct.unpack_from(">3H", b, 6))}

    def box_dref(self, b, s, e, path, box):
        box["children"] = self.boxes(s + 8, e, path)
        return {"entry_count": struct.unpack_from(">I", b, 4)[0]}

    def box_url_(self, b, *a):
        fl = int.from_bytes(b[1:4], "big")
        return {"self_contained": bool(fl & 1), **({"location": b[4:].split(b"\0")[0].decode("utf-8", "replace")} if len(b) > 4 else {})}

    def box_mehd(self, b, *a):
        return {"fragment_duration": struct.unpack_from(">Q" if b[0] else ">I", b, 4)[0]}

    def box_trex(self, b, *a):
        return dict(zip(("track_id", "default_sample_description_index", "default_sample_duration", "default_sample_size", "default_sample_flags"),
                        struct.unpack_from(">5I", b, 4)))

    def box_mfhd(self, b, *a):
        return {"sequence_number": struct.unpack_from(">I", b, 4)[0]}

    def box_tfhd(self, b, *a):
        fl = int.from_bytes(b[1:4], "big")
        r = {"flags": fl, "track_id": struct.unpack_from(">I", b, 4)[0]}
        p = 8
        for bit, name, f in ((1, "base_data_offset", "Q"), (2, "sample_description_index", "I"), (8, "default_sample_duration", "I"),
                             (0x10, "default_sample_size", "I"), (0x20, "default_sample_flags", "I")):
            if fl & bit:
                r[name] = struct.unpack_from(">" + f, b, p)[0]; p += struct.calcsize(f)
        r["duration_is_empty"] = bool(fl & 0x10000)
        r["default_base_is_moof"] = bool(fl & 0x20000)
        return r

    def box_tfdt(self, b, *a):
        return {"base_media_decode_time": struct.unpack_from(">Q" if b[0] else ">I", b, 4)[0]}

    def box_trun(self, b, s, e, path, box):
        v = b[0]
        fl = int.from_bytes(b[1:4], "big")
        n = struct.unpack_from(">I", b, 4)[0]
        r = {"version": v, "flags": fl, "sample_count": n}
        p = 8
        if fl & 1:
            r["data_offset"] = struct.unpack_from(">i", b, p)[0]; p += 4
        if fl & 4:
            r["first_sample_flags"] = struct.unpack_from(">I", b, p)[0]; p += 4
        fields = [(0x100, "duration", "I"), (0x200, "size", "I"), (0x400, "flags", "I"), (0x800, "cts_offset", "i" if v else "I")]
        fields = [f for f in fields if fl & f[0]]
        samples = []
        for _ in range(n):
            smp = {}
            for _, name, f in fields:
                smp[name] = struct.unpack_from(">" + f, b, p)[0]; p += 4
            samples.append(smp)
        r["samples"] = samples[:MAX_SAMPLES]
        return r

    def box_sidx(self, b, *a):
        v = b[0]
        rid, ts = struct.unpack_from(">II", b, 4)
        if v:
            ept, fo = struct.unpack_from(">QQ", b, 12); p = 28
        else:
            ept, fo = struct.unpack_from(">II", b, 12); p = 20
        n = struct.unpack_from(">H", b, p + 2)[0]; p += 4
        refs = []
        for _ in range(n):
            a1, dur, a2 = struct.unpack_from(">III", b, p); p += 12
            refs.append({"reference_type": a1 >> 31, "size": a1 & 0x7FFFFFFF, "duration": dur, "starts_with_sap": a2 >> 31})
        return {"reference_id": rid, "timescale": ts, "earliest_presentation_time": ept, "first_offset": fo, "references": refs}

    def box_data(self, b, *a):
        tp, loc = struct.unpack_from(">II", b)
        v = b[8:]
        if tp == 1:
            val = v.decode("utf-8", "replace")
        elif tp == 2:
            val = v.decode("utf-16-be", "replace")
        elif tp in (13, 14, 27):
            val = Blob(v, None, {13: "JPEG", 14: "PNG", 27: "BMP"}[tp])
        elif tp == 21 and len(v) in (1, 2, 4, 8):
            val = int.from_bytes(v, "big", signed=True)
        elif tp == 22 and len(v) in (1, 2, 4, 8):
            val = int.from_bytes(v, "big")
        else:
            val = Blob(v)
        return {"type_indicator": tp, "locale": loc, "value": val}

    def box_mean(self, b, *a):
        return {"value": b[4:].decode("utf-8", "replace")}
    box_name = box_mean

    def box_keys(self, b, *a):
        n = struct.unpack_from(">I", b, 4)[0]
        out, p = [], 8
        for _ in range(n):
            sz = struct.unpack_from(">I", b, p)[0]
            out.append({"namespace": fourcc(b[p + 4:p + 8]), "key": b[p + 8:p + sz].decode("utf-8", "replace")}); p += max(8, sz)
        self._keys = out
        return {"keys": out}

    def ilst(self, box):
        keys = getattr(self, "_keys", None)
        for item in box.get("children", []):
            t = item["type"]
            if keys and t[0] < " ":
                idx = int.from_bytes(t.encode("latin-1"), "big")
                name = keys[idx - 1]["key"] if 0 < idx <= len(keys) else t
            else:
                name = ILST_NAMES.get(t, t)
            vals = [c["decoded"]["value"] for c in item.get("children", []) if c["type"] == "data" and "decoded" in c]
            if t == "----":
                nm = [c["decoded"]["value"] for c in item.get("children", []) if c["type"] == "name" and "decoded" in c]
                name = nm[0] if nm else name
            for i, v in enumerate(vals):
                if isinstance(v, Blob) and t in ("trkn", "disk") and len(v.data) >= 6:
                    vals[i] = {"number": struct.unpack_from(">H", v.data, 2)[0], "total": struct.unpack_from(">H", v.data, 4)[0]}
            if vals:
                self.tags[name] = vals[0] if len(vals) == 1 else vals

    def box_c_nam(self, b, s, e, path, box):  # QuickTime udta text atoms (©nam etc. outside ilst)
        if "ilst" in path:
            box["children"] = self.boxes(s, e, path)
            return None
        if len(b) >= 4:
            n = struct.unpack_from(">H", b)[0]
            txt = b[4:4 + n].decode("utf-8", "replace")
            self.tags.setdefault(ILST_NAMES.get(box["type"], box["type"]), txt)
            return {"text": txt, "language": struct.unpack_from(">H", b, 2)[0]}
        return None


for _k in ("\xa9ART", "\xa9alb", "\xa9day", "\xa9gen", "\xa9too", "\xa9cmt", "\xa9wrt", "\xa9lyr", "\xa9grp", "\xa9swr", "\xa9des", "\xa9inf", "\xa9fmt", "\xa9enc"):
    setattr(Mp4Parser, "box_" + _k.replace("\xa9", "c_"), Mp4Parser.box_c_nam)


def _find(boxes, *path):
    cur = boxes
    for i, t in enumerate(path):
        nxt = [b for b in cur if b["type"] == t]
        if not nxt:
            return None
        if i == len(path) - 1:
            return nxt[0]
        cur = nxt[0].get("children", [])
    return None


def build_track(trak: dict, d: bytes) -> dict:
    kids = trak.get("children", [])
    tkhd = (_find(kids, "tkhd") or {}).get("decoded", {})
    mdhd = (_find(kids, "mdia", "mdhd") or {}).get("decoded", {})
    hdlr = (_find(kids, "mdia", "hdlr") or {}).get("decoded", {})
    stbl = _find(kids, "mdia", "minf", "stbl")
    elst = (_find(kids, "edts", "elst") or {}).get("decoded")
    t = {"track_id": tkhd.get("track_id"), "handler": hdlr.get("handler_type"), "kind": hdlr.get("handler"), "language": mdhd.get("language"),
         "timescale": mdhd.get("timescale"), "duration_s": mdhd.get("duration_s")}
    if tkhd.get("width"):
        t.update(width=tkhd["width"], height=tkhd["height"])
    if elst:
        t["edit_list"] = elst["entries"]
    if not stbl:
        return t
    sk = stbl.get("children", [])
    get = lambda n: _find(sk, n)
    stsd = (get("stsd") or {}).get("decoded", {})
    if stsd.get("entries"):
        e0 = stsd["entries"][0]
        t["codec"] = e0["type"]
        for k in ("width", "height", "channels", "sample_rate", "sample_size", "compressor_name"):
            if e0.get(k) not in (None, ""):
                t["codec_" + k if k in ("width", "height") else k] = e0[k]
        cc = e0.get("codec_config", {})
        if "avcC" in cc:
            t["codec_string"] = cc["avcC"]["codec_string"]; t["profile"] = cc["avcC"]["profile"]; t["level"] = cc["avcC"]["level"]
        if "esds" in cc:
            t["object_type"] = cc["esds"].get("object_type")
            if "audio_specific_config" in cc["esds"]:
                t["profile"] = cc["esds"]["audio_specific_config"]["profile"]
    stts = (get("stts") or {}).get("_rows", [])
    ctts = (get("ctts") or {}).get("_rows", [])
    stss = get("stss")
    stsc = (get("stsc") or {}).get("_rows", [])
    szb = get("stsz") or get("stz2")
    sizes = (szb or {}).get("_rows", [])
    chunks = (get("stco") or get("co64") or {}).get("_rows", [])
    n = len(sizes)
    t["sample_count"] = n
    t["total_bytes"] = sum(sizes)
    if t.get("duration_s"):
        t["bitrate"] = round(sum(sizes) * 8 / t["duration_s"])
        if hdlr.get("handler_type") == "vide":
            t["fps"] = round(n / t["duration_s"], 3)
    if stss is not None:
        t["keyframes"] = len(stss["_rows"])
        t["keyframe_samples"] = stss["_rows"][:1000]
    elif n:
        t["keyframes"] = n  # no stss: every sample is a sync sample
    # rebuild sample table: offset/size/dts/cts/key
    if n and chunks and stsc:
        offs = []
        si = 0
        for ci, co in enumerate(chunks, 1):
            spc = 0
            for fc, c, _ in stsc:
                if fc <= ci:
                    spc = c
                else:
                    break
            o = co
            for _ in range(spc):
                if si >= n:
                    break
                offs.append(o); o += sizes[si]; si += 1
        dts = []
        cur = 0
        for c, dl in stts:
            for _ in range(c):
                dts.append(cur); cur += dl
        cts = []
        for c, o in ctts:
            cts.extend([o] * c)
        keyset = set(stss["_rows"]) if stss is not None else None
        smp = []
        for i in range(min(n, MAX_SAMPLES, len(offs))):
            r = [offs[i], sizes[i], dts[i] if i < len(dts) else None]
            if ctts:
                r.append(cts[i] if i < len(cts) else None)
            r.append(1 if keyset is None or (i + 1) in keyset else 0)
            smp.append(r)
        t["samples_columns"] = ["offset", "size", "dts"] + (["cts_offset"] if ctts else []) + ["keyframe"]
        t["samples"] = smp
        if len(offs) < n:
            t["sample_table_problem"] = f"chunk map covers only {len(offs)} of {n} samples"
        bad = [i for i, (o, s) in enumerate(zip(offs, sizes)) if o + s > len(d)]
        if bad:
            t["samples_outside_file"] = len(bad)
    return t


@register
class Mp4Converter:
    id = "mp4"
    name = "ISO BMFF / QuickTime (MP4, MOV, M4A, 3GP)"
    extensions = (".mp4", ".m4v", ".m4a", ".m4b", ".m4p", ".mov", ".qt", ".3gp", ".3g2", ".f4v", ".mj2", ".heic", ".avif", ".cmfv", ".m4s")
    description = "Box tree with offsets; mvhd/tkhd/mdhd/hdlr/stsd (avcC/hvcC/esds/av1C) decoded; per-track sample tables, fps, bitrate, keyframes; iTunes tags; fragments."

    def sniff(self, head, path):
        if len(head) < 12:
            return 0.0
        size, typ = struct.unpack_from(">I4s", head)
        if typ in (b"ftyp", b"styp") and 8 <= size <= 4096:
            return 0.95
        if typ in (b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot", b"moof") and (size >= 8 or size in (0, 1)):
            # require a second plausible box for the weaker types
            if typ in (b"moov", b"moof") and head[12:16] in (b"mvhd", b"mfhd", b"prfl", b"cmov"):
                return 0.9
            if size >= 8 and size + 8 <= len(head) and head[size + 4:size + 8] in (b"mdat", b"moov", b"wide", b"free", b"ftyp", b"skip"):
                return 0.85
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        p = Mp4Parser(data, rep)
        tree = p.boxes(0, len(data))
        tracks = []
        for trak in [b for b in (_find(tree, "moov") or {}).get("children", []) if b["type"] == "trak"]:
            hd = _find(trak.get("children", []), "mdia", "hdlr")
            p._cur_handler = (hd or {}).get("decoded", {}).get("handler_type")
            tracks.append(build_track(trak, data))
        # fragments
        frags = []
        for b in tree:
            if b["type"] != "moof":
                continue
            fr = {"offset": b["offset"], "size": b["size"], "sequence_number": ((_find(b["children"], "mfhd") or {}).get("decoded") or {}).get("sequence_number"), "trafs": []}
            for tf in [c for c in b.get("children", []) if c["type"] == "traf"]:
                k = tf.get("children", [])
                tfhd = (_find(k, "tfhd") or {}).get("decoded", {})
                tfdt = (_find(k, "tfdt") or {}).get("decoded", {})
                runs = [c["decoded"] for c in k if c["type"] == "trun" and "decoded" in c]
                ns = sum(r["sample_count"] for r in runs)
                dur = sum(s.get("duration", tfhd.get("default_sample_duration", 0)) for r in runs for s in r["samples"])
                size = sum(s.get("size", tfhd.get("default_sample_size", 0)) for r in runs for s in r["samples"])
                fr["trafs"].append({"track_id": tfhd.get("track_id"), "base_media_decode_time": tfdt.get("base_media_decode_time"),
                                    "samples": ns, "duration": dur, "bytes": size})
            frags.append(fr)
        fragsum = {}
        if frags:
            per = {}
            for fr in frags:
                for tf in fr["trafs"]:
                    x = per.setdefault(tf["track_id"], {"fragments": 0, "samples": 0, "duration": 0, "bytes": 0})
                    x["fragments"] += 1; x["samples"] += tf["samples"]; x["duration"] += tf["duration"]; x["bytes"] += tf["bytes"]
            for t in tracks:
                if t["track_id"] in per and t.get("timescale"):
                    x = per[t["track_id"]]
                    x["duration_s"] = round(x["duration"] / t["timescale"], 6)
                    if t["kind"] == "video" and x["duration_s"]:
                        x["fps"] = round(x["samples"] / x["duration_s"], 3)
            fragsum = {"fragments": len(frags), "per_track": per}
        rep.data = {"ftyp": p.ftyp, "movie_header": p.mvhd, "tracks": tracks, "tags": p.tags, "mdat": [{"offset": o, "size": s} for o, s in p.mdat],
                    **({"fragments": frags, "fragment_summary": fragsum} if frags else {}), "boxes": tree}
        _strip_private(tree)
        s = {"brand": (p.ftyp or {}).get("major_brand"), "top_level": [b["type"] for b in tree]}
        if p.mvhd:
            s["duration_s"] = p.mvhd["duration_s"]
        s["tracks"] = [", ".join(str(x) for x in (t.get("kind"), t.get("codec"), t.get("profile"),
                                                   f"{t['codec_width']}x{t['codec_height']}" if t.get("codec_width") else None,
                                                   f"{t['fps']} fps" if t.get("fps") else None,
                                                   f"{t['sample_rate']} Hz" if t.get("sample_rate") else None,
                                                   f"{t['channels']} ch" if t.get("channels") else None) if x) for t in tracks]
        if fragsum:
            s["fragments"] = fragsum["fragments"]
        if p.tags:
            s["tags"] = {k: v for k, v in p.tags.items() if not isinstance(v, (Blob, list, dict))}
        rep.summary = s
        rep.markdown_sections.append(("Tracks", table([{k: v for k, v in t.items() if not isinstance(v, (list, dict))} for t in tracks], opts)))
        if p.tags:
            rep.markdown_sections.append(("Tags", table([{"tag": k, "value": (f"<{len(v.data)} bytes {v.label or ''}>" if isinstance(v, Blob) else v)} for k, v in p.tags.items()], opts)))

        def rows(bs, dep=0):
            for b in bs:
                dec = b.get("decoded") or b.get("payload") or {}
                yield {"offset": b["offset"], "box": "  " * dep + b["type"], "size": b["size"],
                       "decoded": ", ".join(f"{k}={v}" for k, v in dec.items() if not isinstance(v, (list, dict, Blob)))[:200]
                       + (" TRUNCATED" if b.get("truncated") else "")}
                yield from rows(b.get("children", []), dep + 1)
                if b["type"] == "stsd":
                    for en in (b.get("decoded") or {}).get("entries", []):
                        yield {"offset": en["offset"], "box": "  " * (dep + 1) + en["type"], "size": en["size"],
                               "decoded": ", ".join(f"{k}={v}" for k, v in en.items() if k not in ("offset", "type", "size") and not isinstance(v, (list, dict, Blob)))[:200]}
                        yield from rows(en.get("children", []), dep + 2)
        rep.markdown_sections.append(("Box tree", table(list(rows(tree)), opts)))
        if frags:
            rep.markdown_sections.append(("Fragments", table([{"offset": f["offset"], "seq": f["sequence_number"], **({k: v for k, v in f["trafs"][0].items()} if f["trafs"] else {})} for f in frags[:500]], opts)))
        rep._md_skip_full = True
        return rep


def _strip_private(boxes):
    for b in boxes:
        b.pop("_rows", None)
        _strip_private(b.get("children", []))
        for en in (b.get("decoded") or {}).get("entries", []) if isinstance(b.get("decoded"), dict) else []:
            if isinstance(en, dict):
                _strip_private(en.get("children", []))
