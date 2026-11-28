"""Generate the bilevel fax TIFF samples in tests/samples/tiff_fax with Pillow (libtiff): one 1-bit page (text, a
circle, stripes) written as CCITT RLE (2), T.4 1-D / 2-D / byte-aligned EOLs (3), T.6 (4), LSB-first fill order,
several strips; plus a truncated T.6 file (damaged stream -> partial decode) and a zstd (50000) RGB image (tifffile +
imagecodecs, skipped when missing)."""
import os
import sys

from PIL import Image, ImageDraw

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "tiff_fax")
os.makedirs(OUT, exist_ok=True)

im = Image.new("1", (301, 97), 1)
d = ImageDraw.Draw(im)
d.text((6, 4), "anything2text fax sample: CCITT T.4 / T.6", fill=0)
d.text((6, 20), "0123456789 ABCDEFGHIJKLMNOPQRSTUVWXYZ", fill=0)
d.ellipse((200, 30, 290, 92), outline=0, width=3)
for x in range(6, 190, 4):
    d.line((x, 40, x + 30, 92), fill=0)
d.rectangle((0, 0, 300, 96), outline=0)

im.save(f"{OUT}/fax_rle.tif", compression="tiff_ccitt")
im.save(f"{OUT}/fax_g3_1d.tif", compression="group3")
im.save(f"{OUT}/fax_g3_2d.tif", compression="group3", tiffinfo={292: 1, 278: 32})
im.save(f"{OUT}/fax_g3_2d_aligned_lsb.tif", compression="group3", tiffinfo={292: 5, 266: 2})
im.save(f"{OUT}/fax_g4.tif", compression="group4")
im.save(f"{OUT}/fax_g4_strips.tif", compression="group4", tiffinfo={278: 10})

# damaged copy: 8 zero bytes in the middle of the T.6 strip (decoded up to the damage, the rest left blank, one warning)
src = Image.open(f"{OUT}/fax_g4.tif")
off, cnt = src.tag_v2[273][0], src.tag_v2[279][0]
data = bytearray(open(f"{OUT}/fax_g4.tif", "rb").read())
data[off + cnt * 6 // 10:off + cnt * 6 // 10 + 8] = bytes(8)
open(f"{OUT}/damaged_g4.tif", "wb").write(data)

try:
    import numpy as np
    import tifffile
    yy, xx = np.mgrid[0:23, 0:37]
    tifffile.imwrite(f"{OUT}/rgb_zstd.tif", np.stack([xx * 7, yy * 11, xx * yy], -1).astype("uint8") & 255,
                     compression="zstd", photometric="rgb")
except ImportError:
    print("tifffile / imagecodecs missing: rgb_zstd.tif not regenerated")
print(sorted(os.listdir(OUT)))
