"""Write tests/samples/tiff_jpeg12: small 12-bit JPEG-in-TIFF files made by tifffile + imagecodecs (libjpeg-turbo
3.2.x) and expected.json with the sha256 of tifffile's decoded samples (big-endian 16-bit, chunky).
Run with a python that has tifffile, imagecodecs and numpy."""
import hashlib, json, os
import numpy as np
import tifffile

D = os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "tiff_jpeg12")
os.makedirs(D, exist_ok=True)
y, x = np.mgrid[0:37, 0:53]
rng = np.random.default_rng(12)
img = (np.stack([x * 77 + y * 3, y * 110, (x ^ y) * 60, (x + y) * 40], -1) + rng.integers(0, 300, (37, 53, 4))) % 4096
img = img.astype(np.uint16)
cases = {
    "ycbcr_420_tiles.tif": (img[..., :3], dict(photometric="rgb", subsampling=(2, 2), tile=(32, 16),
                                               compressionargs={"level": 85})),
    "ycbcr_422_strips.tif": (img[..., :3], dict(photometric="rgb", subsampling=(2, 1), rowsperstrip=16,
                                                compressionargs={"level": 60})),
    "rgb_jpeg_strips.tif": (img[..., :3], dict(photometric="rgb", rowsperstrip=24,
                                               compressionargs={"level": 90, "outcolorspace": "RGB"})),
    "gray_strips.tif": (img[..., 0], dict(photometric="minisblack", rowsperstrip=10, compressionargs={"level": 75})),
    "cmyk_tiles.tif": (img, dict(photometric="separated", tile=(16, 32), compressionargs={"level": 95})),
}
exp = {}
for name, (a, kw) in cases.items():
    p = os.path.join(D, name)
    tifffile.imwrite(p, a, compression="jpeg", bitspersample=12, **kw)
    with tifffile.TiffFile(p) as t:
        ref = t.pages[0].asarray().astype(">u2")
    exp[name] = hashlib.sha256(ref.tobytes()).hexdigest()
    print(name, os.path.getsize(p), ref.shape)
json.dump(exp, open(os.path.join(D, "expected.json"), "w"), indent=1, sort_keys=True)
