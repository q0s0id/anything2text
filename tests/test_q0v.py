"""q0idmation .q0v (early name .qvs). Samples written by q0idmation's own Q0vWriter
(bridges/q0dump/src/bin/q0vsamplegen.rs, v0.1.0-beta.7) and validated by its validate_bytes."""
import json
import os
import shutil
import struct
import subprocess

import pytest

from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick
from conftest import SAMPLES

D = os.path.join(SAMPLES, "q0v")
ROOT = os.path.dirname(os.path.dirname(__file__))
CHECK = os.path.join(ROOT, "bin", "q0vcheck")


def conv(name):
    r = convert_file(os.path.join(D, name))
    json.dumps(r.to_json())
    return r, render(r)


def test_video_only_frames_and_shared_payloads():
    r, md = conv("video_only.q0v")
    assert r.format_id == "q0v" and r.data["valid_for_q0video"] and not r.warnings
    h = r.data["header"]
    assert (h["version"], h["width"], h["height"], h["fps"], h["timeline_frames"], h["header_size"]) == (1, 24, 14, 12, 6, 80)
    fr = r.data["frames"]
    assert [f["pts_ticks"] for f in fr] == [i * 10_000_000 // 12 for i in range(6)]
    assert fr[3]["same_payload_as_frame"] == 2 and fr[4]["same_payload_as_frame"] == 2  # repeat_video_frame + dedup
    u = r.data["unique_payloads"]
    assert len(u) == 4 and u[2]["used_by_frames"] == [2, 3, 4]
    assert u[0]["opaque_png"] and u[0]["color"] == "RGB"  # writer drops alpha of opaque frames
    assert u[3]["color"] == "RGBA" and abs(u[3]["transparent_share"] - 4 / 24) < 0.01
    assert {c["rgba"] for c in u[0]["top_colors"]} == {"#14145AFF", "#E62828FF"}
    assert u[1]["change_vs_previous_unique"]["changed_bbox"] == [0, 4, 8, 9]
    assert "Frame 0 preview" in md and not r.unparsed


def test_video_with_pcm_audio():
    r, md = conv("video_pcm.q0v")
    a = r.data["audio"]
    assert a["codec"] == 0 and a["samples_per_channel"] == 3200 and a["duration_s"] == 0.4
    assert a["length"] == 3200 * 2 * 2
    assert -8.8 < a["levels"]["peak_dbfs"][0] < -8.6 and a["levels"]["peak_dbfs"][1] is None  # 12000/32768, right silent
    assert r.summary["valid"] and not r.unparsed


def test_audio_only_deflate_blocks_qvs_name():
    r, md = conv("audio_deflate.qvs")
    assert r.format_id == "q0v"
    a = r.data["audio"]
    assert a["codec"] == 1 and r.data["header"]["version"] == 2
    assert [b["decoded"] for b in a["blocks"]] == [8192, 8192, 11025 * 2 - 16384]
    assert a["levels"]["frames"] == 11025
    assert not r.data["streams"]["video"] and r.data["frames"] == []


def test_audio_source_bitstream():
    r, md = conv("audio_mp3.q0v")
    a = r.data["audio"]
    assert a["codec"] == 2 and a["source_format"] == "MP3" and len(r.children) == 1
    assert r.data["valid_for_q0video"]


def _mutations():
    b = open(os.path.join(D, "video_pcm.q0v"), "rb").read()
    def put(off, fmt, v):
        x = bytearray(b); struct.pack_into(fmt, x, off, v); return bytes(x)
    return {
        "bad_magic": b"Q0X\0" + b[4:],
        "version3": put(4, "<H", 3),
        "unknown_flag": put(6, "<H", 7),
        "zero_fps": put(16, "<I", 0),
        "bits8": put(34, "<H", 8),
        "codec_v1": put(36, "<I", 1),
        "header_size": put(68, "<I", 81),
        "frame_count": put(24, "<I", 3),
        "trailing": b + b"\0",
        "truncated": b[:len(b) - 5],
        "frame_bounds": put(struct.unpack_from("<Q", b, 56)[0] + 8, "<Q", 10),
        "pcm_len": put(40, "<Q", 3199),
        "short": b[:40],
    }


def test_damaged_files_report_everything_and_never_crash():
    for name, data in _mutations().items():
        r = convert_bytes(data, f"{name}.q0v")
        assert r.format_id == "q0v", name
        json.dumps(r.to_json()); render(r)
        assert not r.data["valid_for_q0video"] and r.data["validation"], name


@pytest.mark.skipif(not os.path.exists(CHECK), reason="bin/q0vcheck not built (tools/build_q0dump.sh)")
def test_validity_matches_q0idmation(tmp_path):
    files = []
    for name, data in _mutations().items():
        p = tmp_path / f"{name}.q0v"; p.write_bytes(data); files.append(str(p))
    files += [os.path.join(D, f) for f in os.listdir(D)]
    out = subprocess.run([CHECK, *files], capture_output=True, text=True, check=True).stdout.splitlines()
    for line in out:
        rust = json.loads(line)
        ours = convert_file(rust["path"]).data
        assert ours["valid_for_q0video"] == rust["valid"], (rust, ours["validation"])
        if rust["error"]:
            assert rust["error"].lower() in [v.lower() for v in ours["validation"]] or any(v.lower().startswith(rust["error"].lower()) for v in ours["validation"]), (rust, ours["validation"])


def test_qvs_routing():
    q0v = open(os.path.join(D, "audio_deflate.qvs"), "rb").read()
    assert pick(q0v, "x.qvs").id == "q0v" and pick(q0v, "x.bin").id == "q0v"
    qlik = open(os.path.join(SAMPLES, "qlik", "features.qvs"), "rb").read()
    assert pick(qlik, "features.qvs").id == "qlik"
    assert pick(b"\x01\x02\x00\x00binary junk" * 10, "odd.qvs").id == "q0v"  # binary .qvs -> damaged q0v, not Qlik


@pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "bin", "q0dump")), reason="q0dump bridge not built")
def test_q0v_assets_embedded_in_projects_become_children():
    for f in ("embedded_q0v.q1s", "embedded_q0v_packed.q1s", "embedded_q0v.q0s"):
        r = convert_file(os.path.join(SAMPLES, "q0", "gen", f))
        emb = r.data["embedded_q0v"]
        assert len(emb) == 1 and emb[0]["asset_id"] == 900 and emb[0]["format"] == "q0v", f
        child = r.children[emb[0]["child_index"]]
        assert child.data["valid_for_q0video"] and child.data["header"]["width"] == 8
        assert child.data["audio"]["samples_per_channel"] == 667
        assert "Embedded q0v assets" in render(r)


def test_markdown_has_no_raw_control_characters():
    import re
    for f in os.listdir(D):
        md = render(convert_file(os.path.join(D, f)))
        assert not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", md), f
        assert "Q0V\\0" in md or "magic" not in md
