"""Generate small, spec-conformant media/archive samples (deterministic) with Pillow + stdlib."""
import gzip, io, math, os, struct, tarfile, wave, zipfile, bz2, lzma
from PIL import Image, ImageDraw, PngImagePlugin

OUT = os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "media")
os.makedirs(OUT, exist_ok=True)


def p(name):
    return os.path.join(OUT, name)


def picture(mode="RGBA", size=(48, 32)):
    im = Image.new(mode if mode != "P" else "RGB", size, (255, 255, 255, 0) if mode == "RGBA" else "white")
    d = ImageDraw.Draw(im)
    d.ellipse((4, 4, 28, 28), fill=(220, 30, 30, 255) if mode == "RGBA" else (220, 30, 30))
    d.rectangle((30, 6, 44, 26), fill=(20, 20, 160, 255) if mode == "RGBA" else (20, 20, 160))
    return im


info = PngImagePlugin.PngInfo()
info.add_text("Title", "a2t test image")
info.add_itxt("Description", "ünïcode text chunk", lang="en", tkey="Beschreibung")
picture("RGBA").save(p("rgba.png"), pnginfo=info, dpi=(72, 72))
picture("RGB").convert("P", palette=Image.ADAPTIVE, colors=8).save(p("palette.png"))
picture("RGB").convert("L").save(p("gray.png"))
picture("RGB").convert("1").save(p("bilevel.png"))

frames = []
for i in range(3):
    im = Image.new("P", (20, 20), 0)
    im.putpalette([255, 255, 255, 0, 0, 0, 200, 0, 0] + [0] * (253 * 3))
    ImageDraw.Draw(im).rectangle((i * 5, i * 5, i * 5 + 8, i * 5 + 8), fill=1 + (i % 2))
    frames.append(im)
frames[0].save(p("anim.gif"), save_all=True, append_images=frames[1:], duration=100, loop=0, comment=b"a2t gif")

exif = Image.Exif()
exif[0x010F] = "a2t Camera"
exif[0x0110] = "Model T"
exif[0x0132] = "2026:11:25 12:00:00"
picture("RGB").save(p("photo.jpg"), quality=85, exif=exif.tobytes(), comment=b"jpeg comment")

with wave.open(p("tone.wav"), "wb") as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(8000)
    frames = b"".join(struct.pack("<hh", int(16000 * math.sin(2 * math.pi * 440 * i / 8000) * (i / 8000)), 0) for i in range(8000))
    w.writeframes(frames)
# add a LIST/INFO chunk by hand
b = open(p("tone.wav"), "rb").read()
title = b"A2T Tone\0"
info_body = b"INFO" + b"INAM" + struct.pack("<I", len(title)) + title + (b"\0" if len(title) & 1 else b"")
lst = b"LIST" + struct.pack("<I", len(info_body)) + info_body
b = b[:4] + struct.pack("<I", len(b) - 8 + len(lst)) + b[8:] + lst
open(p("tone.wav"), "wb").write(b)

midi = open(os.path.join(OUT, "..", "midi", "format0_scale.mid"), "rb").read()
with zipfile.ZipFile(p("bundle.zip"), "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr(zipfile.ZipInfo("songs/scale.mid", (2026, 11, 25, 12, 0, 0)), midi)
    z.writestr(zipfile.ZipInfo("readme.txt", (2026, 11, 25, 12, 0, 0)), "hello from a zip\n")
    z.writestr(zipfile.ZipInfo("img/rgba.png", (2026, 11, 25, 12, 0, 0)), open(p("rgba.png"), "rb").read())
    z.comment = b"a2t zip comment"
buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as t:
    for name, data in (("dir/readme.txt", b"tar member\n"), ("dir/" + "long_" * 30 + ".mid", midi)):
        ti = tarfile.TarInfo(name); ti.size = len(data); ti.mtime = 1764072000; ti.uname = "a2t"
        t.addfile(ti, io.BytesIO(data))
tar = buf.getvalue()
open(p("bundle.tar"), "wb").write(tar)
with open(p("bundle.tar.gz"), "wb") as f:
    with gzip.GzipFile("bundle.tar", "wb", fileobj=f, mtime=1764072000) as g:
        g.write(tar)
open(p("readme.txt.bz2"), "wb").write(bz2.compress(b"bzip2 text\n" * 10))
open(p("readme.txt.xz"), "wb").write(lzma.compress(b"xz text\n" * 10))
print("ok")
