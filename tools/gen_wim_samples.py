"""Generate the WIM samples in tests/samples/wim with wimlib-imagex (apt: wimtools, wimlib 1.14.x).

Source tree: text files, a nested directory, an empty file, a duplicate (single-instance blob), a 70 KB file (several
32 KiB chunks), x86-like bytes full of E8 opcodes (LZX E8 translation), a Unicode name and a symlink (reparse point). One WIM per
compression type, a two-image WIM with an integrity table, solid (LZX / XPRESS) WIMs, a 64 KiB-chunk LZX WIM and an NTFS-sourced WIM
(security descriptors + an alternate data stream; needs ntfs-3g's mkntfs / ntfscp)."""
import os
import random
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "wim")


def make_tree(d):
    os.makedirs(os.path.join(d, "docs", "deep"))
    with open(os.path.join(d, "readme.txt"), "w") as f:
        f.write("q0s WIM sample: anything2text lossless conversion test.\n" * 20)
    with open(os.path.join(d, "docs", "notes.md"), "w") as f:
        f.write("# Notes\n\nWIM images keep files as SHA-1 addressed blobs.\n")
    shutil.copy(os.path.join(d, "readme.txt"), os.path.join(d, "docs", "deep", "copy_of_readme.txt"))
    open(os.path.join(d, "empty.bin"), "wb").close()
    r = random.Random(7)
    words = [r.randbytes(r.randint(2, 9)) for _ in range(60)]
    big = b"".join(r.choice(words) for _ in range(14000))[:70000]
    with open(os.path.join(d, "docs", "big.dat"), "wb") as f:
        f.write(big)
    code = bytearray()
    while len(code) < 9000:
        code += b"\x55\x8b\xec\xe8" + r.randbytes(4) + b"\x90" * r.randint(0, 5) + r.choice(words)
    with open(os.path.join(d, "code.bin"), "wb") as f:
        f.write(bytes(code))
    os.symlink("readme.txt", os.path.join(d, "link_to_readme"))
    with open(os.path.join(d, "docs", "Привет мир.txt"), "w", encoding="utf-8") as f:
        f.write("Unicode file name (UTF-16 in the WIM dentry).\n")


MKNTFS, NTFSCP = "/usr/sbin/mkntfs", "/usr/sbin/ntfscp"


def ntfs_sample(t, src_wim, out):
    """Round-trip through an NTFS volume image (libntfs-3g, no mount): security descriptors on every file and an
    alternate data stream (readme.txt:Zone.Identifier, written with ntfscp)."""
    img = os.path.join(t, "ntfs.img")
    with open(img, "wb") as f:
        f.truncate(8 << 20)
    subprocess.run([MKNTFS, "-F", "-Q", "-q", img], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run("apply", src_wim, "1", img)
    zone = os.path.join(t, "zone.txt")
    with open(zone, "w") as f:
        f.write("[ZoneTransfer]\nZoneId=3\n")
    subprocess.run([NTFSCP, "-f", "-q", "-N", "Zone.Identifier", img, zone, "/readme.txt"], check=True)
    if os.path.exists(out):
        os.remove(out)
    run("capture", img, out, "from NTFS", "--compress=xpress")


def run(*a):
    subprocess.run(["wimlib-imagex", *a], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    os.makedirs(OUT, exist_ok=True)
    with tempfile.TemporaryDirectory() as t:
        src = os.path.join(t, "src")
        os.makedirs(src)
        make_tree(src)
        src2 = os.path.join(t, "src2")
        os.makedirs(src2)
        with open(os.path.join(src2, "second.txt"), "w") as f:
            f.write("second image file\n")
        shutil.copy(os.path.join(src, "readme.txt"), os.path.join(src2, "readme.txt"))
        for comp in ("none", "xpress", "lzx", "lzms"):
            p = os.path.join(OUT, f"sample_{comp}.wim")
            if os.path.exists(p):
                os.remove(p)
            run("capture", src, p, f"q0s {comp}", "sample image", f"--compress={comp}")
        p = os.path.join(OUT, "two_images_check.wim")
        for q in (p,):
            if os.path.exists(q):
                os.remove(q)
        run("capture", src, p, "First", "--compress=lzx", "--check")
        run("append", src2, p, "Second", "--check")
        for comp in ("lzx", "xpress"):
            p = os.path.join(OUT, f"solid_{comp}.wim")
            if os.path.exists(p):
                os.remove(p)
            run("capture", src, p, f"solid {comp}", "--solid", f"--solid-compress={comp}", f"--compress={comp}", "--solid-chunk-size=65536")
        p = os.path.join(OUT, "solid_append_lzx.wim")  # two solid resources in one run (blob offsets continue)
        if os.path.exists(p):
            os.remove(p)
        solid = ["--solid", "--solid-compress=lzx", "--compress=lzx"]
        run("capture", src, p, "solid first", *solid)
        run("append", src2, p, "solid second", *solid)
        p = os.path.join(OUT, "lzx_chunk64k.wim")
        if os.path.exists(p):
            os.remove(p)
        run("capture", src, p, "chunk 64k", "--compress=lzx", "--chunk-size=65536")
        if os.path.exists(MKNTFS) and os.path.exists(NTFSCP):
            ntfs_sample(t, os.path.join(OUT, "sample_lzx.wim"), os.path.join(OUT, "ntfs_ads_xpress.wim"))
        else:
            print("mkntfs / ntfscp missing (apt: ntfs-3g): ntfs_ads_xpress.wim not regenerated")
    for n in sorted(os.listdir(OUT)):
        print(n, os.path.getsize(os.path.join(OUT, n)))


if __name__ == "__main__":
    sys.exit(main())
