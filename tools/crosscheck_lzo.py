"""Cross-check the clean-room LZO1X decoder (a2t.lzo) and the lzop converter against the reference implementation.

    python3 tools/crosscheck_lzo.py [--n 300] [--seed 1] [--lzop PATH] [--quick]

References (each optional, skipped when missing):
* liblzo2 through ctypes (the system library, e.g. Debian liblzo2-2; only *called*, never ported): random buffers of
  various sizes / compressibility compressed with lzo1x_1, lzo1x_1_11, lzo1x_1_12, lzo1x_1_15 and lzo1x_999 levels
  1..9, decoded by a2t.lzo and compared byte for byte; plus truncations of every stream must raise LzoError.
* python-lzo (``import lzo``) when installed: same, with its compress() levels 1 / 9.
* the lzop binary (default: PATH, then /workspace/sqfs-tools/lzop-root/usr/bin/lzop): random files compressed with
  -1 / -3 / -7 / -9, with and without --crc32 / --no-name, converted through the registry; the child bytes, name,
  mode, mtime and checksum results must match.
Exit status 1 on any mismatch."""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import os
import random
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from a2t import lzo  # noqa: E402

LZOP_FALLBACK = "/workspace/sqfs-tools/lzop-root/usr/bin/lzop"


def sample(rng: random.Random, size: int) -> bytes:
    kind = rng.choice(["random", "text", "runs", "mixed", "zeros", "smallalpha", "repeat"])
    if kind == "random":
        return rng.randbytes(size)
    if kind == "zeros":
        return bytes(size)
    if kind == "smallalpha":
        return bytes(rng.choice(b"ab") for _ in range(size))
    if kind == "runs":
        out = bytearray()
        while len(out) < size:
            out += bytes([rng.randrange(256)]) * rng.randrange(1, 300)
        return bytes(out[:size])
    if kind == "repeat":
        unit = rng.randbytes(rng.randrange(1, 70000))
        return (unit * (size // len(unit) + 1))[:size]
    words = [rng.randbytes(rng.randrange(1, 9)).hex().encode() for _ in range(rng.randrange(5, 400))]
    out = bytearray()
    while len(out) < size:
        out += rng.choice(words) + b" "
        if kind == "mixed" and rng.random() < 0.05:
            out += rng.randbytes(rng.randrange(1, 200))
    return bytes(out[:size])


class LibLzo:
    def __init__(self):
        name = ctypes.util.find_library("lzo2") or "liblzo2.so.2"
        self.lib = ctypes.CDLL(name)
        init = getattr(self.lib, "__lzo_init_v2")
        init.restype = ctypes.c_int
        p = ctypes.sizeof(ctypes.c_void_p)
        # lzo_init(): version, sizeof short/int/long/uint32/lzo_uint/dict entry/char*/void*/lzo_callback_t
        if init(0x20A0, ctypes.sizeof(ctypes.c_short), ctypes.sizeof(ctypes.c_int), ctypes.sizeof(ctypes.c_long), 4,
                ctypes.sizeof(ctypes.c_size_t), p, p, p, 6 * p) != 0:
            raise OSError("lzo_init failed")
        self.wrk = ctypes.create_string_buffer(1 << 20)

    def compress(self, data: bytes, method: str, level: int = 0) -> bytes:
        dst = ctypes.create_string_buffer(len(data) + len(data) // 16 + 64 + 3)
        dlen = ctypes.c_size_t(0)
        if method == "999":
            r = self.lib.lzo1x_999_compress_level(data, ctypes.c_size_t(len(data)), dst, ctypes.byref(dlen), self.wrk,
                                                  None, ctypes.c_size_t(0), None, ctypes.c_int(level))
        else:
            r = getattr(self.lib, f"lzo1x_{method}_compress")(data, ctypes.c_size_t(len(data)), dst, ctypes.byref(dlen),
                                                               self.wrk)
        if r != 0:
            raise OSError(f"lzo1x_{method} returned {r}")
        return dst.raw[:dlen.value]


def check_stream(name, data, comp, stats, quick):
    try:
        out = lzo.decompress_exact(comp, len(data))
    except lzo.LzoError as ex:
        stats["mismatch"] += 1
        print(f"MISMATCH {name}: {ex}")
        return
    if out != data:
        stats["mismatch"] += 1
        print(f"MISMATCH {name}: bytes differ")
        return
    stats["ok"] += 1
    stats["bytes"] += len(data)
    cuts = [len(comp) - 1, len(comp) // 2, 1] if quick else sorted({len(comp) - 1, len(comp) - 3, len(comp) // 2, 2, 1})
    for c in cuts:
        if 0 < c < len(comp):
            try:
                lzo.decompress_exact(comp[:c], len(data))
            except lzo.LzoError:
                stats["trunc_rejected"] += 1
            else:
                stats["mismatch"] += 1
                print(f"MISMATCH {name}: truncated to {c} accepted")


def find_lzop(arg):
    for c in (arg, shutil.which("lzop"), LZOP_FALLBACK):
        if c and os.path.exists(c):
            return c
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--lzop")
    ap.add_argument("--quick", action="store_true", help="small sizes only (for the test suite)")
    a = ap.parse_args()
    rng = random.Random(a.seed)
    sizes = [0, 1, 2, 3, 4, 5, 15, 16, 17, 18, 31, 64, 255, 256, 1000, 4096, 16383, 16384, 49151, 49152, 65536,
             100000, 131072, 300000, 1 << 20]
    if a.quick:
        sizes = [s for s in sizes if s <= 70000]
    stats = {"ok": 0, "mismatch": 0, "bytes": 0, "trunc_rejected": 0}
    refs = []
    try:
        lib = LibLzo()
        refs.append("liblzo2 (ctypes)")
    except OSError as ex:
        lib = None
        print(f"liblzo2 not available: {ex}")
    try:
        import lzo as pylzo  # python-lzo
        refs.append("python-lzo")
    except ImportError:
        pylzo = None
    methods = [("1", 0), ("1_11", 0), ("1_12", 0), ("1_15", 0)] + [("999", lv) for lv in range(1, 10)]
    for i in range(a.n):
        size = rng.choice(sizes) if rng.random() < 0.4 else rng.randrange(0, sizes[-1] + 1)
        data = sample(rng, size)
        if lib:
            m, lv = methods[i % len(methods)]
            if size == 0:
                m = "1"
            check_stream(f"#{i} lzo1x_{m}{lv or ''} size {size}", data, lib.compress(data, m, lv), stats, a.quick)
        if pylzo and size:
            lv = rng.choice([1, 9])
            check_stream(f"#{i} python-lzo level {lv} size {size}", data, pylzo.compress(data, lv, False), stats, a.quick)
    print(f"streams: {stats['ok']} OK, {stats['mismatch']} mismatches, {stats['bytes']} bytes decoded, "
          f"{stats['trunc_rejected']} truncations rejected; references: {', '.join(refs) or 'none'}")
    bad = stats["mismatch"]

    lzop = find_lzop(a.lzop)
    if lzop:
        from a2t import registry
        fstats = {"ok": 0, "mismatch": 0}
        with tempfile.TemporaryDirectory() as td:
            for i in range(max(a.n // 10, 8)):
                size = rng.choice([0, 1, 100, 5000, 262144, 300000, 700000]) if not a.quick else rng.choice([0, 1, 100, 5000, 70000])
                data = sample(rng, size)
                fn = os.path.join(td, f"f{i}.bin")
                with open(fn, "wb") as f:
                    f.write(data)
                mtime = rng.randrange(0, 2 ** 32)
                os.utime(fn, (mtime, mtime))
                os.chmod(fn, rng.choice([0o644, 0o600, 0o755]))
                opts = [rng.choice(["-1", "-3", "-7", "-9"])] + rng.sample(["--crc32", "--no-name", "--no-mode", "--no-time"], k=rng.randrange(0, 3))
                subprocess.run([lzop, "-q", "-f", *opts, fn], check=True)
                with open(fn + ".lzo", "rb") as f:
                    comp = f.read()
                rep = registry.convert_bytes(comp, fn + ".lzo") if hasattr(registry, "convert_bytes") else None
                ok = (rep is not None and rep.format_id == "lzop" and rep.children
                      and rep.data["payload_sha256"] == __import__("hashlib").sha256(data).hexdigest()
                      and not [w for w in rep.warnings if "mismatch" in w])
                h = rep.data["header"] if rep is not None else {}
                if ok and "--no-name" not in opts and h.get("name") != os.path.basename(fn):
                    ok = False
                if ok and "--no-time" not in opts and h.get("mtime") != mtime:
                    ok = False
                if ok and "--no-mode" not in opts and h.get("mode") != oct(os.stat(fn).st_mode):
                    ok = False
                if ok:
                    fstats["ok"] += 1
                else:
                    fstats["mismatch"] += 1
                    print(f"MISMATCH lzop file #{i} {opts} size {size}: {rep and rep.warnings} {rep and rep.errors} {h}")
        print(f"lzop files ({lzop}): {fstats['ok']} OK, {fstats['mismatch']} mismatches")
        bad += fstats["mismatch"]
    else:
        print("lzop binary not found: file-level check skipped")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
