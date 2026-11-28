"""Cross-check a2t.jpegdec's arithmetic decoding (SOF9 / SOF10) against Pillow (libjpeg-turbo, SIMD off).
Random synthetic images encoded by tools/arithjpeg_enc.c (libjpeg-turbo: sequential / progressive, gray / RGB / CMYK,
sampling 1x1 – 2x2 (and 4x1 / 1x4 / 3x1 / ...), quality 5 – 100, restart intervals, DAC conditioning L / U / K) and by
jpegtran -arithmetic; then, with --cuts, every Nth cut point inside each file (truncated downloads).
Usage: python tools/crosscheck_jpeg_arith.py [seed] [cases] [--cuts N] [--enc PATH] [--djpeg PATH]"""
import io, os, random, subprocess, sys, time
os.environ["JSIMD_FORCENONE"] = "1"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from PIL import Image, ImageFile
from a2t import jpegdec
ImageFile.LOAD_TRUNCATED_IMAGES = True
args = [a for a in sys.argv[1:]]
cuts = 0
enc = "/workspace/a2t-scratch/bin/arithjpeg_enc"
djpeg = "/workspace/a2t-scratch/ljt32/bin/djpeg"  # libjpeg-turbo 3.2 built with -DWITH_SIMD=0 (2.1's smoothing differs)
if not os.path.exists(djpeg):
    djpeg = "djpeg"
if "--cuts" in args:
    i = args.index("--cuts"); cuts = int(args[i + 1]); del args[i:i + 2]
if "--djpeg" in args:
    i = args.index("--djpeg"); djpeg = args[i + 1]; del args[i:i + 2]
if "--enc" in args:
    i = args.index("--enc"); enc = args[i + 1]; del args[i:i + 2]
rnd = random.Random(int(args[0]) if args else 1)
N = int(args[1]) if len(args) > 1 else 60


def pixels(w, h, nc):
    a, b, c = rnd.random() * 9, rnd.random() * 9, rnd.random() * 9
    noise = rnd.choice([0, 10, 60, 255])
    out = bytearray()
    for y in range(h):
        for x in range(w):
            v = (int(x * a + y) & 255, int(y * b) & 255, int((x ^ y) * c + rnd.randint(0, noise)) & 255, (x * y) & 255)
            out += bytes(v[:nc]) if nc > 1 else bytes((v[0] ^ v[2],))
    return bytes(out)


def make():
    w, h = rnd.randint(1, 80), rnd.randint(1, 80)
    nc = rnd.choice([1, 3, 3, 4])
    if rnd.random() < .25:  # jpegtran -arithmetic of a Pillow JPEG
        im = Image.frombytes({1: "L", 3: "RGB", 4: "CMYK"}[nc], (w, h), pixels(w, h, nc))
        b = io.BytesIO(); im.save(b, "JPEG", quality=rnd.choice([10, 50, 90]), subsampling=rnd.choice([0, 1, 2]))
        cmd = ["jpegtran", "-arithmetic"] + (["-progressive"] if rnd.random() < .5 else []) + \
              (["-restart", str(rnd.randint(1, 4)) + "B"] if rnd.random() < .3 else [])
        return subprocess.run(cmd, input=b.getvalue(), capture_output=True, check=True).stdout, " ".join(cmd[1:])
    hv = rnd.choice([(1, 1), (2, 1), (1, 2), (2, 2), (2, 2), (4, 1), (1, 4), (3, 1), (3, 2), (4, 2)])
    dl = rnd.choice([0, 0, 1, 2, 3]); du = rnd.choice([1, 1, dl, dl + 1, dl + 3, 15]); ak = rnd.choice([5, 5, 1, 2, 30, 63])
    p = [w, h, nc, rnd.choice([5, 30, 75, 90, 100]), int(rnd.random() < .5), rnd.choice([0, 0, 0, 1, 3, 17]), *hv, dl, max(du, dl), ak]
    r = subprocess.run([enc, *map(str, p)], input=pixels(w, h, nc), capture_output=True)
    if r.returncode:  # e.g. more than 10 blocks per MCU
        return make()
    return r.stdout, "enc " + " ".join(map(str, p))


def ref(data):
    try:
        return Image.open(io.BytesIO(data)).convert("RGBA").tobytes()
    except Exception as ex:
        return repr(ex)


def ref_djpeg(data):
    """djpeg (stdio source: a fake EOI at the end of a cut file, like libjpeg's own readers). Pillow is no reference
    for cut arithmetic files: its suspending source cannot feed jdarith (JERR_CANT_SUSPEND), the rest stays black."""
    r = subprocess.run([djpeg, "-pnm"], input=data, capture_output=True)
    if r.returncode not in (0, 2) or not r.stdout:  # 2: warnings ("Premature end of JPEG file")
        return "djpeg failed"
    im = Image.open(io.BytesIO(r.stdout))
    return im.convert("RGBA").tobytes()


def ours(data):
    try:
        return jpegdec.to_rgba(*jpegdec.Decoder(data).decode())
    except Exception as ex:
        return repr(ex)


fails = cut_n = cut_same = 0; t = time.time()
for it in range(N):
    data, desc = make()
    if ours(data) != ref(data):
        fails += 1; print("FAIL", desc)
    if cuts:
        sos = data.rfind(b"\xff\xda")
        first = data.find(b"\xff\xda")
        if b"\xff\xee" in data[:data.find(b"\xff\xda")]:
            continue  # Adobe CMYK: djpeg writes no PNM for it
        first += 2 + int.from_bytes(data[first + 2:first + 4], "big")  # cuts inside the first SOS header: not compared
        for cp in range(first, len(data) - 2, cuts):
            d = data[:cp]
            r = ref_djpeg(d)
            if isinstance(r, str):
                continue
            cut_n += 1
            if ours(d) == r:
                cut_same += 1
            elif cut_n - cut_same < 15:
                print("CUT DIFF", desc, "at", cp, "of", len(data))
print(N, "files", fails, "fails;", cut_n, "cut points", cut_n - cut_same, "differ;", round(time.time() - t, 1), "s")
