"""Arithmetic-coded JPEG samples in tests/samples/jpeg (SOF9 / SOF10), transcoded losslessly from the Huffman samples
there with libjpeg-turbo's jpegtran -arithmetic (sequential 4:2:0, progressive 4:2:2 with restart intervals,
progressive 4:4:4, Adobe CMYK), plus a progressive grayscale file with non-default DAC conditioning (L=2, U=4, K=20)
from tools/arithjpeg_enc.c (build: gcc -O2 -o arithjpeg_enc tools/arithjpeg_enc.c -ljpeg).
Usage: python tools/gen_jpeg_arith_samples.py [path/to/arithjpeg_enc]"""
import io
import os
import subprocess
import sys

from PIL import Image

D = os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "jpeg")
ENC = sys.argv[1] if len(sys.argv) > 1 else "/workspace/a2t-scratch/bin/arithjpeg_enc"


def tran(src, dst, *opts):
    out = subprocess.run(["jpegtran", "-arithmetic", *opts, os.path.join(D, src)], capture_output=True, check=True).stdout
    open(os.path.join(D, dst), "wb").write(out)


tran("baseline_420.jpg", "arith_baseline_420.jpg")
tran("baseline_422_restart.jpg", "arith_progressive_422_restart.jpg", "-progressive", "-restart", "2B")
tran("progressive_optimized_444.jpg", "arith_progressive_444.jpg", "-progressive")
tran("cmyk_adobe.jpg", "cmyk_arith.jpg")
im = Image.open(os.path.join(D, "gray.jpg")).convert("L")
w, h = im.size
out = subprocess.run([ENC, str(w), str(h), "1", "70", "1", "5", "1", "1", "2", "4", "20"], input=im.tobytes(),
                     capture_output=True, check=True).stdout
open(os.path.join(D, "gray_arith_dac.jpg"), "wb").write(out)
print(sorted(n for n in os.listdir(D) if "arith" in n))
