"""Block-compressed texture decoders (a2t.texdecode) + Unity Texture2D -> PNG wiring; texture2ddecoder / UnityPy
cross-checks when the dev venv is present."""
import os
import struct
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from a2t import texdecode as X  # noqa: E402
from a2t.registry import convert_file  # noqa: E402
import gen_unity_samples as G  # noqa: E402

S = os.path.join(ROOT, "tests", "samples", "unity")
DEVPY = os.environ.get("A2T_DEVVENV_PYTHON", "/workspace/a2t-devvenv/bin/python")
SAMPLES = {n: (w, h, f, d) for n, w, h, f, d in G.compressed_tex_blocks()}


def px(rgba, w, x, y):
    return tuple(rgba[(y * w + x) * 4:(y * w + x) * 4 + 4])


def test_dxt1_modes_and_layout():
    w, h, _, d = SAMPLES["dxt1_8x8"]
    img = X.decode("DXT1", w, h, d)
    assert len(img) == 8 * 8 * 4
    assert px(img, 8, 0, 0) == (255, 0, 0, 255) and px(img, 7, 0, 0) != px(img, 8, 4, 0)
    assert px(img, 8, 5, 1) == (0, 0, 255, 255)                     # block 1: all colour 1
    assert px(img, 8, 2, 6) == (127, 0, 127, 255)                   # block 2: 3-colour mode midpoint
    assert px(img, 8, 6, 6) == (0, 0, 0, 255)                       # block 3: 3-colour black (opaque, Unity DXT1)


def test_dxt5_alpha_ramp_and_cropping():
    w, h, _, d = SAMPLES["dxt5_6x5"]
    img = X.decode("DXT5", w, h, d)
    assert len(img) == 6 * 5 * 4
    ramp = [255, 0] + [(7 - i) * 255 // 7 for i in range(1, 7)]   # integer interpolation (as Texture2DDecoder)
    for i in range(4):
        assert px(img, 6, i, 0) == (255, 255, 255, ramp[i])
    assert px(img, 6, 4, 4)[3] == ramp[0]   # second block column/row starts its own ramp


def test_etc_and_eac():
    img = X.decode("ETC_RGB4", 8, 4, SAMPLES["etc1_8x4"][3])
    assert px(img, 8, 0, 0) == (255, 2, 2, 255) and px(img, 8, 3, 3) == (2, 255, 2, 255)
    img = X.decode("ETC2_RGBA8", 4, 4, SAMPLES["etc2rgba8_4x4"][3])
    assert px(img, 4, 0, 0) == (255, 2, 2, 125)
    img = X.decode("EAC_R", 4, 4, SAMPLES["eacr_4x4"][3])
    assert px(img, 4, 1, 2) == ((100 * 8 + 4 + 2 * 2 * 8) >> 3,) * 3 + (255,)


def test_short_data_and_unknown_format():
    assert X.decode("PVRTC_RGB4", 4, 4, b"\0" * 8) is None
    with pytest.raises(ValueError):
        X.decode("DXT5", 8, 8, b"\0" * 63)
    assert X.data_size("DXT1", 5, 5) == 32 and X.data_size("ETC2_RGBA8", 4, 4) == 16


def test_unity_compressed_textures_become_png_children():
    r = convert_file(os.path.join(S, "tt_compressed_tex.assets"))
    assert r.format_id == "unity_serialized" and not r.errors
    ex = [o["extracted"] for o in r.data["objects"]]
    assert len(ex) == len(SAMPLES) and all(e.get("detected") == "png" for e in ex)
    assert ex[1]["format"] == "DXT5" and ex[1]["width"] == 6 and "DXT5" in ex[1]["png"]
    ch = r.children[ex[0]["child"]]
    assert ch.summary["size"] == "8×8" and ch.summary["color"] == "RGBA"


def test_crosscheck_with_texture2ddecoder():
    if not os.path.exists(DEVPY) or subprocess.run([DEVPY, "-c", "import texture2ddecoder"], capture_output=True).returncode:
        pytest.skip("dev venv with texture2ddecoder not available")
    code = r"""
import sys, random
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
import texture2ddecoder as T
from a2t import texdecode as X
import gen_unity_samples as G
M = {"DXT1": T.decode_bc1, "DXT5": T.decode_bc3, "BC4": T.decode_bc4, "BC5": T.decode_bc5, "ETC_RGB4": T.decode_etc1,
     "ETC2_RGB": T.decode_etc2, "ETC2_RGBA1": T.decode_etc2a1, "ETC2_RGBA8": T.decode_etc2a8, "EAC_R": T.decode_eacr,
     "EAC_RG": T.decode_eacrg, "BC7": T.decode_bc7}
def norm(fmt, ref):
    r = bytearray(len(ref)); r[0::4], r[1::4], r[2::4], r[3::4] = ref[2::4], ref[1::4], ref[0::4], ref[3::4]
    if fmt in ("BC4", "EAC_R"):
        r[1::4] = r[0::4]; r[2::4] = r[0::4]
    if fmt == "ETC2_RGBA1":
        for k in range(len(r) // 4):
            if r[4 * k + 3] == 0: r[4 * k:4 * k + 4] = b"\0\0\0\0"
    return bytes(r)
rnd = random.Random(5)
n = 0
for fmt, f in M.items():
    bs = X.block_bytes(fmt)
    for w, h in ((4, 4), (8, 8), (10, 6), (13, 3)):
        for _ in range(60):
            d = bytearray(rnd.getrandbits(8) for _ in range(X.data_size(fmt, w, h)))
            if fmt == "DXT5":   # spec: always 4-colour; compare where Texture2DDecoder agrees (c0 > c1)
                for o in range(8, len(d), 16):
                    if d[o] | d[o + 1] << 8 == d[o + 2] | d[o + 3] << 8:
                        d[o] ^= 1
                    if d[o] | d[o + 1] << 8 < d[o + 2] | d[o + 3] << 8:
                        d[o:o + 2], d[o + 2:o + 4] = d[o + 2:o + 4], d[o:o + 2]
            d = bytes(d)
            assert norm(fmt, f(d, w, h)) == X.decode(fmt, w, h, d), (fmt, w, h, d.hex())
            n += 1
for name, (w, h, fid, d) in {n: (w, h, f, d) for n, w, h, f, d in G.compressed_tex_blocks()}.items():
    if name.startswith("random_") and name[7:] in M:
        fmt = name[7:]
        if fmt != "DXT5":
            assert norm(fmt, M[fmt](d, w, h)) == X.decode(fmt, w, h, d), name
print(n)
"""
    p = subprocess.run([DEVPY, "-c", code, os.path.join(ROOT, "src"), os.path.join(ROOT, "tools")], capture_output=True, text=True, timeout=600)
    assert p.returncode == 0, p.stderr[-3000:]
    assert int(p.stdout.strip()) == 11 * 4 * 60


REAL = "/workspace/a2t-realcorpus/unity/xinzexi_2_n_tex"


def test_real_etc2_texture_matches_unitypy():
    if not os.path.exists(REAL) or not os.path.exists(DEVPY) or \
            subprocess.run([DEVPY, "-c", "import UnityPy"], capture_output=True).returncode:
        pytest.skip("real Unity corpus / UnityPy not available")
    code = r"""
import sys
sys.path.insert(0, sys.argv[1])
import UnityPy
from a2t import texdecode as X
from a2t.formats import unity as U
tex = [o.read() for o in UnityPy.load(sys.argv[2]).objects if o.type.name == "Texture2D"][0]
w, h = tex.m_Width, tex.m_Height
mine = U._flip(X.decode(U.TEXTURE_FORMATS[int(tex.m_TextureFormat)], w, h, tex.get_image_data()), w, h)
ref = tex.image.convert("RGBA").tobytes()
print(w, h, U.TEXTURE_FORMATS[int(tex.m_TextureFormat)], sum(a != b for a, b in zip(mine, ref)))
"""
    p = subprocess.run([DEVPY, "-c", code, os.path.join(ROOT, "src"), REAL], capture_output=True, text=True, timeout=600)
    assert p.returncode == 0, p.stderr[-3000:]
    assert p.stdout.split() == ["2048", "976", "ETC2_RGBA8", "0"]
