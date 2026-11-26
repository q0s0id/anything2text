"""XFL (Flash CS5+/Animate) DOM → structured model.

Every XML element and attribute is carried over (typed); well-known wrapper
elements are flattened so the result reads like the document model:
  DOMDocument → timelines[] → layers[] → frames[] → elements[] …
Shape edge strings are decoded into path commands (twips and pixels).
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET

# wrapper element -> its children become a list under this key
LIST_WRAPPERS = {
    "timelines", "layers", "frames", "elements", "members", "fills", "strokes", "edges", "textRuns", "filters",
    "symbols", "media", "folders", "fonts", "swatchLists", "extendedSwatchLists", "swatches", "publishHistory",
    "persistentData", "morphSegments", "morphHintsList", "classDefinitions", "swcCache", "scripts", "tweens",
    "SoundEnvelope", "names", "PropertyContainer", "breakpoints", "audioLayers", "labels",
}
# wrapper element -> its single child becomes a value under this key
SINGLE_WRAPPERS = {"matrix", "transformationPoint", "color", "fill", "stroke", "textAttrs", "timeline",
                   "motionObjectXML", "customIcon", "Settings", "centerPoint3D", "metadata"}
TEXT_ELEMENTS = {"characters", "script", "parametersAsXML", "dataBindingXML", "classProperties", "persistentData_text"}


def typed(v: str):
    if v == "true":
        return True
    if v == "false":
        return False
    if re.fullmatch(r"-?\d{1,18}", v):
        return int(v)
    if re.fullmatch(r"-?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", v):
        try:
            return float(v)
        except ValueError:
            return v
    return v


def local(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def num(v, default=0, kind=int):
    """Attribute value as int/float; ``default`` for anything a hostile file can put there instead
    ('', 'abc', NaN, inf, nested objects)."""
    try:
        return kind(v)
    except (TypeError, ValueError, OverflowError):
        return default


# element nesting kept as objects; deeper subtrees stay as their XML text (hostile files nest thousands deep)
MAX_ELEMENT_DEPTH = 128
_depth_hits = [0]


def depth_hits() -> int:
    """Number of subtrees el_to_obj kept as raw XML since the last call (and reset)."""
    n, _depth_hits[0] = _depth_hits[0], 0
    return n


def _xml_text(root: ET.Element) -> str:
    """Iterative serialisation of a subtree (ET.tostring recurses and fails on very deep trees)."""
    from xml.sax.saxutils import escape, quoteattr
    out: list[str] = []
    stack: list = [(root, False)]
    while stack:
        el, closing = stack.pop()
        if closing:
            out.append(f"</{local(el.tag)}>")
            if el.tail and el is not root:
                out.append(escape(el.tail))
            continue
        attrs = "".join(f" {local(k)}={quoteattr(v)}" for k, v in el.attrib.items())
        out.append(f"<{local(el.tag)}{attrs}>")
        if el.text:
            out.append(escape(el.text))
        stack.append((el, True))
        stack.extend((c, False) for c in reversed(list(el)))
    return "".join(out)


def el_to_obj(el: ET.Element, _depth: int = 0) -> dict:
    tag = local(el.tag)
    if _depth >= MAX_ELEMENT_DEPTH:
        _depth_hits[0] += 1
        return {"type": tag, "depth_limit": MAX_ELEMENT_DEPTH, "raw_xml": _xml_text(el)}
    o: dict = {"type": tag}
    for k, v in el.attrib.items():
        o[local(k)] = typed(v)
    text = (el.text or "")
    kids = list(el)
    if text.strip() and not kids:
        o["text"] = text
    for c in kids:
        ct = local(c.tag)
        if ct in TEXT_ELEMENTS and not list(c):
            o[ct] = c.text or ""
            continue
        if ct == "Actionscript":
            s = c.find("{*}script")
            if s is None:
                s = c.find("script")
            o.setdefault("actionscript", []).append({**{local(k): typed(v) for k, v in c.attrib.items()},
                                                     "script": (s.text or "") if s is not None else ""})
            continue
        if ct in LIST_WRAPPERS:
            o[ct] = [el_to_obj(g, _depth + 1) for g in c] if list(c) or not c.attrib else el_to_obj(c, _depth + 1)
            if c.attrib and list(c):
                o[ct + "_attributes"] = {local(k): typed(v) for k, v in c.attrib.items()}
            continue
        if ct in SINGLE_WRAPPERS:
            gs = list(c)
            if len(gs) == 1 and not c.attrib:
                o[ct] = el_to_obj(gs[0], _depth + 1)
            else:
                o[ct] = el_to_obj(c, _depth + 1)
            continue
        o.setdefault("children", []).append(el_to_obj(c, _depth + 1))
        if c.tail and c.tail.strip():
            o.setdefault("tails", []).append(c.tail)
    enrich(o)
    return o


# ---------------------------------------------------------------- enrichment

def parse_number(tok: str) -> float:
    if tok.startswith("#"):
        h = tok[1:]
        whole, _, frac = h.partition(".")
        v = int(whole or "0", 16)
        if v & 0x800000 and len(whole) >= 6:
            v -= 0x1000000
        return v + (int(frac, 16) / 16 ** len(frac) if frac else 0)
    return float(tok)


_EDGE_TOKEN = re.compile(r"[!|/\[\]]|S\d+|#[0-9A-Fa-f]+(?:\.[0-9A-Fa-f]+)?|-?\d+(?:\.\d+)?")


def decode_edges(s: str) -> dict:
    """XFL edge mini-language: ! moveTo x y, | or / lineTo x y, [ or ] quadTo cx cy x y; Sn style marker.
    Coordinates are twips (1/20 px)."""
    toks = _EDGE_TOKEN.findall(s)
    cmds, i, cur = [], 0, None
    style_markers = []
    xs, ys = [], []
    try:
        while i < len(toks):
            t = toks[i]
            if t.startswith("S"):
                style_markers.append(int(t[1:]))
                i += 1
                continue
            if t == "!":
                x, y = parse_number(toks[i + 1]), parse_number(toks[i + 2])
                cmds.append(["M", x, y]); i += 3
            elif t in "|/":
                x, y = parse_number(toks[i + 1]), parse_number(toks[i + 2])
                cmds.append(["L", x, y]); i += 3
            elif t in "[]":
                cx, cy, x, y = (parse_number(toks[i + k]) for k in range(1, 5))
                cmds.append(["Q", cx, cy, x, y]); i += 5
                xs.append(cx); ys.append(cy)
            else:
                i += 1
                continue
            xs.append(cmds[-1][-2]); ys.append(cmds[-1][-1])
    except (IndexError, ValueError) as e:
        return {"commands_twips": cmds, "decode_error": str(e)}
    out = {"commands_twips": cmds,
           "svg_path_px": " ".join(c[0] + " " + " ".join(_px(v) for v in c[1:]) for c in cmds)}
    if xs:
        out["bbox_px"] = [min(xs) / 20, min(ys) / 20, max(xs) / 20, max(ys) / 20]
    if style_markers:
        out["selection_markers"] = style_markers
    return out


def _px(v: float) -> str:
    p = v / 20
    return str(int(p)) if p == int(p) else f"{p:.2f}".rstrip("0")


def matrix_info(m: dict) -> dict:
    a, b, c, d = (num(m.get(k, dv), float(dv), float) for k, dv in (("a", 1), ("b", 0), ("c", 0), ("d", 1)))
    sx = math.hypot(a, b)
    sy = math.hypot(c, d)
    det = a * d - b * c
    if det < 0:
        sy = -sy
    rot = math.degrees(math.atan2(b, a))
    skew = math.degrees(math.atan2(-c, d)) - rot if sy else 0.0
    skew = (skew + 180) % 360 - 180
    return {"x": num(m.get("tx", 0), 0.0, float), "y": num(m.get("ty", 0), 0.0, float), "scale_x": round(sx, 6), "scale_y": round(sy, 6),
            "rotation_deg": round(rot, 4), "skew_deg": round(skew, 4)}


def enrich(o: dict) -> None:
    t = o.get("type")
    try:
        if t == "Edge":
            if "edges" in o:
                o["decoded"] = decode_edges(str(o["edges"]))
        elif t == "Matrix":
            o["decomposed"] = matrix_info(o)
    except (ValueError, TypeError, IndexError, KeyError, OverflowError, ArithmeticError) as e:
        # damaged attribute text: keep the raw attributes, note why the derived view is missing
        o["decode_error"] = f"{type(e).__name__}: {e}"


# ---------------------------------------------------------------- summaries

def color_str(c) -> str:
    if not isinstance(c, dict):
        return ""
    if c.get("type") == "SolidColor":
        col = c.get("color", "#000000")
        a = c.get("alpha")
        return f"{col}" + (f"@{a}" if a not in (None, 1, 1.0) else "")
    if c.get("type") in ("LinearGradient", "RadialGradient"):
        stops = [f"{g.get('color', '#000000')}@{g.get('ratio', 0)}" for g in c.get("children", []) if g.get("type") == "GradientEntry"]
        return f"{c['type']}({', '.join(stops)})"
    if c.get("type") == "BitmapFill":
        return f"BitmapFill({c.get('bitmapPath', '')})"
    return c.get("type", "")


def fill_of(fs: dict) -> dict | None:
    for k in ("children",):
        for c in fs.get(k, []):
            return c
    return fs.get("fill")


def shape_summary(o: dict) -> str:
    fills = [color_str(fill_of(f) or {}) for f in o.get("fills", []) if isinstance(f, dict)]
    strokes = []
    for s in o.get("strokes", []):
        if not isinstance(s, dict):
            continue
        for st in s.get("children", []):
            strokes.append(f"{st.get('type')} w={st.get('weight', 1)} {color_str(st.get('fill') or {})}".strip())
    edges = [e for e in o.get("edges", []) if isinstance(e, dict)]
    bb = None
    for e in edges:
        b = e.get("decoded", {}).get("bbox_px")
        if b:
            bb = b if bb is None else [min(bb[0], b[0]), min(bb[1], b[1]), max(bb[2], b[2]), max(bb[3], b[3])]
    segs = sum(len(e.get("decoded", {}).get("commands_twips", [])) for e in edges)
    parts = [f"fills=[{'; '.join(fills)}]" if fills else "no fill", f"strokes=[{'; '.join(strokes)}]" if strokes else "no stroke",
             f"{len(edges)} edge records / {segs} path commands"]
    if bb:
        parts.append(f"bbox=({bb[0]:g},{bb[1]:g})-({bb[2]:g},{bb[3]:g})px")
    if any("cubics" in e for e in edges):
        parts.append("has cubic data")
    return ", ".join(parts)


def text_of(o: dict) -> str:
    return "".join(str(r.get("characters", "")) for r in o.get("textRuns", []) if isinstance(r, dict))


def element_summary(o: dict) -> str:
    t = o.get("type", "?")
    bits = []
    if o.get("name"):
        bits.append(f"name={o['name']!r}")
    if o.get("libraryItemName"):
        bits.append(f"item={o['libraryItemName']!r}")
    if o.get("symbolType"):
        bits.append(f"as={o['symbolType']}")
    m = o.get("matrix")
    if isinstance(m, dict) and "decomposed" in m:
        d = m["decomposed"]
        s = f"at ({d['x']:g},{d['y']:g})"
        if (d["scale_x"], d["scale_y"]) != (1, 1):
            s += f" scale ({d['scale_x']:g},{d['scale_y']:g})"
        if d["rotation_deg"]:
            s += f" rot {d['rotation_deg']:g}°"
        if d["skew_deg"]:
            s += f" skew {d['skew_deg']:g}°"
        bits.append(s)
    for k in ("x", "y", "objectWidth", "objectHeight", "width", "height", "left", "top"):
        if k in o and not isinstance(o[k], (dict, list)):
            bits.append(f"{k}={o[k]}")
    if t in ("DOMShape", "DOMRectangleObject", "DOMOvalObject") or "edges" in o:
        bits.append(shape_summary(o))
    if "textRuns" in o:
        txt = text_of(o)
        attrs = []
        for r in o.get("textRuns", []):
            ta = r.get("textAttrs") if isinstance(r, dict) else None
            if isinstance(ta, dict):
                attrs.append(f"{ta.get('face', '')} {ta.get('size', '')}pt {ta.get('fillColor', '#000000')}".strip())
        bits.append(f"text={txt!r}")
        if attrs:
            bits.append("font=" + "; ".join(dict.fromkeys(attrs)))
        for k in ("variableName", "maxCharacters", "renderAsHTML", "lineType"):
            if k in o:
                bits.append(f"{k}={o[k]}")
    col = o.get("color")
    if isinstance(col, dict):
        ce = {k: v for k, v in col.items() if k not in ("type",)}
        bits.append("color_effect=" + ",".join(f"{k}={v}" for k, v in ce.items()))
    if o.get("filters"):
        bits.append("filters=" + ",".join(f.get("type", "?") for f in o["filters"] if isinstance(f, dict)))
    for k in ("blendMode", "loop", "firstFrame", "cacheAsBitmap", "isVisible", "silent", "lastFrame"):
        if k in o:
            bits.append(f"{k}={o[k]}")
    if o.get("actionscript"):
        bits.append(f"{len(o['actionscript'])} clip script(s)")
    if "members" in o:
        bits.append(f"group of {len(o['members'])}: [" + " | ".join(element_summary(m) for m in o["members"] if isinstance(m, dict)) + "]")
    return f"{t}: " + ", ".join(bits)


def timeline_stats(tl: dict) -> dict:
    layers = [l for l in tl.get("layers", []) if isinstance(l, dict)]
    total = 0
    keyframes = 0
    for l in layers:
        for f in l.get("frames", []):
            if isinstance(f, dict):
                keyframes += 1
                total = max(total, num(f.get("index", 0)) + num(f.get("duration", 1), 1))
    return {"layers": len(layers), "frames": total, "keyframes": keyframes}


def scripts_in(tl: dict, where: str) -> list[dict]:
    out = []
    for li, l in enumerate(tl.get("layers", [])):
        if not isinstance(l, dict):
            continue
        for f in l.get("frames", []):
            if not isinstance(f, dict):
                continue
            for a in f.get("actionscript", []):
                out.append({"location": where, "layer": l.get("name"), "frame": num(f.get("index", 0)) + 1, "script": a.get("script", "")})
            for e in _walk_elements(f.get("elements", [])):
                for a in e.get("actionscript", []):
                    out.append({"location": where, "layer": l.get("name"), "frame": num(f.get("index", 0)) + 1,
                                "on_instance": e.get("name") or e.get("libraryItemName"), "script": a.get("script", "")})
    return out


def _walk_elements(els):
    for e in els or []:
        if isinstance(e, dict):
            yield e
            yield from _walk_elements(e.get("members"))
