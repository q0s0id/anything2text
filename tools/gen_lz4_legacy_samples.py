"""LZ4 legacy-frame samples (tests/samples/bindat/legacy*.lz4) made with the reference lz4 CLI (`lz4 -l`).

  LZ4=/path/to/lz4 python tools/gen_lz4_legacy_samples.py"""
import os
import subprocess
import tempfile

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tests", "samples", "bindat")
LZ4 = os.environ.get("LZ4", "lz4")


def small_text():
    return b"".join(f"q0s lz4 legacy sample line {i}: anything2text keeps every byte.\n".encode() for i in range(700))


def big_text():
    # > 8 MiB so the stream has two blocks; very repetitive so the sample stays small
    line = b"anything2text LZ4 legacy multi-block sample, repeated line padding....\n"
    out = bytearray()
    mb = 0
    while len(out) < 9 * 1024 * 1024:
        if len(out) >= mb << 20:
            out += f"== marker for MiB {mb} ==\n".encode()
            mb += 1
        out += line
    return bytes(out)


def lz4_legacy(data, level="-9"):
    with tempfile.TemporaryDirectory() as td:
        src, dst = os.path.join(td, "in"), os.path.join(td, "in.lz4")
        open(src, "wb").write(data)
        subprocess.run([LZ4, "-l", "-q", "-f", level, src, dst], check=True)
        return open(dst, "rb").read()


def main():
    os.makedirs(OUT, exist_ok=True)
    s = lz4_legacy(small_text())
    open(os.path.join(OUT, "legacy_small.lz4"), "wb").write(s)
    b = lz4_legacy(big_text())
    open(os.path.join(OUT, "legacy_big.lz4"), "wb").write(b)
    for f in ("legacy_small.lz4", "legacy_big.lz4"):
        print(f, os.path.getsize(os.path.join(OUT, f)))


if __name__ == "__main__":
    main()
