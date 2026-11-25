import json
import os

import mido
import pytest

from a2t import convert_file
from a2t.markdown import render
from conftest import SAMPLES

D = os.path.join(SAMPLES, "midi")


def conv(name):
    return convert_file(os.path.join(D, name))


@pytest.mark.parametrize("name", ["format1_full.mid", "format0_scale.mid"])
def test_every_event_matches_mido(name):
    rep = conv(name)
    assert rep.format_id == "midi" and not rep.errors
    ref = mido.MidiFile(os.path.join(D, name))
    assert len(rep.data["tracks"]) == len(ref.tracks)
    for ours, theirs in zip(rep.data["tracks"], ref.tracks):
        assert len(ours["events"]) == len(theirs)
        tick = 0
        for e, m in zip(ours["events"], theirs):
            tick += m.time
            assert e["tick"] == tick
            assert e["delta"] == m.time
            if m.is_meta:
                assert e["type"] == "meta"
            else:
                # raw bytes match the message bytes (sysex: mido drops the length VLQ)
                if m.type == "sysex":
                    assert e["data_hex"] == bytes(m.data).hex() + "f7"
                else:
                    assert e["raw_hex"].endswith(bytes(m.bytes()[1:]).hex())
    assert rep.data["duration"]["seconds"] == pytest.approx(ref.length, abs=1e-4)


def test_tempo_map_and_meta_decoding():
    rep = conv("format1_full.mid")
    tm = rep.data["tempo_map"]
    assert [t["bpm"] for t in tm] == [120.0, 150.0]
    assert tm[1]["tick"] == 1440 and tm[1]["time_s"] == pytest.approx(1.5)
    s = rep.summary
    assert s["time_signatures"] == ["3/4", "4/4"]
    assert s["key_signatures"] == ["E minor"]
    ev0 = rep.data["tracks"][0]["events"]
    smpte = next(e for e in ev0 if e.get("meta_name") == "smpte_offset")
    assert (smpte["fps"], smpte["hours"], smpte["minutes"], smpte["seconds"], smpte["frames"], smpte["subframes"]) == (25, 1, 2, 3, 4, 5)
    assert [m["text"] for m in rep.data["markers"] if m["kind"] == "marker"] == ["Verse", "Chorus"]
    piano = rep.data["tracks"][1]
    assert piano["summary"]["name"] == "Piano"
    sx = next(e for e in piano["events"] if e["type"] == "sysex")
    assert sx["meaning"] == "GM System On"
    pb = next(e for e in piano["events"] if e["type"] == "pitch_bend")
    assert pb["value"] == -2000


def test_note_pairing():
    rep = conv("format1_full.mid")
    notes = rep.data["tracks"][1]["notes"]
    assert [(n["note"], n["start_tick"], n["end_tick"]) for n in notes] == [(60, 0, 480), (64, 0, 480), (67, 600, 3000)]
    assert notes[0]["release_velocity"] == 40
    drums = rep.data["tracks"][2]["notes"]
    assert len(drums) == 8 and drums[0]["drum"] == "Bass Drum 1" and drums[1]["drum"] == "Acoustic Snare"
    # second note: starts at tick 480 (120 bpm until 1440) -> 0.5 s
    assert drums[1]["start_s"] == pytest.approx(0.5)
    # after the tempo change at 1440 (1.5 s), tick 1920 is 1.5 + 480/480*0.4
    late = [d for d in drums if d["start_tick"] == 1920][0]
    assert late["start_s"] == pytest.approx(1.9)


def test_running_status_smpte_unknown_chunk():
    rep = conv("smpte_running_status.mid")
    assert rep.data["header"]["timing"] == "smpte"
    assert rep.data["header"]["smpte_fps"] == 25 and rep.data["header"]["ticks_per_frame"] == 40
    ev = rep.data["tracks"][0]["events"]
    assert [e.get("running_status") for e in ev if e["type"] == "note_on"] == [False, True, True]
    assert ev[-1]["meta_name"] == "end_of_track" and ev[-1]["delta"] == 16384
    assert ev[-1]["time_s"] == pytest.approx(16.604)
    unknown = [c for c in rep.data["chunks"] if c["id"] == "XFIH"]
    assert unknown and unknown[0]["payload"].data == b"\xde\xad\xbe\xef"
    assert any(e["type"] == "sysex_escape" for e in ev)
    seq = next(e for e in ev if e.get("meta_name") == "sequencer_specific")
    assert seq["manufacturer_id"] == "000041"
    assert rep.data["note_problems"] == [{"problem": "note_on_never_released", "tick": 10, "channel": 1, "note": 62, "track": 0}]


def test_rmid_wrapper():
    rep = conv("wrapped.rmi")
    assert rep.data["riff_wrapper"]["form"] == "RMID"
    assert rep.summary["total_notes"] == 5


def test_truncated_file_keeps_bytes():
    rep = conv("truncated.mid")
    assert rep.warnings
    tail = rep.data["tracks"][2]["events"][-1]
    assert tail["type"] == "undecoded_bytes" and len(tail["raw"]) > 0


def test_outputs_serialise():
    rep = conv("format1_full.mid")
    j = json.dumps(rep.to_json())
    assert "Piano" in j
    md = render(rep)
    assert "## Tempo map" in md and "Bass Drum 1" in md and "C4 (60)" in md
