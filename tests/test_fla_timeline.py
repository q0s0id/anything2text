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


def test_mx_frames_flagged_suspect_no_crash():
    r = convert_file(os.path.join(S, "swf__tests__swfs__DefineButton-MX.fla"))
    ks = [k for s in r.data["streams"] for l in s.get("timeline") or [] for k in l["keyframes"]]
    assert ks and all(k["alignment"] == "suspect" for k in ks)
    assert not any("script" in k for k in ks)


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
