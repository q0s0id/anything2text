"""Generate the cpio / CAB / DTB / SquashFS / LZ4-frame / lzma-alone samples in tests/samples/bindat and the
carve_more.bin container that embeds all of them between random junk (binscan carving signatures added
2026-11-26). Stdlib only, except the LZ4 frames, which use python-lz4 when installed (dev venv) and otherwise a
built-in literal-only frame writer (still a valid LZ4 frame)."""
import io
import lzma
import os
import random
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "bindat")
R = random.Random(20261126)


def rnd(n):
    return bytes(R.randrange(256) for _ in range(n))


def png(w=3, h=2):
    def ch(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    raw = b"".join(b"\0" + b"".join(bytes([10 * x, 20 * y, 99]) for x in range(w)) for y in range(h))
    return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b"")


TEXT = ("q0s firmware sample: anything2text carving test.\n" * 40).encode()


def cpio_newc(entries, crc=False):
    """entries: (name, mode, data)"""
    out = bytearray()
    ino = 1000
    for name, mode, data in entries + [("TRAILER!!!", 0, b"")]:
        nb = name.encode() + b"\0"
        chk = sum(data) & 0xFFFFFFFF if crc and mode & 0o170000 == 0o100000 else 0
        f = [ino, mode, 1000, 1000, 1 if mode & 0o170000 != 0o040000 else 2, 1764150000, len(data), 8, 1, 0, 0, len(nb), chk]
        if name == "TRAILER!!!":
            f = [0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, len(nb), 0]
        out += (b"070702" if crc else b"070701") + b"".join(b"%08X" % v for v in f) + nb
        while len(out) % 4:
            out += b"\0"
        out += data
        while len(out) % 4:
            out += b"\0"
        ino += 1
    while len(out) % 512:
        out += b"\0"
    return bytes(out)


def cpio_odc(entries):
    out = bytearray()
    for i, (name, mode, data) in enumerate(entries + [("TRAILER!!!", 0, b"")]):
        nb = name.encode() + b"\0"
        out += b"070707" + b"%06o%06o%06o%06o%06o%06o%06o%011o%06o%011o" % (
            0o1234, 500 + i, mode, 0, 0, 1, 0, 1764150000, len(nb), len(data)) + nb + data
    return bytes(out)


ENTRIES = [("etc", 0o040755, b""), ("etc/motd", 0o100644, TEXT), ("etc/logo.png", 0o100644, png()),
           ("etc/link", 0o120777, b"motd"), ("bin/empty", 0o100755, b"")]


def cab():
    """Two folders: stored (2 files) and MSZIP (one 70000-byte file across 3 blocks + one small file)."""
    big = b"".join(b"MSZIP window test line %05d / q0s\n" % i for i in range(2000))[:70000]
    files = [("readme.txt", 0, b"Stored folder file.\r\n" * 10), ("logo.png", 0, png(4, 4)),
             ("data\\big.txt", 1, big), ("data\\tail.txt", 1, "Ünïcode tail ✓".encode())]
    f0 = b"".join(d for _, fo, d in files if fo == 0)
    f1 = b"".join(d for _, fo, d in files if fo == 1)

    def blocks_stored(b):
        return [(b[i:i + 32768], b[i:i + 32768]) for i in range(0, len(b), 32768)]

    def blocks_mszip(b):
        out, window = [], b""
        for i in range(0, len(b), 32768):
            u = b[i:i + 32768]
            co = zlib.compressobj(9, zlib.DEFLATED, -15, zdict=window) if window else zlib.compressobj(9, zlib.DEFLATED, -15)
            out.append((b"CK" + co.compress(u) + co.flush(), u))
            window = (window + u)[-32768:]
        return out
    fb = [blocks_stored(f0), blocks_mszip(f1)]
    nfiles = len(files)
    hdr_len = 36
    folders_len = 8 * 2
    coff = hdr_len + folders_len
    ftab = bytearray()
    offs = {0: 0, 1: 0}
    for name, fo, d in files:
        att = 0x20 | (0x80 if any(ord(c) > 127 for c in name) else 0)
        ftab += struct.pack("<IIHHHH", len(d), offs[fo], fo, (46 << 9) | (11 << 5) | 26, (14 << 11) | (2 << 5), att)
        ftab += name.encode("utf-8") + b"\0"
        offs[fo] += len(d)
    data_start = coff + len(ftab)
    dblob = bytearray()
    fstarts = []
    for blks in fb:
        fstarts.append(data_start + len(dblob))
        for comp, u in blks:
            dblob += struct.pack("<IHH", 0, len(comp), len(u)) + comp
    total = data_start + len(dblob)
    h = b"MSCF" + struct.pack("<IIIIIBBHHHHH", 0, total, 0, coff, 0, 3, 1, 2, nfiles, 0, 0x5132, 0)
    fol = b"".join(struct.pack("<IHH", fs, len(b), t) for fs, b, t in zip(fstarts, fb, (0, 1)))
    out = h + fol + bytes(ftab) + bytes(dblob)
    assert len(out) == total
    return out


def dtb():
    strings = bytearray()
    soff = {}

    def s(name):
        if name not in soff:
            soff[name] = len(strings)
            strings.extend(name.encode() + b"\0")
        return soff[name]
    st = bytearray()

    def pad():
        while len(st) % 4:
            st.append(0)

    def begin(name):
        st.extend(struct.pack(">I", 1) + name.encode() + b"\0")
        pad()

    def prop(name, val):
        st.extend(struct.pack(">III", 3, len(val), s(name)) + val)
        pad()

    def end():
        st.extend(struct.pack(">I", 2))
    begin("")
    prop("model", b"q0s Test Board\0")
    prop("compatible", b"q0s,test-board\0q0s,generic\0")
    prop("#address-cells", struct.pack(">I", 1))
    prop("#size-cells", struct.pack(">I", 1))
    begin("chosen")
    prop("bootargs", b"console=ttyS0,115200 root=/dev/mmcblk0p2\0")
    end()
    begin("memory@80000000")
    prop("device_type", b"memory\0")
    prop("reg", struct.pack(">II", 0x80000000, 0x10000000))
    end()
    begin("soc")
    begin("serial@1000")
    prop("compatible", b"ns16550a\0")
    prop("reg", struct.pack(">II", 0x1000, 0x100))
    prop("status", b"okay\0")
    prop("mac", bytes([0x02, 0x00, 0x5e, 0x10, 0x00]))
    prop("dma-coherent", b"")
    end()
    end()
    end()
    st.extend(struct.pack(">I", 9))
    rsv = struct.pack(">QQ", 0x9F000000, 0x100000) + bytes(16)
    off_rsv = 40
    off_struct = off_rsv + len(rsv)
    off_str = off_struct + len(st)
    total = off_str + len(strings)
    hdr = b"\xd0\x0d\xfe\xed" + struct.pack(">9I", total, off_struct, off_str, off_rsv, 17, 16, 0, len(strings), len(st))
    return hdr + rsv + bytes(st) + bytes(strings)


def squashfs():
    used = 96 + 400
    tables = rnd(400)
    sb = b"hsqs" + struct.pack("<IIIIHHHHHH", 7, 1764150000, 131072, 1, 4, 17, 0x00C0, 1, 4, 0)
    sb += struct.pack("<8Q", (96 << 16) | 32, used, 480, 0xFFFFFFFFFFFFFFFF, 96, 300, 470, 0xFFFFFFFFFFFFFFFF)
    img = sb + tables
    return img + bytes((-len(img)) % 4096)


def lz4_frames():
    payload = TEXT + png()
    try:
        import lz4.frame as L
        return L.compress(payload, block_linked=True, content_checksum=True, store_size=True), payload
    except ImportError:
        import sys
        sys.path.insert(0, os.path.join(ROOT, "src"))
        from a2t.lz4frame import xxh32
        desc = bytes([0x64, 0x40])  # version 1, independent blocks, content checksum; 64 KB blocks
        frame = b"\x04\x22\x4d\x18" + desc + bytes([(xxh32(desc) >> 8) & 0xFF])
        frame += struct.pack("<I", len(payload) | 0x80000000) + payload + struct.pack("<I", 0) + struct.pack("<I", xxh32(payload))
        return frame, payload


def main():
    os.makedirs(OUT, exist_ok=True)
    newc = cpio_newc(ENTRIES)
    samples = {"sample_newc.cpio": newc, "sample_crc.cpio": cpio_newc(ENTRIES, crc=True), "sample_odc.cpio": cpio_odc(ENTRIES),
               "sample.cab": cab(), "board.dtb": dtb(), "rootfs.squashfs": squashfs(), "sample.lz4": lz4_frames()[0]}
    for n, b in samples.items():
        open(os.path.join(OUT, n), "wb").write(b)
    xz = lzma.compress(TEXT * 3, format=lzma.FORMAT_ALONE)
    parts = [rnd(300), samples["sample.cab"], rnd(77), samples["sample_odc.cpio"], rnd(50), xz, rnd(64),
             samples["sample.lz4"], bytes(100), samples["board.dtb"], rnd(33), newc, rnd(41), samples["rootfs.squashfs"], rnd(200)]
    blob = b"".join(parts)
    open(os.path.join(OUT, "carve_more.bin"), "wb").write(blob)
    offs, p = [], 0
    for x in parts:
        offs.append(p)
        p += len(x)
    print("carve_more.bin", len(blob), "payload offsets", offs[1::2])


if __name__ == "__main__":
    main()
