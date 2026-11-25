"""Timeline semantics for legacy binary FLA object trees (TODO #5).

fla-decoder (vendored) yields raw CPicLayer / CPicFrame fields named after
their in-memory offsets (frame_18c, frame_250, ...). This module maps them to
meaning where the meaning is established, and marks everything else as raw:

* CPicFrame (schema >= 23, timeline sub-object type 4/5, format 1 — Flash 8/CS3):
  frame_18c = keyframe span (duration in frames; verified: per-layer spans sum to
  the SWF twin's frame count), timeline.tl_label = frame ActionScript (verified:
  script count equals the SWF twin's DoAction/DoInitAction count),
  frame_250 = frame label / name, frame_298 = second string (comment/anchor slot),
  frame_sound_id = CMediaSound reference (0 = none). Every serialized CPicFrame is a
  keyframe (in-between frames are not stored), so start = sum of previous spans.
* CPicFrame schema 22 (Flash MX): frame_250, the timeline script (format_type 1)
  and frame_298 are ANSI CStrings (the vendored decoder used to skip them, which
  shifted the tail by 1-2 bytes and broke the following CPicLayer name). Verified on
  corpus bytes: every MX CPicFrame now ends exactly at the next class tag / null
  tag, frame_294 reads 1 consistently, and the hscroll script equals its SWF twin's
  single DoAction. Accepted as aligned when type_id == 1 and format_type in (1, 2)
  (format 2 seen only on button-symbol frames, carries no script).
* CPicFrame schema 29 (CS4): one extra u32 sits between tl_count and the UTF-16
  script (`tl_29_u32`, 0 in the corpus). Before this fix all 21 corpus CS4 frames were
  counted aligned while ending mid-script (empty script, empty layer name); now each
  ends exactly at the next null tag and carries its script. Schemas 25-28 unseen ->
  suspect.
* Remaining suspect frames (schema 0) come from a mis-aligned CPicShape body
  upstream of the frame (shape_schema 12 / truncated CS4 schema-5 objects), not from
  the frame tail; only span/script are reported when plausible.
* Tween type / easing (frame_188, frame_238/244/248, frame_25c...) are NOT
  established: observed constants are listed raw with their field names.
* Media sound: the `0a <fmt> 00 <u32 samples>` byte from CMediaSound records is the
  SWF SoundInfo-style format byte (rate bits 2-3, 16-bit bit 1, stereo bit 0),
  consistent with fla-decoder's rate table (0x0a 22050, 0x0e 44100, 0x0f 44100 stereo).
"""
from __future__ import annotations

import struct

SWF_RATES = (5512, 11025, 22050, 44100)
LAYER_TYPES = {0: "normal", 1: "normal", 2: "guide", 3: "mask", 4: "masked", 5: "folder"}
RAW_FRAME_KEYS = ("frame_188", "frame_190", "frame_238", "frame_23c", "frame_240", "frame_244", "frame_248",
                  "frame_258", "frame_25c", "frame_254", "frame_1e4", "frame_294", "frame_24c", "frame_264",
                  "frame_194", "frame_198", "frame_entries")


def frame_aligned(fr: dict) -> bool:
    tl = fr.get("timeline")
    if not isinstance(tl, dict) or "_frame_tail_truncated" in fr or "_frame_post_truncated" in fr:
        return False
    fs = fr.get("frame_schema", 0)
    if 25 <= fs <= 28:
        return False  # unseen in the corpus; CS4 (29) adds a u32 before the script, 23/24 do not
    if fs >= 23:
        return tl.get("type_id") in (4, 5) and tl.get("format_type") in (0, 1, 2)
    # Flash MX (22): ANSI CStrings frame_250 / script (format 1) / frame_298;
    # verified on corpus bytes that the object then ends exactly at the next tag.
    return fs == 22 and tl.get("type_id") == 1 and tl.get("format_type") in (1, 2)


def frame_semantics(fr: dict, start: int) -> dict:
    ok = frame_aligned(fr)
    out: dict = {"start_frame": start, "keyframe": True, "schema": fr.get("frame_schema"),
                 "alignment": "ok" if ok else "suspect"}
    span = fr.get("frame_18c")
    if isinstance(span, int) and (ok or 0 < span < 100000):
        out["duration"] = max(span, 1) if ok else span
    tl = fr.get("timeline") if isinstance(fr.get("timeline"), dict) else {}
    if ok:
        if tl.get("tl_label"):
            out["script"] = tl["tl_label"]
        if fr.get("frame_250"):
            out["label"] = fr["frame_250"]
        if fr.get("frame_298"):
            out["label_or_comment_2"] = fr["frame_298"]
        if fr.get("frame_sound_id"):
            out["sound_ref"] = fr["frame_sound_id"]
        if tl.get("tl_char_ids"):
            out["timeline_char_ids"] = tl["tl_char_ids"]
    out["raw_fields"] = {k: fr[k] for k in RAW_FRAME_KEYS if k in fr}
    return out


def layer_semantics(node: dict, frames: list[dict], name) -> dict:
    lt = node.get("layer_type")
    out = {"name": name, "schema": node.get("layer_schema"),
           "type": LAYER_TYPES.get(lt, lt) if lt is not None else None,
           "locked": bool(node.get("layer_locked")) if "layer_locked" in node else None,
           "hidden_or_outline": bool(node.get("layer_visible")) if "layer_visible" in node else None,
           "outline_color": f"#{node['layer_field_8c'] & 0xFFFFFF:06X}" if isinstance(node.get("layer_field_8c"), int) else None,
           "parent": "none" if "layer_parent" in node and node["layer_parent"] is None else
                     (f"object tag 0x{node['_layer_parent_tag']:04X}" if "_layer_parent_tag" in node else None)}
    start, rows = 0, []
    for fr in frames:
        s = frame_semantics(fr, start)
        rows.append(s)
        start += s.get("duration") or 1
    out["keyframes"] = rows
    out["frame_count"] = start if rows else 0
    out["alignment"] = "ok" if rows and all(r["alignment"] == "ok" for r in rows) else ("suspect" if rows else "n/a")
    return out


def sound_format(fmt: int | None) -> dict:
    if fmt is None:
        return {}
    return {"format_byte": fmt, "codec_bits": fmt >> 4, "sample_rate": SWF_RATES[(fmt >> 2) & 3],
            "bits_per_sample": 16 if fmt & 2 else 8, "channels": 2 if fmt & 1 else 1}


def wav_bytes(pcm: bytes, rate: int, channels: int, bits: int) -> bytes:
    ba = channels * bits // 8
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * ba, ba, bits) + b"data" + struct.pack("<I", len(pcm)) + pcm)


def sound_records(contents: bytes) -> list[dict]:
    from ..vendor.fla_decoder import audio
    out = []
    try:
        for rec in audio.parse_sound_records(contents):
            out.append({k: rec[k] for k in ("media_label", "filename", "path", "linkage", "sample_count", "rate_tag", "record_off")})
    except Exception as e:  # heuristic scan; never fatal
        out.append({"error": f"{type(e).__name__}: {e}"})
    return out


def describe_sound(rec: dict, stream: bytes) -> dict:
    """Combine a CMediaSound record with its Media stream bytes."""
    info = {"filename": rec.get("filename"), "import_path": rec.get("path"), "linkage": rec.get("linkage") or None,
            "record_offset_in_contents": rec.get("record_off")}
    fn = (rec.get("filename") or "").lower()
    is_mp3 = fn.endswith(".mp3") or (len(stream) > 2 and (stream[:3] == b"ID3" or (stream[0] == 0xFF and stream[1] & 0xE0 == 0xE0)))
    f = sound_format(rec.get("rate_tag"))
    info.update(f)
    n = rec.get("sample_count")
    info["sample_count"] = n
    if is_mp3:
        info["encoding"] = "mp3"
    else:
        info["encoding"] = "pcm"
        if n and f:
            per = len(stream) / n
            ch = round(per / 2) if f["bits_per_sample"] == 16 else round(per)
            if ch in (1, 2) and ch != f["channels"]:
                info["channels_from_size"] = ch
                info["channels"] = ch
            info["bytes_per_sample_frame"] = per
    if n and f.get("sample_rate"):
        info["duration_s"] = round(n / f["sample_rate"], 6)
    return info


# ── exact object-end check (TODO #5) ─────────────────────────────────────────
TRUNC_KEYS = ("_frame_tail_truncated", "_frame_post_truncated", "_timeline_truncated", "_shape_truncated",
              "_cpicobj_truncated", "_layer_truncated", "_page_truncated", "truncated", "eof_at_pos", "note")


def tag_kind_at(buf: bytes, pos: int, class_map: list) -> str:
    """What the parent's ReadObject loop finds at `pos`: null / newclass / backref / eof / invalid."""
    from ..vendor.fla_decoder.decoder import plausible_tag_at

    class _AR:  # plausible_tag_at only needs .map
        map = class_map
    if pos >= len(buf):
        return "eof"
    if pos + 2 <= len(buf) and buf[pos:pos + 2] == b"\0\0":
        return "null"
    return plausible_tag_at(buf, pos, _AR) or "invalid"


def object_end_checks(body: dict, buf: bytes, class_map: list) -> dict:
    """Every decoded object must end exactly where its parent reads the next class/null tag.

    A CPicFrame counts as exact when (1) the byte at its end is a null tag or a plausible
    NEWCLASS/backref tag, (2) its own reader never resynced (no `_resync` on the frame:
    every frame field was read in order), (3) no truncation / error child, and (4) the
    root object ends exactly at the end of the stream. Children that resynced (unknown
    CPicSprite / CPicText / CPicSwf tails) are listed with offsets, not counted against
    the frame, because the frame's own fields start after them at a verified tag.
    """
    frames, objects, resyncs, tails = [], 0, [], []
    bad_ends = []

    def walk(n, parent_cls):
        nonlocal objects
        if isinstance(n, list):
            for x in n:
                walk(x, parent_cls)
            return
        if not isinstance(n, dict):
            return
        if n.get("backref") and isinstance(n.get("child"), dict):
            walk(n["child"], parent_cls)
            return
        cls = n.get("class")
        if cls and isinstance(n.get("_span"), list):
            objects += 1
            s, e = n["_span"]
            kind = tag_kind_at(buf, e, class_map)
            if "_resync" in n:
                resyncs.append({"class": cls, **n["_resync"]})
            if isinstance(n.get("_tail"), dict):
                t = n["_tail"]
                tails.append({"class": cls, "offset": t["offset"], "length": t["length"], "form": t["form"],
                              "structured": t["structured"], "raw_bytes": t["raw_bytes"],
                              "string_bytes": t["string_bytes"]})
            if kind == "invalid" or (kind == "eof" and parent_cls is not None):
                bad_ends.append({"class": cls, "start": s, "end": e, "next": kind})
            if cls == "CPicFrame":
                reasons = []
                if kind not in ("null", "newclass", "backref"):
                    reasons.append(f"next tag {kind}")
                if "_resync" in n:
                    reasons.append("frame reader resynced")
                for k in TRUNC_KEYS:
                    if k in n:
                        reasons.append(k)
                if any(isinstance(c, dict) and ("error" in c or "backref_err" in c) for c in n.get("children", [])):
                    reasons.append("child loop error")
                frames.append({"start": s, "end": e, "schema": n.get("frame_schema"), "next": kind,
                               "exact": not reasons, "reasons": reasons})
        for k, v in n.items():
            if isinstance(v, (dict, list)) and k != "_span":
                walk(v, cls or parent_cls)

    walk(body, None)
    root_end = body.get("_span", [0, 0])[1] if isinstance(body, dict) else 0
    return {"frames": frames, "objects": objects, "bad_ends": bad_ends, "resyncs": resyncs,
            "tails": tails,
            "tail_bytes": sum(t["length"] for t in tails),
            "tail_raw_bytes": sum(t["raw_bytes"] for t in tails if t["structured"]),
            "tail_string_bytes": sum(t["string_bytes"] for t in tails if t["structured"]),
            "resync_bytes": sum(r["length"] for r in resyncs if r["length"] > 0),
            "root_ends_at_stream_end": root_end == len(buf)}
