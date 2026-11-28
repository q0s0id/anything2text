"""Cross-check a2t.jpegdec's 12-bit DCT JPEG decoding against libjpeg-turbo 3.x djpeg (SIMD off) at full precision.
Random synthetic 12-bit PPM / PGM images compressed with cjpeg -precision 12 (quality, -sample 1x1 / 2x1 / 1x2 /
2x2 / 4x1 / 3x1, -progressive, -arithmetic, -restart, -optimize); djpeg -pnm (16-bit PNM, maxval 4095) must equal
a2t's samples; with --dc the 1/8-scale DC preview is compared with djpeg -scale 1/8; with --cuts N every Nth cut
point inside the entropy data too.
--bits 8 runs the same matrix on 8-bit files (cut progressive files with subsampling found an AC-refinement
difference, fixed 2026-11-29).
Usage: python tools/crosscheck_jpeg12.py [seed] [cases] [--cuts N] [--dc] [--bits 8|12] [--bin DIR]"""
import os, random, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from a2t import jpegdec
args = sys.argv[1:]
cuts, dc = 0, "--dc" in args
args = [a for a in args if a != "--dc"]
BIN = "/workspace/a2t-scratch/ljt32/bin"
if "--cuts" in args:
    i = args.index("--cuts"); cuts = int(args[i + 1]); del args[i:i + 2]
BITS = 12
if "--bits" in args:
    i = args.index("--bits"); BITS = int(args[i + 1]); del args[i:i + 2]
MAXV = (1 << BITS) - 1
if "--bin" in args:
    i = args.index("--bin"); BIN = args[i + 1]; del args[i:i + 2]
rnd = random.Random(int(args[0]) if args else 1)
N = int(args[1]) if len(args) > 1 else 60
ENV = dict(os.environ, JSIMD_FORCENONE="1")


def pnm(w, h, nc):
    a, b, c = rnd.random() * 90, rnd.random() * 90, rnd.random() * 90
    noise = rnd.choice([0, 30, 600, 4095])
    vals = []
    for y in range(h):
        for x in range(w):
            v = (int(x * a + y * 3), int(y * b), int((x ^ y) * c) + rnd.randint(0, noise))
            vals.extend(t % (MAXV + 1) for t in v[:nc])
    head = f"P{5 if nc == 1 else 6}\n{w} {h}\n{MAXV}\n".encode()
    return head + (bytes(vals) if BITS == 8 else b"".join(v.to_bytes(2, "big") for v in vals))


def read_pnm(b):
    p = fields = 0
    while fields < 4:
        while b[p:p + 1].isspace():
            p += 1
        while not b[p:p + 1].isspace():
            p += 1
        fields += 1
    body = b[p + 1:]
    return list(body) if BITS == 8 else [int.from_bytes(body[i:i + 2], "big") for i in range(0, len(body), 2)]


def djpeg(data, *opts):
    r = subprocess.run([f"{BIN}/djpeg", *opts, "-pnm"], input=data, capture_output=True, env=ENV)
    if r.returncode not in (0, 2) or not r.stdout:
        return "djpeg: " + r.stderr.decode(errors="replace").strip()
    return read_pnm(r.stdout)


def ours(data, dc_only=False):
    try:
        d = jpegdec.Decoder(data, dc_only=dc_only)
        r = d.decode()
        return d.full[2] if d.full else list(r[3])
    except Exception as ex:
        return repr(ex)


fails = cut_n = cut_same = dcn = dcfail = 0; t0 = time.time()
for it in range(N):
    w, h = rnd.randint(1, 80), rnd.randint(1, 80)
    nc = rnd.choice([1, 3, 3])
    opts = ["-precision", str(BITS), "-quality", str(rnd.choice([5, 30, 75, 90, 100]))]
    if nc == 3:
        opts += ["-sample", rnd.choice(["1x1", "2x1", "1x2", "2x2", "2x2", "4x1", "3x1", "1x3"])]
    opts += rnd.choice([[], [], ["-progressive"], ["-arithmetic"], ["-arithmetic", "-progressive"], ["-optimize"]])
    if rnd.random() < .3:
        opts += ["-restart", f"{rnd.randint(1, 4)}B"]
    r = subprocess.run([f"{BIN}/cjpeg", *opts], input=pnm(w, h, nc), capture_output=True)
    if r.returncode or not r.stdout:
        print("cjpeg refused", opts, r.stderr.decode(errors="replace").strip()[:80])
        continue
    data = r.stdout
    ref = djpeg(data)
    got = ours(data)
    if got != ref:
        fails += 1
        print("FAIL", w, h, nc, opts, got[:100] if isinstance(got, str) else "differ", ref[:100] if isinstance(ref, str) else "")
        if fails > 8:
            break
    if dc and "2x2" not in opts:  # 2x2 chroma: libjpeg's 1/8 scaling uses a 2x2 IDCT there (a known gap, as for 8 bits)
        dcn += 1
        if ours(data, True) != djpeg(data, "-scale", "1/8"):
            dcfail += 1
            print("DC FAIL", w, h, nc, opts)
    if cuts:
        first = data.find(b"\xff\xda")
        first += 2 + int.from_bytes(data[first + 2:first + 4], "big")
        for cp in range(first, len(data) - 2, cuts):
            ref = djpeg(data[:cp])
            if isinstance(ref, str):
                continue
            cut_n += 1
            if ours(data[:cp]) == ref:
                cut_same += 1
            elif cut_n - cut_same < 400:
                print("CUT DIFF", w, h, nc, opts, "at", cp, "of", len(data))
print(N, "cases", fails, "fails;", dcn, "DC previews", dcfail, "differ;", cut_n, "cut points", cut_n - cut_same,
      "differ;", round(time.time() - t0, 1), "s")
