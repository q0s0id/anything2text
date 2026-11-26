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
    assert X.decode("ASTC_HDR_4x4", 4, 4, b"\0" * 16) is None and X.decode("NOPE", 4, 4, b"") is None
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


# ---------------------------------------------------------------- ASTC
ASTC_SHA = {   # sha256 prefixes of the RGBA decode; equal to ARM astcenc's decoder output (tools/crosscheck_astc.py)
    "astc_4x4": "93ad7b124a09a9f98753d280", "astc_5x5": "ac2d7f344c27238134ec32c4", "astc_6x6": "41eb9730aaca39321d11b035",
    "astc_8x8": "4bfacde5c20108fcef57db38", "astc_10x10": "231f71470cf7580e63c10cbd", "astc_12x12": "c94bde2b2488e5fa9f3efc8e",
    "astc_features_6x6": "7cfef19406969fb56ab02eff",
}


def test_astc_all_block_sizes_match_reference_hashes():
    import hashlib
    from a2t.formats.unity import TEXTURE_FORMATS
    for name, sha in ASTC_SHA.items():
        w, h, fid, d = SAMPLES[name]
        fmt = TEXTURE_FORMATS[fid]
        n = X.block_dims(fmt)[0]
        assert fmt == f"ASTC_RGBA_{n}x{n}" and X.data_size(fmt, w, h) == len(d)
        img = X.decode(fmt, w, h, d)
        assert len(img) == w * h * 4 and hashlib.sha256(img).hexdigest()[:24] == sha, name


def test_astc_void_extent_error_and_block_modes():
    w, h, fid, d = SAMPLES["astc_void_4x4"]
    img = X.decode("ASTC_RGB_4x4", w, h, d)
    assert px(img, 8, 0, 0) == (255, 0, 128, 128) and px(img, 8, 3, 3) == (255, 0, 128, 128)   # UNORM16 >> 8
    assert px(img, 8, 4, 0) == (255, 0, 255, 255)                                             # reserved mode: magenta
    hdr = bytearray(d[:16])
    hdr[1] |= 2                                                                                # HDR void extent
    assert X.decode("ASTC_RGBA_4x4", 4, 4, bytes(hdr))[:4] == bytes((255, 0, 255, 255))
    assert X._astc_mode(0b00000000000) is None                                                 # reserved
    assert X._astc_mode(0b00001000010) == (4, 4, 0, 2)                                         # 4x4 grid, 4 levels
    assert X._astc_mode(0b10000010001) == (4, 2, 1, 1)                                         # dual plane 4x2, 3 lv
    assert X.data_size("ASTC_RGBA_12x12", 13, 25) == 2 * 3 * 16 and X.block_dims("DXT1") == (4, 4)
    assert "ASTC_HDR_4x4" not in X.FORMATS        # HDR textures stay raw (float output not supported)


def test_astc_ise_tables():
    # trit/quint packing round trip via spec examples: all-zero block and the 'all twos' pattern
    assert X._TRITS[0] == (0, 0, 0, 0, 0) and X._QUINTS[0] == (0, 0, 0)
    assert sorted(set(X._TRITS)) == sorted({(a, b, c, d, e) for a in range(3) for b in range(3) for c in range(3)
                                            for d in range(3) for e in range(3)})
    assert len(set(X._QUINTS)) == 125
    assert X._UNQ_W[1] == [0, 32, 64] and X._UNQ_W[3] == [0, 16, 32, 48, 64] and X._UNQ_W[11][-1] == 64
    assert X._UNQ_C[20] == list(range(256)) and X._UNQ_C[4][0] == 0 and max(X._UNQ_C[4]) == 255


def test_astc_crosscheck_astcenc_and_texture2ddecoder():
    if not os.path.exists(DEVPY) or subprocess.run([DEVPY, "-c", "import texture2ddecoder, astc_encoder"], capture_output=True).returncode:
        pytest.skip("dev venv with texture2ddecoder + astc_encoder not available")
    p = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_astc.py"), "4", "600"], capture_output=True, text=True, timeout=600)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    assert p.stdout.strip().endswith("OK 0") and p.stdout.count("identical to astcenc;") == 6
    assert "by more than 1" in p.stdout and all("(0 by more than 1)" in ln for ln in p.stdout.splitlines() if "ASTC_" in ln)


# ---------------------------------------------------------------- BC6H / ATC / PVRTC (tt_mobile_tex.assets)
MOBILE = {n: (w, h, f, d) for n, w, h, f, d in G.mobile_tex_blocks()}


def test_bc6h_ramp_hdr_and_reserved_modes():
    import struct as st
    w, h, fid, d = MOBILE["bc6h_ramp_8x4"]
    img = X.decode("BC6H", w, h, d)
    assert px(img, 8, 0, 0) == (0, 0, 0, 255) and px(img, 8, 3, 3) == (255, 255, 255, 255)
    halves = X._bc6h_half(d[:16])
    assert halves[15] == (0x7BFF,) * 3                                   # endpoint 1023 -> max finite half (65504)
    vals = [st.unpack("<e", hv[0].to_bytes(2, "little"))[0] for hv in halves]
    assert vals == sorted(vals) and 0 < vals[5] < 1 < vals[10]           # ramp crosses into the HDR range
    assert X._bc6h_half(d[16:]) == [(6215, 3115, 1565)] * 16             # 10-bit endpoints 200/100/50 -> halves
    assert px(img, 8, 4, 0) == (1, 0, 0, 255)
    lo, hi, clipped = X.bc6h_range(w, h, d)
    assert lo == 0.0 and hi == 65504.0 and clipped == sum(v > 1 for v in vals)
    # reserved 5-bit mode codes -> opaque black; signed decode of the same block keeps sign-magnitude halves
    for code in (0b10011, 0b10111, 0b11011, 0b11111):
        assert X.decode("BC6H", 4, 4, bytes([code]) + bytes(15)) == bytes((0, 0, 0, 255)) * 16
    neg = X._bc6h_half(bytes.fromhex("03") + (0x3FF << 3).to_bytes(15, "little"), True)   # r0 = -1 (10-bit)
    assert neg[0][0] & 0x8000 and X._bc6h(bytes.fromhex("03") + (0x3FF << 3).to_bytes(15, "little"), True)[0][0] == 0


def test_atc_colour_methods_and_alpha():
    w, h, fid, d = MOBILE["atc_rgb4_8x4"]
    img = X.decode("ATC_RGB4", w, h, d)
    assert [px(img, 8, x, 0) for x in range(4)] == [(255, 0, 0, 255), (159, 95, 0, 255), (95, 159, 0, 255), (0, 255, 0, 255)]
    assert [px(img, 8, 4 + x, 1) for x in range(4)] == [(0, 0, 0, 255), (0, 0, 255, 255), (0, 0, 255, 255), (255, 0, 0, 255)]
    w, h, fid, d = MOBILE["atc_rgba8_4x4"]
    img = X.decode("ATC_RGBA8", w, h, d)
    assert px(img, 4, 0, 0) == (255, 0, 0, 255) and px(img, 4, 1, 0)[3] == 0 and px(img, 4, 2, 0)[3] == 255 * 6 // 7
    expl = bytes.fromhex("f0" * 8) + d[8:]                                 # explicit alpha: nibbles 0 / 15
    img = X.decode("ATC_RGBA_EXPLICIT", 4, 4, expl)
    assert px(img, 4, 0, 0) == (255, 0, 0, 0) and px(img, 4, 1, 0)[3] == 255


def test_pvrtc_solid_punch_through_and_layout():
    w, h, fid, d = MOBILE["pvrtc4_solid_8x8"]
    img = X.decode("PVRTC_RGBA4", w, h, d)
    assert px(img, 8, 0, 0) == (255, 0, 0, 255) and px(img, 8, 3, 3) == (255, 0, 0, 255)
    assert px(img, 8, 4, 0) == (0, 0, 255, 255) and px(img, 8, 7, 7) == (0, 0, 255, 255)
    img = X.decode("PVRTC_RGBA4", 8, 8, MOBILE["pvrtc4_punch_8x8"][3])
    assert px(img, 8, 2, 5) == (127, 0, 127, 0)                           # weight 4/8, punch-through alpha 0
    assert X._morton(1, 0, 2) == 2 and X._morton(0, 1, 2) == 1 and X._morton(3, 0, 1) == 3   # Z order, non-square
    assert X.data_size("PVRTC_RGB2", 32, 16) == 4 * 4 * 8 and X.block_dims("PVRTC_RGBA2") == (8, 4)
    with pytest.raises(ValueError):
        X.decode("PVRTC_RGBA4", 12, 8, bytes(48))                          # 3x2 block grid: not a power of two
    for name in ("random_PVRTC_RGBA2", "random_PVRTC_RGB2", "random_PVRTC_RGB4"):
        w, h, fid, d = MOBILE[name]
        assert len(X.decode({30: "PVRTC_RGB2", 31: "PVRTC_RGBA2", 32: "PVRTC_RGB4"}[fid], w, h, d)) == w * h * 4


def test_unity_mobile_textures_become_png_children():
    r = convert_file(os.path.join(S, "tt_mobile_tex.assets"))
    assert r.format_id == "unity_serialized" and not r.errors
    ex = {o["extracted"]["name"] if "name" in o["extracted"] else o["name"]: o["extracted"] for o in r.data["objects"]}
    assert len(ex) == len(MOBILE) and all(e.get("detected") == "png" for e in ex.values())
    assert ex["bc6h_ramp_8x4"]["format"] == "BC6H" and ex["bc6h_ramp_8x4"]["hdr"]["max"] == 65504.0
    assert {e["format"] for e in ex.values()} == {"BC6H", "ATC_RGB4", "ATC_RGBA8", "PVRTC_RGBA4", "PVRTC_RGB4",
                                                   "PVRTC_RGBA2", "PVRTC_RGB2"}
    assert r.children[ex["pvrtc4_solid_8x8"]["child"]].summary["size"] == "8×8"


def test_bc6h_atc_pvrtc_crosscheck():
    if not os.path.exists(DEVPY) or subprocess.run([DEVPY, "-c", "import texture2ddecoder"], capture_output=True).returncode:
        pytest.skip("dev venv with texture2ddecoder not available")
    p = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_bc6h_atc_pvrtc.py"), "1500"], capture_output=True,
                       text=True, timeout=600)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    assert p.stdout.strip().endswith("OK 0") and "0 mismatches vs texture2ddecoder" in p.stdout
