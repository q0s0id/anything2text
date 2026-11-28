"""Build the CHM + LZX cabinet test samples (tests/samples/chm/) with the in-repo LZX test encoder
(tools/lzx_encode.py). Every sample is verified with chmlib / cabextract by tools/crosscheck_chm.py and
tools/crosscheck_lzx.py when those tools are available.

  python tools/gen_chm_samples.py"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lzx_encode as E  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tests", "samples", "chm")
GUID_DIR = bytes.fromhex("6a92025d2e21d0119da300a0c922e6ec")
GUID_LZX = "{7FC28940-9D31-11D0-9B27-00A0C91E9C7C}"


def encint(v):
    out = [v & 0x7F]
    v >>= 7
    while v:
        out.append(0x80 | (v & 0x7F))
        v >>= 7
    return bytes(reversed(out))


def pages():
    para = ("anything2text CHM sample paragraph: the quick brown fox jumps over the lazy dog, "
            "page {n}, line {i}. Lossless conversion keeps every detail.\n")
    big = "".join(f"<p>{para.format(n=2, i=i)}</p>\n" for i in range(900))
    return {
        "/index.html": (b"<html><head><title>Welcome to q0s Help</title></head><body><h1>Welcome</h1>"
                        b"<p>Start page of the <b>anything2text</b> CHM sample.</p><a href=\"page2.html\">next</a>"
                        b"</body></html>"),
        "/page2.html": (f"<html><head><title>Long Page</title></head><body><h1>Long page</h1>{big}</body></html>").encode(),
        "/sub/page3.htm": ("<html><head><title>Unicode \u00e9t\u00e9</title><meta charset=\"utf-8\"></head><body>"
                           "<h2>Third page</h2><p>Caf\u00e9 \u2014 \u043f\u0440\u0438\u0432\u0435\u0442</p></body></html>").encode(),
        "/style.css": b"body { font-family: sans-serif; }\n",
        "/toc.hhc": (b"<!DOCTYPE HTML PUBLIC \"-//IETF//DTD HTML//EN\">\n<HTML><BODY>\n"
                     b"<OBJECT type=\"text/site properties\"><param name=\"Window Styles\" value=\"0x800025\"></OBJECT>\n<UL>\n"
                     b"<LI> <OBJECT type=\"text/sitemap\"><param name=\"Name\" value=\"Welcome\"><param name=\"Local\" value=\"index.html\"></OBJECT>\n"
                     b"<UL>\n<LI> <OBJECT type=\"text/sitemap\"><param name=\"Name\" value=\"Third page\"><param name=\"Local\" value=\"sub/page3.htm\"></OBJECT>\n</UL>\n"
                     b"<LI> <OBJECT type=\"text/sitemap\"><param name=\"Name\" value=\"Long page\"><param name=\"Local\" value=\"page2.html#top\"></OBJECT>\n"
                     b"</UL>\n</BODY></HTML>\n"),
        "/index.hhk": (b"<HTML><BODY><UL>\n"
                       b"<LI> <OBJECT type=\"text/sitemap\"><param name=\"Name\" value=\"fox\"><param name=\"Local\" value=\"page2.html\"></OBJECT>\n"
                       b"<LI> <OBJECT type=\"text/sitemap\"><param name=\"Name\" value=\"welcome\"><param name=\"Name\" value=\"Welcome\"><param name=\"Local\" value=\"index.html\"></OBJECT>\n"
                       b"</UL></BODY></HTML>\n"),
    }


def system():
    def ent(code, v):
        return struct.pack("<HH", code, len(v)) + v
    lcid = struct.pack("<IIIIIQ", 0x409, 0, 1, 1, 0, 0)
    return struct.pack("<I", 3) + b"".join([
        ent(9, b"a2t gen_chm_samples 1.0\0"), ent(4, lcid), ent(0, b"toc.hhc\0"), ent(1, b"index.hhk\0"),
        ent(2, b"index.html\0"), ent(3, b"q0s Sample Help\0"), ent(6, b"sample\0"), ent(16, b"Tahoma,8,0\0"),
        ent(10, struct.pack("<Q", 0x01DB000000000000))])


def topic_tables():
    strings = bytearray(b"\0")
    urlstr = bytearray(b"\0")
    urltbl = bytearray()
    tops = bytearray()
    for i, (title, local) in enumerate([("Welcome to q0s Help", "index.html"), ("Long Page", "page2.html"),
                                        ("Unicode \u00e9t\u00e9", "sub/page3.htm")]):
        so = len(strings)
        strings += title.encode("cp1252") + b"\0"
        uo = len(urlstr)
        urlstr += struct.pack("<II", 0, 0) + local.encode() + b"\0"
        to = len(urltbl)
        urltbl += struct.pack("<III", 0x1000 + i, i, uo)
        tops += struct.pack("<IiIHH", 0, so, to, 1, 0)
    return {"/#STRINGS": bytes(strings), "/#URLSTR": bytes(urlstr), "/#URLTBL": bytes(urltbl), "/#TOPICS": bytes(tops)}


def build(version=3, chunk_size=0x200, reset_frames=2, window_bits=16, ri_field=None):
    s1files = dict(pages())
    s1files.update(topic_tables())
    s1 = bytearray()
    s1ent = {}
    for name in sorted(s1files):
        s1ent[name] = (len(s1), len(s1files[name]))
        s1 += s1files[name]
    # compilers (HHA, halibut) encode the last frame in full; chmlib needs that (it always decodes 32 KiB frames)
    padded = bytes(s1) + bytes(-len(s1) % E.FRAME)
    comp, resets, frames = E.encode(padded, window_bits, block_size=E.FRAME * reset_frames, kinds=("verbatim", "aligned"),
                                    reset_interval=reset_frames)
    nframes = (len(s1) + E.FRAME - 1) // E.FRAME
    starts = [0] + frames  # input offset of every frame
    rt = struct.pack("<IIIIQQQ", 2, nframes, 8, 0x28, len(s1), len(comp), E.FRAME) + \
        b"".join(struct.pack("<Q", x) for x in starts[:nframes])
    ctl = struct.pack("<I4sIIIII", 6, b"LZXC", 2, ri_field or reset_frames, (1 << window_bits) // E.FRAME, 1, 0)
    names = ["Uncompressed", "MSCompressed"]
    nl = struct.pack("<HH", 0, len(names)) + b"".join(struct.pack("<H", len(n)) + n.encode("utf-16-le") + b"\0\0" for n in names)
    nl = struct.pack("<H", len(nl) // 2) + nl[2:]
    sec0 = {
        "/#SYSTEM": system(),
        "::DataSpace/NameList": nl,
        "::DataSpace/Storage/MSCompressed/ControlData": ctl,
        "::DataSpace/Storage/MSCompressed/SpanInfo": struct.pack("<Q", len(s1)),
        "::DataSpace/Storage/MSCompressed/Transform/List": GUID_LZX.encode("utf-16-le"),
        "::DataSpace/Storage/MSCompressed/Transform/" + GUID_LZX + "/InstanceData/ResetTable": rt,
        "::DataSpace/Storage/MSCompressed/Content": comp,
    }
    blob0 = bytearray()
    ents = []
    for name, b in sec0.items():
        ents.append((name, 0, len(blob0), len(b)))
        blob0 += b
    for name, (o, ln) in s1ent.items():
        ents.append((name, 1, o, ln))
    ents.append(("/", 0, 0, 0))
    ents.append(("/sub/", 0, 0, 0))
    ents.sort(key=lambda e: e[0].lower())
    # PMGL chunks
    chunks = []
    cur = bytearray()
    for name, sec, off, ln in ents:
        nb = name.encode()
        rec = encint(len(nb)) + nb + encint(sec) + encint(off) + encint(ln)
        if 0x14 + len(cur) + len(rec) > chunk_size:
            chunks.append(cur)
            cur = bytearray()
        cur += rec
    chunks.append(cur)
    dirdata = bytearray()
    firsts = []
    for i, c in enumerate(chunks):
        n = 0
        ln, = c[:1]
        firsts.append(bytes(c[1:1 + ln]))  # names here are < 128 bytes: 1-byte ENCINT
        free = chunk_size - 0x14 - len(c)
        dirdata += b"PMGL" + struct.pack("<IIii", free, 0, i - 1, i + 1 if i + 1 < len(chunks) else -1) + c + bytes(free)
    nchunks, root, depth = len(chunks), -1, 1
    if len(chunks) > 1:  # chmlib only searches the first listing chunk unless an index chunk exists
        idx = b"".join(encint(len(f)) + f + encint(i) for i, f in enumerate(firsts))
        free = chunk_size - 8 - len(idx)
        dirdata += b"PMGI" + struct.pack("<I", free) + idx + bytes(free)
        root, depth, nchunks = len(chunks), 2, len(chunks) + 1
    itsp = b"ITSP" + struct.pack("<IIIIIiiiiiII", 1, 0x54, 10, chunk_size, 2, depth, root, 0, len(chunks) - 1, -1, nchunks, 0x409)
    itsp += GUID_DIR + struct.pack("<Iiii", 0x54, -1, -1, -1)
    assert len(itsp) == 0x54
    hlen = 0x60 if version == 3 else 0x58
    hs0_off = hlen + 0x20
    dir_off = hs0_off + 0x18
    dir_len = len(itsp) + len(dirdata)
    content_off = dir_off + dir_len
    total = content_off + len(blob0)
    hdr = b"ITSF" + struct.pack("<IIII", version, hlen, 1, 0x12345678) + struct.pack("<I", 0x409)
    hdr += bytes.fromhex("10fd017caa7bd0119e0c00a0c922e6ec") + bytes.fromhex("11fd017caa7bd0119e0c00a0c922e6ec")
    hdr += struct.pack("<QQQQ", hs0_off, 0x18, dir_off, dir_len)
    if version == 3:
        hdr += struct.pack("<Q", content_off)
    assert len(hdr) == hlen
    hdr += bytes(0x20)  # gap before header section 0 (keeps offsets non-trivial)
    hs0 = struct.pack("<IIQII", 0x1FE, 0, total, 0, 0)
    out = hdr + hs0 + itsp + dirdata + blob0
    assert len(out) == total
    return bytes(out), s1files


def main():
    os.makedirs(OUT, exist_ok=True)
    d, _ = build(3)
    open(os.path.join(OUT, "sample.chm"), "wb").write(d)
    # 128 KiB window + reset interval 128 KiB: libmspack reads that as a reset every 4 frames, chmlib as every
    # 2 (interval / (window / 2) * cache); the stream resets every 2 so a2t's fallback reading is exercised
    d, _ = build(2, chunk_size=0x1000, reset_frames=2, window_bits=17, ri_field=4)
    open(os.path.join(OUT, "sample_v2.chm"), "wb").write(d)
    text = b"".join(f"LZX cabinet sample line {i}: anything2text keeps every byte.\n".encode() for i in range(1500))
    x86 = bytes([0xE8, 0x10, 0, 0, 0, 0x90, 0xC3]) * 3000
    cab = E.cab([("readme.txt", text), ("code.bin", x86), ("small.txt", b"hello LZX\n")], window_bits=17,
                kinds=("verbatim", "aligned", "uncompressed"), block_size=40000, e8_size=1 << 20)
    open(os.path.join(OUT, "sample_lzx.cab"), "wb").write(cab)
    for f in sorted(os.listdir(OUT)):
        print(f, os.path.getsize(os.path.join(OUT, f)))


if __name__ == "__main__":
    main()
