"""Name tables for MIDI: General MIDI programs, drums, controllers."""

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def note_name(n: int) -> str:
    return f"{NOTE_NAMES[n % 12]}{n // 12 - 1}"


GM_PROGRAMS = [
    "Acoustic Grand Piano", "Bright Acoustic Piano", "Electric Grand Piano", "Honky-tonk Piano", "Electric Piano 1",
    "Electric Piano 2", "Harpsichord", "Clavinet", "Celesta", "Glockenspiel", "Music Box", "Vibraphone", "Marimba",
    "Xylophone", "Tubular Bells", "Dulcimer", "Drawbar Organ", "Percussive Organ", "Rock Organ", "Church Organ",
    "Reed Organ", "Accordion", "Harmonica", "Tango Accordion", "Acoustic Guitar (nylon)", "Acoustic Guitar (steel)",
    "Electric Guitar (jazz)", "Electric Guitar (clean)", "Electric Guitar (muted)", "Overdriven Guitar",
    "Distortion Guitar", "Guitar Harmonics", "Acoustic Bass", "Electric Bass (finger)", "Electric Bass (pick)",
    "Fretless Bass", "Slap Bass 1", "Slap Bass 2", "Synth Bass 1", "Synth Bass 2", "Violin", "Viola", "Cello",
    "Contrabass", "Tremolo Strings", "Pizzicato Strings", "Orchestral Harp", "Timpani", "String Ensemble 1",
    "String Ensemble 2", "Synth Strings 1", "Synth Strings 2", "Choir Aahs", "Voice Oohs", "Synth Choir",
    "Orchestra Hit", "Trumpet", "Trombone", "Tuba", "Muted Trumpet", "French Horn", "Brass Section", "Synth Brass 1",
    "Synth Brass 2", "Soprano Sax", "Alto Sax", "Tenor Sax", "Baritone Sax", "Oboe", "English Horn", "Bassoon",
    "Clarinet", "Piccolo", "Flute", "Recorder", "Pan Flute", "Blown Bottle", "Shakuhachi", "Whistle", "Ocarina",
    "Lead 1 (square)", "Lead 2 (sawtooth)", "Lead 3 (calliope)", "Lead 4 (chiff)", "Lead 5 (charang)",
    "Lead 6 (voice)", "Lead 7 (fifths)", "Lead 8 (bass + lead)", "Pad 1 (new age)", "Pad 2 (warm)",
    "Pad 3 (polysynth)", "Pad 4 (choir)", "Pad 5 (bowed)", "Pad 6 (metallic)", "Pad 7 (halo)", "Pad 8 (sweep)",
    "FX 1 (rain)", "FX 2 (soundtrack)", "FX 3 (crystal)", "FX 4 (atmosphere)", "FX 5 (brightness)",
    "FX 6 (goblins)", "FX 7 (echoes)", "FX 8 (sci-fi)", "Sitar", "Banjo", "Shamisen", "Koto", "Kalimba", "Bagpipe",
    "Fiddle", "Shanai", "Tinkle Bell", "Agogo", "Steel Drums", "Woodblock", "Taiko Drum", "Melodic Tom",
    "Synth Drum", "Reverse Cymbal", "Guitar Fret Noise", "Breath Noise", "Seashore", "Bird Tweet",
    "Telephone Ring", "Helicopter", "Applause", "Gunshot",
]

GM_DRUMS = {
    27: "High Q", 28: "Slap", 29: "Scratch Push", 30: "Scratch Pull", 31: "Sticks", 32: "Square Click",
    33: "Metronome Click", 34: "Metronome Bell", 35: "Acoustic Bass Drum", 36: "Bass Drum 1", 37: "Side Stick",
    38: "Acoustic Snare", 39: "Hand Clap", 40: "Electric Snare", 41: "Low Floor Tom", 42: "Closed Hi-Hat",
    43: "High Floor Tom", 44: "Pedal Hi-Hat", 45: "Low Tom", 46: "Open Hi-Hat", 47: "Low-Mid Tom",
    48: "Hi-Mid Tom", 49: "Crash Cymbal 1", 50: "High Tom", 51: "Ride Cymbal 1", 52: "Chinese Cymbal",
    53: "Ride Bell", 54: "Tambourine", 55: "Splash Cymbal", 56: "Cowbell", 57: "Crash Cymbal 2", 58: "Vibraslap",
    59: "Ride Cymbal 2", 60: "Hi Bongo", 61: "Low Bongo", 62: "Mute Hi Conga", 63: "Open Hi Conga",
    64: "Low Conga", 65: "High Timbale", 66: "Low Timbale", 67: "High Agogo", 68: "Low Agogo", 69: "Cabasa",
    70: "Maracas", 71: "Short Whistle", 72: "Long Whistle", 73: "Short Guiro", 74: "Long Guiro", 75: "Claves",
    76: "Hi Wood Block", 77: "Low Wood Block", 78: "Mute Cuica", 79: "Open Cuica", 80: "Mute Triangle",
    81: "Open Triangle", 82: "Shaker", 83: "Jingle Bell", 84: "Bell Tree", 85: "Castanets", 86: "Mute Surdo",
    87: "Open Surdo",
}

CONTROLLERS = {
    0: "Bank Select (MSB)", 1: "Modulation Wheel (MSB)", 2: "Breath Controller (MSB)", 4: "Foot Controller (MSB)",
    5: "Portamento Time (MSB)", 6: "Data Entry (MSB)", 7: "Channel Volume (MSB)", 8: "Balance (MSB)",
    10: "Pan (MSB)", 11: "Expression (MSB)", 12: "Effect Control 1 (MSB)", 13: "Effect Control 2 (MSB)",
    16: "General Purpose 1", 17: "General Purpose 2", 18: "General Purpose 3", 19: "General Purpose 4",
    32: "Bank Select (LSB)", 33: "Modulation Wheel (LSB)", 34: "Breath Controller (LSB)", 36: "Foot Controller (LSB)",
    37: "Portamento Time (LSB)", 38: "Data Entry (LSB)", 39: "Channel Volume (LSB)", 40: "Balance (LSB)",
    42: "Pan (LSB)", 43: "Expression (LSB)", 44: "Effect Control 1 (LSB)", 45: "Effect Control 2 (LSB)",
    64: "Sustain Pedal", 65: "Portamento On/Off", 66: "Sostenuto", 67: "Soft Pedal", 68: "Legato Footswitch",
    69: "Hold 2", 70: "Sound Variation", 71: "Timbre/Harmonic Intensity", 72: "Release Time", 73: "Attack Time",
    74: "Brightness/Cutoff", 75: "Decay Time", 76: "Vibrato Rate", 77: "Vibrato Depth", 78: "Vibrato Delay",
    79: "Sound Controller 10", 80: "General Purpose 5", 81: "General Purpose 6", 82: "General Purpose 7",
    83: "General Purpose 8", 84: "Portamento Control", 88: "High Resolution Velocity Prefix",
    91: "Reverb Send", 92: "Tremolo Depth", 93: "Chorus Send", 94: "Celeste/Detune Depth", 95: "Phaser Depth",
    96: "Data Increment", 97: "Data Decrement", 98: "NRPN (LSB)", 99: "NRPN (MSB)", 100: "RPN (LSB)",
    101: "RPN (MSB)", 120: "All Sound Off", 121: "Reset All Controllers", 122: "Local Control", 123: "All Notes Off",
    124: "Omni Mode Off", 125: "Omni Mode On", 126: "Mono Mode On", 127: "Poly Mode On",
}

META_TYPES = {
    0x00: "sequence_number", 0x01: "text", 0x02: "copyright", 0x03: "track_name", 0x04: "instrument_name",
    0x05: "lyric", 0x06: "marker", 0x07: "cue_point", 0x08: "program_name", 0x09: "device_name",
    0x20: "channel_prefix", 0x21: "midi_port", 0x2F: "end_of_track", 0x51: "set_tempo", 0x54: "smpte_offset",
    0x58: "time_signature", 0x59: "key_signature", 0x7F: "sequencer_specific",
}

KEYS_MAJOR = ["Cb", "Gb", "Db", "Ab", "Eb", "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#"]
KEYS_MINOR = ["Ab", "Eb", "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#", "G#", "D#", "A#"]

SYSEX_MANUFACTURERS = {
    0x01: "Sequential", 0x04: "Moog", 0x06: "Lexicon", 0x07: "Kurzweil", 0x0F: "Ensoniq", 0x10: "Oberheim",
    0x18: "E-mu", 0x40: "Kawai", 0x41: "Roland", 0x42: "Korg", 0x43: "Yamaha", 0x44: "Casio", 0x47: "Akai",
    0x7D: "Non-commercial", 0x7E: "Universal Non-Real Time", 0x7F: "Universal Real Time",
}
