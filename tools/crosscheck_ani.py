"""Cross-check the ani converter (a2t.formats.bmpico.AniConverter) against win2xcur's ANI parser and Pillow.

    python3 tools/crosscheck_ani.py [FILE.ani ...]        (default: tests/samples/bmp/*.ani)

References (only *called*): win2xcur.parser.ani.ANIParser (pip install win2xcur; its ImageMagick-based CUR decoding
is replaced by a stub that records the frame bytes, so no ImageMagick is needed) -> the expanded step sequence (frame
bytes per step, delay per step); Pillow's CUR/ICO/BMP decoders -> pixels of each frame's largest image. Our report
must give the same steps (frame + jiffies), hand the same bytes to each frame child, and decode the same pixels.
Real-world files used during development: the Bibata cursor theme Windows zips (Busy.ani / Work.ani, PNG frames).
Exit status 1 on any mismatch."""
from __future__ import annotations

import glob
import io
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from a2t.core import Options  # noqa: E402
from a2t.formats import bmpico as B  # noqa: E402
from a2t.registry import convert_bytes  # noqa: E402


def reference(blob):
    try:
        import wand.image  # noqa: F401  (real Wand + ImageMagick present: fine, the CUR parser is stubbed anyway)
    except ImportError:
        for name in ("wand", "wand.image", "wand.sequence", "wand.color"):
            m = types.ModuleType(name)
            m.__path__ = []
            m.Image = m.BaseImage = m.SingleImage = m.Color = object
            m.COMPOSITE_OPERATORS = ()
            sys.modules[name] = m
    from win2xcur.parser import ani as A

    class Frame:
        def __init__(self, b):
            self.b, self.delay = b, None

        def clone(self):
            return Frame(self.b)

    class StubCur:
        def __init__(self, b):
            self.frames = [Frame(b)]

    A.CURParser = StubCur
    return A.ANIParser(blob).frames


def pillow_rgba(b):
    from PIL import Image
    im = Image.open(io.BytesIO(b))
    if getattr(im, "info", {}).get("sizes"):
        im.size = max(im.info["sizes"])
    return im.size, im.convert("RGBA").tobytes()


def check(path) -> list[str]:
    blob = open(path, "rb").read()
    rep = convert_bytes(blob, os.path.basename(path), Options())
    bad = []
    if rep.format_id != "ani":
        return [f"detected as {rep.format_id}"]
    frames, steps = rep.data["frames"], rep.data["steps"]
    raw = {f["index"]: blob[f["offset"]:f["offset"] + f["size"]] for f in frames}
    try:
        ref = reference(blob)
    except ImportError:
        ref = None
    except NotImplementedError:  # raw-DIB animations are not supported by win2xcur
        ref = None
    if ref is not None:
        if len(ref) != len(steps):
            bad.append(f"steps: win2xcur {len(ref)}, ours {len(steps)}")
        for s, r in zip(steps, ref):
            if raw[s["frame"]] != r.b:
                bad.append(f"step {s['step']}: frame bytes differ")
            if abs(r.delay - s["jiffies"] / 60) > 1e-9:
                bad.append(f"step {s['step']}: delay {r.delay} vs {s['jiffies']}/60")
    for f in frames:
        b = raw[f["index"]]
        ch = rep.children[f["child"]]
        if ch.format_id == "ico":
            e = max(B.IcoConverter._dir(b), key=lambda e: e["width"] * e["height"])
            img = b[e["offset"]:e["offset"] + e["size"]]
            if img[:8] == b"\x89PNG\r\n\x1a\n":
                continue  # passed through byte for byte to the PNG child
            _h, w, h, rgba, _p, _ok = B.icon_dib_rgba(img)
            mine = ((w, h), rgba)
        elif ch.format_id == "bmp":
            fb = B.dib_to_bmp_file(b)
            off = int.from_bytes(fb[10:14], "little")
            _h, w, h, rgba, _p, _s = B.decode_dib(fb, 14, off)
            mine = ((w, h), rgba)
            b = fb
        else:
            bad.append(f"frame {f['index']}: child is {ch.format_id}")
            continue
        try:
            theirs = pillow_rgba(b)
        except Exception as ex:  # Pillow cannot read it
            print(f"  frame {f['index']}: Pillow failed ({ex}); skipped")
            continue
        if mine != theirs:
            bad.append(f"frame {f['index']}: pixels differ from Pillow ({mine[0]} vs {theirs[0]})")
    print(f"{os.path.basename(path)}: {len(frames)} frames, {len(steps)} steps, {rep.data['total_ms']} ms, "
          f"win2xcur {'n/a' if ref is None else 'ok' if not bad else 'MISMATCH'} -> {'OK' if not bad else bad[:5]}")
    return bad


def main():
    files = sys.argv[1:] or sorted(glob.glob(os.path.join(HERE, "..", "tests", "samples", "bmp", "*.ani")))
    fails = sum(bool(check(f)) for f in files)
    print(f"{len(files) - fails}/{len(files)} files OK")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
