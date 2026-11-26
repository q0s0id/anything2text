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

from .. import budget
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
        depth = path.count("/")
        if depth > budget.MAX_TREE_DEPTH:
            budget.note(self.rep, "MP4 box nesting depth", budget.MAX_TREE_DEPTH, offset=start, kept="box body raw")
            self.rep.unparsed.append(Blob(self.d[start:end], start, f"box body not walked (nesting budget): {path[-60:]}"))
            return []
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
            sizes = _ConstSizes(ss, n)
        else:
            n2 = min(n, (len(b) - 12) // 4)
            if n2 < n:
                self.rep.warn(f"stsz declares {n} sizes but only {n2} fit")
            sizes = list(struct.unpack_from(f">{n2}I", b, 12))
        box["_rows"] = sizes
        if ss:
            return {"sample_size": ss, "sample_count": n, "total_bytes": ss * n, "min": ss if n else 0, "max": ss if n else 0}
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


class _ConstSizes:
    """stsz with one constant sample size: n samples without materialising n list items
    (a header-declared count of 0xFFFFFFFF must not allocate 32 GiB)."""
    __slots__ = ("ss", "n")

    def __init__(self, ss: int, n: int):
        self.ss, self.n = ss, n

    def __len__(self):
        return self.n

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self.ss] * len(range(*i.indices(self.n)))
        if not -self.n <= i < self.n:
            raise IndexError(i)
        return self.ss

    def __iter__(self):
        return iter(self[:])

    def total(self):
        return self.ss * self.n


def _total(sizes) -> int:
    return sizes.total() if isinstance(sizes, _ConstSizes) else sum(sizes)


def build_track(trak: dict, d: bytes, rep: Report | None = None) -> dict:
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
    t["total_bytes"] = _total(sizes)
    if t.get("duration_s"):
        t["bitrate"] = round(t["total_bytes"] * 8 / t["duration_s"])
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
        j = 0  # stsc rows with first_chunk <= ci (a prefix that only grows: linear, not chunks x rows)
        cap = min(n, budget.MAX_TABLE_ENTRIES)
        for ci, co in enumerate(chunks, 1):
            while j < len(stsc) and stsc[j][0] <= ci:
                j += 1
            spc = stsc[j - 1][1] if j else 0
            o = co
            for _ in range(spc):
                if si >= cap:
                    break
                offs.append(o); o += sizes[si]; si += 1
            if si >= cap:
                break
        if cap < n and rep is not None:
            budget.note(rep, "MP4 sample-table entries rebuilt per track", budget.MAX_TABLE_ENTRIES, track_id=t.get("track_id"),
                        sample_count=n, kept="sample tables (stsz/stco/stsc/stts) raw in the box tree")
        want = min(n, MAX_SAMPLES, len(offs))  # dts/cts are only read for the listed samples
        dts = []
        cur = 0
        for c, dl in stts:
            for _ in range(min(c, want - len(dts))):
                dts.append(cur); cur += dl
            if len(dts) >= want:
                break
        cts = []
        for c, o in ctts:
            cts.extend([o] * min(c, want - len(cts)))
            if len(cts) >= want:
                break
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
        if len(offs) < cap:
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
            tracks.append(build_track(trak, data, rep))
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


# ------------------------------------------------------------------ FLV

FLV_SOUND = {0: "Linear PCM (platform endian)", 1: "ADPCM", 2: "MP3", 3: "Linear PCM (little endian)", 4: "Nellymoser 16 kHz mono",
             5: "Nellymoser 8 kHz mono", 6: "Nellymoser", 7: "G.711 A-law", 8: "G.711 mu-law", 10: "AAC", 11: "Speex", 14: "MP3 8 kHz", 15: "Device-specific"}

def h263_picture_header(f: bytes) -> dict | None:
    """Sorenson H.263 picture header (17-bit PSC, version 5, TR 8, size 3 [+ custom w/h], picture type 2)."""
    if len(f) < 9:
        f = f + bytes(9 - len(f)) if len(f) >= 5 else None
        if f is None:
            return None
    bits = int.from_bytes(f[:9], "big")  # 72 bits: enough for the 16-bit custom size + picture type
    get = lambda pos, n: (bits >> (72 - pos - n)) & ((1 << n) - 1)
    if get(0, 17) != 1:
        return None
    out = {"version": get(17, 5), "temporal_ref": get(22, 8)}
    sz, pos = get(30, 3), 33
    fixed = {2: (352, 288), 3: (176, 144), 4: (128, 96), 5: (320, 240), 6: (160, 120)}
    if sz in fixed:
        out["width"], out["height"] = fixed[sz]
    elif sz in (0, 1):
        n = 8 if sz == 0 else 16
        out["width"], out["height"] = get(pos, n), get(pos + n, n)
        pos += 2 * n
    else:
        return None
    pt = get(pos, 2)
    out["picture_type"] = {0: "I (key)", 1: "P (inter)", 2: "disposable P"}.get(pt, pt)
    return out


FLV_VIDEO = {1: "JPEG", 2: "Sorenson H.263", 3: "Screen video", 4: "On2 VP6", 5: "On2 VP6 with alpha", 6: "Screen video v2", 7: "AVC (H.264)",
             12: "HEVC (H.265, ext)", 13: "AV1 (ext)"}
FLV_FRAME = {1: "keyframe", 2: "inter frame", 3: "disposable inter frame", 4: "generated keyframe", 5: "video info/command"}


class AmfError(Exception):
    pass


def amf0(b: bytes, p: int, depth: int = 0):
    if depth > budget.MAX_TREE_DEPTH:
        raise AmfError(f"budget exceeded: AMF0 nesting deeper than {budget.MAX_TREE_DEPTH} at {p}")
    if p >= len(b):
        raise AmfError(f"AMF0 value truncated at {p}")
    t = b[p]; p += 1
    if t == 0:
        return struct.unpack_from(">d", b, p)[0], p + 8
    if t == 1:
        return bool(b[p]), p + 1
    if t in (2, 4):
        n = struct.unpack_from(">H", b, p)[0]
        return b[p + 2:p + 2 + n].decode("utf-8", "replace"), p + 2 + n
    if t == 12:
        n = struct.unpack_from(">I", b, p)[0]
        return b[p + 4:p + 4 + n].decode("utf-8", "replace"), p + 4 + n
    if t in (3, 8, 16):
        if t == 8:
            p += 4
        if t == 16:
            n = struct.unpack_from(">H", b, p)[0]; p += 2 + n
        obj = {}
        while p + 3 <= len(b):
            n = struct.unpack_from(">H", b, p)[0]
            if n == 0 and b[p + 2] == 9:
                return obj, p + 3
            k = b[p + 2:p + 2 + n].decode("utf-8", "replace"); p += 2 + n
            obj[k], p = amf0(b, p, depth + 1)
        return obj, p  # missing end marker (tolerated)
    if t in (5, 6):
        return None, p
    if t == 7:
        return {"reference": struct.unpack_from(">H", b, p)[0]}, p + 2
    if t == 10:
        n = struct.unpack_from(">I", b, p)[0]; p += 4
        arr = []
        for _ in range(n):
            v, p = amf0(b, p, depth + 1); arr.append(v)
        return arr, p
    if t == 11:
        ms, tz = struct.unpack_from(">dh", b, p)
        return {"date_ms": ms, "tz_min": tz}, p + 10
    raise AmfError(f"unknown AMF0 type {t} at {p - 1}")


@register
class FlvConverter:
    id = "flv"
    name = "Flash Video (FLV)"
    extensions = (".flv",)
    description = "Header, every tag with timestamps, audio/video codec ids, AMF0 onMetaData, keyframes, PreviousTagSize checks."

    def sniff(self, head, path):
        if head[:3] == b"FLV" and len(head) >= 9 and head[3] in (1, 2) and struct.unpack_from(">I", head, 5)[0] >= 9:
            return 0.95
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        d = data
        flags = d[4]
        hsize = struct.unpack_from(">I", d, 5)[0]
        header = {"version": d[3], "has_audio": bool(flags & 4), "has_video": bool(flags & 1), "header_size": hsize}
        if hsize > 9:
            header["extra"] = Blob(d[9:hsize], 9)
        p = hsize
        tags, scripts = [], []
        prev_expected = 0
        stats = {"audio": Counter(), "video": Counter()}
        keyframes = []
        first_audio = first_video = None
        last_ts = 0
        bytes_by = Counter()
        while p < len(d):
            if p + 4 > len(d):
                rep.warn(f"truncated PreviousTagSize at offset {p}")
                rep.unparsed.append(Blob(d[p:], p, "truncated PreviousTagSize")); break
            pts = struct.unpack_from(">I", d, p)[0]
            if pts != prev_expected:
                rep.warn(f"PreviousTagSize at offset {p} is {pts}, expected {prev_expected}")
            p += 4
            if p == len(d):
                break
            if p + 11 > len(d):
                rep.warn(f"truncated tag header at offset {p}")
                rep.unparsed.append(Blob(d[p:], p, "truncated tag header")); break
            tt = d[p] & 0x1F
            filt = bool(d[p] & 0x20)
            size = int.from_bytes(d[p + 1:p + 4], "big")
            ts = int.from_bytes(d[p + 4:p + 7], "big") | d[p + 7] << 24
            sid = int.from_bytes(d[p + 8:p + 11], "big")
            body = d[p + 11:p + 11 + size]
            tag = {"offset": p, "type": {8: "audio", 9: "video", 18: "script"}.get(tt, f"unknown({tt})"), "size": size, "timestamp_ms": ts}
            if filt:
                tag["encrypted"] = True
            if sid:
                tag["stream_id"] = sid
            if len(body) < size:
                rep.warn(f"tag at offset {p} declares {size} bytes but only {len(body)} remain (truncated)")
                tag["truncated"] = True
            if tt == 8 and body:
                fmt = body[0] >> 4
                a = {"sound_format": fmt, "codec": FLV_SOUND.get(fmt, str(fmt)), "rate": [5512, 11025, 22050, 44100][body[0] >> 2 & 3],
                     "bits": 16 if body[0] & 2 else 8, "channels": 2 if body[0] & 1 else 1}
                if fmt == 10 and len(body) > 1:
                    a["aac_packet_type"] = "sequence header" if body[1] == 0 else "raw"
                    if body[1] == 0 and len(body) >= 4:
                        v = int.from_bytes(body[2:4], "big")
                        a["audio_specific_config"] = {"object_type": v >> 11, "profile": AAC_OBJ.get(v >> 11), "sample_rate": AAC_RATES[(v >> 7) & 15] if (v >> 7 & 15) < 13 else None, "channel_config": (v >> 3) & 15}
                tag.update(a)
                stats["audio"][a["codec"]] += 1
                first_audio = first_audio or a
                tag["payload"] = {"offset": p + 12, "size": max(0, len(body) - 1)}
            elif tt == 9 and body:
                ft, cid = body[0] >> 4, body[0] & 15
                v = {"frame_type": FLV_FRAME.get(ft & 7, str(ft)), "codec_id": cid, "codec": FLV_VIDEO.get(cid, str(cid))}
                if ft & 8:
                    v["enhanced_rtmp_fourcc"] = fourcc(body[1:5]); v["codec"] = v["enhanced_rtmp_fourcc"]; v["packet_type"] = cid
                elif cid in (7, 12) and len(body) >= 5:
                    v["avc_packet_type"] = ["sequence header", "NALU", "end of sequence"][body[1]] if body[1] < 3 else body[1]
                    v["composition_time_ms"] = int.from_bytes(body[2:5], "big", signed=True)
                    if body[1] == 0:
                        try:
                            v["avcC"] = decode_avcc(body[5:])
                        except (IndexError, struct.error):
                            v["avcC_error"] = "truncated"
                elif cid == 2 and len(body) >= 6:
                    # Sorenson H.263 picture header (the old inline parse overflowed its 64-bit window
                    # for 16-bit custom sizes: "negative shift count" -> whole FLV fell back to generic)
                    h = h263_picture_header(body[1:])
                    if h:
                        v["width"], v["height"] = h["width"], h["height"]
                        v["h263_picture_type"] = h["picture_type"]
                tag.update(v)
                stats["video"][v["codec"]] += 1
                first_video = first_video or v
                if (ft & 7) in (1, 4):
                    keyframes.append({"timestamp_ms": ts, "offset": p})
                tag["payload"] = {"offset": p + 12, "size": max(0, len(body) - 1)}
            elif tt == 18:
                try:
                    name, q = amf0(body, 0)
                    vals = []
                    while q < len(body):
                        if body[q:q + 3] == b"\0\0\x09":
                            q += 3; continue
                        val, q = amf0(body, q); vals.append(val)
                    tag["name"] = name
                    tag["values"] = vals
                    scripts.append({"name": name, "value": vals[0] if len(vals) == 1 else vals})
                except (AmfError, struct.error, IndexError) as ex:
                    if str(ex).startswith("budget exceeded"):
                        budget.note(rep, "AMF0 nesting depth", budget.MAX_TREE_DEPTH, offset=p, kept="script tag raw")
                    rep.warn(f"script tag at offset {p}: AMF0 decode failed ({ex}); kept raw")
                    tag["data"] = Blob(body, p + 11)
            else:
                tag["data"] = Blob(body, p + 11)
            bytes_by[tag["type"]] += len(body)
            last_ts = max(last_ts, ts)
            tags.append(tag)
            prev_expected = 11 + size
            p += 11 + size
            if p == len(d):
                rep.warn(f"file ends at offset {p} without the final PreviousTagSize (truncated after the last tag)")
        meta = next((s["value"] for s in scripts if s["name"] == "onMetaData"), None)
        rep.data = {"header": header, "metadata": meta, "scripts": scripts, "tag_counts": dict(Counter(t["type"] for t in tags)),
                    "codecs": {k: dict(v) for k, v in stats.items() if v}, "keyframes": keyframes, "last_timestamp_ms": last_ts,
                    "payload_bytes": dict(bytes_by), "tags": tags}
        s = {"version": header["version"], "tags": len(tags), "duration_s_from_timestamps": last_ts / 1000, "keyframes": len(keyframes)}
        if first_video:
            s["video"] = first_video["codec"] + (f" {first_video['width']}x{first_video['height']}" if "width" in first_video else "")
        if first_audio:
            s["audio"] = f"{first_audio['codec']} {first_audio['rate']} Hz {first_audio['channels']} ch"
        if isinstance(meta, dict):
            s["metadata"] = {k: v for k, v in meta.items() if not isinstance(v, (dict, list))}
        rep.summary = s
        if isinstance(meta, dict):
            rep.markdown_sections.append(("onMetaData", table([{"key": k, "value": v} for k, v in meta.items()], opts)))
        rep.markdown_sections.append(("Tags", table([{k: v for k, v in t.items() if not isinstance(v, (dict, list, Blob))} for t in tags[:5000]], opts)))
        rep._md_skip_full = True
        return rep


# ------------------------------------------------------------------ AVI (RIFF AVI / AVIX, OpenDML)

BI_COMPRESSION = {0: "BI_RGB", 1: "BI_RLE8", 2: "BI_RLE4", 3: "BI_BITFIELDS", 4: "BI_JPEG", 5: "BI_PNG"}


def bitmapinfo(b: bytes) -> dict:
    v = struct.unpack_from("<IiiHHIIiiII", b)
    comp = v[5]
    cs = BI_COMPRESSION.get(comp) or (fourcc(struct.pack("<I", comp)) if comp > 255 else str(comp))
    r = dict(zip(("size", "width", "height", "planes", "bit_count", "compression_raw", "size_image", "x_ppm", "y_ppm", "clr_used", "clr_important"), v))
    r["compression"] = cs
    if len(b) > 40:
        r["extra"] = b[40:].hex()
    return r


def waveformatex(b: bytes) -> dict:
    from .containers import WAVE_FORMATS
    tag, ch, sr, br, al = struct.unpack_from("<HHIIH", b)
    r = {"format_tag": tag, "format": WAVE_FORMATS.get(tag, {0x2000: "AC-3", 0xFF: "AAC", 0x161: "WMA"}.get(tag, f"0x{tag:04x}")), "channels": ch,
         "sample_rate": sr, "byte_rate": br, "block_align": al}
    if len(b) >= 16:
        r["bits_per_sample"] = struct.unpack_from("<H", b, 14)[0]
    if len(b) >= 18:
        cb = struct.unpack_from("<H", b, 16)[0]
        r["extra_size"] = cb
        if cb:
            r["extra"] = b[18:18 + cb].hex()
    return r


@register
class AviConverter:
    id = "avi"
    name = "AVI (RIFF AVI / OpenDML)"
    extensions = (".avi", ".divx")
    description = "RIFF chunk tree plus avih/strh/strf (BITMAPINFOHEADER/WAVEFORMATEX), strn, idx1 summary, odml/dmlh, indx super index, INFO tags."

    def sniff(self, head, path):
        if head[:4] in (b"RIFF", b"RF64") and head[8:12] in (b"AVI ", b"AVIX"):
            return 0.95  # beats the generic RIFF converter (0.9)
        return 0.0

    def convert(self, data, path, opts) -> Report:
        from .containers import RiffConverter
        rep = RiffConverter().convert(data, path, opts)
        rep.format_id, rep.format_name = self.id, self.name
        rep.markdown_sections = [x for x in rep.markdown_sections if x[0] == "Chunks"]
        d = data
        streams, idx_summary, odml, avih = [], None, None, None

        def body(c):
            return d[c["offset"] + 8:c["offset"] + 8 + c["length"]]

        def walk(cs, parent=None):
            nonlocal idx_summary, odml, avih
            for c in cs:
                b = body(c)
                try:
                    if c["id"] == "avih" and len(b) >= 40:
                        v = struct.unpack_from("<10I", b)
                        avih = dict(zip(("us_per_frame", "max_bytes_per_sec", "padding_granularity", "flags", "total_frames", "initial_frames",
                                         "streams", "suggested_buffer_size", "width", "height"), v))
                        avih["fps"] = round(1e6 / v[0], 3) if v[0] else None
                        avih["flag_names"] = [n for bit, n in ((0x10, "HASINDEX"), (0x20, "MUSTUSEINDEX"), (0x100, "ISINTERLEAVED"),
                                                               (0x800, "TRUSTCKTYPE"), (0x10000, "WASCAPTUREFILE"), (0x20000, "COPYRIGHTED")) if v[3] & bit]
                        c["decoded"] = avih; c.pop("text", None)
                    elif c["id"] == "strh" and len(b) >= 48:
                        v = struct.unpack_from("<4s4sIHHIIIIIIIIhhhh", b + b"\0" * max(0, 56 - len(b)))
                        sh = {"type": fourcc(v[0]), "handler": fourcc(v[1]), "flags": v[2], "priority": v[3], "language": v[4], "initial_frames": v[5],
                              "scale": v[6], "rate": v[7], "start": v[8], "length": v[9], "suggested_buffer_size": v[10], "quality": v[11],
                              "sample_size": v[12], "frame": list(v[13:17])}
                        sh["rate_per_s"] = round(v[7] / v[6], 6) if v[6] else None
                        sh["duration_s"] = round(v[9] * v[6] / v[7], 6) if v[7] else None
                        c["decoded"] = sh; c.pop("text", None); c.pop("data", None)
                        streams.append({"index": len(streams), "header": sh})
                    elif c["id"] == "strf" and streams:
                        st = streams[-1]
                        t = st["header"]["type"]
                        if t == "vids" and len(b) >= 40:
                            st["format"] = c["decoded"] = bitmapinfo(b)
                        elif t == "auds" and len(b) >= 14:
                            st["format"] = c["decoded"] = waveformatex(b)
                        c.pop("text", None)
                    elif c["id"] == "strn" and streams:
                        streams[-1]["name"] = b.split(b"\0")[0].decode("latin-1")
                    elif c["id"] == "dmlh" and len(b) >= 4:
                        odml = c["decoded"] = {"total_frames": struct.unpack_from("<I", b)[0]}
                        c.pop("text", None)
                    elif c["id"] == "indx" and len(b) >= 24:
                        lpe, sub, typ, n = struct.unpack_from("<HBBI", b)
                        cid = fourcc(b[8:12])
                        dec = {"longs_per_entry": lpe, "index_sub_type": sub, "index_type": {0: "super index", 1: "standard index", 0x80: "data"}.get(typ, typ),
                               "entries_in_use": n, "chunk_id": cid}
                        if typ == 0:
                            dec["entries"] = [dict(zip(("offset", "size", "duration"), struct.unpack_from("<QII", b, 24 + 16 * i)))
                                              for i in range(min(n, (len(b) - 24) // 16))]
                        c["decoded"] = dec; c.pop("text", None)
                        if streams:
                            streams[-1]["odml_index"] = dec
                    elif c["id"][:2] == "ix" and len(b) >= 24:
                        lpe, sub, typ, n = struct.unpack_from("<HBBI", b)
                        base = struct.unpack_from("<Q", b, 12)[0]
                        ents = [struct.unpack_from("<II", b, 24 + 8 * i) for i in range(min(n, (len(b) - 24) // 8))]
                        bad = sum(1 for off, sz in ents if d[base + off - 8:base + off - 4] != b[8:12])
                        c["decoded"] = {"index_type": "standard index" if typ == 1 else typ, "longs_per_entry": lpe, "index_sub_type": sub,
                                        "entries_in_use": n, "chunk_id": fourcc(b[8:12]), "base_offset": base,
                                        "keyframes": sum(1 for _, sz in ents if not sz & 0x80000000),
                                        "bytes": sum(sz & 0x7FFFFFFF for _, sz in ents), "entries_not_matching_data": bad,
                                        "entries": [{"offset": off, "size": sz & 0x7FFFFFFF, "keyframe": not sz & 0x80000000} for off, sz in ents[:5000]]}
                        c.pop("text", None); c.pop("data", None)
                    elif c["id"] == "idx1":
                        n = len(b) // 16
                        per = {}
                        movi = next((x for x in cs_all if x.get("list_type") == "movi"), None)
                        rel = None
                        ents = [struct.unpack_from("<4sIII", b, 16 * i) for i in range(n)]
                        if ents and movi:
                            rel = ents[0][2] < movi["offset"]  # offsets relative to 'movi' list start
                        for cid, fl, off, sz in ents:
                            k = fourcc(cid)
                            x = per.setdefault(k, {"entries": 0, "keyframes": 0, "bytes": 0})
                            x["entries"] += 1; x["bytes"] += sz; x["keyframes"] += bool(fl & 0x10)
                        bad = 0
                        if movi is not None:
                            base = movi["offset"] + 8 if rel else 0
                            bad = sum(1 for cid, fl, off, sz in ents if d[base + off:base + off + 4] != cid)
                        idx_summary = c["decoded"] = {"entries": n, "offsets_relative_to_movi": rel, "per_chunk_id": per, "entries_not_matching_data": bad,
                                                      "first": [{"id": fourcc(e[0]), "flags": e[1], "offset": e[2], "size": e[3]} for e in ents[:20]]}
                        c.pop("text", None)
                except (struct.error, IndexError) as ex:
                    rep.warn(f"AVI chunk {c['id']!r} at {c['offset']}: decode failed ({ex})")
                if c.get("children"):
                    walk(c["children"], c)

        cs_all = []

        def flat(cs):
            for c in cs:
                cs_all.append(c); flat(c.get("children", []))
        flat(rep.data["chunks"])
        walk(rep.data["chunks"])
        # movi chunk stats per stream
        movi_stats = Counter()
        movi_bytes = Counter()
        for c in cs_all:
            if c.get("list_type") == "movi":
                for ch in c.get("children", []):
                    if ch["id"] == "LIST" and ch.get("list_type") == "rec ":
                        for g in ch.get("children", []):
                            movi_stats[g["id"]] += 1; movi_bytes[g["id"]] += g["length"]
                    else:
                        movi_stats[ch["id"]] += 1; movi_bytes[ch["id"]] += ch["length"]
        for st in streams:
            pre = f"{st['index']:02d}"
            st["chunks_in_movi"] = {k: movi_stats[k] for k in movi_stats if k.startswith(pre)}
            st["bytes_in_movi"] = sum(movi_bytes[k] for k in movi_stats if k.startswith(pre))
            h = st["header"]
            if h.get("duration_s") and h["type"] in ("vids", "auds"):
                st["bitrate"] = round(st["bytes_in_movi"] * 8 / h["duration_s"])
        rep.data = {"avih": avih, "streams": streams, "idx1": idx_summary, "odml": odml, **{k: v for k, v in rep.data.items()}}
        s = dict(rep.summary)
        if avih:
            s.update(width=avih["width"], height=avih["height"], fps=avih["fps"], total_frames=avih["total_frames"])
            if avih["fps"]:
                s["duration_s"] = round(avih["total_frames"] / avih["fps"], 6)
        s["streams"] = [f"{st['header']['type']} {st['header']['handler'].strip() or ''} " + (st.get("format", {}).get("compression") or st.get("format", {}).get("format") or "") for st in streams]
        s["openDML"] = odml is not None or any("odml_index" in st for st in streams)
        if idx_summary:
            s["idx1_entries"] = idx_summary["entries"]
        rep.summary = s
        rep.markdown_sections.insert(0, ("Streams", table([{"index": st["index"], **{k: v for k, v in st["header"].items() if not isinstance(v, list)},
                                                             **{("fmt_" + k): v for k, v in st.get("format", {}).items() if not isinstance(v, (list, dict))},
                                                             "chunks": sum(st["chunks_in_movi"].values()), "bitrate": st.get("bitrate")} for st in streams], opts)))
        return rep


# ------------------------------------------------------------------ Matroska / WebM (EBML)

# id -> (name, type) ; types: m master, u uint, i int, f float, s ascii, 8 utf-8, d date, b binary
EBML_IDS = {
    0x1A45DFA3: ("EBML", "m"), 0x4286: ("EBMLVersion", "u"), 0x42F7: ("EBMLReadVersion", "u"), 0x42F2: ("EBMLMaxIDLength", "u"),
    0x42F3: ("EBMLMaxSizeLength", "u"), 0x4282: ("DocType", "s"), 0x4287: ("DocTypeVersion", "u"), 0x4285: ("DocTypeReadVersion", "u"),
    0xEC: ("Void", "b"), 0xBF: ("CRC-32", "b"),
    0x18538067: ("Segment", "m"), 0x114D9B74: ("SeekHead", "m"), 0x4DBB: ("Seek", "m"), 0x53AB: ("SeekID", "b"), 0x53AC: ("SeekPosition", "u"),
    0x1549A966: ("Info", "m"), 0x73A4: ("SegmentUUID", "b"), 0x7384: ("SegmentFilename", "8"), 0x2AD7B1: ("TimestampScale", "u"),
    0x4489: ("Duration", "f"), 0x4461: ("DateUTC", "d"), 0x7BA9: ("Title", "8"), 0x4D80: ("MuxingApp", "8"), 0x5741: ("WritingApp", "8"),
    0x1F43B675: ("Cluster", "m"), 0xE7: ("Timestamp", "u"), 0xA7: ("Position", "u"), 0xAB: ("PrevSize", "u"), 0xA3: ("SimpleBlock", "b"),
    0xA0: ("BlockGroup", "m"), 0xA1: ("Block", "b"), 0x9B: ("BlockDuration", "u"), 0xFB: ("ReferenceBlock", "i"), 0x75A2: ("DiscardPadding", "i"),
    0x75A1: ("BlockAdditions", "m"),
    0x1654AE6B: ("Tracks", "m"), 0xAE: ("TrackEntry", "m"), 0xD7: ("TrackNumber", "u"), 0x73C5: ("TrackUID", "u"), 0x83: ("TrackType", "u"),
    0xB9: ("FlagEnabled", "u"), 0x88: ("FlagDefault", "u"), 0x55AA: ("FlagForced", "u"), 0x9C: ("FlagLacing", "u"), 0x23E383: ("DefaultDuration", "u"),
    0x536E: ("Name", "8"), 0x22B59C: ("Language", "s"), 0x22B59D: ("LanguageBCP47", "s"), 0x86: ("CodecID", "s"), 0x63A2: ("CodecPrivate", "b"),
    0x258688: ("CodecName", "8"), 0x56AA: ("CodecDelay", "u"), 0x56BB: ("SeekPreRoll", "u"), 0x23314F: ("TrackTimestampScale", "f"),
    0xE0: ("Video", "m"), 0x9A: ("FlagInterlaced", "u"), 0xB0: ("PixelWidth", "u"), 0xBA: ("PixelHeight", "u"), 0x54B0: ("DisplayWidth", "u"),
    0x54BA: ("DisplayHeight", "u"), 0x54B2: ("DisplayUnit", "u"), 0x53C0: ("AlphaMode", "u"), 0x55B0: ("Colour", "m"), 0x2383E3: ("FrameRate", "f"),
    0xE1: ("Audio", "m"), 0xB5: ("SamplingFrequency", "f"), 0x78B5: ("OutputSamplingFrequency", "f"), 0x9F: ("Channels", "u"), 0x6264: ("BitDepth", "u"),
    0x6D80: ("ContentEncodings", "m"), 0x6240: ("ContentEncoding", "m"),
    0x1C53BB6B: ("Cues", "m"), 0xBB: ("CuePoint", "m"), 0xB3: ("CueTime", "u"), 0xB7: ("CueTrackPositions", "m"), 0xF7: ("CueTrack", "u"),
    0xF1: ("CueClusterPosition", "u"), 0xF0: ("CueRelativePosition", "u"), 0xB2: ("CueDuration", "u"), 0x5378: ("CueBlockNumber", "u"),
    0x1254C367: ("Tags", "m"), 0x7373: ("Tag", "m"), 0x63C0: ("Targets", "m"), 0x68CA: ("TargetTypeValue", "u"), 0x63CA: ("TargetType", "s"),
    0x63C5: ("TagTrackUID", "u"), 0x67C8: ("SimpleTag", "m"), 0x45A3: ("TagName", "8"), 0x447A: ("TagLanguage", "s"), 0x4484: ("TagDefault", "u"),
    0x4487: ("TagString", "8"), 0x4485: ("TagBinary", "b"),
    0x1941A469: ("Attachments", "m"), 0x61A7: ("AttachedFile", "m"), 0x467E: ("FileDescription", "8"), 0x466E: ("FileName", "8"),
    0x4660: ("FileMediaType", "s"), 0x465C: ("FileData", "b"), 0x46AE: ("FileUID", "u"),
    0x1043A770: ("Chapters", "m"), 0x45B9: ("EditionEntry", "m"), 0xB6: ("ChapterAtom", "m"), 0x73C4: ("ChapterUID", "u"), 0x91: ("ChapterTimeStart", "u"),
    0x92: ("ChapterTimeEnd", "u"), 0x80: ("ChapterDisplay", "m"), 0x85: ("ChapString", "8"), 0x437C: ("ChapLanguage", "s"),
}
TRACK_TYPES = {1: "video", 2: "audio", 3: "complex", 0x10: "logo", 0x11: "subtitle", 0x12: "buttons", 0x20: "control", 0x21: "metadata"}


class EbmlError(Exception):
    pass


def vint(b: bytes, p: int, keep_marker: bool = False):
    if p >= len(b):
        raise EbmlError(f"truncated variable-length integer at offset {p}")
    x = b[p]
    if x == 0:
        raise EbmlError(f"invalid variable-length integer (0x00) at offset {p}")
    n = 1
    while not x & (0x80 >> (n - 1)):
        n += 1
    if p + n > len(b):
        raise EbmlError(f"truncated variable-length integer at offset {p}")
    v = x if keep_marker else x & (0xFF >> n)
    for i in range(1, n):
        v = v << 8 | b[p + i]
    unknown = not keep_marker and v == (1 << (7 * n)) - 1
    return v, n, unknown


class Ebml:
    def __init__(self, d: bytes, rep: Report):
        self.d, self.rep = d, rep
        self.blocks = {}
        self.count = 0
        self._ends: dict = {}  # offset of an unknown-size master -> where its walk ended

    def parse(self, start, end, depth=0, parent=""):
        d, out, p = self.d, [], start
        while p < end:
            try:
                eid, idn, _ = vint(d, p, True)
                size, szn, unknown = vint(d, p + idn)
            except EbmlError as ex:
                self.rep.warn(f"{ex} (inside {parent or 'file'}); remaining {end - p} bytes kept raw")
                self.rep.unparsed.append(Blob(d[p:end], p, f"undecodable EBML in {parent or 'file'}"))
                break
            name, typ = EBML_IDS.get(eid, (f"0x{eid:X}", "?"))
            ds = p + idn + szn
            el = {"offset": p, "id": f"0x{eid:X}", "name": name, "size": None if unknown else size, "data_offset": ds}
            if unknown:
                de = end
                el["unknown_size"] = True
            else:
                de = ds + size
                if de > end:
                    self.rep.warn(f"element {name} at offset {p} declares {size} bytes but only {end - ds} remain (truncated)")
                    el["truncated"] = True
                    de = end
            body = d[ds:de] if typ != "m" or depth >= budget.MAX_TREE_DEPTH else b""  # masters: no copy of the whole body
            self.count += 1
            if typ == "m" and depth >= budget.MAX_TREE_DEPTH:
                budget.note(self.rep, "EBML master nesting depth", budget.MAX_TREE_DEPTH, offset=p, kept="element body raw")
                el["data"] = Blob(body, ds, "master element not walked (nesting budget)")
            elif typ == "m":
                el["children"] = self.parse(ds, de, depth + 1, name)
                if unknown and el["children"]:
                    last = el["children"][-1]
                    # an unknown-size last child ends where its own walk ended (not at its data offset:
                    # that re-walked the child's body at this level - quadratic on nested unknown sizes)
                    de = self._ends.get(last["offset"], last["data_offset"] + (last["size"] or 0))
                if unknown:
                    self._ends[p] = de
            elif typ == "u":
                el["value"] = int.from_bytes(body, "big")
            elif typ == "i":
                el["value"] = int.from_bytes(body, "big", signed=True)
            elif typ == "f":
                el["value"] = struct.unpack(">f", body)[0] if len(body) == 4 else struct.unpack(">d", body)[0] if len(body) == 8 else None
            elif typ == "s":
                el["value"] = body.split(b"\0")[0].decode("latin-1")
            elif typ == "8":
                el["value"] = body.split(b"\0")[0].decode("utf-8", "replace")
            elif typ == "d" and len(body) == 8:
                import datetime
                ns = int.from_bytes(body, "big", signed=True)
                el["value"] = (datetime.datetime(2001, 1, 1) + datetime.timedelta(microseconds=ns // 1000)).isoformat() + "Z"
            elif name in ("SimpleBlock", "Block"):
                try:
                    tn, n, _ = vint(body, 0)
                    tc = struct.unpack_from(">h", body, n)[0]
                    fl = body[n + 2]
                    el["block"] = {"track": tn, "timestamp": tc, "keyframe": bool(fl & 0x80) if name == "SimpleBlock" else None,
                                   "lacing": ["none", "Xiph", "fixed", "EBML"][fl >> 1 & 3], "invisible": bool(fl & 8), "discardable": bool(fl & 1)}
                    el["payload"] = {"offset": ds + n + 3, "size": len(body) - n - 3}
                    st = self.blocks.setdefault(tn, {"blocks": 0, "keyframes": 0, "bytes": 0, "first_ts": None, "last_ts": None})
                    st["blocks"] += 1; st["bytes"] += len(body) - n - 3; st["keyframes"] += bool(fl & 0x80) and name == "SimpleBlock"
                    el["_rel_ts"] = tc
                except (EbmlError, struct.error, IndexError) as ex:
                    self.rep.warn(f"{name} at offset {p}: header undecodable ({ex})")
                    el["data"] = Blob(body, ds)
            elif name == "Void":
                el["zero_bytes" if not any(body) else "data"] = len(body) if not any(body) else Blob(body, ds)
            else:
                el["data"] = Blob(body, ds)
            out.append(el)
            p = de
        return out


def _ebml_find(els, name):
    return [e for e in els if e["name"] == name]


def _ebml_dict(el):
    out = {}
    for c in el.get("children", []):
        if "value" in c:
            out.setdefault(c["name"], c["value"])
        elif "children" in c:
            out.setdefault(c["name"], _ebml_dict(c))
        elif isinstance(c.get("data"), Blob):
            out.setdefault(c["name"], c["data"])
    return out


@register
class MatroskaConverter:
    id = "matroska"
    name = "Matroska / WebM (EBML)"
    extensions = (".mkv", ".webm", ".mka", ".mks", ".mk3d")
    description = "EBML element tree with known IDs; EBML header, Info, Tracks, Tags, Cues summary, per-track block/keyframe stats."

    def sniff(self, head, path):
        return 0.95 if head[:4] == b"\x1a\x45\xdf\xa3" else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        e = Ebml(data, rep)
        tree = e.parse(0, len(data))
        hdr = _ebml_dict(_ebml_find(tree, "EBML")[0]) if _ebml_find(tree, "EBML") else {}
        seg = (_ebml_find(tree, "Segment") or [{}])[0]
        sk = seg.get("children", [])
        info = _ebml_dict(_ebml_find(sk, "Info")[0]) if _ebml_find(sk, "Info") else {}
        tsscale = info.get("TimestampScale", 1000000)
        tracks = []
        for tr in _ebml_find(sk, "Tracks"):
            for te in _ebml_find(tr.get("children", []), "TrackEntry"):
                t = _ebml_dict(te)
                t["TrackTypeName"] = TRACK_TYPES.get(t.get("TrackType"), t.get("TrackType"))
                if isinstance(t.get("CodecPrivate"), Blob):
                    cp = t["CodecPrivate"].data
                    t["CodecPrivate"] = {"length": len(cp), "hex": cp[:256].hex()}
                    if t.get("CodecID") == "V_MPEG4/ISO/AVC" and cp:
                        try:
                            t["avcC"] = decode_avcc(cp)
                        except (IndexError, struct.error):
                            pass
                if t.get("DefaultDuration"):
                    t["fps"] = round(1e9 / t["DefaultDuration"], 3)
                tracks.append(t)
        tags = []
        for tg in _ebml_find(sk, "Tags"):
            for tag in _ebml_find(tg.get("children", []), "Tag"):
                tgt = _ebml_dict(_ebml_find(tag["children"], "Targets")[0]) if _ebml_find(tag["children"], "Targets") else {}
                for st in _ebml_find(tag["children"], "SimpleTag"):
                    sd = _ebml_dict(st)
                    tags.append({"name": sd.get("TagName"), "value": sd.get("TagString", sd.get("TagBinary")), **({"targets": tgt} if tgt else {})})
        cues = []
        for cs in _ebml_find(sk, "Cues"):
            for cp in _ebml_find(cs.get("children", []), "CuePoint"):
                dct = _ebml_dict(cp)
                ctp = dct.get("CueTrackPositions", {})
                cues.append({"time": dct.get("CueTime"), "track": ctp.get("CueTrack"), "cluster_position": ctp.get("CueClusterPosition")})
        clusters = _ebml_find(sk, "Cluster")
        for cl in clusters:
            base = next((c["value"] for c in cl.get("children", []) if c["name"] == "Timestamp"), 0)
            stack = list(cl.get("children", []))
            while stack:
                c = stack.pop(0)
                if "_rel_ts" in c:
                    ts = base + c.pop("_rel_ts")
                    st = e.blocks[c["block"]["track"]]
                    st["first_ts"] = ts if st["first_ts"] is None else min(st["first_ts"], ts)
                    st["last_ts"] = ts if st["last_ts"] is None else max(st["last_ts"], ts)
                stack.extend(c.get("children", []))
        for tn, st in e.blocks.items():
            st["first_s"] = round(st["first_ts"] * tsscale / 1e9, 6) if st["first_ts"] is not None else None
            st["last_s"] = round(st["last_ts"] * tsscale / 1e9, 6) if st["last_ts"] is not None else None
        dur = info.get("Duration")
        rep.data = {"ebml_header": hdr, "info": info, "duration_s": round(dur * tsscale / 1e9, 6) if dur else None, "tracks": tracks, "tags": tags,
                    "cues": {"count": len(cues), "points": cues[:5000]}, "clusters": len(clusters), "block_stats": e.blocks,
                    "element_count": e.count, "elements": tree}
        s = {"doctype": hdr.get("DocType"), "duration_s": rep.data["duration_s"], "clusters": len(clusters), "cue_points": len(cues)}
        if info.get("Title"):
            s["title"] = info["Title"]
        s["tracks"] = [", ".join(str(x) for x in (t["TrackTypeName"], t.get("CodecID"),
                                                   f"{t['Video'].get('PixelWidth')}x{t['Video'].get('PixelHeight')}" if isinstance(t.get("Video"), dict) else None,
                                                   f"{t['Audio'].get('SamplingFrequency')} Hz {t['Audio'].get('Channels', 1)} ch" if isinstance(t.get("Audio"), dict) else None) if x) for t in tracks]
        rep.summary = s
        rep.markdown_sections.append(("Tracks", table([{k: v for k, v in t.items() if not isinstance(v, (dict, list, Blob))} for t in tracks], opts)))
        if tags:
            rep.markdown_sections.append(("Tags", table([{"name": t["name"], "value": t["value"]} for t in tags], opts)))
        rep.markdown_sections.append(("Block stats", table([{"track": k, **v} for k, v in e.blocks.items()], opts)))

        def rows(els, dep=0):
            for el in els:
                if el["name"] in ("SimpleBlock", "Block") and dep > 1:
                    continue
                v = el.get("value", "")
                yield {"offset": el["offset"], "element": "  " * dep + el["name"], "size": el["size"], "value": str(v)[:120] + (" TRUNCATED" if el.get("truncated") else "")}
                yield from rows(el.get("children", []), dep + 1)
        rep.markdown_sections.append(("Element tree (blocks omitted)", table(list(rows(tree))[:5000], opts)))
        rep._md_skip_full = True
        return rep
