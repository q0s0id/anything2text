"""Generate WebP samples for tests/test_webp.py with Pillow (libwebp)."""
import io
import os
import sys

from PIL import Image, ImageCms, ImageDraw

OUT = os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "webp")


def picture(w=48, h=32, mode="RGB"):
    im = Image.new(mode, (w, h), (255, 255, 255, 0) if mode == "RGBA" else (255, 255, 255))
    d = ImageDraw.Draw(im)
    for x in range(w):
        d.line([(x, 0), (x, h // 3)], fill=(x * 5 % 256, 255 - x * 5 % 256, 90, 255))
    d.rectangle([4, h // 2, 20, h - 3], fill=(220, 30, 30, 255))
    d.ellipse([24, h // 2 - 4, 44, h - 1], fill=(20, 20, 160, 200))
    return im


def main():
    os.makedirs(OUT, exist_ok=True)
    p = lambda n: os.path.join(OUT, n)
    picture().save(p("lossy.webp"), lossless=False, quality=80)
    picture().save(p("lossless_rgb.webp"), lossless=True)
    picture(mode="RGBA").save(p("lossless_rgba.webp"), lossless=True, exact=True)
    # palette-friendly image -> colour-indexing transform with pixel packing
    pal = Image.new("RGB", (37, 21), (0, 0, 0))
    ImageDraw.Draw(pal).rectangle([5, 5, 20, 15], fill=(255, 0, 0))
    pal.save(p("lossless_palette.webp"), lossless=True)
    # gradient noise-ish image -> predictor / colour transforms
    g = Image.new("RGB", (64, 40))
    g.putdata([((x * 7 + y * 3) % 256, (x * y) % 256, (x ^ y) * 4 % 256) for y in range(40) for x in range(64)])
    g.save(p("lossless_gradient.webp"), lossless=True, quality=100, method=6)
    import random
    rnd = random.Random(7)
    n = Image.new("RGBA", (96, 64))
    n.putdata([(min(255, x * 2 + rnd.randrange(30)), min(255, y * 3 + rnd.randrange(20)), rnd.randrange(256) if x > 60 else 40,
                255 if y < 40 else rnd.randrange(256)) for y in range(64) for x in range(96)])
    n.save(p("lossless_noise.webp"), lossless=True, quality=100, method=6, exact=True)
    frames = [picture(32, 24, "RGBA").rotate(a) for a in (0, 90, 180)]
    frames[0].save(p("anim.webp"), save_all=True, append_images=frames[1:], duration=[100, 150, 200], loop=3,
                   lossless=True, background=(10, 20, 30, 255))
    exif = Image.Exif()
    exif[0x010F] = "a2t-make"
    exif[0x0110] = "a2t-model"
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/" dc:creator="a2t"/></rdf:RDF></x:xmpmeta>'
    picture().save(p("meta.webp"), lossless=False, quality=70, exif=exif.tobytes(), icc_profile=icc, xmp=xmp)


if __name__ == "__main__":
    sys.exit(main())
