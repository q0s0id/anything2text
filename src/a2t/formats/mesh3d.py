"""Mesh / interchange 3D formats: STL (ASCII + binary), PLY (ascii / binary little / big endian), COLLADA .dae, 3DS.

STL: solids (names), triangle count, bounds, surface area + signed volume, unique vertices, normal sanity (zero /
non-unit / disagreeing with the winding), degenerate triangles, attribute bytes (VisCAM/SolidView RGB555 colours),
binary files whose header starts with "solid" are detected by the exact size 84 + 50*n. Triangles are listed
within a budget; the rest stays as raw bytes / text.

PLY: header (format, comments, obj_info, elements with scalar and list properties), every element decoded
generically; vertex bounds, normals/colours/uv present, face counts by size, out-of-range indices. Element data is
inlined within a budget, otherwise column min/max + the element bytes as stored.

COLLADA: asset (contributors, tool, dates, unit, up_axis), every library_* summarised (geometries with sources /
primitives / counts, materials -> effects with shading values, images, cameras, lights, controllers (skin/morph),
animations with keyframe counts and time ranges), visual scene node tree with transforms and instances.

3DS: full chunk tree (id, name, offset, length), version, mesh objects (vertex/face/uv counts, bounds, local
matrix, face materials, smoothing), materials (colours, shininess, transparency, texture maps), lights, cameras,
keyframer nodes and tracks; unknown chunks raw.
"""
from __future__ import annotations

import math
import re
import struct

from .. import budget
from ..core import Blob, Coverage, Report
from ..markdown import esc, table
from ..registry import register

MAX_LIST_TRIS = 2000          # triangles listed per STL file
MAX_TRIS = budget.MAX_TABLE_ENTRIES * 5
MAX_UNIQUE = 2_000_000        # vertices put in the dedup set
MAX_EDGE_TRIS = 1_000_000     # triangles analysed for open / non-manifold edges
MAX_INLINE_VALUES = 50_000    # PLY scalar values inlined per file
MAX_PLY_ROWS = budget.MAX_TABLE_ENTRIES * 5
MAX_CHUNKS = 200_000


def _r(x):
    if isinstance(x, float):
        return round(x, 6) if math.isfinite(x) else str(x)
    if isinstance(x, (list, tuple)):
        return [_r(v) for v in x]
    return x


def _bounds(lo, hi):
    if lo[0] > hi[0]:
        return None
    return {"min": _r(lo), "max": _r(hi), "size": _r([hi[i] - lo[i] for i in range(3)])}


# ------------------------------------------------------------------------------------------------ STL

class _TriStats:
    def __init__(self):
        self.n = 0
        self.lo, self.hi = [math.inf] * 3, [-math.inf] * 3
        self.area = 0.0
        self.vol = 0.0
        self.degenerate = 0
        self.zero_normals = 0
        self.nonunit_normals = 0
        self.flipped_normals = 0
        self.nonfinite = 0
        self.unique = set()
        self.unique_capped = False
        self.listed = []
        self.edges = {}

    def add(self, nrm, a, b, c, extra=None):
        self.n += 1
        if not all(math.isfinite(x) for x in (*a, *b, *c)):
            self.nonfinite += 1
            return
        for v in (a, b, c):
            for i in range(3):
                if v[i] < self.lo[i]:
                    self.lo[i] = v[i]
                if v[i] > self.hi[i]:
                    self.hi[i] = v[i]
            if len(self.unique) < MAX_UNIQUE:
                self.unique.add(v)
            elif v not in self.unique:
                self.unique_capped = True
        u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        w = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
        cr = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
        ln = math.sqrt(cr[0] ** 2 + cr[1] ** 2 + cr[2] ** 2)
        self.area += ln / 2
        self.vol += (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6
        if ln <= 1e-12 or a == b or b == c or a == c:
            self.degenerate += 1
        if self.n <= MAX_EDGE_TRIS:
            for p, q in ((a, b), (b, c), (c, a)):
                k = (p, q) if p < q else (q, p)
                self.edges[k] = self.edges.get(k, 0) + 1
        if nrm is not None and all(math.isfinite(x) for x in nrm):
            nl = math.sqrt(nrm[0] ** 2 + nrm[1] ** 2 + nrm[2] ** 2)
            if nl == 0:
                self.zero_normals += 1
            else:
                if abs(nl - 1) > 1e-3:
                    self.nonunit_normals += 1
                if ln > 1e-12 and (nrm[0] * cr[0] + nrm[1] * cr[1] + nrm[2] * cr[2]) / (nl * ln) < -0.5:
                    self.flipped_normals += 1
        if len(self.listed) < MAX_LIST_TRIS:
            t = {"normal": _r(list(nrm)) if nrm is not None else None, "v": [_r(list(a)), _r(list(b)), _r(list(c))]}
            if extra:
                t.update(extra)
            self.listed.append(t)

    def out(self):
        if self.n <= MAX_EDGE_TRIS:
            bnd = sum(1 for v in self.edges.values() if v == 1)
            nonman = sum(1 for v in self.edges.values() if v > 2)
            topo = {"edges": len(self.edges), "boundary_edges": bnd, "non_manifold_edges": nonman,
                    "closed": bnd == 0 and nonman == 0 and self.n > 0,
                    "note": "edges keyed by exact vertex coordinates (all triangles incl. degenerate); signed_volume is "
                            "origin-independent only for a closed mesh"}
        else:
            topo = {"not_analysed": f"more than {MAX_EDGE_TRIS} triangles"}
        return {"triangles": self.n, "bounds": _bounds(self.lo, self.hi), "topology": topo,
                "unique_vertices": len(self.unique) if not self.unique_capped else f">= {len(self.unique)} (budget)",
                "surface_area": _r(self.area), "signed_volume": _r(self.vol),
                "degenerate_triangles": self.degenerate, "non_finite_triangles": self.nonfinite,
                "normals": {"zero": self.zero_normals, "non_unit": self.nonunit_normals, "opposite_to_winding": self.flipped_normals}}


def _floats(parts):
    try:
        return tuple(float(x) for x in parts)
    except ValueError:
        return None


class StlConverter:
    id = "stl"
    name = "STL stereolithography mesh"
    extensions = (".stl",)
    description = ("ASCII and binary STL (binary files starting with 'solid' detected by size): solids, triangle count, bounds, "
                   "area/volume, unique vertices, normal sanity, degenerate triangles, attribute bytes / colours.")

    def sniff(self, head, path):
        ext = path.lower().endswith(".stl")
        if head[:5].lower() == b"solid":
            t = head[:4096]
            if b"facet" in t and b"vertex" in t or (b"endsolid" in t and b"\0" not in t):
                return 0.9
            if len(head) >= 84 and len(head) < 65536 and len(head) == 84 + 50 * struct.unpack_from("<I", head, 80)[0]:
                return 0.8
            return 0.4 if ext else 0.0
        if len(head) >= 84 and len(head) < 65536 and len(head) == 84 + 50 * struct.unpack_from("<I", head, 80)[0] and len(head) > 84:
            return 0.6 if ext else 0.35
        return 0.5 if ext else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        is_bin = False
        if len(data) >= 84:
            cnt = struct.unpack_from("<I", data, 80)[0]
            if 84 + 50 * cnt == len(data):
                is_bin = True
        if not is_bin and data[:5].lower() != b"solid":
            is_bin = True
        if is_bin:
            self.binary(data, rep, opts)
        else:
            self.ascii(data, rep, opts)
        return rep

    def binary(self, data, rep, opts):
        cov = Coverage(len(data))
        if len(data) < 84:
            rep.errors.append({"converter": self.id, "error": f"binary STL header truncated ({len(data)} bytes)"})
            rep.unparsed.append(Blob(data, 0, "truncated STL"))
            return
        hdr = data[:80]
        cnt = struct.unpack_from("<I", data, 80)[0]
        avail = (len(data) - 84) // 50
        n = min(cnt, avail, MAX_TRIS)
        if cnt != avail:
            rep.warn(f"header declares {cnt} triangles, file holds {avail} complete records" +
                     (f" + {(len(data) - 84) % 50} extra bytes" if (len(data) - 84) % 50 else ""))
        if n < min(cnt, avail):
            budget.note(rep, "STL triangles decoded", MAX_TRIS, kept="raw bytes")
        st = _TriStats()
        attrs = {}
        colored = 0
        unp = struct.Struct("<12fH")
        magics_color = None
        htxt = hdr.split(b"\0", 1)[0].decode("latin-1")
        m = re.search(rb"COLOR=(.)(.)(.)(.)", hdr)
        if m:
            magics_color = list(hdr[m.start(1):m.start(1) + 4])
        for i in range(n):
            vals = unp.unpack_from(data, 84 + 50 * i)
            at = vals[12]
            extra = None
            if at:
                attrs[at] = attrs.get(at, 0) + 1
                if at & 0x8000:
                    colored += 1
            if at and len(st.listed) < MAX_LIST_TRIS:
                extra = {"attribute": at}
            st.add(vals[0:3], vals[3:6], vals[6:9], vals[9:12], extra)
        cov.mark(0, 84 + 50 * n, "header + triangles")
        D = {"encoding": "binary", "header_text": htxt, "header": Blob(hdr, 0, "80-byte header"),
             "declared_triangles": cnt, **st.out(),
             "attribute_bytes": {"nonzero": sum(attrs.values()), "distinct_values": len(attrs),
                                 "most_common": sorted(attrs.items(), key=lambda kv: -kv[1])[:16],
                                 "rgb555_colored_triangles (bit 15 set, VisCAM/SolidView)": colored}}
        if htxt.lower().startswith("solid"):
            D["note"] = "header starts with 'solid' but the size matches a binary STL exactly"
        if magics_color:
            D["materialise_header_color_rgba"] = magics_color
        D["triangles_listed"] = st.listed
        if n > len(st.listed):
            D["triangle_records"] = Blob(data[84:84 + 50 * n], 84, f"{n} triangle records (50 bytes each; first {len(st.listed)} listed)")
        rep.data = D
        for a, b in cov.gaps():
            rep.unparsed.append(Blob(data[a:b], a, "bytes after the triangle records"))
        self.finish(rep, D, opts)

    def ascii(self, data, rep, opts):
        text = data.decode("utf-8", "replace")
        solids, cur, st_all = [], None, _TriStats()
        bad, state, verts, nrm = [], None, [], None
        unknown = {}
        for ln, line in enumerate(text.splitlines(), 1):
            parts = line.split()
            if not parts:
                continue
            k = parts[0].lower()
            if k == "solid":
                cur = {"name": line.strip()[5:].strip(), "line": ln, "facets": 0, "endsolid": None}
                if len(solids) < 10000:
                    solids.append(cur)
            elif k == "endsolid":
                if cur is not None:
                    cur["endsolid"] = line.strip()[8:].strip()
                    cur["end_line"] = ln
                cur = None
            elif k == "facet":
                nrm = _floats(parts[2:5]) if len(parts) >= 5 and parts[1].lower() == "normal" else None
                if nrm is None:
                    len(bad) < 50 and bad.append({"line": ln, "text": line.strip()[:120]})
                verts = []
            elif k == "vertex":
                v = _floats(parts[1:4]) if len(parts) >= 4 else None
                if v is None:
                    len(bad) < 50 and bad.append({"line": ln, "text": line.strip()[:120]})
                else:
                    verts.append(v)
            elif k == "endfacet":
                if len(verts) == 3:
                    if st_all.n >= MAX_TRIS:
                        budget.note(rep, "STL triangles decoded", MAX_TRIS, kept="full text")
                        break
                    st_all.add(nrm, *verts)
                    if cur is not None:
                        cur["facets"] += 1
                    else:
                        rep.warn(f"line {ln}: facet outside solid ... endsolid") if len(rep.warnings) < 100 else None
                else:
                    len(bad) < 50 and bad.append({"line": ln, "text": f"facet with {len(verts)} vertices"})
                verts, nrm = [], None
            elif k in ("outer", "endloop"):
                pass
            else:
                unknown[k[:40]] = unknown.get(k[:40], 0) + 1
        if cur is not None:
            rep.warn(f"solid {cur['name']!r} has no endsolid (truncated?)")
        D = {"encoding": "ascii", "solids": solids, **st_all.out(), "malformed": bad, "unknown_keywords": dict(list(unknown.items())[:50]),
             "triangles_listed": st_all.listed, "text": Blob(data, 0, "STL text (full)")}
        rep.data = D
        self.finish(rep, D, opts)

    def finish(self, rep, D, opts):
        rep.summary.update({"encoding": D["encoding"], "triangles": D["triangles"], "bounds": D["bounds"],
                            "unique_vertices": D["unique_vertices"], "surface_area": D["surface_area"],
                            "signed_volume": D["signed_volume"], "degenerate_triangles": D["degenerate_triangles"],
                            "closed": D["topology"].get("closed")})
        if D["encoding"] == "ascii":
            rep.summary["solids"] = [s["name"] for s in D["solids"][:50]]
        else:
            rep.summary["header_text"] = D["header_text"]
        nm = D["normals"]
        if nm["opposite_to_winding"]:
            rep.warn(f"{nm['opposite_to_winding']} facet normals point against the vertex winding")
        if D["degenerate_triangles"]:
            rep.warn(f"{D['degenerate_triangles']} degenerate (zero-area) triangles")
        rows = [{"#": i, "normal": t["normal"], "v1": t["v"][0], "v2": t["v"][1], "v3": t["v"][2], **({"attr": t["attribute"]} if "attribute" in t else {})}
                for i, t in enumerate(D["triangles_listed"][:200])]
        if rows:
            rep.markdown_sections.append((f"Triangles (first {len(rows)} of {D['triangles']})", table(rows, opts)))


register(StlConverter)


# ------------------------------------------------------------------------------------------------ PLY

PLY_TYPES = {"char": "b", "int8": "b", "uchar": "B", "uint8": "B", "short": "h", "int16": "h", "ushort": "H", "uint16": "H",
             "int": "i", "int32": "i", "uint": "I", "uint32": "I", "float": "f", "float32": "f", "double": "d", "float64": "d"}


class PlyConverter:
    id = "ply"
    name = "PLY polygon file (Stanford)"
    extensions = (".ply",)
    description = ("ascii / binary_little_endian / binary_big_endian: header elements + scalar/list properties, comments, obj_info, "
                   "every element decoded; vertex bounds, normals/colours/uv, face sizes, index range checks.")

    def sniff(self, head, path):
        if head[:4] in (b"ply\n", b"ply\r") and b"format " in head[:200]:
            return 1.0
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        cov = Coverage(len(data))
        m = re.search(rb"end_header[ \t]*(\r\n|\n|\r)", data[:1 << 20])
        if not m:
            rep.errors.append({"converter": self.id, "error": "no end_header line in the first 1 MiB"})
            rep.unparsed.append(Blob(data, 0, "PLY (header not terminated)"))
            return rep
        htxt = data[:m.end()].decode("latin-1")
        cov.mark(0, m.end(), "header")
        fmt, ver, comments, obj_info, elements, hbad = None, None, [], [], [], []
        for ln, line in enumerate(re.split(r"\r\n|\n|\r", htxt), 1):
            p = line.split()
            if not p or ln == 1:
                continue
            k = p[0]
            if k == "format" and len(p) >= 2:
                fmt, ver = p[1], (p[2] if len(p) > 2 else None)
            elif k == "comment":
                comments.append(line[7:].strip())
            elif k == "obj_info":
                obj_info.append(line[8:].strip())
            elif k == "element" and len(p) >= 3:
                try:
                    cnt = int(p[2])
                except ValueError:
                    cnt = 0
                    hbad.append({"line": ln, "text": line[:120]})
                elements.append({"name": p[1], "count": cnt, "properties": []})
            elif k == "property" and elements:
                if len(p) >= 5 and p[1] == "list":
                    elements[-1]["properties"].append({"name": p[4], "list": True, "count_type": p[2], "type": p[3]})
                elif len(p) >= 3:
                    elements[-1]["properties"].append({"name": p[2], "type": p[1]})
                else:
                    hbad.append({"line": ln, "text": line[:120]})
            elif k != "end_header":
                hbad.append({"line": ln, "text": line[:120]})
        for e in elements:
            for pr in e["properties"]:
                for tk in ("type", "count_type"):
                    if tk in pr and pr[tk] not in PLY_TYPES:
                        rep.errors.append({"converter": self.id, "error": f"element {e['name']}: unknown property type {pr[tk]!r}"})
        D = {"format": fmt, "version": ver, "comments": comments, "obj_info": obj_info, "header_problems": hbad,
             "header": htxt, "elements": []}
        rep.data = D
        body = m.end()
        self.inline_left = MAX_INLINE_VALUES
        pos = body
        if fmt == "ascii":
            pos = self.ascii(data, body, elements, D, rep)
            D["text"] = Blob(data[body:], body, "PLY ascii body (full)")
            cov.mark(body, len(data) - body, "ascii body")
        elif fmt in ("binary_little_endian", "binary_big_endian"):
            pos = self.binary(data, body, elements, D, rep, "<" if fmt == "binary_little_endian" else ">")
            cov.mark(body, pos - body, "binary body")
        else:
            rep.errors.append({"converter": self.id, "error": f"unknown PLY format {fmt!r}"})
        for a, b in cov.gaps():
            rep.unparsed.append(Blob(data[a:b], a, "bytes after the last PLY element"))
        self.semantics(rep, D, opts)
        return rep

    def _elem_out(self, e, rows, decoded, raw_blob, rep):
        props = e["properties"]
        out = {"name": e["name"], "count": e["count"], "properties": props, "decoded": decoded}
        cols = {}
        for j, pr in enumerate(props):
            if pr.get("list"):
                sizes = {}
                for r in rows:
                    if j < len(r) and isinstance(r[j], list):
                        sizes[len(r[j])] = sizes.get(len(r[j]), 0) + 1
                cols[pr["name"]] = {"list_sizes": dict(sorted(sizes.items())[:64])}
            else:
                vals = [r[j] for r in rows if j < len(r) and isinstance(r[j], (int, float)) and (not isinstance(r[j], float) or math.isfinite(r[j]))]
                cols[pr["name"]] = {"min": _r(min(vals)), "max": _r(max(vals))} if vals else {}
        out["columns"] = cols
        nvals = sum(len(r[j]) if isinstance(r[j], list) else 1 for r in rows for j in range(len(r)))
        if nvals <= self.inline_left:
            self.inline_left -= nvals
            out["rows"] = [[_r(x) for x in r] for r in rows]
        else:
            budget.note(rep, "PLY element values inlined", MAX_INLINE_VALUES, kept="column summary + stored bytes")
            out["rows_first"] = [[_r(x) for x in r] for r in rows[:16]]
            out["raw"] = raw_blob if raw_blob is not None else "values are in the PLY ascii body blob"
        return out, rows

    def ascii(self, data, body, elements, D, rep):
        text = data[body:].decode("latin-1")
        toks = text.split()
        i = 0
        self.rows = {}
        for e in elements:
            rows = []
            n = min(e["count"], MAX_PLY_ROWS)
            if e["count"] > MAX_PLY_ROWS:
                budget.note(rep, "PLY rows decoded", MAX_PLY_ROWS, kept="full text", element=e["name"])
            ok = True
            for _ in range(n):
                row = []
                for pr in e["properties"]:
                    try:
                        if pr.get("list"):
                            c = int(toks[i]); i += 1
                            if c < 0 or i + c > len(toks):
                                raise ValueError(f"bad list length {c}")
                            row.append([self._num(t, pr["type"]) for t in toks[i:i + c]]); i += c
                        else:
                            row.append(self._num(toks[i], pr["type"])); i += 1
                    except (IndexError, ValueError) as ex:
                        rep.errors.append({"converter": self.id, "error": f"element {e['name']} row {len(rows)}: {ex or 'unexpected end of data'}"})
                        ok = False
                        break
                if not ok:
                    break
                rows.append(row)
            out, rows = self._elem_out(e, rows, len(rows), None, rep)
            D["elements"].append(out)
            self.rows[e["name"]] = (e, rows)
            if not ok:
                break
        if getattr(self, "type_mismatch", 0):
            D["non_integer_values_in_integer_properties"] = self.type_mismatch
            rep.warn(f"{self.type_mismatch} non-integer values in integer-typed properties (kept as floats)")
        if i < len(toks):
            D["extra_tokens_after_elements"] = len(toks) - i
            rep.warn(f"{len(toks) - i} tokens after the declared elements")
        return len(data)

    def _num(self, t, typ):
        if len(t) > 64:
            raise ValueError(f"number token of {len(t)} characters")
        if PLY_TYPES.get(typ) in ("f", "d"):
            return float(t)
        try:
            return int(t)
        except ValueError:
            v = float(t)
            self.type_mismatch = getattr(self, "type_mismatch", 0) + 1
            return v

    def binary(self, data, body, elements, D, rep, bo):
        pos = body
        self.rows = {}
        for e in elements:
            props = e["properties"]
            if any(PLY_TYPES.get(pr["type"]) is None or (pr.get("list") and PLY_TYPES.get(pr["count_type"]) is None) for pr in props):
                rep.errors.append({"converter": self.id, "error": f"element {e['name']}: unknown property type, rest not decoded"})
                break
            start = pos
            rows = []
            n = min(e["count"], MAX_PLY_ROWS)
            if e["count"] > MAX_PLY_ROWS:
                budget.note(rep, "PLY rows decoded", MAX_PLY_ROWS, kept="raw bytes", element=e["name"])
            ok = True
            if not any(pr.get("list") for pr in props):
                s = struct.Struct(bo + "".join(PLY_TYPES[pr["type"]] for pr in props))
                avail = (len(data) - pos) // s.size if s.size else 0
                take = min(n, avail)
                if s.size:
                    rows = [list(t) for t in s.iter_unpack(data[pos:pos + take * s.size])]
                pos += take * s.size
                if take < n:
                    ok = False
                    rep.errors.append({"converter": self.id, "error": f"element {e['name']}: data ends after {take} of {n} rows"})
            else:
                plan = [(struct.Struct(bo + PLY_TYPES[pr["count_type"]]), PLY_TYPES[pr["type"]]) if pr.get("list")
                        else (struct.Struct(bo + PLY_TYPES[pr["type"]]), None) for pr in props]
                for _ in range(n):
                    row = []
                    try:
                        for cs, it in plan:
                            v = cs.unpack_from(data, pos)[0]
                            pos += cs.size
                            if it is not None:
                                if v < 0 or v > 1 << 20:
                                    raise ValueError(f"bad list length {v}")
                                ls = struct.Struct(bo + it * v)
                                row.append(list(ls.unpack_from(data, pos)))
                                pos += ls.size
                            else:
                                row.append(v)
                    except (struct.error, ValueError) as ex:
                        rep.errors.append({"converter": self.id, "error": f"element {e['name']} row {len(rows)}: {ex}"})
                        ok = False
                        break
                    rows.append(row)
            if not ok:
                pos = max(pos, start)
                pos = min(pos, len(data))
            f32 = [j for j, pr in enumerate(props) if PLY_TYPES[pr["type"]] == "f" and not pr.get("list")]
            if f32:
                from .fbx import f32 as _f
                for r in rows:
                    for j in f32:
                        r[j] = _f(r[j])
            out, rows = self._elem_out(e, rows, len(rows), Blob(data[start:pos], start, f"element {e['name']} as stored"), rep)
            D["elements"].append(out)
            self.rows[e["name"]] = (e, rows)
            if not ok:
                break
        return pos

    def semantics(self, rep, D, opts):
        rows = getattr(self, "rows", {})
        S = {"format": D["format"], "elements": {e["name"]: e["count"] for e in D["elements"]}, "comments": D["comments"][:20],
             "obj_info": D["obj_info"][:20]}
        ve = rows.get("vertex")
        nv = None
        if ve:
            e, vr = ve
            names = [p["name"] for p in e["properties"]]
            nv = e["count"]
            S["vertices"] = nv
            if all(k in names for k in ("x", "y", "z")):
                ix = [names.index(k) for k in "xyz"]
                lo, hi = [math.inf] * 3, [-math.inf] * 3
                for r in vr:
                    for d, j in enumerate(ix):
                        v = r[j] if j < len(r) else None
                        if isinstance(v, (int, float)) and math.isfinite(v):
                            lo[d] = min(lo[d], v)
                            hi[d] = max(hi[d], v)
                S["bounds"] = _bounds(lo, hi)
            S["normals"] = all(k in names for k in ("nx", "ny", "nz"))
            S["colors"] = [k for k in ("red", "green", "blue", "alpha", "diffuse_red", "diffuse_green", "diffuse_blue", "r", "g", "b") if k in names]
            S["texcoords"] = [k for k in ("s", "t", "u", "v", "texture_u", "texture_v", "texture_s", "texture_t") if k in names]
            S["other_vertex_properties"] = [k for k in names if k not in ("x", "y", "z", "nx", "ny", "nz", *S["colors"], *S["texcoords"])]
        fe = rows.get("face")
        if fe:
            e, fr = fe
            j = next((k for k, p in enumerate(e["properties"]) if p.get("list") and p["name"] in ("vertex_indices", "vertex_index")), None)
            if j is not None:
                sizes, oob = {}, 0
                for r in fr:
                    if j < len(r):
                        ls = r[j]
                        sizes[len(ls)] = sizes.get(len(ls), 0) + 1
                        if nv is not None:
                            oob += sum(1 for x in ls if not 0 <= x < nv)
                S["faces"] = e["count"]
                S["face_sizes"] = {("triangles" if k == 3 else "quads" if k == 4 else f"{k}-gons"): c for k, c in sorted(sizes.items())}
                S["triangles_after_fan_triangulation"] = sum(c * max(0, k - 2) for k, c in sizes.items())
                if oob:
                    S["out_of_range_indices"] = oob
                    rep.warn(f"{oob} face indices point outside the vertex list")
            S["face_properties"] = [p["name"] for p in e["properties"]]
        D["semantics"] = S
        rep.summary.update(S)
        rep.markdown_sections.append(("Header", "```\n" + D["header"].strip()[:20000] + "\n```"))
        rows_md = [{"element": e["name"], "count": e["count"], "decoded": e["decoded"],
                    "properties": ", ".join((f"list<{p['count_type']},{p['type']}> " if p.get("list") else p["type"] + " ") + p["name"] for p in e["properties"])}
                   for e in D["elements"]]
        if rows_md:
            rep.markdown_sections.append(("Elements", table(rows_md, opts)))


register(PlyConverter)


# ------------------------------------------------------------------------------------------------ COLLADA

def _dae_floats(tokens, stats):
    out = []
    for x in tokens:
        try:
            out.append(float(x))
        except ValueError:
            if re.fullmatch(r"[-+]?\d+,\d+(?:[eE][-+]?\d+)?", x):
                out.append(float(x.replace(",", ".")))
                stats["decimal_comma"] = stats.get("decimal_comma", 0) + 1
            else:
                stats["not_a_number"] = stats.get("not_a_number", 0) + 1
    return out


class DaeConverter:
    id = "collada"
    name = "COLLADA 3D scene (.dae)"
    extensions = (".dae",)
    description = ("COLLADA XML: asset (tool, dates, unit, up axis), geometries (sources, primitives, counts), materials/effects, "
                   "images, cameras, lights, controllers (skin/morph), animations (keyframes, time ranges), visual scene node tree.")

    def sniff(self, head, path):
        t = head[:4096]
        if b"<COLLADA" in t:
            return 0.95
        if t[:2] in (b"\xff\xfe", b"\xfe\xff") and "<COLLADA".encode("utf-16-le" if t[:2] == b"\xff\xfe" else "utf-16-be") in t:
            return 0.95
        return 0.0

    def convert(self, data, path, opts) -> Report:
        from .office import ln, parse_xml
        rep = Report(self.id, self.name)
        raw = data
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            try:
                raw = data.decode("utf-16").encode("utf-8")
                raw = re.sub(rb"^\s*<\?xml[^>]*\?>", b'<?xml version="1.0" encoding="utf-8"?>', raw)
            except UnicodeDecodeError:
                pass
        root = parse_xml(raw, rep, "COLLADA document")
        for e in rep.errors:
            e["converter"] = self.id
        rep.data = D = {"text": Blob(data, 0, "COLLADA XML (full)")}
        if root is None:
            return rep
        self.ln = ln
        self.num_issues = {}
        D["version"] = root.get("version")
        D["namespace"] = root.tag[1:].split("}")[0] if root.tag.startswith("{") else None
        D["asset"] = self.asset(self.find(root, "asset"))
        ids = {}
        for el in root.iter():
            i = el.get("id")
            if i and len(ids) < 500000:
                ids[i] = el
        self.ids = ids
        libs = {}
        for lib in root:
            nm = ln(lib.tag)
            if nm.startswith("library_"):
                libs.setdefault(nm, []).append(lib)
        D["geometries"] = [self.geometry(g) for L in libs.get("library_geometries", []) for g in self.kids(L, "geometry")]
        D["materials"] = [self.material(m) for L in libs.get("library_materials", []) for m in self.kids(L, "material")]
        D["effects"] = [self.effect(e) for L in libs.get("library_effects", []) for e in self.kids(L, "effect")]
        D["images"] = [{"id": i.get("id"), "name": i.get("name"), "init_from": self.text(self.find(i, "init_from"), deep=True)}
                       for L in libs.get("library_images", []) for i in self.kids(L, "image")]
        D["cameras"] = [self.generic(c) for L in libs.get("library_cameras", []) for c in self.kids(L, "camera")]
        D["lights"] = [self.generic(c) for L in libs.get("library_lights", []) for c in self.kids(L, "light")]
        D["controllers"] = [self.controller(c) for L in libs.get("library_controllers", []) for c in self.kids(L, "controller")]
        D["animations"] = []
        for L in libs.get("library_animations", []):
            for a in self.kids(L, "animation"):
                self.animation(a, D["animations"], 0)
        D["animation_clips"] = [{"id": c.get("id"), "name": c.get("name"), "start": c.get("start"), "end": c.get("end"),
                                 "animations": [self.ln_url(i.get("url")) for i in self.kids(c, "instance_animation")]}
                                for L in libs.get("library_animation_clips", []) for c in self.kids(L, "animation_clip")]
        D["visual_scenes"] = [{"id": v.get("id"), "name": v.get("name"), "nodes": [self.node(n, 0) for n in self.kids(v, "node")]}
                              for L in libs.get("library_visual_scenes", []) for v in self.kids(L, "visual_scene")]
        D["library_nodes"] = [self.node(n, 0) for L in libs.get("library_nodes", []) for n in self.kids(L, "node")]
        sc = self.find(root, "scene")
        D["scene"] = {ln(c.tag): self.ln_url(c.get("url")) for c in sc} if sc is not None else None
        D["libraries"] = {k: sum(len(list(x)) for x in v) for k, v in libs.items()}
        if self.num_issues:
            D["number_problems"] = self.num_issues
            if self.num_issues.get("decimal_comma"):
                rep.warn(f"{self.num_issues['decimal_comma']} numbers use a decimal comma (locale-broken exporter); read as decimal point")
        self.summary(rep, D, opts)
        return rep

    # helpers
    def find(self, el, name):
        if el is None:
            return None
        for c in el:
            if self.ln(c.tag) == name:
                return c
        return None

    def kids(self, el, name):
        return [c for c in el if self.ln(c.tag) == name] if el is not None else []

    def text(self, el, deep=False):
        if el is None:
            return None
        if deep and len(el):
            return " ".join(t.strip() for t in el.itertext() if t.strip()) or None
        return (el.text or "").strip() or None

    @staticmethod
    def ln_url(u):
        return u[1:] if isinstance(u, str) and u.startswith("#") else u

    def asset(self, a):
        if a is None:
            return {}
        out = {}
        for c in a:
            nm = self.ln(c.tag)
            if nm == "contributor":
                out.setdefault("contributors", []).append({self.ln(x.tag): self.text(x) for x in c})
            elif nm == "unit":
                out["unit"] = {"name": c.get("name"), "meter": c.get("meter")}
            else:
                out[nm] = self.text(c, deep=True)
        return out

    def floats(self, el, limit=None):
        t = (el.text or "").split() if el is not None else []
        return t if limit is None else t[:limit]

    def geometry(self, g):
        out = {"id": g.get("id"), "name": g.get("name")}
        for kind in g:
            k = self.ln(kind.tag)
            out["type"] = k
            if k not in ("mesh", "convex_mesh"):
                out["children"] = [self.ln(c.tag) for c in kind][:50]
                continue
            srcs = []
            pos_src = None
            for s in self.kids(kind, "source"):
                fa = next((c for c in s if self.ln(c.tag).endswith("_array")), None)
                tc = self.find(s, "technique_common")
                acc = self.find(tc, "accessor") if tc is not None else None
                e = {"id": s.get("id"), "array": self.ln(fa.tag) if fa is not None else None,
                     "count": fa.get("count") if fa is not None else None,
                     "accessor": {"count": acc.get("count"), "stride": acc.get("stride"),
                                  "params": [p.get("name") for p in self.kids(acc, "param")]} if acc is not None else None}
                srcs.append(e)
                if fa is not None and acc is not None and [p.get("name") for p in self.kids(acc, "param")][:3] == ["X", "Y", "Z"] and pos_src is None:
                    pos_src = (s.get("id"), fa, acc)
            out["sources"] = srcs
            verts = self.find(kind, "vertices")
            vpos = None
            if verts is not None:
                out["vertices"] = {"id": verts.get("id"), "inputs": [{"semantic": i.get("semantic"), "source": self.ln_url(i.get("source"))} for i in self.kids(verts, "input")]}
                for i in self.kids(verts, "input"):
                    if i.get("semantic") == "POSITION":
                        vpos = self.ln_url(i.get("source"))
            prims = []
            for p in kind:
                pk = self.ln(p.tag)
                if pk not in ("triangles", "polylist", "polygons", "lines", "linestrips", "tristrips", "trifans"):
                    continue
                e = {"type": pk, "count": p.get("count"), "material": p.get("material"),
                     "inputs": [{"semantic": i.get("semantic"), "offset": i.get("offset"), "set": i.get("set"),
                                 "source": self.ln_url(i.get("source"))} for i in self.kids(p, "input")]}
                vc = self.find(p, "vcount")
                if vc is not None:
                    sizes = {}
                    for x in (vc.text or "").split()[:budget.MAX_TABLE_ENTRIES]:
                        sizes[x] = sizes.get(x, 0) + 1
                    e["polygon_sizes"] = {k2: sizes[k2] for k2 in sorted(sizes, key=lambda z: int(z) if z.isdigit() else 0)}
                e["p_elements"] = len(self.kids(p, "p"))
                e["index_values"] = sum(len((x.text or "").split()) for x in self.kids(p, "p"))
                prims.append(e)
            out["primitives"] = prims
            if vpos and vpos in self.ids:
                src = self.ids[vpos]
                fa = next((c for c in src if self.ln(c.tag) == "float_array"), None)
                if fa is not None:
                    vals = _dae_floats((fa.text or "").split()[:budget.MAX_TABLE_ENTRIES * 3], self.num_issues)
                    tc = self.find(src, "technique_common")
                    acc = self.find(tc, "accessor") if tc is not None else None
                    stride = int(acc.get("stride") or 3) if acc is not None and (acc.get("stride") or "3").isdigit() else 3
                    stride = max(stride, 3)
                    pts = [vals[i:i + 3] for i in range(0, len(vals) - 2, stride)]
                    if pts:
                        lo = [min(p[d] for p in pts) for d in range(3)]
                        hi = [max(p[d] for p in pts) for d in range(3)]
                        out["position_count"] = len(pts)
                        out["bounds"] = _bounds(lo, hi)
        return out

    def material(self, m):
        ie = self.find(m, "instance_effect")
        return {"id": m.get("id"), "name": m.get("name"), "effect": self.ln_url(ie.get("url")) if ie is not None else None}

    def effect(self, e):
        out = {"id": e.get("id"), "name": e.get("name")}
        prof = self.find(e, "profile_COMMON")
        if prof is None:
            out["profiles"] = [self.ln(c.tag) for c in e]
            return out
        out["params"] = {}
        for np_ in self.kids(prof, "newparam"):
            for c in np_:
                if self.ln(c.tag) == "surface":
                    out["params"][np_.get("sid")] = {"surface": self.text(self.find(c, "init_from"))}
                elif self.ln(c.tag).startswith("sampler"):
                    out["params"][np_.get("sid")] = {"sampler_source": self.text(self.find(c, "source"))}
        tech = self.find(prof, "technique")
        if tech is not None:
            for sh in tech:
                k = self.ln(sh.tag)
                if k in ("phong", "lambert", "blinn", "constant"):
                    out["shading"] = k
                    vals = {}
                    for prop in sh:
                        pn = self.ln(prop.tag)
                        col, fl, tex = self.find(prop, "color"), self.find(prop, "float"), self.find(prop, "texture")
                        if col is not None:
                            vals[pn] = [_r(float(x)) for x in self.floats(col) if re.fullmatch(r"[-+0-9.eE]+", x)]
                        elif fl is not None:
                            try:
                                vals[pn] = _r(float(fl.text))
                            except (TypeError, ValueError):
                                vals[pn] = fl.text
                        elif tex is not None:
                            vals[pn] = {"texture": tex.get("texture"), "texcoord": tex.get("texcoord")}
                    out["values"] = vals
        return out

    def generic(self, el, depth=0):
        out = {"id": el.get("id"), "name": el.get("name")} if depth == 0 else {}
        for c in el:
            k = self.ln(c.tag)
            if len(c):
                if depth < 6:
                    out[k] = self.generic(c, depth + 1)
            else:
                t = self.text(c)
                out[k] = t if not c.attrib else {"value": t, **c.attrib}
        return out

    def controller(self, c):
        out = {"id": c.get("id"), "name": c.get("name")}
        sk, mo = self.find(c, "skin"), self.find(c, "morph")
        if sk is not None:
            joints = None
            for s in self.kids(sk, "source"):
                na = self.find(s, "Name_array") or self.find(s, "IDREF_array")
                if na is not None and joints is None:
                    joints = (na.text or "").split()
            vw = self.find(sk, "vertex_weights")
            out["skin"] = {"source": self.ln_url(sk.get("source")), "bind_shape_matrix": self.floats(self.find(sk, "bind_shape_matrix"), 16),
                           "joints": joints[:2000] if joints else None, "joint_count": len(joints) if joints else 0,
                           "weighted_vertices": vw.get("count") if vw is not None else None}
        if mo is not None:
            out["morph"] = {"source": self.ln_url(mo.get("source")), "method": mo.get("method"),
                            "targets": [i.get("source") for t in self.kids(mo, "targets") for i in self.kids(t, "input")]}
        return out

    def animation(self, a, out, depth):
        if depth > 32 or len(out) > 20000:
            return
        samplers = {}
        for s in self.kids(a, "sampler"):
            inputs = {i.get("semantic"): self.ln_url(i.get("source")) for i in self.kids(s, "input")}
            e = {"inputs": inputs}
            src = self.ids.get(inputs.get("INPUT"))
            if src is not None:
                fa = next((c for c in src if self.ln(c.tag) == "float_array"), None)
                if fa is not None:
                    t = _dae_floats(self.floats(fa)[:budget.MAX_TABLE_ENTRIES], self.num_issues)
                    e["keyframes"] = len(t)
                    if t:
                        e["time_range"] = [_r(t[0]), _r(t[-1])]
            isrc = self.ids.get(inputs.get("INTERPOLATION"))
            if isrc is not None:
                na = next((c for c in isrc if self.ln(c.tag) == "Name_array"), None)
                if na is not None:
                    e["interpolations"] = sorted(set((na.text or "").split()))[:10]
            samplers[s.get("id")] = e
        for ch in self.kids(a, "channel"):
            smp = samplers.get(self.ln_url(ch.get("source")), {})
            out.append({"animation": a.get("id") or a.get("name"), "target": ch.get("target"), "keyframes": smp.get("keyframes"),
                        "time_range": smp.get("time_range"), "interpolations": smp.get("interpolations")})
        for sub in self.kids(a, "animation"):
            self.animation(sub, out, depth + 1)

    def node(self, n, depth):
        out = {"id": n.get("id"), "name": n.get("name"), "sid": n.get("sid"), "type": n.get("type") or "NODE"}
        if depth > budget.MAX_TREE_DEPTH:
            out["problem"] = "depth limit"
            return out
        tr = []
        for c in n:
            k = self.ln(c.tag)
            if k in ("translate", "rotate", "scale", "matrix", "lookat", "skew"):
                vals = []
                for x in (c.text or "").split()[:16]:
                    try:
                        vals.append(_r(float(x)))
                    except ValueError:
                        vals.append(x)
                tr.append({k: vals, **({"sid": c.get("sid")} if c.get("sid") else {})})
            elif k.startswith("instance_"):
                e = {"type": k[9:], "url": self.ln_url(c.get("url"))}
                if k == "instance_controller":
                    e["skeletons"] = [self.ln_url(self.text(s)) for s in self.kids(c, "skeleton")]
                bm = self.find(c, "bind_material")
                if bm is not None:
                    e["materials"] = {im.get("symbol"): self.ln_url(im.get("target")) for im in bm.iter() if self.ln(im.tag) == "instance_material"}
                out.setdefault("instances", []).append(e)
        if tr:
            out["transforms"] = tr
        kids = self.kids(n, "node")
        if kids:
            out["children"] = [self.node(k, depth + 1) for k in kids]
        return out

    def summary(self, rep, D, opts):
        a = D["asset"]
        tool = next((c.get("authoring_tool") for c in a.get("contributors", []) if c.get("authoring_tool")), None)
        prims = [p for g in D["geometries"] for p in g.get("primitives", [])]

        def count_nodes(ns):
            return sum(1 + count_nodes(n.get("children", [])) for n in ns)

        rep.summary.update({"version": D["version"], "authoring_tool": tool, "created": a.get("created"), "modified": a.get("modified"),
                            "unit": a.get("unit"), "up_axis": a.get("up_axis"), "geometries": len(D["geometries"]),
                            "positions": sum(g.get("position_count", 0) for g in D["geometries"]),
                            "primitives": sum(int(p["count"]) for p in prims if (p.get("count") or "").isdigit()),
                            "materials": len(D["materials"]), "effects": len(D["effects"]), "images": len(D["images"]),
                            "cameras": len(D["cameras"]), "lights": len(D["lights"]), "controllers": len(D["controllers"]),
                            "animation_channels": len(D["animations"]),
                            "scene_nodes": sum(count_nodes(v["nodes"]) for v in D["visual_scenes"]), "libraries": D["libraries"]})
        lines = []

        def walk(n, d):
            inst = ", ".join(f"{i['type']}:{i['url']}" for i in n.get("instances", []))
            trs = " ".join(f"{k}={v}" for t in n.get("transforms", []) for k, v in t.items() if k != "sid")
            lines.append("  " * d + f"- **{esc(n.get('name') or n.get('id') or '')}** ({n['type']}) {esc(trs)} {esc(inst)}".rstrip())
            for c in n.get("children", []):
                if len(lines) < 5000:
                    walk(c, d + 1)

        for v in D["visual_scenes"]:
            lines.append(f"Visual scene {esc(v.get('id') or '')}:")
            for n in v["nodes"]:
                walk(n, 1)
        if lines:
            rep.markdown_sections.append(("Scene hierarchy", "\n".join(lines)))
        rows = [{"geometry": g.get("name") or g.get("id"), "positions": g.get("position_count"), "primitive": p["type"], "count": p.get("count"),
                 "material": p.get("material"), "inputs": ", ".join(i["semantic"] or "" for i in p["inputs"]),
                 "bounds": f"{g['bounds']['min']} .. {g['bounds']['max']}" if g.get("bounds") else ""}
                for g in D["geometries"] for p in g.get("primitives", []) or [{"type": None, "inputs": []}]]
        if rows:
            rep.markdown_sections.append(("Geometries", table(rows[:5000], opts)))
        if D["effects"]:
            rep.markdown_sections.append(("Effects", table([{"effect": e.get("id"), "shading": e.get("shading"),
                                                              **{k: v for k, v in (e.get("values") or {}).items()}} for e in D["effects"][:2000]], opts)))
        if D["animations"]:
            rep.markdown_sections.append(("Animations", table(D["animations"][:5000], opts)))


register(DaeConverter)


# ------------------------------------------------------------------------------------------------ 3DS

C3 = {0x4D4D: "MAIN3DS", 0x0002: "M3D_VERSION", 0x3D3D: "EDIT3DS", 0x3D3E: "MESH_VERSION", 0x0100: "MASTER_SCALE",
      0x1100: "BIT_MAP", 0x1200: "SOLID_BGND", 0x1300: "V_GRADIENT", 0x2100: "AMBIENT_LIGHT", 0x2200: "FOG",
      0x4000: "NAMED_OBJECT", 0x4100: "N_TRI_OBJECT", 0x4110: "POINT_ARRAY", 0x4111: "POINT_FLAG_ARRAY", 0x4120: "FACE_ARRAY",
      0x4130: "MSH_MAT_GROUP", 0x4140: "TEX_VERTS", 0x4150: "SMOOTH_GROUP", 0x4160: "MESH_MATRIX", 0x4165: "MESH_COLOR",
      0x4170: "MESH_TEXTURE_INFO", 0x4600: "N_DIRECT_LIGHT", 0x4610: "DL_SPOTLIGHT", 0x4620: "DL_OFF", 0x4700: "N_CAMERA",
      0x4720: "CAM_RANGES", 0x0010: "COLOR_F", 0x0011: "COLOR_24", 0x0012: "LIN_COLOR_24", 0x0013: "LIN_COLOR_F",
      0x0030: "INT_PERCENTAGE", 0x0031: "FLOAT_PERCENTAGE", 0xAFFF: "MAT_ENTRY", 0xA000: "MAT_NAME", 0xA010: "MAT_AMBIENT",
      0xA020: "MAT_DIFFUSE", 0xA030: "MAT_SPECULAR", 0xA040: "MAT_SHININESS", 0xA041: "MAT_SHIN2PCT", 0xA050: "MAT_TRANSPARENCY",
      0xA052: "MAT_XPFALL", 0xA053: "MAT_REFBLUR", 0xA080: "MAT_SELF_ILLUM", 0xA081: "MAT_TWO_SIDE", 0xA084: "MAT_SELF_ILPCT",
      0xA087: "MAT_WIRE_SIZE", 0xA08A: "MAT_XPFALLIN", 0xA100: "MAT_SHADING", 0xA200: "MAT_TEXMAP", 0xA204: "MAT_SPECMAP",
      0xA210: "MAT_OPACMAP", 0xA220: "MAT_REFLMAP", 0xA230: "MAT_BUMPMAP", 0xA33C: "MAT_SHINMAP", 0xA33D: "MAT_SELFIMAP",
      0xA300: "MAT_MAPNAME", 0xA351: "MAT_MAP_TILING", 0xA353: "MAT_MAP_TEXBLUR", 0xA354: "MAT_MAP_USCALE",
      0xA356: "MAT_MAP_VSCALE", 0xA358: "MAT_MAP_UOFFSET", 0xA35A: "MAT_MAP_VOFFSET", 0xA35C: "MAT_MAP_ANG",
      0xB000: "KFDATA", 0xB001: "AMBIENT_NODE_TAG", 0xB002: "OBJECT_NODE_TAG", 0xB003: "CAMERA_NODE_TAG",
      0xB004: "TARGET_NODE_TAG", 0xB005: "LIGHT_NODE_TAG", 0xB006: "L_TARGET_NODE_TAG", 0xB007: "SPOTLIGHT_NODE_TAG",
      0xB008: "KFSEG", 0xB009: "KFCURTIME", 0xB00A: "KFHDR", 0xB010: "NODE_HDR", 0xB011: "INSTANCE_NAME", 0xB013: "PIVOT",
      0xB014: "BOUNDBOX", 0xB015: "MORPH_SMOOTH", 0xB020: "POS_TRACK_TAG", 0xB021: "ROT_TRACK_TAG", 0xB022: "SCL_TRACK_TAG",
      0xB023: "FOV_TRACK_TAG", 0xB024: "ROLL_TRACK_TAG", 0xB025: "COL_TRACK_TAG", 0xB026: "MORPH_TRACK_TAG",
      0xB027: "HOT_TRACK_TAG", 0xB028: "FALL_TRACK_TAG", 0xB029: "HIDE_TRACK_TAG", 0xB030: "NODE_ID"}
_CONTAINERS = {0x4D4D, 0x3D3D, 0x4100, 0x4600, 0xAFFF, 0xA010, 0xA020, 0xA030, 0xA040, 0xA041, 0xA050, 0xA052, 0xA053, 0xA084,
               0xA200, 0xA204, 0xA210, 0xA220, 0xA230, 0xA33C, 0xA33D, 0xB000, 0xB001, 0xB002, 0xB003, 0xB004, 0xB005, 0xB006,
               0xB007, 0x2100, 0x1200, 0x1300}


class Max3dsConverter:
    id = "3ds"
    name = "Autodesk 3D Studio mesh (.3ds)"
    extensions = (".3ds",)
    description = "Chunk tree, version, mesh objects (vertices/faces/uvs/bounds/matrix/face materials), materials + maps, lights, cameras, keyframer."

    def sniff(self, head, path):
        if len(head) >= 16 and head[:2] == b"\x4d\x4d":
            ln_ = struct.unpack_from("<I", head, 2)[0]
            nid = struct.unpack_from("<H", head, 6)[0]
            if ln_ >= 6 and nid in (0x0002, 0x3D3D, 0xB000) and b"\0" in head[2:16]:
                return 0.9
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        self.rep, self.d, self.n_chunks = rep, data, 0
        cov = Coverage(len(data))
        self.objects, self.materials, self.kf = [], [], []
        tree = self.chunks(0, len(data), 0, None)
        end = max((c["offset"] + c["length"] for c in tree), default=0)
        cov.mark(0, min(end, len(data)), "chunks")
        for a, b in cov.gaps():
            rep.unparsed.append(Blob(data[a:b], a, "bytes outside the chunk tree"))
        D = rep.data
        D["chunks"] = tree
        D["objects"] = self.objects
        D["materials"] = self.materials
        D["keyframer_nodes"] = self.kf
        meshes = [o for o in self.objects if o.get("type") == "mesh"]
        rep.summary.update({"version": getattr(self, "version", None), "mesh_version": getattr(self, "mesh_version", None),
                            "master_scale": getattr(self, "master_scale", None), "objects": len(self.objects), "meshes": len(meshes),
                            "vertices": sum(m.get("vertices", 0) for m in meshes), "faces": sum(m.get("faces", 0) for m in meshes),
                            "materials": len(self.materials), "lights": sum(1 for o in self.objects if o.get("type") == "light"),
                            "cameras": sum(1 for o in self.objects if o.get("type") == "camera"), "keyframer_nodes": len(self.kf),
                            "chunks": self.n_chunks})
        rows = [{"object": o["name"], "type": o.get("type"), "vertices": o.get("vertices"), "faces": o.get("faces"), "uvs": o.get("uvs"),
                 "materials": ", ".join(o.get("face_materials", {})), "bounds": f"{o['bounds']['min']} .. {o['bounds']['max']}" if o.get("bounds") else ""}
                for o in self.objects]
        if rows:
            rep.markdown_sections.append(("Objects", table(rows[:5000], opts)))
        if self.materials:
            rep.markdown_sections.append(("Materials", table([{k: (v if not isinstance(v, dict) else ", ".join(f"{a}={b}" for a, b in v.items()))
                                                                for k, v in m.items()} for m in self.materials[:2000]], opts)))
        if self.kf:
            rep.markdown_sections.append(("Keyframer", table(self.kf[:5000], opts)))
        return rep

    def chunks(self, start, end, depth, ctx):
        d, out, p = self.d, [], start
        while p + 6 <= end:
            cid, ln_ = struct.unpack_from("<HI", d, p)
            self.n_chunks += 1
            if self.n_chunks > MAX_CHUNKS:
                budget.note(self.rep, "3DS chunks", MAX_CHUNKS, kept="raw bytes")
                break
            c = {"id": f"0x{cid:04X}", "name": C3.get(cid, "unknown"), "offset": p, "length": ln_}
            if ln_ < 6 or p + ln_ > end:
                c["problem"] = f"chunk length {ln_} outside parent (ends {end})"
                self.rep.errors.append({"converter": self.id, "error": f"chunk 0x{cid:04X} at {p}: bad length {ln_}", "offset": p})
                self.rep.unparsed.append(Blob(d[p:end], p, "bytes from a damaged 3DS chunk on"))
                out.append(c)
                c["length"] = end - p
                break
            body_s, body_e = p + 6, p + ln_
            try:
                self.chunk(cid, body_s, body_e, c, depth, ctx)
            except (struct.error, IndexError, ValueError) as e:
                c["problem"] = f"{type(e).__name__}: {e}"
                self.rep.errors.append({"converter": self.id, "error": f"chunk 0x{cid:04X} at {p}: {e}", "offset": p})
                c["raw"] = Blob(d[body_s:body_e], body_s, c["name"])
            out.append(c)
            p += ln_
        if 0 < end - p < 6:
            self.rep.unparsed.append(Blob(d[p:end], p, "trailing bytes in chunk"))
        return out

    def cstr(self, p, e):
        z = self.d.find(b"\0", p, e)
        if z < 0:
            raise ValueError("unterminated string")
        return self.d[p:z].decode("latin-1"), z + 1

    def sub(self, s, e, c, depth, ctx):
        if depth >= budget.MAX_TREE_DEPTH:
            c["problem"] = "depth limit"
            c["raw"] = Blob(self.d[s:e], s, c["name"])
            return
        kids = self.chunks(s, e, depth + 1, ctx)
        if kids:
            c["children"] = kids

    def chunk(self, cid, s, e, c, depth, ctx):
        d = self.d
        if cid == 0x0002 and e - s >= 4:
            self.version = c["value"] = struct.unpack_from("<I", d, s)[0]
        elif cid == 0x3D3E and e - s >= 4:
            self.mesh_version = c["value"] = struct.unpack_from("<I", d, s)[0]
        elif cid == 0x0100 and e - s >= 4:
            self.master_scale = c["value"] = _r(struct.unpack_from("<f", d, s)[0])
        elif cid == 0x4000:
            name, q = self.cstr(s, e)
            c["object_name"] = name
            obj = {"name": name}
            self.objects.append(obj)
            self.sub(q, e, c, depth, obj)
        elif cid == 0x4100 and isinstance(ctx, dict):
            ctx["type"] = "mesh"
            self.sub(s, e, c, depth, ctx)
        elif cid == 0x4110 and isinstance(ctx, dict):
            n = struct.unpack_from("<H", d, s)[0]
            n = min(n, (e - s - 2) // 12)
            pts = list(struct.iter_unpack("<3f", d[s + 2:s + 2 + 12 * n]))
            ctx["vertices"] = c["count"] = n
            if pts:
                fin = [p for p in pts if all(math.isfinite(x) for x in p)]
                if fin:
                    ctx["bounds"] = _bounds([min(p[i] for p in fin) for i in range(3)], [max(p[i] for p in fin) for i in range(3)])
            c["values"] = [_r(list(p)) for p in pts[:512]] if n <= 512 else Blob(d[s + 2:s + 2 + 12 * n], s + 2, "vertex array")
        elif cid == 0x4120 and isinstance(ctx, dict):
            n = struct.unpack_from("<H", d, s)[0]
            n = min(n, (e - s - 2) // 8)
            faces = list(struct.iter_unpack("<4H", d[s + 2:s + 2 + 8 * n]))
            ctx["faces"] = c["count"] = n
            nv = ctx.get("vertices")
            if nv is not None:
                oob = sum(1 for f in faces for x in f[:3] if x >= nv)
                if oob:
                    ctx["out_of_range_indices"] = oob
                    self.rep.warn(f"object {ctx['name']!r}: {oob} face indices outside the vertex list")
            c["values"] = [list(f) for f in faces[:512]] if n <= 512 else Blob(d[s + 2:s + 2 + 8 * n], s + 2, "face array (a, b, c, flags)")
            self.sub(s + 2 + 8 * n, e, c, depth, ctx)
        elif cid == 0x4130 and isinstance(ctx, dict):
            name, q = self.cstr(s, e)
            n = struct.unpack_from("<H", d, q)[0]
            ctx.setdefault("face_materials", {})[name] = n
            c["material"], c["count"] = name, n
        elif cid == 0x4140 and isinstance(ctx, dict):
            n = struct.unpack_from("<H", d, s)[0]
            n = min(n, (e - s - 2) // 8)
            ctx["uvs"] = c["count"] = n
            c["values"] = [_r(list(t)) for t in struct.iter_unpack("<2f", d[s + 2:s + 2 + 8 * n])] if n <= 512 else Blob(d[s + 2:s + 2 + 8 * n], s + 2, "uv array")
        elif cid == 0x4150 and isinstance(ctx, dict):
            groups = {}
            for (g,) in struct.iter_unpack("<I", d[s:s + (e - s) // 4 * 4]):
                groups[g] = groups.get(g, 0) + 1
            c["smoothing_groups"] = dict(sorted(groups.items())[:64])
        elif cid == 0x4160 and isinstance(ctx, dict) and e - s >= 48:
            ctx["matrix"] = c["value"] = _r(list(struct.unpack_from("<12f", d, s)))
        elif cid == 0x4165 and isinstance(ctx, dict) and e - s >= 1:
            ctx["color_index"] = c["value"] = d[s]
        elif cid == 0x4600 and isinstance(ctx, dict):
            ctx["type"] = "light"
            ctx["position"] = c["value"] = _r(list(struct.unpack_from("<3f", d, s)))
            self.sub(s + 12, e, c, depth, ctx)
        elif cid == 0x4610 and isinstance(ctx, dict):
            v = struct.unpack_from("<5f", d, s)
            ctx["spot"] = c["value"] = {"target": _r(list(v[:3])), "hotspot": _r(v[3]), "falloff": _r(v[4])}
        elif cid == 0x4700 and isinstance(ctx, dict):
            v = struct.unpack_from("<8f", d, s)
            ctx["type"] = "camera"
            ctx["camera"] = c["value"] = {"position": _r(list(v[:3])), "target": _r(list(v[3:6])), "roll": _r(v[6]), "lens_mm": _r(v[7])}
            self.sub(s + 32, e, c, depth, ctx)
        elif cid == 0xAFFF:
            mat = {}
            self.materials.append(mat)
            self.sub(s, e, c, depth, mat)
        elif cid == 0xA000 and isinstance(ctx, dict):
            ctx["name"] = c["value"] = self.cstr(s, e)[0]
        elif cid in (0xA010, 0xA020, 0xA030) and isinstance(ctx, dict):
            box = {}
            self.sub(s, e, c, depth, box)
            ctx[C3[cid][4:].lower()] = box.get("color")
        elif cid in (0xA040, 0xA041, 0xA050, 0xA052, 0xA053, 0xA084) and isinstance(ctx, dict):
            box = {}
            self.sub(s, e, c, depth, box)
            ctx[C3[cid][4:].lower()] = box.get("percent")
        elif cid == 0xA100 and isinstance(ctx, dict):
            v = struct.unpack_from("<H", d, s)[0]
            ctx["shading"] = c["value"] = {0: "wire", 1: "flat", 2: "gouraud", 3: "phong", 4: "metal"}.get(v, v)
        elif cid == 0xA081 and isinstance(ctx, dict):
            ctx["two_sided"] = c["value"] = True
        elif cid in (0xA200, 0xA204, 0xA210, 0xA220, 0xA230, 0xA33C, 0xA33D) and isinstance(ctx, dict):
            box = {}
            self.sub(s, e, c, depth, box)
            ctx.setdefault("maps", {})[C3[cid][4:].lower()] = box.get("map") or box.get("percent")
        elif cid == 0xA300 and isinstance(ctx, dict):
            ctx["map"] = c["value"] = self.cstr(s, e)[0]
        elif cid in (0x0010, 0x0013):
            v = _r(list(struct.unpack_from("<3f", d, s)))
            c["value"] = v
            if isinstance(ctx, dict) and (cid == 0x0010 or "color" not in ctx):
                ctx["color"] = v
        elif cid in (0x0011, 0x0012):
            v = list(d[s:s + 3])
            c["value"] = v
            if isinstance(ctx, dict) and (cid == 0x0011 or "color" not in ctx):
                ctx["color"] = v
        elif cid == 0x0030:
            c["value"] = struct.unpack_from("<h", d, s)[0]
            if isinstance(ctx, dict):
                ctx["percent"] = c["value"]
        elif cid == 0x0031:
            c["value"] = _r(struct.unpack_from("<f", d, s)[0])
            if isinstance(ctx, dict):
                ctx["percent"] = c["value"]
        elif cid in (0xB001, 0xB002, 0xB003, 0xB004, 0xB005, 0xB006, 0xB007):
            node = {"tag": C3[cid]}
            self.kf.append(node)
            self.sub(s, e, c, depth, node)
        elif cid == 0xB010 and isinstance(ctx, dict):
            name, q = self.cstr(s, e)
            f1, f2, parent = struct.unpack_from("<HHh", d, q)
            ctx.update({"name": name, "flags": [f1, f2], "parent": parent})
            c["value"] = {"name": name, "flags": [f1, f2], "parent": parent}
        elif cid == 0xB030 and isinstance(ctx, dict):
            ctx["node_id"] = c["value"] = struct.unpack_from("<h", d, s)[0]
        elif cid == 0xB011 and isinstance(ctx, dict):
            ctx["instance"] = c["value"] = self.cstr(s, e)[0]
        elif cid == 0xB013 and isinstance(ctx, dict):
            ctx["pivot"] = c["value"] = _r(list(struct.unpack_from("<3f", d, s)))
        elif cid in (0xB020, 0xB021, 0xB022, 0xB023, 0xB024) and isinstance(ctx, dict):
            flags, _u1, _u2, nkeys = struct.unpack_from("<HIII", d, s)
            ncomp = {0xB020: 3, 0xB021: 4, 0xB022: 3, 0xB023: 1, 0xB024: 1}[cid]
            q, keys = s + 14, []
            for _ in range(min(nkeys, 100000)):
                frame, kflags = struct.unpack_from("<IH", d, q)
                q += 6
                q += 4 * bin(kflags & 0x1F).count("1")
                vals = struct.unpack_from("<%df" % ncomp, d, q)
                q += 4 * ncomp
                if len(keys) < 500:
                    keys.append({"frame": frame, "value": _r(list(vals))})
            tk = C3[cid].split("_")[0].lower()
            ctx[tk + "_keys"] = nkeys
            c["value"] = {"flags": flags, "keys": nkeys, "first_keys": keys}
        elif cid == 0xB008 and e - s >= 8:
            c["value"] = list(struct.unpack_from("<II", d, s))
            self.frames = c["value"]
        elif cid == 0xB00A:
            rev = struct.unpack_from("<H", d, s)[0]
            name, q = self.cstr(s + 2, e)
            c["value"] = {"revision": rev, "name": name, "anim_length": struct.unpack_from("<I", d, q)[0] if q + 4 <= e else None}
        elif cid in _CONTAINERS:
            self.sub(s, e, c, depth, ctx)
        elif e > s:
            c["raw"] = Blob(d[s:e], s, c["name"])


register(Max3dsConverter)
