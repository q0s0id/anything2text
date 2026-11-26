"""Cross-check a2t.texdecode ASTC against texture2ddecoder (what UnityPy/AssetStudio use) and ARM astcenc
(astc_encoder package, reference decoder) - run with the dev venv python:

    /workspace/a2t-devvenv/bin/python tools/crosscheck_astc.py [n_images_per_size]

Data: random images (noise, gradients, flat, alpha) encoded by astcenc at several qualities for every square block size
Unity uses (realistic blocks: all partition counts, dual plane, trits/quints) + random 16-byte blocks (mostly error /
void-extent) + hand-made void-extent blocks. Prints per-size block counts and mismatches; exits 1 on any mismatch
against astcenc (texture2ddecoder differs by +-1 rounding: it interpolates 8-bit endpoints instead of the spec's
UNORM16-expanded ones, and decodes error blocks differently).
"""
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import texture2ddecoder as T  # noqa: E402
from a2t import texdecode as X  # noqa: E402

try:
    import astc_encoder as A
except ImportError:  # pragma: no cover
    A = None


def t2d(data, w, h, n):
    ref = T.decode_astc(data, w, h, n, n)
    r = bytearray(len(ref))
    r[0::4], r[1::4], r[2::4], r[3::4] = ref[2::4], ref[1::4], ref[0::4], ref[3::4]
    return bytes(r)


def image(rnd, w, h, kind):
    px = bytearray()
    for y in range(h):
        for x in range(w):
            if kind == 0:
                px += bytes(rnd.getrandbits(8) for _ in range(4))
            elif kind == 1:
                px += bytes((x * 255 // max(w - 1, 1), y * 255 // max(h - 1, 1), (x * y) & 255, 255))
            elif kind == 2:
                px += bytes(((x // 3) * 40 & 255, 200, (y // 5) * 60 & 255, (x + y) * 9 & 255))
            else:
                g = rnd.randrange(256)
                px += bytes((g, g, g, rnd.choice((0, 128, 255))))
    return bytes(px)


def encode(n, w, h, px, quality, alpha):
    cfg = A.ASTCConfig(A.ASTCProfile.LDR, n, n, 1, quality, A.ASTCConfigFlags.USE_DECODE_UNORM8 if alpha else 0)
    ctx = A.ASTCContext(cfg)
    img = A.ASTCImage(A.ASTCType.U8, w, h, 1, px)
    return ctx, ctx.compress(img, A.ASTCSwizzle.from_str("RGBA"))


def arm_ctx(n):
    return A.ASTCContext(A.ASTCConfig(A.ASTCProfile.LDR, n, n, 1, 100, A.ASTCConfigFlags.DECOMPRESS_ONLY))


def arm(ctx, data, w, h):
    return ctx.decompress(data, A.ASTCImage(A.ASTCType.U8, w, h, 1), A.ASTCSwizzle.from_str("RGBA")).data


def same_as_arm(mine, ref, n):
    """astcenc 4+ emits NaN (-> 255,255,255,255 in U8) for error blocks where the spec / we use opaque magenta."""
    if mine == ref:
        return True
    err, white = bytes(X._ASTC_ERR) * n, b"\xff" * 4 * n
    return mine == err and ref == white


def main():
    per = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    nrand = int(sys.argv[2]) if len(sys.argv) > 2 else 2000
    rnd = random.Random(7)
    bad = 0
    for n in (4, 5, 6, 8, 10, 12):
        fmt = f"ASTC_RGBA_{n}x{n}"
        actx = arm_ctx(n)
        blocks = t_diff = t_big = 0
        for i in range(per):
            w, h = n * rnd.randint(2, 5) - rnd.randint(0, n - 1), n * rnd.randint(2, 5) - rnd.randint(0, n - 1)
            px = image(rnd, w, h, i % 4)
            _, data = encode(n, w, h, px, rnd.choice((0, 10, 60, 98)), i % 2)
            mine = X.decode(fmt, w, h, data)
            if mine != arm(actx, data, w, h):
                bad += 1
                print("MISMATCH vs astcenc", fmt, w, h)
            ref = t2d(data, w, h, n)
            d = [abs(a - b) for a, b in zip(mine, ref) if a != b]
            t_diff += len(d)
            t_big += sum(1 for x in d if x > 1)
            blocks += len(data) // 16
        # random raw blocks (mostly error blocks) + void extents (valid / reserved bits / HDR / bad coordinates)
        er = 0
        for _ in range(nrand):
            blk = bytearray(rnd.getrandbits(8) for _ in range(16))
            if rnd.random() < 0.15:
                blk[0], blk[1] = 0xFC, (blk[1] & 0xF0) | 0x0D | (rnd.random() < 0.1) * 2
                if rnd.random() < 0.2:
                    blk[1] &= 0xF3
                if rnd.random() < 0.5:
                    blk[2:8] = b"\xff" * 6
                    blk[1] |= 0xF0
            blk = bytes(blk)
            mine = X.decode(fmt, n, n, blk)
            er += mine == bytes(X._ASTC_ERR) * n * n
            if not same_as_arm(mine, arm(actx, blk, n, n), n * n):
                bad += 1
                print("MISMATCH random vs astcenc", fmt, blk.hex())
        print(f"{fmt}: {blocks} encoded blocks identical to astcenc; vs texture2ddecoder {t_diff} channel values differ "
              f"({t_big} by more than 1); {nrand} random blocks identical to astcenc ({er} error blocks)")
    print("FAIL" if bad else "OK", bad)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
