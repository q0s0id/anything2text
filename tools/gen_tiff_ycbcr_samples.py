"""Write tests/samples/tiff_ycbcr: small packed-YCbCr TIFFs (photometric 6, not JPEG) from crosscheck_tiff_ycbcr's
generator, and expected.json with the sha256 of the system libtiff's TIFFReadRGBAImageOriented RGB output."""
import hashlib, json, os, random, sys
sys.path.insert(0, os.path.dirname(__file__))
sys.argv = sys.argv[:1]
import crosscheck_tiff_ycbcr as C

D = os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "tiff_ycbcr")
os.makedirs(D, exist_ok=True)
want = {"sub22_strips_deflate": ((2, 2), False, 8), "sub21_tiles": ((2, 1), True, 1), "sub11_strips": ((1, 1), False, 1),
        "sub42_tiles_deflate": ((4, 2), True, 8), "sub41_strips": ((4, 1), False, 1)}
exp, rnd = {}, random.Random(2026)
while len(exp) < len(want):
    data, info = C.make(rnd)
    w, h, sub, tiles, comp, coefs, rbw = info
    for name, (s, t, c) in want.items():
        if name + ".tif" not in exp and (sub, tiles, comp) == (s, t, c) and w * h >= 300 and (coefs or rbw):
            open(os.path.join(D, name + ".tif"), "wb").write(data)
            exp[name + ".tif"] = [w, h, hashlib.sha256(C.libtiff_rgb(data, w, h)).hexdigest()]
            print(name, info)
json.dump(exp, open(os.path.join(D, "expected.json"), "w"), indent=1, sort_keys=True)
