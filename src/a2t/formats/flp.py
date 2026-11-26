"""FL Studio project (.flp) and FL state files (.fst/.fsc/... same FLhd/FLdt stream).

Event stream (little-endian): "FLhd" u32 6, i16 format, u16 channel_count,
u16 ppq, "FLdt" u32 size, then events. Event id ranges: 0-63 one byte,
64-127 two bytes, 128-191 four bytes, 192-255 LEB128 length + payload
(192-207 and 231/239/241 are text: UTF-16LE when FL >= 11.5, else ASCII).

Event meanings follow PyFLP (github.com/demberto/PyFLP, GPL-3.0) plus older
public FLP notes for ids PyFLP does not model. Every event is kept with its
offset, id, size and raw bytes, so unknown or partly decoded events lose
nothing; semantic decoding is layered on top and grouped into channels,
patterns, arrangements/playlist, mixer inserts/slots and plugins.
"""
from __future__ import annotations

import datetime
import struct

from .. import budget
from ..core import Blob, BinReader, Report
from ..markdown import esc, table
from ..registry import register

BYTE, WORD, DWORD, TEXT, DATA = 0, 64, 128, 192, 208
NEW_TEXT_IDS = (TEXT + 49, TEXT + 39, TEXT + 47)  # 241 ArrangementID.Name, 231 DisplayGroupID.Name, 239 TrackID.Name

FILE_FORMATS = {-1: "None", 0: "Project", 16: "Score", 24: "Automation", 32: "ChannelState", 48: "PluginState",
                49: "GeneratorState", 50: "FXState", 64: "InsertState", 80: "Patcher(probably)"}

CHANNEL_TYPES = {0: "Sampler", 2: "Native", 3: "Layer", 4: "Instrument", 5: "Automation"}
FILTER_TYPES = {0: "FastLP", 1: "LP", 2: "BP", 3: "HP", 4: "BS", 5: "LPx2", 6: "SVFLP", 7: "SVFLPx2"}
LFO_SHAPES = {0: "Sine", 1: "Triangle", 2: "Pulse"}
ARP_DIRECTIONS = {0: "Off", 1: "Up", 2: "Down", 3: "UpDownBounce", 4: "UpDownSticky", 5: "Random"}
STRETCH_MODES = {-1: "Stretch", 0: "Resample", 1: "E3Generic", 2: "E3Mono", 3: "SliceStretch", 4: "SliceMap", 5: "Auto",
                 6: "E2Generic", 7: "E2Transient", 8: "E2Mono", 9: "E2Speech"}
DECLICK = {0: "OutOnly", 1: "TransientNoBleeding", 2: "Transient", 3: "Generic", 4: "Smooth", 5: "Crossfade"}
TRACK_MOTION = {0: "Stay", 1: "OneShot", 2: "MarchWrap", 3: "MarchStay", 4: "MarchStop", 5: "Random", 6: "ExclusiveRandom"}
TRACK_PRESS = {0: "Retrigger", 1: "HoldStop", 2: "HoldMotion", 3: "Latch"}
TRACK_SYNC = {0: "Off", 1: "QuarterBeat", 2: "HalfBeat", 3: "Beat", 4: "TwoBeats", 5: "FourBeats", 6: "Auto"}
WRAPPER_PAGE = {0: "Editor", 1: "Settings", 3: "Sample", 4: "Envelope", 5: "Miscellaneous"}
PAN_LAW = {0: "Circular", 2: "Triangular"}
MIXER_PARAM_IDS = {0: "SlotEnabled", 1: "SlotMix", 192: "Volume", 193: "Pan", 194: "StereoSeparation", 208: "LowGain",
                   209: "MidGain", 210: "HighGain", 216: "LowFreq", 217: "MidFreq", 218: "HighFreq", 224: "LowQ",
                   225: "MidQ", 226: "HighQ"}
VST_EVENT_IDS = {1: "MIDI", 2: "Flags", 30: "IO", 31: "Inputs", 32: "Outputs", 50: "PluginInfo", 51: "FourCC", 52: "GUID",
                 53: "State", 54: "Name", 55: "PluginPath", 56: "Vendor", 57: "_57"}

FLAGS = {
    "insert": {1: "PolarityReversed", 2: "SwapLeftRight", 4: "EnableEffects", 8: "Enabled", 16: "DisableThreadedProcessing",
               32: "U5", 64: "DockMiddle", 128: "DockRight", 256: "U8", 512: "U9", 1024: "SeparatorShown", 2048: "Locked",
               4096: "Solo", 8192: "U13", 16384: "U14", 32768: "AudioTrack"},
    "note": {8: "Slide"},
    "fx": {1: "FadeStereo", 2: "Reverse", 4: "Clip", 256: "SwapStereo"},
    "sampler": {1: "Resample", 2: "LoadRegions", 4: "LoadSliceMarkers", 8: "UsesLoopPoints", 256: "KeepOnDisk"},
    "layer": {1: "Random", 2: "Crossfade"},
    "polyphony": {1: "Mono", 2: "Porta"},
    "envlfo": {1: "EnvelopeTempoSync", 2: "LFOTempoSync", 4: "Unknown", 32: "LFOPhaseRetrig"},
    "delay": {2: "PingPong", 4: "FatMode"},
    "wrapper": {1: "Visible", 2: "_Disabled", 4: "Detached", 16: "Generator", 32: "SmartDisable", 64: "ThreadedProcessing",
                128: "DemoMode", 256: "HideSettings", 512: "Minimized", 65536: "_DirectX", 131072: "_EditorSize"},
    "vst": {1: "SendPBRange", 2: "FixedSizeBuffers", 4: "NotifyRender", 8: "ProcessInactive", 32: "DontSendRelVelo",
            64: "DontNotifyChanges", 2048: "SendLoopPos", 4096: "AllowThreaded", 32768: "KeepFocus",
            65536: "DontKeepCPUState", 131072: "SendModX", 262144: "LoadBridged", 2097152: "ExternalWindow",
            8388608: "UpdateWhenHidden", 33554432: "DontResetOnTransport", 67108864: "DPIAwareBridged",
            268435456: "AcceptFileDrop", 536870912: "AllowSmartDisable", 1073741824: "ScaleEditor",
            2147483648: "DontUseTimeOffset"},
    "vst2": {1: "ProcessMaxSize", 2: "UseMaxFromHost"},
}


def flags(value: int, table_name: str) -> dict:
    t = FLAGS[table_name]
    names = [n for bit, n in t.items() if value & bit]
    unknown = value & ~sum(t)
    d = {"value": value, "set": names}
    if unknown:
        d["unknown_bits"] = hex(unknown)
    return d


# ------------------------------------------------------------ struct helpers

def seq(data: bytes, fields: list) -> dict:
    """Sequential optional fields (PyFLP c.Optional semantics); leftovers kept."""
    out: dict = {}
    pos = 0
    for name, kind, *conv in fields:
        if isinstance(kind, int):  # raw bytes of that size
            size = kind
        else:
            size = struct.calcsize("<" + kind)
        if pos + size > len(data):
            break
        chunk = data[pos : pos + size]
        pos += size
        if isinstance(kind, int):
            v = chunk.hex()
        else:
            v = struct.unpack("<" + kind, chunk)
            v = v[0] if len(v) == 1 else list(v)
        if conv:
            c = conv[0]
            try:
                v = c(v) if callable(c) else {"value": v, "name": c.get(v, f"unknown({v})")}
            except Exception:
                pass
        out[name] = v
    if pos < len(data):
        out["_extra_hex"] = data[pos:].hex()
    return out


def rgba(b: bytes) -> dict:
    return {"r": b[0], "g": b[1], "b": b[2], "a": b[3], "hex": "#%02x%02x%02x" % (b[0], b[1], b[2])} if len(b) >= 4 else {"raw": b.hex()}


def musical(v: int) -> dict:
    bars, rem = divmod(v, 768)
    beats, rem = divmod(rem, 48)
    return {"raw": v, "bars": bars, "beats": beats, "ticks": rem * 5}


def lognormal(v) -> dict:
    import math
    lo = v[0]
    val = 0.0 if lo == 0 else min(1.0, 2 ** (lo / 2 ** 12 - 15))
    return {"raw": v, "normalized": round(val, 6)}


def bool4(v: int) -> bool:
    return bool(v)


def delphi_time(days: float) -> str | None:
    try:
        return (datetime.datetime(1899, 12, 30) + datetime.timedelta(days=days)).isoformat()
    except (OverflowError, ValueError):
        return None


def d_timestamp(b: bytes, ctx) -> dict:
    created, spent = struct.unpack("<dd", b[:16])
    d = {"created_on_days": created, "created_on": delphi_time(created), "time_spent_days": spent,
         "time_spent_hms": str(datetime.timedelta(days=spent)) if 0 <= spent < 1e6 else None}
    if len(b) > 16:
        d["_extra_hex"] = b[16:].hex()
    return d


def d_notes(b: bytes, ctx) -> dict:
    notes = []
    for i in range(len(b) // 24):
        r = struct.unpack_from("<IHHIHHBBBBBBBB", b, i * 24)
        pos, fl, rack, length, key, group, fine, u1, rel, midich, pan, vel, mx, my = r
        notes.append({"position": pos, "flags": flags(fl, "note"), "rack_channel": rack, "length": length, "key": key,
                      "key_name_fl": _fl_note(key), "group": group, "fine_pitch": fine, "_u1": u1, "release": rel,
                      "midi_channel": midich, "pan": pan, "velocity": vel, "mod_x": mx, "mod_y": my})
    d = {"notes": notes}
    if len(b) % 24:
        d["_extra_hex"] = b[len(b) // 24 * 24 :].hex()
    return d


NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def _fl_note(k: int) -> str:
    # FL Studio names key 60 "C5" (octave = key // 12)
    return f"{NOTE_NAMES[k % 12]}{k // 12}"


def d_pattern_controllers(b: bytes, ctx) -> dict:
    items = []
    for i in range(len(b) // 12):
        pos, u1, u2, ch, fl, val = struct.unpack_from("<IBBBBf", b, i * 12)
        items.append({"position": pos, "_u1": u1, "_u2": u2, "channel": ch, "_flags": fl, "value": val})
    d = {"controllers": items}
    if len(b) % 12:
        d["_extra_hex"] = b[len(b) // 12 * 12 :].hex()
    return d


def d_playlist(b: bytes, ctx) -> dict:
    size = 60 if (len(b) % 60 == 0 and len(b) % 32 != 0) or ctx.get("fl_major", 0) >= 21 else 32
    if len(b) % size:
        size = 32 if len(b) % 32 == 0 else 60
    items = []
    for i in range(len(b) // size):
        o = i * size
        pos, base, idx, length, trv, group = struct.unpack_from("<IHHIHH", b, o)
        u1 = b[o + 16 : o + 18].hex()
        iflags, = struct.unpack_from("<H", b, o + 18)
        u2 = b[o + 20 : o + 24].hex()
        so, eo = struct.unpack_from("<ff", b, o + 24)
        it = {"position": pos, "pattern_base": base, "item_index": idx, "length": length, "track_rvidx": trv,
              "track": 499 - trv, "group": group, "_u1": u1, "item_flags": iflags, "_u2": u2,
              "start_offset": so, "end_offset": eo}
        if idx > base:
            it["kind"] = "pattern"
            it["pattern"] = idx - base
        else:
            it["kind"] = "channel_clip"
            it["channel"] = idx
        if size == 60:
            it["_u3"] = b[o + 32 : o + 60].hex()
        items.append(it)
    d = {"item_size": size, "items": items}
    if len(b) % size:
        d["_extra_hex"] = b[len(b) // size * size :].hex()
    return d


def d_mixer_params(b: bytes, ctx) -> dict:
    items = []
    for i in range(len(b) // 12):
        u4 = b[i * 12 : i * 12 + 4].hex()
        pid, u1, chd, msg = struct.unpack_from("<BBHi", b, i * 12 + 4)
        it = {"_u4": u4, "id": pid, "_u1": u1, "channel_data": chd, "insert": (chd >> 6) & 0x7F, "slot": chd & 0x3F, "msg": msg}
        if pid in MIXER_PARAM_IDS:
            it["param"] = MIXER_PARAM_IDS[pid]
        elif 64 <= pid < 192:
            it["param"] = f"RouteVol(to insert {pid - 64})"
        else:
            it["param"] = f"unknown({pid})"
        items.append(it)
    d = {"params": items}
    if len(b) % 12:
        d["_extra_hex"] = b[len(b) // 12 * 12 :].hex()
    return d


def d_routing(b: bytes, ctx) -> dict:
    return {"routes_to_inserts": [i for i, x in enumerate(b) if x], "raw": [bool(x) for x in b]}


def d_automation(b: bytes, ctx) -> dict:
    d: dict = {}
    if len(b) < 21:
        return {"_raw_hex": b.hex()}
    d["_u1"] = b[0:4].hex()
    d["lfo_amount"], = struct.unpack_from("<i", b, 4)
    d["_u2"], d["_u3"], d["_u4"], d["_u5"] = b[8:9].hex(), b[9:11].hex(), b[11:13].hex(), b[13:17].hex()
    n, = struct.unpack_from("<I", b, 17)
    pts = []
    pos = 21
    x = 0.0
    for i in range(n):
        if pos + 24 > len(b):
            break
        off, val, tension = struct.unpack_from("<ddf", b, pos)
        x = off if i == 0 else x + off
        pts.append({"offset": off, "position": x, "value": val, "tension": tension, "_u1": b[pos + 20 : pos + 24].hex()})
        pos += 24
    d["point_count"] = n
    d["points"] = pts
    if pos < len(b):
        d["_u6_hex"] = b[pos:].hex()
    return d


def d_vst(b: bytes) -> dict:
    out: dict = {}
    if len(b) < 4:
        return {"_raw_hex": b.hex()}
    out["type"], = struct.unpack_from("<I", b, 0)
    pos = 4
    evs = []
    while pos + 12 <= len(b):
        eid, ln = struct.unpack_from("<IQ", b, pos)
        pos += 12
        payload = b[pos : pos + ln]
        pos += ln
        e: dict = {"id": eid, "name": VST_EVENT_IDS.get(eid, f"unknown({eid})"), "length": ln}
        if eid in (51, 54, 55, 56):
            e["text"] = payload.decode("utf-8", "replace")
        elif eid == 1:
            e.update(seq(payload, [("input", "i"), ("output", "i"), ("pb_range", "I")]))
        elif eid == 2:
            e.update(seq(payload, [("_u1", 9), ("flags", "I", lambda v: flags(v, "vst")), ("flags2", "I", lambda v: flags(v, "vst2")),
                                   ("_u2", 5), ("fast_idle", "?")]))
        elif eid == 52:
            e["guid_hex"] = payload.hex()
        if eid == 53:
            e["state"] = Blob(payload, None, "VST plugin state (chunk)")
        elif "text" not in e and eid not in (1, 2):
            e["data_hex"] = payload.hex()
        evs.append(e)
    out["events"] = evs
    if pos < len(b):
        out["_extra_hex"] = b[pos:].hex()
    return out


NATIVE_PLUGINS = {
    "BooBass": lambda b: seq(b[4:] if len(b) == 16 else b, [("bass", "I"), ("mid", "I"), ("high", "I")]),
    "Fruit Kick": lambda b: seq(b, [("_u1", 4), ("max_freq", "i"), ("min_freq", "i"), ("freq_decay", "I"), ("amp_decay", "I"),
                                    ("click", "I"), ("distortion", "I"), ("_u2", 4)]),
    "Fruity Balance": lambda b: seq(b, [("pan", "I"), ("volume", "I")]),
    "Fruity Blood Overdrive": lambda b: seq(b[4:] if len(b) == 36 else b, [("pre_band", "I"), ("color", "I"), ("pre_amp", "I"),
                                        ("x100", "I", bool4), ("post_filter", "I"), ("post_gain", "I"), ("_u1", 4), ("_u2", 4)]),
    "Fruity Center": lambda b: seq(b[4:] if len(b) == 8 else b, [("enabled", "I", bool4)]),
    "Fruity Fast Dist": lambda b: seq(b, [("pre", "I"), ("threshold", "I"), ("kind", "I", {0: "A", 1: "B"}), ("mix", "I"), ("post", "I")]),
    "Fruity Send": lambda b: seq(b, [("pan", "i"), ("dry", "I"), ("volume", "I"), ("send_to", "i")]),
    "Fruity Soft Clipper": lambda b: seq(b, [("threshold", "I"), ("post", "I")]),
    "Fruity Stereo Enhancer": lambda b: seq(b, [("pan", "i"), ("volume", "I"), ("stereo_separation", "I"), ("phase_offset", "I"),
                                                ("effect_position", "I", {0: "pre", 1: "post"}),
                                                ("phase_inversion", "I", {0: "none", 1: "left", 2: "right"})]),
    "Plucked!": lambda b: seq(b, [("decay", "I"), ("color", "I"), ("normalize", "I", bool4), ("gate", "I", bool4), ("widen", "I", bool4)]),
    "Soundgoodizer": lambda b: seq(b[4:] if len(b) == 12 else b, [("mode", "I", {0: "A", 1: "B", 2: "C", 3: "D"}), ("amount", "I")]),
    "Fruity NoteBook 2": None,  # handled below
}


def d_notebook(b: bytes) -> dict:
    r = BinReader(b)
    out = {"_u1": r.read(4).hex(), "active_page": r.u32(), "pages": []}
    while r.remaining >= 4:
        idx = r.i32()
        if idx == -1:
            break
        ln = r.leb128()
        out["pages"].append({"index": idx, "text": r.read(ln * 2).decode("utf-16-le", "replace")})
    if r.remaining:
        out["editable"] = bool(r.u8())
    if r.remaining:
        out["_extra_hex"] = r.read(r.remaining).hex()
    return out


def d_plugin_data(b: bytes, ctx) -> dict:
    name = ctx.get("plugin_internal_name")
    d: dict = {"plugin_internal_name": name}
    try:
        if name == "Fruity Wrapper":
            d["vst"] = d_vst(b)
        elif name == "Fruity NoteBook 2":
            d["notebook"] = d_notebook(b)
        elif name in NATIVE_PLUGINS and NATIVE_PLUGINS[name]:
            d["params"] = NATIVE_PLUGINS[name](b)
        else:
            d["note"] = "native plugin state not modelled; kept raw"
    except Exception as e:
        d["decode_error"] = str(e)
    return d


def d_wrapper(b: bytes, ctx) -> dict:
    d = _wrapper_fields(b)
    if len(b) >= 8:
        a, slot = struct.unpack_from("<II", b, 0)
        d["_u1_interpreted"] = {"u32_0 (insert+1 in mixer / channel id)": a, "u32_1 (slot index in mixer)": slot}
    return d


def _wrapper_fields(b: bytes) -> dict:
    return seq(b, [("_u1", 16), ("flags", "H", lambda v: flags(v, "wrapper")), ("_u2", 2), ("page", "B", WRAPPER_PAGE),
                   ("_u3", 23), ("width", "I"), ("height", "I")])


def d_track(b: bytes, ctx) -> dict:
    return seq(b, [("iid", "I"), ("color", "I", lambda v: rgba(struct.pack("<I", v))), ("icon", "I"), ("enabled", "?"),
                   ("height", "f", lambda v: {"raw": v, "percent": round(v * 100)}), ("locked_height", "i"), ("content_locked", "?"),
                   ("motion", "I", TRACK_MOTION), ("press", "I", TRACK_PRESS), ("trigger_sync", "I", TRACK_SYNC),
                   ("queued", "I", bool4), ("tolerant", "I", bool4), ("position_sync", "I", TRACK_SYNC), ("grouped", "?"), ("locked", "?")])


S = lambda fields: (lambda b, ctx: seq(b, fields))  # noqa: E731

STRUCTS = {
    209: S([("feedback", "I"), ("pan", "i"), ("pitch_shift", "i"), ("echoes", "I"), ("time", "I")]),
    212: d_wrapper,
    213: d_plugin_data,
    215: S([("_u1", 9), ("fx.remove_dc", "?"), ("delay.flags", "B", lambda v: flags(v, "delay")), ("keyboard.main_pitch", "?"),
            ("_u2", 28), ("arp.direction", "I", ARP_DIRECTIONS), ("arp.range", "I"), ("arp.chord", "I"), ("arp.time", "f"),
            ("arp.gate", "f"), ("arp.slide", "?"), ("_u3", 1), ("time.full_porta", "?"), ("keyboard.add_root", "?"),
            ("time.gate", "H"), ("_u4", 2), ("keyboard.key_region", "II"), ("_u5", 4), ("fx.normalize", "?"), ("fx.inverted", "?"),
            ("_u6", 1), ("content.declick_mode", "B", DECLICK), ("fx.crossfade", "I"), ("fx.trim", "I"), ("arp.repeat", "I"),
            ("stretching.time", "I", musical), ("stretching.pitch", "i"),
            ("stretching.multiplier", "i", lambda v: {"raw": v, "value": 2 ** (v / 10000)}),
            ("stretching.mode", "i", STRETCH_MODES), ("_u7", 21), ("fx.start", "HH", lognormal), ("_u8", 4),
            ("fx.length", "HH", lognormal), ("_u9", 3), ("playback.start_offset", "I"), ("_u10", 5), ("fx.fix_trim", "?")]),
    217: S([("start", "I"), ("end", "I")]),
    218: S([("flags", "i", lambda v: flags(v & 0xFFFFFFFF, "envlfo")), ("envelope.enabled", "i"), ("envelope.predelay", "i"),
            ("envelope.attack", "i"), ("envelope.hold", "i"), ("envelope.decay", "i"), ("envelope.sustain", "i"),
            ("envelope.release", "i"), ("envelope.amount", "i"), ("lfo.predelay", "I"), ("lfo.attack", "I"), ("lfo.amount", "i"),
            ("lfo.speed", "I"), ("lfo.shape", "i", LFO_SHAPES), ("envelope.attack_tension", "i"), ("envelope.decay_tension", "i"),
            ("envelope.release_tension", "i")]),
    219: S([("pan", "i"), ("volume", "I"), ("pitch_shift", "i"), ("filter.mod_x", "I"), ("filter.mod_y", "I"), ("filter.type", "I", FILTER_TYPES)]),
    221: S([("max", "I"), ("slide", "I"), ("flags", "B", lambda v: flags(v, "polyphony"))]),
    223: d_pattern_controllers,
    224: d_notes,
    225: d_mixer_params,
    227: S([("_u1", 2), ("_u2", "B"), ("_u3", "B"), ("parameter_data", "H"), ("destination_data", "h"), ("_u4", 8), ("_u5", 4)]),
    228: S([("middle_value", "I"), ("pan", "i"), ("mod_x", "i"), ("mod_y", "i")]),
    229: S([("pan", "i"), ("volume", "I"), ("_u1", "I"), ("mod_x", "i"), ("mod_y", "i")]),
    233: d_playlist,
    234: d_automation,
    235: d_routing,
    236: S([("_u1", 4), ("flags", "I", lambda v: flags(v, "insert")), ("_u2", 4)]),
    237: d_timestamp,
    238: d_track,
}

# id -> (group, name, scalar kind). Names from PyFLP; "legacy:" names from older FLP notes.
EVENTS = {
    0: ("channel", "IsEnabled", "bool"), 2: ("channel", "_VolByte", "u8"), 3: ("channel", "_PanByte", "u8"),
    1: ("legacy", "legacy:NoteOn", "u8"), 4: ("legacy", "legacy:MIDIChan", "u8"), 5: ("legacy", "legacy:MIDINote", "u8"),
    6: ("legacy", "legacy:MIDIPatch", "u8"), 7: ("legacy", "legacy:MIDIBank", "u8"),
    9: ("project", "LoopActive", "bool"), 10: ("project", "ShowInfo", "bool"), 11: ("rack", "Swing", "u8"),
    12: ("project", "_Volume", "u8"), 13: ("rack", "_FitToSteps", "u8"), 14: ("legacy", "legacy:Pitchable", "u8"),
    15: ("channel", "Zipped", "bool"), 16: ("legacy", "legacy:DelayFlags", "u8"), 17: ("arrangements", "TimeSigNum", "u8"),
    18: ("arrangements", "TimeSigBeat", "u8"), 19: ("legacy", "legacy:UseLoopPoints", "u8"), 20: ("channel", "PingPongLoop", "bool"),
    21: ("channel", "Type", "u8"), 22: ("channel", "RoutedTo", "i8"), 23: ("project", "PanLaw", "u8"),
    26: ("pattern", "Looped", "bool"), 28: ("project", "Licensed", "bool"), 29: ("mixer", "APDC", "bool"),
    30: ("patterns", "PlayTruncatedNotes", "bool"), 32: ("channel", "IsLocked", "bool"),
    33: ("timemarker", "Numerator", "u8"), 34: ("timemarker", "Denominator", "u8"),
    64: ("channel", "New", "u16"), 65: ("pattern", "New", "u16"), 66: ("project", "_TempoCoarse", "u16"),
    67: ("patterns", "CurrentlySelected", "u16"), 68: ("legacy", "legacy:PatData", "u16"), 69: ("channel", "FreqTilt", "u16"),
    70: ("channel", "FXFlags", "u16"), 71: ("channel", "Cutoff", "u16"), 72: ("channel", "_VolWord", "u16"),
    73: ("channel", "_PanWord", "u16"), 74: ("channel", "Preamp", "u16"), 75: ("channel", "FadeOut", "u16"),
    76: ("channel", "FadeIn", "u16"), 77: ("legacy", "legacy:DotNote", "u16"), 78: ("legacy", "legacy:DotPitch", "u16"),
    79: ("legacy", "legacy:DotMix", "u16"), 80: ("project", "Pitch", "i16"), 81: ("legacy", "legacy:RandChan", "u16"),
    82: ("legacy", "legacy:MixChan", "u16"), 83: ("channel", "Resonance", "u16"), 84: ("legacy", "legacy:OldSongLoopPos", "u16"),
    85: ("channel", "StereoDelay", "u16"), 86: ("channel", "Pogo", "u16"), 87: ("legacy", "legacy:DotFRes", "u16"),
    88: ("legacy", "legacy:DotFCut", "u16"), 89: ("channel", "TimeShift", "u16"), 90: ("legacy", "legacy:LoopEndBar", "u16"),
    91: ("legacy", "legacy:Dot", "u16"), 92: ("legacy", "legacy:DotShift", "u16"), 93: ("project", "_TempoFine", "u16"),
    94: ("channel", "Children", "u16"), 95: ("insert", "Icon", "i16"), 96: ("legacy", "legacy:DotRel", "u16"),
    97: ("channel", "Swing", "u16"), 98: ("slot", "Index", "u16"), 99: ("arrangement", "New", "u16"),
    100: ("arrangements", "Current", "u16"),
    128: ("plugin", "Color", "color"), 129: ("legacy", "legacy:PLItem", "u32"), 130: ("legacy", "legacy:Echo", "u32"),
    131: ("channel", "RingMod", "u16x2"), 132: ("channel", "CutGroup", "u16x2"), 133: ("rack", "WindowHeight", "u32"),
    135: ("channel", "RootNote", "u32"), 136: ("legacy", "legacy:Reserved136", "u32"), 137: ("legacy", "legacy:MainResCut", "u32"),
    138: ("channel", "DelayModXY", "u16x2"), 139: ("channel", "Reverb", "u32"), 140: ("channel", "_StretchTime", "f32"),
    141: ("legacy", "legacy:SSNote", "u32"), 142: ("channel", "FineTune", "i32"), 143: ("channel", "SamplerFlags", "u32"),
    144: ("channel", "LayerFlags", "u32"), 145: ("channel", "GroupNum", "i32"), 146: ("project", "CurGroupId", "i32"),
    147: ("insert", "Output", "i32"), 148: ("timemarker", "Position", "u32"), 149: ("insert", "Color", "color"),
    150: ("pattern", "Color", "color"), 151: ("legacy", "legacy:PatAutoMode", "u32"), 152: ("arrangements", "_LoopPos", "u16x2"),
    153: ("channel", "AUSampleRate", "u32"), 154: ("insert", "Input", "i32"), 155: ("plugin", "Icon", "u32"),
    156: ("project", "Tempo", "u32"), 159: ("project", "FLBuild", "u32"), 160: ("pattern", "ChannelIID", "u32"),
    161: ("pattern", "_161", "i32"), 162: ("pattern", "_162", "u32"), 164: ("pattern", "Length", "u32"),
    192: ("channel", "_Name", "text"), 193: ("pattern", "Name", "text"), 194: ("project", "Title", "text"),
    195: ("project", "Comments", "text"), 196: ("channel", "SamplePath", "text"), 197: ("project", "Url", "text"),
    198: ("project", "_RTFComments", "text"), 199: ("project", "FLVersion", "ascii"), 200: ("project", "Licensee", "text"),
    201: ("plugin", "InternalName", "text"), 202: ("project", "DataPath", "text"), 203: ("plugin", "Name", "text"),
    204: ("insert", "Name", "text"), 205: ("timemarker", "Name", "text"), 206: ("project", "Genre", "text"),
    207: ("project", "Artists", "text"), 208: ("legacy", "legacy:MIDICtrls", "data"), 209: ("channel", "Delay", "struct"),
    210: ("legacy", "legacy:TS404Params", "data"), 211: ("legacy", "legacy:DelayLine", "data"),
    212: ("plugin", "Wrapper", "struct"), 213: ("plugin", "Data", "struct"), 214: ("legacy", "legacy:Reserved214", "data"),
    215: ("channel", "Parameters", "struct"), 216: ("legacy", "legacy:CtrlRecChan", "data"),
    217: ("arrangements", "PLSelection", "struct"), 218: ("channel", "EnvelopeLFO", "struct"),
    219: ("channel", "Levels", "struct"), 220: ("legacy", "legacy:ChanFilter", "data"), 221: ("channel", "Polyphony", "struct"),
    222: ("legacy", "legacy:NoteRecChan", "data"), 223: ("pattern", "Controllers", "struct"), 224: ("pattern", "Notes", "struct"),
    225: ("mixer", "Params", "struct"), 226: ("controller", "MIDI", "data"), 227: ("controller", "Remote", "struct"),
    228: ("channel", "Tracking", "struct"), 229: ("channel", "LevelAdjusts", "struct"), 231: ("displaygroup", "Name", "text"),
    233: ("arrangement", "Playlist", "struct"), 234: ("channel", "Automation", "struct"), 235: ("insert", "Routing", "struct"),
    236: ("insert", "Flags", "struct"), 237: ("project", "Timestamp", "struct"), 238: ("track", "Data", "struct"),
    239: ("track", "Name", "text"), 241: ("arrangement", "Name", "text"),
}


VALID_PPQS = (24, 48, 72, 96, 120, 144, 168, 192, 384, 768, 960)


def deobfuscate_licensee(text: str) -> str:
    """FL stores the licensee name lightly scrambled (algorithm from PyFLP)."""
    out = []
    for idx, ch in enumerate(text):
        for num in (ord(ch) - 26 + idx, ord(ch) + 49 + idx):
            if 0 <= num < 0x110000 and chr(num).isalnum():
                out.append(chr(num))
                break
    return "".join(out)


def kind_for(i: int) -> str:
    return "byte" if i < WORD else "word" if i < DWORD else "dword" if i < TEXT else "text" if i < DATA or i in NEW_TEXT_IDS else "data"


def scalar(kind: str, b: bytes):
    if kind == "bool":
        return bool(b[0])
    if kind == "u8":
        return b[0]
    if kind == "i8":
        return struct.unpack("<b", b)[0]
    if kind == "u16":
        return struct.unpack("<H", b)[0]
    if kind == "i16":
        return struct.unpack("<h", b)[0]
    if kind == "u32":
        return struct.unpack("<I", b)[0]
    if kind == "i32":
        return struct.unpack("<i", b)[0]
    if kind == "f32":
        return struct.unpack("<f", b)[0]
    if kind == "u16x2":
        return list(struct.unpack("<HH", b))
    if kind == "color":
        return rgba(b)
    raise ValueError(kind)


def decode_text(b: bytes, unicode: bool | None) -> tuple[str, str]:
    if unicode is None:  # guess
        unicode = len(b) >= 2 and b[1:2] == b"\0"
    if unicode:
        return b.decode("utf-16-le", "replace").rstrip("\0"), "utf-16-le"
    return b.decode("latin-1").rstrip("\0"), "ascii"


# ------------------------------------------------------------ parsing

def parse_flp(data: bytes, rep: Report) -> dict:
    r = BinReader(data)
    hdr: dict = {}
    magic = r.read(4)
    if magic != b"FLhd":
        raise ValueError("missing FLhd magic")
    hsize = r.u32()
    if hsize > r.remaining:
        raise ValueError(f"FLhd declares {hsize} header bytes but only {r.remaining} remain")
    hb = r.read(hsize)
    fmt, nch, ppq = struct.unpack_from("<hHH", hb.ljust(6, b"\0"))
    hdr = {"magic": "FLhd", "header_size": hsize, "format": fmt, "format_name": FILE_FORMATS.get(fmt, "unknown"),
           "channel_count": nch, "ppq": ppq}
    if fmt not in FILE_FORMATS:
        rep.warn(f"unknown file format value {fmt}")
    if ppq not in VALID_PPQS:
        rep.warn(f"unusual PPQ {ppq} (FL uses {VALID_PPQS})")
    if hsize != 6:
        rep.warn(f"unusual FLhd size {hsize}")
        hdr["header_extra"] = Blob(hb[6:], 8 + 6)
    dmagic = r.read(4)
    dsize = r.u32()
    hdr["data_magic"] = dmagic.decode("latin-1")
    hdr["data_size"] = dsize
    if dmagic != b"FLdt":
        rep.warn(f"expected FLdt, found {dmagic!r}")
    start = r.pos
    end = start + dsize
    if end != len(data):
        rep.warn(f"FLdt size {dsize} disagrees with file size (events end at {end}, file is {len(data)} bytes)")
        end = min(end, len(data)) if end > len(data) else end
    events = []
    unicode = None
    ctx: dict = {"fl_major": 0}
    r.end = end
    while not r.eof():
        off = r.pos
        if len(events) >= budget.MAX_EVENTS:
            budget.note(rep, "decoded FLP events per file", budget.MAX_EVENTS, offset=off, kept="rest of the event stream as raw bytes")
            events.append({"index": len(events), "offset": off, "id": None, "group": "budget", "name": "UndecodedTail",
                           "kind": "undecoded_tail", "size": end - off, "raw": Blob(data[off:end], off, "event stream not decoded (event budget)")})
            break
        try:
            eid = r.u8()
            k = kind_for(eid)
            if k == "byte":
                payload = r.read(1)
            elif k == "word":
                payload = r.read(2)
            elif k == "dword":
                payload = r.read(4)
            else:
                ln = r.leb128()
                payload = r.read(ln)
        except Exception as e:
            rep.warn(f"event stream truncated at offset {off}: {e}")
            rep.errors.append({"converter": "flp", "offset": off, "error": f"event stream truncated: {e}; {end - off} raw bytes kept"})
            events.append({"index": len(events), "offset": off, "id": None, "group": "damaged", "name": "UndecodableTail",
                           "kind": "undecodable_tail", "size": end - off, "raw": Blob(data[off:end], off, "undecodable tail")})
            break
        group, name, sk = EVENTS.get(eid, ("unknown", f"Unknown{eid}", None))
        ev: dict = {"index": len(events), "offset": off, "id": eid, "group": group, "name": name, "kind": k, "size": len(payload)}
        try:
            if eid == 199:
                v = payload.decode("ascii", "replace").rstrip("\0")
                ev["value"] = v
                parts = [int(p) for p in v.split(".") if p.isdigit()]
                unicode = parts[:2] >= [11, 5]
                ctx["fl_major"] = parts[0] if parts else 0
                ev["strings_are_utf16"] = unicode
            elif k == "text":
                ev["value"], ev["encoding"] = decode_text(payload, unicode)
                if eid == 201:
                    ctx["plugin_internal_name"] = ev["value"]
            elif eid in STRUCTS:
                ev["value"] = STRUCTS[eid](payload, ctx)
            elif sk and sk not in ("data", "struct", "text", "ascii"):
                ev["value"] = scalar(sk, payload)
            elif sk is None and k in ("byte", "word", "dword"):
                ev["value"] = int.from_bytes(payload, "little")
                ev["value_note"] = "unknown event id; shown as unsigned little-endian integer"
            if eid == 200 and isinstance(ev.get("value"), str):
                ev["deobfuscated"] = deobfuscate_licensee(ev["value"])
            if eid == 156 and "value" in ev:
                ev["bpm"] = ev["value"] / 1000
            if eid == 21 and "value" in ev:
                ev["meaning"] = CHANNEL_TYPES.get(ev["value"], "unknown")
            if eid == 23 and "value" in ev:
                ev["meaning"] = PAN_LAW.get(ev["value"], "unknown")
            if eid in (143, 144, 70) and "value" in ev:
                ev["flags"] = flags(ev["value"], {143: "sampler", 144: "layer", 70: "fx"}[eid])
            if eid == 64:
                ctx["plugin_internal_name"] = None
        except Exception as e:
            ev["decode_error"] = f"{type(e).__name__}: {e}"
        # raw payload always kept (small values as hex, large as blob)
        if len(payload) <= 64:
            ev["raw_hex"] = payload.hex()
        else:
            ev["raw"] = Blob(payload, off + (r.pos - off - len(payload)), f"event {eid} payload")
        events.append(ev)
    if end < len(data):
        rep.unparsed.append(Blob(data[end:], end, "bytes after FLdt chunk"))
    return {"header": hdr, "events": events}


def build_model(hdr: dict, events: list[dict]) -> dict:
    """Group the flat event list into FL Studio entities."""
    project: dict = {}
    channels: list = []
    patterns: dict = {}
    arrangements: list = []
    mixer = {"inserts": [], "params": None, "apdc": None}
    display_groups: list = []
    controllers: list = []
    unknown: list = []
    state_plugins: list = []
    cur_ch = cur_pat = cur_arr = None
    cur_track = None
    cur_marker = None
    section = "project"
    ins = None
    slot_events: list = []

    def new_insert():
        return {"index": len(mixer["inserts"]) - 1, "events": [], "slots": [], "name": None}

    def plugin_target():
        if section == "mixer":
            return None
        return cur_ch

    for ev in events:
        g, n, v = ev["group"], ev["name"], ev.get("value")
        ref = ev["index"]
        if g == "pattern" and n == "New":
            section = "pattern"
            cur_pat = patterns.setdefault(v, {"index": v, "events": [], "notes": [], "controllers": []})
            cur_pat["events"].append(ref)
            continue
        if g == "channel" and n == "New":
            section = "channel"
            cur_ch = {"index": v, "events": [], "plugin": {}}
            channels.append(cur_ch)
            cur_ch["events"].append(ref)
            continue
        if g == "arrangement" and n == "New":
            section = "arrangement"
            cur_arr = {"index": v, "events": [], "playlist": [], "tracks": [], "time_markers": []}
            arrangements.append(cur_arr)
            continue
        if g in ("insert", "slot", "mixer") and section != "mixer":
            section = "mixer"
            ins = new_insert()
            mixer["inserts"].append(ins)
        if section == "mixer" and g in ("insert", "slot", "plugin"):
            if ins is None:
                ins = new_insert()
                mixer["inserts"].append(ins)
            ins["events"].append(ref)
            if g == "plugin":
                slot_events.append(ev)
            elif g == "slot" and n == "Index":
                # The plugin events of a slot come right before its SlotID.Index
                # event (confirmed by the slot number inside each Wrapper event).
                slot = {"index": v & 0xFF if isinstance(v, int) else v, "index_raw": v, "plugin": {}}
                for pe in slot_events:
                    _plugin_field(slot["plugin"], pe)
                ins["slots"].append(slot)
                slot_events = []
            elif n == "Name":
                ins["name"] = v
            elif n == "Color":
                ins["color"] = v
            elif n == "Icon":
                ins["icon"] = v
            elif n == "Flags":
                ins["flags"] = v.get("flags") if isinstance(v, dict) else v
            elif n == "Routing":
                ins["routes_to"] = v.get("routes_to_inserts") if isinstance(v, dict) else v
            elif n == "Input":
                ins["input"] = v
            elif n == "Output":
                ins["output"] = v
                ins = new_insert()
                mixer["inserts"].append(ins)
            continue
        if g == "mixer":
            if n == "Params":
                mixer["params"] = v
            elif n == "APDC":
                mixer["apdc"] = v
            continue
        if g == "pattern" and cur_pat is not None:
            cur_pat["events"].append(ref)
            if n == "Notes":
                cur_pat["notes"].extend(v.get("notes", []) if isinstance(v, dict) else [])
            elif n == "Controllers":
                cur_pat["controllers"].extend(v.get("controllers", []) if isinstance(v, dict) else [])
            else:
                _put(cur_pat, _snake(n), v)
            continue
        if g == "channel" and cur_ch is not None:
            cur_ch["events"].append(ref)
            key = {"_Name": "name"}.get(n, _snake(n))
            _put(cur_ch, key, v)
            if n == "Type":
                cur_ch["type_name"] = ev.get("meaning")
            continue
        if g == "plugin" and plugin_target() is not None:
            cur_ch["events"].append(ref)
            _plugin_field(cur_ch["plugin"], ev)
            continue
        if g == "plugin":  # state files (.fst): plugin events outside any channel
            if n == "InternalName" or not state_plugins:
                state_plugins.append({"events": []})
            state_plugins[-1]["events"].append(ref)
            _plugin_field(state_plugins[-1], ev)
            continue
        if g in ("arrangement", "track", "timemarker") and cur_arr is not None:
            cur_arr["events"].append(ref)
            if n == "Playlist":
                cur_arr["playlist"].extend(v.get("items", []) if isinstance(v, dict) else [])
            elif g == "arrangement" and n == "Name":
                cur_arr["name"] = v
            elif g == "track" and n == "Data":
                cur_track = {"data": v}
                cur_arr["tracks"].append(cur_track)
            elif g == "track" and n == "Name" and cur_track is not None:
                cur_track["name"] = v
            elif g == "timemarker":
                if n == "Position":
                    sig = isinstance(v, int) and bool(v & 0x08000000)
                    cur_marker = {"position": v & ~0x08000000 if isinstance(v, int) else v, "raw_position": v,
                                  "type": "Signature" if sig else "Marker"}
                    cur_arr["time_markers"].append(cur_marker)
                elif cur_marker is not None:
                    cur_marker[_snake(n)] = v
            continue
        if g == "displaygroup":
            display_groups.append(v)
            continue
        if g == "controller":
            controllers.append({"type": n, "value": v if v is not None else ev.get("raw_hex")})
            continue
        if g in ("project", "arrangements", "patterns", "rack"):
            project[f"{g}.{n}" if g != "project" else n] = v if v is not None else ev.get("raw_hex")
            if n == "Licensee" and "deobfuscated" in ev:
                project["Licensee.deobfuscated"] = ev["deobfuscated"]
            continue
        unknown.append(ref)
    if mixer["inserts"] and not mixer["inserts"][-1]["events"]:
        mixer["inserts"].pop()
    for p in patterns.values():
        p["notes"].sort(key=lambda x: (x["position"], x["key"]))
    return {"project": project, "channels": channels, "patterns": list(patterns.values()),  # file order, like PyFLP
            "arrangements": arrangements, "mixer": mixer, "display_groups": display_groups,
            "controllers": controllers, "state_plugins": state_plugins, "ungrouped_event_indexes": unknown}


REPEATABLE = {"envelope_lfo", "tracking", "automation"}


def _put(d: dict, key: str, v) -> None:
    """Store an entity field; repeated events become a list, never overwritten."""
    multi = d.setdefault("_repeated_fields", [])
    if key in d and key != "_repeated_fields":
        if key not in multi:
            d[key] = [d[key]]
            multi.append(key)
        d[key].append(v)
    elif key in REPEATABLE:
        d[key] = [v]
        multi.append(key)
    else:
        d[key] = v
    if not multi:
        d.pop("_repeated_fields", None)


def _plugin_field(p: dict, ev: dict) -> None:
    n, v = ev["name"], ev.get("value")
    if n == "InternalName":
        p["internal_name"] = v
    elif n == "Name":
        p["name"] = v
    elif n == "Data":
        p["data"] = v
        p["data_event_index"] = ev["index"]
    elif n == "Wrapper":
        p["wrapper"] = v
    else:
        _put(p, _snake(n), v)


def _snake(n: str) -> str:
    out = []
    for i, ch in enumerate(n.lstrip("_")):
        if ch.isupper() and i and not n.lstrip("_")[i - 1].isupper():
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


def tempo_of(project: dict):
    if "Tempo" in project and isinstance(project["Tempo"], int):
        return project["Tempo"] / 1000
    if "_TempoCoarse" in project:
        t = project["_TempoCoarse"]
        if "_TempoFine" in project:
            t += project["_TempoFine"] / 1000
        return t
    return None


@register
class FlpConverter:
    id = "flp"
    name = "FL Studio project / state file"
    extensions = (".flp", ".fst", ".fsc", ".fpc", ".fnv")
    description = "FLhd/FLdt event stream: every event (raw + decoded), channels, plugins, patterns/notes, playlist, mixer."

    def sniff(self, head, path):
        if head[:4] == b"FLhd":
            return 1.0
        return 0.2 if path.lower().endswith(self.extensions) else 0.0  # + ext bonus: damaged FL files stay here

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            d = parse_flp(data, rep)
        except Exception as e:
            rep.errors.append({"converter": self.id, "error": f"{type(e).__name__}: {e}"})
            rep.summary = {"file_type": "damaged FL Studio file", "size": len(data)}
            rep.unparsed.append(Blob(data, 0, "whole file (header could not be decoded)"))
            return rep
        hdr, events = d["header"], d["events"]
        model = build_model(hdr, events)
        pj = model["project"]
        ppq = hdr["ppq"] or 96
        ts = pj.get("Timestamp") if isinstance(pj.get("Timestamp"), dict) else {}
        unknown_ids = sorted({e["id"] for e in events if e.get("group") == "unknown"})
        rep.summary = {
            "file_type": hdr["format_name"], "fl_version": pj.get("FLVersion"), "fl_build": pj.get("FLBuild"),
            "title": pj.get("Title"), "artists": pj.get("Artists"), "genre": pj.get("Genre"),
            "tempo_bpm": tempo_of(pj), "ppq": hdr["ppq"],
            "time_signature": f"{pj.get('arrangements.TimeSigNum')}/{pj.get('arrangements.TimeSigBeat')}" if "arrangements.TimeSigNum" in pj else None,
            "created_on": ts.get("created_on"), "time_spent": ts.get("time_spent_hms"),
            "channels": len(model["channels"]), "channel_count_in_header": hdr["channel_count"],
            "patterns": len(model["patterns"]), "notes_total": sum(len(p["notes"]) for p in model["patterns"]),
            "arrangements": len(model["arrangements"]),
            "playlist_items": sum(len(a["playlist"]) for a in model["arrangements"]),
            "mixer_inserts": len(model["mixer"]["inserts"]),
            "plugins": sorted({(c.get("plugin") or {}).get("internal_name") for c in model["channels"] if (c.get("plugin") or {}).get("internal_name")}
                              | {s["plugin"].get("internal_name") for i in model["mixer"]["inserts"] for s in i["slots"] if s["plugin"].get("internal_name")}),
            "events": len(events), "unknown_event_ids": unknown_ids,
            "decode_errors": sum(1 for e in events if "decode_error" in e),
        }
        rep.summary = {k: v for k, v in rep.summary.items() if v not in (None, [], "")}
        rep.data = {"header": hdr, "model": model, "events": events}
        self._markdown(rep, model, events, ppq, opts)
        rep._md_skip_full = True
        return rep

    def _markdown(self, rep, m, events, ppq, opts):
        pj = m["project"]
        rows = [{"field": k, "value": v if not isinstance(v, dict) else str(v)} for k, v in pj.items()]
        rep.markdown_sections.append(("Project settings", table(rows, opts)))
        if m["channels"]:
            crow = []
            for c in m["channels"]:
                p = c.get("plugin") or {}
                crow.append({"index": c["index"], "name": c.get("name") or p.get("name"), "type": c.get("type_name"),
                             "plugin": p.get("internal_name"), "plugin_name": p.get("name"), "sample": c.get("sample_path"),
                             "enabled": c.get("is_enabled"), "routed_to_insert": c.get("routed_to"),
                             "levels": c.get("levels"), "events": len(c["events"])})
            rep.markdown_sections.append(("Channel rack", table(crow, opts)))
        for p in m["patterns"]:
            head = f"Pattern {p['index']} — {esc(p.get('name') or '(unnamed)')}; {len(p['notes'])} notes; length={p.get('length')}; color={p.get('color')}"
            nrows = [{"pos": n["position"], "beat": round(n["position"] / ppq, 4), "channel": n["rack_channel"], "key": n["key"],
                      "note": n["key_name_fl"], "length": n["length"], "vel": n["velocity"], "pan": n["pan"],
                      "release": n["release"], "fine": n["fine_pitch"], "modx": n["mod_x"], "mody": n["mod_y"],
                      "slide": "Slide" in n["flags"]["set"], "group": n["group"]} for n in p["notes"]]
            txt = head + ("\n\n" + table(nrows, opts) if nrows else "")
            if p["controllers"]:
                txt += "\n\n**Controller events**\n\n" + table(p["controllers"], opts)
            rep.markdown_sections.append((f"Pattern {p['index']}", txt))
        for a in m["arrangements"]:
            txt = f"Arrangement {a['index']} “{esc(a.get('name'))}”: {len(a['playlist'])} playlist items, {len(a['tracks'])} tracks, {len(a['time_markers'])} time markers"
            if a["playlist"]:
                txt += "\n\n" + table([{"position": i["position"], "bar": round(i["position"] / ppq / 4 + 1, 3), "track": i["track"],
                                        "kind": i["kind"], "pattern/channel": i.get("pattern", i.get("channel")), "length": i["length"],
                                        "start_offset": i["start_offset"], "end_offset": i["end_offset"], "group": i["group"],
                                        "flags": i["item_flags"]} for i in a["playlist"]], opts)
            named = [{"track": idx + 1, "name": t.get("name"), **{k: v for k, v in (t.get("data") or {}).items() if k in ("enabled", "locked", "color")}}
                     for idx, t in enumerate(a["tracks"]) if t.get("name") or not (t.get("data") or {}).get("enabled", True)]
            if named:
                txt += "\n\n**Named / changed tracks**\n\n" + table(named, opts)
            if a["time_markers"]:
                txt += "\n\n**Time markers**\n\n" + table(a["time_markers"], opts)
            rep.markdown_sections.append((f"Arrangement {a['index']}", txt))
        ins = m["mixer"]["inserts"]
        if ins:
            irows = []
            for i in ins:
                irows.append({"insert": i["index"], "name": i.get("name"), "color": (i.get("color") or {}).get("hex") if isinstance(i.get("color"), dict) else None,
                              "flags": ",".join((i.get("flags") or {}).get("set", [])) if isinstance(i.get("flags"), dict) else i.get("flags"),
                              "routes_to": i.get("routes_to"), "slots": "; ".join(f"{s['index']}:{s['plugin'].get('internal_name') or ''}"
                                                                                 f"{'/' + s['plugin']['name'] if s['plugin'].get('name') else ''}"
                                                                                 for s in i["slots"] if s["plugin"]),
                              "input": i.get("input"), "output": i.get("output")})
            rep.markdown_sections.append(("Mixer inserts", table(irows, opts)))
        if m["mixer"].get("params"):
            pr = [p for p in m["mixer"]["params"]["params"]]
            rep.markdown_sections.append((f"Mixer parameters ({len(pr)})", table(pr, opts)))
        # all events
        erows = []
        for e in events:
            v = e.get("value")
            if isinstance(v, dict):
                vs = ", ".join(f"{k}={x}" for k, x in list(v.items())[:8])
                if "notes" in v:
                    vs = f"{len(v['notes'])} notes (see pattern tables)"
                elif "items" in v:
                    vs = f"{len(v['items'])} playlist items (see arrangement tables)"
                elif "params" in v and isinstance(v["params"], list):
                    vs = f"{len(v['params'])} mixer params (see table)"
            else:
                vs = v
            erows.append({"#": e["index"], "offset": e["offset"], "id": e["id"], "event": f"{e['group']}.{e['name']}",
                          "size": e.get("size"), "value": vs if vs is not None else "",
                          "raw": (e.get("raw_hex") or (f"<{len(e['raw'])} bytes, see JSON>" if "raw" in e else ""))[:96]})
        rep.markdown_sections.append((f"Event stream ({len(events)} events)", table(erows, opts)))
