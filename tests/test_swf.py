"""SWF converter on real Ruffle/Shumway test movies (see samples/swf/NOTICE.md)."""
import json
import os
import struct
import zlib

from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file
from conftest import SAMPLES

D = os.path.join(SAMPLES, "swf")


def conv(name):
    r = convert_file(os.path.join(D, name))
    json.dumps(r.to_json())
    return r, render(r)


def chars(r, kind):
    return {int(k): v["data"] for k, v in r.data["characters"].items() if v["kind"] == kind}


def test_avm1_scripts_timeline_labels():
    r, md = conv("avm1__goto_frame2__test.swf")
    assert r.format_id == "swf" and r.data["header"]["version"] == 15 and r.data["header"]["compression"] == "zlib"
    assert r.data["header"]["width"] == 550 and r.data["header"]["frame_rate"] == 24 and r.data["header"]["frame_count"] == 28
    labels = {f["frame"]: f["labels"] for f in r.data["timeline"] if f["labels"]}
    assert labels == {10: ["SomeFrame"], 11: ["SomeFrame2"], 12: ["undefined"], 13: ["false"], 19: ["SomeFrame2"]}
    assert len(r.data["avm1_scripts"]) == 17
    first = r.data["avm1_scripts"][0]["listing"]
    assert "ConstantPool" in first and "DefineFunction2 function gotoPlay(n@r1)" in first and "Push c0:'// gotoAndPlay('" in first
    f1 = r.data["timeline"][0]
    assert any("as 'clip'" in e for e in f1["events"]) and f1["display_list"][0]["name"] == "clip"
    sh = chars(r, "shape")[1]
    assert sh["svg"].startswith("<svg") and 'fill="#FF0000"' in sh["svg"] and sh["edge_counts"]["lines"] == 4
    assert "## AVM1 DoAction" in md and "## Timeline (root)" in md


def test_avm2_abc_classes_and_disassembly():
    r, md = conv("avm2__bitmap_properties__test.swf")
    abc = r.data["abc"][0]
    names = [c["name"] for c in abc["classes"]]
    assert names == ["Test", "TestBitmapData", "test_fla::MainTimeline"]
    assert abc["classes"][1]["super"] == "flash.display::BitmapData"
    assert abc["classes"][1]["constructor"] == "TestBitmapData(arg1:int = 32, arg2:int = 24):*"
    code = "\n".join(x for m in abc["methods"] for x in m.get("code", []))
    assert "pushstring '///b1.width;'" in code and "getproperty width" in code and "constructprop flash.display::Bitmap, 0" in code
    assert r.summary["actionscript"] == "AS3 (AVM2)"
    assert chars(r, "bitmap")[1]["width"] > 0


def test_static_text_recovered_through_font_table():
    r, md = conv("from_shumway__acid__acid-text-3__test.swf")
    assert r.data["texts"] == [{"id": 2, "kind": "static", "text": "a game by Anton Karlov\nsounds & music by Alexander Ahura"}]
    assert chars(r, "font")[1]["name"] == "Helvetica_8pt_st"


def test_edit_text_html_and_layout():
    r, md = conv("avm1__edittext_margins__test.swf")
    e = chars(r, "edit text")[2]
    assert e["flags"] == ["word_wrap", "multiline", "border", "html", "use_outlines"] and e["color"] == "#000000FF"
    assert e["initial_text"].startswith('<p align="left"><font face="Noto Sans"') and "Sans.</font>" in e["initial_text"]
    assert e["font_height"] == 12.0 and e["align"] == "left" and e["leading"] == 2.0


def test_sounds_and_exports():
    r, md = conv("avm1__sound__test.swf")
    s = chars(r, "sound")
    assert {k: (v["format"], v["duration_s"]) for k, v in s.items()} == {1: ("MP3", 0.907), 2: ("MP3", 1.452)}
    assert r.data["exports"] == {"1": "sound2", "2": "sound1"}


def test_lossless_bitmap_and_jpeg_child():
    r, md = conv("avm1__bitmap_data_colortransform__test.swf")
    b = chars(r, "bitmap")[1]
    assert (b["width"], b["height"], b["format"]) == (256, 8, "32-bit ARGB") and b["image"]["ascii_preview"]
    r, md = conv("from_shumway__bitmapdata__getpixel-from-embedded__test.swf")
    assert r.children[0].format_id == "jpeg" and r.children[0].data["frame"]["width"] == 140
    assert r.data["symbol_classes"]["1"] == "alf"


def test_morph_filters_buttons():
    r, _ = conv("swf__swfs__DefineMorphShape-MX.swf")
    m = chars(r, "morph shape")[1]
    assert m["fill_styles"][0]["type"] == "linear gradient" and len(m["fill_styles"][0]["stops"]) == 2
    assert m["start_paths"] and m["end_paths"]
    r, _ = conv("visual__filters__drop_shadow_angles__test.swf")
    places = [t for c in [r.data["tags"]] + [s["tags"] for s in chars(r, "sprite").values()] for t in c if t["code"] == 70]
    angles = sorted(t["filters"][0]["angle_rad"] for t in places)
    assert len(places) == 5 and angles[1] == 1.57079 and all(t["filters"][0]["type"] == "DropShadow" for t in places)
    r, _ = conv("avm1__button_v6__test.swf")
    b = chars(r, "button")[3]
    assert [x["states"] for x in b["records"]] == [["up", "over", "down"], ["hit"]]


def test_every_tag_decoded_no_raw_left():
    for f in os.listdir(D):
        if not f.endswith(".swf"):
            continue
        r = convert_file(os.path.join(D, f))
        def walk(tags):
            for t in tags:
                assert "raw" not in t and "decode_error" not in t, (f, t["name"])
        walk(r.data["tags"])
        for s in chars(r, "sprite").values():
            walk(s["tags"])


def test_uncompressed_and_lzma_variants_and_damage():
    import lzma
    b = open(os.path.join(D, "avm1__goto_frame2__test.swf"), "rb").read()
    body = zlib.decompress(b[8:])
    fws = b"FWS" + b[3:8] + body
    r = convert_bytes(fws, "x.swf")
    assert r.summary["version"] == "SWF 15 (uncompressed)" and len(r.data["avm1_scripts"]) == 17
    filt = {"id": lzma.FILTER_LZMA1, "dict_size": 1 << 16}
    raw = lzma.compress(body, format=lzma.FORMAT_RAW, filters=[filt])
    props = lzma._encode_filter_properties(filt)
    zws = b"ZWS" + b[3:8] + struct.pack("<I", len(raw)) + props + raw
    r = convert_bytes(zws, "x.swf")
    assert r.data["header"]["compression"] == "LZMA" and len(r.data["avm1_scripts"]) == 17
    for cut in (30, len(fws) // 3, len(fws) - 7):
        r = convert_bytes(fws[:cut], "cut.swf")
        json.dumps(r.to_json()); render(r)


def test_video_streams_rewrapped_as_flv_children():
    # TODO #2: VideoFrame payloads of each DefineVideoStream go to the FLV converter as a child
    r = convert_file(os.path.join(D, "visual__video__colorconversion__h263__test.swf"))
    v = next(c["data"] for c in r.data["characters"].values() if c["kind"] == "video")
    assert v["codec_id"] == 2 and (v["width"], v["height"]) == (640, 480)
    flv = r.children[v["flv_child"]["child_index"]]
    assert flv.format_id == "flv"
    assert flv.summary["video"] == "Sorenson H.263 640x480"  # dims from the H.263 bitstream == DefineVideoStream
    r = convert_file(os.path.join(D, "visual__video__vp6_inter_frames__test.swf"))
    v = next(c["data"] for c in r.data["characters"].values() if c["kind"] == "video")
    assert v["frames_present"] == 16 and v["keyframes"] == 1
    flv = r.children[v["flv_child"]["child_index"]]
    assert flv.format_id == "flv" and flv.summary["tags"] == 16 and flv.summary["keyframes"] == 1


def test_h263_header_16bit_custom_size():
    from a2t.formats.video import h263_picture_header
    # PSC, version 0, TR 5, size 1 (16-bit custom) w=640 h=480, picture type P
    bits = (1 << 55) | (0 << 50) | (5 << 42) | (1 << 39) | (640 << 23) | (480 << 7) | (1 << 5)
    h = h263_picture_header(bits.to_bytes(9, "big"))
    assert (h["temporal_ref"], h["width"], h["height"], h["picture_type"]) == (5, 640, 480, "P (inter)")
