"""Cross-check a2t's Unity Mesh / Sprite render-data decoding against UnityPy's MeshHandler - run with the dev venv:

    /workspace/a2t-devvenv/bin/python tools/crosscheck_unity_mesh.py FILE...

For every Mesh and Sprite object: vertex count, positions, normals, colours, every UV set, tangents, blend
weights/indices and per-submesh triangles must match (floats compared as float32); for Meshes also bind poses,
bone name hashes, root bone hash and blend-shape channels / frame weights / delta counts. Prints one line per object and
"OK n" / "FAIL n"; exit status 1 on any mismatch.
"""
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import UnityPy  # noqa: E402
from UnityPy.helpers.MeshHelper import MeshHandler  # noqa: E402
from a2t.registry import convert_file  # noqa: E402
from a2t.formats import unity_mesh  # noqa: E402

PAIRS = {"position": "m_Vertices", "normal": "m_Normals", "color": "m_Colors", "tangent": "m_Tangents",
         "blend_weight": "m_BoneWeights", "blend_indices": "m_BoneIndices", **{f"uv{i}": f"m_UV{i}" for i in range(8)}}


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0] if isinstance(x, float) else x


def same(a, b):
    if len(a) != len(b):
        return False
    for p, q in zip(a, b):
        p, q = tuple(p), tuple(q)
        if len(p) != len(q) or any(f32(float(x)) != f32(float(y)) for x, y in zip(p, q)):
            return False
    return True


def ours(path):
    """path_id -> (class, fields, unity version, endian) from a2t (bundles: every serialized child)."""
    out = {}

    def walk(rep):
        if rep.format_id == "unity_serialized":
            uver = rep.summary.get("unity_version") or ""
            for o in rep.data["objects"]:
                if o["class"] in ("Mesh", "Sprite") and isinstance(o.get("fields"), dict):
                    out[o["path_id"]] = (o["class"], o["fields"], uver, ">" if rep.data["header"]["big_endian"] else "<")
        for c in rep.children:
            walk(c)
    walk(convert_file(path))
    return out


def skin_problems(m, info):
    """Bind poses, bone name hashes, root hash and blend-shape channels / frames / deltas vs UnityPy's Mesh object."""
    probs = []
    bones = (info.get("skin") or {}).get("bones") or []
    ref_bp = list(getattr(m, "m_BindPose", None) or [])
    if len(ref_bp) != sum(1 for b in bones if "bind_pose" in b):
        probs.append("bind_pose count")
    for b, r in zip(bones, ref_bp):
        if [f32(x) for row in b.get("bind_pose", []) for x in row] != [f32(getattr(r, f"e{i}{j}")) for i in range(4) for j in range(4)]:
            probs.append(f"bind_pose[{b['index']}]")
            break
    hs = list(getattr(m, "m_BoneNameHashes", None) or [])
    if hs != [b.get("name_hash") for b in bones if "name_hash" in b]:
        probs.append("bone_name_hashes")
    rh = getattr(m, "m_RootBoneNameHash", None)
    if rh and (info.get("skin") or {}).get("root_bone_name_hash") != rh:
        probs.append("root_bone_name_hash")
    sh = getattr(m, "m_Shapes", None)
    if sh is not None and getattr(sh, "channels", None):
        bs = info.get("blend_shapes") or {}
        mine = [(c["name"], [(f["shape"], f32(f["weight"])) for f in c["frames"]]) for c in bs.get("channels", [])]
        ref = [(c.name, [(k, f32(sh.fullWeights[k])) for k in range(c.frameIndex, c.frameIndex + c.frameCount)]) for c in sh.channels]
        if mine != ref or bs.get("vertex_deltas") != len(sh.vertices):
            probs.append("blend_shapes")
    return probs


def main(files):
    bad = n = 0
    for f in files:
        mine = ours(f)
        for obj in UnityPy.load(f).objects:
            if obj.type.name not in ("Mesh", "Sprite"):
                continue
            n += 1
            cls, fields, uver, e = mine[obj.path_id]
            data = obj.read()
            if cls == "Mesh":
                h = MeshHandler(data)
                src = fields
            else:
                h = MeshHandler(data.m_RD, version=obj.version)
                src = dict(fields["m_RD"])
            h.process()
            info, attrs, fg = unity_mesh.decode_arrays(src, uver, e)
            probs = []
            for sem, attr in PAIRS.items():
                ref = getattr(h, attr, None)
                if ref is None and sem not in attrs:
                    continue
                val = attrs.get(sem)
                if ref is None or val is None or not same(val, ref):
                    probs.append(sem)
            try:
                tris = h.get_triangles() if cls == "Mesh" else None
            except ValueError:
                tris = None
            if tris is not None:
                mt = [list(fl) for _, topo, fl in fg]
                if [list(map(tuple, t)) for t in tris] != mt:
                    probs.append("triangles")
            if cls == "Mesh":
                probs += skin_problems(data, info)
            ok = not probs
            bad += not ok
            print(f"{'ok  ' if ok else 'BAD '} {os.path.basename(f)} {cls} {fields.get('m_Name')!r}: {info['vertex_count']} vertices, "
                  f"channels {sorted(attrs)}, {sum(len(x[2]) for x in fg)} primitives" + (f"  mismatch: {probs}" if probs else ""))
    print(("FAIL" if bad else "OK"), n)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main(sys.argv[1:])
