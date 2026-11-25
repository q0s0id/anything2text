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
    # "Layer 1" of the button symbol used to be swallowed by CPicLayer's jump to the
    # LAST end marker of the stream (2026-11-26 fix: the layer ends at the sibling's tag).
    assert [l["name"] for l in tls["Symbol 1"]] == ["Layer 2", "Layer 1"]
    ks = [k for t in tls.values() for l in t for k in l["keyframes"]]
    assert len(ks) == 5 and all(k["alignment"] == "ok" for k in ks)
    assert [k["duration"] for k in tls["Symbol 1"][0]["keyframes"]] == [2, 2]
    assert [k["duration"] for k in tls["Symbol 1"][1]["keyframes"]] == [2, 1]
    assert tls["Symbol 1"][0]["frame_count"] == 4  # button: up/over/down/hit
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


# ── exact object-end check + 2026-11-26 decoder fixes ───────────────────────

def _decoded_streams(path):
    from a2t.cfb import open_cfb
    from a2t.formats.fla import stream_kind
    from a2t.vendor.fla_decoder import decoder
    cf = open_cfb(open(path, "rb").read())
    for e in cf.walk():
        if e.type == 2 and stream_kind(e.name)[0] in ("page", "symbol"):
            b = cf.read(e)
            if b:
                yield e.name, b, decoder.decode_symbol_stream(b)


def _objs(n, cls):
    if isinstance(n, dict):
        if n.get("class") == cls and "_span" in n:
            yield n
        for v in n.values():
            yield from _objs(v, cls)
    elif isinstance(n, list):
        for v in n:
            yield from _objs(v, cls)


def test_exact_object_end_check_on_all_binary_samples():
    from a2t.formats.fla_timeline import object_end_checks
    nframes = 0
    for f in sorted(os.listdir(S)):
        p = os.path.join(S, f)
        if not f.endswith(".fla") or open(p, "rb").read(2) != b"\xd0\xcf":
            continue
        for name, b, dec in _decoded_streams(p):
            chk = object_end_checks(dec["body"], b, dec["class_map"])
            assert chk["root_ends_at_stream_end"], (f, name)
            assert chk["bad_ends"] == [], (f, name, chk["bad_ends"])
            assert all(fr["exact"] for fr in chk["frames"]), (f, name, chk["frames"])
            nframes += len(chk["frames"])
    assert nframes >= 15


def test_object_end_check_flags_a_misaligned_frame():
    from a2t.formats.fla_timeline import object_end_checks, tag_kind_at
    name, b, dec = next(_decoded_streams(os.path.join(S, "avm1__edittext_margins__test.fla")))
    fr = next(_objs(dec["body"], "CPicFrame"))
    # pretend the frame tail was mis-read by a few bytes (first shift that is not a tag position)
    d = next(d for d in range(1, 64) if tag_kind_at(b, fr["_span"][1] - d, dec["class_map"]) == "invalid")
    fr["_span"] = [fr["_span"][0], fr["_span"][1] - d]
    chk = object_end_checks(dec["body"], b, dec["class_map"])
    assert not chk["frames"][0]["exact"] and chk["bad_ends"]
    assert tag_kind_at(b"\x00\x00", 0, []) == "null" and tag_kind_at(b"\x12\x34", 0, []) == "invalid"


def test_sprite_resync_stops_at_sibling_text():
    # Page 1: CPicFrame children = CPicSprite + 2 CPicText. The sprite's undecoded tail used to
    # jump to the first null+INT_MIN marker, which is INSIDE the following CPicText header: the
    # texts vanished and the frame read shape_schema 12 / frame schema 0 (suspect).
    p = os.path.join(S, "avm1__movieclip_get_instance_at_depth__test.fla")
    name, b, dec = next(x for x in _decoded_streams(p) if x[0] == "Page 1")
    fr = next(_objs(dec["body"], "CPicFrame"))
    kids = [c.get("class") or c["child"]["class"] for c in fr["children"]]
    assert kids == ["CPicSprite", "CPicText", "CPicText"]
    sp = next(_objs(dec["body"], "CPicSprite"))
    assert "_resync" not in sp
    assert (sp["_tail"]["offset"], sp["_tail"]["length"], sp["_tail"]["form"]) == (123, 72, "sprite_instance_v1")
    assert sp["_tail"]["fields"]["instance_name"] == ""
    texts = [t["text_content"] for t in _objs(dec["body"], "CPicText")]
    assert texts == ["text", "edittext"]  # were garbled UTF-16 ('琀攀砀琀') before the run fix
    assert fr["frame_schema"] == 23 and fr["timeline"]["tl_label"].startswith('trace("//_root.getInstanceAtDepth(-16384)")')
    r = convert_file(p)
    page = next(s for s in r.data["streams"] if s["name"] == "Page 1")
    assert page["timeline"][0]["alignment"] == "ok" and page["timeline"][0]["name"] == "Layer 1"


def test_cpictext_run_and_instance_name_match_swf_twin():
    # SWF twin: DefineEditText "Noto" / "Sans." size 12, PlaceObject name 'noto_base' at (506, 354.1)
    name, b, dec = next(_decoded_streams(os.path.join(S, "avm1__edittext_margins__test.fla")))
    t = next(_objs(dec["body"], "CPicText"))
    assert t["text_content"] == "Noto\rSans."
    assert t["text_instance_name"] == "noto_base"
    assert t["text_font_size_twips"] == 240 and t["text_font_name"] == "Noto Sans"
    assert t["text_body"]["text_run"]["line_spacing"] == 40
    assert (t["matrix"]["tx"], t["matrix"]["ty"]) == (506.0, 354.1)
    assert "_resync" not in t and t["_span"][1] == 272


def test_cpicswf_component_and_cs4_layer_schema13():
    p = os.path.join(S, "avm1__movieclip_invalid_get_bounds_6__BoundsChild8.fla")
    name, b, dec = next(_decoded_streams(p))
    sw = next(_objs(dec["body"], "CPicSwf"))
    texts = [s["text"] for s in sw["swf_strings"]]
    assert "labels" in texts and "enabled" in texts and any(t.startswith("<component metaDataFetched='true'") for t in texts)
    assert "_resync" not in sw and sw["_tail"]["form"] == "swf_component_instance"
    lay = next(_objs(dec["body"], "CPicLayer"))
    assert lay["layer_schema"] == 13 and lay["layer_field_13"] == 0 and "_resync" not in lay
    r = convert_file(p)
    lay = next(s for s in r.data["streams"] if s.get("timeline"))["timeline"][0]
    assert lay["alignment"] == "ok" and lay["keyframes"][0]["schema"] == 29
    assert lay["keyframes"][0]["script"].startswith("// SWF Version 8")


def _tail_of(fname, cls):
    p = os.path.join(S, fname)
    name, b, dec = next(x for x in _decoded_streams(p) if next(_objs(x[2]["body"], cls), None))
    return b, next(_objs(dec["body"], cls))["_tail"]


def test_sprite_tail_instance_name_matches_swf_twin_and_all_bytes_accounted():
    # SWF twin avm1__custom_clip_methods.swf: PlaceObject name 'childinst' at (106, 94)
    b, t = _tail_of("avm1__custom_clip_methods__test.fla", "CPicSprite")
    assert t["form"] == "sprite_instance_v1" and t["length"] == 354
    assert t["fields"]["instance_name"] == "childinst"
    assert t["fields"]["component_xml"].startswith("<component metaDataFetched='true'")
    # items tile the tail exactly: no gaps, no overlaps
    pos = t["offset"]
    for it in t["items"]:
        assert it["offset"] == pos
        pos += it["length"]
    assert pos == t["offset"] + t["length"]
    assert t["raw_bytes"] + t["string_bytes"] == t["length"]
    assert b[t["offset"]:t["offset"] + 6] == bytes(6)


def test_cpicswf_component_parameters_decoded():
    b, t = _tail_of("avm1__movieclip_invalid_get_bounds_6__BoundsChild8.fla", "CPicSwf")
    ps = t["fields"]["component_params"]
    assert [p["name"] for p in ps] == ["labels", "enabled", "visible", "minHeight", "minWidth"]
    assert {p["name"]: p.get("value") for p in ps} == {"labels": None, "enabled": "true", "visible": "true",
                                                      "minHeight": "0", "minWidth": "0"}
    assert [p["type_code"] for p in ps] == [2, 7, 7, 6, 6]   # Boolean=7, Number=6
    assert [p["category"] for p in ps] == ["", "Other", "Other", "Size", "Size"]
    assert ps[1]["guid"] == "a6d60240-747a-4904-9a49-98272736 2333".replace(" ", "")  # 16 raw bytes after the 00 marker
    assert t["structured"] and t["raw_bytes"] + t["string_bytes"] == t["length"]


def test_button_tails_and_corpus_has_no_unparsed_tail_bytes():
    _, t = _tail_of("avm1__mouse_events__test.fla", "CPicButton")
    assert t["form"] == "button_v19" and t["fields"]["button_actions"].startswith("on(press) {")
    assert "on(releaseOutside)" in t["fields"]["button_actions"]
    _, t = _tail_of("swf__tests__swfs__DefineButton-MX.fla", "CPicButton")
    assert t["form"] == "button_mx_raw" and t["string_bytes"] == 0 and t["length"] == 40
    r = convert_file(os.path.join(S, "avm1__movieclip_invalid_get_bounds_6__BoundsChild8.fla"))
    page = next(s for s in r.data["streams"] if s.get("instances"))
    chk = page["object_end_check"]
    assert chk["undecoded_ranges"] == [] and chk["tails"][0]["length"] == 1571
    inst = page["instances"][0]
    assert inst["component_params"]["minWidth"] == "0"


# ── FLA <-> SWF twin cross-check (TODO #3c) ──────────────────────────────────
SW = os.path.join(os.path.dirname(__file__), "samples", "swf")
TWINS = ["avm1__custom_clip_methods__test", "avm1__edittext_margins__test", "avm1__goto_frame2__test",
         "avm2__soundmixer_stopall__test"]


def _xcheck(stem):
    from a2t.formats.fla_swf_crosscheck import crosscheck
    return crosscheck(convert_file(os.path.join(S, stem + ".fla")).data, convert_file(os.path.join(SW, stem + ".swf")).data)


def test_fla_swf_twins_agree_on_frames_labels_scripts_instances():
    for stem in TWINS:
        r = _xcheck(stem)
        assert r["ok"], (stem, [c for c in r["checks"] if not c["ok"]])
    r = {c["check"]: c for c in _xcheck("avm1__goto_frame2__test")["checks"]}   # XFL: labels incl. 'undefined' / 'false'
    assert r["frame_labels"]["fla"] == [(9, "SomeFrame"), (10, "SomeFrame2"), (11, "undefined"), (12, "false"), (18, "SomeFrame2")]
    assert r["total_frames"]["swf"] == 28 and r["instance_names"]["fla"] == ["clip"]
    r = {c["check"]: c for c in _xcheck("avm1__custom_clip_methods__test")["checks"]}   # binary FLA
    assert r["instance_names"]["fla"] == ["childinst"] and r["script_frames"]["fla"] == [0, 1, 2]
    assert _xcheck("avm1__custom_clip_methods__test")["fla_kind"] == "binary"
    r = {c["check"]: c for c in _xcheck("avm2__soundmixer_stopall__test")["checks"]}
    assert r["script_frames_as3"]["fla"] == [0, 1, 2] and r["scene_names"]["swf"] == ["Scene 1"]


def test_fla_swf_crosscheck_detects_disagreement():
    from a2t.formats.fla_swf_crosscheck import crosscheck
    fla = convert_file(os.path.join(S, "avm1__custom_clip_methods__test.fla")).data
    swf = convert_file(os.path.join(SW, "avm1__custom_clip_methods__test.swf")).data
    swf["timeline"][1]["display_list"][0]["name"] = "other"                  # renamed instance
    swf["timeline"][0]["display_list"][0]["transform"]["x"] = 200.0          # moved instance
    swf["timeline"][2]["events"] = []                                        # frame script gone
    bad = {c["check"] for c in crosscheck(fla, swf)["checks"] if not c["ok"]}
    assert {"script_frames", "instance_positions"} <= bad
