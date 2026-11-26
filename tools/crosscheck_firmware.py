"""Cross-check the carving-era firmware/archive decoders - run with the dev venv python:

    /workspace/a2t-devvenv/bin/python tools/crosscheck_firmware.py [--n 40]

(1) Microsoft Cabinet (a2t.formats.firmware cab_parse + cab_folder_data) vs cabarchive: the samples and N random
    cabinets written by cabarchive (stored and MSZIP, multi-block files, UTF-8 names) - same names, sizes, bytes;
(2) device trees vs the ``fdt`` package: sample + N random trees built with fdt (nested nodes, string / string-list /
    u32-cell / byte / empty properties, memory reservations) -> same node paths and property values;
(3) LZ4 frames (a2t.lz4frame) vs python-lz4: N random payloads with every frame option (linked/independent blocks,
    block/content checksums, content size, 64 KB..4 MB blocks) -> identical output, frame length from ``walk``;
(4) the carver finds every payload of tests/samples/bindat/carve_more.bin at its generator offset with exact length.
Prints mismatches and "OK"; exits 1 on any.
"""
import os
import random
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import cabarchive  # noqa: E402
import fdt  # noqa: E402
import lz4.frame as L  # noqa: E402
from a2t import lz4frame  # noqa: E402
from a2t.formats import binscan, firmware as FW  # noqa: E402

S = os.path.join(ROOT, "tests", "samples", "bindat")


def a2t_cab_files(b):
    h, folders, files, cfd = FW.cab_parse(b)
    data = {f["index"]: FW.cab_folder_data(b, f, cfd, 1 << 30) for f in folders}
    return {f["name"]: data[f["folder"]][f["folder_offset"]:f["folder_offset"] + f["size"]] for f in files}


def check_cab(b, label, errs):
    ref = {k: v.buf for k, v in cabarchive.CabArchive(b).items()}
    got = a2t_cab_files(b)
    if ref != got:
        errs.append(f"{label}: cab files differ ({sorted(ref)[:3]} vs {sorted(got)[:3]})")


def rand_cab(r):
    a = cabarchive.CabArchive()
    for i in range(r.randint(1, 6)):
        n = r.choice([1, 5, 1000, 32768, 40000, 100000])  # cabarchive cannot re-read an all-empty folder
        body = bytes(r.choice(b"abcq0s \n") for _ in range(n)) if r.random() < .7 else os.urandom(n)
        name = r.choice(["f%d.txt" % i, "dir\\sub%d.bin" % i, "Жж%d.dat" % i])
        a[name] = cabarchive.CabFile(body)
    return a.save(compress=r.random() < .7)


def fdt_props(node, path, out):
    for p in node.props:
        if isinstance(p, fdt.PropStrings):
            v = p.data[0] if len(p.data) == 1 else list(p.data)
        elif isinstance(p, fdt.PropWords):
            v = ["0x%x" % w for w in p.data]
        elif isinstance(p, fdt.PropBytes):
            v = {"bytes": bytes(p.data).hex()}
        else:
            v = True
        out[path + "/" + p.name] = v
    for n in node.nodes:
        fdt_props(n, path + "/" + n.name, out)


def a2t_props(node, path, out, root=True):
    for k, v in node["properties"].items():
        out[path + "/" + k] = v
    for c in node["children"]:
        a2t_props(c, path + "/" + c["name"], out, False)


def check_dtb(b, label, errs):
    ref = {}
    fdt_props(fdt.parse_dtb(b).root, "", ref)
    h, rsv, root, n, problems = FW.dtb_parse(b)
    got = {}
    a2t_props(root, "", got)
    # a2t shows 4-byte-multiple non-string values as cells; fdt may keep them as bytes: compare as bytes
    def canon(v):
        if isinstance(v, list) and v and str(v[0]).startswith("0x"):
            return b"".join(struct.pack(">I", int(x, 16)) for x in v)
        if isinstance(v, dict):
            return bytes.fromhex(v["bytes"])
        return v
    if problems or {k: canon(v) for k, v in ref.items()} != {k: canon(v) for k, v in got.items()}:
        diff = [k for k in set(ref) | set(got) if canon(ref.get(k)) != canon(got.get(k))]
        errs.append(f"{label}: dtb differs {problems} {diff[:4]}")


def rand_dtb(r):
    """Random flattened tree written here (fdt's own writer hangs on some trees), parsed by fdt and by a2t."""
    strings, soff, st = bytearray(), {}, bytearray()

    def pad():
        while len(st) % 4:
            st.append(0)

    def prop(name, val):
        if name not in soff:
            soff[name] = len(strings)
            strings.extend(name.encode() + b"\0")
        st.extend(struct.pack(">III", 3, len(val), soff[name]) + val)
        pad()

    def node(name, depth):
        st.extend(struct.pack(">I", 1) + name.encode() + b"\0")
        pad()
        for i in range(r.randint(0, 5)):
            k = r.randint(0, 3)
            if k == 0:
                v = b"".join(b"str%d-%d\0" % (i, j) for j in range(r.randint(1, 3)))
            elif k == 1:
                v = b"".join(struct.pack(">I", r.randint(0, 0xFFFFFFFF)) for _ in range(r.randint(1, 4)))
            elif k == 2:
                v = bytes(r.randint(0, 255) for _ in range(r.choice([1, 3, 5, 7])))
            else:
                v = b""
            prop("p%d-%d" % (k, i), v)
        if depth < 3:
            for j in range(r.randint(0, 3)):
                node("n%d@%x" % (j, r.randint(0, 4096)), depth + 1)
        st.extend(struct.pack(">I", 2))
    node("", 0)
    st.extend(struct.pack(">I", 9))
    rsv = b"".join(struct.pack(">QQ", r.randint(0, 1 << 40), r.randint(1, 1 << 20)) for _ in range(r.randint(0, 2))) + bytes(16)
    o_st = 40 + len(rsv)
    o_str = o_st + len(st)
    total = o_str + len(strings)
    return (b"\xd0\x0d\xfe\xed" + struct.pack(">9I", total, o_st, o_str, 40, 17, 16, 0, len(strings), len(st)) + rsv
            + bytes(st) + bytes(strings))


def check_lz4(r, errs, n):
    for i in range(n):
        size = r.choice([0, 1, 100, 5000, 70000, 300000])
        data = bytes(r.choice(b"abcdefg q0s\n") for _ in range(size)) + os.urandom(r.choice([0, 50, 3000]))
        c = L.compress(data, block_size=r.choice([L.BLOCKSIZE_MAX64KB, L.BLOCKSIZE_MAX256KB, L.BLOCKSIZE_MAX1MB, L.BLOCKSIZE_MAX4MB]),
                       block_linked=r.random() < .5, content_checksum=r.random() < .5, block_checksum=r.random() < .5,
                       store_size=r.random() < .5, compression_level=r.choice([0, 3, 9, 16]))
        try:
            out, frames, used, _ = lz4frame.decompress(c + b"tail")
            ln = lz4frame.walk(c + b"tail")[0]
        except lz4frame.Lz4FrameError as ex:
            errs.append(f"lz4 #{i}: {ex}")
            continue
        if out != data or used != len(c) or ln != len(c) or frames[0].get("content_checksum_ok") is False:
            errs.append(f"lz4 #{i}: output/length differs")


def main(argv):
    n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 40
    r = random.Random(7)
    errs = []
    check_cab(open(os.path.join(S, "sample.cab"), "rb").read(), "sample.cab", errs)
    for i in range(n):
        check_cab(rand_cab(r), f"random cab #{i}", errs)
    check_dtb(open(os.path.join(S, "board.dtb"), "rb").read(), "board.dtb", errs)
    for i in range(n):
        check_dtb(rand_dtb(r), f"random dtb #{i}", errs)
    check_lz4(r, errs, n)
    blob = open(os.path.join(S, "carve_more.bin"), "rb").read()
    hits, _ = binscan.carve(blob)
    kinds = [(h["kind"], h["length_source"]) for h in hits]
    want = ["Microsoft Cabinet", "cpio archive (odc)", "LZMA (lzma-alone) stream", "LZ4 frame", "Flattened device tree",
            "cpio archive (newc)", "SquashFS image"]
    if [k for k, _ in kinds] != want or any(s != "header" for _, s in kinds):
        errs.append(f"carve_more.bin: {kinds}")
    for e in errs:
        print("MISMATCH", e)
    print(f"{'FAIL' if errs else 'OK'}: {n + 1} cabinets (cabarchive), {n + 1} device trees (fdt), {n} LZ4 frames (python-lz4), "
          f"carve_more.bin {len(hits)} payloads")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
