"""Cross-check the LZX decoder (src/a2t/lzx.py) and the test encoder (tools/lzx_encode.py) against libmspack's
cabextract: every generated cabinet must extract byte-identically with both. Optional extra args: real .cab files
(LZX folders decoded by a2t and compared with cabextract output).

  CABEXTRACT=/path/to/cabextract python tools/crosscheck_lzx.py [real.cab ...]"""
import os
import random
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))
import lzx_encode as E  # noqa: E402
from a2t import lzx  # noqa: E402
from a2t.formats import firmware as FW  # noqa: E402

CABX = os.environ.get("CABEXTRACT", "cabextract")


def inputs():
    rnd = random.Random(7)
    here = os.path.dirname(os.path.abspath(__file__))
    src = b"".join(open(os.path.join(here, "..", "src", "a2t", f), "rb").read() for f in ("lzx.py", "lzo.py", "core.py"))
    yield "text", src[:150000]
    yield "random", bytes(rnd.getrandbits(8) for _ in range(70000))
    x86 = bytearray()
    while len(x86) < 120000:
        x86 += bytes([0x55, 0x89, 0xE5, 0xE8]) + rnd.randrange(-40000, 40000).to_bytes(4, "little", signed=True)
        x86 += bytes(rnd.choice([0x90, 0xC3, 0x8B, 0x45, 0x08]) for _ in range(rnd.randrange(0, 12)))
    yield "x86", bytes(x86)
    yield "runs", b"a" * 40000 + b"ab" * 20000 + bytes(range(256)) * 300
    yield "tiny", b"hello"
    yield "odd", src[:32768 * 2 + 777]


CONFIGS = [
    dict(window_bits=15),
    dict(window_bits=16, kinds=("aligned",)),
    dict(window_bits=17, kinds=("verbatim", "aligned", "uncompressed"), block_size=50001),
    dict(window_bits=21, kinds=("uncompressed", "verbatim"), block_size=32769, e8_size=12000000),
    dict(window_bits=18, kinds=("aligned", "verbatim"), block_size=10000, e8_size=500000),
]


def cabextract(path):
    return subprocess.run([CABX, "-p", path], capture_output=True, check=True).stdout


def main():
    bad = 0
    with tempfile.TemporaryDirectory() as td:
        for name, data in inputs():
            for cfg in CONFIGS:
                c = E.cab([("f.bin", data)], **cfg)
                p = os.path.join(td, "t.cab")
                open(p, "wb").write(c)
                ref = cabextract(p)
                h, folders, files, cfd = FW.cab_parse(c)
                ours = FW.cab_folder_data(c, folders[0], cfd, 1 << 26)
                ok = ref == data and ours == data
                bad += not ok
                print(f"{'ok ' if ok else 'BAD'} {name:7} {cfg} ref={ref == data} a2t={ours == data} ratio={len(c) / max(1, len(data)):.2f}")
        for real in sys.argv[1:]:
            d = open(real, "rb").read()
            h, folders, files, cfd = FW.cab_parse(d)
            out = subprocess.run([CABX, "-d", td + "/x", real], capture_output=True)
            bodies = {}
            for f in folders:
                if f["compression"] in ("none", "MSZIP", "LZX"):
                    bodies[f["index"]] = FW.cab_folder_data(d, f, cfd, 1 << 30)
            for fi in files:
                f = folders[fi["folder"]]
                if fi["folder"] not in bodies:
                    continue
                body = bodies[fi["folder"]]
                piece = body[fi["folder_offset"]:fi["folder_offset"] + fi["size"]]
                rp = os.path.join(td, "x", fi["name"].replace("\\", "/"))
                ok = os.path.exists(rp) and open(rp, "rb").read() == piece
                bad += not ok
                print(f"{'ok ' if ok else 'BAD'} {real}:{fi['name']} {f['compression']} {fi['size']}")
    print("mismatches:", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
