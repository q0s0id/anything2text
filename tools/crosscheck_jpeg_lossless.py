"""Cross-check a2t.jpegdec's lossless JPEG decoding (SOF3) against libjpeg-turbo 3.x djpeg at full precision.
Random synthetic PGM / PPM images (2 – 16 bit) compressed with cjpeg -lossless psv,Pt (-precision, -restart in rows,
-grayscale / -rgb, -sample for subsampled chroma) from a libjpeg-turbo 3 build; djpeg -pnm output (8-bit or 16-bit
PNM) must equal a2t's full-precision samples. Also every Nth cut point with --cuts N.
Usage: python tools/crosscheck_jpeg_lossless.py [seed] [cases] [--cuts N] [--bin DIR]"""
import os, random, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from a2t import jpegdec
args = sys.argv[1:]
cuts = 0
BIN = "/workspace/a2t-scratch/ljt32/bin"
if "--cuts" in args:
    i = args.index("--cuts"); cuts = int(args[i + 1]); del args[i:i + 2]
if "--bin" in args:
    i = args.index("--bin"); BIN = args[i + 1]; del args[i:i + 2]
rnd = random.Random(int(args[0]) if args else 1)
N = int(args[1]) if len(args) > 1 else 60


def pnm(w, h, nc, prec):
    maxv = (1 << prec) - 1
    a, b, c = rnd.random() * 9, rnd.random() * 9, rnd.random() * 9
    noise = rnd.choice([0, 3, 50, maxv])
    vals = []
    for y in range(h):
        for x in range(w):
            v = (int((x * a + y) * maxv / 255), int(y * b * maxv / 255), int((x ^ y) * c * maxv / 255) + rnd.randint(0, noise))
            vals.extend(min(maxv, t % (maxv + 1)) for t in v[:nc])
    head = f"P{5 if nc == 1 else 6}\n{w} {h}\n{maxv}\n".encode()
    body = bytes(vals) if maxv < 256 else b"".join(v.to_bytes(2, "big") for v in vals)
    return head + body


def read_pnm(b):
    parts, p = [], 0
    while len(parts) < 4:
        while b[p:p + 1].isspace():
            p += 1
        q = p
        while not b[q:q + 1].isspace():
            q += 1
        parts.append(b[p:q]); p = q
    p += 1
    maxv = int(parts[3])
    body = b[p:]
    return list(body) if maxv < 256 else [int.from_bytes(body[i:i + 2], "big") for i in range(0, len(body), 2)]


def djpeg(data):
    r = subprocess.run([f"{BIN}/djpeg", "-pnm"], input=data, capture_output=True)
    if r.returncode not in (0, 2) or not r.stdout:
        return "djpeg: " + r.stderr.decode(errors="replace").strip()
    return read_pnm(r.stdout)


def ours(data):
    try:
        d = jpegdec.Decoder(data)
        d.decode()
        return d.full[2]
    except Exception as ex:
        return repr(ex)


fails = cut_n = cut_same = skipped = 0; t0 = time.time(); tdec = 0
for it in range(N):
    w, h = rnd.randint(1, 70), rnd.randint(1, 70)
    nc = rnd.choice([1, 3, 3])
    prec = rnd.choice([8, 8, 2, 4, 6, 10, 12, 12, 14, 16, 16])
    psv = rnd.randint(1, 7)
    pt = rnd.choice([0, 0, 0, 1, rnd.randint(0, prec - 1)])
    opts = ["-lossless", f"{psv},{pt}", "-precision", str(prec)]
    if nc == 3:  # (libjpeg-turbo refuses YCbCr -> RGB in lossless mode, so only RGB files are compared)
        opts += rnd.choice([["-rgb"], ["-rgb"], [], ["-sample", "2x2"], ["-sample", "2x1"], ["-sample", "1x2"]])
    if rnd.random() < .3:
        opts += ["-restart", str(rnd.randint(1, 3))]
    src = pnm(w, h, nc, prec)
    r = subprocess.run([f"{BIN}/cjpeg", *opts], input=src, capture_output=True)
    if r.returncode or not r.stdout:
        skipped += 1
        if skipped < 4:
            print("cjpeg refused", opts, r.stderr.decode(errors="replace").strip()[:100])
        continue
    data = r.stdout
    ref = djpeg(data)
    t = time.time(); got = ours(data); tdec += time.time() - t
    if got != ref:
        fails += 1
        print("FAIL", w, h, nc, opts, (got[:80] if isinstance(got, str) else "differ"), (ref[:80] if isinstance(ref, str) else ""))
        if fails > 8:
            break
    if cuts:
        first = data.find(b"\xff\xda")
        first += 2 + int.from_bytes(data[first + 2:first + 4], "big")
        for cp in range(first, len(data) - 2, cuts):
            d = data[:cp]
            ref = djpeg(d)
            if isinstance(ref, str):
                continue
            cut_n += 1
            if ours(d) == ref:
                cut_same += 1
            elif cut_n - cut_same < 10:
                print("CUT DIFF", w, h, nc, opts, "at", cp, "of", len(data))
print(N, "cases", skipped, "refused by cjpeg,", fails, "fails;", cut_n, "cut points", cut_n - cut_same, "differ;", round(tdec, 1), "s decode,",
      round(time.time() - t0, 1), "s total")
