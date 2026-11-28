"""Generate the lzop samples in tests/samples/lzop.

    python3 tools/gen_lzop_samples.py [path/to/lzop]

With the lzop binary (lzop 1.04 / LZO 2.10; the box copy is unpacked from the Debian .deb into
/workspace/sqfs-tools/lzop-root: ``apt-get download lzop && dpkg-deb -x lzop_*.deb lzop-root``):
  notes.txt.lzo     -9 (LZO1X-999), adler32, name + mode + mtime, one block (text)
  big.bin.lzo       -1 (method LZO1X-1(15)), --crc32, 3 blocks (600 KB mixed data; lzop blocks are 256 KiB)
  logo.tzo          -3, a tar holding a text file + a PNG (child chain lzop -> tar -> png)
  noname.lzo        -7 from stdin (F_STDIN, no name; mtime = time of the run, so not reproducible)
Without lzop (pure Python writer, stored blocks only - no LZO compressor needed):
  stored.lzo        version 0x1040 header with F_H_EXTRA_FIELD (extra field + checksum), F_ADLER32_D + F_CRC32_D,
                    two stored blocks
  concat.lzo        two members back to back (notes.txt.lzo-like stored member + a second stored member)
Timestamps are fixed so the output is reproducible (lzop -9 output is deterministic)."""
import io
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from gen_carve_more_samples import png  # noqa: E402

OUT = os.path.join(ROOT, "tests", "samples", "lzop")
LZOP = "/workspace/sqfs-tools/lzop-root/usr/bin/lzop"
T = 1764150000
MAGIC = b"\x89LZO\x00\r\n\x1a\n"
TEXT = ("q0s lzop sample: anything2text lossless conversion test line.\n" * 40).encode()


def big_data():
    out = bytearray()
    i = 0
    while len(out) < 600000:
        out += (f"record {i % 2000:04d} q0s lzop multi-block test\n").encode()
        if i % 900 == 0:
            out += bytes((i * j * 31) & 0xFF for j in range(97))
        i += 1
    return bytes(out[:600000])


def stored_member(name: bytes, blocks, flags=0x03000001 | 0x100 | 0x40, extra=b"q0s-extra"):
    h = struct.pack(">HHHBBI", 0x1040, 0x20A0, 0x0940, 1, 5, flags) + struct.pack(">III", 0o100644, T, 0)
    h += bytes([len(name)]) + name
    h += struct.pack(">I", zlib.adler32(h) & 0xFFFFFFFF)
    if flags & 0x40:
        x = struct.pack(">I", len(extra)) + extra
        h += x + struct.pack(">I", zlib.adler32(x) & 0xFFFFFFFF)
    out = MAGIC + h
    for b in blocks:
        out += struct.pack(">II", len(b), len(b))
        if flags & 1:
            out += struct.pack(">I", zlib.adler32(b) & 0xFFFFFFFF)
        if flags & 0x100:
            out += struct.pack(">I", zlib.crc32(b) & 0xFFFFFFFF)
        out += b
    return out + b"\0\0\0\0"


def run_lzop(lzop, td, name, data, opts, out_name):
    p = os.path.join(td, name)
    with open(p, "wb") as f:
        f.write(data)
    os.chmod(p, 0o640)
    os.utime(p, (T, T))
    subprocess.run([lzop, "-q", "-f", *opts, "-o", os.path.join(OUT, out_name), p], check=True)
    print(out_name, os.path.getsize(os.path.join(OUT, out_name)))


def main(argv):
    lzop = argv[0] if argv else (shutil.which("lzop") or (LZOP if os.path.exists(LZOP) else None))
    os.makedirs(OUT, exist_ok=True)
    if lzop:
        with tempfile.TemporaryDirectory() as td:
            run_lzop(lzop, td, "notes.txt", TEXT, ["-9"], "notes.txt.lzo")
            run_lzop(lzop, td, "big.bin", big_data(), ["-1", "--crc32"], "big.bin.lzo")
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                for n, d in (("readme.txt", TEXT[:500]), ("logo.png", png(5, 4))):
                    ti = tarfile.TarInfo(n)
                    ti.size, ti.mtime, ti.mode = len(d), T, 0o644
                    tf.addfile(ti, io.BytesIO(d))
            run_lzop(lzop, td, "logo.tar", buf.getvalue(), ["-3"], "logo.tzo")
            with open(os.path.join(OUT, "noname.lzo"), "wb") as f:     # from stdin: no name, F_STDIN
                subprocess.run([lzop, "-7", "-c"], input=TEXT[:900], stdout=f, check=True)
            print("noname.lzo", os.path.getsize(os.path.join(OUT, "noname.lzo")))
    else:
        print("lzop not found: only the stored-block samples are written")
    for fn, d in (("stored.lzo", stored_member(b"stored.txt", [TEXT[:1000], TEXT[1000:1500]])),
                  ("concat.lzo", stored_member(b"a.txt", [b"first member\n"], flags=0x03000001)
                   + stored_member(b"b.txt", [b"second member\n"], flags=0x03000001))):
        with open(os.path.join(OUT, fn), "wb") as f:
            f.write(d)
        print(fn, len(d))


if __name__ == "__main__":
    main(sys.argv[1:])
