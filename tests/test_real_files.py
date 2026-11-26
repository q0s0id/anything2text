"""Regression tests on small real-world third-party files (tests/samples/real, see NOTICE there).
Expected values were cross-checked against psd-tools / pygltflib / openpyxl / pdftotext (2026-11-26)."""
import json
import os

from conftest import SAMPLES
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "real")


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def _layers(rep):
    lmi = rep.data["layer_and_mask_info"]
    out = list((lmi.get("layer_info") or {}).get("layers", []))
    for b in lmi.get("tagged_blocks") or []:
        out += (b.get("layer_info") or {}).get("layers", [])
    return out


def _page_text(rep, n=0):
    return rep.data["pages"][n]["text"]


def test_pdf_type3_code_named_glyphs_and_em():
    # Type3 font, Differences /C41 /C2c ... (names spell the hex code), Tf 0.24 with FontMatrix [1 0 0 1 0 0]
    rep = conv("issue9655_reduced.pdf")
    assert _page_text(rep) == "Property Insurance"  # pdftotext agrees; was U+FFFD garbage, then "P ro p e rty"
    assert not rep.errors


def test_pdf_widget_value_without_appearance():
    rep = conv("annotation-tx.pdf")
    an = rep.data["pages"][0]["annotations"]
    w = [a for a in an if a["subtype"] == "Widget"]
    assert w and w[0]["field"] == "Text2" and w[0]["value"] == "tx annotation"


def test_psd_shape_layers_vector_bounds_match_psd_tools():
    rep = conv("vector-mask.psd")
    L = {x["name"]: x for x in _layers(rep)}
    assert (L["Shape 1"]["left"], L["Shape 1"]["right"]) == (0, 0)  # empty pixel rect
    assert L["Shape 1"]["vector_bounds"] == {"left": 12, "top": 42, "right": 53, "bottom": 83}
    assert L["Shape 2"]["vector_bounds"] == {"left": -1, "top": 68, "right": 93, "bottom": 139}


def test_psd_16bit_layers_live_in_lr16():
    rep = conv("16bit5x5.psd")
    assert rep.summary["depth"] == 16 and rep.summary["layers"] == 3
    assert [x["name"] for x in _layers(rep)] == ["Background", "Background copy", "Background copy 2"]


def test_gltf_real_morph_and_skin():
    rep = conv("AnimatedMorphCube.glb")
    m = rep.data["meshes"][0]
    assert m["weights"] == [0.0, 0.0] and len(m["primitives"][0]["morph_targets"]) == 2
    assert rep.summary["vertices"] == 24 and rep.summary["triangles"] == 12 and rep.summary["animations"] == 1
    rep = conv("SimpleSkin.gltf")
    assert rep.summary["skins"] == 1 and rep.summary["nodes"] == 3 and not rep.errors


def test_aseprite_real_layers_tags():
    rep = conv("layers_and_tags.aseprite")
    s = rep.summary
    assert (s["canvas"], s["frames"], s["duration_ms"], s["layers"]) == ("16x16", 4, 400, 6)
    assert sorted(s["tags"]) == ["T1", "T2", "T3"]


def test_blend_250_gzip_default_scene():
    rep = conv("BlenderDefault_250_Compressed.blend")
    s = rep.summary
    assert s["version"] == "2.52" and s["datablocks"]["Screen"] == 7 and "SN" not in s["datablocks"]
    cam = [o for o in rep.data["objects"] if o["name"] == "Camera"][0]
    assert [round(v, 3) for v in cam["location"]] == [7.481, -6.508, 5.344]
    cube = [m for m in rep.data["meshes"] if m["name"] == "Cube"][0]
    assert (cube["vertices"], cube["edges"]) == (8, 12)


def test_xlsx_real_shared_formulas_match_openpyxl():
    rep = conv("poi-shared_formulas.xlsx")
    cells = {c["ref"]: c for c in rep.data["document"]["sheets"][0]["cells"]}
    assert cells["A2"]["formula"] == "B2" and cells["A4"]["formula"] == "B4"
    assert cells["A4"]["formula_shared_from"] == "A2" and cells["A4"]["value"] == "Header"


def test_real_samples_render_markdown():
    for f in sorted(os.listdir(D)):
        if f == "NOTICE":
            continue
        rep = conv(f)
        md = render(rep)
        assert md and len(md) > 100, f
        json.dumps(rep.to_dict() if hasattr(rep, "to_dict") else rep.data, default=str)


def test_blend_5x_zstd_seekable_layered_actions():
    """glTF-Blender-IO scenes saved by Blender 5.x: zstd (3 frames + seek table), layered actions."""
    rep = conv("00_extras_action.blend")
    c = rep.data["compression"]
    assert c["type"] == "zstd" and c["frames"] == 3 and c["seek_table"]["frames"] == 3
    assert rep.summary["version"].startswith("5.") and not rep.warnings and not rep.errors
    cam = [a for a in rep.data["actions"] if a["name"] == "CameraAction"][0]
    assert [s["identifier"] for s in cam["slots"]] == ["OBCamera", "CACamera"]
    assert cam["fcurve_count"] == 4 and cam["legacy_fcurve_count"] == 2
    assert {(f["slot"], f["rna_path"]) for f in cam["fcurves"]} >= {("CACamera", "lens"), ("OBCamera", '["prop_camera"]')}
    rep = conv("34_animation_pointer_action.blend")
    cube = [a for a in rep.data["actions"] if a["name"] == "CubeAction"][0]
    bag = [b for b in cube["channelbags"] if b["slot"] == "OBCube"][0]
    assert [f["rna_path"] for f in bag["fcurves"]][:3] == ["location"] * 3
    assert cube["layers"][0]["strips"][0]["type"] == "keyframe"
