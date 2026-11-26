"""Unity Mesh / Sprite render-data decoding (stdlib only) for ``formats.unity``.

* ``VertexData``: channels (stream, offset, format, dimension) -> per-stream layout (Unity 5+: streams packed one
  after another, each 16-byte aligned; Unity 4: explicit ``m_Streams``; Unity 3: ``m_Streams[0..3]``), every channel
  decoded per vertex with the right format table (Unity < 2017 VertexChannelFormat, 2017-2018 VertexFormat2017,
  2019+ VertexFormat; chosen by the version string, else by channel count) and semantic (14 channels = 2018.2+
  layout incl. 8 UV sets + blend weights/indices; 8 channels = Unity 5-2018.1; 6 = Unity 4).
* index buffer (16-bit, or 32-bit with ``m_IndexFormat`` 1 / ``m_Use16BitIndices`` 0), submeshes (first index,
  count, topology, base vertex, bounds) -> faces; triangle strips de-stripped (degenerates skipped, winding alternated),
  quads kept as quads, lines/points listed.
* ``m_CompressedMesh`` (PackedBitVectors: vertices, UVs (+ m_UVInfo), normals + signs, tangents + signs, float colours,
  bone weights/indices, triangles).
* skinning: bone weights / indices from the 2019+ vertex channels, Unity < 2019 ``m_Skin`` (BoneWeights4) or the
  compressed mesh; bones (name hashes, paths resolved through an Avatar's ``m_TOS`` when one is in the file, bind
  poses as 4x4 row-major matrices), root bone hash; blend shapes (``m_Shapes`` channels -> frames with weights and
  vertex ranges in the JSON, every vertex delta in a separate CSV via ``blend_shape_csv``).
* Output: JSON summary (layout, streams, channels with value ranges, submeshes, bounds) + an OBJ text (positions,
  first UV set, normals; ``g submesh_N`` groups; coordinates exactly as stored: Unity is left-handed, nothing is
  mirrored) + a CSV with every decoded channel per vertex (raw stored values; normalised ints not rescaled).
"""
from __future__ import annotations

import math
import struct

MAX_TEXT_VERTICES = 500_000      # OBJ / CSV children are only written up to this many vertices (raw data always kept)
MAX_TEXT_INDICES = 3_000_000

# format tables: code -> (name, struct char)
_F_OLD = {0: ("Float", "f"), 1: ("Float16", "e"), 2: ("Color", "B"), 3: ("Byte", "B"), 4: ("UInt32", "I")}
_F_2017 = {0: ("Float", "f"), 1: ("Float16", "e"), 2: ("Color", "B"), 3: ("UNorm8", "B"), 4: ("SNorm8", "b"),
           5: ("UNorm16", "H"), 6: ("SNorm16", "h"), 7: ("UInt8", "B"), 8: ("SInt8", "b"), 9: ("UInt16", "H"),
           10: ("SInt16", "h"), 11: ("UInt32", "I"), 12: ("SInt32", "i")}
_F_2019 = {0: ("Float", "f"), 1: ("Float16", "e"), 2: ("UNorm8", "B"), 3: ("SNorm8", "b"), 4: ("UNorm16", "H"),
           5: ("SNorm16", "h"), 6: ("UInt8", "B"), 7: ("SInt8", "b"), 8: ("UInt16", "H"), 9: ("SInt16", "h"),
           10: ("UInt32", "I"), 11: ("SInt32", "i")}
_SEM_14 = ("position", "normal", "tangent", "color", "uv0", "uv1", "uv2", "uv3", "uv4", "uv5", "uv6", "uv7",
           "blend_weight", "blend_indices")
_SEM_8 = ("position", "normal", "color", "uv0", "uv1", "uv2", "uv3", "tangent")
_SEM_6 = ("position", "normal", "color", "uv0", "uv1", "tangent")
TOPOLOGY = {0: "triangles", 1: "triangle_strip", 2: "quads", 3: "lines", 4: "line_strip", 5: "points"}


def _major(uver):
    try:
        return int(str(uver).split(".")[0])
    except ValueError:
        return 0


def _format_table(uver, nch):
    m = _major(uver)
    if m >= 2019:
        return _F_2019, "VertexFormat (2019+)"
    if m >= 2017:
        return _F_2017, "VertexFormat2017"
    if m:
        return _F_OLD, "VertexChannelFormat (< 2017)"
    return (_F_2019, "VertexFormat (2019+, guessed from 14 channels)") if nch >= 14 else (_F_OLD, "VertexChannelFormat (guessed)")


def _blob(x):
    """bytes of a decoded TypelessData / vector<UInt8> (Blob, {"bytes": Blob}, list of ints)."""
    if x is None:
        return None
    if hasattr(x, "data") and isinstance(getattr(x, "data"), (bytes, bytearray)):
        return bytes(x.data)
    if isinstance(x, dict):
        for k in ("bytes", "data", "Array"):
            if k in x:
                return _blob(x[k])
        return None
    if isinstance(x, (bytes, bytearray)):
        return bytes(x)
    if isinstance(x, list) and all(isinstance(i, int) and 0 <= i < 256 for i in x[:64]):
        try:
            return bytes(x)
        except ValueError:
            return None
    return None


def f32(x):
    """shortest decimal that round-trips as float32."""
    if isinstance(x, int):
        return str(x)
    if x != x or x in (math.inf, -math.inf):
        return repr(x)
    try:
        want = struct.pack("<f", x)
    except OverflowError:
        return repr(x)
    for p in range(1, 10):
        s = "%.*g" % (p, x)
        if struct.pack("<f", float(s)) == want:
            if "e" in s and 1e-4 <= abs(float(s)) < 1e16:   # '5e+01' -> '50' (same value, no exponent)
                s = repr(float(s))
                s = s[:-2] if s.endswith(".0") else s
            return s
    return repr(x)


def layout(vd, uver, vertex_count=None):
    """VertexData -> (channels list, streams list, notes). channels: dict(index, semantic, stream, offset, format code,
    format name, char, dimension); streams: dict(index, offset, stride, channel_mask)."""
    chans = vd.get("m_Channels")
    notes = []
    vc = vertex_count if vertex_count is not None else vd.get("m_VertexCount") or 0
    if not isinstance(chans, list):
        chans = []
    nch = len(chans)
    sem = _SEM_14 if nch >= 14 else _SEM_8 if nch >= 7 else _SEM_6
    table, tname = _format_table(uver, nch)
    out = []
    for i, c in enumerate(chans):
        if not isinstance(c, dict):
            continue
        dim = int(c.get("dimension", 0)) & 0xF
        if not dim:
            continue
        code = int(c.get("format", 0))
        name, ch = table.get(code, (f"unknown({code})", None))
        # colour in Unity < 2018 8-channel layout: kChannelFormatColor is 4 x UNorm8 even when dimension says 1
        if sem is not _SEM_14 and i == 2 and name == "Color":
            dim = 4
        out.append({"index": i, "semantic": sem[i] if i < len(sem) else f"channel{i}", "stream": int(c.get("stream", 0)),
                    "offset": int(c.get("offset", 0)), "format_code": code, "format": name, "char": ch, "dimension": dim})
    streams = []
    raw_streams = vd.get("m_Streams")
    if isinstance(raw_streams, list) and raw_streams and isinstance(raw_streams[0], dict) and "stride" in raw_streams[0]:
        for s, st in enumerate(raw_streams):
            streams.append({"index": s, "offset": int(st.get("offset", 0)), "stride": int(st.get("stride", 0)),
                            "channel_mask": int(st.get("channelMask", 0))})
        notes.append("explicit m_Streams (Unity 4 layout)")
    elif not out and any(k.startswith("m_Streams[") for k in vd):   # Unity 3: m_Streams[0..3] + fixed channel formats
        for s in range(4):
            st = vd.get(f"m_Streams[{s}]")
            if not isinstance(st, dict):
                continue
            streams.append({"index": s, "offset": int(st.get("offset", 0)), "stride": int(st.get("stride", 0)),
                            "channel_mask": int(st.get("channelMask", 0))})
            o = 0
            for i, (nm, fc, d) in enumerate((("position", 0, 3), ("normal", 0, 3), ("color", 2, 4), ("uv0", 0, 2),
                                              ("uv1", 0, 2), ("tangent", 0, 4))):
                if st.get("channelMask", 0) >> i & 1:
                    fn, ch = _F_OLD[fc]
                    out.append({"index": i, "semantic": nm, "stream": s, "offset": o, "format_code": fc, "format": fn,
                                "char": ch, "dimension": d})
                    o += d * struct.calcsize(ch)
        notes.append("m_Streams[0..3] (Unity 3 layout, fixed channel formats)")
    else:
        off = 0
        for s in range(1 + max((c["stream"] for c in out), default=-1)):
            stride, mask = 0, 0
            for c in out:
                if c["stream"] == s and c["char"]:
                    stride += c["dimension"] * struct.calcsize(c["char"])
                    mask |= 1 << c["index"]
            streams.append({"index": s, "offset": off, "stride": stride, "channel_mask": mask})
            off = (off + vc * stride + 15) & ~15
    return out, streams, tname, notes


def read_channels(data, chans, streams, vc, e="<"):
    """-> {semantic: list of tuples}; raises ValueError when the data is too short."""
    res = {}
    for c in chans:
        if not c["char"] or c["stream"] >= len(streams):
            continue
        st = streams[c["stream"]]
        fmt = struct.Struct(e + f"{c['dimension']}{c['char']}")
        base, stride = st["offset"] + c["offset"], st["stride"]
        if vc and base + (vc - 1) * stride + fmt.size > len(data):
            raise ValueError(f"vertex data too short for channel {c['semantic']} ({len(data)} bytes)")
        res[c["semantic"]] = [fmt.unpack_from(data, base + i * stride) for i in range(vc)]
    return res


# ---------------------------------------------------------------- compressed mesh
def _unpack_ints(pv, start=0, count=None):
    bs = int(pv.get("m_BitSize") or 0)
    data = _blob(pv.get("m_Data")) or b""
    n = int(pv.get("m_NumItems") or 0) if count is None else count
    if bs == 0:
        return [0] * n
    big = int.from_bytes(data, "little")
    mask = (1 << bs) - 1
    if (start + n) * bs > len(data) * 8:
        raise ValueError("PackedBitVector data too short")
    return [(big >> ((start + i) * bs)) & mask for i in range(n)]


def _unpack_floats(pv, start=0, count=None):
    bs = int(pv.get("m_BitSize") or 0)
    n = int(pv.get("m_NumItems") or 0) if count is None else count
    st, rg = float(pv.get("m_Start") or 0.0), float(pv.get("m_Range") or 0.0)
    if bs == 0:
        return [st] * n
    scale = rg / ((1 << bs) - 1)
    return [x * scale + st for x in _unpack_ints(pv, start, n)]


def _groups(lst, k):
    return [tuple(lst[i:i + k]) for i in range(0, len(lst) - k + 1, k)]


def _norm3(x, y):
    zz = 1 - x * x - y * y
    if zz >= 0:
        return x, y, math.sqrt(zz)
    ln = math.sqrt(x * x + y * y)
    return (x / ln, y / ln, 0.0) if ln > 1e-5 else (0.0, 0.0, 0.0)


def decompress(cm, uver):
    """m_CompressedMesh -> ({semantic: tuples}, indices list | None, vertex count)."""
    attrs = {}
    pv = cm.get("m_Vertices") or {}
    vc = int(pv.get("m_NumItems") or 0) // 3
    if vc:
        attrs["position"] = _groups(_unpack_floats(pv), 3)
    uv = cm.get("m_UV") or {}
    if int(uv.get("m_NumItems") or 0):
        info = cm.get("m_UVInfo") or 0
        if info:
            src = 0
            for ch in range(8):
                bits = (info >> (ch * 4)) & 15
                if bits & 4:
                    dim = 1 + (bits & 3)
                    attrs[f"uv{ch}"] = _groups(_unpack_floats(uv, src, vc * dim), dim)
                    src += vc * dim
        else:
            attrs["uv0"] = _groups(_unpack_floats(uv, 0, vc * 2), 2)
            if int(uv["m_NumItems"]) >= vc * 4:
                attrs["uv1"] = _groups(_unpack_floats(uv, vc * 2, vc * 2), 2)
    nm = cm.get("m_Normals") or {}
    if int(nm.get("m_NumItems") or 0):
        signs = _unpack_ints(cm.get("m_NormalSigns") or {})
        out = []
        for (x, y), s in zip(_groups(_unpack_floats(nm), 2), signs):
            x, y, z = _norm3(x, y)
            out.append((x, y, z if s else -z))
        attrs["normal"] = out
    tg = cm.get("m_Tangents") or {}
    if int(tg.get("m_NumItems") or 0):
        signs = _groups(_unpack_ints(cm.get("m_TangentSigns") or {}), 2)
        out = []
        for (x, y), (sz, sw) in zip(_groups(_unpack_floats(tg), 2), signs):
            x, y, z = _norm3(x, y)
            out.append((x, y, z if sz else -z, 1.0 if sw > 0 else -1.0))
        attrs["tangent"] = out
    fc = cm.get("m_FloatColors") or {}
    if isinstance(fc, dict) and int(fc.get("m_NumItems") or 0):
        attrs["color"] = _groups(_unpack_floats(fc), 4)
    col = cm.get("m_Colors") or {}
    if isinstance(col, dict) and int(col.get("m_NumItems") or 0):
        attrs["color"] = [((c >> 24) & 255, (c >> 16) & 255, (c >> 8) & 255, c & 255) for c in _unpack_ints(col)]
    wt = cm.get("m_Weights") or {}
    if int(wt.get("m_NumItems") or 0):
        ws = _unpack_ints(wt)
        bi = iter(_unpack_ints(cm.get("m_BoneIndices") or {}))
        weights, idx = [[0.0] * 4 for _ in range(vc)], [[0] * 4 for _ in range(vc)]
        v = j = tot = 0
        for w in ws:
            if v >= vc:
                break
            weights[v][j], idx[v][j] = w / 31, next(bi, 0)
            j += 1
            tot += w
            if tot >= 31:
                v, j, tot = v + 1, 0, 0
            elif j == 3:
                weights[v][3], idx[v][3] = (31 - tot) / 31, next(bi, 0)
                v, j, tot = v + 1, 0, 0
        attrs["blend_weight"] = [tuple(x) for x in weights]
        attrs["blend_indices"] = [tuple(x) for x in idx]
    tri = cm.get("m_Triangles") or {}
    indices = _unpack_ints(tri) if int(tri.get("m_NumItems") or 0) else None
    return attrs, indices, vc


# ---------------------------------------------------------------- faces / text
def faces(indices, submeshes, idx_size):
    """-> list of (submesh index, topology name, list of index tuples)."""
    out = []
    for si, sm in enumerate(submeshes):
        if not isinstance(sm, dict):
            continue
        first = int(sm.get("firstByte", 0)) // idx_size
        cnt = int(sm.get("indexCount", 0))
        topo = TOPOLOGY.get(int(sm.get("topology", 0)), f"topology{sm.get('topology')}")
        base = int(sm.get("baseVertex", 0) or 0)
        ix = [i + base for i in indices[first:first + cnt]]
        if topo == "triangles":
            f = _groups(ix, 3)
        elif topo == "triangle_strip":
            f = []
            for k in range(len(ix) - 2):
                a, b, c = ix[k:k + 3]
                if a != b and a != c and b != c:
                    f.append((b, a, c) if k & 1 else (a, b, c))
        elif topo == "quads":
            f = _groups(ix, 4)
        elif topo == "lines":
            f = _groups(ix, 2)
        elif topo == "line_strip":
            f = [tuple(ix)] if ix else []
        else:
            f = [(i,) for i in ix]
        out.append((si, topo, f))
    return out


def _fmt_num(x):
    return f32(x) if isinstance(x, float) else str(x)


def obj_text(name, attrs, face_groups, header=()):
    pos = attrs.get("position") or []
    uv = attrs.get("uv0")
    nrm = attrs.get("normal")
    L = [f"# {name}: Unity mesh exported by anything2text (coordinates as stored; Unity is left-handed, not mirrored)"]
    L += [f"# {h}" for h in header]
    L.append(f"o {name}")
    L += ["v " + " ".join(_fmt_num(c) for c in p[:3]) for p in pos]
    if uv:
        L += ["vt " + " ".join(_fmt_num(c) for c in t[:2]) for t in uv]
    if nrm:
        L += ["vn " + " ".join(_fmt_num(c) for c in n_[:3]) for n_ in nrm]
    n = len(pos)

    def ref(i, key="f"):
        i1 = i + 1
        if key == "p":
            return str(i1)
        if key == "l":
            return f"{i1}/{i1}" if uv else str(i1)
        if uv and nrm:
            return f"{i1}/{i1}/{i1}"
        if uv:
            return f"{i1}/{i1}"
        if nrm:
            return f"{i1}//{i1}"
        return str(i1)
    for si, topo, fl in face_groups:
        L.append(f"g submesh_{si}")
        L.append(f"# topology {topo}, {len(fl)} primitives")
        key = "f" if topo in ("triangles", "triangle_strip", "quads") else "l" if topo in ("lines", "line_strip") else "p"
        for f in fl:
            if all(0 <= i < n for i in f):
                L.append(key + " " + " ".join(ref(i, key) for i in f))
            else:
                L.append("# out-of-range " + key + " " + " ".join(str(i) for i in f))
    return "\n".join(L) + "\n"


def csv_text(attrs, vc):
    cols, getters = ["vertex"], []
    for sem, vals in attrs.items():
        d = len(vals[0]) if vals else 0
        for k in range(d):
            cols.append(f"{sem}.{'xyzw'[k] if d <= 4 else k}" if not sem.startswith(("color",)) else f"{sem}.{'rgba'[k]}")
            getters.append((vals, k))
    L = [",".join(cols)]
    for i in range(vc):
        L.append(",".join([str(i)] + [_fmt_num(v[i][k]) if i < len(v) else "" for v, k in getters]))
    return "\n".join(L) + "\n"


def _ranges(attrs):
    out = {}
    for sem, vals in attrs.items():
        if vals:
            d = len(vals[0])
            out[sem] = {"min": [min(v[k] for v in vals) for k in range(d)], "max": [max(v[k] for v in vals) for k in range(d)]}
    return out


def decode_mesh(v, uver, e="<", stream_data=None, kind="Mesh", bone_names=None):
    """Mesh (or SpriteRenderData) type-tree dict -> (info dict, obj text | None, csv text | None)."""
    info, attrs, fg = decode_arrays(v, uver, e, stream_data, bone_names)
    vc = info.get("vertex_count") or 0
    obj = csv = None
    if attrs.get("position") and vc <= MAX_TEXT_VERTICES:
        hdr = [f"{vc} vertices, channels: " + ", ".join(sorted(attrs)), f"format table: {info.get('format_table')}"]
        obj = obj_text(str(v.get("m_Name") or kind), attrs, fg, hdr)
        if set(attrs) - {"position", "uv0", "normal"}:
            csv = csv_text(attrs, vc)
    elif vc > MAX_TEXT_VERTICES:
        info["text_children"] = f"skipped ({vc} vertices > {MAX_TEXT_VERTICES}); raw vertex data kept"
    return info, obj, csv


def decode_arrays(v, uver, e="<", stream_data=None, bone_names=None):
    """-> (info dict, {semantic: list of tuples}, face groups [(submesh, topology, primitives)])."""
    info = {}
    vd = v.get("m_VertexData") if isinstance(v.get("m_VertexData"), dict) else {}
    vc = int(vd.get("m_VertexCount") or 0)
    chans, streams, tname, notes = layout(vd, uver, vc)
    data = None
    for k in ("m_DataSize", "data", "m_Data"):
        data = _blob(vd.get(k)) if k in vd else None
        if data:
            break
    if not data and stream_data:
        data = stream_data
        notes.append("vertex data from m_StreamData")
    attrs = {}
    if vc > MAX_TEXT_VERTICES:
        notes.append(f"{vc} vertices > {MAX_TEXT_VERTICES}: channels not decoded (raw vertex data kept)")
    elif vc and data and chans:
        attrs = read_channels(data, chans, streams, vc, e)
    info["vertex_count"] = vc
    info["format_table"] = tname
    info["channels"] = [{k: c[k] for k in ("index", "semantic", "stream", "offset", "format", "dimension")} for c in chans]
    info["streams"] = streams
    if data is not None:
        info["vertex_data_bytes"] = len(data)
    if notes:
        info["layout_notes"] = notes
    # legacy direct arrays (Unity 3/4 meshes, old sprites)
    for key, sem in (("m_Vertices", "position"), ("m_Normals", "normal"), ("m_UV", "uv0"), ("m_UV1", "uv1"), ("m_Tangents", "tangent")):
        arr = v.get(key)
        if sem not in attrs and isinstance(arr, list) and arr and isinstance(arr[0], dict):
            attrs[sem] = [tuple(a.get(c, 0.0) for c in "xyzw" if c in a) for a in arr]
    sw = skin_weights(v) if "blend_weight" not in attrs else None
    if sw:
        attrs["blend_weight"], attrs["blend_indices"] = sw
    cm = v.get("m_CompressedMesh")
    cindices = None
    if isinstance(cm, dict) and int(v.get("m_MeshCompression") or 0) or (isinstance(cm, dict) and not attrs
                                                                          and int((cm.get("m_Vertices") or {}).get("m_NumItems") or 0)):
        cattrs, cindices, cvc = decompress(cm, uver)
        for k, val in cattrs.items():
            attrs.setdefault(k, val)
        if cvc and not vc:
            vc = info["vertex_count"] = cvc
        info["compressed_mesh"] = {"vertex_count": cvc, "channels": sorted(cattrs), "triangle_indices": len(cindices or [])}
    if not vc and attrs.get("position"):
        vc = info["vertex_count"] = len(attrs["position"])
    # indices
    use32 = False
    if v.get("m_Use16BitIndices") is not None:
        use32 = not v["m_Use16BitIndices"]
    elif v.get("m_IndexFormat") is not None:
        use32 = int(v["m_IndexFormat"]) == 1
    ib = _blob(v.get("m_IndexBuffer"))
    isz = 4 if use32 else 2
    if cindices is not None and not ib:
        indices, isz = cindices, 2
        info["index_source"] = "m_CompressedMesh.m_Triangles"
    elif ib:
        n = len(ib) // isz
        indices = list(struct.unpack_from(f"{e}{n}{'I' if use32 else 'H'}", ib)) if n <= MAX_TEXT_INDICES else None
        info["index_buffer"] = {"format": "UInt32" if use32 else "UInt16", "count": n, "bytes": len(ib)}
    elif isinstance(v.get("indices"), list):          # old SpriteRenderData
        indices = [int(i) for i in v["indices"]]
        info["index_buffer"] = {"format": "UInt16 (list)", "count": len(indices)}
    else:
        indices = []
    subs = v.get("m_SubMeshes") if isinstance(v.get("m_SubMeshes"), list) else []
    fg = faces(indices or [], subs, isz) if indices is not None else []
    info["submeshes"] = []
    for (si, topo, fl), sm in zip(fg, [s for s in subs if isinstance(s, dict)]):
        d = {"index": si, "topology": topo, "first_index": int(sm.get("firstByte", 0)) // isz,
             "index_count": int(sm.get("indexCount", 0)), "base_vertex": sm.get("baseVertex", 0),
             "first_vertex": sm.get("firstVertex"), "vertex_count": sm.get("vertexCount"), "primitives": len(fl)}
        if isinstance(sm.get("localAABB"), dict):
            d["bounds"] = _aabb(sm["localAABB"])
        info["submeshes"].append(d)
    if isinstance(v.get("m_LocalAABB"), dict):
        info["bounds"] = _aabb(v["m_LocalAABB"])
    if attrs:
        info["attribute_ranges"] = _ranges(attrs)
    for k in ("m_BindPose", "m_BoneNameHashes"):
        if isinstance(v.get(k), list) and v[k]:
            info[k[2:].lower() + "_count"] = len(v[k])
    sk = skin_info(v, bone_names)
    if sk:
        info["skin"] = sk
    bs = blend_shapes(v)
    if bs:
        info["blend_shapes"] = bs
    return info, attrs, fg


MAX_BONES = 4096
MAX_SHAPE_ROWS = 2_000_000


def _vec3(d):
    return tuple(d.get(c, 0.0) for c in "xyz") if isinstance(d, dict) else (0.0, 0.0, 0.0)


def skin_weights(v):
    """Unity < 2019 ``m_Skin`` (vector<BoneWeights4>) -> (weights, indices) tuples per vertex, or None."""
    sk = v.get("m_Skin")
    if not (isinstance(sk, list) and sk and isinstance(sk[0], dict)):
        return None
    return ([tuple(float(b.get(f"weight[{k}]", 0.0)) for k in range(4)) for b in sk],
            [tuple(int(b.get(f"boneIndex[{k}]", 0)) for k in range(4)) for b in sk])


def skin_info(v, bone_names=None):
    """Bones (index, name hash, resolved Avatar path, bind pose 4x4 row-major), root bone hash, skin source."""
    bp = v.get("m_BindPose") if isinstance(v.get("m_BindPose"), list) else []
    hs = v.get("m_BoneNameHashes") if isinstance(v.get("m_BoneNameHashes"), list) else []
    out = {}
    n = max(len(bp), len(hs))
    if n:
        bones = []
        for i in range(min(n, MAX_BONES)):
            b = {"index": i}
            if i < len(hs):
                b["name_hash"] = hs[i]
                if bone_names and hs[i] in bone_names:
                    b["path"] = bone_names[hs[i]]
                    b["name"] = bone_names[hs[i]].rsplit("/", 1)[-1]
            if i < len(bp) and isinstance(bp[i], dict):
                b["bind_pose"] = [[bp[i].get(f"e{r}{c}") for c in range(4)] for r in range(4)]
            bones.append(b)
        out["bones"] = bones
        if n > MAX_BONES:
            out["bones_truncated"] = f"{n} bones, first {MAX_BONES} listed"
    rh = v.get("m_RootBoneNameHash")
    if isinstance(rh, int) and (rh or n):
        out["root_bone_name_hash"] = rh
        if bone_names and rh in bone_names:
            out["root_bone_path"] = bone_names[rh]
    if skin_weights(v):
        out["weights_source"] = "m_Skin (BoneWeights4 per vertex; blend_weight / blend_indices in the vertex CSV)"
    vb = v.get("m_VariableBoneCountWeights")
    if isinstance(vb, dict) and isinstance(vb.get("m_Data"), (list, dict)) and vb["m_Data"]:
        d = vb["m_Data"]
        out["variable_bone_count_weights"] = d.get("count") if isinstance(d, dict) else len(d)
    return out


def blend_shapes(v):
    """``m_Shapes`` (Unity 5+: vertices / shapes / channels / fullWeights) -> channel / frame summary."""
    sh = v.get("m_Shapes")
    if not isinstance(sh, dict):
        return None
    shapes = sh.get("shapes") if isinstance(sh.get("shapes"), list) else []
    chans = sh.get("channels") if isinstance(sh.get("channels"), list) else []
    weights = sh.get("fullWeights") if isinstance(sh.get("fullWeights"), list) else []
    verts = sh.get("vertices") if isinstance(sh.get("vertices"), list) else []
    if not (shapes or chans):
        return None
    out = {"channel_count": len(chans), "shape_count": len(shapes), "vertex_deltas": len(verts), "channels": []}
    for c in chans:
        if not isinstance(c, dict):
            continue
        fi, fc = int(c.get("frameIndex") or 0), int(c.get("frameCount") or 0)
        frames = []
        for k in range(fi, fi + fc):
            sp = shapes[k] if 0 <= k < len(shapes) and isinstance(shapes[k], dict) else {}
            frames.append({"shape": k, "weight": weights[k] if 0 <= k < len(weights) else None,
                           "first_vertex": sp.get("firstVertex"), "vertex_count": sp.get("vertexCount"),
                           "has_normals": sp.get("hasNormals"), "has_tangents": sp.get("hasTangents")})
        out["channels"].append({"name": c.get("name"), "name_hash": c.get("nameHash"), "frames": frames})
    return out


def blend_shape_csv(v):
    """Per blend-shape-frame vertex deltas as CSV text (channel, frame, weight, vertex index, position / normal /
    tangent deltas), or None."""
    sh = v.get("m_Shapes")
    if not isinstance(sh, dict) or not isinstance(sh.get("vertices"), list) or not sh["vertices"]:
        return None
    shapes = sh.get("shapes") if isinstance(sh.get("shapes"), list) else []
    weights = sh.get("fullWeights") if isinstance(sh.get("fullWeights"), list) else []
    verts = sh["vertices"]
    L = ["channel,frame,weight,vertex,dx,dy,dz,dnx,dny,dnz,dtx,dty,dtz"]
    rows = 0
    for c in sh.get("channels") or []:
        if not isinstance(c, dict):
            continue
        fi, fc = int(c.get("frameIndex") or 0), int(c.get("frameCount") or 0)
        name = str(c.get("name", "")).replace('"', '""')
        for f, k in enumerate(range(fi, fi + fc)):
            sp = shapes[k] if 0 <= k < len(shapes) and isinstance(shapes[k], dict) else {}
            a = int(sp.get("firstVertex") or 0)
            w = weights[k] if 0 <= k < len(weights) else ""
            for bv in verts[a:a + int(sp.get("vertexCount") or 0)]:
                if not isinstance(bv, dict) or rows >= MAX_SHAPE_ROWS:
                    continue
                vals = _vec3(bv.get("vertex")) + _vec3(bv.get("normal")) + _vec3(bv.get("tangent"))
                L.append(f'"{name}",{f},{_fmt_num(w) if w != "" else ""},{bv.get("index")},' + ",".join(_fmt_num(x) for x in vals))
                rows += 1
    return "\n".join(L) + "\n" if rows else None


def _aabb(a):
    c, x = a.get("m_Center") or {}, a.get("m_Extent") or {}
    return {"center": [c.get(k) for k in "xyz"], "extent": [x.get(k) for k in "xyz"]}


SPRITE_PACKING_ROTATION = {0: "none", 1: "flip_horizontal", 2: "flip_vertical", 3: "rotate_180", 4: "rotate_90"}


def sprite_info(v):
    """Sprite fields -> dict (rect, pivot, ppu, border, packing, texture / atlas references)."""
    def r4(d, keys="xywh"):
        if not isinstance(d, dict):
            return None
        return [d.get({"w": "width", "h": "height"}.get(k, k), d.get(k)) for k in keys]
    rd = v.get("m_RD") if isinstance(v.get("m_RD"), dict) else {}
    out = {"rect": r4(v.get("m_Rect")), "offset": r4(v.get("m_Offset"), "xy"), "pivot": r4(v.get("m_Pivot"), "xy"),
           "pixels_to_units": v.get("m_PixelsToUnits"), "border": r4(v.get("m_Border"), "xyzw"),
           "extrude": v.get("m_Extrude"), "is_polygon": v.get("m_IsPolygon")}
    if isinstance(rd.get("texture"), dict):
        out["texture"] = {"file_id": rd["texture"].get("m_FileID"), "path_id": rd["texture"].get("m_PathID")}
    if isinstance(rd.get("alphaTexture"), dict) and rd["alphaTexture"].get("m_PathID"):
        out["alpha_texture"] = {"file_id": rd["alphaTexture"].get("m_FileID"), "path_id": rd["alphaTexture"].get("m_PathID")}
    if isinstance(v.get("m_SpriteAtlas"), dict) and v["m_SpriteAtlas"].get("m_PathID"):
        out["sprite_atlas"] = {"file_id": v["m_SpriteAtlas"].get("m_FileID"), "path_id": v["m_SpriteAtlas"].get("m_PathID")}
    if isinstance(v.get("m_AtlasTags"), list) and v["m_AtlasTags"]:
        out["atlas_tags"] = v["m_AtlasTags"]
    if rd:
        out["texture_rect"] = r4(rd.get("textureRect"))
        out["texture_rect_offset"] = r4(rd.get("textureRectOffset"), "xy")
        if isinstance(rd.get("atlasRectOffset"), dict):
            out["atlas_rect_offset"] = r4(rd.get("atlasRectOffset"), "xy")
        s = rd.get("settingsRaw")
        if isinstance(s, int):
            out["settings"] = {"raw": s, "packed": bool(s & 1), "packing_mode": "rectangle" if s >> 1 & 1 else "tight",
                               "packing_rotation": SPRITE_PACKING_ROTATION.get(s >> 2 & 15, s >> 2 & 15),
                               "mesh_type": "full_rect" if s >> 6 & 1 else "tight"}
        if isinstance(rd.get("uvTransform"), dict):
            out["uv_transform"] = r4(rd["uvTransform"], "xyzw")
        if rd.get("downscaleMultiplier") is not None:
            out["downscale_multiplier"] = rd["downscaleMultiplier"]
    ps = v.get("m_PhysicsShape")
    if isinstance(ps, list) and ps:
        out["physics_shape"] = {"paths": len(ps), "points": sum(len(p) for p in ps if isinstance(p, list))}
    return out
