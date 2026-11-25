"""Video containers (MP4/MOV/M4A, FLV, AVI, Matroska/WebM) on ffmpeg-generated samples
(tools/gen_video_samples.sh); bitrates/frame counts cross-checked with ffprobe."""
import glob
import json
import os
import struct

from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file
from conftest import SAMPLES

D = os.path.join(SAMPLES, "video")
VIDEO_IDS = {"mp4", "flv", "avi", "matroska"}


def conv(n):
    r = convert_file(os.path.join(D, n))
    json.dumps(r.to_json()); render(r)
    assert not r.errors
    return r


def raw(n):
    return open(os.path.join(D, n), "rb").read()


def test_mp4_tracks_and_tags():
    r = conv("h264_aac.mp4")
    assert r.format_id == "mp4" and r.summary["brand"] == "isom" and r.summary["duration_s"] == 1.0
    v, a = r.data["tracks"]
    assert (v["kind"], v["codec"], v["codec_width"], v["codec_height"], v["fps"], v["sample_count"]) == ("video", "avc1", 64, 48, 10.0, 10)
    assert v["bitrate"] == 19056 and v["keyframes"] == 2 and v["keyframe_samples"] == [1, 6]  # ffprobe bit_rate, -g 5
    assert v["profile"] == "High" and v["codec_string"].startswith("avc1.64")
    assert (a["codec"], a["sample_rate"], a["channels"], a["sample_count"], a["bitrate"], a["profile"]) == ("mp4a", 44100, 1, 45, 32454, "AAC LC")
    assert r.data["tags"]["title"] == "A2T Clip" and r.data["tags"]["artist"] == "anything2text"
    assert v["edit_list"] and r.data["movie_header"]["timescale"] == 1000
    assert not r.warnings and not r.unparsed


def test_mp4_sample_table_reconstructs_mdat():
    b = raw("h264_aac.mp4")
    r = convert_bytes(b, "x.mp4")
    (mo, ms), = [(m["offset"], m["size"]) for m in r.data["mdat"]]
    covered = 0
    for t in r.data["tracks"]:
        for off, size, *_ in t["samples"]:
            assert mo <= off and off + size <= mo + ms
            covered += size
    assert covered == ms  # every mdat byte belongs to exactly one sample
    v = r.data["tracks"][0]
    off, size = v["samples"][0][:2]
    assert struct.unpack_from(">I", b, off)[0] < size  # starts with an AVC NAL length prefix
    assert v["samples_columns"][-1] == "keyframe" and v["samples"][0][-1] == 1 and v["samples"][1][-1] == 0


def test_mp4_box_tree_offsets():
    r = conv("h264_aac.mp4")
    boxes = r.data["boxes"]
    assert [b["type"] for b in boxes] == ["ftyp", "free", "mdat", "moov"]
    assert boxes[0]["offset"] == 0 and sum(b["size"] for b in boxes) == len(raw("h264_aac.mp4"))
    assert "Box tree" in render(r) and "stsd" in render(r)


def test_fragmented_mp4():
    r = conv("frag.mp4")
    fs = r.data["fragment_summary"]
    assert fs["fragments"] == 2 and fs["per_track"][1]["samples"] == 10 and fs["per_track"][1]["duration_s"] == 1.0 and fs["per_track"][1]["fps"] == 10.0
    assert r.data["fragments"][0]["sequence_number"] == 1 and r.data["tracks"][0]["sample_count"] == 0


def test_mov_and_m4a():
    r = conv("clip.mov")
    assert r.summary["brand"] == "qt  " and r.data["tracks"][0]["codec"] == "jpeg" and r.data["tracks"][0]["fps"] == 10.0
    assert r.data["tracks"][0]["keyframes"] == 10
    r = conv("tone.m4a")
    assert r.summary["brand"] == "M4A " and r.data["tags"]["title"] == "A2T Audio" and r.data["tracks"][0]["kind"] == "audio"


def test_mp4_64bit_and_size0_boxes():
    ftyp = struct.pack(">I4s4sI4s", 20, b"ftyp", b"isom", 0, b"isom")
    big = struct.pack(">I4sQ", 1, b"free", 16 + 4) + b"\1\2\3\4"
    tail = struct.pack(">I4s", 0, b"mdat") + b"x" * 10
    r = convert_bytes(ftyp + big + tail, "x.mp4")
    bs = r.data["boxes"]
    assert bs[1]["large_size"] and bs[1]["size"] == 20 and bs[1]["header_size"] == 16
    assert bs[2]["size_to_end"] and bs[2]["payload"] == {"offset": 48, "size": 10}
    assert not r.warnings


def test_mp4_truncated_and_corrupt():
    b = raw("h264_aac.mp4")
    r = convert_bytes(b[:-300], "x.mp4")
    assert r.format_id == "mp4" and not r.errors
    assert any("truncated" in w and "offset" in w for w in r.warnings)
    moov = b.index(b"moov") - 4
    bad = bytearray(b); struct.pack_into(">I", bad, moov + 8, 3)  # first child of moov gets size 3
    r = convert_bytes(bytes(bad), "x.mp4")
    assert any(f"offset {moov + 8}" in w and "invalid size" in w for w in r.warnings)
    assert any(u.offset == moov + 8 for u in r.unparsed)


def test_flv():
    r = conv("clip.flv")
    assert r.format_id == "flv" and r.data["tag_counts"] == {"script": 1, "audio": 41, "video": 10}
    m = r.data["metadata"]
    assert (m["width"], m["height"], m["framerate"], m["videocodecid"], m["audiocodecid"], m["filesize"]) == (64, 48, 10, 2, 2, 9499)
    assert r.summary["video"] == "Sorenson H.263 64x48" and r.summary["audio"] == "MP3 22050 Hz 1 ch"
    assert r.summary["keyframes"] == 1 and r.data["keyframes"][0]["timestamp_ms"] == 50
    assert not r.warnings and not r.unparsed


def test_flv_truncated_and_bad_prev_size():
    b = raw("clip.flv")
    r = convert_bytes(b[:5050], "x.flv")
    assert any("truncated" in w and "offset" in w for w in r.warnings)
    bad = bytearray(b); p = 9 + 4 + 11 + int.from_bytes(b[14:17], "big"); bad[p:p + 4] = b"\0\0\0\1"
    r = convert_bytes(bytes(bad), "x.flv")
    assert any(f"PreviousTagSize at offset {p}" in w for w in r.warnings)


def test_avi():
    r = conv("clip.avi")
    assert r.format_id == "avi" and r.summary["title"] == "A2T Avi"
    assert (r.summary["width"], r.summary["height"], r.summary["fps"], r.summary["total_frames"]) == (64, 48, 10.0, 10)
    v, a = r.data["streams"]
    assert v["header"]["type"] == "vids" and v["format"]["compression"] == "FMP4" and v["chunks_in_movi"] == {"00dc": 10}
    assert a["format"]["format"] == "PCM" and a["format"]["sample_rate"] == 8000 and a["bytes_in_movi"] == 8000
    i = r.data["idx1"]
    assert i["entries"] == 55 and i["entries_not_matching_data"] == 0 and i["per_chunk_id"]["00dc"]["keyframes"] == 1
    assert "Streams" in render(r)


def test_webm():
    r = conv("clip.webm")
    assert r.format_id == "matroska" and r.summary["doctype"] == "webm" and r.summary["title"] == "A2T WebM"
    assert r.data["duration_s"] == 1.008
    v, a = r.data["tracks"]
    assert (v["CodecID"], v["Video"]["PixelWidth"], v["Video"]["PixelHeight"]) == ("V_VP8", 64, 48)
    assert (a["CodecID"], a["Audio"]["SamplingFrequency"], a["Audio"]["Channels"]) == ("A_OPUS", 48000.0, 1)
    bs = r.data["block_stats"][v["TrackNumber"]]
    assert bs["blocks"] == 10 and bs["keyframes"] == 1 and bs["last_s"] == 0.9
    assert any(t["name"] == "ENCODER" for t in r.data["tags"]) and r.data["cues"]["count"] >= 1


def test_webm_truncated():
    b = raw("clip.webm")
    r = convert_bytes(b[:3000], "x.webm")
    assert r.format_id == "matroska" and not r.errors
    assert any("truncated" in w and "offset" in w for w in r.warnings)


def test_detection_does_not_steal():
    assert convert_bytes(raw("clip.avi"), "x.bin").format_id == "avi"
    for f in glob.glob(os.path.join(SAMPLES, "*", "**", "*"), recursive=True):
        if os.path.isfile(f) and "/video/" not in f:
            r = convert_bytes(open(f, "rb").read()[:200000], f) if os.path.getsize(f) < 5_000_000 else None
            if r is not None:
                assert r.format_id not in VIDEO_IDS, f
    wav = b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 8000, 1, 8) + b"data" + struct.pack("<I", 0)
    assert convert_bytes(wav, "x.avi").format_id == "riff"


def _chunk(cid, body):
    return cid + struct.pack("<I", len(body)) + body + (b"\0" if len(body) & 1 else b"")


def _list(typ, body):
    return _chunk(b"LIST", typ + body)


def test_avi_opendml_synthetic():
    frame = b"\0\0\1\xb6" + b"x" * 12
    avih = struct.pack("<10I", 100000, 0, 0, 0x10, 2, 0, 1, 0, 32, 24) + b"\0" * 16
    strh = b"vids" + b"MJPG" + struct.pack("<IHHIIIIIIIIhhhh", 0, 0, 0, 0, 1, 10, 0, 2, 0, 0xFFFFFFFF, 0, 0, 0, 32, 24)
    strf = struct.pack("<IiiHHIIiiII", 40, 32, 24, 1, 24, int.from_bytes(b"MJPG", "little"), 0, 0, 0, 0, 0)
    # layout is fixed so the super index can point at ix00 by absolute offset; patched below
    indx = lambda ix_off, ix_len: struct.pack("<HBBI4sIII", 4, 0, 0, 1, b"00dc", 0, 0, 0) + struct.pack("<QII", ix_off, ix_len, 2)
    def build(ix_off, ix_len):
        hdrl = _list(b"hdrl", _chunk(b"avih", avih) + _list(b"strl", _chunk(b"strh", strh) + _chunk(b"strf", strf) + _chunk(b"indx", indx(ix_off, ix_len)))
                     + _list(b"odml", _chunk(b"dmlh", struct.pack("<I", 2) + b"\0" * 244)))
        movi_start = 12 + len(hdrl)
        f0 = movi_start + 12  # first 00dc chunk header
        d0, d1 = f0 + 8, f0 + 8 + len(frame) + 8
        ix = struct.pack("<HBBI4sQI", 2, 0, 1, 2, b"00dc", 0, 0) + struct.pack("<II", d0, len(frame)) + struct.pack("<II", d1, len(frame) | 0x80000000)
        movi = _list(b"movi", _chunk(b"00dc", frame) + _chunk(b"00dc", frame) + _chunk(b"ix00", ix))
        ixo = movi_start + 12 + 2 * (8 + len(frame))
        body = b"AVI " + hdrl + movi
        return b"RIFF" + struct.pack("<I", len(body)) + body, ixo, 8 + len(ix)
    _, ixo, ixl = build(0, 0)
    data, _, _ = build(ixo, ixl)
    r = convert_bytes(data, "odml.avi")
    json.dumps(r.to_json()); render(r)
    assert r.format_id == "avi" and r.summary["openDML"] and r.data["odml"] == {"total_frames": 2}
    st = r.data["streams"][0]
    assert st["odml_index"]["index_type"] == "super index" and st["odml_index"]["entries"] == [{"offset": ixo, "size": ixl, "duration": 2}]
    assert st["format"]["compression"] == "MJPG" and st["chunks_in_movi"] == {"00dc": 2}
    movi = [c for c in r.data["chunks"] if c.get("list_type") == "movi"][0]
    ixc = [c for c in movi["children"] if c["id"] == "ix00"][0]["decoded"]
    assert ixc["entries_in_use"] == 2 and ixc["keyframes"] == 1 and ixc["entries_not_matching_data"] == 0 and ixc["bytes"] == 2 * len(frame)
