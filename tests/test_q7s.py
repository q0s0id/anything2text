import json
import os

from conftest import SAMPLES
from a2t.core import Options
from a2t.registry import convert_bytes, convert_file, pick

D = os.path.join(SAMPLES, "q7s")


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def field(rep, name):
    return next(r for r in rep.data["theme_fields"] if r["field"] == name)


def test_editor_theme_with_backdrop():
    rep = conv("editor_backdrop.q7s")
    assert rep.format_id == "q7s"
    assert rep.summary["valid_for_q0editor"] and rep.summary["valid_for_q0player"]
    acc = field(rep, "accent")["value"]
    assert acc["hex"] == "#C8102E" and acc["rgba"] == [200, 16, 46, 255]
    assert field(rep, "canvas_bg")["state"] == "set"
    assert field(rep, "stage_border") == {"field": "stage_border", "used_by": "editor", "state": "default",
                                          "value": {"hex": "#808080", "rgba": [128, 128, 128, 255], "css": "rgba(128, 128, 128, 1)"}}
    assert field(rep, "viewport_bg")["state"] == "default" and field(rep, "viewport_bg")["value"]["hex"] == "#181818"
    assert field(rep, "cursors")["value"]["shadow"] == 45
    assert rep.data["canvas_backdrop"]["extension"] == "png"
    assert rep.children and rep.children[0].format_id == "png"
    md = rep.to_markdown(Options()) if hasattr(rep, "to_markdown") else ""
    assert md == "" or "#C8102E" in md


def test_player_theme_and_unknown_fields():
    rep = conv("player.q7s")
    assert rep.summary["valid"] and field(rep, "viewport_bg")["state"] == "set"
    assert field(rep, "canvas_bg")["state"] == "default"


def test_bad_theme_validation():
    rep = conv("bad.q7s")
    p = rep.data["problems"]
    assert not rep.summary["valid_for_q0editor"] and not rep.summary["valid_for_q0player"]
    assert any("`r` = 300 is not a u8" in x for x in p)
    assert "q7s canvas backdrop has an unsupported image extension" in p
    assert rep.data["unknown_theme_fields"] == ["wobble"]
    # version check is reported once the serde-level parse would succeed
    d = json.load(open(os.path.join(D, "bad.q7s")))
    d["theme"]["accent"] = {"r": 1, "g": 2, "b": 3}
    del d["canvas_backdrop"]
    r2 = convert_bytes(json.dumps(d).encode(), "x.q7s")
    assert r2.data["problems"] == ["unsupported q7s version 2"]
    d["version"], d["kind"] = 1, "palette"
    assert convert_bytes(json.dumps(d).encode(), "x.q7s").data["problems"] == ["q7s kind is not 'theme'"]
    del d["theme"]["stroke_dark"]
    d["kind"] = "theme"
    assert "theme: missing field `stroke_dark`" in convert_bytes(json.dumps(d).encode(), "x.q7s").data["problems"]


def test_magic_beats_json_only_for_q7s():
    data = open(os.path.join(D, "theme_as.json"), "rb").read()
    assert pick(data, "theme_as.json").id == "q7s"
    assert pick(b'{"magic": "zip", "kind": "theme"}', "a.json").id == "json"
    assert pick(b'{"a": 1}', "a.json").id == "json"


def test_profile_full():
    rep = conv("bullet.q0build")
    assert rep.format_id == "q0build" and rep.summary["valid"]
    assert rep.summary["targets"] == ["windows-x64", "linux-x86_64"]
    assert rep.data["file_stems_without_date"]["windows-x64"] == "Bullet-Box-1.2.0-windows-x64"
    assert rep.data["output_folder"] == "/home/q0s/games/build"
    assert rep.data["manifest_problems"] == []
    assert all(r["state"] == "set" for r in rep.data["fields"])


def test_profile_partial_defaults_and_errors():
    rep = conv("partial.q0build")
    st = {r["field"]: r for r in rep.data["fields"]}
    assert st["targets.windows_x64"]["state"] == "default" and st["targets.windows_x64"]["value"] is True
    assert st["linux.category"]["value"] == "Game"
    assert rep.data["load_errors"] == ["output.zip: expected a boolean, got 'yes'"]
    assert not rep.summary["valid"]
    assert rep.data["unknown_fields"] == ["extra"]
    mp = rep.data["manifest_problems"]
    assert "the app needs a name" in mp and any("anti-aliasing" in x for x in mp)
    assert rep.summary["targets"] == ["windows-x64", "android-arm64"]


def test_qir_detected_by_trailer_without_extension():
    data = open(os.path.join(SAMPLES, "qvm", "exe.qir"), "rb").read()
    assert pick(data, "Game.exe").id == "qir"
    assert pick(data, "Game.AppImage").id == "qir"
    big = b"\x7fELF" + b"\0" * 70000 + data
    assert pick(big, "Game.AppImage").id == "qir"
    assert pick(b"\x7fELF" + b"\0" * 70000, "x.AppImage").id != "qir"
