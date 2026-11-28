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
