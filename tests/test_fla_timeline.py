"""Binary FLA timeline semantics (TODO #5)."""
import os
from a2t.registry import convert_file, convert_bytes
from a2t.formats.fla_timeline import sound_format, describe_sound, wav_bytes

S = os.path.join(os.path.dirname(__file__), "samples", "fla")


def test_custom_clip_methods_matches_swf_twin():
    # SWF twin (Ruffle avm1/custom_clip_methods): 3 frames, 6 AVM1 DoAction scripts
    r = convert_file(os.path.join(S, "avm1__custom_clip_methods__test.fla"))
    page = next(s for s in r.data["streams"] if s["kind"] == "page")
    lay = page["timeline"][0]
    assert lay["name"] == "Layer 1" and lay["type"] == "normal" and lay["alignment"] == "ok"
    assert [k["start_frame"] for k in lay["keyframes"]] == [0, 1, 2]
    assert lay["frame_count"] == 3
    assert lay["keyframes"][2]["script"].startswith('trace("timeline frame 3")')
    scripts = sum(1 for s in r.data["streams"] for l in s.get("timeline") or [] for k in l["keyframes"] if k.get("script"))
    assert scripts == 6
    assert r.data["scenes"] == [{"stream": page["name"], "number": 1, "layers": 1, "frame_count": 3}]
    assert "frame_188" in lay["keyframes"][0]["raw_fields"]


def test_mx_schema22_frames_aligned():
    # Flash MX frame schema 22: frame_250, the format-1 script and frame_298 are ANSI
    # CStrings; each CPicFrame must end exactly at the next class tag / null tag.
    r = convert_file(os.path.join(S, "swf__tests__swfs__DefineButton-MX.fla"))
    tls = {s["name"]: s["timeline"] for s in r.data["streams"] if s.get("timeline")}
    assert [l["name"] for l in tls["Page 1"]] == ["Layer 1"]
    assert [l["name"] for l in tls["Symbol 1"]] == ["Layer 2"]
    ks = [k for t in tls.values() for l in t for k in l["keyframes"]]
    assert len(ks) == 3 and all(k["alignment"] == "ok" for k in ks)
    assert [k["duration"] for k in tls["Symbol 1"][0]["keyframes"]] == [2, 2]
    assert all(k["raw_fields"]["frame_294"] == 1 for k in ks)  # was 256 when shifted
    assert not any("script" in k for k in ks)
    assert all(s.get("consumed_bytes") == s["size"] for s in r.data["streams"] if s["kind"] in ("page", "symbol"))


def test_mx_schema22_frame_script_matches_swf_twin():
    # SWF twin (Ruffle avm1/edittext_hscroll): 1 frame, 1 DoAction
    r = convert_file(os.path.join(S, "avm1__edittext_hscroll__test.fla"))
    page = next(s for s in r.data["streams"] if s["kind"] == "page")
    lay = page["timeline"][0]
    assert lay["name"] == "Layer 1" and lay["alignment"] == "ok" and lay["frame_count"] == 1
    script = lay["keyframes"][0]["script"]
    assert script.startswith('trace("// text field with width 10");') and len(script) == 0x4C3
    assert page["consumed_bytes"] == page["size"]


def test_cs4_schema29_frame_script_and_layer_name():
    # CS4 frame schema 29: one extra u32 before the UTF-16 script; before the fix the
    # tail ended mid-script (no script, empty layer name) yet counted as aligned.
    r = convert_file(os.path.join(S, "avm1__movieclip_invalid_get_bounds_1__7LSP8L7.fla"))
    tls = [l for s in r.data["streams"] for l in s.get("timeline") or []]
    assert tls and all(l["name"] == "Layer 1" and l["alignment"] == "ok" for l in tls)
    ks = [k for l in tls for k in l["keyframes"]]
    assert all(k["schema"] == 29 for k in ks)
    scripts = [k["script"] for k in ks if k.get("script")]
    assert scripts == ['// SWF Version 7\r\n\r\nvar mc = createEmptyMovieClip("clip", getNextHighestDepth());\r\n'
                       'loadMovie("SP8L7.swf", mc);\r\n']
    assert all(s.get("consumed_bytes") == s["size"] for s in r.data["streams"] if s["kind"] in ("page", "symbol"))


def test_sound_format_byte():
    assert sound_format(0x0a) == {"format_byte": 10, "codec_bits": 0, "sample_rate": 22050, "bits_per_sample": 16, "channels": 1}
    assert sound_format(0x0f)["channels"] == 2 and sound_format(0x0e)["sample_rate"] == 44100


def test_describe_pcm_sound_and_wav_child():
    pcm = b"\x00\x01" * 2 * 4410  # 4410 stereo frames
    info = describe_sound({"filename": "a.wav", "path": ".\\a.wav", "sample_count": 4410, "rate_tag": 0x0f}, pcm)
    assert info["encoding"] == "pcm" and info["channels"] == 2 and info["duration_s"] == 0.1
    # size says mono although format byte says stereo -> size wins, recorded
    info2 = describe_sound({"filename": "b.wav", "sample_count": 8820, "rate_tag": 0x0f}, pcm)
    assert info2["channels"] == 1 and info2["channels_from_size"] == 1
    w = convert_bytes(wav_bytes(pcm, 44100, 2, 16), "x.wav")
    assert not w.errors
