"""Cross-check a2t's Unity Sprite crops (formats/unity_sprite.py) against UnityPy's Sprite.image
(SpriteHelper.get_image_from_sprite) - run with the dev venv python:

    /workspace/a2t-devvenv/bin/python tools/crosscheck_unity_sprite.py FILE...

For every Sprite whose PNG child a2t produced, the RGBA pixels must equal UnityPy's image (atlas render data,
alphaTexture merge, packing rotation, final flip). Tight-packed sprites with a tight mesh are compared only inside
the mesh (UnityPy re-renders the triangles at their vertex positions, a2t masks the texture by the UV triangles) and
reported separately; non-packed / tight-packing full-rect sprites, which UnityPy re-renders from their mesh (zeroing
fully transparent texels), are compared on pixels with alpha > 1. (The tt_mesh.assets "icon" sprite is not a valid
input: its synthetic UVs ignore its rotate-90 packing flag, so UnityPy's mesh re-render and the flag disagree.) Prints one line per sprite and "OK n" / "FAIL n"; exit status 1 on any mismatch.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import UnityPy  # noqa: E402
from a2t import imaging  # noqa: E402
from a2t.registry import convert_file  # noqa: E402

CAPTURED = {}
_orig = imaging.encode_png_rgba


def _capture(w, h, rgba, *a, **k):
    png = _orig(w, h, rgba, *a, **k)
    CAPTURED[png] = (w, h, bytes(rgba))
    return png


imaging.encode_png_rgba = _capture


def ours(path):
    """sprite name -> (w, h, rgba, image info) from a2t."""
    out = {}
    import a2t.formats.containers as C
    orig_child = C.convert_child
    pngs = {}

    def child(data, p, opts):
        if p.endswith(".sprite.png") and data in CAPTURED:
            pngs[p] = CAPTURED[data]
        return orig_child(data, p, opts)
    C.convert_child = child
    try:
        r = convert_file(path)
    finally:
        C.convert_child = orig_child

    def walk(rep):
        if rep.format_id == "unity_serialized":
            for o in rep.data.get("objects", []):
                e = o.get("extracted") or {}
                if e.get("kind") == "Sprite" and isinstance(e.get("image"), dict):
                    key = next((p for p in pngs if p.endswith(f"!/{e.get('name')}.sprite.png")), None)
                    if key:
                        out[(e.get("name"), o["path_id"])] = pngs[key] + (e["image"],)
        for c in rep.children:
            walk(c)
    walk(r)
    return out


def main(files):
    ok = bad = 0
    for f in files:
        mine = ours(f)
        env = UnityPy.load(f)
        for obj in env.objects:
            if obj.type.name != "Sprite":
                continue
            s = obj.read()
            m = mine.get((s.m_Name, obj.path_id))
            if m is None:
                print(f"{os.path.basename(f)} {s.m_Name}: not cropped by a2t")
                continue
            img = s.image.convert("RGBA")
            ref = img.tobytes()
            w, h, rgba, info = m
            if (w, h) != img.size:
                print(f"{os.path.basename(f)} {s.m_Name}: size {w}x{h} != UnityPy {img.size}")
                bad += 1
                continue
            rerender = not (info.get("settings_raw", 2) >> 1 & 1)   # UnityPy's tight-packing path: mesh re-rendered
            if "mask" in info:
                diff = sum(1 for i in range(0, len(ref), 4) if rgba[i + 3] and rgba[i:i + 4] != ref[i:i + 4])
                how = " (inside the tight mesh)"
            elif rerender:   # transparent texels come out zeroed (alpha <= 1) from UnityPy's triangle copy
                diff = sum(1 for i in range(0, len(ref), 4) if (rgba[i + 3] > 1 or ref[i + 3] > 1) and rgba[i:i + 4] != ref[i:i + 4])
                how = " (visible pixels, alpha > 1; UnityPy re-renders the full-rect mesh)"
            else:
                diff = sum(1 for i in range(0, len(ref), 4) if rgba[i:i + 4] != ref[i:i + 4])
                how = ""
            status = "identical" if not diff else f"{diff} pixels differ"
            print(f"{os.path.basename(f)} {s.m_Name}: {w}x{h} {info.get('render_data')} {status}{how}")
            if diff:
                bad += 1
            else:
                ok += 1
    print("OK" if not bad else "FAIL", ok if not bad else bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
