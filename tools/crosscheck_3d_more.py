"""Cross-check the stdlib FBX / STL / PLY / COLLADA converters against independent readers (test-time only).

  FBX (binary): Blender's io_scene_fbx/parse_fbx.py (GPL; not vendored). Point --blender-fbx at a directory that
                contains the package ``blender_fbx`` (parse_fbx.py, data_types.py, fbx_utils_threading.py,
                __init__.py) or set A2T_BLENDER_FBX. Every node name, property type code and property value (arrays
                element by element) is compared.
  STL:          numpy-stl (triangle count, every vertex/normal), trimesh (surface area, signed volume, unique vertices).
  PLY:          plyfile (elements, counts, property names, every value).
  COLLADA:      pycollada (geometries, primitive counts per geometry, position counts, materials, effects, cameras,
                lights, scene node count).
Usage: /workspace/a2t-devvenv/bin/python tools/crosscheck_3d_more.py [--blender-fbx DIR] FILE...
Prints OK / DIFF / SKIP per file; exit 1 on any DIFF."""
import argparse
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from a2t.core import Report  # noqa: E402
from a2t.formats import fbx as F  # noqa: E402
from a2t.registry import convert_file  # noqa: E402


def close(a, b, tol=1e-5):
    if isinstance(a, str) or isinstance(b, str):
        return str(a) == str(b)
    if isinstance(a, float) or isinstance(b, float):
        if math.isnan(a) and math.isnan(b):
            return True
        return abs(a - b) <= tol * max(1.0, abs(a), abs(b))
    return a == b


# ---------------------------------------------------------------- FBX
def check_fbx(path, bdir):
    data = open(path, "rb").read()
    if data[:18] != F.MAGIC[:18]:
        return "SKIP", ["ASCII FBX (no independent reader)"]
    if not bdir:
        return "SKIP", ["no Blender parse_fbx (use --blender-fbx)"]
    sys.path.insert(0, bdir)
    from blender_fbx import parse_fbx
    try:
        ref, ref_ver = parse_fbx.parse(path)
    except Exception as e:  # noqa: BLE001
        return "SKIP", [f"Blender parse_fbx failed: {type(e).__name__}: {e}"]
    rep = Report("fbx", "fbx")
    bp = F.BinaryParser(data, rep)
    mine, _, _ = bp.parse()
    diffs = []
    if bp.version != ref_ver:
        diffs.append(f"version {bp.version} vs {ref_ver}")
    stats = {"nodes": 0, "props": 0, "array_values": 0}

    def cmp(a, b, where):
        stats["nodes"] += 1
        if a.name != b.id.decode("latin-1"):
            diffs.append(f"{where}: name {a.name!r} vs {b.id!r}")
            return
        if a.types != bytes(b.props_type).decode("latin-1"):
            diffs.append(f"{where}/{a.name}: types {a.types!r} vs {bytes(b.props_type)!r}")
        for k, (x, y) in enumerate(zip(a.props, b.props)):
            stats["props"] += 1
            if isinstance(x, F.FArr):
                xv = list(x.values or [])
                yv = list(y)
                stats["array_values"] += len(yv)
                if len(xv) != len(yv) or not all(close(p, q) for p, q in zip(xv, yv)):
                    diffs.append(f"{where}/{a.name} prop {k}: array differs ({len(xv)} vs {len(yv)} values)")
            elif isinstance(x, str):
                yb = bytes(y)
                if b"\x00\x01" in yb:
                    n, _, c = yb.partition(b"\x00\x01")
                    yb = c + b"::" + n
                if x != yb.decode("utf-8", "replace"):
                    diffs.append(f"{where}/{a.name} prop {k}: {x!r} vs {yb!r}")
            elif hasattr(x, "data"):        # Blob (R)
                if x.data != bytes(y):
                    diffs.append(f"{where}/{a.name} prop {k}: raw bytes differ")
            elif isinstance(y, bytes) and len(y) == 1:      # Blender keeps C as one raw byte
                if (x if isinstance(x, str) else chr(int(x))) != chr(y[0]):
                    diffs.append(f"{where}/{a.name} prop {k}: {x!r} vs {y!r}")
            elif not close(x, y):
                diffs.append(f"{where}/{a.name} prop {k}: {x!r} vs {y!r}")
        if len(a.children) != len(b.elems):
            diffs.append(f"{where}/{a.name}: {len(a.children)} children vs {len(b.elems)}")
        for i, (c, d) in enumerate(zip(a.children, b.elems)):
            cmp(c, d, f"{where}/{a.name}[{i}]")

    if len(mine) != len(ref.elems):
        diffs.append(f"top-level nodes {len(mine)} vs {len(ref.elems)}")
    for i, (a, b) in enumerate(zip(mine, ref.elems)):
        cmp(a, b, f"[{i}]")
    return ("DIFF" if diffs else "OK"), diffs or [f"{stats['nodes']} nodes, {stats['props']} properties, {stats['array_values']} array values equal"]


# ---------------------------------------------------------------- STL
def check_stl(path):
    from stl import mesh
    import trimesh
    rep = convert_file(path)
    d = rep.data
    if d["encoding"] == "ascii":         # several solids: numpy-stl yields one mesh per solid
        import numpy as np
        parts = list(mesh.Mesh.from_multi_file(path, calculate_normals=False))
        m = mesh.Mesh(np.concatenate([q.data for q in parts]), calculate_normals=False) if parts else None
    else:
        m = mesh.Mesh.from_file(path, calculate_normals=False)
    diffs = []
    if d["triangles"] != len(m.vectors):
        diffs.append(f"triangles {d['triangles']} vs numpy-stl {len(m.vectors)}")
    for i, t in enumerate(d["triangles_listed"]):
        for j in range(3):
            if not all(close(t["v"][j][k], float(m.vectors[i][j][k]), 1e-5) for k in range(3)):
                diffs.append(f"triangle {i} vertex {j}: {t['v'][j]} vs {m.vectors[i][j].tolist()}")
                break
        if t["normal"] and not all(close(t["normal"][k], float(m.normals[i][k]), 1e-5) for k in range(3)):
            diffs.append(f"triangle {i} normal {t['normal']} vs {m.normals[i].tolist()}")
        if len(diffs) > 10:
            break
    if d["bounds"]:
        lo, hi = m.vectors.reshape(-1, 3).min(0).tolist(), m.vectors.reshape(-1, 3).max(0).tolist()
        if not all(close(d["bounds"]["min"][k], lo[k], 1e-5) and close(d["bounds"]["max"][k], hi[k], 1e-5) for k in range(3)):
            diffs.append(f"bounds {d['bounds']} vs {lo}..{hi}")
    tm = trimesh.load(path, force="mesh", process=False)
    if not close(d["surface_area"], float(tm.area), 1e-4):
        diffs.append(f"area {d['surface_area']} vs trimesh {tm.area}")
    tm2 = trimesh.load(path, force="mesh", process=False)
    tm2.merge_vertices(merge_tex=True, merge_norm=True, digits_vertex=12)
    vol_note = "volume not compared (open mesh: trimesh uses a divergence integral, a2t the tetra sum)"
    if tm2.is_watertight:
        sv = float(trimesh.triangles.mass_properties(tm.triangles, skip_inertia=True)["volume"])
        vol_note = f"volume {sv:.6g}"
        if not close(d["signed_volume"], sv, 1e-4):
            diffs.append(f"signed volume {d['signed_volume']} vs trimesh {sv}")
    if d["topology"].get("closed") is not None and d["topology"]["closed"] != bool(tm2.is_watertight):
        diffs.append(f"closed {d['topology']['closed']} vs trimesh watertight {tm2.is_watertight}")
    if isinstance(d["unique_vertices"], int) and d["unique_vertices"] != len(tm2.vertices):
        diffs.append(f"unique vertices {d['unique_vertices']} vs trimesh merged {len(tm2.vertices)}")
    nm = d["normals"]
    # independent normal-vs-winding check with numpy
    import numpy as np
    v = m.vectors.astype(np.float64)
    cr = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])
    n = m.normals.astype(np.float64)
    ln = np.linalg.norm(cr, axis=1) * np.linalg.norm(n, axis=1)
    ok = ln > 1e-12 * 0 + 0
    cosv = np.where(ok, (cr * n).sum(1) / np.where(ok, ln, 1), 1)
    flipped = int(((cosv < -0.5) & (np.linalg.norm(cr, axis=1) > 1e-12) & (np.linalg.norm(n, axis=1) > 0)).sum())
    if flipped != nm["opposite_to_winding"]:
        diffs.append(f"normals against winding {nm['opposite_to_winding']} vs numpy {flipped}")
    return ("DIFF" if diffs else "OK"), diffs or [f"{d['triangles']} triangles, area {d['surface_area']}, {vol_note}, "
                                                  f"closed={d['topology'].get('closed')}, {d['unique_vertices']} unique vertices, {flipped} flipped normals"]


# ---------------------------------------------------------------- PLY
def check_ply(path):
    from plyfile import PlyData
    try:
        ref = PlyData.read(path)
    except Exception as e:  # noqa: BLE001
        return "SKIP", [f"plyfile cannot read it: {type(e).__name__}: {str(e)[:120]}"]
    import a2t.formats.mesh3d as M
    old = M.MAX_INLINE_VALUES
    M.MAX_INLINE_VALUES = 10 ** 9          # inline everything for the comparison
    try:
        rep = convert_file(path)
    finally:
        M.MAX_INLINE_VALUES = old
    d = rep.data
    diffs = []
    mine = {e["name"]: e for e in d["elements"]}
    nvals = 0
    for el in ref.elements:
        e = mine.get(el.name)
        if e is None:
            diffs.append(f"element {el.name} missing")
            continue
        if e["count"] != el.count:
            diffs.append(f"{el.name}: count {e['count']} vs {el.count}")
        names = [p["name"] for p in e["properties"]]
        if names != [p.name for p in el.properties]:
            diffs.append(f"{el.name}: properties {names} vs {[p.name for p in el.properties]}")
            continue
        rows = e.get("rows") or []
        if len(rows) != len(el.data):
            diffs.append(f"{el.name}: {len(rows)} rows decoded vs {len(el.data)}")
        for i, (r, rr) in enumerate(zip(rows, el.data)):
            for j, p in enumerate(el.properties):
                a, b = r[j], rr[p.name]
                if hasattr(b, "tolist"):
                    b = b.tolist()
                nvals += len(b) if isinstance(b, list) else 1
                if isinstance(b, list):
                    if len(a) != len(b) or not all(close(x, y, 1e-6) for x, y in zip(a, b)):
                        diffs.append(f"{el.name}[{i}].{p.name}: {a} vs {b}")
                elif not close(a, b, 1e-6):
                    diffs.append(f"{el.name}[{i}].{p.name}: {a} vs {b}")
            if len(diffs) > 10:
                break
    return ("DIFF" if diffs else "OK"), diffs or [f"{len(ref.elements)} elements, {nvals} values equal"]


# ---------------------------------------------------------------- COLLADA
def check_dae(path):
    import collada
    try:
        ref = collada.Collada(path, ignore=[collada.common.DaeUnsupportedError, collada.common.DaeBrokenRefError,
                                            collada.common.DaeIncompleteError, collada.common.DaeMalformedError])
    except Exception as e:  # noqa: BLE001
        return "SKIP", [f"pycollada cannot read it: {type(e).__name__}: {str(e)[:120]}"]
    rep = convert_file(path)
    d = rep.data
    if not ref.geometries and d["geometries"] and any("decimal comma" in w for w in rep.warnings):
        return "SKIP", ["pycollada drops every geometry of a decimal-comma file (a2t reads them with a warning)"]
    diffs = []

    def eq(what, a, b):
        if a != b:
            diffs.append(f"{what}: {a} vs pycollada {b}")

    eq("geometries", len(d["geometries"]), len(ref.geometries))
    for g, rg in zip(d["geometries"], ref.geometries):
        prims = [p for p in g.get("primitives", [])]
        eq(f"{g.get('id')} primitive count", len(prims), len(rg.primitives))
        # tristrips/trifans: COLLADA count = strips, pycollada len = triangles -> compare the other kinds only
        mine = sorted(int(p["count"]) for p in prims if (p.get("count") or "").isdigit() and p["type"] not in ("tristrips", "trifans", "linestrips"))
        theirs = sorted(len(p) for p, q in zip(rg.primitives, prims) if q["type"] not in ("tristrips", "trifans", "linestrips"))
        eq(f"{g.get('id')} primitive sizes", mine, theirs)
        if g.get("position_count") is not None:
            vs = [p.vertex for p in rg.primitives if getattr(p, "vertex", None) is not None]
            if vs:
                eq(f"{g.get('id')} positions", g["position_count"], len(vs[0]))
    eq("materials", len(d["materials"]), len(ref.materials))
    eq("effects", len(d["effects"]), len(ref.effects))
    eq("cameras (distinct ids)", len({c["id"] for c in d["cameras"]}), len(ref.cameras))
    eq("lights (distinct ids)", len({c["id"] for c in d["lights"]}), len(ref.lights))
    eq("images", len(d["images"]), len(ref.images))

    def count(ns):
        return sum(1 + count(n.get("children", [])) for n in ns)

    def rcount(nodes):
        return sum(1 + rcount(n.children) for n in nodes if isinstance(n, collada.scene.Node) and not isinstance(n, collada.scene.NodeNode))

    eq("visual scene nodes", sum(count(v["nodes"]) for v in d["visual_scenes"]), sum(rcount(s.nodes) for s in ref.scenes))
    return ("DIFF" if diffs else "OK"), diffs or ["geometries/primitives/materials/effects/cameras/lights/nodes agree"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--blender-fbx", default=os.environ.get("A2T_BLENDER_FBX"))
    ap.add_argument("files", nargs="+")
    a = ap.parse_args()
    bad = 0
    tally = {}
    for p in a.files:
        ext = os.path.splitext(p)[1].lower()
        try:
            if ext == ".fbx":
                st, msg = check_fbx(p, a.blender_fbx)
            elif ext == ".stl":
                st, msg = check_stl(p)
            elif ext == ".ply":
                st, msg = check_ply(p)
            elif ext == ".dae":
                st, msg = check_dae(p)
            else:
                continue
        except Exception as e:  # noqa: BLE001
            st, msg = "DIFF", [f"crosscheck crashed: {type(e).__name__}: {e}"]
        tally[st] = tally.get(st, 0) + 1
        bad += st == "DIFF"
        print(f"{st:4} {p}: " + "; ".join(msg[:8]))
    print("summary:", tally)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
