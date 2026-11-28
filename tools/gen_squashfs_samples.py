"""Generate the SquashFS 4 samples in tests/samples/squashfs with mksquashfs (squashfs-tools 4.6.1; the box copy is
unpacked from the Debian .deb into /workspace/sqfs-tools: ``apt-get download squashfs-tools && dpkg-deb -x ...``).

    python3 tools/gen_squashfs_samples.py [path/to/mksquashfs]

full_gzip.squashfs   gzip (compressor options), 4 KB blocks: text / PNG / multi-block / sparse / empty files, fragments,
                     symlinks, a hard link (extended file inode), block + char devices, fifo, socket, xattrs (user. +
                     security. on etc/motd + its hard link, user. on dev/ -> extended file + dir inodes), a 700-entry directory (several dir headers +
                     extended-dir index), setuid / sticky modes, uids / gids 0 / 1000 / 100 / 65534
small_<c>.squashfs   the same small tree (no big dir) with xz (+ x86 BCJ), lzma, lz4 (hc), zstd, lzo
small_lzo999.squashfs      the small tree with lzo1x_999 level 9 (compressor options block)
lzo_uncompressed.squashfs  LZO image with every table + data stored uncompressed (-noI -noD -noF -noX -noId)
Timestamps are fixed (-mkfs-time / -all-time) so the output is reproducible.
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from gen_carve_more_samples import png  # noqa: E402

OUT = os.path.join(ROOT, "tests", "samples", "squashfs")
MKSQ = "/workspace/sqfs-tools/usr/bin/mksquashfs"
T = "1764150000"
TEXT = ("q0s squashfs sample: anything2text filesystem test.\n" * 30).encode()


def tree(top, big_dir):
    os.makedirs(f"{top}/etc/init.d")
    os.makedirs(f"{top}/usr/share/doc")
    os.makedirs(f"{top}/var/empty")
    open(f"{top}/etc/motd", "wb").write(TEXT)
    open(f"{top}/etc/init.d/rcS", "wb").write(b"#!/bin/sh\necho boot\n")
    open(f"{top}/usr/share/doc/logo.png", "wb").write(png(5, 4))
    big = bytes((i * 7 + i // 4096) & 0xFF for i in range(4096 * 3 + 1000))   # 3 full blocks + fragment tail
    open(f"{top}/usr/share/doc/big.bin", "wb").write(big)
    open(f"{top}/usr/share/doc/sparse.img", "wb").write(b"head" + bytes(4096 * 3) + b"tail")
    open(f"{top}/var/empty/zero", "wb").close()
    os.link(f"{top}/etc/motd", f"{top}/etc/motd.link")
    if big_dir:
        os.makedirs(f"{top}/many")
        for i in range(700):
            open(f"{top}/many/entry_{i:04d}.txt", "wb").write(b"%d\n" % i if i % 100 == 0 else b"")


PSEUDO = """\
etc/motd m 644 1000 100
etc/init.d/rcS m 4755 0 0
var/empty m 1777 0 0
bin d 755 0 0
bin/sh s 777 0 0 busybox
bin/busybox f 755 0 0 printf 'busybox stub\\n'
etc/localtime s 777 0 0 /usr/share/zoneinfo/Europe/Warsaw
dev d 755 0 0
dev/null c 666 0 0 1 3
dev/sda b 660 0 6 8 0
dev/ttyS300 c 660 0 20 4 300
dev/initctl i 600 0 0 f
dev/log i 666 0 0 s
nobody d 700 65534 65534
etc/motd x user.comment=message of the day
etc/motd x security.selinux=system_u:object_r:etc_t:s0
dev x user.dir=devices
"""


def build(mksq, out, comp, extra=(), big_dir=False):
    with tempfile.TemporaryDirectory() as td:
        top = os.path.join(td, "root")
        tree(top, big_dir)
        pf = os.path.join(td, "pseudo")
        open(pf, "w").write(PSEUDO)
        if os.path.exists(out):
            os.remove(out)
        cmd = [mksq, top, out, "-comp", comp, "-b", "4096", "-noappend", "-no-progress", "-quiet", "-processors", "1",
               "-mkfs-time", T, "-all-time", T, "-all-root", "-pseudo-override", "-pf", pf, *extra]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
    print(out, os.path.getsize(out))


def main(argv):
    mksq = argv[0] if argv else (shutil.which("mksquashfs") or MKSQ)
    os.makedirs(OUT, exist_ok=True)
    build(mksq, f"{OUT}/full_gzip.squashfs", "gzip", ["-Xcompression-level", "6"], big_dir=True)
    build(mksq, f"{OUT}/small_xz.squashfs", "xz", ["-Xbcj", "x86"])
    build(mksq, f"{OUT}/small_lzma.squashfs", "lzma")
    build(mksq, f"{OUT}/small_lz4.squashfs", "lz4", ["-Xhc"])
    build(mksq, f"{OUT}/small_zstd.squashfs", "zstd", ["-Xcompression-level", "19"])
    build(mksq, f"{OUT}/small_lzo.squashfs", "lzo")
    build(mksq, f"{OUT}/lzo_uncompressed.squashfs", "lzo", ["-noI", "-noD", "-noF", "-noX", "-noId"])
    build(mksq, f"{OUT}/small_lzo999.squashfs", "lzo", ["-Xalgorithm", "lzo1x_999", "-Xcompression-level", "9"])


if __name__ == "__main__":
    main(sys.argv[1:])
