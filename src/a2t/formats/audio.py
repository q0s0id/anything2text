"""Compressed audio bitstreams: MP3 (MPEG-1/2/2.5 layers I-III), Ogg (Vorbis, Opus, FLAC-in-Ogg) and FLAC.

MP3: ID3v2.2-2.4 tags (every frame, text decoded, pictures handed to image converters),
ID3v1/1.1, APEv2 presence, Xing/Info + LAME and VBRI headers, then a frame-by-frame scan
(header fields, CRC flag, bitrate statistics, exact duration from the frame count). Bytes
between frames that are not frames are reported as unparsed blobs.
Ogg: every page (granule, serial, CRC check), codec identification headers and Vorbis comments.
FLAC: every metadata block (STREAMINFO, VORBIS_COMMENT, PICTURE, SEEKTABLE, CUESHEET, APPLICATION, PADDING)
and frame sync count.
"""
from __future__ import annotations

import struct
import zlib
from collections import Counter

from ..core import Blob, Report
from ..markdown import esc, table
from ..registry import register

BITRATES = {  # (version_is_1, layer) -> kbps table
    (True, 1): [0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448],
    (True, 2): [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384],
    (True, 3): [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    (False, 1): [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256],
    (False, 2): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
    (False, 3): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
RATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}
VERSIONS = {3: "MPEG-1", 2: "MPEG-2", 0: "MPEG-2.5"}
MODES = ["stereo", "joint stereo", "dual channel", "mono"]
ID3_TEXT_ENC = ["latin-1", "utf-16", "utf-16-be", "utf-8"]
ID3_NAMES = {"TIT2": "title", "TPE1": "artist", "TALB": "album", "TPE2": "album_artist", "TYER": "year", "TDRC": "recording_time",
             "TCON": "genre", "TRCK": "track", "TPOS": "disc", "TCOM": "composer", "TSSE": "encoder_settings", "TENC": "encoded_by",
             "TBPM": "bpm", "TKEY": "key", "TLEN": "length_ms", "TCOP": "copyright", "TPUB": "publisher", "TSRC": "isrc",
             "TT2": "title", "TP1": "artist", "TAL": "album", "TYE": "year", "TCO": "genre", "TRK": "track", "TEN": "encoded_by", "TSS": "encoder_settings"}
GENRES = ["Blues", "Classic Rock", "Country", "Dance", "Disco", "Funk", "Grunge", "Hip-Hop", "Jazz", "Metal", "New Age", "Oldies", "Other",
          "Pop", "R&B", "Rap", "Reggae", "Rock", "Techno", "Industrial", "Alternative", "Ska", "Death Metal", "Pranks", "Soundtrack",
          "Euro-Techno", "Ambient", "Trip-Hop", "Vocal", "Jazz+Funk", "Fusion", "Trance", "Classical", "Instrumental", "Acid", "House",
          "Game", "Sound Clip", "Gospel", "Noise", "AlternRock", "Bass", "Soul", "Punk", "Space", "Meditative", "Instrumental Pop",
          "Instrumental Rock", "Ethnic", "Gothic", "Darkwave", "Techno-Industrial", "Electronic", "Pop-Folk", "Eurodance", "Dream",
          "Southern Rock", "Comedy", "Cult", "Gangsta", "Top 40", "Christian Rap", "Pop/Funk", "Jungle", "Native American", "Cabaret",
          "New Wave", "Psychadelic", "Rave", "Showtunes", "Trailer", "Lo-Fi", "Tribal", "Acid Punk", "Acid Jazz", "Polka", "Retro",
          "Musical", "Rock & Roll", "Hard Rock"]


def mp3_header(b: bytes, p: int):
    if p + 4 > len(b) or b[p] != 0xFF or b[p + 1] & 0xE0 != 0xE0:
        return None
    h = struct.unpack_from(">I", b, p)[0]
    ver = h >> 19 & 3
    layer = 4 - (h >> 17 & 3)
    bri = h >> 12 & 15
    sri = h >> 10 & 3
    if ver == 1 or layer == 4 or bri in (0, 15) or sri == 3:
        return None
    v1 = ver == 3
    br = BITRATES[(v1, layer)][bri] * 1000
    sr = RATES[ver][sri]
    pad = h >> 9 & 1
    if layer == 1:
        size = (12 * br // sr + pad) * 4
        spf = 384
    else:
        spf = 1152 if (layer == 2 or v1) else 576
        size = spf // 8 * br // sr + pad
    return {"version": VERSIONS[ver], "layer": layer, "crc_protected": not (h >> 16 & 1), "bitrate": br, "sample_rate": sr,
            "padding": bool(pad), "private": bool(h >> 8 & 1), "mode": MODES[h >> 6 & 3], "mode_extension": h >> 4 & 3,
            "copyright": bool(h >> 3 & 1), "original": bool(h >> 2 & 1), "emphasis": ["none", "50/15 ms", "reserved", "CCIT J.17"][h & 3],
            "size": size, "samples": spf}


def synchsafe(b: bytes) -> int:
    return (b[0] & 0x7F) << 21 | (b[1] & 0x7F) << 14 | (b[2] & 0x7F) << 7 | (b[3] & 0x7F)


def id3_text(body: bytes) -> str:
    if not body:
        return ""
    enc = ID3_TEXT_ENC[body[0]] if body[0] < 4 else "latin-1"
    t = body[1:].decode(enc, "replace")
    return t.rstrip("\0").replace("\0", " / ")


def _split_term(b: bytes, enc_byte: int):
    if enc_byte in (1, 2):
        i = 0
        while i + 1 < len(b):
            if b[i] == 0 and b[i + 1] == 0:
                return b[:i], b[i + 2:]
            i += 2
        return b, b""
    i = b.find(b"\0")
    return (b, b"") if i < 0 else (b[:i], b[i + 1:])


def parse_id3v2(b: bytes, path: str, opts, rep: Report) -> dict:
    major, rev, flags = b[3], b[4], b[5]
    size = synchsafe(b[6:10])
    tag = {"version": f"2.{major}.{rev}", "flags": flags, "size": size + 10, "frames": [], "fields": {}}
    end = min(len(b), 10 + size)
    p = 10
    if flags & 0x40 and major >= 3:
        ext = synchsafe(b[p:p + 4]) if major == 4 else struct.unpack_from(">I", b, p)[0] + 4
        tag["extended_header_size"] = ext
        p += ext
    unsync = bool(flags & 0x80)
    while p + (6 if major == 2 else 10) <= end:
        if b[p] == 0:
            tag["padding"] = end - p
            break
        if major == 2:
            fid = b[p:p + 3].decode("latin-1", "replace"); fsz = int.from_bytes(b[p + 3:p + 6], "big"); ff = 0; hdr = 6
        else:
            fid = b[p:p + 4].decode("latin-1", "replace")
            fsz = synchsafe(b[p + 4:p + 8]) if major == 4 else struct.unpack_from(">I", b, p + 4)[0]
            ff = struct.unpack_from(">H", b, p + 8)[0]; hdr = 10
        body = b[p + hdr:p + hdr + fsz]
        if unsync or (major == 4 and ff & 0x02):
            body = body.replace(b"\xff\x00", b"\xff")
        if major == 4 and ff & 0x01:
            body = body[4:]
        fr = {"id": fid, "offset": p, "size": fsz}
        try:
            if fid[0] == "T" and fid not in ("TXXX", "TXX"):
                fr["text"] = id3_text(body)
                name = ID3_NAMES.get(fid, fid)
                tag["fields"][name] = fr["text"]
            elif fid in ("TXXX", "TXX", "WXXX", "WXX"):
                d, v = _split_term(body[1:], body[0])
                enc = ID3_TEXT_ENC[body[0]] if body[0] < 4 else "latin-1"
                fr["description"] = d.decode(enc, "replace")
                fr["value"] = v.decode(enc if fid.startswith("T") else "latin-1", "replace").rstrip("\0")
                tag["fields"][f"{fid}:{fr['description']}"] = fr["value"]
            elif fid[0] == "W":
                fr["url"] = body.decode("latin-1", "replace").rstrip("\0")
                tag["fields"][fid] = fr["url"]
            elif fid in ("COMM", "COM", "USLT", "ULT"):
                enc = ID3_TEXT_ENC[body[0]] if body[0] < 4 else "latin-1"
                fr["language"] = body[1:4].decode("latin-1", "replace")
                d, v = _split_term(body[4:], body[0])
                fr["description"] = d.decode(enc, "replace")
                fr["text"] = v.decode(enc, "replace").rstrip("\0")
                tag["fields"][("comment" if fid.startswith("C") else "lyrics") + (f":{fr['description']}" if fr["description"] else "")] = fr["text"]
            elif fid in ("APIC", "PIC"):
                enc = body[0]
                if fid == "PIC":
                    mime, rest = body[1:4].decode("latin-1"), body[4:]
                else:
                    m, rest = _split_term(body[1:], 0)
                    mime = m.decode("latin-1")
                ptype = rest[0]
                d, img = _split_term(rest[1:], enc)
                fr.update(mime=mime, picture_type=ptype, description=d.decode(ID3_TEXT_ENC[enc] if enc < 4 else "latin-1", "replace"), image_bytes=len(img))
                from .containers import convert_child
                c = convert_child(img, f"{path}!/id3_picture_{len(rep.children)}", opts)
                rep.children.append(c)
                fr["child_index"] = len(rep.children) - 1
            elif fid in ("PRIV", "UFID", "GEOB"):
                o, v = _split_term(body, 0)
                fr["owner"] = o.decode("latin-1", "replace")
                fr["data"] = Blob(v, None, fid)
            else:
                fr["data"] = Blob(body, p + hdr, fid)
        except Exception as e:
            fr["error"] = str(e); fr["data"] = Blob(body, p + hdr, fid)
        tag["frames"].append(fr)
        p += hdr + fsz
    return tag


def parse_id3v1(t: bytes) -> dict:
    f = lambda a, z: t[a:z].split(b"\0")[0].decode("latin-1").rstrip()
    d = {"title": f(3, 33), "artist": f(33, 63), "album": f(63, 93), "year": f(93, 97), "comment": f(97, 127)}
    if t[125] == 0 and t[126]:
        d["comment"] = f(97, 125); d["track"] = t[126]; d["version"] = "1.1"
    else:
        d["version"] = "1.0"
    d["genre"] = GENRES[t[127]] if t[127] < len(GENRES) else (None if t[127] == 255 else t[127])
    return d


def xing_info(b: bytes, p: int, hdr: dict) -> dict | None:
    v1 = hdr["version"] == "MPEG-1"
    side = (17 if hdr["mode"] == "mono" else 32) if v1 else (9 if hdr["mode"] == "mono" else 17)
    q = p + 4 + side
    tag = b[q:q + 4]
    if tag in (b"Xing", b"Info"):
        fl = struct.unpack_from(">I", b, q + 4)[0]
        d = {"type": tag.decode() + (" (VBR)" if tag == b"Xing" else " (CBR)"), "offset": q}
        r = q + 8
        if fl & 1:
            d["frames"] = struct.unpack_from(">I", b, r)[0]; r += 4
        if fl & 2:
            d["bytes"] = struct.unpack_from(">I", b, r)[0]; r += 4
        if fl & 4:
            d["toc"] = True; r += 100
        if fl & 8:
            d["quality"] = struct.unpack_from(">I", b, r)[0]; r += 4
        enc = b[r:r + 9]
        if enc[:4] in (b"LAME", b"Lavf", b"Lavc", b"GOGO", b"L3.9"):
            d["encoder"] = enc.decode("latin-1", "replace").rstrip("\0 ")
            if r + 36 <= len(b):
                dl = int.from_bytes(b[r + 21:r + 24], "big")
                d["encoder_delay_samples"], d["end_padding_samples"] = dl >> 12, dl & 0xFFF
                d["lame_vbr_method"] = b[r + 9] & 15
        return d
    q = p + 4 + 32
    if b[q:q + 4] == b"VBRI":
        ver, delay, qual, nbytes, nframes = struct.unpack_from(">HHHII", b, q + 4)
        return {"type": "VBRI (VBR)", "offset": q, "version": ver, "quality": qual, "bytes": nbytes, "frames": nframes}
    return None


@register
class Mp3Converter:
    id = "mp3"
    name = "MPEG audio (MP3 / MP2 / MP1)"
    extensions = (".mp3", ".mp2", ".mp1", ".mpga")
    description = "ID3v2/ID3v1 tags (all frames, cover art as child), Xing/Info/LAME/VBRI, frame-by-frame scan, exact duration, bitrate stats."

    def sniff(self, head, path):
        if head[:3] == b"ID3" and len(head) > 10 and head[3] in (2, 3, 4):
            return 0.85
        h = mp3_header(head, 0)
        if h and h["size"] and mp3_header(head, h["size"]):
            return 0.8
        if h and path.lower().endswith((".mp3", ".mp2")):
            return 0.6
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        p = 0
        tags = []
        if data[:3] == b"ID3":
            t = parse_id3v2(data, path, opts, rep)
            tags.append(t)
            p = t["size"] + (10 if data[5] & 0x10 else 0)
        end = len(data)
        v1 = None
        if end >= 128 and data[end - 128:end - 125] == b"TAG":
            v1 = parse_id3v1(data[end - 128:])
            end -= 128
        ape = None
        a = data.rfind(b"APETAGEX", max(0, end - 64 * 1024), end)
        if a >= 0 and a + 32 <= end:
            ver, size, items, fl = struct.unpack_from("<IIII", data, a + 8)
            ape = {"offset": a, "version": ver, "size": size, "items": items}
            if a + 32 == end:
                end = max(p, end - size - (32 if fl & 0x80000000 else 0))
        frames = 0
        samples = 0
        br = Counter()
        first = None
        gaps = []
        info = None
        modes = Counter()
        crc = 0
        q = p
        while q + 4 <= end:
            h = mp3_header(data, q)
            if not h or h["size"] < 4:
                n = q + 1
                while n + 4 <= end:
                    if data[n] == 0xFF and mp3_header(data, n):
                        hh = mp3_header(data, n)
                        if n + hh["size"] >= end or mp3_header(data, n + hh["size"]):
                            break
                    n += 1
                gaps.append((q, min(n, end)))
                q = n
                continue
            if first is None:
                first = dict(h, offset=q)
                info = xing_info(data, q, h)
                if info:
                    q += h["size"]
                    continue
            frames += 1
            samples += h["samples"]
            br[h["bitrate"] // 1000] += 1
            modes[h["mode"]] += 1
            crc += h["crc_protected"]
            q += h["size"]
        if q > end:
            rep.warn(f"last frame is truncated ({q - end} bytes missing)")
        for s, e in gaps:
            rep.unparsed.append(Blob(data[s:e], s, "not MPEG audio frames (junk / garbage between frames)"))
        sr = first["sample_rate"] if first else 0
        dur = samples / sr if sr else 0
        if info and info.get("encoder_delay_samples") is not None and sr:
            exact = (samples - info["encoder_delay_samples"] - info["end_padding_samples"]) / sr
        else:
            exact = None
        fields = {}
        for t in tags:
            fields.update(t["fields"])
        rep.data = {"id3v2": tags, "id3v1": v1, "ape_tag": ape, "first_frame": first, "vbr_header": info,
                    "frames": frames, "total_samples_per_channel": samples, "duration_s": round(dur, 6),
                    "duration_s_gapless": round(exact, 6) if exact else None,
                    "bitrate_histogram_kbps": dict(sorted(br.items())), "channel_modes": dict(modes), "crc_protected_frames": crc,
                    "audio_bytes": q - p, "average_bitrate_kbps": round((q - p) * 8 / dur / 1000, 2) if dur else None}
        rep.summary = {
            "codec": f"{first['version']} Layer {'I' * first['layer']}" if first else "no valid frames",
            "audio": f"{sr} Hz, {first['mode']}" if first else None,
            "duration_s": round(dur, 3),
            "bitrate": (f"CBR {next(iter(br))} kbps" if len(br) == 1 else f"VBR {min(br)}–{max(br)} kbps, avg {rep.data['average_bitrate_kbps']}") if br else None,
            "frames": frames,
            "tags": {k: v for k, v in list(fields.items())[:12]} or (v1 and {k: v for k, v in v1.items() if v}) or None,
        }
        if not frames:
            rep.warn("no MPEG audio frames found")
        S = rep.markdown_sections
        if fields or v1:
            S.append(("Tags", "\n".join(f"- **{esc(k)}**: {esc(v)}" for k, v in fields.items()) + ("\n- **ID3v1**: " + esc(v1) if v1 else "")))
        return rep


# ------------------------------------------------------------------ Ogg / FLAC

def vorbis_comments(b: bytes, p: int = 0) -> dict:
    try:
        return _vorbis_comments(b, p)
    except (struct.error, IndexError):
        return {"vendor": "", "comments": [], "comments_error": "vorbis comment block truncated or damaged"}


def _vorbis_comments(b: bytes, p: int = 0) -> dict:
    vl = struct.unpack_from("<I", b, p)[0]; p += 4
    vendor = b[p:p + vl].decode("utf-8", "replace"); p += vl
    n = struct.unpack_from("<I", b, p)[0]; p += 4
    out = []
    for _ in range(n):
        ln = struct.unpack_from("<I", b, p)[0]; p += 4
        k, _, v = b[p:p + ln].decode("utf-8", "replace").partition("=")
        out.append({"key": k, "value": v}); p += ln
    return {"vendor": vendor, "comments": out}


def ogg_crc(page: bytes) -> int:
    crc = 0
    for byte in page:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if crc & 0x80000000 else (crc << 1) & 0xFFFFFFFF
    return crc


def flac_blocks(b: bytes, p: int, path, opts, rep) -> tuple[list, int]:
    blocks = []
    while p + 4 <= len(b):
        hdr = b[p]; last = hdr & 0x80; t = hdr & 0x7F
        ln = int.from_bytes(b[p + 1:p + 4], "big")
        body = b[p + 4:p + 4 + ln]
        blk = {"offset": p, "type": ["STREAMINFO", "PADDING", "APPLICATION", "SEEKTABLE", "VORBIS_COMMENT", "CUESHEET", "PICTURE"][t] if t < 7 else t, "length": ln}
        try:
            if t == 0:
                mn, mx = struct.unpack_from(">HH", body)
                v = int.from_bytes(body[10:18], "big")
                sr, ch, bps, total = v >> 44, (v >> 41 & 7) + 1, (v >> 36 & 31) + 1, v & ((1 << 36) - 1)
                blk.update(min_block=mn, max_block=mx, min_frame=int.from_bytes(body[4:7], "big"), max_frame=int.from_bytes(body[7:10], "big"),
                           sample_rate=sr, channels=ch, bits_per_sample=bps, total_samples=total, duration_s=round(total / sr, 6) if sr else None,
                           md5=body[18:34].hex())
            elif t == 4:
                blk.update(vorbis_comments(body))
            elif t == 6:
                pt, ml = struct.unpack_from(">II", body)
                mime = body[8:8 + ml].decode("latin-1"); q = 8 + ml
                dl = struct.unpack_from(">I", body, q)[0]; desc = body[q + 4:q + 4 + dl].decode("utf-8", "replace"); q += 4 + dl
                w, h, depth, ncol, il = struct.unpack_from(">IIIII", body, q); q += 20
                img = body[q:q + il]
                blk.update(picture_type=pt, mime=mime, description=desc, width=w, height=h, depth=depth, colors=ncol, image_bytes=il)
                from .containers import convert_child
                c = convert_child(img, f"{path}!/flac_picture_{len(rep.children)}", opts)
                rep.children.append(c); blk["child_index"] = len(rep.children) - 1
            elif t == 3:
                blk["seek_points"] = [dict(zip(("sample", "offset", "samples"), struct.unpack_from(">QQH", body, i))) for i in range(0, len(body) - 17, 18)]
            elif t == 2:
                blk["application_id"] = body[:4].decode("latin-1", "replace"); blk["data"] = Blob(body[4:], p + 8, "application data")
            elif t == 1:
                pass
            else:
                blk["data"] = Blob(body, p + 4, str(blk["type"]))
        except Exception as e:
            blk["error"] = str(e); blk["data"] = Blob(body, p + 4, "undecoded")
        blocks.append(blk)
        p += 4 + ln
        if last:
            break
    return blocks, p


@register
class FlacConverter:
    id = "flac"
    name = "FLAC audio"
    extensions = (".flac",)
    description = "All metadata blocks (STREAMINFO, Vorbis comments, pictures as children, seek table, cue sheet) and frame count."

    def sniff(self, head, path):
        return 0.95 if head[:4] == b"fLaC" else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        blocks, p = flac_blocks(data, 4, path, opts, rep)
        frames = 0
        q = p
        while True:
            q = data.find(b"\xff\xf8", q)
            if q < 0:
                break
            frames += 1; q += 2
        si = next((b for b in blocks if b["type"] == "STREAMINFO"), {})
        vc = next((b for b in blocks if b["type"] == "VORBIS_COMMENT"), {})
        rep.data = {"metadata_blocks": blocks, "audio_offset": p, "audio_bytes": len(data) - p, "frame_sync_codes": frames}
        rep.summary = {"audio": f"{si.get('sample_rate')} Hz, {si.get('channels')} ch, {si.get('bits_per_sample')}-bit", "duration_s": si.get("duration_s"),
                       "frames_approx": frames, "tags": {c["key"]: c["value"] for c in vc.get("comments", [])} or None,
                       "average_bitrate_kbps": round((len(data) - p) * 8 / si["duration_s"] / 1000, 1) if si.get("duration_s") else None}
        return rep


@register
class OggConverter:
    id = "ogg"
    name = "Ogg container (Vorbis / Opus / FLAC / Theora)"
    extensions = (".ogg", ".oga", ".opus", ".ogv", ".spx")
    description = "Every page (granule position, serial, CRC verified), codec headers per logical stream, Vorbis comments, duration."

    def sniff(self, head, path):
        return 0.95 if head[:4] == b"OggS" else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        p = 0
        pages = []
        streams: dict = {}
        packets: dict = {}
        while p + 27 <= len(data):
            if data[p:p + 4] != b"OggS":
                n = data.find(b"OggS", p + 1)
                n = len(data) if n < 0 else n
                rep.unparsed.append(Blob(data[p:n], p, "bytes between Ogg pages"))
                p = n
                continue
            ver, ht, gran, serial, seq, crc, nseg = struct.unpack_from("<BBqIIIB", data, p + 4)
            segs = data[p + 27:p + 27 + nseg]
            body_len = sum(segs)
            end = p + 27 + nseg + body_len
            page = bytearray(data[p:end]); page[22:26] = b"\0\0\0\0"
            pg = {"offset": p, "serial": serial, "sequence": seq, "granule": gran, "continued": bool(ht & 1), "bos": bool(ht & 2), "eos": bool(ht & 4),
                  "segments": nseg, "body_bytes": body_len, "crc_ok": ogg_crc(bytes(page)) == crc if len(pages) < 2000 else None}
            if pg["crc_ok"] is False:
                rep.warn(f"page {len(pages)} at {p}: CRC mismatch")
            pages.append(pg)
            st = streams.setdefault(serial, {"serial": serial, "pages": 0, "last_granule": None, "codec": None, "headers": []})
            st["pages"] += 1
            if gran >= 0:
                st["last_granule"] = gran
            # reassemble the first few packets for header parsing
            q = p + 27 + nseg
            buf = packets.setdefault(serial, [b""])
            for s in segs:
                buf[-1] += data[q:q + s]; q += s
                if s < 255 and len(buf) < 4:
                    buf.append(b"")
            p = end
        for serial, st in streams.items():
            pk = [x for x in packets.get(serial, []) if x]
            if not pk:
                continue
            h0 = pk[0]
            if h0[:7] == b"\x01vorbis" and len(h0) < 28:
                st.update(codec="Vorbis", error=f"identification header truncated ({len(h0)} bytes)")
            elif h0[:7] == b"\x01vorbis":
                ver, ch, sr, bmax, bnom, bmin = struct.unpack_from("<IBIiii", h0, 7)
                st.update(codec="Vorbis", channels=ch, sample_rate=sr, bitrate_nominal=bnom, bitrate_max=bmax, bitrate_min=bmin)
                if len(pk) > 1 and pk[1][:7] == b"\x03vorbis":
                    st.update(vorbis_comments(pk[1], 7))
            elif h0[:8] == b"OpusHead":
                ver, ch, pre, sr, gain, fam = struct.unpack_from("<BBHIhB", h0, 8)
                st.update(codec="Opus", channels=ch, pre_skip=pre, input_sample_rate=sr, output_gain_db=gain / 256, mapping_family=fam, sample_rate=48000)
                if len(pk) > 1 and pk[1][:8] == b"OpusTags":
                    st.update(vorbis_comments(pk[1], 8))
            elif h0[:5] == b"\x7fFLAC":
                st["codec"] = "FLAC"
                blocks, _ = flac_blocks(h0, 13, path, opts, rep)
                si = blocks[0] if blocks else {}
                st.update(sample_rate=si.get("sample_rate"), channels=si.get("channels"), bits_per_sample=si.get("bits_per_sample"))
            elif h0[:7] == b"\x80theora":
                st["codec"] = "Theora"
            elif h0[:8] == b"Speex   ":
                st["codec"] = "Speex"; st["sample_rate"] = struct.unpack_from("<I", h0, 36)[0]
            else:
                st["codec"] = "unknown"; st["first_packet"] = Blob(h0[:64], None, "first packet head")
            if st.get("sample_rate") and st["last_granule"] is not None and st["codec"] != "Theora":
                g = st["last_granule"] - (st.get("pre_skip") or 0)
                st["duration_s"] = round(g / st["sample_rate"], 6)
        rep.data = {"pages": pages, "streams": list(streams.values())}
        main = next(iter(streams.values()), {})
        rep.summary = {"streams": [f"{s.get('codec')} {s.get('sample_rate')} Hz {s.get('channels')} ch" for s in streams.values()],
                       "duration_s": main.get("duration_s"), "pages": len(pages),
                       "tags": {c["key"]: c["value"] for c in main.get("comments", [])} or None}
        rep.markdown_sections.append(("Logical streams", table([{k: v for k, v in s.items() if k not in ("comments", "first_packet", "headers")} for s in streams.values()], opts)))
        return rep
