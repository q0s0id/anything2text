"""Cross-check a2t.crunch against texture2ddecoder (unpack_unity_crunch / unpack_crunch: the crunch transcoders
UnityPy uses) and UnityPy's Texture2D.image - run with the dev venv python:

    /workspace/a2t-devvenv/bin/python tools/crosscheck_crunch.py [dir-with-.crn-files ...]

Checks: (1) the CRUNCH_ENCODED samples of tools/gen_unity_samples.py plus every .crn under the given directories
(e.g. outputs of the Unity/Daemon and Binomial crunch encoders over test images and formats): layout detection
(a2t.crunch.variant), then the transcoded first-mip block bytes must equal texture2ddecoder's byte for byte;
(2) the crunched Texture2D objects of tests/samples/unity/tt_compressed_tex.assets / tt_crunch_legacy.assets: the
RGBA of a2t's PNG child must equal UnityPy's decoded image. Prints mismatches and "OK <n compared>"; exits 1 on any.
"""
import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import texture2ddecoder as T  # noqa: E402
from a2t import crunch as C, texdecode as X  # noqa: E402
import gen_unity_samples as G  # noqa: E402


def check_crn(name, data, expect=None):
    var = C.variant(data)
    if expect and var != expect:
        return f"{name}: variant {var}, expected {expect}"
    ref = (T.unpack_crunch if var == "legacy" else T.unpack_unity_crunch)(data)
    fmt, w, h, blocks = C.unpack_level(data, legacy=var == "legacy")
    if blocks != ref:
        return f"{name}: {fmt} {w}x{h} blocks differ from texture2ddecoder ({len(blocks)} vs {len(ref)} bytes)"
    return None


def check_unitypy():
    try:
        import UnityPy
    except ImportError:
        print("UnityPy not installed - Texture2D image check skipped")
        return 0, []
    from a2t.formats import unity as U
    n, bad = 0, []
    for f in ("tt_compressed_tex.assets", "tt_crunch_legacy.assets"):
        p = os.path.join(ROOT, "tests", "samples", "unity", f)
        env = UnityPy.load(p)
        uver = next(iter(env.files.values())).unity_version
        for o in env.objects:
            if o.type.name != "Texture2D":
                continue
            t = o.read()
            fid = int(t.m_TextureFormat)
            if fid not in U._CRUNCHED:
                continue
            want = "unity" if fid in (64, 65) or U._uver_tuple(uver) >= (2017, 3) else "legacy"
            fmt, w, h, blocks = C.unpack_level(bytes(t.image_data), legacy=want == "legacy")
            mine = U._flip(X.decode(fmt, w, h, blocks), w, h)
            ref = t.image.convert("RGBA").tobytes()
            n += 1
            if mine != ref:
                bad.append(f"{f} {t.m_Name}: RGBA differs from UnityPy ({sum(a != b for a, b in zip(mine, ref))} bytes)")
    return n, bad


def main():
    bad, n = [], 0
    for k in G.CRUNCH_ENCODED:
        r = check_crn(k, G.crn(k), "legacy" if k.startswith("l_") else "unity")
        n += 1
        if r:
            bad.append(r)
    for d in sys.argv[1:]:
        for p in sorted(glob.glob(os.path.join(d, "**", "*.crn"), recursive=True)):
            r = check_crn(os.path.relpath(p, d), open(p, "rb").read())
            n += 1
            if r:
                bad.append(r)
    m, b2 = check_unitypy()
    n += m
    bad += b2
    for b in bad:
        print(b)
    print("FAIL" if bad else "OK", n)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
