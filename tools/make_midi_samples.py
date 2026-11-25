"""Build MIDI test files with mido (an independent writer) and by hand."""
import os
import struct
import sys

import mido

out = sys.argv[1] if len(sys.argv) > 1 else "tests/samples/midi"
os.makedirs(out, exist_ok=True)

# 1. Format 1, 480 tpq, tempo change, time/key sigs, markers, lyrics, CC, pitch bend, sysex, drums
mid = mido.MidiFile(type=1, ticks_per_beat=480)
t0 = mido.MidiTrack(); mid.tracks.append(t0)
t0 += [mido.MetaMessage("track_name", name="Conductor", time=0),
       mido.MetaMessage("copyright", text="(c) a2t tests", time=0),
       mido.MetaMessage("set_tempo", tempo=500000, time=0),
       mido.MetaMessage("time_signature", numerator=3, denominator=4, time=0),
       mido.MetaMessage("key_signature", key="Em", time=0),
       mido.MetaMessage("smpte_offset", frame_rate=25, hours=1, minutes=2, seconds=3, frames=4, sub_frames=5, time=0),
       mido.MetaMessage("marker", text="Verse", time=0),
       mido.MetaMessage("set_tempo", tempo=400000, time=1440),  # bar 2 -> 150 BPM
       mido.MetaMessage("marker", text="Chorus", time=0),
       mido.MetaMessage("time_signature", numerator=4, denominator=4, time=1440),
       mido.MetaMessage("end_of_track", time=0)]
t1 = mido.MidiTrack(); mid.tracks.append(t1)
t1 += [mido.MetaMessage("track_name", name="Piano", time=0),
       mido.MetaMessage("instrument_name", name="Grand", time=0),
       mido.Message("program_change", channel=0, program=0, time=0),
       mido.Message("control_change", channel=0, control=7, value=100, time=0),
       mido.Message("control_change", channel=0, control=64, value=127, time=0),
       mido.Message("sysex", data=[0x7E, 0x7F, 0x09, 0x01], time=0),
       mido.Message("note_on", channel=0, note=60, velocity=90, time=0),
       mido.Message("note_on", channel=0, note=64, velocity=80, time=0),
       mido.Message("note_off", channel=0, note=60, velocity=40, time=480),
       mido.Message("note_on", channel=0, note=64, velocity=0, time=0),   # note-on vel 0 = off
       mido.Message("pitchwheel", channel=0, pitch=-2000, time=120),
       mido.Message("aftertouch", channel=0, value=33, time=0),
       mido.Message("polytouch", channel=0, note=67, value=44, time=0),
       mido.MetaMessage("lyrics", text="la", time=0),
       mido.Message("note_on", channel=0, note=67, velocity=100, time=0),
       mido.Message("note_off", channel=0, note=67, velocity=0, time=2400),
       mido.MetaMessage("end_of_track", time=0)]
t2 = mido.MidiTrack(); mid.tracks.append(t2)
t2 += [mido.MetaMessage("track_name", name="Drums", time=0)]
for i in range(8):
    t2.append(mido.Message("note_on", channel=9, note=36 if i % 2 == 0 else 38, velocity=110, time=0 if i == 0 else 240))
    t2.append(mido.Message("note_off", channel=9, note=36 if i % 2 == 0 else 38, velocity=0, time=240))
t2.append(mido.MetaMessage("end_of_track", time=0))
mid.save(os.path.join(out, "format1_full.mid"))

# 2. Format 0 single track
m0 = mido.MidiFile(type=0, ticks_per_beat=96)
tr = mido.MidiTrack(); m0.tracks.append(tr)
tr.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(90)))
for i, n in enumerate([60, 62, 64, 65, 67]):
    tr.append(mido.Message("note_on", channel=i % 3, note=n, velocity=64, time=0 if i == 0 else 0))
    tr.append(mido.Message("note_off", channel=i % 3, note=n, velocity=64, time=96))
tr.append(mido.MetaMessage("end_of_track"))
m0.save(os.path.join(out, "format0_scale.mid"))

# 3. Hand-built: running status, SMPTE division, unknown chunk, sequencer-specific, unterminated note
def vlq(n):
    b = [n & 0x7F]
    n >>= 7
    while n:
        b.insert(0, (n & 0x7F) | 0x80)
        n >>= 7
    return bytes(b)

trk = b"".join([
    vlq(0) + b"\xff\x03\x05Hand!",
    vlq(0) + b"\xff\x7f\x04\x00\x00\x41\x01",          # sequencer specific
    vlq(0) + b"\x90\x3c\x40",                          # note on C4
    vlq(10) + b"\x3e\x40",                             # running status: note on D4
    vlq(10) + b"\x3c\x00",                             # running status: C4 off
    vlq(200) + b"\xb0\x0a\x40",                        # pan
    vlq(0) + b"\xf7\x02\xf3\x01",                      # escape sequence
    vlq(16384) + b"\xff\x2f\x00",                      # 3-byte VLQ delta
])
smf = b"MThd" + struct.pack(">IHHH", 6, 0, 1, (0x100 - 25) << 8 | 40)   # SMPTE 25fps x 40
smf += b"XFIH" + struct.pack(">I", 4) + b"\xde\xad\xbe\xef"           # unknown chunk
smf += b"MTrk" + struct.pack(">I", len(trk)) + trk
open(os.path.join(out, "smpte_running_status.mid"), "wb").write(smf)

# 4. RMID wrapper around format0
raw = open(os.path.join(out, "format0_scale.mid"), "rb").read()
data = b"data" + struct.pack("<I", len(raw)) + raw + (b"\0" if len(raw) & 1 else b"")
rmid = b"RIFF" + struct.pack("<I", 4 + len(data)) + b"RMID" + data
open(os.path.join(out, "wrapped.rmi"), "wb").write(rmid)

# 5. Truncated file (damaged track)
open(os.path.join(out, "truncated.mid"), "wb").write(open(os.path.join(out, "format1_full.mid"), "rb").read()[:-20])
print("ok")
