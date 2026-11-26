#!/usr/bin/env python3
"""Write synthetic PSD/PSB samples (stdlib only) into tests/samples/psd/.

layered.psd  RGB 8-bit 64x48: resources (resolution, version info, guides, XMP, JPEG thumbnail), a group
             "Characters" holding "Hero ✓" (RLE + transparency, luni name) and a hidden multiply "Shadow"
             (zip with prediction), a text layer (TySh descriptor "Hello q0idmation"), Background (raw),
             RLE merged image.
indexed.psd  indexed 32x16 flat image with a 256-colour palette, raw merged data.
gray16.psb   PSB (version 2) grayscale 16-bit 40x20 with one zip layer, zip merged image.
"""
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "psd")


def ustr(s):
    return struct.pack(">I", len(s) + 1) + (s + "\0").encode("utf-16-be")


def key(k):
    k = k.encode("latin-1")
    return struct.pack(">I", 0) + k if len(k) == 4 else struct.pack(">I", len(k)) + k


def desc(cls, items):
    b = ustr("") + key(cls) + struct.pack(">I", len(items))
    for k, (t, v) in items:
        b += key(k) + t.encode()
        if t == "TEXT":
            b += ustr(v)
        elif t == "long":
            b += struct.pack(">i", v)
        elif t == "doub":
            b += struct.pack(">d", v)
        elif t == "bool":
            b += bytes([v])
        elif t == "enum":
            b += key(v[0]) + key(v[1])
        elif t == "Objc":
            b += v
        elif t == "UntF":
            b += v[0].encode() + struct.pack(">d", v[1])
        elif t == "tdta":
            b += struct.pack(">I", len(v)) + v
        elif t == "VlLs":
            b += struct.pack(">I", len(v)) + b"".join(x for x in v)
    return b


def packbits(row):
    out, i = bytearray(), 0
    while i < len(row):
        j = i
        while j + 1 < len(row) and row[j + 1] == row[i] and j - i < 127:
            j += 1
        if j > i:
            out += bytes([257 - (j - i + 1), row[i]])
            i = j + 1
        else:
            k = i
            while k + 1 < len(row) and row[k + 1] != row[k] and k - i < 127:
                k += 1
            out += bytes([k - i]) + row[i:k + 1]
            i = k + 1
    return bytes(out)


def rle(plane, w, h, psb=False, bpr=1):
    rb = w * bpr
    rows = [packbits(plane[y * rb:(y + 1) * rb]) for y in range(h)]
    return b"".join(struct.pack(">I" if psb else ">H", len(r)) for r in rows), b"".join(rows)


def chan(comp, plane, w, h, depth=8, psb=False):
    if comp == 0:
        return struct.pack(">H", 0) + plane
    if comp == 1:
        a, b = rle(plane, w, h, psb)
        return struct.pack(">H", 1) + a + b
    if comp == 2:
        return struct.pack(">H", 2) + zlib.compress(plane)
    if comp == 3:  # 8-bit delta per row
        buf = bytearray(plane)
        for y in range(h):
            for x in range(w - 1, 0, -1):
                buf[y * w + x] = (buf[y * w + x] - buf[y * w + x - 1]) & 0xFF
        return struct.pack(">H", 3) + zlib.compress(bytes(buf))


def tagged(k, body, psb=False, long_keys=("Lr16", "Lr32", "Layr", "lnk2")):
    if len(body) % 2:
        body += b"\0"
    return b"8BIM" + k.encode() + (struct.pack(">Q", len(body)) if psb and k in long_keys else struct.pack(">I", len(body))) + body


def layer(name, rect, chans, blend="norm", opacity=255, flags=0, extra_tags=b"", psb=False):
    """chans: list of (id, channel bytes)."""
    t, l, b, r = rect
    rec = struct.pack(">iiiiH", t, l, b, r, len(chans))
    for cid, cb in chans:
        rec += struct.pack(">h", cid) + (struct.pack(">Q", len(cb)) if psb else struct.pack(">I", len(cb)))
    rec += b"8BIM" + blend.encode() + struct.pack(">BBBB", opacity, 0, flags, 0)
    nm = name.encode("mac_roman", "replace")[:255]
    pas = bytes([len(nm)]) + nm
    pas += b"\0" * ((4 - len(pas) % 4) % 4)
    extra = struct.pack(">I", 0) + struct.pack(">I", 8) + bytes([0, 0, 255, 255, 0, 0, 255, 255]) + pas
    extra += tagged("luni", ustr(name)[:-2].replace(b"", b"") if False else struct.pack(">I", len(name)) + name.encode("utf-16-be"))
    extra += extra_tags
    rec += struct.pack(">I", len(extra)) + extra
    return rec, b"".join(cb for _, cb in chans)


def resource(rid, body, name=""):
    nm = bytes([len(name)]) + name.encode()
    if len(nm) % 2:
        nm += b"\0"
    b = b"8BIM" + struct.pack(">H", rid) + nm + struct.pack(">I", len(body)) + body
    return b + (b"\0" if len(body) % 2 else b"")


def psd(w, h, nch, depth, mode, cmdata, resources, layers, merged, psb=False, global_tags=b""):
    hdr = b"8BPS" + struct.pack(">H", 2 if psb else 1) + b"\0" * 6 + struct.pack(">HIIHH", nch, h, w, depth, mode)
    out = hdr + struct.pack(">I", len(cmdata)) + cmdata
    rs = b"".join(resources)
    out += struct.pack(">I", len(rs)) + rs
    if layers is None:
        lm = b""
    else:
        cnt, recs, datas = layers
        li = struct.pack(">h", cnt) + b"".join(recs) + b"".join(datas)
        if len(li) % 2:
            li += b"\0"
        li = (struct.pack(">Q", len(li)) if psb else struct.pack(">I", len(li))) + li
        lm = li + struct.pack(">I", 0) + global_tags
    out += (struct.pack(">Q", len(lm)) if psb else struct.pack(">I", len(lm))) + lm
    return out + merged


def layered():
    W, H = 64, 48
    res = [resource(1005, struct.pack(">IHHIHH", 72 << 16, 1, 1, 72 << 16, 1, 1)),
           resource(1057, struct.pack(">IB", 1, 1) + ustr("Adobe Photoshop") + ustr("Adobe Photoshop CS6") + struct.pack(">I", 1)),
           resource(1032, struct.pack(">IIII", 1, 576, 576, 2) + struct.pack(">iB", 32 * 32, 0) + struct.pack(">iB", 24 * 32, 1)),
           resource(1060, b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF/><xmp:CreatorTool>q0 test</xmp:CreatorTool></x:xmpmeta>'),
           resource(1024, struct.pack(">H", 2))]
    jpg = open(os.path.join(ROOT, "tests", "samples", "media", "photo.jpg"), "rb").read()
    res.append(resource(1036, struct.pack(">IIIIIIHH", 1, 16, 12, 48, 576, len(jpg), 24, 1) + jpg))
    # pixels
    bg = bytes([200]) * (W * H)
    hero_r = bytes([220 if (x - 12) ** 2 + (y - 12) ** 2 < 100 else 0 for y in range(24) for x in range(24)])
    hero_a = bytes([255 if (x - 12) ** 2 + (y - 12) ** 2 < 100 else 0 for y in range(24) for x in range(24)])
    zero = bytes(24 * 24)
    shadow = bytes([(x * 8) & 0xFF for y in range(8) for x in range(32)])
    recs, datas = [], []

    def add(rd):
        recs.append(rd[0])
        datas.append(rd[1])
    add(layer("Background", (0, 0, H, W), [(c, chan(0, bg, W, H)) for c in (0, 1, 2)]))
    add(layer("</Layer group>", (0, 0, 0, 0), [(c, struct.pack(">H", 0)) for c in (-1, 0, 1, 2)],
              extra_tags=tagged("lsct", struct.pack(">I", 3))))
    add(layer("Hero ✓", (10, 20, 34, 44), [(-1, chan(1, hero_a, 24, 24)), (0, chan(1, hero_r, 24, 24)), (1, chan(1, zero, 24, 24)), (2, chan(1, zero, 24, 24))],
              extra_tags=tagged("lyid", struct.pack(">I", 7)) + tagged("lclr", struct.pack(">HHHH", 2, 0, 0, 0))))
    add(layer("Shadow", (40, 4, 48, 36), [(-1, chan(3, bytes([128]) * 256, 32, 8)), (0, chan(3, shadow, 32, 8)), (1, chan(3, shadow, 32, 8)), (2, chan(3, shadow, 32, 8))],
              blend="mul ", opacity=128, flags=2))
    add(layer("Characters", (0, 0, 0, 0), [(c, struct.pack(">H", 0)) for c in (-1, 0, 1, 2)],
              extra_tags=tagged("lsct", struct.pack(">I", 1) + b"8BIMpass")))
    txt = desc("TxLr", [("Txt ", ("TEXT", "Hello q0idmation")), ("textGridding", ("enum", ("textGridding", "None"))),
                        ("Ornt", ("enum", ("Ornt", "Hrzn"))), ("AntA", ("enum", ("Annt", "antiAliasSharp"))),
                        ("EngineData", ("tdta", b"<< /EngineDict << /Editor << /Text (\xfe\xff" + "Hello q0idmation\r".encode("utf-16-be") + b") >> >> >>"))])
    warp = desc("warp", [("warpStyle", ("enum", ("warpStyle", "warpNone"))), ("warpValue", ("doub", 0.0))])
    tysh = struct.pack(">H6d", 1, 1, 0, 0, 1, 4, 20) + struct.pack(">HI", 50, 16) + txt + struct.pack(">HI", 1, 16) + warp + struct.pack(">4d", 0, 0, 60, 10)
    fx = struct.pack(">II", 0, 16) + desc("null", [("Scl ", ("UntF", ("#Prc", 100.0))), ("masterFXSwitch", ("bool", 1)),
                                                     ("DrSh", ("Objc", desc("DrSh", [("enab", ("bool", 1)), ("Dstn", ("UntF", ("#Pxl", 5.0)))])))])
    tw = 60
    add(layer("Hello q0idmation", (4, 2, 14, 2 + tw), [(c, chan(2, bytes([30]) * (10 * tw), tw, 10)) for c in (-1, 0, 1, 2)],
              extra_tags=tagged("TySh", tysh) + tagged("lfx2", fx)))
    # merged = background (simple composite approximation; flat 200 grey + red hero circle)
    rp = bytearray(bg)
    gp = bytearray(bg)
    for y in range(24):
        for x in range(24):
            if hero_a[y * 24 + x]:
                rp[(10 + y) * W + 20 + x], gp[(10 + y) * W + 20 + x] = 220, 0
    planes = [bytes(rp), bytes(gp), bytes(gp)]
    counts, rows = b"", b""
    for p in planes:
        a, b = rle(p, W, H)
        counts += a
        rows += b
    merged = struct.pack(">H", 1) + counts + rows
    return psd(W, H, 3, 8, 3, b"", res, (len(recs), recs, datas), merged), planes


def indexed():
    W, H = 32, 16
    pal = bytes(range(256)) + bytes(255 - i for i in range(256)) + bytes([128]) * 256
    idx = bytes((x * 8) & 0xFF for y in range(H) for x in range(W))
    return psd(W, H, 1, 8, 2, pal, [resource(1046, struct.pack(">H", 256))], None, struct.pack(">H", 0) + idx)


def gray16():
    W, H = 40, 20
    plane = b"".join(struct.pack(">H", (x * 1600) & 0xFFFF) for y in range(H) for x in range(W))
    alpha = b"\xff\xff" * (W * H)
    recs = [layer("Gradient 16", (0, 0, H, W), [(-1, struct.pack(">H", 2) + zlib.compress(alpha)), (0, struct.pack(">H", 2) + zlib.compress(plane))], psb=True)]
    return psd(W, H, 1, 16, 1, b"", [], (1, [recs[0][0]], [recs[0][1]]), struct.pack(">H", 2) + zlib.compress(plane), psb=True)


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    open(os.path.join(OUT, "layered.psd"), "wb").write(layered()[0])
    open(os.path.join(OUT, "indexed.psd"), "wb").write(indexed())
    open(os.path.join(OUT, "gray16.psb"), "wb").write(gray16())
    print("wrote", sorted(os.listdir(OUT)))
