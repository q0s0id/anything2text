"""Crunch (.crn) transcoder: Unity/Daemon + legacy Binomial layouts, Unity crunched Texture2D, standalone .crn."""
import hashlib
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from a2t import crunch as C, texdecode as X  # noqa: E402
from a2t.registry import convert_bytes, convert_file  # noqa: E402
import gen_unity_samples as G  # noqa: E402

DEVPY = "/workspace/a2t-devvenv/bin/python"
U = os.path.join(ROOT, "tests", "samples", "unity")
S = os.path.join(ROOT, "tests", "samples", "crn")


def test_header_and_variants():
    for k in G.CRUNCH_ENCODED:
        d = G.crn(k)
        h = C.header(d)
        assert h["width"] == 12 and h["height"] == 8 and h["levels"] == 4 and h["faces"] == 1 and h["header_crc_ok"]
        assert h["format"] == k[2:] and C._crc16(d[h["header_size"]:h["data_size"]]) == h["data_crc16"]
        assert C.variant(d) == ("legacy" if k.startswith("l_") else "unity")
    assert C.header(b"Hx" + b"\0" * 10) is None and C.header(b"\0" * 100) is None


def test_unpack_all_levels_and_formats():
    exp = {"u_DXT1": ("DXT1", 8), "u_DXT5": ("DXT5", 16), "u_ETC1": ("ETC_RGB4", 8), "u_ETC2A": ("ETC2_RGBA8", 16),
           "l_DXT1": ("DXT1", 8), "l_DXT5": ("DXT5", 16)}
    for k, (fmt, bs) in exp.items():
        d = G.crn(k)
        for li, (w, h) in enumerate(((12, 8), (6, 4), (3, 2), (1, 1))):
            f, cw, ch, blocks = C.unpack_level(d, li, legacy=k.startswith("l_"))
            assert (f, cw, ch) == (fmt, w, h) and len(blocks) == ((w + 3) // 4) * ((h + 3) // 4) * bs
        rgba = X.decode(*C.unpack_level(d, legacy=k.startswith("l_")))
        # the test pattern: R ramps left->right, G top->bottom (crunch is lossy; loose check)
        assert rgba[0] < 100 and rgba[11 * 4] > 190 and rgba[1] < 30 and rgba[7 * 12 * 4 + 1] > 190, k


def test_hostile_crunch_data():
    d = bytearray(G.crn("u_DXT5"))
    for cut in (62, 80, 120, len(d) - 30):
        with pytest.raises(C.CrunchError):
            C.unpack_level(bytes(d[:cut]))
    for i in range(70, len(d), 7):
        m = bytearray(d)
        m[i] ^= 0x5A
        try:
            C.unpack_level(bytes(m))
            C.unpack_level(bytes(m), legacy=True)
        except C.CrunchError:
            pass
    big = bytearray(d)
    big[12:16] = (8192).to_bytes(2, "big") * 2
    with pytest.raises(C.CrunchError):
        C.unpack_level(bytes(big))


def test_unity_crunched_textures_become_png():
    r = convert_file(os.path.join(U, "tt_compressed_tex.assets"))
    cr = [o["extracted"] for o in r.data["objects"] if "crunch" in o["extracted"]]
    assert [e["format"] for e in cr] == ["DXT1Crunched", "DXT5Crunched", "ETC_RGB4Crunched", "ETC2_RGBA8Crunched"]
    assert all(e["detected"] == "png" and e["crunch"]["variant"] == "unity" and e["crunch"]["levels"] == 4 for e in cr)
    r = convert_file(os.path.join(U, "tt_crunch_legacy.assets"))
    assert not r.errors
    cr = [o["extracted"] for o in r.data["objects"]]
    assert [e["crunch"]["variant"] for e in cr] == ["legacy", "legacy"] and all(e["detected"] == "png" for e in cr)
    assert r.children[cr[1]["child"]].summary["size"] == "12×8"


def test_standalone_crn_files():
    for n, var, fmt in (("unity_etc2a.crn", "unity", "ETC2A"), ("unity_dxt1.crn", "unity", "DXT1"), ("legacy_dxt5.crn", "legacy", "DXT5")):
        r = convert_file(os.path.join(S, n))
        assert r.format_id == "crn" and not r.errors and not r.warnings, n
        assert r.summary["variant"] == var and r.summary["format"] == fmt and r.summary["decoded_levels"] == 4
        assert [c.summary["size"] for c in r.children] == ["12×8", "6×4", "3×2", "1×1"]
        assert r.data["header"]["data_crc_ok"]
    d = open(os.path.join(S, "unity_dxt1.crn"), "rb").read()
    r = convert_bytes(d[:-20], "x.crn")
    assert r.format_id == "crn" and r.warnings      # data CRC mismatch, levels kept / reported
    assert all("child" in fc or "error" in fc or "data" in lv for lv in r.data["levels"] for fc in lv["faces"])


def test_crosscheck_with_texture2ddecoder_and_unitypy():
    if not os.path.exists(DEVPY) or subprocess.run([DEVPY, "-c", "import texture2ddecoder"], capture_output=True).returncode:
        pytest.skip("dev venv with texture2ddecoder not available")
    p = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_crunch.py")], capture_output=True, text=True, timeout=600)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    assert p.stdout.split()[-2] == "OK" and int(p.stdout.split()[-1]) >= 6
