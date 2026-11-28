"""Cross-check the SquashFS 4 reader (a2t.formats.squashfs_fs via the squashfs converter) - run with the dev venv:

    /workspace/a2t-devvenv/bin/python tools/crosscheck_squashfs.py [--n 30] [--mksquashfs PATH] [--unsquashfs PATH]

References: unsquashfs 4.6.1 (squashfs-tools .deb unpacked into /workspace/sqfs-tools, see gen_squashfs_samples.py)
and PySquashfsImage 0.9.0 (dev venv).
(1) every tests/samples/squashfs image: tree vs ``unsquashfs -lln -UTC`` (paths, mode strings, uid/gid, sizes,
    mtimes, symlink targets), device numbers vs PySquashfsImage rdev (kernel new_decode_dev split - unsquashfs'
    listing prints minors > 255 differently), file bytes vs PySquashfsImage.read_file and vs unsquashfs extraction,
    user.* xattrs vs the extracted files;
(2) N random trees (random sizes incl. multi-block / sparse / empty files, nested dirs, symlinks, hard links,
    700-entry dirs) packed by mksquashfs with random compressor (gzip / xz / lzma / lz4 / zstd), block size
    (4K..1M) and options (-noI / -noD / -noF / -no-fragments / -always-use-fragments / -no-duplicates / -noX)
    -> same checks (LZO images too: a2t's clean-room LZO1X decoder; PySquashfsImage reads them through a ctypes shim
    over the system liblzo2 when python-lzo is missing).
Prints mismatches and "OK"; exits 1 on any.
"""
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
try:
    import lzo  # noqa: F401
except ImportError:   # python-lzo does not build here: PySquashfsImage gets a ctypes shim over the system liblzo2
    import ctypes
    import ctypes.util
    import types

    def _liblzo_decompress(src, header=False, outsize=0):
        lib = ctypes.CDLL(ctypes.util.find_library("lzo2") or "liblzo2.so.2")
        dst = ctypes.create_string_buffer(outsize)
        n = ctypes.c_size_t(outsize)
        r = lib.lzo1x_decompress_safe(bytes(src), ctypes.c_size_t(len(src)), dst, ctypes.byref(n), None)
        if r not in (0, -8):   # LZO_E_OK / LZO_E_INPUT_NOT_CONSUMED
            raise RuntimeError(f"liblzo2 lzo1x_decompress_safe: {r}")
        return dst.raw[:n.value]
    sys.modules["lzo"] = types.SimpleNamespace(decompress=_liblzo_decompress)
from PySquashfsImage import SquashFsImage, compressor as _pc  # noqa: E402


class _Lz4Block(_pc.Compressor):   # PySquashfsImage 0.9.0 decodes squashfs LZ4 (raw blocks) as LZ4 frames - fixed here
    name = "lz4"

    def uncompress(self, src, size, outsize):
        import lz4.block
        return lz4.block.decompress(src, uncompressed_size=outsize)


_pc.compressors[5] = _Lz4Block
_pc.compressors[2] = _pc.XZCompressor   # legacy lzma (lzma-alone streams): lzma.decompress auto-detects the format
from a2t.core import Options  # noqa: E402
from a2t.registry import convert_bytes  # noqa: E402

S = os.path.join(ROOT, "tests", "samples", "squashfs")
MKSQ = "/workspace/sqfs-tools/usr/bin/mksquashfs"
UNSQ = "/workspace/sqfs-tools/usr/bin/unsquashfs"
LINE = re.compile(r"^(\S{10}) (\d+)/(\d+) +(\d+|\d+, *\d+) (\d{4}-\d\d-\d\d \d\d:\d\d) squashfs-root(.*?)(?: -> (.*))?$")


def a2t(img):
    r = convert_bytes(img, "x.squashfs", Options())
    return r, {t["path"]: t for t in r.data.get("tree", [])}


def check(img, label, errs, unsq):
    r, tree = a2t(img)
    if r.warnings or r.errors:
        errs.append(f"{label}: warnings {r.warnings[:3]} errors {r.errors[:2]}")
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "i.sqfs")
        open(p, "wb").write(img)
        out = subprocess.run([unsq, "-lln", "-UTC", p], capture_output=True, text=True).stdout
        ref = {}
        for ln in out.splitlines():
            m = LINE.match(ln)
            if m:
                ref[m.group(6) or "/"] = m.groups()
        if set(ref) != set(tree):
            errs.append(f"{label}: paths differ {sorted(set(ref) ^ set(tree))[:5]}")
        for path, (mode, uid, gid, size, date, _, target) in ref.items():
            t = tree.get(path)
            if not t:
                continue
            got = (t.get("mode_string"), str(t.get("uid")), str(t.get("gid")), t.get("mtime_utc", "")[:16].replace("T", " "),
                   t.get("link_target"))
            want = (mode, uid, gid, date, target)
            if got != want or ("device" not in t and str(t.get("size")) != size):
                errs.append(f"{label}: {path} {got} size {t.get('size')} vs {want} size {size}")
        ex = os.path.join(td, "x")
        subprocess.run([unsq, "-d", ex, "-no-progress", "-quiet", "-ignore-errors", p], capture_output=True)
        im = SquashFsImage.from_bytes(img)
        nfiles = 0
        for f in im:
            t = tree.get(f.path)
            if t is None:
                continue
            if f.is_block_device or f.is_char_device:
                rd = f.inode.rdev
                if t["device"] != {"major": (rd & 0xFFF00) >> 8, "minor": (rd & 0xFF) | ((rd >> 12) & 0xFFF00)}:
                    errs.append(f"{label}: {f.path} device {t['device']} vs rdev {rd:#x}")
            if f.is_file:
                want = im.read_file(f.inode)
                got = r.children[t["child"]].source.get("size") if "child" in t else 0
                body = _child_bytes(r, t)
                if body is None and want:
                    errs.append(f"{label}: {f.path} not extracted ({t.get('problem')})")
                elif body is not None and body != want:
                    errs.append(f"{label}: {f.path} bytes differ from PySquashfsImage ({got} vs {len(want)})")
                fp = ex + f.path
                if os.path.isfile(fp) and open(fp, "rb").read() != want:
                    errs.append(f"{label}: {f.path} PySquashfsImage and unsquashfs disagree")
                nfiles += 1
            fp = ex + f.path
            if os.path.lexists(fp) and not os.path.islink(fp):
                try:
                    xs = {k: os.getxattr(fp, k).decode() for k in os.listxattr(fp) if k.startswith("user.")}
                except OSError:
                    xs = None
                if xs is not None:
                    mine = {k: v for k, v in (t.get("xattrs") or {}).items() if k.startswith("user.")}
                    if xs != mine:
                        errs.append(f"{label}: {f.path} xattrs {mine} vs {xs}")
        return nfiles


def _child_bytes(r, t):
    if "child" not in t:
        return None
    return _BODIES.get(id(r.children[t["child"]]))


_BODIES = {}


def _patch():
    """Capture the bytes handed to convert_child so file contents can be compared exactly."""
    from a2t.formats import firmware
    orig = firmware.convert_child

    def spy(data, name, opts):
        ch = orig(data, name, opts)
        _BODIES[id(ch)] = bytes(data)
        return ch
    firmware.convert_child = spy


def rand_tree(rnd, top):
    os.makedirs(top)
    dirs = [top]
    files = []
    for i in range(rnd.randint(3, 25)):
        kind = rnd.random()
        parent = rnd.choice(dirs)
        name = os.path.join(parent, f"n{i}_" + "".join(rnd.choice("abcxyz") for _ in range(rnd.randint(1, 12))))
        if kind < 0.2:
            os.makedirs(name)
            dirs.append(name)
        elif kind < 0.3 and files:
            os.symlink(os.path.relpath(rnd.choice(files), parent), name)
        elif kind < 0.35 and files:
            os.link(rnd.choice(files), name)
        else:
            size = rnd.choice([0, 1, rnd.randint(2, 5000), rnd.randint(5000, 300000)])
            mode = rnd.random()
            if mode < 0.2:
                data = bytes(size)                                           # sparse
            elif mode < 0.5:
                data = os.urandom(size)                                      # incompressible
            else:
                data = (b"q0s squashfs %d " % i * (size // 14 + 1))[:size]   # compressible
            if size > 20000 and rnd.random() < 0.3:
                data = data[:size // 2] + bytes(min(size // 2, 140000)) + data[size // 2:]
            open(name, "wb").write(data)
            os.chmod(name, rnd.choice([0o644, 0o755, 0o600, 0o4755]))
            files.append(name)
    if rnd.random() < 0.15:
        big = os.path.join(top, "bigdir")
        os.makedirs(big)
        for k in range(700):
            open(os.path.join(big, f"file_number_{k:05d}"), "wb").close()


def main(argv):
    n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 30
    mksq = argv[argv.index("--mksquashfs") + 1] if "--mksquashfs" in argv else MKSQ
    unsq = argv[argv.index("--unsquashfs") + 1] if "--unsquashfs" in argv else UNSQ
    _patch()
    errs = []
    files = 0
    for name in sorted(os.listdir(S)):
        img = open(os.path.join(S, name), "rb").read()
        files += check(img, name, errs, unsq)
    rnd = random.Random(11)
    for i in range(n):
        with tempfile.TemporaryDirectory() as td:
            rand_tree(rnd, os.path.join(td, "root"))
            comp = rnd.choice(["gzip", "xz", "lzma", "lz4", "zstd", "lzo"])
            opts = ["-b", str(1 << rnd.randint(12, 20))]
            for o in ("-noI", "-noD", "-noF", "-no-fragments", "-always-use-fragments", "-no-duplicates", "-noX"):
                if rnd.random() < 0.2:
                    opts.append(o)
            if comp == "lzo":
                opts += rnd.choice([[], ["-Xalgorithm", "lzo1x_1"], ["-Xalgorithm", "lzo1x_1_15"],
                                    ["-Xalgorithm", "lzo1x_999", "-Xcompression-level", str(rnd.randint(1, 9))]])
            out = os.path.join(td, "img")
            subprocess.run([mksq, os.path.join(td, "root"), out, "-comp", comp, "-noappend", "-no-progress", "-quiet",
                            "-processors", "1", "-all-root", *opts], check=True, stdout=subprocess.DEVNULL)
            files += check(open(out, "rb").read(), f"random #{i} ({comp} {' '.join(opts)})", errs, unsq)
    for e in errs:
        print("MISMATCH", e)
    print(f"{'FAIL' if errs else 'OK'}: {len(os.listdir(S))} samples + {n} random mksquashfs images, {files} files compared "
          "(unsquashfs listing + extraction, PySquashfsImage read_file / rdev)")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
