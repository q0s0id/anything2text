"""Cross-check a2t.texdecode BC6H / ATC / PVRTC against reference decoders - run with the dev venv python:

    /workspace/a2t-devvenv/bin/python tools/crosscheck_bc6h_atc_pvrtc.py [n_random] [--fetch]

* BC6H (unsigned + signed): half-float bits of every texel vs bcdec (``imagecodecs.bcn_decode``, format +-6) on random
  blocks + the tt_mobile_tex.assets samples -> must be identical; 8-bit output vs texture2ddecoder.decode_bc6 is
  reported only: it wraps bimg's BC6H decoder, which disagrees with bcdec (and the D3D11 spec) mostly in modes 1 and
  6-9 (bit layouts / delta handling), by 1 on some saturated endpoints (it saturates 1 << (bits-1) instead of
  (1 << bits) - 1) and makes reserved-mode blocks transparent instead of opaque black.
* ATC RGB4 / RGBA8 (interpolated alpha): RGBA vs texture2ddecoder -> identical.
* PVRTC 2bpp / 4bpp: RGBA vs texture2ddecoder.decode_pvrtc -> identical, and vs PowerVR's own PVRTDecompress.cpp when
  its source is available (A2T_PVRTDECOMPRESS_DIR or /tmp/a2t-pvrtdec, holding PVRTDecompress.cpp + .h from
  powervr-graphics/Native_SDK framework/PVRCore/texture; ``--fetch`` downloads them there), compiled with
  ``python -m ziglang c++`` into a shared library loaded via ctypes (reference only for sizes >= 8x8 / 16x8, below that
  PVRTDecompress pads the image and reads past the data).
Prints counts; exits 1 on any mismatch against the identical-by-design references.
"""
import ctypes
import os
import random
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import texture2ddecoder as T  # noqa: E402
from a2t import texdecode as X  # noqa: E402
import gen_unity_samples as G  # noqa: E402

try:
    import imagecodecs
    import numpy as np
except ImportError:  # pragma: no cover
    imagecodecs = None

PVR_DIR = os.environ.get("A2T_PVRTDECOMPRESS_DIR", "/tmp/a2t-pvrtdec")
PVR_URL = "https://raw.githubusercontent.com/powervr-graphics/Native_SDK/master/framework/PVRCore/texture/"


def bgra(r):
    b = bytearray(r)
    b[0::4], b[2::4] = r[2::4], r[0::4]
    return bytes(b)


def pvr_lib(fetch):
    src = os.path.join(PVR_DIR, "PVRTDecompress.cpp")
    if fetch and not os.path.exists(src):
        os.makedirs(PVR_DIR, exist_ok=True)
        for f in ("PVRTDecompress.cpp", "PVRTDecompress.h"):
            urllib.request.urlretrieve(PVR_URL + f, os.path.join(PVR_DIR, f))
    if not os.path.exists(src):
        return None
    so = os.path.join(PVR_DIR, "libpvrtdec.so")
    if not os.path.exists(so):
        shim = os.path.join(PVR_DIR, "shim.cpp")
        with open(shim, "w") as fh:
            fh.write('#include "PVRTDecompress.h"\nextern "C" unsigned pvr_decode(const void* d, unsigned is2, unsigned w, '
                     'unsigned h, unsigned char* out) { return pvr::PVRTDecompressPVRTC(d, is2, w, h, out); }\n')
        r = subprocess.run([sys.executable, "-m", "ziglang", "c++", "-O2", "-shared", "-fPIC", "-w", src, shim, "-o", so],
                           capture_output=True, text=True)
        if r.returncode:
            print("PVRTDecompress build failed:", r.stderr[-500:])
            return None
    lib = ctypes.CDLL(so)

    def dec(d, w, h, two):
        out = ctypes.create_string_buffer(w * h * 4)
        lib.pvr_decode(d, 1 if two else 0, w, h, out)
        return out.raw
    return dec


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    n = int(args[0]) if args else 3000
    rnd = random.Random(7)
    bad = 0
    samples = {name: (w, h, fid, d) for name, w, h, fid, d in G.mobile_tex_blocks()}
    # ---- BC6H
    if imagecodecs is None:
        print("BC6H: imagecodecs not installed - skipped")
    else:
        mism = t2d_diff = 0
        blocks = [bytes(rnd.getrandbits(8) for _ in range(16)) for _ in range(n)]
        for name, (w, h, fid, d) in samples.items():
            if name.startswith(("bc6h", "random_BC6H")):
                blocks += [d[i:i + 16] for i in range(0, len(d), 16)]
        for signed in (False, True):
            for blk in blocks:
                ref = imagecodecs.bcn_decode(blk, -6 if signed else 6, shape=(4, 4, 3)).view(np.uint16).reshape(-1).tolist()
                if [c for p in X._bc6h_half(blk, signed) for c in p] != ref:
                    mism += 1
                if not signed and bgra(T.decode_bc6(blk, 4, 4)) != X.decode("BC6H", 4, 4, blk):
                    t2d_diff += 1
        print(f"BC6H: {2 * len(blocks)} blocks (unsigned + signed), {mism} half-float mismatches vs bcdec; "
              f"8-bit output differs from texture2ddecoder on {t2d_diff}/{len(blocks)} unsigned blocks (bimg bugs, info)")
        bad += mism
    # ---- ATC
    for fmt, f in (("ATC_RGB4", T.decode_atc_rgb4), ("ATC_RGBA8", T.decode_atc_rgba8)):
        cnt = mism = 0
        for w, h in ((4, 4), (8, 8), (12, 8), (13, 5)):
            for _ in range(max(1, n // 40)):
                d = bytes(rnd.getrandbits(8) for _ in range(X.data_size(fmt, w, h)))
                cnt += 1
                mism += bgra(f(d, w, h)) != X.decode(fmt, w, h, d)
        for name, (w, h, fid, d) in samples.items():
            if name.lower().startswith(("atc", "random_atc")) and X.FORMATS.get(fmt) and \
                    {35: "ATC_RGB4", 36: "ATC_RGBA8"}[fid] == fmt:
                cnt += 1
                mism += bgra(f(d, w, h)) != X.decode(fmt, w, h, d)
        print(f"{fmt}: {cnt} images, {mism} mismatches vs texture2ddecoder")
        bad += mism
    # ---- PVRTC
    ref = pvr_lib("--fetch" in sys.argv)
    if ref is None:
        print("PVRTC: PVRTDecompress source not found - comparing with texture2ddecoder only")
    for two in (False, True):
        cnt = m_t = m_p = n_p = 0
        sizes = ((8, 8), (16, 16), (32, 16), (16, 64), (64, 64), (128, 32)) if not two else \
            ((16, 8), (16, 16), (32, 16), (16, 64), (64, 64), (256, 32))
        for w, h in sizes:
            for _ in range(max(1, n // 300)):
                d = bytes(rnd.getrandbits(8) for _ in range(w * h * (2 if two else 4) // 8))
                fmt = "PVRTC_RGBA2" if two else "PVRTC_RGBA4"
                mine = X.decode(fmt, w, h, d)
                cnt += 1
                m_t += bgra(T.decode_pvrtc(d, w, h, two)) != mine
                if ref:
                    n_p += 1
                    m_p += ref(d, w, h, two) != mine
        for name, (w, h, fid, d) in samples.items():
            if "PVRTC" in name.upper() and (fid in (30, 31)) == two:
                cnt += 1
                m_t += bgra(T.decode_pvrtc(d, w, h, two)) != X.decode("PVRTC_RGBA2" if two else "PVRTC_RGBA4", w, h, d)
        print(f"PVRTC {'2' if two else '4'}bpp: {cnt} images, {m_t} mismatches vs texture2ddecoder"
              + (f", {m_p}/{n_p} vs PVRTDecompress" if ref else ""))
        bad += m_t + m_p
    print("OK" if not bad else "MISMATCH", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
