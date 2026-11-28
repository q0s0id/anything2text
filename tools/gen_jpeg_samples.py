"""Generate the JPEG pixel-decoder samples in tests/samples/jpeg with Pillow (libjpeg-turbo): baseline 4:2:0 / 4:2:2 /
4:4:4, progressive (+ optimized Huffman), grayscale, Adobe CMYK, restart markers, odd sizes (partial MCUs), a
truncated file, and JPEG-compressed TIFFs (YCbCr strips with JPEGTables, gray). A synthetic image (gradients, edges,
noise) so every coefficient band is used."""
import os
import random
import sys

from PIL import Image

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "jpeg")
os.makedirs(OUT, exist_ok=True)
rnd = random.Random(42)


def picture(w, h):
    im = Image.new("RGB", (w, h))
    im.putdata([(int(255 * x / w), int(255 * y / h), (((x // 6) ^ (y // 6)) & 1) * 180 + rnd.randint(0, 60))
                for y in range(h) for x in range(w)])
    return im


pic = picture(77, 53)
pic.save(f"{OUT}/baseline_420.jpg", quality=85)
pic.save(f"{OUT}/baseline_422_restart.jpg", quality=75, subsampling=1, restart_marker_blocks=3)
pic.save(f"{OUT}/baseline_444_q100.jpg", quality=100, subsampling=0)
pic.save(f"{OUT}/progressive_420.jpg", quality=80, progressive=True)
pic.save(f"{OUT}/progressive_optimized_444.jpg", quality=90, progressive=True, optimize=True, subsampling=0)
pic.convert("L").save(f"{OUT}/gray.jpg", quality=70)
pic.convert("L").save(f"{OUT}/gray_progressive.jpg", quality=70, progressive=True)
pic.convert("CMYK").save(f"{OUT}/cmyk_adobe.jpg", quality=80)
data = open(f"{OUT}/baseline_420.jpg", "rb").read()
open(f"{OUT}/truncated.jpg", "wb").write(data[:len(data) * 2 // 3])
pic.save(f"{OUT}/tiff_jpeg_ycbcr.tif", compression="jpeg", quality=80, tiffinfo={278: 16})
pic.convert("L").save(f"{OUT}/tiff_jpeg_gray.tif", compression="jpeg", quality=80)
print(sorted(os.listdir(OUT)))
