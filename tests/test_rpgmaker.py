"""RPG Maker: RGSSAD v1/v3 archives, Ruby Marshal 4.8 (.rvdata2 etc.), MV/MZ encrypted assets; rubymarshal cross-check."""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from a2t.markdown import render  # noqa: E402
from a2t.registry import convert_bytes, convert_file  # noqa: E402
from a2t.formats.rpgmaker import marshal_load  # noqa: E402
import gen_rpgmaker_samples as G  # noqa: E402

S = os.path.join(ROOT, "tests", "samples", "rpgmaker")
DEVPY = os.environ.get("A2T_DEVVENV_PYTHON", "/workspace/a2t-devvenv/bin/python")


def conv(name):
    return convert_file(os.path.join(S, name))


def test_samples_reproducible():
    for n, b in G.files().items():
        assert open(os.path.join(S, n), "rb").read() == b, n


def test_actors_marshal_graph():
    r = conv("Actors.rvdata2")
    assert r.format_id == "ruby_marshal" and not r.errors and not r.unparsed
    v = r.data["value"]
    assert v[0] is None and v[1]["$class"] == "RPG::Actor" and v[1]["@name"] == "Эрик" and v[1]["@note"] == "hero\nline2"
    assert v[1]["@exp"] == 123456789012 and v[1]["@debt"] == -987654321098 and v[1]["@neg"] == -129 and v[1]["@big"] == 300
    assert v[1]["@flags"] == {"$hash": [[{"$sym": "fast"}, True], [2, None]], "$default": 0}
    assert v[2]["@features"] == {"$link": 4} and v[2]["@class_id"] == {"$sym": "fast"}
    assert v[2]["@big"] == 1 << 40 and v[2]["@neg"] == -(1 << 31) and v[2]["@debt"] == float("inf")
    assert r.summary["element_classes"] == {"RPG::Actor": 2}
    assert "1: Эрик" in render(r)


def test_map_user_types_and_exotics():
    r = conv("Map001.rvdata2")
    assert not r.errors
    m = r.data["value"]
    assert m["@data"]["xsize"] == 3 and m["@data"]["zsize"] == 2 and m["@data"]["data"] == list(range(-6, 6))
    assert m["@tone"] == {"$class": "Tone", "red": -34.0, "green": 0.0, "blue": 68.0, "gray": 170.0}
    assert m["@color"]["alpha"] == 255.0 and m["@rect"]["height"] == 48 and m["@mystery"]["$dump"].data == b"\1\2\3"
    ex = m["@exotic"]
    assert ex[0] == {"$class": "Point", "$struct": True, "x": 1, "y": 2} and ex[1] == {"$regexp": "ab+", "options": 1}
    assert ex[2] == {"$class_ref": "RPG::Map"} and ex[3] == {"$user_class": "MyStr", "$value": "z"}
    assert ex[4] == {"$extended": "Kind", "$value": []} and ex[5] == {"$class": "Vec", "$marshal_load": [1, 2]}
    assert m["@again"] == {"$link": 4, "$class": "RPG::Event"}


def test_scripts_children():
    r = conv("Scripts.rvdata2")
    assert [s["title"] for s in r.data["scripts"]] == ["Window_Base", "Main"]
    assert r.children[0].source["path"].endswith("000_Window_Base.rb")
    assert "class Window_Base" in json.dumps(r.children[0].to_json())


@pytest.mark.parametrize("name,ver,inner", [("Game.rgssad", 1, "Data/Actors.rxdata"), ("Game.rgss2a", 1, "Data/Actors.rvdata"),
                                            ("Game.rgss3a", 3, "Data/Actors.rvdata2")])
def test_rgssad_archives(name, ver, inner):
    r = conv(name)
    assert r.format_id == "rgssad" and not r.errors and r.summary["version"] == ver and not r.unparsed
    names = [m["name"] for m in r.data["members"]]
    assert inner.replace("/", "\\") in names
    ch = r.children[names.index(inner.replace("/", "\\"))]
    assert ch.format_id == "ruby_marshal" and ch.data["value"][1]["@name"] == "Эрик"
    if ver == 3:
        assert r.children[1].children[1].source["path"].endswith("001_Main.rb")
        assert r.children[2].format_id == "png" and r.data["header"]["header_key"] == "0x12345678"


def test_rgssad_damaged():
    b = open(os.path.join(S, "Game.rgss3a"), "rb").read()
    r = convert_bytes(b[:60], "x.rgss3a")
    assert r.format_id == "rgssad"
    r = convert_bytes(b"RGSSAD\0\x01" + b"\xff" * 40, "x.rgssad")
    assert r.format_id == "rgssad" and r.errors and r.unparsed


def test_mv_encrypted_assets():
    r = conv("mvgame/img/pictures/hero.rpgmvp")
    assert r.summary["decrypted"] and r.data["key_source"].startswith("encryptionKey from ") and r.children[0].format_id == "png"
    assert r.data["key"] == G.MV_KEY.hex()
    r = conv("mvgame/audio/se/beep.rpgmvo")
    assert r.children[0].format_id == "ogg"
    assert conv("mvgame/img/faces/face.png_").children[0].format_id == "png"
    r = conv("lonely.rpgmvp")
    assert r.children[0].format_id == "png" and r.data["key"] == bytes(range(100, 116)).hex() and "recovered" in r.data["key_source"]
    r = conv("nokey.rpgmvo")
    assert not r.summary["decrypted"] and "no System.json" in r.data["note"] and len(r.unparsed) == 2


def test_marshal_damage_is_partial():
    b = G.actors()
    for cut in (3, 50, len(b) - 3):
        r = convert_bytes(b[:cut], "x.rvdata2")
        assert r.format_id == "ruby_marshal" and r.errors
    with pytest.raises(ValueError):
        marshal_load(b"\x04\x08@\x06")  # link to nothing


def test_rubymarshal_crosscheck():
    if not os.path.exists(DEVPY) or subprocess.run([DEVPY, "-c", "import rubymarshal"], capture_output=True).returncode:
        pytest.skip("rubymarshal not available in the dev venv")
    out = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_marshal.py")], capture_output=True, text=True, timeout=300)
    res = json.loads(out.stdout)
    bad = {k: v for k, v in res.items() if v != "ok"}
    assert len(res) >= 150 and not bad, list(bad.items())[:1]


REAL = "/workspace/a2t-realcorpus/rpgmaker"  # RMEx/RME VX Ace project Data/*.rvdata2 (fetched from GitHub)


def test_real_vx_ace_data_files():
    if not os.path.isdir(REAL):
        pytest.skip("real RPG Maker corpus not present")
    for n in sorted(os.listdir(REAL)):
        r = convert_file(os.path.join(REAL, n))
        assert r.format_id == "ruby_marshal" and not r.errors and not r.unparsed, n
    s = convert_file(os.path.join(REAL, "Scripts.rvdata2"))
    assert s.summary["scripts"] == 129 and s.data["scripts"][2]["title"] == "Vocab"
    assert "Vocab" in json.dumps(s.children[2].to_json())
    a = convert_file(os.path.join(REAL, "Actors.rvdata2"))
    assert a.summary["element_classes"] == {"RPG::Actor": 10}


def test_real_files_match_rubymarshal():
    if not os.path.isdir(REAL) or not os.path.exists(DEVPY) or subprocess.run([DEVPY, "-c", "import rubymarshal"], capture_output=True).returncode:
        pytest.skip("real corpus or rubymarshal not available")
    code = ("import sys, json, glob; sys.path.insert(0, %r); sys.path.insert(0, %r)\n"
            "import crosscheck_marshal as C\nfrom rubymarshal.reader import loads\nfrom a2t.formats.rpgmaker import marshal_load\n"
            "res = {}\n"
            "for p in sorted(glob.glob(%r + '/*.rvdata2')):\n"
            "    if p.endswith('Scripts.rvdata2'): continue  # rubymarshal fails on its strings\n"
            "    b = open(p, 'rb').read()\n"
            "    res[p] = json.dumps(C.ours_norm(marshal_load(b)[0]), sort_keys=True, default=str) == json.dumps(C.theirs_norm(loads(b), set()), sort_keys=True, default=str)\n"
            "print(json.dumps(res))\n") % (os.path.join(ROOT, "tools"), os.path.join(ROOT, "src"), REAL)
    res = json.loads(subprocess.run([DEVPY, "-c", code], capture_output=True, text=True, check=True).stdout)
    assert len(res) == 15 and all(res.values()), res
