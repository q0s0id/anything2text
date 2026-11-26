"""Unity Sprite -> PNG crops (formats/unity_sprite.py) + SpriteAtlas render data; UnityPy cross-check when the dev venv
is present (tools/crosscheck_unity_sprite.py)."""
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import gen_unity_samples as G  # noqa: E402
from a2t.registry import convert_file  # noqa: E402
from a2t.formats import unity_sprite as US  # noqa: E402

S = os.path.join(ROOT, "tests", "samples", "unity", "tt_sprite_crop.assets")
DEVPY = os.environ.get("A2T_DEVVENV_PYTHON", "/workspace/a2t-devvenv/bin/python")
REAL = "/workspace/a2t-realcorpus/unity"


def tex(x, y):
    return (x * 30 + 1, y * 30 + 1, 77, 255)


@pytest.fixture(scope="module")
def rep():
    return convert_file(S)


def sprite(rep, name):
    o = next(o for o in rep.data["objects"] if o.get("name") == name and o["class"] == "Sprite")
    return o["extracted"]


def test_crops_rotations_and_atlas(rep):
    assert not rep.errors
    got = {}
    for name in ("plain", "flip_h", "flip_v", "rot180", "rot90", "fractional", "split_alpha", "tight", "atlased", "by_tag"):
        e = sprite(rep, name)
        assert e["image"]["detected"] == "png", name
        got[name] = e["image"]
    assert got["plain"]["size"] == [3, 2] and got["rot90"]["size"] == [3, 2] and got["fractional"]["crop"] == [1, 1, 2, 3]
    assert got["rot90"]["unrotated"] == "rotate_90" and got["flip_h"]["unrotated"] == "flip_horizontal"
    assert got["atlased"]["render_data"].startswith("SpriteAtlas 'sheet_atlas'") and got["atlased"]["crop"] == [5, 0, 3, 3]
    assert got["by_tag"]["render_data"].startswith("SpriteAtlas") and got["by_tag"]["crop"] == [2, 5, 2, 2]
    assert got["split_alpha"]["alpha_from"].startswith("alphaTexture") and got["tight"]["mask"].endswith("10 texels kept")
    assert "external file" in sprite(rep, "external")["image_note"]
    atlas = next(o for o in rep.data["objects"] if o["class"] == "SpriteAtlas")["extracted"]
    assert atlas["render_data"] == 2 and atlas["sprite_names"] == ["atlased", "by_tag"] and atlas["textures"] == [1]
    assert rep.children[got["plain"]["child"]].summary["size"] == "3×2"


def _img(name):
    sheet = (8, 8, G.SHEET)
    alpha = (8, 8, b"".join(bytes((v, v, v, 255)) for v in range(0, 256, 4)))
    spec = next(s for s in G.SPRITE_SPECS if s[0] == name)
    rd = {"textureRect": dict(zip(("x", "y", "width", "height"), spec[1])), "settingsRaw": spec[2]}
    if spec[3]:
        rd["textureRect"] = dict(zip(("x", "y", "width", "height"), G.ATLAS_RECTS[spec[3][1]]))
    mesh = None
    if name == "tight":
        x, y, w, h = spec[1]
        mesh = ([(x / 8, y / 8), ((x + w) / 8, y / 8), (x / 8, (y + h) / 8)], [(0, 1, 2)])
    w, h, rgba, _ = US.sprite_image(sheet, rd, alpha if spec[5] else None, mesh)
    return w, h, lambda X, Y: tuple(rgba[(Y * w + X) * 4:(Y * w + X) * 4 + 4])


def test_pixel_values_follow_unitypy_transforms():
    w, h, px = _img("plain")
    assert (w, h) == (3, 2) and px(0, 0) == tex(1, 3) and px(2, 1) == tex(3, 2)        # top-down output
    assert _img("flip_h")[2](0, 0) == tex(2, 1)
    assert _img("flip_v")[2](0, 0) == tex(0, 0)
    assert _img("rot180")[2](0, 0) == tex(2, 0)
    w, h, px = _img("rot90")
    assert (w, h) == (3, 2) and px(0, 0) == tex(5, 6) and px(2, 1) == tex(4, 4)
    assert _img("fractional")[2](0, 0) == tex(1, 3)
    assert _img("split_alpha")[2](0, 0) == tex(2, 5)[:3] + (4 * (5 * 8 + 2),)
    w, h, px = _img("tight")
    assert px(0, 0) == tex(0, 7) and px(1, 0) == (0, 0, 0, 0) and px(3, 3) == tex(3, 4)
    assert _img("atlased")[2](0, 0) == tex(5, 2) and _img("by_tag")[2](0, 0) == tex(2, 6)


def test_helpers_edge_cases():
    rgba = bytes(range(16))   # 2x2
    w, h, rows = US.crop(2, 2, rgba, (1, 1, 2, 2))                   # half outside -> zero padded
    assert (w, h) == (2, 2) and rows[0] == rgba[12:16] + bytes(4) and rows[1] == bytes(8)
    assert US.crop(2, 2, rgba, (0, 0, 0, 0))[:2] == (0, 0)
    assert US.guid_key([{"data[0]": 1, "data[1]": 2, "data[2]": 3, "data[3]": 4}, 5]) == ((1, 2, 3, 4), 5)
    assert US.atlas_entry({"m_RenderDataMap": {"$map": []}}, [{}, 1]) is None and US.guid_key(None) is None


def test_existing_sprite_sample_still_decodes():
    r = convert_file(os.path.join(ROOT, "tests", "samples", "unity", "tt_mesh.assets"))
    e = next(o for o in r.data["objects"] if o["class"] == "Sprite")["extracted"]
    assert e["image"]["size"] == [2, 2] and e["image"]["unrotated"] == "rotate_90"


def test_crosscheck_with_unitypy():
    if not os.path.exists(DEVPY) or subprocess.run([DEVPY, "-c", "import UnityPy"], capture_output=True).returncode:
        pytest.skip("dev venv with UnityPy not available")
    files = [S] + [os.path.join(REAL, f) for f in ("atlas_test", "banner_1", "xinzexi_2_n_tex") if os.path.exists(os.path.join(REAL, f))]
    p = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_unity_sprite.py")] + files, capture_output=True,
                       text=True, timeout=600)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    assert p.stdout.strip().splitlines()[-1] == f"OK {10 + (9 if len(files) == 4 else 0)}"
