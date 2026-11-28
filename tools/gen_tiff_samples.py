"""Generate the TIFF samples in tests/samples/tiff with Pillow (libtiff): every decoded mode / compression,
multi-page, tiled, BigTIFF header and a DNG-tagged file."""
import os
import struct
import sys

from PIL import Image, TiffImagePlugin

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "tiff")
os.makedirs(OUT, exist_ok=True)


def grad(mode, w=37, h=23):
    im = Image.new("RGBA", (w, h))
    im.putdata([((x * 7) & 255, (y * 11) & 255, (x * y) & 255, 255 - x * 3) for y in range(h) for x in range(w)])
    return im.convert(mode)


for comp in ("raw", "tiff_lzw", "tiff_adobe_deflate", "packbits"):
    grad("RGB").save(f"{OUT}/rgb_{comp}.tif", compression=comp)
grad("L").save(f"{OUT}/gray_lzw_pred.tif", compression="tiff_lzw", tiffinfo={317: 2})
grad("RGBA").save(f"{OUT}/rgba_deflate.tif", compression="tiff_adobe_deflate")
grad("P").save(f"{OUT}/palette.tif")
grad("1").save(f"{OUT}/bilevel.tif")
grad("RGB", 70, 50).save(f"{OUT}/big_lzw.tif", compression="tiff_lzw")  # Pillow writes no tiles
info = TiffImagePlugin.ImageFileDirectory_v2()
info[270] = "a2t multi-page sample"
info[305] = "gen_tiff_samples.py"
grad("RGB").save(f"{OUT}/multipage.tif", save_all=True, append_images=[grad("L", 20, 10), grad("1", 9, 9)], tiffinfo=info)
grad("RGB").save(f"{OUT}/bigtiff.tif", big_tiff=True)  # libtiff codecs ignore big_tiff
dng = TiffImagePlugin.ImageFileDirectory_v2()
dng.tagtype[50706] = 1
dng[50706] = (1, 4, 0, 0)
dng.tagtype[50708] = 2
dng[50708] = "a2t Test Camera"
dng[271] = "a2t"
dng[272] = "TestCam"
grad("RGB").save(f"{OUT}/fake.dng", format="TIFF", tiffinfo=dng)
print(sorted(os.listdir(OUT)))


# Tiled TIFFs built by hand (Pillow writes no tiles; it reads them, so the test can compare pixels).
def tiled(path, mode, w, h, tw=16, th=16, compression=1, predictor=1):
    import struct, zlib
    spp = {"L": 1, "RGB": 3}[mode]
    px = grad(mode, w, h).tobytes()
    tiles = []
    for ty in range(0, h, th):
        for tx in range(0, w, tw):
            rows = []
            for y in range(ty, ty + th):
                row = bytearray(tw * spp)  # edge tiles padded with zeros
                if y < h:
                    n = min(tw, w - tx) * spp
                    row[:n] = px[(y * w + tx) * spp:(y * w + tx) * spp + n]
                if predictor == 2:
                    for i in range(len(row) - 1, spp - 1, -1):
                        row[i] = (row[i] - row[i - spp]) & 0xFF
                rows.append(bytes(row))
            t = b"".join(rows)
            tiles.append(zlib.compress(t) if compression == 8 else t)
    out = bytearray(b"II*\0\0\0\0\0")
    offs = []
    for t in tiles:
        offs.append(len(out)); out += t
        if len(out) & 1: out += b"\0"
    bps_off = len(out); out += struct.pack("<3H", 8, 8, 8) + b"\0\0"
    to_off = len(out); out += struct.pack(f"<{len(offs)}I", *offs)
    tc_off = len(out); out += struct.pack(f"<{len(tiles)}I", *map(len, tiles))
    ent = [(256, 3, 1, w), (257, 3, 1, h),
           (258, 3, spp, bps_off if spp == 3 else 8), (259, 3, 1, compression),
           (262, 3, 1, 2 if spp == 3 else 1), (277, 3, 1, spp), (284, 3, 1, 1),
           (317, 3, 1, predictor), (322, 3, 1, tw), (323, 3, 1, th),
           (324, 4, len(offs), to_off if len(offs) > 1 else offs[0]),
           (325, 4, len(tiles), tc_off if len(tiles) > 1 else len(tiles[0]))]
    ifd = len(out)
    out[4:8] = struct.pack("<I", ifd)
    out += struct.pack("<H", len(ent))
    for tag, typ, cnt, val in ent:
        out += struct.pack("<HHI", tag, typ, cnt) + (struct.pack("<HH", val, 0) if typ == 3 and cnt == 1 else struct.pack("<I", val))
    out += b"\0\0\0\0"
    open(path, "wb").write(out)


tiled(f"{OUT}/tiled_rgb_deflate_pred.tif", "RGB", 37, 23, compression=8, predictor=2)
tiled(f"{OUT}/tiled_gray_raw.tif", "L", 40, 33)

# Deeper layouts written with tifffile (high bit depths, predictors, planar, CMYK, sub-byte) into tiff_deep/.
try:
    import numpy as np
    import tifffile
except ImportError:
    print("tifffile/numpy missing: tiff_deep samples not regenerated")
else:
    DEEP = os.path.join(OUT, "..", "tiff_deep")
    os.makedirs(DEEP, exist_ok=True)
    rnd = np.random.default_rng(7)
    yy, xx = np.mgrid[0:23, 0:37]
    u16 = ((xx * 1771 + yy * 2833) % 65536).astype("uint16")
    tifffile.imwrite(f"{DEEP}/gray16_lzw_pred.tif", u16, compression="lzw", predictor="horizontal")
    tifffile.imwrite(f"{DEEP}/rgb16_be_deflate_pred.tif", np.stack([u16, u16[::-1], u16.T[:23, :23].repeat(2, 1)[:, :37]], -1),
                     compression="zlib", predictor="horizontal", byteorder=">", photometric="rgb")
    tifffile.imwrite(f"{DEEP}/rgb_planar_lzw.tif", rnd.integers(0, 255, (3, 23, 37), dtype="uint8"),
                     photometric="rgb", planarconfig="separate", compression="lzw")
    tifffile.imwrite(f"{DEEP}/cmyk.tif", rnd.integers(0, 255, (23, 37, 4), dtype="uint8"), photometric="separated")
    tifffile.imwrite(f"{DEEP}/gray4.tif", (xx + yy).astype("uint8") % 16, photometric="minisblack", bitspersample=4)
    tifffile.imwrite(f"{DEEP}/gray2_miniswhite.tif", (xx // 3 + yy).astype("uint8") % 4, photometric="miniswhite", bitspersample=2)
    tifffile.imwrite(f"{DEEP}/float32_deflate_fpred.tif", (np.sin(xx / 5.0) * np.cos(yy / 3.0) * 1000).astype("float32"),
                     compression="zlib", predictor="floatingpoint")
    tifffile.imwrite(f"{DEEP}/int16_tiled.tif", (u16.astype("int32") - 32768).astype("int16")[:, :32].repeat(2, 0)[:32],
                     tile=(16, 16), compression="packbits")
    print(sorted(os.listdir(DEEP)))
