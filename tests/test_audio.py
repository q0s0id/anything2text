"""MP3 / Ogg / FLAC converters on ffmpeg-generated samples (durations cross-checked with ffprobe)."""
import json
import os

from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file
from conftest import SAMPLES

D = os.path.join(SAMPLES, "audio")


def conv(n):
    r = convert_file(os.path.join(D, n))
    json.dumps(r.to_json()); render(r)
    return r


def test_mp3_cbr_tags_and_gapless():
    r = conv("cbr.mp3")
    assert r.format_id == "mp3" and r.data["frames"] == 59 and r.summary["bitrate"] == "CBR 128 kbps"
    assert r.data["id3v2"][0]["version"] == "2.3.0"
    f = r.data["id3v2"][0]["fields"]
    assert (f["title"], f["artist"], f["album"], f["year"]) == ("A2T Sine", "anything2text", "Tests", "2026")
    assert r.data["id3v1"]["title"] == "A2T Sine"
    assert r.data["duration_s"] == 1.541224  # ffprobe
    assert r.data["duration_s_gapless"] == 1.5  # 59*1152 - 576 delay - 1242 padding = 66150 samples
    assert r.data["vbr_header"]["type"] == "Info (CBR)" and not r.unparsed


def test_mp3_vbr_mpeg2():
    r = conv("vbr.mp3")
    assert r.summary["codec"] == "MPEG-2 Layer III" and r.data["first_frame"]["sample_rate"] == 22050
    assert r.data["vbr_header"]["type"] == "Xing (VBR)" and r.data["duration_s_gapless"] == 1.0
    assert len(r.data["bitrate_histogram_kbps"]) > 1


def test_mp3_junk_between_frames_is_kept():
    b = open(os.path.join(D, "cbr.mp3"), "rb").read()
    r0 = convert_bytes(b, "x.mp3")
    ff = r0.data["first_frame"]
    cut = ff["offset"] + ff["size"] * 10  # a frame boundary (CBR, no padding at 128k/44.1k? use real sizes)
    from a2t.formats.audio import mp3_header
    p = ff["offset"]
    for _ in range(10):
        p += mp3_header(b, p)["size"]
    bad = b[:p] + b"JUNKJUNKJUNK" + b[p:]
    r = convert_bytes(bad, "x.mp3")
    assert [u.data for u in r.unparsed] == [b"JUNKJUNKJUNK"] and r.unparsed[0].offset == p
    assert r.data["frames"] == r0.data["frames"]


def test_ogg_vorbis_and_opus():
    r = conv("tone.ogg")
    s = r.data["streams"][0]
    assert s["codec"] == "Vorbis" and s["sample_rate"] == 44100 and s["duration_s"] == 0.5
    assert {"key": "artist", "value": "a2t"} in s["comments"] and all(p["crc_ok"] for p in r.data["pages"])
    r = conv("tone.opus")
    s = r.data["streams"][0]
    assert s["codec"] == "Opus" and s["duration_s"] == 0.75 and {"key": "title", "value": "A2T Opus"} in s["comments"]


def test_flac_streaminfo_and_comments():
    r = conv("tone.flac")
    si = r.data["metadata_blocks"][0]
    assert (si["type"], si["sample_rate"], si["channels"], si["bits_per_sample"], si["total_samples"]) == ("STREAMINFO", 16000, 1, 16, 8000)
    assert r.summary["tags"]["title"] == "A2T Flac"


def test_mp3_inside_other_formats():
    r = convert_file(os.path.join(SAMPLES, "q0v", "audio_mp3.q0v"))
    assert r.children[0].format_id == "mp3" and r.children[0].data["first_frame"]["sample_rate"] == 22050
    r = convert_file(os.path.join(SAMPLES, "swf", "avm1__sound__test.swf"))
    assert {c.format_id for c in r.children} == {"mp3"}
