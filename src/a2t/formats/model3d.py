"""3D scenes: glTF 2.0 (.gltf JSON and .glb binary) and Wavefront OBJ (+ MTL).

glTF: asset, scenes and the node hierarchy (TRS / matrix transforms, mesh/camera/skin/light refs), meshes and
primitives (attribute names, vertex/index counts, mode, bounds from accessor min/max — or computed from the
float data when absent), morph targets, materials (PBR metallic-roughness values, textures + texCoord, emissive,
alpha mode, extension values), textures/samplers/images, skins (joints, inverse bind matrices), animations
(channels -> target node/path, samplers with interpolation, keyframe counts, time ranges and the actual
keyframe values within a budget), cameras, KHR_lights_punctual lights, every extension used/required.
Buffers come from the GLB BIN chunk or data: URIs; images embedded through a bufferView or a data: URI are
converted as children. Unknown GLB chunks and undecoded bytes stay raw.

OBJ: objects/groups/smoothing groups, v/vt/vn/vp counts, faces (tri/quad/ngon), lines, points, materials
used per group, mtllib references, bounds; an MTL file is decoded on its own (Ka/Kd/Ks/Ns/d/illum/maps).
"""
from __future__ import annotations

import base64
import binascii
import json
import math
import re
import struct
import urllib.parse

from .. import budget
from ..core import Blob, Coverage, Report
from ..markdown import esc, table
from ..registry import register

MAX_KEYFRAME_VALUES = 20000     # animation output scalars rendered in full per file (rest: count + range only)
MAX_KEYS_PER_SAMPLER = 2000     # keyframes listed per sampler
MAX_ITEMS = 100000              # nodes/meshes/accessors... materialised
MAX_BOUNDS_SCAN = 2_000_000     # vertices scanned to compute bounds when min/max are absent
MAX_OBJ_LINES = 5_000_000
MAX_OBJ_GROUPS = 20000

COMP = {5120: ("b", 1, "BYTE"), 5121: ("B", 1, "UNSIGNED_BYTE"), 5122: ("h", 2, "SHORT"), 5123: ("H", 2, "UNSIGNED_SHORT"),
        5125: ("I", 4, "UNSIGNED_INT"), 5126: ("f", 4, "FLOAT")}
NCOMP = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
MODES = {0: "POINTS", 1: "LINES", 2: "LINE_LOOP", 3: "LINE_STRIP", 4: "TRIANGLES", 5: "TRIANGLE_STRIP", 6: "TRIANGLE_FAN"}
FILTERS = {9728: "NEAREST", 9729: "LINEAR", 9984: "NEAREST_MIPMAP_NEAREST", 9985: "LINEAR_MIPMAP_NEAREST",
           9986: "NEAREST_MIPMAP_LINEAR", 9987: "LINEAR_MIPMAP_LINEAR"}
WRAPS = {33071: "CLAMP_TO_EDGE", 33648: "MIRRORED_REPEAT", 10497: "REPEAT"}


def _r(v):
    if isinstance(v, float):
        return round(v, 6) if math.isfinite(v) else str(v)
    if isinstance(v, (list, tuple)):
        return [_r(x) for x in v]
    return v


def _lst(d, k):
    v = d.get(k) if isinstance(d, dict) else None
    return v[:MAX_ITEMS] if isinstance(v, list) else []


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _data_uri(uri):
    m = re.match(r"data:([^;,]*)(;base64)?,", uri or "")
    if not m:
        return None, None
    body = uri[m.end():]
    try:
        raw = base64.b64decode(body, validate=False) if m.group(2) else urllib.parse.unquote_to_bytes(body)
    except (binascii.Error, ValueError):
        return m.group(1), None
    return m.group(1) or "application/octet-stream", raw


class Gltf:
    def __init__(self, doc, bin_chunk, rep):
        self.doc, self.rep = doc, rep
        self.buffers = []
        for i, b in enumerate(_lst(doc, "buffers")):
            b = b if isinstance(b, dict) else {}
            data, src = None, None
            uri = b.get("uri")
            if uri is None and i == 0 and bin_chunk is not None:
                data, src = bin_chunk, "GLB BIN chunk"
            elif isinstance(uri, str) and uri.startswith("data:"):
                data, src = _data_uri(uri)[1], "data URI"
            elif isinstance(uri, str):
                src = f"external file {uri!r} (not resolved)"
            self.buffers.append({"index": i, "byteLength": b.get("byteLength"), "source": src,
                                 "loaded_bytes": len(data) if data is not None else None, "_data": data})

    def view(self, vi):
        views = _lst(self.doc, "bufferViews")
        if _int(vi) is None or not 0 <= vi < len(views) or not isinstance(views[vi], dict):
            return None
        v = views[vi]
        bi = _int(v.get("buffer"))
        if bi is None or not 0 <= bi < len(self.buffers) or self.buffers[bi]["_data"] is None:
            return None
        off, ln = _int(v.get("byteOffset")) or 0, _int(v.get("byteLength")) or 0
        data = self.buffers[bi]["_data"]
        if off < 0 or ln < 0 or off + ln > len(data):
            return None
        return data, off, ln, _int(v.get("byteStride")) or 0

    def read_accessor(self, ai, limit):
        """Return (list of element tuples, truncated?) or (None, reason)."""
        accs = _lst(self.doc, "accessors")
        if _int(ai) is None or not 0 <= ai < len(accs) or not isinstance(accs[ai], dict):
            return None, "bad accessor index"
        a = accs[ai]
        ct, n, typ = COMP.get(a.get("componentType")), _int(a.get("count")) or 0, NCOMP.get(a.get("type"))
        if not ct or not typ or n < 0:
            return None, "unsupported accessor type"
        if a.get("sparse") is not None:
            return None, "sparse accessor (not expanded)"
        if a.get("bufferView") is None:
            return [tuple([0] * typ)] * min(n, limit), n > limit
        v = self.view(a.get("bufferView"))
        if v is None:
            return None, "buffer data not available"
        data, off, ln, stride = v
        fmt, sz, _ = ct
        esz = sz * typ
        stride = stride or esz
        base = off + (_int(a.get("byteOffset")) or 0)
        out = []
        norm = a.get("normalized") and fmt != "f"
        div = {"b": 127, "B": 255, "h": 32767, "H": 65535, "I": 4294967295}.get(fmt, 1)
        for k in range(min(n, limit)):
            p = base + k * stride
            if p + esz > off + ln:
                return out, "accessor runs past its bufferView"
            t = struct.unpack_from("<%d%s" % (typ, fmt), data, p)
            if norm:
                t = tuple(max(x / div, -1.0) for x in t)
            out.append(t)
        return out, n > limit


class GltfConverter:
    id = "gltf"
    name = "glTF 2.0 3D scene"
    extensions = (".gltf", ".glb", ".vrm")
    description = ("Scenes + node hierarchy with transforms, meshes/primitives (attributes, counts, bounds), morph targets, "
                   "PBR materials + textures, skins, animations (channels, samplers, keyframe times/values), cameras, "
                   "lights, extensions; GLB chunks; embedded / data-URI images as children.")

    def sniff(self, head, path):
        if head[:4] == b"glTF":
            return 1.0
        if path.lower().endswith((".gltf", ".vrm")) or b'"asset"' in head[:65536]:
            t = head[:65536].lstrip(b"\xef\xbb\xbf \t\r\n")
            if t[:1] == b"{" and b'"asset"' in head and b'"version"' in head:
                return 0.9
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        cov = Coverage(len(data))
        bin_chunk = None
        doc = None
        if data[:4] == b"glTF":
            rep.data["container"] = glb = {"kind": "GLB"}
            if len(data) < 12:
                rep.errors.append({"converter": self.id, "error": "GLB header truncated", "offset": 0})
                rep.unparsed.append(Blob(data, 0, "truncated GLB"))
                return rep
            ver, total = struct.unpack_from("<II", data, 4)
            glb.update({"version": ver, "declared_length": total, "actual_length": len(data)})
            cov.mark(0, 12, "GLB header")
            chunks, p = [], 12
            while p + 8 <= len(data) and len(chunks) < 1000:
                ln, typ = struct.unpack_from("<I4s", data, p)
                body = data[p + 8:p + 8 + ln]
                ch = {"offset": p, "length": ln, "type": typ.decode("latin-1")}
                if len(body) < ln:
                    ch["truncated_to"] = len(body)
                    rep.errors.append({"converter": self.id, "error": f"chunk {typ!r} truncated", "offset": p})
                if typ == b"JSON" and doc is None:
                    try:
                        doc = json.loads(body.decode("utf-8-sig").rstrip(" \0"))
                    except (ValueError, UnicodeDecodeError, RecursionError) as e:
                        rep.errors.append({"converter": self.id, "error": f"JSON chunk: {e}", "offset": p + 8})
                        ch["raw"] = Blob(body, p + 8, "JSON chunk")
                elif typ == b"BIN\0" and bin_chunk is None:
                    bin_chunk = body
                else:
                    ch["raw"] = Blob(body, p + 8, f"chunk {typ!r}")
                chunks.append(ch)
                cov.mark(p, 8 + len(body), ch["type"])
                p += 8 + ln
            if p < len(data):
                rep.unparsed.append(Blob(data[p:], p, "bytes after last GLB chunk"))
            glb["chunks"] = chunks
        else:
            try:
                doc = json.loads(data.decode("utf-8-sig"))
            except (ValueError, UnicodeDecodeError, RecursionError) as e:
                rep.errors.append({"converter": self.id, "error": f"JSON: {e}", "offset": 0})
            rep.data["container"] = {"kind": "glTF JSON"}
        if not isinstance(doc, dict):
            rep.unparsed.append(Blob(data, 0, "glTF data (JSON not decoded)"))
            return rep
        try:
            self._decode(doc, bin_chunk, rep, opts)
        except (RecursionError, MemoryError) as e:
            rep.errors.append({"converter": self.id, "error": f"{type(e).__name__}: {e}"})
        if data[:4] != b"glTF":
            rep.data["json_text"] = Blob(data, 0, "glTF JSON (full text)")
        return rep

    def _decode(self, doc, bin_chunk, rep, opts):
        g = Gltf(doc, bin_chunk, rep)
        D = rep.data
        asset = doc.get("asset") if isinstance(doc.get("asset"), dict) else {}
        D["asset"] = asset
        D["extensionsUsed"] = _lst(doc, "extensionsUsed")
        D["extensionsRequired"] = _lst(doc, "extensionsRequired")
        D["buffers"] = [{k: v for k, v in b.items() if k != "_data"} for b in g.buffers]
        D["bufferViews"] = _lst(doc, "bufferViews")
        accs = _lst(doc, "accessors")
        D["accessors"] = [{"index": i, **{k: (COMP.get(v, (0, 0, v))[2] if k == "componentType" else _r(v)) for k, v in (a.items() if isinstance(a, dict) else [])}}
                          for i, a in enumerate(accs)]
        nodes = _lst(doc, "nodes")
        nodes_out = []
        for i, n in enumerate(nodes):
            n = n if isinstance(n, dict) else {}
            e = {"index": i, "name": n.get("name")}
            for k in ("translation", "rotation", "scale", "matrix"):
                if k in n:
                    e[k] = _r(n[k])
            for k in ("mesh", "camera", "skin", "children", "weights", "extensions", "extras"):
                if k in n:
                    e[k] = n[k]
            nodes_out.append(e)
        D["nodes"] = nodes_out
        # scene hierarchy
        scenes = []
        seen = set()

        def tree(ni, depth, path):
            if _int(ni) is None or not 0 <= ni < len(nodes_out):
                return {"node": ni, "problem": "bad node index"}
            if ni in path or depth > budget.MAX_TREE_DEPTH:
                return {"node": ni, "problem": "cycle or depth limit"}
            seen.add(ni)
            n = nodes_out[ni]
            out = {"node": ni, "name": n.get("name")}
            ch = n.get("children") if isinstance(n.get("children"), list) else []
            if ch:
                out["children"] = [tree(c, depth + 1, path | {ni}) for c in ch[:MAX_ITEMS]]
            return out

        for si, s in enumerate(_lst(doc, "scenes")):
            s = s if isinstance(s, dict) else {}
            scenes.append({"index": si, "name": s.get("name"), "roots": [tree(r, 0, frozenset()) for r in _lst(s, "nodes")]})
        D["scenes"] = scenes
        D["default_scene"] = doc.get("scene")
        D["nodes_not_in_any_scene"] = [i for i in range(len(nodes_out)) if i not in seen]
        # meshes
        meshes = []
        tot_v = tot_tri = 0
        scanned = [0]

        def bounds(ai):
            a = accs[ai] if _int(ai) is not None and 0 <= ai < len(accs) and isinstance(accs[ai], dict) else {}
            if "min" in a and "max" in a:
                return {"min": _r(a["min"]), "max": _r(a["max"]), "from": "accessor min/max"}
            n = _int(a.get("count")) or 0
            if scanned[0] + n > MAX_BOUNDS_SCAN:
                return None
            scanned[0] += n
            vals, _ = g.read_accessor(ai, n)
            if not vals:
                return None
            return {"min": _r([min(v[k] for v in vals) for k in range(len(vals[0]))]),
                    "max": _r([max(v[k] for v in vals) for k in range(len(vals[0]))]), "from": "computed from buffer data"}

        for mi, m in enumerate(_lst(doc, "meshes")):
            m = m if isinstance(m, dict) else {}
            prims = []
            for p in _lst(m, "primitives"):
                p = p if isinstance(p, dict) else {}
                attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
                mode = p.get("mode", 4)
                pe = {"mode": MODES.get(mode, mode), "material": p.get("material"), "attributes": {}}
                vcount = None
                for an, ai in attrs.items():
                    a = accs[ai] if _int(ai) is not None and 0 <= ai < len(accs) and isinstance(accs[ai], dict) else {}
                    ae = {"accessor": ai, "count": a.get("count"), "type": a.get("type"),
                          "componentType": COMP.get(a.get("componentType"), (0, 0, a.get("componentType")))[2]}
                    if an == "POSITION":
                        vcount = a.get("count")
                        b = bounds(ai)
                        if b:
                            pe["bounds"] = b
                    pe["attributes"][an] = ae
                pe["vertices"] = vcount
                idx = p.get("indices")
                if idx is not None:
                    a = accs[idx] if _int(idx) is not None and 0 <= idx < len(accs) and isinstance(accs[idx], dict) else {}
                    pe["indices"] = {"accessor": idx, "count": a.get("count"),
                                     "componentType": COMP.get(a.get("componentType"), (0, 0, a.get("componentType")))[2]}
                n = (pe.get("indices") or {}).get("count") if idx is not None else vcount
                if isinstance(n, int):
                    pe["primitives_drawn"] = {4: n // 3, 5: max(0, n - 2), 6: max(0, n - 2), 1: n // 2, 3: max(0, n - 1), 2: n, 0: n}.get(mode, n)
                    if mode in (4, 5, 6):
                        tot_tri += pe["primitives_drawn"]
                tot_v += vcount if isinstance(vcount, int) else 0
                if p.get("targets"):
                    pe["morph_targets"] = [sorted(t.keys()) if isinstance(t, dict) else t for t in _lst(p, "targets")]
                if p.get("extensions"):
                    pe["extensions"] = p["extensions"]
                prims.append(pe)
            me = {"index": mi, "name": m.get("name"), "primitives": prims}
            if "weights" in m:
                me["weights"] = m["weights"]
            if isinstance(m.get("extras"), dict) and m["extras"].get("targetNames"):
                me["target_names"] = m["extras"]["targetNames"]
            meshes.append(me)
        D["meshes"] = meshes
        D["materials"] = [dict({"index": i}, **(m if isinstance(m, dict) else {})) for i, m in enumerate(_lst(doc, "materials"))]
        D["textures"] = _lst(doc, "textures")
        D["samplers"] = [{**s, **{k: FILTERS.get(s[k], s[k]) for k in ("magFilter", "minFilter") if k in s},
                          **{k: WRAPS.get(s[k], s[k]) for k in ("wrapS", "wrapT") if k in s}} if isinstance(s, dict) else s
                         for s in _lst(doc, "samplers")]
        # images
        imgs = []
        from .containers import convert_child
        for ii, im in enumerate(_lst(doc, "images")):
            im = im if isinstance(im, dict) else {}
            e = {"index": ii, "name": im.get("name"), "mimeType": im.get("mimeType")}
            raw = None
            uri = im.get("uri")
            if isinstance(uri, str) and uri.startswith("data:"):
                mt, raw = _data_uri(uri)
                e.update({"source": "data URI", "mimeType": e["mimeType"] or mt})
            elif isinstance(uri, str):
                e["source"] = f"external file {uri!r}"
            elif im.get("bufferView") is not None:
                v = g.view(im["bufferView"])
                e["source"] = f"bufferView {im['bufferView']}"
                if v:
                    raw = v[0][v[1]:v[1] + v[2]]
                else:
                    e["problem"] = "bufferView data not available"
            if raw is not None:
                e["bytes"] = len(raw)
                ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/ktx2": ".ktx2"}.get(e["mimeType"] or "", ".bin")
                rep.children.append(convert_child(raw, f"image{ii}_{im.get('name') or ''}{ext}", opts))
                e["child"] = len(rep.children) - 1
            imgs.append(e)
        D["images"] = imgs
        # skins
        D["skins"] = []
        for si, s in enumerate(_lst(doc, "skins")):
            s = s if isinstance(s, dict) else {}
            e = {"index": si, "name": s.get("name"), "skeleton": s.get("skeleton"), "joints": _lst(s, "joints"),
                 "joint_names": [nodes_out[j].get("name") if _int(j) is not None and 0 <= j < len(nodes_out) else None for j in _lst(s, "joints")]}
            if s.get("inverseBindMatrices") is not None:
                e["inverseBindMatrices"] = {"accessor": s["inverseBindMatrices"]}
                vals, tr = g.read_accessor(s["inverseBindMatrices"], 256)
                if vals:
                    e["inverseBindMatrices"]["matrices"] = [_r(list(v)) for v in vals]
            D["skins"].append(e)
        # animations
        budget_vals = [MAX_KEYFRAME_VALUES]
        anims = []
        for ai, a in enumerate(_lst(doc, "animations")):
            a = a if isinstance(a, dict) else {}
            samplers = []
            t_lo, t_hi = None, None
            for sj, s in enumerate(_lst(a, "samplers")):
                s = s if isinstance(s, dict) else {}
                se = {"index": sj, "interpolation": s.get("interpolation", "LINEAR"), "input": s.get("input"), "output": s.get("output")}
                ia = accs[s.get("input")] if _int(s.get("input")) is not None and 0 <= s["input"] < len(accs) and isinstance(accs[s["input"]], dict) else {}
                oa = accs[s.get("output")] if _int(s.get("output")) is not None and 0 <= s["output"] < len(accs) and isinstance(accs[s["output"]], dict) else {}
                se["keyframes"] = ia.get("count")
                se["output_type"] = oa.get("type")
                if "min" in ia and "max" in ia:
                    se["time_range"] = _r([ia["min"][0], ia["max"][0]]) if ia["min"] and ia["max"] else None
                n = min(_int(ia.get("count")) or 0, MAX_KEYS_PER_SAMPLER)
                times, _ = g.read_accessor(s.get("input"), n) if n else (None, None)
                if times:
                    se["times"] = _r([t[0] for t in times])
                    se.setdefault("time_range", _r([times[0][0], times[-1][0]]))
                no = _int(oa.get("count")) or 0
                ncomp = NCOMP.get(oa.get("type"), 1)
                take = min(no, MAX_KEYS_PER_SAMPLER * 3, budget_vals[0] // max(1, ncomp))
                if take > 0:
                    vals, _ = g.read_accessor(s.get("output"), take)
                    if vals:
                        budget_vals[0] -= len(vals) * ncomp
                        se["values"] = [_r(list(v)) if len(v) > 1 else _r(v[0]) for v in vals]
                if no > take:
                    se["values_omitted"] = no - take
                    if take < no and budget_vals[0] <= 0:
                        budget.note(rep, "animation keyframe values rendered", MAX_KEYFRAME_VALUES, kept="accessor + raw buffer")
                tr = se.get("time_range")
                if isinstance(tr, list) and len(tr) == 2 and all(isinstance(x, (int, float)) for x in tr):
                    t_lo = tr[0] if t_lo is None else min(t_lo, tr[0])
                    t_hi = tr[1] if t_hi is None else max(t_hi, tr[1])
                samplers.append(se)
            chans = []
            for c in _lst(a, "channels"):
                c = c if isinstance(c, dict) else {}
                t = c.get("target") if isinstance(c.get("target"), dict) else {}
                ni = t.get("node")
                chans.append({"sampler": c.get("sampler"), "node": ni, "path": t.get("path"),
                              "node_name": nodes_out[ni].get("name") if _int(ni) is not None and 0 <= ni < len(nodes_out) else None,
                              **({"extensions": t["extensions"]} if t.get("extensions") else {})})
            anims.append({"index": ai, "name": a.get("name"), "channels": chans, "samplers": samplers,
                          "time_range": _r([t_lo, t_hi]) if t_lo is not None else None})
        D["animations"] = anims
        D["cameras"] = _lst(doc, "cameras")
        ext = doc.get("extensions") if isinstance(doc.get("extensions"), dict) else {}
        lights = ext.get("KHR_lights_punctual", {}).get("lights", []) if isinstance(ext.get("KHR_lights_punctual"), dict) else []
        D["lights"] = lights if isinstance(lights, list) else []
        D["extensions"] = ext
        if "extras" in doc:
            D["extras"] = doc["extras"]
        for b in g.buffers:
            if b["_data"] is not None:
                D.setdefault("buffer_data", []).append(Blob(b["_data"], None, f"buffer {b['index']} ({b['source']})"))
        rep.summary.update({"version": asset.get("version"), "generator": asset.get("generator"), "scenes": len(scenes),
                            "nodes": len(nodes_out), "meshes": len(meshes), "primitives": sum(len(m["primitives"]) for m in meshes),
                            "vertices": tot_v, "triangles": tot_tri, "materials": len(D["materials"]), "textures": len(D["textures"]),
                            "images": len(imgs), "skins": len(D["skins"]), "animations": len(anims), "cameras": len(D["cameras"]),
                            "lights": len(D["lights"]), "extensions_used": D["extensionsUsed"]})
        # markdown
        lines = []

        def md_tree(t, d):
            n = nodes_out[t["node"]] if _int(t.get("node")) is not None and 0 <= t["node"] < len(nodes_out) else {}
            bits = [f"mesh {n['mesh']}" if "mesh" in n else "", f"camera {n['camera']}" if "camera" in n else "",
                    f"skin {n['skin']}" if "skin" in n else "",
                    "T=" + str(n["translation"]) if "translation" in n else "", "R=" + str(n["rotation"]) if "rotation" in n else "",
                    "S=" + str(n["scale"]) if "scale" in n else "", "matrix" if "matrix" in n else ""]
            lines.append("  " * d + f"- node {t['node']} **{esc(t.get('name') or '')}** " + " ".join(b for b in bits if b) +
                         (f" ⚠ {t['problem']}" if t.get("problem") else ""))
            for c in t.get("children", []):
                if len(lines) < 5000:
                    md_tree(c, d + 1)

        for s in scenes:
            lines.append(f"Scene {s['index']} {esc(s.get('name') or '')}:")
            for r in s["roots"]:
                md_tree(r, 1)
        if lines:
            rep.markdown_sections.append(("Scene hierarchy", "\n".join(lines)))
        rows = [{"mesh": m["index"], "name": m.get("name"), "prim": k, "mode": p["mode"], "vertices": p.get("vertices"),
                 "indices": (p.get("indices") or {}).get("count"), "attributes": ", ".join(p["attributes"]),
                 "material": p.get("material"), "bounds": f"{p['bounds']['min']} .. {p['bounds']['max']}" if p.get("bounds") else ""}
                for m in meshes for k, p in enumerate(m["primitives"])]
        if rows:
            rep.markdown_sections.append(("Meshes", table(rows, opts)))
        mrows = []
        for m in D["materials"]:
            pbr = m.get("pbrMetallicRoughness") if isinstance(m.get("pbrMetallicRoughness"), dict) else {}
            mrows.append({"material": m["index"], "name": m.get("name"), "baseColor": pbr.get("baseColorFactor", [1, 1, 1, 1]),
                          "metallic": pbr.get("metallicFactor", 1), "roughness": pbr.get("roughnessFactor", 1),
                          "baseColorTexture": (pbr.get("baseColorTexture") or {}).get("index") if isinstance(pbr.get("baseColorTexture"), dict) else None,
                          "normalTexture": (m.get("normalTexture") or {}).get("index") if isinstance(m.get("normalTexture"), dict) else None,
                          "emissive": m.get("emissiveFactor"), "alphaMode": m.get("alphaMode", "OPAQUE"), "doubleSided": m.get("doubleSided", False),
                          "extensions": ", ".join(m.get("extensions", {})) if isinstance(m.get("extensions"), dict) else ""})
        if mrows:
            rep.markdown_sections.append(("Materials", table(mrows, opts)))
        arows = [{"animation": a["index"], "name": a.get("name"), "channel": f"{c.get('node_name') or c.get('node')}.{c.get('path')}",
                  "interpolation": (a["samplers"][c["sampler"]]["interpolation"] if _int(c.get("sampler")) is not None and 0 <= c["sampler"] < len(a["samplers"]) else "?"),
                  "keys": (a["samplers"][c["sampler"]].get("keyframes") if _int(c.get("sampler")) is not None and 0 <= c["sampler"] < len(a["samplers"]) else None),
                  "time": (a["samplers"][c["sampler"]].get("time_range") if _int(c.get("sampler")) is not None and 0 <= c["sampler"] < len(a["samplers"]) else None)}
                 for a in anims for c in a["channels"]]
        if arows:
            rep.markdown_sections.append(("Animations", table(arows, opts)))


register(GltfConverter)


# ---------------------------------------------------------------- OBJ / MTL

def _floats(parts):
    out = []
    for x in parts:
        try:
            out.append(float(x))
        except ValueError:
            out.append(None)
    return out


class ObjConverter:
    id = "obj"
    name = "Wavefront OBJ 3D model"
    extensions = (".obj",)
    description = "Objects/groups, vertex/uv/normal counts, faces (tri/quad/ngon), lines, materials per group, mtllib, bounds."

    def sniff(self, head, path):
        if b"\0" in head[:4096]:
            return 0.0
        t = head[:8192].decode("latin-1")
        v = len(re.findall(r"(?m)^v\s+-?[\d.]", t))
        f = len(re.findall(r"(?m)^f\s+\d", t))
        if v >= 3 and (f or re.search(r"(?m)^(vn|vt|o|g|mtllib)\s", t)):
            return 0.85 if path.lower().endswith(".obj") else 0.6
        return 0.2 if path.lower().endswith(".obj") and v else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        text = data.decode("utf-8", "replace")
        cnt = {"v": 0, "vt": 0, "vn": 0, "vp": 0, "f": 0, "l": 0, "p": 0}
        shapes = {"triangles": 0, "quads": 0, "ngons": 0}
        lo, hi = [math.inf] * 3, [-math.inf] * 3
        groups = []
        cur = {"object": None, "groups": ["default"], "material": None, "faces": 0, "smoothing": None, "first_line": 1}
        mtllibs, used_mats, bad, unknown = [], {}, [], {}
        neg_ref = 0
        oob = 0
        colors = 0

        def flush(final=False):
            if cur["faces"] or (final and not groups):
                groups.append({k: v for k, v in cur.items()})

        for ln, line in enumerate(text.splitlines(), 1):
            if ln > MAX_OBJ_LINES:
                budget.note(rep, "OBJ lines decoded", MAX_OBJ_LINES, kept="full text")
                break
            s = line.strip()
            if not s or s[0] == "#":
                continue
            parts = s.split()
            k = parts[0]
            if k == "v":
                cnt["v"] += 1
                xs = _floats(parts[1:4])
                if len(xs) == 3 and None not in xs:
                    for i in range(3):
                        lo[i] = min(lo[i], xs[i])
                        hi[i] = max(hi[i], xs[i])
                else:
                    len(bad) < 50 and bad.append({"line": ln, "text": s[:120]})
                if len(parts) >= 7:
                    colors += 1
            elif k in ("vt", "vn", "vp"):
                cnt[k] += 1
            elif k in ("f", "l", "p"):
                cnt[k] += 1
                refs = parts[1:]
                for r in refs:
                    try:
                        vi = int(r.split("/")[0])
                    except ValueError:
                        len(bad) < 50 and bad.append({"line": ln, "text": s[:120]})
                        break
                    if vi < 0:
                        neg_ref += 1
                    elif vi == 0 or vi > cnt["v"]:
                        oob += 1
                if k == "f":
                    cur["faces"] += 1
                    n = len(refs)
                    shapes["triangles" if n == 3 else "quads" if n == 4 else "ngons"] += 1
            elif k in ("o", "g"):
                if len(groups) < MAX_OBJ_GROUPS:
                    flush()
                name = s[len(k):].strip()
                if k == "o":
                    cur = dict(cur, object=name, groups=["default"], faces=0, first_line=ln)
                else:
                    cur = dict(cur, groups=parts[1:] or ["default"], faces=0, first_line=ln)
            elif k == "usemtl":
                if cur["faces"] and len(groups) < MAX_OBJ_GROUPS:
                    flush()
                    cur = dict(cur, faces=0, first_line=ln)
                cur["material"] = s[6:].strip()
                used_mats[cur["material"]] = used_mats.get(cur["material"], 0) + 1
            elif k == "mtllib":
                mtllibs.append(s[6:].strip())
            elif k == "s":
                cur["smoothing"] = parts[1] if len(parts) > 1 else None
            else:
                unknown[k] = unknown.get(k, 0) + 1
        flush(True)
        bounds = {"min": _r(lo), "max": _r(hi), "size": _r([hi[i] - lo[i] for i in range(3)])} if cnt["v"] and lo[0] <= hi[0] else None
        rep.data = {"counts": cnt, "face_shapes": shapes, "bounds": bounds, "mtllib": mtllibs, "materials_used": used_mats,
                    "groups": groups, "vertex_colors": colors, "negative_index_refs": neg_ref, "out_of_range_refs": oob,
                    "malformed_lines": bad, "unknown_statements": unknown, "text": Blob(data, 0, "OBJ text")}
        objs = sorted({g["object"] for g in groups if g["object"]})
        rep.summary.update({"vertices": cnt["v"], "uvs": cnt["vt"], "normals": cnt["vn"], "faces": cnt["f"], "lines": cnt["l"],
                            "objects": len(objs), "groups": len(groups), "materials": len(used_mats), "mtllib": mtllibs,
                            "bounds": bounds})
        if oob:
            rep.warn(f"{oob} face/line references point outside the vertex list")
        rep.markdown_sections.append(("Groups", table([{"object": g["object"], "groups": " ".join(g["groups"]), "material": g["material"],
                                                         "faces": g["faces"], "smoothing": g["smoothing"], "line": g["first_line"]}
                                                        for g in groups[:2000]], opts)))
        return rep


register(ObjConverter)


class MtlConverter:
    id = "mtl"
    name = "Wavefront MTL material library"
    extensions = (".mtl",)
    description = "Materials with Ka/Kd/Ks/Ke/Ns/Ni/d/Tr/illum, PBR extensions (Pr/Pm/...) and texture maps with options."

    def sniff(self, head, path):
        if b"\0" in head[:4096]:
            return 0.0
        t = head[:8192].decode("latin-1")
        if re.search(r"(?m)^\s*newmtl\s+\S", t):
            return 0.85 if path.lower().endswith(".mtl") else 0.6
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        mats, cur = [], None
        for ln, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            s = line.strip()
            if not s or s[0] == "#":
                continue
            parts = s.split()
            k = parts[0]
            if k == "newmtl":
                cur = {"name": s[6:].strip(), "line": ln}
                if len(mats) < MAX_ITEMS:
                    mats.append(cur)
                continue
            if cur is None:
                rep.warn(f"line {ln}: {k} before any newmtl")
                continue
            if k.lower().startswith(("map_", "bump", "disp", "decal", "refl", "norm")):
                cur.setdefault("maps", {})[k] = {"file": parts[-1] if len(parts) > 1 else None, "options": parts[1:-1]}
            elif k == "illum":
                cur[k] = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else parts[1:]
            else:
                vals = _floats(parts[1:])
                cur[k] = (vals[0] if len(vals) == 1 else vals) if vals and None not in vals else " ".join(parts[1:])
        rep.data = {"materials": mats, "text": Blob(data, 0, "MTL text")}
        rep.summary.update({"materials": len(mats), "names": [m["name"] for m in mats[:50]],
                            "texture_maps": sorted({m2["file"] for m in mats for m2 in m.get("maps", {}).values() if m2["file"]})})
        rows = [{"material": m["name"], "Kd": m.get("Kd"), "Ks": m.get("Ks"), "Ns": m.get("Ns"), "d": m.get("d"), "illum": m.get("illum"),
                 "maps": ", ".join(f"{k}={v['file']}" for k, v in m.get("maps", {}).items())} for m in mats[:2000]]
        rep.markdown_sections.append(("Materials", table(rows, opts)))
        return rep


register(MtlConverter)
