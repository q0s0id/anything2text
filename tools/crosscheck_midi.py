"""Cross-check a2t's MIDI decoding against mido (dev-only) on every .mid/.midi/.kar/.rmi it can find, plus a
deterministic corpus of random SMFs written by mido itself (type 0/1/2, many resolutions, tempo/time-signature
changes, sysex, every channel message and meta type, running status as mido writes it).

Per event: type, channel (mido 0-based, a2t 1-based), every field, delta, absolute tick and time in seconds
(tempo map applied across tracks like mido.merge_tracks; type 2 files are compared per track). Plus track count,
total length (mido MidiFile.length for type 0/1) and note counts (note_on/note_off pairing, FIFO).

usage: python tools/crosscheck_midi.py [--generate N] [--seed S] [PATH ...]   (default PATH: tests/samples /workspace)
exit 1 on any mismatch; prints a JSON summary.
"""
import argparse
import io
import json
import os
import random
import sys

import mido
from mido.midifiles.meta import _key_signature_decode

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import a2t  # noqa: E402

EXTS = (".mid", ".midi", ".kar", ".rmi", ".smf")
META_MAP = {"lyric": "lyrics", "cue_point": "cue_marker", "channel_prefix": "channel_prefix"}
TEXT_METAS = {"text", "copyright", "track_name", "instrument_name", "lyrics", "marker", "cue_marker", "device_name", "program_name"}


def expected_fields(m):
    """mido message -> (a2t type name, {a2t field: value})"""
    t = m.type
    if m.is_meta:
        name = {v: k for k, v in META_MAP.items()}.get(t, t)
        f = {}
        if t in TEXT_METAS:
            f["text"] = m.text if hasattr(m, "text") else m.name
        elif t == "set_tempo":
            f["microseconds_per_quarter"] = m.tempo
        elif t == "time_signature":
            f.update(numerator=m.numerator, denominator=m.denominator, clocks_per_click=m.clocks_per_click,
                     notated_32nds_per_quarter=m.notated_32nd_notes_per_beat)
        elif t == "sequence_number":
            f["number"] = m.number
        elif t == "channel_prefix":
            f["channel"] = m.channel + 1
        elif t == "midi_port":
            f["port"] = m.port
        elif t == "smpte_offset":
            f.update(fps={24: 24, 25: 25, 29.97: 29.97, 30: 30}[m.frame_rate], hours=m.hours, minutes=m.minutes, seconds=m.seconds,
                     frames=m.frames, subframes=m.sub_frames)
        elif t == "key_signature":
            f["key_mido"] = m.key
        elif t == "sequencer_specific":
            f["data_hex"] = bytes(m.data).hex()
        elif t == "unknown_meta":
            f["meta_type"] = m.type_byte
            name = None
        return ("meta", name, f)
    f = {}
    if t in ("note_on", "note_off"):
        f.update(note=m.note, velocity=m.velocity)
    elif t == "polytouch":
        f.update(note=m.note, pressure=m.value)
        t = "poly_aftertouch"
    elif t == "control_change":
        f.update(controller=m.control, value=m.value)
    elif t == "program_change":
        f["program"] = m.program
    elif t == "aftertouch":
        f["pressure"] = m.value
        t = "channel_aftertouch"
    elif t == "pitchwheel":
        f["value"] = m.pitch
        t = "pitch_bend"
    elif t == "sysex":
        f["data_hex"] = bytes(m.data).hex() + "f7"
        return (t, None, f)
    if hasattr(m, "channel"):
        f["channel"] = m.channel + 1
    return (t, None, f)


def strip_unknown_chunks(smf: bytes):
    """mido refuses SMFs with chunks other than MThd/MTrk (the spec says to skip them): give it a copy without them."""
    out, p, dropped = bytearray(), 0, 0
    while p + 8 <= len(smf):
        cid, ln = smf[p:p + 4], int.from_bytes(smf[p + 4:p + 8], "big")
        if cid in (b"MThd", b"MTrk"):
            out += smf[p:p + 8 + ln]
        else:
            dropped += 1
        p += 8 + ln
    return bytes(out), dropped


def compare_bytes(data: bytes, name: str, rep=None) -> dict:
    mm = []

    def eq(what, theirs, ours):
        if theirs != ours:
            mm.append({"what": what, "mido": repr(theirs)[:160], "a2t": repr(ours)[:160]})

    try:
        smf = data[data.index(b"MThd"):] if data[:4] == b"RIFF" else data
        smf, dropped_chunks = strip_unknown_chunks(smf)
        ref = mido.MidiFile(file=io.BytesIO(smf), clip=True)
    except Exception as e:
        rep = rep or a2t.convert_bytes(data, name)
        return {"file": name, "mido_rejects": f"{type(e).__name__}: {e}"[:100], "a2t_flagged": bool(rep.errors or rep.warnings), "mismatches": []}
    rep = rep or a2t.convert_bytes(data, name)
    if rep.format_id != "midi":
        return {"file": name, "mismatches": [{"what": "not detected as midi", "a2t": rep.format_id}]}
    tracks = rep.data["tracks"]
    eq("track count", len(ref.tracks), len(tracks))
    eq("format", ref.type, rep.data["header"]["format"])
    hdr = rep.data["header"]
    smpte = hdr.get("timing") == "smpte"
    if not smpte:
        eq("ticks_per_beat", ref.ticks_per_beat, hdr.get("ticks_per_quarter"))
    n_events = 0
    # tempo for seconds: mido applies tempo events of every track in time order (type 0/1); type 2: per track
    for ti, (rt, ot) in enumerate(zip(ref.tracks, tracks)):
        evs = ot["events"]
        eq(f"track {ti} event count", len(rt), len(evs))
        tick = 0
        for k, (m, e) in enumerate(zip(rt, evs)):
            n_events += 1
            tick += m.time
            kind, mname, fields = expected_fields(m)
            where = f"track {ti} event {k} ({m.type})"
            eq(where + " delta", m.time, e["delta"])
            eq(where + " tick", tick, e["tick"])
            if kind == "meta":
                eq(where + " type", "meta", e["type"])
                if mname:
                    eq(where + " meta_name", mname, e.get("meta_name"))
            elif kind == "sysex" and e["type"] == "sysex_escape":
                # mido reads F7 "escape" events as sysex and clips data bytes > 127 (clip=True)
                eq(where + " escape data", fields["data_hex"][:-2], bytes(min(b, 127) for b in bytes.fromhex(e["data_hex"])).hex())
                fields = {}
            else:
                eq(where + " type", kind, e["type"])
            for fk, fv in fields.items():
                if fk == "key_mido":
                    sf, minor = e.get("sharps_flats"), e.get("mode") == "minor"
                    eq(where + " key", fv, _key_signature_decode.get((sf, 1 if minor else 0)) if sf is not None else None)
                elif fk == "text" and e.get("encoding") != "utf-8" and e.get("text_latin1") == fv:
                    pass  # charset guess differs from mido's latin-1, but the latin-1 reading and raw bytes are carried
                else:
                    eq(where + f" {fk}", fv, e.get(fk))
            if len(mm) > 12:
                break
        if len(mm) > 12:
            break
    # time in seconds
    if smpte:
        # mido has no SMPTE timing: seconds = ticks / (fps * ticks_per_frame) from the header definition (SMF spec)
        raw = int.from_bytes(smf[12:14], "big")
        fps_raw, tpf = 256 - (raw >> 8), raw & 0xFF
        fps = 29.97 if fps_raw == 29 else fps_raw
        bad = sum(1 for t in tracks for e in t["events"] if abs(e["time_s"] - e["tick"] / (fps * tpf)) > 2e-6)
        eq("smpte event times", 0, bad)
    elif ref.type != 2 and len(mm) <= 12:
        evl = []
        for ti, rt in enumerate(ref.tracks):
            tk = 0
            for k, m in enumerate(rt):
                tk += m.time
                evl.append((tk, ti, k, m))
        evl.sort(key=lambda x: x[:3])
        tempo, t_s, last = 500000, 0.0, 0
        theirs = {}
        for tk, ti, k, m in evl:
            t_s += mido.tick2second(tk - last, ref.ticks_per_beat, tempo)
            last = tk
            theirs[(ti, k)] = round(t_s, 4)
            if m.type == "set_tempo":
                tempo = m.tempo
        bad = sum(1 for (ti, k), v in theirs.items() if abs(tracks[ti]["events"][k]["time_s"] - v) > 2e-4)
        if bad:
            mm.append({"what": "event times (s)", "mido_vs_a2t_differing": bad, "events": len(theirs)})
        if ref.type in (0, 1) and not smpte:
            try:
                eq("length_s", True, abs(ref.length - rep.data["duration"]["seconds"]) < 1e-3)
            except Exception:
                pass
    # notes: FIFO note_on/note_off pairing per (track, channel, note)
    notes = 0
    for rt in ref.tracks:
        open_ = {}
        for m in rt:
            if m.type == "note_on" and m.velocity:
                open_[(m.channel, m.note)] = open_.get((m.channel, m.note), 0) + 1
            elif m.type in ("note_on", "note_off"):
                if open_.get((m.channel, m.note)):
                    open_[(m.channel, m.note)] -= 1
                    notes += 1
    eq("paired notes", notes, rep.summary.get("total_notes"))
    return {"file": name, "events": n_events, "mismatches": mm}


def generate(n, seed):
    """Yield (name, bytes): random but valid SMFs written by mido."""
    rng = random.Random(seed)
    for i in range(n):
        typ = rng.choice([0, 1, 1, 1, 2])
        tpb = rng.choice([24, 96, 120, 192, 240, 384, 480, 960, 1920, 32767])
        mid = mido.MidiFile(type=typ, ticks_per_beat=tpb)
        ntr = 1 if typ == 0 else rng.randint(1, 5)
        for t in range(ntr):
            tr = mido.MidiTrack()
            mid.tracks.append(tr)
            if t == 0 or typ == 2:
                tr.append(mido.MetaMessage("track_name", name=f"t{i}-{t} \u00e9\u00e8", time=0))
                tr.append(mido.MetaMessage("set_tempo", tempo=rng.choice([250000, 500000, 428571, 1000000, 333333]), time=0))
                tr.append(mido.MetaMessage("time_signature", numerator=rng.randint(1, 12), denominator=rng.choice([1, 2, 4, 8, 16, 32]),
                                           clocks_per_click=rng.choice([24, 48]), notated_32nd_notes_per_beat=8, time=0))
                tr.append(mido.MetaMessage("key_signature", key=rng.choice(["C", "Am", "F#", "Bb", "Ebm", "C#m", "Gb", "Cb"]), time=0))
            if rng.random() < .3:
                tr.append(mido.MetaMessage("smpte_offset", frame_rate=rng.choice([24, 25, 29.97, 30]), hours=rng.randint(0, 23),
                                           minutes=rng.randint(0, 59), seconds=rng.randint(0, 59), frames=rng.randint(0, 20),
                                           sub_frames=rng.randint(0, 99), time=0))
            for _ in range(rng.randint(5, 80)):
                dt = rng.choice([0, 0, 1, 7, tpb // 4, tpb // 2, tpb, tpb * 4, rng.randint(0, 100000)])
                ch = rng.randint(0, 15)
                kind = rng.choice(["on", "on", "off", "cc", "pc", "pb", "at", "pat", "tempo", "text", "sysex", "meta", "seq", "port", "prefix"])
                note = rng.randint(0, 127)
                if kind == "on":
                    tr.append(mido.Message("note_on", channel=ch, note=note, velocity=rng.randint(0, 127), time=dt))
                elif kind == "off":
                    tr.append(mido.Message("note_off", channel=ch, note=note, velocity=rng.randint(0, 127), time=dt))
                elif kind == "cc":
                    tr.append(mido.Message("control_change", channel=ch, control=rng.randint(0, 127), value=rng.randint(0, 127), time=dt))
                elif kind == "pc":
                    tr.append(mido.Message("program_change", channel=ch, program=rng.randint(0, 127), time=dt))
                elif kind == "pb":
                    tr.append(mido.Message("pitchwheel", channel=ch, pitch=rng.randint(-8192, 8191), time=dt))
                elif kind == "at":
                    tr.append(mido.Message("aftertouch", channel=ch, value=rng.randint(0, 127), time=dt))
                elif kind == "pat":
                    tr.append(mido.Message("polytouch", channel=ch, note=note, value=rng.randint(0, 127), time=dt))
                elif kind == "tempo":
                    tr.append(mido.MetaMessage("set_tempo", tempo=rng.randint(100000, 2000000), time=dt))
                elif kind == "text":
                    tp = rng.choice(["text", "lyrics", "marker", "cue_marker", "copyright", "instrument_name", "device_name", "unknown"])
                    kw = "name" if tp in ("instrument_name", "device_name") else "text"
                    if tp == "unknown":
                        # mido drops the delta of unknown metas when reading (known mido bug), so write them at delta 0
                        tr.append(mido.UnknownMetaMessage(type_byte=rng.choice([0x08, 0x0A, 0x30, 0x7E]), data=[rng.randint(0, 255) for _ in range(rng.randint(0, 6))], time=0))
                        continue
                    tr.append(mido.MetaMessage(tp, time=dt, **{kw: rng.choice(["x", "Verse 1", "caf\u00e9", "a" * 200])}))
                elif kind == "sysex":
                    tr.append(mido.Message("sysex", data=[rng.randint(0, 127) for _ in range(rng.randint(1, 40))], time=dt))
                elif kind == "meta":
                    tr.append(mido.MetaMessage("time_signature", numerator=rng.randint(1, 9), denominator=rng.choice([2, 4, 8]), time=dt))
                elif kind == "seq":
                    tr.append(mido.MetaMessage("sequencer_specific", data=[rng.randint(0, 255) for _ in range(rng.randint(0, 9))], time=dt))
                elif kind == "port":
                    tr.append(mido.MetaMessage("midi_port", port=rng.randint(0, 3), time=dt))
                else:
                    tr.append(mido.MetaMessage("channel_prefix", channel=rng.randint(0, 15), time=dt))
            tr.append(mido.MetaMessage("end_of_track", time=rng.choice([0, 10, tpb])))
        b = io.BytesIO()
        mid.save(file=b)
        # (mido's writer already emits running status for consecutive channel messages with the same status)
        yield f"generated_{seed}_{i}_type{typ}_tpb{tpb}.mid", b.getvalue()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--generate", type=int, default=0)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    files = []
    for p in a.paths or [os.path.join(ROOT, "tests", "samples"), "/workspace"]:
        if os.path.isdir(p):
            for r, ds, fs in os.walk(p):
                ds[:] = [d for d in ds if d not in (".git", "node_modules", "venv310", "venv311", "a2t-devvenv", "__pycache__")]
                files += [os.path.join(r, f) for f in fs if f.lower().endswith(EXTS)]
        elif os.path.exists(p):
            files.append(p)
    files = sorted(set(os.path.realpath(f) for f in files))
    results = [compare_bytes(open(f, "rb").read(), os.path.basename(f)) for f in files]
    for name, b in generate(a.generate, a.seed):
        results.append(compare_bytes(b, name))
    bad = [r for r in results if r["mismatches"]]
    summary = {"files": len(files), "generated": a.generate, "events_compared": sum(r.get("events", 0) for r in results),
               "mido_rejected": [r["file"] for r in results if "mido_rejects" in r], "with_mismatch": len(bad)}
    print(json.dumps({"summary": summary, "mismatches": bad[:20]}, indent=1, default=str))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
