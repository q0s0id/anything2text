import json
import os
import struct

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "psd")


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def test_layered_psd_layers_groups_text_resources():
    rep = conv("layered.psd")
    assert rep.format_id == "psd" and not rep.errors and not rep.unparsed
    s = rep.summary
    assert (s["size"], s["color_mode"], s["layers"], s["groups"], s["text_layers"]) == ("64x48", "rgb", 5, 1, 1)
    assert s["text"] == ["Hello q0idmation"] and s["writer"] == "Adobe Photoshop"
    layers = {L["name"]: L for L in rep.data["layer_and_mask_info"]["layer_info"]["layers"]}
    hero, shadow = layers["Hero ✓"], layers["Shadow"]
    assert hero["group_path"] == "Characters" and hero["layer_id"] == 7 and hero["pascal_name"] == "Hero ?"
    assert [c["compression"] for c in hero["channel_data"]] == ["rle (packbits)"] * 4
    assert hero["pixels"]["top_colors"][0]["rgba"] == "#DC0000FF"
    assert shadow["visible"] is False and shadow["blend_mode"] == "multiply" and shadow["opacity"] == 128
    assert shadow["channel_data"][1]["compression"] == "zip with prediction"
    assert shadow["pixels"]["top_colors"][0]["rgba"].endswith("80")  # alpha 128 decoded through the prediction filter
    text = layers["Hello q0idmation"]
    tysh = next(b for b in text["tagged_blocks"] if b["key"] == "TySh")
    assert tysh["decoded"]["text"]["Txt "] == "Hello q0idmation"
    assert tysh["decoded"]["text"]["EngineData"]["strings"] == ["Hello q0idmation\r"]
    fx = next(b for b in text["tagged_blocks"] if b["key"] == "lfx2")["decoded"]["effects"]
    assert fx["DrSh"]["Dstn"] == {"unit": "#Pxl", "value": 5.0}
    res = {e["id"]: e for e in rep.data["image_resources"]}
    assert res[1005]["decoded"]["h_res"] == 72.0
    assert [g["position_px"] for g in res[1032]["decoded"]["guides"]] == [32.0, 24.0]
    assert rep.children and rep.children[0].format_id == "jpeg"
    assert rep.data["merged_image"]["pixels"]["top_colors"][0]["rgba"] == "#C8C8C8FF"
    md = render(rep, Options(blob_mode="summary"))
    assert "Hello q0idmation" in md and "▸ Characters" in md and "Hero ✓" in md and "Merged image preview" in md
    json.dumps(rep.to_json(Options()))


def test_indexed_and_psb16():
    rep = conv("indexed.psd")
    assert rep.summary["color_mode"] == "indexed" and len(rep.data["color_mode_data"]["palette"]) == 256
    assert rep.data["merged_image"]["compression"] == "raw" and rep.data["merged_image"]["pixels"]
    rep = conv("gray16.psb")
    assert rep.summary["kind"].startswith("PSB") and rep.summary["depth"] == 16 and rep.summary["layers"] == 1
    L = rep.data["layer_and_mask_info"]["layer_info"]["layers"][0]
    assert L["name"] == "Gradient 16" and L["pixels"]["ascii_preview"]
    assert not rep.errors and not rep.unparsed


def test_matches_pillow():
    Image = pytest.importorskip("PIL.Image")
    for name in ("layered.psd", "indexed.psd"):
        p = os.path.join(D, name)
        im = Image.open(p)
        rep = conv(name)
        ours = [L for L in (rep.data["layer_and_mask_info"].get("layer_info") or {}).get("layers", [])]
        pil = getattr(im, "layers", []) or []
        assert len(pil) == len(ours)
        for (nm, mode, bbox, tiles), L in zip(pil, ours):
            assert nm == L["pascal_name"]
            assert bbox == (L["left"], L["top"], L["right"], L["bottom"])
            # Pillow's per-channel tile offsets (it skips empty channels) == ours
            ours_off = [c["offset"] + 2 + (2 * L["height"] if c["compression"].startswith("rle") else 0)
                        for c in L["channel_data"] if c.get("length")]
            assert [t.offset for t in tiles] == ours_off[:len(tiles)]
        assert im.size == tuple(map(int, rep.summary["size"].split("x")))
    im = Image.open(os.path.join(D, "layered.psd"))
    rgb = im.convert("RGB")
    assert rgb.getpixel((30, 20)) == (220, 0, 0) and rgb.getpixel((0, 0)) == (200, 200, 200)


def test_damaged_psd_keeps_partial_result():
    data = open(os.path.join(D, "layered.psd"), "rb").read()
    for cut in (30, 200, 1900, 2600, 5000, len(data) - 10):
        rep = convert_bytes(data[:cut], "x.psd")
        assert rep.format_id == "psd", cut
        render(rep, Options(blob_mode="summary"))
    # huge declared layer count / channel lengths / descriptor counts stay bounded
    bad = bytearray(data)
    i = data.index(b"Background") - 60
    lc = data.index(struct.pack(">h", 6), 1850)
    bad[lc:lc + 2] = struct.pack(">h", 32767)
    rep = convert_bytes(bytes(bad), "x.psd")
    assert rep.format_id == "psd" and rep.errors
    bad = bytearray(data)
    j = data.index(b"TxLr") + 4
    bad[j:j + 4] = b"\x7f\xff\xff\xff"
    rep = convert_bytes(bytes(bad), "x.psd")
    assert rep.format_id == "psd"
    tb = next(b for L in rep.data["layer_and_mask_info"]["layer_info"]["layers"] for b in L["tagged_blocks"] if b["key"] == "TySh")
    assert "problem" in tb and tb["raw"]
