"""FLA/XFL tests on real Flash/Animate documents from the Ruffle test-suite (see samples/fla/NOTICE.md)."""
import json
import os
import shutil

import pytest

from a2t.cfb import open_cfb
from a2t.core import Options
from a2t.formats.fla import decode_bitmap_dat, flash_strings
from a2t.formats.xfl_model import decode_edges, parse_number
from a2t.markdown import render
from a2t.registry import convert_file, pick
from a2t.zipread import ZipArchive
from conftest import SAMPLES

D = os.path.join(SAMPLES, "fla")


def conv(name, **kw):
    r = convert_file(os.path.join(D, name), Options(**kw))
    json.dumps(r.to_json())
    md = render(r)
    return r, md


def test_sniff_both_containers():
    for n in ("avm1__goto_frame2__test.fla", "avm1__custom_clip_methods__test.fla"):
        data = open(os.path.join(D, n), "rb").read()
        assert pick(data, n).id == "fla"
        assert pick(data, "noext").id == "fla"  # content sniffing alone


def test_zip_reader_tolerates_flash_quirk():
    z = ZipArchive(open(os.path.join(D, "avm1__goto_frame2__test.fla"), "rb").read())
    assert any("central directory" in w for w in z.warnings)
    names = [e.name for e in z.entries]
    assert "DOMDocument.xml" in names and "LIBRARY/Symbol 1.xml" in names
    for e in z.entries:
        if not e.is_dir:
            assert z.read(e) is not None and not e.warnings  # CRC verified


def test_xfl_scenes_scripts_symbols():
    r, md = conv("avm1__goto_frame2__test.fla")
    assert not r.errors
    d = r.data
    assert d["container"] == "xfl-zip"
    assert d["document"]["attributes"]["creatorInfo"] == "Adobe Flash Professional CS6"
    assert d["document"]["width"] == 550 and "width" in d["document"]["defaults_applied"]
    assert [s["name"] for s in d["scenes"]] == ["Scene 1", "Scene 2"]
    assert d["scenes"][0]["frames"] == 13 and d["scenes"][1]["frames"] == 15
    assert len(d["scripts"]) == 17
    s1 = d["scripts"][0]
    assert s1["layer"] == "Layer 1" and s1["frame"] == 1 and "function gotoPlay(n)" in s1["script"]
    labels = [f.get("name") for l in d["scenes"][0]["timeline"]["layers"] for f in l["frames"] if f.get("name")]
    assert labels == ["SomeFrame", "SomeFrame2", "undefined"]
    sym = d["library"]["symbols"][0]
    assert sym["name"] == "Symbol 1" and sym["stats"] == {"layers": 1, "frames": 2, "keyframes": 2}
    inst = d["scenes"][0]["timeline"]["layers"][1]["frames"][0]["elements"][0]
    assert inst["type"] == "DOMSymbolInstance" and inst["libraryItemName"] == "Symbol 1" and inst["name"] == "clip"
    assert inst["matrix"]["decomposed"]["x"] == 21.25
    assert "gotoAndStop(\"Scene 2\", n);" in md and "## Scene 'Scene 2' — keyframes" in md
    assert d["files"]["bin/SymDepend.cache"]["decoded"]["symbols"] == ["Symbol 1"]


def test_xfl_shape_edges():
    r, _ = conv("avm1__goto_frame2__test.fla")
    shape = r.data["library"]["symbols"][0]["timeline"]["layers"][0]["frames"][0]["elements"][0]
    assert shape["type"] == "DOMShape"
    edge = shape["edges"][0]
    dec = edge["decoded"]
    assert dec["bbox_px"] == [-21.25, -21.25, 21.25, 21.25]
    assert dec["commands_twips"][0] == ["M", 425.0, -425.0]
    assert dec["svg_path_px"].startswith("M 21.25 -21.25 L 21.25 21.25")
    assert shape["fills"][0]["children"][0]["color"] == "#FF0000"


def test_edge_language():
    assert parse_number("#1A.8") == 26.5
    assert parse_number("#FFFF38.00") == -200
    d = decode_edges("!0 0[100 0 100 100|0 100S2/0 0")
    assert [c[0] for c in d["commands_twips"]] == ["M", "Q", "L", "L"]
    assert d["selection_markers"] == [2]
    assert d["bbox_px"] == [0, 0, 5, 5]


def test_xfl_text_fields():
    r, md = conv("from_shumway__acid__acid-text__test.fla")
    texts = [e for l in r.data["scenes"][0]["timeline"]["layers"] for f in l["frames"] for e in f["elements"]
             if e["type"] == "DOMDynamicText"]
    assert texts and texts[0]["textRuns"][0]["characters"]
    assert "DOMDynamicText:" in md and "text=" in md


def test_xfl_bitmap_palette_dat_matches_png():
    r, md = conv("avm2__bitmap_properties__test.fla")
    m = r.data["library"]["media"][0]
    assert m["type"] == "DOMBitmapItem" and m["linkageClassName"] == "TestBitmapData"
    dec = m["_bin"]["decoded"]
    assert dec["kind"] == "flash lossless bitmap palette" and (dec["width"], dec["height"]) == (32, 24)
    assert dec["palette_argb"] == ["#FFFFFFFF", "#FF000000"]
    assert dec["pixels_decoded"] and "@@@@" in dec["ascii_preview"]
    # pixel-exact against the PNG kept in the library (4-bit palette PNG, filter 0 rows)
    import struct, zlib
    z = ZipArchive(open(os.path.join(D, "avm2__bitmap_properties__test.fla"), "rb").read())
    png = z.read(z.get("LIBRARY/test.png"))
    q, idat = 8, b""
    while q < len(png):
        ln, t = struct.unpack_from(">I4s", png, q)
        if t == b"IDAT":
            idat += png[q + 8:q + 8 + ln]
        q += 12 + ln
    rows = zlib.decompress(idat)
    dat = z.read(z.get("bin/M 1 1630374883.dat"))
    raw = b""
    p = 27 + 8 + 1
    while True:
        ln = struct.unpack_from("<H", dat, p)[0]; p += 2
        if not ln:
            break
        raw += dat[p:p + ln]; p += ln
    idx = zlib.decompress(raw)
    for y in range(24):
        line = rows[y * 17:(y + 1) * 17]
        assert line[0] == 0
        nib = [v for b in line[1:] for v in (b >> 4, b & 15)]
        assert nib == list(idx[y * 32:(y + 1) * 32])
    assert "## Bitmap previews" in md


def test_xfl_sound_and_video_items():
    r, md = conv("avm2__soundmixer_stopall__test.fla")
    snd = {m["name"]: m for m in r.data["library"]["media"]}
    assert snd["noise.mp3"]["format"] == "44kHz 16bit Mono" and snd["noise.mp3"]["_bin"]["decoded"]["kind"] == "MP3"
    r, md = conv("swf__tests__swfs__DefineVideoStream.fla")
    v = r.data["library"]["media"][0]
    assert v["type"] == "DOMVideoItem"


def test_xfl_mask_group_motion():
    r, md = conv("from_shumway__acid__acid-mask__test.fla")
    types = set()

    def walk(o):
        if isinstance(o, dict):
            types.add(o.get("type"))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(r.data)
    assert {"DOMGroup", "AnimationCore", "DOMFolderItem"} <= types
    anim = {l.get("animationType") for s in r.data["library"]["symbols"] for l in s["timeline"]["layers"]}
    assert "motion object" in anim
    assert "motionObjectXML" in json.dumps(r.to_json())


def test_xfl_filters():
    r, md = conv("avm2__bevel_filter__test.fla")
    assert "filters=BevelFilter" in md


def test_xfl_loose_folder(tmp_path):
    z = ZipArchive(open(os.path.join(D, "avm1__goto_frame2__test.fla"), "rb").read())
    for e in z.entries:
        p = tmp_path / e.name
        if e.is_dir:
            p.mkdir(parents=True, exist_ok=True)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(z.read(e))
    a = convert_file(str(tmp_path / "test.xfl"))
    b = convert_file(str(tmp_path))
    assert a.format_id == b.format_id == "fla"
    assert a.data["container"] == "xfl-folder"
    assert len(a.data["scripts"]) == 17 and a.data["scenes"][1]["frames"] == 15


def test_cfb_reader_matches_olefile():
    olefile = pytest.importorskip("olefile")
    for n in os.listdir(D):
        p = os.path.join(D, n)
        if open(p, "rb").read(8) != bytes.fromhex("d0cf11e0a1b11ae1"):
            continue
        c, o = open_cfb(p), olefile.OleFileIO(p)
        assert sorted(map(tuple, c.listdir())) == sorted(map(tuple, o.listdir()))
        for s in c.listdir():
            assert c.openstream(s).read() == o.openstream(s).read()


def test_legacy_scripts_library_publish():
    r, md = conv("avm1__custom_clip_methods__test.fla")
    assert not r.errors
    d = r.data
    assert d["container"] == "cfb"
    assert r.summary["frame_rate"] == 12 and r.summary["stage"] == "550×400 px"
    assert "Flash Player 7" in r.summary["flash_player_target"]
    assert d["contents_analysis"]["library"][1]["name"] == "child"
    scripts = [s["script"] for s in d["scripts"]]
    assert any("function global_function()" in s for s in scripts)
    assert any("this.childinst.child_function();" in s for s in scripts)
    page = next(s for s in d["streams"] if s["name"] == "Page 1")
    assert page["root_class"] == "CPicPage" and page["consumed_bytes"] == page["size"]
    assert page["layers"][0]["name"] == "Layer 1" and page["layers"][0]["keyframes"] == 3
    assert page["instances"][0]["class"] == "CPicSprite" and page["instances"][0]["x"] == 106.0
    assert "| Layer 1 | 1 | CPicSprite | 106.0 | 94.0 | 1 | childinst | child |" in md
    # every stream is kept raw → lossless
    for s in d["streams"]:
        assert len(s["raw"].data) == s["size"]


def test_legacy_timestamped_streams_and_button():
    r, md = conv("avm1__movieclip_library_state_values__test.fla")
    names = [s["name"] for s in r.data["streams"]]
    assert any(n.startswith("P 1 ") for n in names) and any(n.startswith("S 1 ") for n in names)
    assert all("name_timestamp" in s for s in r.data["streams"] if s["kind"] in ("page", "symbol"))
    r, md = conv("swf__tests__swfs__DefineButton-MX.fla")
    assert r.data["contents_analysis"]["library"][1]["type"] == "button"


def test_legacy_text():
    r, md = conv("avm1__edittext_margins__test.fla")
    assert r.data["scripts"] and "createTextField" in "".join(s["script"] for s in r.data["scripts"]) or \
        any("TextField" in st["text"] for s in r.data["streams"] for st in s.get("strings", []))


def test_flash_strings():
    b = b"xx\xff\xfe\xff\x02h\x00i\x00yy\xff\xfe\xff\xff\x03\x00a\x00b\x00c\x00"
    assert [(s["offset"], s["text"]) for s in flash_strings(b)] == [(2, "hi"), (12, "abc")]


def test_corrupted_fla_is_reported_not_crashing(tmp_path):
    src = open(os.path.join(D, "avm1__custom_clip_methods__test.fla"), "rb").read()
    p = tmp_path / "bad.fla"
    p.write_bytes(src[:1500])
    r = convert_file(str(p))
    assert r.format_id in ("fla", "generic")
    json.dumps(r.to_json())
    p.write_bytes(open(os.path.join(D, "avm1__goto_frame2__test.fla"), "rb").read()[:3000])
    r = convert_file(str(p))
    json.dumps(r.to_json())
    render(r)


def test_xfl_embedded_video_dat_decoded_and_flv_child():
    # bin/M 2 ….dat of DOMVideoItem dummy.flv (videoType "h263 media", fps 24, 8x8, length 1/6 s)
    import os
    from a2t.registry import convert_file
    r = convert_file(os.path.join(os.path.dirname(__file__), "samples", "fla", "swf__tests__swfs__DefineVideoStream.fla"))
    v = r.data["files"]["bin/M 2 1487820215.dat"]["decoded"]
    assert v["kind"] == "flash embedded video" and v["codec"] == "Sorenson H.263"
    assert (v["fps"], v["width"], v["height"], v["frame_count"]) == (24.0, 8, 8, 4)
    assert abs(v["duration_s"] - 4 / 24) < 1e-12
    hs = [f["h263"] for f in v["frames"]]
    assert [h["temporal_ref"] for h in hs] == [0, 1, 2, 3]
    assert [h["picture_type"] for h in hs] == ["I (key)", "P (inter)", "P (inter)", "P (inter)"]
    assert all((h["width"], h["height"]) == (8, 8) for h in hs)
    assert v["data_offset"] + v["data_size"] == v["tail"]["offset"]  # every byte accounted for
    child = r.children[v["flv_child_index"]]
    assert child.format_id == "flv" and child.summary["tags"] == 4 and child.summary["keyframes"] == 1
    assert child.summary["video"] == "Sorenson H.263 8x8"


def test_video_dat_rejects_non_video():
    from a2t.formats.fla import decode_video_dat
    assert decode_video_dat(b"\x03\x05" + bytes(200)) is None
    assert decode_video_dat(b"") is None
