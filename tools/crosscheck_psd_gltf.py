"""Cross-check the stdlib PSD and glTF converters against psd-tools / pygltflib (test-time only; e.g. the
/workspace/a2t-devvenv venv). Usage: /workspace/a2t-devvenv/bin/python tools/crosscheck_psd_gltf.py FILE...
Prints OK/DIFF per file; exit 1 on any difference."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from a2t.registry import convert_file  # noqa: E402

BLEND = {"normal": "NORMAL", "multiply": "MULTIPLY", "screen": "SCREEN", "pass through": "PASS_THROUGH"}


def check_psd(path):
    from psd_tools import PSDImage
    ref = PSDImage.open(path)
    d = convert_file(path).data
    h = d["header"]
    diffs = []
    if (h["width"], h["height"], h["depth"], h["channels"]) != (ref.width, ref.height, ref.depth, ref.channels):
        diffs.append(f"header {h} vs {(ref.width, ref.height, ref.depth, ref.channels)}")
    lmi = d.get("layer_and_mask_info", {})
    allL = list((lmi.get("layer_info") or {}).get("layers", []))
    for b in lmi.get("tagged_blocks") or []:  # 16/32-bit files keep layers in Lr16/Lr32
        allL += (b.get("layer_info") or {}).get("layers", [])
    mine = [L for L in allL if "divider" not in str(L.get("section") or "")]
    refl = list(ref.descendants())
    rn = sorted(x.name for x in refl)
    mn = sorted(L.get("name") for L in mine)
    if rn != mn:
        diffs.append(f"layer names {mn} vs psd-tools {rn}")
    byname = {L.get("name"): L for L in mine}
    for x in refl:
        L = byname.get(x.name)
        if not L:
            continue
        if L.get("opacity") != x.opacity:
            diffs.append(f"{x.name}: opacity {L.get('opacity')} vs {x.opacity}")
        if bool(L.get("visible")) != bool(x.visible):
            diffs.append(f"{x.name}: visible {L.get('visible')} vs {x.visible}")
        bb = (L["left"], L["top"], L["right"], L["bottom"])
        if bb == (0, 0, 0, 0) and L.get("vector_bounds"):
            vb = L["vector_bounds"]
            bb = (vb["left"], vb["top"], vb["right"], vb["bottom"])
        if not x.is_group() and bb != tuple(x.bbox) and x.bbox != (0, 0, 0, 0):
            diffs.append(f"{x.name}: bbox {bb} vs {tuple(x.bbox)}")
        if x.kind == "type":
            txt = str(x.text).replace("\r", "\n").strip()
            if txt and txt not in json.dumps(L, ensure_ascii=False, default=str).replace("\\r", "\n").replace("\\n", "\n"):
                diffs.append(f"{x.name}: text {txt!r} not found")
    return diffs


def check_gltf(path):
    from pygltflib import GLTF2
    ref = GLTF2().load(path)
    d = convert_file(path).data
    diffs = []
    for key, attr in (("nodes", "nodes"), ("meshes", "meshes"), ("materials", "materials"), ("skins", "skins"),
                      ("animations", "animations"), ("cameras", "cameras"), ("accessors", "accessors")):
        mine = d.get(key)
        n = len(mine) if isinstance(mine, list) else (mine or {}).get("count") if isinstance(mine, dict) else 0
        if n != len(getattr(ref, attr) or []):
            diffs.append(f"{key}: {n} vs pygltflib {len(getattr(ref, attr) or [])}")
    return diffs


def main(argv):
    bad = 0
    for p in argv:
        ext = p.lower().rsplit(".", 1)[-1]
        fn = check_psd if ext in ("psd", "psb") else check_gltf if ext in ("gltf", "glb") else None
        if not fn:
            continue
        try:
            diffs = fn(p)
        except Exception as ex:  # noqa: BLE001
            diffs = [f"reference/our failure: {type(ex).__name__}: {ex}"]
        bad += bool(diffs)
        print(("DIFF " if diffs else "OK   ") + os.path.basename(p))
        for x in diffs[:8]:
            print("     ", x)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
