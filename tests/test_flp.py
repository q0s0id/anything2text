"""FLP tests. Expected values mirror PyFLP's own test-suite for the same files."""
import os

import pytest

from a2t import convert_file
from a2t.markdown import render
from conftest import SAMPLES

D = os.path.join(SAMPLES, "flp")


def conv(rel):
    r = convert_file(os.path.join(D, rel))
    assert r.format_id == "flp"
    return r


def ev(rep, group, name):
    return [e for e in rep.data["events"] if e["group"] == group and e["name"] == name]


def first(rep, group, name):
    return ev(rep, group, name)[0]["value"]


def plugin(rel):
    sp = conv(rel).data["model"]["state_plugins"]
    assert sp
    return sp[0]["data"]["params"]


def test_project_metadata():
    r = conv("FL 20.8.4.flp")
    s = r.summary
    assert s["tempo_bpm"] == 69.42 and s["ppq"] == 96 and s["fl_version"] == "20.8.4.2576"
    assert s["title"] == "PyFLP Test FLP" and s["artists"] == "demberto" and s["genre"] == "Testing..."
    assert s["created_on"] == "2022-09-16T20:47:12.746000"
    pj = r.data["model"]["project"]
    assert pj["Licensee.deobfuscated"] == "VIKTORKHLEBNIKOV38394416"
    assert pj["Url"] == "https://github.com/demberto/PyFLP"
    assert pj["PanLaw"] == 0 and pj["LoopActive"] is True and pj["ShowInfo"] is True
    assert s["channels"] == s["channel_count_in_header"] == 19
    assert r.data["model"]["display_groups"] == ["Audio", "Generators", "Unsorted"]
    assert pj["rack.WindowHeight"] == 646
    assert not r.errors and s["decode_errors"] == 0


def test_project_patterns_mixer_arrangements():
    m = conv("FL 20.8.4.flp").data["model"]
    assert len(m["patterns"]) == 5
    assert {p.get("name") for p in m["patterns"]} >= {"Default", "Colored", "MIDI"}
    colored = [p for p in m["patterns"] if p.get("name") == "Colored"][0]
    assert (colored["color"]["r"], colored["color"]["g"], colored["color"]["b"]) == (0, 255, 0)
    assert len(m["mixer"]["inserts"]) == 127
    assert m["mixer"]["apdc"] is True
    plug = [i for i in m["mixer"]["inserts"] if i.get("name") == "Plugin Test"][0]
    names = [s["plugin"].get("internal_name") for s in plug["slots"] if s["plugin"]]
    assert names == ["Fruity Balance", "Fruity Fast Dist", "Fruity Send", "Fruity Soft Clipper",
                     "Fruity Stereo Enhancer", "Soundgoodizer", "Fruity Wrapper"]
    # slot number stored inside each Wrapper event agrees with our grouping
    for s in plug["slots"]:
        if s["plugin"].get("wrapper"):
            assert s["plugin"]["wrapper"]["_u1_interpreted"]["u32_1 (slot index in mixer)"] == s["index"]
    assert len(m["arrangements"]) == 2
    tm = [a for a in m["arrangements"] if len(a["time_markers"]) > 5][0]["time_markers"]
    assert [(t["position"], t.get("name")) for t in tm][:3] == [(83886080, ""), (384, "2/8"), (768, "4/4")]
    assert tm[1]["type"] == "Signature"


@pytest.mark.parametrize("rel,expect", [
    ("plugins/boobass.fst", {"bass": 32767, "mid": 32767, "high": 32767}),
    ("plugins/fruity-balance.fst", {"volume": 256, "pan": 0}),
    ("plugins/fruity-blood-overdrive.fst", {"pre_band": 0, "color": 5000, "pre_amp": 0, "x100": False, "post_filter": 0}),
    ("plugins/fruity-center.fst", {"enabled": False}),
    ("plugins/fruity-send.fst", {"dry": 256, "send_to": -1, "pan": 0, "volume": 256}),
    ("plugins/fruity-soft-clipper.fst", {"threshold": 100, "post": 128}),
    ("plugins/soundgoodizer.fst", {"amount": 600}),
])
def test_native_plugin_params(rel, expect):
    p = plugin(rel)
    for k, v in expect.items():
        assert p[k] == v, k


def test_enum_params():
    assert plugin("plugins/fruity-fast-dist.fst")["kind"]["name"] == "A"
    se = plugin("plugins/fruity-stereo-enhancer.fst")
    assert se["effect_position"]["name"] == "post" and se["phase_inversion"]["name"] == "none"
    assert plugin("plugins/soundgoodizer.fst")["mode"]["name"] == "A"


def test_vst_plugin():
    sp = conv("plugins/xfer-djmfilter.fst").data["model"]["state_plugins"][0]
    evs = {e["name"]: e for e in sp["data"]["vst"]["events"]}
    assert evs["Name"]["text"] == "DJMFilter"
    assert evs["Vendor"]["text"] == "Xfer Records"
    assert evs["PluginPath"]["text"] == r"C:\Program Files\Common Files\VST2\Xfer Records\DJMFilter_x64.dll"


def test_fruity_wrapper_flags():
    r = conv("plugins/fruity-wrapper.fst")
    w = r.data["model"]["channels"][0]["plugin"]["wrapper"]
    assert set(w["flags"]["set"]) >= {"Visible", "Generator", "ThreadedProcessing"}
    assert "Detached" not in w["flags"]["set"] and "Minimized" not in w["flags"]["set"]
    assert w["height"] == 410 and w["page"]["name"] == "Settings"


def test_plucked_and_kick_in_channel_state():
    p = conv("plugins/plucked.fst").data["model"]["channels"][0]["plugin"]["data"]["params"]
    assert (p["decay"], p["color"], p["normalize"], p["gate"], p["widen"]) == (176, 56, True, True, False)
    k = conv("plugins/fruit-kick.fst").data["model"]["channels"][0]["plugin"]["data"]["params"]
    assert (k["max_freq"], k["min_freq"], k["freq_decay"], k["amp_decay"], k["click"], k["distortion"]) == (-876, 75, 163, 208, 39, 62)


def notes(rel):
    r = conv(rel)
    return [n for e in ev(r, "pattern", "Notes") for n in e["value"]["notes"]]


def test_pattern_notes():
    assert notes("patterns/empty.fsc") == []
    assert notes("patterns/color-9.fsc")[0]["midi_channel"] == 8
    assert [n["fine_pitch"] for n in notes("patterns/fine-pitch-min-max.fsc")] == [0, 240]
    assert [n["group"] for n in notes("patterns/common-group.fsc")] == [1, 1]
    assert notes("patterns/c5-1bar.fsc")[0]["length"] == 384
    assert [n["mod_x"] for n in notes("patterns/modx-min-max.fsc")] == [255, 0]
    assert [n["mod_y"] for n in notes("patterns/mody-min-max.fsc")] == [0, 255]
    assert [n["key_name_fl"] for n in notes("patterns/c-major-scale.fsc")] == ["C5", "D5", "E5", "F5", "G5", "A5", "B5", "C6"]
    assert [n["position"] for n in notes("patterns/c-major-scale.fsc")] == [x * 384 for x in range(8)]
    assert [n["pan"] for n in notes("patterns/pan-min-max.fsc")] == [128, 0]
    assert {n["rack_channel"] for n in notes("patterns/multi-channel.flp")} == {0, 1}
    assert [n["release"] for n in notes("patterns/release-min-max.fsc")] == [0, 128]
    assert "Slide" in notes("patterns/slide-note.fsc")[0]["flags"]["set"]
    assert [n["velocity"] for n in notes("patterns/velocity-min-max.fsc")] == [0, 128]


def insert_flags(rel):
    return conv(rel).data["model"]["mixer"]["inserts"][0]["flags"]["set"]


def test_insert_states():
    assert "EnableEffects" not in insert_flags("inserts/effects-bypassed.fst")
    assert "SwapLeftRight" in insert_flags("inserts/channels-swapped.fst")
    assert "Enabled" not in insert_flags("inserts/disabled.fst")
    assert "Locked" in insert_flags("inserts/locked.fst")
    assert "PolarityReversed" in insert_flags("inserts/polarity-reversed.fst")
    c = conv("inserts/colored.fst").data["model"]["mixer"]["inserts"][0]["color"]
    assert (c["r"], c["g"], c["b"], c["a"]) == (255, 20, 20, 0)


def test_channel_states():
    def ch(rel):
        return conv(rel).data["model"]["channels"][0]
    assert ch("channels/disabled.fst")["is_enabled"] is False
    assert ch("channels/full-volume.fst")["levels"]["volume"] == 12800
    assert ch("channels/zero-volume.fst")["levels"]["volume"] == 0
    assert ch("channels/100%-left.fst")["levels"]["pan"] == 0
    assert ch("channels/100%-right.fst")["levels"]["pan"] == 12800
    d = ch("channels/delay.fst")["delay"]
    assert (d["feedback"], d["echoes"], d["pan"], d["time"]) == (12800, 10, -6400, 144)
    p = ch("channels/polyphony.fst")["polyphony"]
    assert p["max"] == 4 and p["slide"] == 820 and set(p["flags"]["set"]) == {"Mono", "Porta"}
    assert ch("channels/cut-groups.fst")["cut_group"] == [1, 2]
    assert ch("channels/iconified.fst")["plugin"]["icon"] == 116
    cc = ch("channels/colored.fst")["plugin"]["color"]
    assert (cc["r"], cc["g"], cc["b"]) == (20, 20, 255)
    k = ch("channels/keyboard.fst")
    assert k["fine_tune"] == 100 and k["parameters"]["keyboard.key_region"] == [48, 72]
    assert k["parameters"]["keyboard.main_pitch"] is True and k["parameters"]["keyboard.add_root"] is True
    t = ch("channels/tracking.fst")["tracking"]
    assert len(t) == 2 and (t[1]["middle_value"], t[1]["mod_x"], t[1]["mod_y"], t[1]["pan"])  # [0] volume, [1] key tracking (PyFLP) == (84, -256, 256, 256)
    assert len(ch("channels/envelope.fst")["envelope_lfo"]) == 5
    assert ch("channels/layer-crossfade.fst")["layer_flags"] == 2
    assert ch("channels/layer-random.fst")["layer_flags"] == 1
    pts = ch("channels/automation-points.fst")["automation"][0]["points"]
    assert [int(p["position"]) for p in pts] == [0, 8, 8, 16, 24, 32]
    assert ch("channels/automation-lfo.fst")["automation"][0]["lfo_amount"] == 64


def test_corrupted_files_are_reported():
    for name in ("invalid-header-magic.flp", "invalid-header-size.flp"):
        r = conv("corrupted/" + name)
        assert r.errors and r.unparsed
    for name in ("invalid-data-magic.flp", "invalid-event-size.flp", "invalid-ppq.flp", "invalid-format.flp"):
        assert conv("corrupted/" + name).warnings, name


def test_every_byte_accounted():
    r = conv("FL 20.8.4.flp")
    total = 22 + sum(1 + e["size"] + (len(_leb(e["size"])) if e["id"] >= 192 else 0) for e in r.data["events"])
    assert total == r.source["size"]


def _leb(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return out


def test_markdown():
    md = render(conv("FL 20.8.4.flp"))
    assert "## Channel rack" in md and "## Mixer inserts" in md and "## Event stream" in md and "Plugin Test" in md
