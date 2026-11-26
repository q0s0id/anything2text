"""q0idmation .q0v media container (video frames + audio). `.qvs` is the format's early name.

Layout as written by `q0video::q0v::Q0vWriter` and checked by `parse_layout` in
q0idmation v0.1.0-beta.7 (`q0video/src/q0v.rs`). All integers are little-endian.

  header (80 bytes)
    0  magic "Q0V\\0"            4  u16 version (1 = raw PCM, 2 = adds codecs)
    6  u16 flags (1 video, 2 audio)
    8  u32 width   12 u32 height   16 u32 fps   20 u32 timeline_frames
   24  u32 video_frames (= index entries)
   28  u32 audio_sample_rate        32 u16 audio_channels   34 u16 audio_bits (16)
   36  u32 audio_codec (0 PCM16, 1 deflate PCM16 blocks, 2 original source bitstream)
   40  u64 audio_samples_per_channel
   48  u64 audio_offset   56 u64 index_offset   64 u32 index_entries
   68  u32 header_size (80)   72 u64 reserved
  payload: one PNG per unique video frame (repeated frames share a payload), then audio
  index (24 bytes per frame) at index_offset, ending exactly at end of file:
    u64 pts_ticks (10 000 000 per second), u64 payload offset, u32 length, u32 reserved
  deflate audio = blocks of u32 decoded_len, u32 compressed_len, zlib data (<= 4096 frames each)

The converter re-implements every check of `parse_layout` (reported under `validation`
with the same wording as the Rust errors) but never stops at the first error, so damaged
files still show everything that can be read.
"""
from __future__ import annotations

import hashlib
import struct
import zlib

from .. import budget as _budget
from ..core import Blob, Coverage, Report
from ..imaging import stats_and_preview
from ..markdown import table
from ..registry import register

MAGIC = b"Q0V\0"
HEADER_SIZE = 80
INDEX_ENTRY = 24
TICKS = 10_000_000
CODECS = {0: "PCM16 (raw interleaved s16le)", 1: "deflate PCM16 blocks", 2: "source bitstream (original MP3/Ogg/FLAC)"}
MAX_DECODED_AUDIO = 240 * 1024 * 1024
FIELDS = [("magic", 0, "4s"), ("version", 4, "H"), ("flags", 6, "H"), ("width", 8, "I"), ("height", 12, "I"), ("fps", 16, "I"),
          ("timeline_frames", 20, "I"), ("video_frames", 24, "I"), ("audio_sample_rate", 28, "I"), ("audio_channels", 32, "H"),
          ("audio_bits", 34, "H"), ("audio_codec", 36, "I"), ("audio_samples_per_channel", 40, "Q"), ("audio_offset", 48, "Q"),
          ("index_offset", 56, "Q"), ("index_entries", 64, "I"), ("header_size", 68, "I"), ("reserved", 72, "Q")]


def read_header(b: bytes) -> dict:
    return {n: struct.unpack_from("<" + f, b, o)[0] for n, o, f in FIELDS if o + struct.calcsize(f) <= len(b)}


def _png_ihdr_pixels(png: bytes) -> int:
    """width*height declared by the IHDR chunk (0 if absent), read before any decoding."""
    if len(png) >= 24 and png[12:16] == b"IHDR":
        w, h = struct.unpack_from(">II", png, 16)
        return w * h
    return 0


def png_rgba(png: bytes):
    """Decode a PNG to (w, h, rgba, info). Uses Pillow when present, else the built-in decoder."""
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(png))
        info = {"color": im.mode, "png_width": im.width, "png_height": im.height}
        return im.width, im.height, im.convert("RGBA").tobytes(), info
    except ImportError:
        pass
    from .containers import png_pixels
    pos, idat, ihdr, pal, trns = 8, bytearray(), None, [], None
    while pos + 12 <= len(png):
        ln, typ = struct.unpack_from(">I4s", png, pos)
        body = png[pos + 8:pos + 8 + ln]
        if typ == b"IHDR":
            w, h, bd, ct, _, _, il = struct.unpack(">IIBBBBB", body)
            ihdr = dict(width=w, height=h, bit_depth=bd, color_type=ct)
            if il:
                raise ValueError("interlaced frame PNG")
        elif typ == b"PLTE":
            pal = [tuple(body[i:i + 3]) for i in range(0, len(body) - 2, 3)]
        elif typ == b"tRNS":
            trns = list(body)
        elif typ == b"IDAT":
            idat += body
        pos += 12 + ln
    if ihdr["width"] * ihdr["height"] > _budget.MAX_DECODE_PIXELS:
        raise ValueError("frame over the pixel decode budget")
    raw = _budget.inflate(bytes(idat), 15, strict=True)
    if raw.truncated:
        raise ValueError(f"IDAT inflates beyond the {raw.cap}-byte budget")
    px = png_pixels(ihdr, raw, pal, trns)
    return ihdr["width"], ihdr["height"], px, {"color_type": ihdr["color_type"], "png_width": ihdr["width"], "png_height": ihdr["height"]}


def diff_frames(a: bytes, b: bytes, w: int, h: int) -> dict:
    if a == b:
        return {"changed_pixels": 0}
    changed, x0, y0, x1, y1 = 0, w, h, -1, -1
    for i in range(0, min(len(a), len(b)), 4):
        if a[i:i + 4] != b[i:i + 4]:
            changed += 1
            p = i // 4
            x, y = p % w, p // w
            x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
    return {"changed_pixels": changed, "changed_share": round(changed / max(1, w * h), 4), "changed_bbox": [x0, y0, x1, y1]}


@register
class Q0vConverter:
    id = "q0v"
    name = "q0idmation video/audio (.q0v, early name .qvs)"
    extensions = (".q0v", ".qvs")
    description = "80-byte header, frame index with timestamps and shared payloads, every frame PNG decoded (stats, changes, previews), audio (PCM / deflate blocks / source bitstream) with levels; full q0video validation."

    def sniff(self, head, path):
        if head[:4] == MAGIC:
            return 1.0
        low = path.lower()
        if low.endswith((".q0v", ".qvs")) and head[:3].upper() == b"Q0V":
            return 0.9
        if low.endswith(".q0v"):
            return 0.5
        # a .qvs that is not text is treated as a (damaged) q0v; Qlik text scripts score higher in the qlik converter
        if low.endswith(".qvs") and b"\0" in head[:4096] and head[:2] not in (b"\xff\xfe", b"\xfe\xff"):
            return 0.5
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        cov = Coverage(len(data))
        problems: list[str] = []
        bad = problems.append
        if len(data) < HEADER_SIZE:
            bad("q0v is truncated before its header")
        h = read_header(data)
        cov.mark(0, min(HEADER_SIZE, len(data)), "header")
        if h.get("magic") != MAGIC:
            bad("q0v magic is invalid")
        ver = h.get("version", 0)
        if not 1 <= ver <= 2:
            bad(f"unsupported q0v version {ver}")
        flags = h.get("flags", 0)
        if flags & ~3:
            bad("q0v contains unknown stream flags")
        video, audio = bool(flags & 1), bool(flags & 2)
        fps, tl = h.get("fps", 0), h.get("timeline_frames", 0)
        if not video and not audio:
            bad("q0v must contain video, audio, or both")
        if fps == 0 or tl == 0:
            bad("q0v timeline must have a positive fps and length")
        if video and (h.get("width", 0) == 0 or h.get("height", 0) == 0):
            bad("q0v video dimensions must be positive")
        rate, chans, bits = h.get("audio_sample_rate", 0), h.get("audio_channels", 0), h.get("audio_bits", 0)
        if audio and (rate == 0 or chans == 0):
            bad("q0v audio format must be positive")
        codec = h.get("audio_codec", 0)
        if not ((ver in (1, 2) and codec == 0) or (ver == 2 and codec in (1, 2))):
            bad("unsupported q0v audio codec")
        if audio and bits != 16:
            bad("q0v audio must be signed 16-bit pcm")
        if not audio and (rate or chans or bits or codec):
            bad("q0v has audio metadata without an audio stream")
        if h.get("header_size") != HEADER_SIZE:
            bad("q0v header size is invalid")
        vf, ie = h.get("video_frames", 0), h.get("index_entries", 0)
        if ie != vf:
            bad("q0v video frame count and index count disagree")
        if video and vf != tl:
            bad("q0v video stream does not cover the full timeline")
        if not video and vf:
            bad("q0v has indexed frames without a video stream")
        io_, ao = h.get("index_offset", 0), h.get("audio_offset", 0)
        if io_ < HEADER_SIZE or io_ + ie * INDEX_ENTRY != len(data):
            bad("q0v index bounds or trailing bytes are invalid")
        if h.get("reserved"):
            bad("reserved header field is not zero (the Rust reader ignores it)")
        duration_ticks = tl * TICKS // fps if fps else None
        spc = h.get("audio_samples_per_channel", 0)

        # ---------------- frame index
        frames, payloads = [], {}
        n_index = max(0, min(ie, (len(data) - io_) // INDEX_ENTRY)) if io_ >= HEADER_SIZE else 0
        payload_limit = ao if audio else io_
        for i in range(n_index):
            b = io_ + i * INDEX_ENTRY
            pts, off, ln, res = struct.unpack_from("<QQII", data, b)
            f = {"frame": i, "pts_ticks": pts, "time_s": round(pts / TICKS, 6), "offset": off, "length": ln}
            if res:
                f["reserved"] = res
            if off < HEADER_SIZE or off + ln > payload_limit:
                bad(f"q0v frame payload bounds are invalid (frame {i})")
                f["invalid_bounds"] = True
            if frames and pts < frames[-1]["pts_ticks"]:
                bad(f"q0v frame timestamps are not monotonic (frame {i})")
            expected = i * TICKS // fps if fps else None
            if expected is not None and pts != expected:
                f["expected_pts_ticks"] = expected
            key = (off, ln)
            if key in payloads:
                f["same_payload_as_frame"] = payloads[key]
            else:
                payloads[key] = i
            frames.append(f)
        cov.mark(io_, n_index * INDEX_ENTRY, "frame index") if n_index else None

        # ---------------- decode unique frame payloads
        decoded: dict = {}
        budget = 12_000_000
        uniq = []
        prev_px = None
        previews = []
        n_prev = 6
        prev_targets = {round(k * (len(payloads) - 1) / max(1, n_prev - 1)) for k in range(min(n_prev, len(payloads)))}
        for ui, ((off, ln), fi) in enumerate(sorted(payloads.items(), key=lambda kv: kv[1])):
            if off < HEADER_SIZE or off + ln > len(data):
                continue
            png = data[off:off + ln]
            cov.mark(off, ln, f"frame {fi} PNG")
            u = {"first_frame": fi, "offset": off, "length": ln, "sha256": hashlib.sha256(png).hexdigest()[:16],
                 "used_by_frames": [f["frame"] for f in frames if (f["offset"], f["length"]) == (off, ln)]}
            if png[:8] != b"\x89PNG\r\n\x1a\n":
                u["error"] = "payload is not a PNG"
                u["raw"] = Blob(png, off, f"frame {fi} payload")
                bad(f"frame {fi} payload is not a PNG")
            elif budget > 0 and _png_ihdr_pixels(png) > _budget.MAX_DECODE_PIXELS:
                pxn = _png_ihdr_pixels(png)
                u["note"] = f"frame PNG declares {pxn} pixels (over the {_budget.MAX_DECODE_PIXELS}-pixel decode budget); not decoded (bytes covered by sha256 + offset)"
                _budget.note(rep, "decoded pixels per q0v frame", _budget.MAX_DECODE_PIXELS, frame=fi, pixels=pxn)
            elif budget > 0:
                try:
                    w, hh, px, info = png_rgba(png)
                    budget -= w * hh
                    u.update(info)
                    if video and (w, hh) != (h.get("width"), h.get("height")):
                        u["size_mismatch"] = f"{w}×{hh} vs header {h.get('width')}×{h.get('height')}"
                        rep.warn(f"frame {fi}: PNG is {w}×{hh}, header says {h.get('width')}×{h.get('height')}")
                    st = stats_and_preview(w, hh, px)
                    u["top_colors"] = st.get("top_colors")
                    u["transparent_share"] = st.get("transparent_share")
                    u["opaque_png"] = info.get("color") in ("RGB", "L", "P") or info.get("color_type") in (0, 2)
                    if prev_px is not None:
                        u["change_vs_previous_unique"] = diff_frames(prev_px, px, w, hh)
                    prev_px = px
                    decoded[fi] = True
                    if ui in prev_targets:
                        previews.append((fi, st.get("ascii_preview")))
                except Exception as e:
                    u["error"] = f"{type(e).__name__}: {e}"
                    u["raw"] = Blob(png, off, f"frame {fi} PNG (undecoded)")
                    rep.warn(f"frame {fi}: could not decode PNG: {u['error']}")
            else:
                u["note"] = "pixel budget exhausted; payload not decoded (bytes still covered by sha256 + offset)"
                _budget.note(rep, "decoded pixels per q0v file", 12_000_000, kept="remaining frame payloads: offset, length, sha256")
            uniq.append(u)

        # ---------------- audio
        aud = None
        if audio:
            pcm_len = spc * chans * 2
            alen = io_ - ao if HEADER_SIZE <= ao <= io_ else None
            if alen is None:
                bad("q0v audio payload bounds are invalid")
            aud = {"codec": codec, "codec_name": CODECS.get(codec, codec), "sample_rate": rate, "channels": chans, "bits": bits,
                   "samples_per_channel": spc, "duration_s": round(spc / rate, 6) if rate else None,
                   "expected_samples_per_channel": -(-tl * rate // fps) if fps else None, "offset": ao, "length": alen}
            if aud["expected_samples_per_channel"] is not None and spc != aud["expected_samples_per_channel"]:
                aud["note"] = "sample count differs from the timeline length (allowed; the reader pads or trims)"
            if alen is not None:
                payload = data[ao:ao + alen]
                cov.mark(ao, alen, "audio")
                pcm = None
                if codec == 0:
                    if alen != pcm_len:
                        bad("q0v PCM payload length is invalid")
                    pcm = payload
                elif codec == 1:
                    if pcm_len > MAX_DECODED_AUDIO:
                        bad("decoded q0v audio exceeds the 240 MiB media limit")
                    blocks, out, p = [], bytearray(), 0
                    while p < len(payload):
                        if p + 8 > len(payload):
                            bad("truncated q0v audio block"); break
                        dl, cl = struct.unpack_from("<II", payload, p)
                        blk = {"offset": ao + p, "decoded": dl, "compressed": cl}
                        if dl == 0 or dl > 4096 * chans * 2 or (chans and dl % (chans * 2)) or cl == 0:
                            bad("invalid q0v compressed audio block")
                            blk["invalid"] = True
                        if p + 8 + cl > len(payload):
                            bad("truncated q0v audio block"); blocks.append(blk); break
                        try:
                            dec = _budget.inflate(payload[p + 8:p + 8 + cl], 15, max_out=dl + 1, strict=True)
                            if dec.truncated:
                                blk["decoded_actual"] = f">{len(dec) - 1}"
                                bad(f"audio block at {ao + p} inflates to more than {dl} bytes, header says {dl}")
                                if dec.budget_hit:
                                    _budget.note(rep, "inflated q0v audio bytes", dec.cap, block_offset=ao + p)
                            elif len(dec) != dl:
                                blk["decoded_actual"] = len(dec)
                                bad(f"audio block at {ao + p} inflates to {len(dec)} bytes, header says {dl}")
                            out += dec
                        except zlib.error as e:
                            blk["error"] = str(e); bad(f"audio block at {ao + p}: zlib {e}")
                        blocks.append(blk)
                        p += 8 + cl
                    if sum(b["decoded"] for b in blocks) != pcm_len:
                        bad("q0v audio blocks do not cover the declared duration")
                    aud["blocks"] = blocks
                    aud["compression_ratio"] = round(alen / max(1, len(out)), 4)
                    pcm = bytes(out)
                elif codec == 2:
                    if alen == 0:
                        bad("q0v encoded audio is empty")
                    from .containers import convert_child
                    kind = ("MP3" if payload[:3] == b"ID3" or (len(payload) > 1 and payload[0] == 0xFF and payload[1] & 0xE0 == 0xE0)
                            else "Ogg" if payload[:4] == b"OggS" else "FLAC" if payload[:4] == b"fLaC" else "unknown")
                    aud["source_format"] = kind
                    child = convert_child(payload, f"{path}!/audio.{kind.lower()}", opts)
                    rep.children.append(child)
                    aud["source_child"] = {"child_index": len(rep.children) - 1, "format": child.format_id}
                    aud["source"] = Blob(payload, ao, f"{kind} bitstream")
                if pcm is not None and chans:
                    from .containers import pcm_stats
                    aud["levels"] = pcm_stats({"format_tag": 1, "channels": chans, "bits_per_sample": 16, "block_align": chans * 2}, pcm)
                    aud["levels"]["channel_names"] = ["left", "right"] if chans == 2 else [f"ch{i + 1}" for i in range(chans)]
        elif ao or spc:
            bad("q0v has audio payload metadata without audio")

        for s, ln in cov.gaps():
            rep.unparsed.append(Blob(data[s:s + ln], s, "bytes not referenced by the index or audio payload"))
        problems = list(dict.fromkeys(problems))
        for p in problems:
            rep.warn(p)
        rep.data = {
            "header": {k: (v.decode("latin-1") if isinstance(v, bytes) else v) for k, v in h.items()},
            "streams": {"video": video, "audio": audio},
            "duration_ticks": duration_ticks, "duration_s": round(duration_ticks / TICKS, 6) if duration_ticks is not None else None,
            "valid_for_q0video": not problems, "validation": problems,
            "frames": frames, "unique_payloads": uniq, "audio": aud,
        }
        rep.summary = {
            "q0v_version": ver,
            "streams": " + ".join(x for x, y in (("video", video), ("audio", audio)) if y) or "none",
            "timeline": f"{tl} frames @ {fps} fps = {round(duration_ticks / TICKS, 3) if duration_ticks else '?'} s",
            **({"video": f"{h.get('width')}×{h.get('height')}, {len(frames)} frames, {len(uniq)} unique PNG payloads"} if video else {}),
            **({"audio": f"{CODECS.get(codec, codec)}, {rate} Hz, {chans} ch, {spc} samples/ch ({aud['duration_s']} s)"} if aud else {}),
            "valid": not problems,
        }
        S = rep.markdown_sections
        if problems:
            S.append(("Validation problems", "\n".join(f"- {p}" for p in problems)))
        if frames:
            S.append(("Frames", table([{"frame": f["frame"], "time_s": f["time_s"], "offset": f["offset"], "length": f["length"],
                                         "payload": f"same as frame {f['same_payload_as_frame']}" if "same_payload_as_frame" in f else "stored"} for f in frames], opts)))
        if uniq:
            S.append(("Unique frame images", table([{"first_frame": u["first_frame"], "used_by": ",".join(map(str, u["used_by_frames"])), "bytes": u["length"],
                                                      "sha256": u["sha256"], "mode": u.get("color", u.get("color_type")),
                                                      "top_colours": " ".join(f"{c['rgba']}({c['share']:.0%})" for c in (u.get("top_colors") or [])[:3]),
                                                      "change_vs_prev": (u.get("change_vs_previous_unique") or {}).get("changed_share", "")} for u in uniq], opts)))
        for fi, pv in previews:
            if pv:
                S.append((f"Frame {fi} preview", f"```text\n{pv}\n```"))
        if aud:
            lv = aud.get("levels") or {}
            lines = [f"- codec: {aud['codec_name']}", f"- {rate} Hz, {chans} channel(s), 16-bit, {spc} samples per channel = {aud['duration_s']} s",
                     f"- payload: {aud['length']} bytes at offset {ao}"]
            if "blocks" in aud:
                lines.append(f"- {len(aud['blocks'])} deflate blocks, ratio {aud['compression_ratio']}")
            if lv:
                lines.append(f"- peak dBFS: {lv.get('peak_dbfs')}, RMS dBFS: {lv.get('rms_dbfs')}" + (" (silent)" if lv.get("silent") else ""))
                lines.append(f"- envelope: `{lv.get('envelope_sparkline')}`")
            if "source_format" in aud:
                lines.append(f"- original {aud['source_format']} bitstream kept; decoded report is child {aud['source_child']['child_index']} ({aud['source_child']['format']})")
            S.append(("Audio", "\n".join(lines)))
        return rep
