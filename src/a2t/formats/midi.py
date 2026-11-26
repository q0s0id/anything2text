"""Standard MIDI File (.mid/.midi/.smf/.kar, and RIFF RMID wrappers).

Decodes the header, every chunk, every event (channel, sysex, escape, meta)
with delta and absolute ticks, a global tempo map with seconds for every
event, note-on/off pairing into notes, and per-track/per-channel statistics.
Each event also carries its exact raw bytes (hex) so nothing is lost.
Unknown chunks are kept as raw blobs.
"""
from __future__ import annotations

import struct

import bisect

from .. import budget
from ..core import Blob, BinReader, Coverage, Report
from ..markdown import esc, table
from ..registry import register
from .midi_tables import (CONTROLLERS, GM_DRUMS, GM_PROGRAMS, KEYS_MAJOR, KEYS_MINOR, META_TYPES,
                          SYSEX_MANUFACTURERS, note_name)

CHANNEL_TYPES = {0x8: "note_off", 0x9: "note_on", 0xA: "poly_aftertouch", 0xB: "control_change",
                 0xC: "program_change", 0xD: "channel_aftertouch", 0xE: "pitch_bend"}
TEXT_META = {0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09}


def _text(b: bytes) -> dict:
    try:
        return {"text": b.decode("utf-8"), "encoding": "utf-8"}
    except UnicodeDecodeError:
        for enc in ("shift_jis", "cp1251", "cp1252"):
            try:
                # SMF text has no declared charset: keep the guess, the raw bytes and the latin-1 reading (what mido uses)
                return {"text": b.decode(enc), "encoding": enc, "raw_hex": b.hex(), "text_latin1": b.decode("latin-1")}
            except UnicodeDecodeError:
                continue
        return {"text": b.decode("latin-1"), "encoding": "latin-1", "raw_hex": b.hex(), "text_latin1": b.decode("latin-1")}


def decode_meta(mtype: int, d: bytes) -> dict:
    e: dict = {"meta_type": mtype, "meta_name": META_TYPES.get(mtype, f"unknown_meta_0x{mtype:02x}"), "length": len(d)}
    try:
        if mtype in TEXT_META or 0x0A <= mtype <= 0x0F:
            e.update(_text(d))
        elif mtype == 0x00:
            e["number"] = int.from_bytes(d, "big") if d else None
        elif mtype == 0x20 and len(d) >= 1:
            e["channel"] = d[0] + 1
        elif mtype == 0x21 and len(d) >= 1:
            e["port"] = d[0]
        elif mtype == 0x51 and len(d) == 3:
            us = int.from_bytes(d, "big")
            e["microseconds_per_quarter"] = us
            e["bpm"] = round(60_000_000 / us, 6) if us else None
        elif mtype == 0x54 and len(d) == 5:
            rate = {0: 24, 1: 25, 2: 29.97, 3: 30}[(d[0] >> 5) & 3]
            e.update({"fps": rate, "hours": d[0] & 0x1F, "minutes": d[1], "seconds": d[2], "frames": d[3], "subframes": d[4]})
        elif mtype == 0x58 and len(d) == 4:
            e.update({"numerator": d[0], "denominator": 2 ** d[1], "clocks_per_click": d[2],
                      "notated_32nds_per_quarter": d[3], "signature": f"{d[0]}/{2 ** d[1]}"})
        elif mtype == 0x59 and len(d) == 2:
            sf = d[0] - 256 if d[0] > 127 else d[0]
            minor = d[1] == 1
            names = KEYS_MINOR if minor else KEYS_MAJOR
            e.update({"sharps_flats": sf, "mode": "minor" if minor else "major",
                      "key": (names[sf + 7] if -7 <= sf <= 7 else "?") + (" minor" if minor else " major")})
        elif mtype == 0x7F:
            if d:
                if d[0] == 0 and len(d) >= 3:
                    e["manufacturer_id"] = d[:3].hex()
                else:
                    e["manufacturer_id"] = f"{d[0]:02x}"
                    e["manufacturer"] = SYSEX_MANUFACTURERS.get(d[0])
            e["data_hex"] = d.hex()
        elif mtype == 0x2F:
            pass
        else:
            e["data_hex"] = d.hex()
    except Exception as ex:  # malformed meta; keep raw
        e["decode_error"] = str(ex)
        e["data_hex"] = d.hex()
    if mtype in (0x51, 0x54, 0x58, 0x59, 0x00, 0x20, 0x21) and "data_hex" not in e:
        e["data_hex"] = d.hex()
    return e


def decode_sysex(kind: int, d: bytes) -> dict:
    e = {"type": "sysex" if kind == 0xF0 else "sysex_escape", "status": f"0x{kind:02x}", "length": len(d), "data_hex": d.hex()}
    if kind == 0xF0 and d:
        if d[0] == 0 and len(d) >= 3:
            e["manufacturer_id"] = d[:3].hex()
        else:
            e["manufacturer_id"] = f"{d[0]:02x}"
            e["manufacturer"] = SYSEX_MANUFACTURERS.get(d[0], "unknown")
        e["terminated_with_f7"] = d.endswith(b"\xf7")
        if d[:1] == b"\x7e" and len(d) >= 4 and d[2] == 0x09:
            e["meaning"] = {1: "GM System On", 2: "GM System Off", 3: "GM2 System On"}.get(d[3])
        if d[:1] == b"\x41" and len(d) >= 9 and d[2:4] == b"\x42\x12" and d[4:7] == b"\x40\x00\x7f":
            e["meaning"] = "Roland GS Reset"
        if d[:1] == b"\x43" and len(d) >= 6 and d[2:6] == b"\x4c\x00\x00\x7e":
            e["meaning"] = "Yamaha XG System On"
    return e


def parse_track(data: bytes, start: int, end: int, track_no: int, warnings: list, max_events: int | None = None) -> list[dict]:
    r = BinReader(data, start, end, big=True)
    events = []
    tick = 0
    status = None
    idx = 0
    while not r.eof():
        ev_start = r.pos
        if max_events is not None and idx >= max_events:
            events.append({"index": idx, "offset": ev_start, "type": "undecoded_bytes", "tick": tick, "budget_exceeded": True,
                           "raw": Blob(data[ev_start:end], ev_start, "track tail not decoded (event budget)")})
            break
        try:
            delta = r.vlq_be()
            tick += delta
            b = r.peek(1)
            if not b:
                warnings.append(f"track {track_no}: delta time without event at offset {ev_start}")
                break
            b = b[0]
            ev: dict = {"index": idx, "offset": ev_start, "delta": delta, "tick": tick}
            if b == 0xFF:
                r.u8()
                mtype = r.u8()
                ln = r.vlq_be()
                d = r.read(ln)
                ev["type"] = "meta"
                ev.update(decode_meta(mtype, d))
            elif b in (0xF0, 0xF7):
                r.u8()
                ln = r.vlq_be()
                d = r.read(ln)
                ev.update(decode_sysex(b, d))
                status = None
            else:
                running = False
                if b & 0x80:
                    status = r.u8()
                else:
                    if status is None:
                        raise ValueError(f"data byte 0x{b:02x} with no running status")
                    running = True
                hi, ch = status >> 4, status & 0x0F
                if hi < 0x8 or hi > 0xE:
                    raise ValueError(f"unexpected status byte 0x{status:02x} (system message in a track)")
                n = 1 if hi in (0xC, 0xD) else 2
                d = r.read(n)
                ev.update({"type": CHANNEL_TYPES[hi], "channel": ch + 1, "status": f"0x{status:02x}", "running_status": running})
                if hi in (0x8, 0x9, 0xA):
                    ev.update({"note": d[0], "note_name": note_name(d[0]), "velocity" if hi != 0xA else "pressure": d[1]})
                    if ch == 9:
                        ev["drum"] = GM_DRUMS.get(d[0])
                    if hi == 0x9 and d[1] == 0:
                        ev["acts_as_note_off"] = True
                elif hi == 0xB:
                    ev.update({"controller": d[0], "controller_name": CONTROLLERS.get(d[0], f"Undefined CC {d[0]}"), "value": d[1]})
                elif hi == 0xC:
                    ev.update({"program": d[0], "program_name": GM_PROGRAMS[d[0]] if ch != 9 else "Drum kit"})
                elif hi == 0xD:
                    ev.update({"pressure": d[0]})
                elif hi == 0xE:
                    v = d[0] | (d[1] << 7)
                    ev.update({"value": v - 8192, "raw_14bit": v})
                if any(x & 0x80 for x in d):
                    warnings.append(f"track {track_no}: data byte with high bit set at offset {r.pos - n}")
            ev["raw_hex"] = data[ev_start : r.pos].hex()
            events.append(ev)
            idx += 1
        except Exception as ex:
            warnings.append(f"track {track_no}: {type(ex).__name__}: {ex} at offset {ev_start}; rest of track kept raw")
            events.append({"index": idx, "offset": ev_start, "type": "undecoded_bytes", "tick": tick,
                           "raw": Blob(data[ev_start:end], ev_start, "undecoded track tail")})
            break
    return events


class TempoMap:
    def __init__(self, division: int, tempo_events: list[tuple[int, int]]):
        self.smpte = bool(division & 0x8000)
        if self.smpte:
            fps = 256 - (division >> 8)
            fps = 29.97 if fps == 29 else fps
            self.ticks_per_second = fps * (division & 0xFF)
        self.tpq = division if not self.smpte else None
        changes = {}
        for tick, us in sorted(tempo_events, key=lambda x: x[0]):  # stable: file order decides at equal ticks
            changes[tick] = us  # last at the same tick wins
        self.ticks = [0]
        self.us = [500000]
        self.secs = [0.0]
        for tick, us in sorted(changes.items()):
            if tick == 0:
                self.us[0] = us
                continue
            self.secs.append(self.secs[-1] + (tick - self.ticks[-1]) * self.us[-1] / 1e6 / self.tpq if self.tpq else 0)
            self.ticks.append(tick)
            self.us.append(us)

    def seconds(self, tick: int) -> float:
        if self.smpte:
            return tick / self.ticks_per_second if self.ticks_per_second else 0.0
        if not self.tpq:
            return 0.0
        i = bisect.bisect_right(self.ticks, tick) - 1
        return self.secs[i] + (tick - self.ticks[i]) * self.us[i] / 1e6 / self.tpq


def pair_notes(events: list[dict], track_no: int, tmap: TempoMap) -> tuple[list[dict], list[dict]]:
    open_: dict = {}
    notes, problems = [], []
    for ev in events:
        t = ev.get("type")
        if t == "note_on" and ev.get("velocity", 0) > 0:
            open_.setdefault((ev["channel"], ev["note"]), []).append(ev)
        elif t == "note_off" or (t == "note_on" and ev.get("velocity") == 0):
            stack = open_.get((ev["channel"], ev["note"]))
            if not stack:
                problems.append({"problem": "note_off_without_note_on", "tick": ev["tick"], "channel": ev["channel"], "note": ev["note"]})
                continue
            on = stack.pop(0)  # FIFO
            notes.append({"track": track_no, "channel": on["channel"], "note": on["note"], "name": on["note_name"],
                          "start_tick": on["tick"], "end_tick": ev["tick"], "duration_ticks": ev["tick"] - on["tick"],
                          "start_s": round(tmap.seconds(on["tick"]), 6), "end_s": round(tmap.seconds(ev["tick"]), 6),
                          "velocity": on["velocity"], "release_velocity": ev.get("velocity") if t == "note_off" else None,
                          **({"drum": on["drum"]} if on.get("drum") else {})})
    for (ch, n), stack in open_.items():
        for on in stack:
            problems.append({"problem": "note_on_never_released", "tick": on["tick"], "channel": ch, "note": n})
    notes.sort(key=lambda x: (x["start_tick"], x["channel"], x["note"]))
    return notes, problems


def bars_beats(tick: int, tpq: int, timesigs: list[tuple[int, int, int]]) -> str:
    """1-based bar:beat:tick using time signature changes."""
    if not tpq:
        return ""
    bar = 0
    pos = 0
    num, den = 4, 4
    sigs = sorted(timesigs) or [(0, 4, 4)]
    if sigs[0][0] != 0:
        sigs = [(0, 4, 4)] + sigs
    for i, (t, n, d) in enumerate(sigs):
        nxt = sigs[i + 1][0] if i + 1 < len(sigs) else None
        beat_ticks = tpq * 4 // d if d else tpq
        bar_ticks = beat_ticks * n
        if nxt is not None and tick >= nxt:
            span = nxt - t
            bar += -(-span // bar_ticks) if bar_ticks else 0
            continue
        rel = tick - t
        b, rem = divmod(rel, bar_ticks) if bar_ticks else (0, rel)
        beat, tk = divmod(rem, beat_ticks) if beat_ticks else (0, rem)
        return f"{bar + b + 1}:{beat + 1}:{tk}"
    return ""


def parse_midi(data: bytes, rep: Report) -> dict:
    cov = Coverage(len(data))
    base = 0
    out: dict = {}
    if data[:4] == b"RIFF" and data[8:12] == b"RMID":
        # RIFF MIDI: find the 'data' chunk
        r = BinReader(data, 12)
        out["riff_wrapper"] = {"form": "RMID", "riff_size": int.from_bytes(data[4:8], "little"), "chunks": []}
        cov.mark(0, 12, "RIFF header")
        while r.remaining >= 8:
            cid = r.read(4)
            ln = r.u32()
            cstart = r.pos
            out["riff_wrapper"]["chunks"].append({"id": cid.decode("latin-1"), "length": ln, "offset": cstart - 8})
            if cid == b"data":
                base = cstart
                cov.mark(cstart - 8, 8, "RIFF data chunk header")
                data_end = cstart + ln
                break
            out["riff_wrapper"]["chunks"][-1]["payload"] = Blob(data[cstart : cstart + ln], cstart)
            cov.mark(cstart - 8, 8 + ln, "RIFF chunk")
            r.pos = cstart + ln + (ln & 1)
        else:
            # no usable 'data' chunk: keep everything after the RIFF header, record the error
            rep.errors.append({"converter": "midi", "error": "RMID without data chunk"})
            base = min(len(data), 12)
            data_end = len(data)
        smf = data[base:data_end]
    else:
        smf = data
    r = BinReader(smf, big=True)
    chunks = []
    header = None
    tracks_raw = []
    while r.remaining >= 8:
        cstart = r.pos
        cid = r.read(4)
        ln = r.u32()
        body_start = r.pos
        avail = min(ln, r.remaining)
        if avail < ln:
            rep.warn(f"chunk {cid!r} at {base + cstart} declares {ln} bytes but only {avail} remain")
        chunk = {"id": cid.decode("latin-1"), "offset": base + cstart, "length": ln}
        if cid == b"MThd":
            hdr = smf[body_start : body_start + avail]
            if len(hdr) < 6:
                rep.errors.append({"converter": "midi", "offset": base + body_start,
                                   "error": f"MThd chunk has only {len(hdr)} of 6 header bytes; missing fields assumed 0 / 480 tpq"})
                hdr = hdr + b"\x00\x00\x00\x00\x01\xe0"[len(hdr):]
            if header is not None:
                rep.warn(f"duplicate MThd chunk at {base + cstart}; first one is used")
            fmt, ntrks, division = struct.unpack(">HHH", hdr[:6])
            header_new = {"format": fmt, "format_meaning": {0: "single multi-channel track", 1: "simultaneous tracks",
                                                         2: "independent sequential patterns"}.get(fmt, "unknown"),
                      "declared_tracks": ntrks, "division_raw": division}
            if division & 0x8000:
                fps = 256 - (division >> 8)
                header_new.update({"timing": "smpte", "smpte_fps": 29.97 if fps == 29 else fps, "ticks_per_frame": division & 0xFF})
            else:
                header_new.update({"timing": "metrical", "ticks_per_quarter": division})
            if avail > 6:
                header_new["extra_header_bytes"] = Blob(smf[body_start + 6 : body_start + avail], base + body_start + 6)
            if header is None:
                header = header_new
            cov.mark(base + cstart, 8 + avail, "MThd")
        elif cid == b"MTrk":
            tracks_raw.append((body_start, body_start + avail, base + cstart))
            cov.mark(base + cstart, 8 + avail, "MTrk")
        else:
            chunk["payload"] = Blob(smf[body_start : body_start + avail], base + body_start, "unknown chunk")
            cov.mark(base + cstart, 8 + avail, "unknown chunk")
        chunks.append(chunk)
        r.pos = body_start + avail
    if r.remaining:
        out["trailing_bytes"] = Blob(smf[r.pos :], base + r.pos)
    if header is None:
        rep.errors.append({"converter": "midi", "error": "no MThd header chunk; format 0 / 480 ticks per quarter assumed"})
        header = {"format": 0, "format_meaning": "unknown (no MThd)", "declared_tracks": 0, "division_raw": 480,
                  "timing": "metrical", "ticks_per_quarter": 480}
    out["header"] = header
    out["chunks"] = chunks

    warnings: list = []
    tracks = []
    left = budget.MAX_EVENTS
    for i, (a, b, off) in enumerate(tracks_raw):
        # parse with offsets relative to the whole file
        evs = parse_track(smf, a, b, i, warnings, max(left, 0))
        left -= len(evs)
        if evs and evs[-1].get("budget_exceeded"):
            budget.note(rep, "decoded MIDI events per file", budget.MAX_EVENTS, track=i, offset=base + evs[-1]["offset"],
                        kept="rest of the track (and later tracks) as raw bytes")
        if base:
            for e in evs:
                e["offset"] += base
        tracks.append({"index": i, "chunk_offset": off, "length": b - a, "events": evs})
    for w in warnings:
        rep.warn(w)
    if header["declared_tracks"] != len(tracks):
        rep.warn(f"header declares {header['declared_tracks']} tracks, file has {len(tracks)}")

    # tempo map: in format 0/1 tempo events from every track apply globally
    tempo_events = [(e["tick"], e["microseconds_per_quarter"]) for t in tracks for e in t["events"]
                    if e.get("meta_type") == 0x51 and "microseconds_per_quarter" in e]
    tmap = TempoMap(header["division_raw"], tempo_events if header["format"] != 2 else
                    [(e["tick"], e["microseconds_per_quarter"]) for e in (tracks[0]["events"] if tracks else [])
                     if e.get("meta_type") == 0x51 and "microseconds_per_quarter" in e])
    timesigs = [(e["tick"], e["numerator"], e["denominator"]) for t in tracks for e in t["events"] if e.get("meta_type") == 0x58 and "numerator" in e]
    tpq = header.get("ticks_per_quarter")
    all_notes, problems = [], []
    for t in tracks:
        for e in t["events"]:
            e["time_s"] = round(tmap.seconds(e["tick"]), 6)
            if tpq:
                e["bar_beat_tick"] = bars_beats(e["tick"], tpq, timesigs)
        notes, probs = pair_notes(t["events"], t["index"], tmap)
        t["notes"] = notes
        all_notes.extend(notes)
        for p in probs:
            p["track"] = t["index"]
        problems.extend(probs)
        # per-track summary
        names = [e["text"] for e in t["events"] if e.get("meta_type") == 0x03]
        instr = [e["text"] for e in t["events"] if e.get("meta_type") == 0x04]
        chans = sorted({e["channel"] for e in t["events"] if "channel" in e})
        progs = [{"tick": e["tick"], "channel": e["channel"], "program": e["program"], "name": e["program_name"]}
                 for e in t["events"] if e.get("type") == "program_change"]
        types: dict = {}
        for e in t["events"]:
            k = e.get("meta_name") or e.get("type")
            types[k] = types.get(k, 0) + 1
        end_tick = t["events"][-1]["tick"] if t["events"] else 0
        has_eot = bool(t["events"]) and t["events"][-1].get("meta_type") == 0x2F
        if t["events"] and not has_eot:
            rep.warn(f"track {t['index']} does not end with an End of Track meta event")
        t["summary"] = {"name": names[0] if names else None, "instrument_names": instr, "channels": chans,
                        "programs": progs, "event_count": len(t["events"]), "event_types": types,
                        "note_count": len(notes), "end_tick": end_tick, "end_s": round(tmap.seconds(end_tick), 6),
                        "ends_with_end_of_track": has_eot,
                        "pitch_range": f"{note_name(min(n['note'] for n in notes))}..{note_name(max(n['note'] for n in notes))}" if notes else None}
    end_tick = max([t["summary"]["end_tick"] for t in tracks] or [0])
    out["tracks"] = tracks
    out["tempo_map"] = [{"tick": tk, "time_s": round(s, 6), "microseconds_per_quarter": us, "bpm": round(60e6 / us, 4) if us else None}
                        for tk, us, s in zip(tmap.ticks, tmap.us, tmap.secs)]
    out["time_signatures"] = [{"tick": a, "signature": f"{n}/{d}"} for a, n, d in sorted(timesigs)]
    out["key_signatures"] = [{"tick": e["tick"], "key": e.get("key")} for t in tracks for e in t["events"] if e.get("meta_type") == 0x59]
    out["markers"] = [{"tick": e["tick"], "time_s": e["time_s"], "kind": e["meta_name"], "text": e.get("text")}
                      for t in tracks for e in t["events"] if e.get("meta_type") in (0x05, 0x06, 0x07)]
    out["note_problems"] = problems
    out["duration"] = {"ticks": end_tick, "seconds": round(tmap.seconds(end_tick), 6)}
    rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(data)}"
    for a, b in cov.gaps():
        rep.unparsed.append(Blob(data[a:b], a, "outside any chunk"))
    out["_all_notes"] = all_notes
    return out


@register
class MidiConverter:
    id = "midi"
    name = "Standard MIDI File"
    extensions = (".mid", ".midi", ".smf", ".kar", ".rmi")
    description = "SMF type 0/1/2 incl. RIFF RMID: every event, tempo map, seconds, paired notes."

    def sniff(self, head, path):
        if head[:4] == b"MThd":
            return 1.0
        if head[:4] == b"RIFF" and head[8:12] == b"RMID":
            return 1.0
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        d = parse_midi(data, rep)
        all_notes = d.pop("_all_notes")
        h = d["header"]
        chans: dict = {}
        for n in all_notes:
            c = chans.setdefault(n["channel"], {"channel": n["channel"], "notes": 0, "min": 127, "max": 0, "velocity_sum": 0})
            c["notes"] += 1
            c["min"] = min(c["min"], n["note"])
            c["max"] = max(c["max"], n["note"])
            c["velocity_sum"] += n["velocity"]
        channel_stats = [{"channel": c["channel"], "notes": c["notes"], "range": f"{note_name(c['min'])}..{note_name(c['max'])}",
                          "avg_velocity": round(c["velocity_sum"] / c["notes"], 2), "is_drums": c["channel"] == 10}
                         for c in sorted(chans.values(), key=lambda x: x["channel"])]
        d["channel_stats"] = channel_stats
        rep.summary = {
            "format": f"{h['format']} ({h['format_meaning']})",
            "timing": f"{h.get('ticks_per_quarter')} ticks per quarter note" if h["timing"] == "metrical"
            else f"SMPTE {h['smpte_fps']} fps × {h['ticks_per_frame']} ticks/frame",
            "tracks": len(d["tracks"]),
            "duration_seconds": d["duration"]["seconds"], "duration_ticks": d["duration"]["ticks"],
            "initial_tempo_bpm": d["tempo_map"][0]["bpm"], "tempo_changes": len(d["tempo_map"]) - 1,
            "time_signatures": [t["signature"] for t in d["time_signatures"]] or ["4/4 (implied)"],
            "key_signatures": [k["key"] for k in d["key_signatures"]],
            "total_notes": len(all_notes), "total_events": sum(len(t["events"]) for t in d["tracks"]),
            "channels_used": [c["channel"] for c in channel_stats],
            "note_problems": len(d["note_problems"]),
        }
        rep.data = d
        # Markdown sections
        rows = [{"track": t["index"], "name": t["summary"]["name"], "channels": ",".join(map(str, t["summary"]["channels"])),
                 "programs": "; ".join(f"ch{p['channel']}:{p['name']}" for p in t["summary"]["programs"]),
                 "events": t["summary"]["event_count"], "notes": t["summary"]["note_count"],
                 "range": t["summary"]["pitch_range"], "end_s": t["summary"]["end_s"]} for t in d["tracks"]]
        rep.markdown_sections.append(("Tracks", table(rows, opts)))
        rep.markdown_sections.append(("Tempo map", table(d["tempo_map"], opts)))
        if channel_stats:
            rep.markdown_sections.append(("Channels", table(channel_stats, opts)))
        if d["markers"]:
            rep.markdown_sections.append(("Markers, lyrics and cues", table(d["markers"], opts)))
        for t in d["tracks"]:
            ev_rows = []
            for e in t["events"]:
                desc = describe(e)
                ev_rows.append({"tick": e["tick"], "delta": e.get("delta"), "bar:beat:tick": e.get("bar_beat_tick", ""),
                                "time_s": e.get("time_s"), "type": e.get("meta_name") or e.get("type"),
                                "ch": e.get("channel", ""), "details": desc, "raw": e.get("raw_hex", "")})
            txt = f"Track {t['index']} — {esc(t['summary']['name'] or '(unnamed)')}: {len(t['events'])} events, {len(t['notes'])} notes\n\n"
            txt += "**Notes**\n\n" + (table([{k: v for k, v in n.items() if k != "track"} for n in t["notes"]], opts) if t["notes"] else "_none_")
            txt += "\n\n**Events**\n\n" + table(ev_rows, opts)
            rep.markdown_sections.append((f"Track {t['index']}: {esc(t['summary']['name'] or '')}", txt))
        # The Markdown already shows every event; do not dump the JSON tree again.
        rep.data = d
        rep.stats["markdown_full_detail"] = "events and notes tables above"
        rep._md_skip_full = True
        return rep


def describe(e: dict) -> str:
    t = e.get("type")
    if t in ("note_on", "note_off"):
        s = f"{e['note_name']} ({e['note']}) vel {e['velocity']}"
        if e.get("drum"):
            s += f" [{e['drum']}]"
        return s
    if t == "poly_aftertouch":
        return f"{e['note_name']} pressure {e['pressure']}"
    if t == "control_change":
        return f"CC{e['controller']} {e['controller_name']} = {e['value']}"
    if t == "program_change":
        return f"program {e['program']} {e['program_name']}"
    if t == "channel_aftertouch":
        return f"pressure {e['pressure']}"
    if t == "pitch_bend":
        return f"bend {e['value']:+d}"
    if t == "meta":
        for k in ("text", "bpm", "signature", "key", "number", "port", "channel"):
            if k in e:
                v = e[k]
                if k == "bpm":
                    return f"{v} BPM ({e['microseconds_per_quarter']} µs/qn)"
                return f"{k}: {v}"
        if e.get("meta_name") == "smpte_offset" and "hours" in e:
            return f"{e['hours']:02d}:{e['minutes']:02d}:{e['seconds']:02d}:{e['frames']:02d}.{e['subframes']:02d} @ {e['fps']}fps"
        return e.get("data_hex", "")
    if t and t.startswith("sysex"):
        return f"{e.get('manufacturer', '')} {e.get('meaning') or ''} {e['length']} bytes"
    return ""
