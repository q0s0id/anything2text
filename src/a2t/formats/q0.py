"""q0idmation formats: `.q0s` (player movie) and `.q1s` (editor project).

Source of truth: q0idmation's `q0s-format` crate (github.com/q0s0id/q0idmation,
v0.1.0-beta.7): `model.rs`/`parser.rs` (q0s v1), `q1s.rs` (q1s v1),
`q0s_v2.rs` (q0s v2..v42) and `v2.rs` (q1s v2..v51 + container 900).

Layout summary (all little-endian):

* q0s v1  : "Q0S\\0" u16 ver=1, u16 fps, u16 frame_count, u16 record_count,
            records: tag u8 (1 background RGBA, 2 define bitmap, 3 place bitmap)
* q1s v1  : "Q1S\\0" u16 ver=1, u16 flags=0, str16 name, u16 fps, u16 w, u16 h,
            u16 entry_scene, u16 asset_count, u16 scene_count, assets, scenes
* q1s v2+ : "Q1S\\0" u16 body_version (2..51), body
* q1s 900 : "Q1S\\0" u16 900, u16 body_version, u32 body_len, raw-deflate(body)
* q0s v2..41: "Q0S\\0" u16 ver, body of q1s version ver+1
* q0s v42 : "Q0S\\0" u16 42, u16 q1s body_version, u32 body_len, raw-deflate(body)
* body    : u16 flags (bit0 = packed paths), u16 asset_count, u16 q0rg_count,
            str16 name, u16 fps, u16 stage_w, u16 stage_h, u16 entry_q0rg_id,
            [RGBA background if body_version >= 24], then assets, q0rgs, runtime...

The full v2 body (vectors, rigs, raster, 3D, physics, particles, audio...) is
decoded exactly by the `q0dump` helper, which links the real crate. Without
it, the native decoder below still decodes containers, v1 files completely,
and the v2 body header, and keeps every other byte as a raw blob.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import zlib

from .. import budget
from ..core import Blob, BinReader, Coverage, Report
from ..registry import register

Q1S_BODY_VERSIONS = {2: 'LEGACY', 3: 'SKEW', 4: 'KEYFRAMES', 5: 'ASSET_NAMES', 6: 'LAYER_FOLDERS', 7: 'Q0V_ASSETS', 8: 'EASING', 9: 'APPEARANCE_MASKS', 10: 'APPEARANCE_FRAGMENTS', 11: 'APPEARANCE_AFFINE', 12: 'LAYER_STATE', 13: 'NESTED_LAYER_FOLDERS', 14: 'PLACEMENT_FX', 15: 'RIGGING', 16: 'RIG_PRO', 17: 'RIG_DEFORMERS', 18: 'RIG_POSE_VARIANTS', 19: 'AUDIO_CLIP_FX', 20: 'AUDIO_TIMELINE_CLIPS', 21: 'PROJECT_RUNTIME', 22: 'FRAME_LABELS', 23: 'CAMERA_TRACK', 24: 'STAGE_BACKGROUND', 25: 'Q0RG_PLAYBACK', 26: 'FILL_GRADIENTS', 27: 'ANISOTROPIC_FX', 28: 'MANUAL_Q0RG_PLAYBACK', 29: 'SCENES', 30: 'LIBRARY_FOLDERS', 31: 'TIMELINE_MASKS', 32: 'LAYER_FRAME_COUNTS', 33: 'RIG_POSE_KEYS', 34: 'TINT', 35: 'AUDIO_EDITING', 36: 'Q0RG_CLOCK', 37: 'Q0RG_SPEED', 38: 'SHARED_MEDIA', 39: 'SHAPE_TWEENS', 40: 'PHYSICS', 41: 'PARTICLES', 42: 'TRANSFORM_PIVOTS', 43: 'SHADOW_QUALITY', 44: 'THREE_D', 45: 'LAYER_PARENTS', 46: 'MASK_PREVIEW', 47: 'SCENE_CAMERAS', 48: 'CAMERA_LENGTHS', 49: 'RASTER', 50: 'LAYER_FX', 51: 'OUTLINE_FX'}
Q0S_VERSIONS = {1: 'BITMAP_V1', 2: 'V2_VECTOR', 3: 'KEYFRAMES', 4: 'ASSET_NAMES', 5: 'LAYER_FOLDERS', 6: 'Q0V_ASSETS', 7: 'EASING', 8: 'APPEARANCE_MASKS', 9: 'APPEARANCE_FRAGMENTS', 10: 'APPEARANCE_AFFINE', 11: 'LAYER_STATE', 12: 'NESTED_LAYER_FOLDERS', 13: 'PLACEMENT_FX', 14: 'RIGGING', 15: 'RIG_PRO', 16: 'RIG_DEFORMERS', 17: 'RIG_POSE_VARIANTS', 18: 'AUDIO_CLIP_FX', 19: 'AUDIO_TIMELINE_CLIPS', 20: 'PROJECT_RUNTIME', 21: 'FRAME_LABELS', 22: 'CAMERA_TRACK', 23: 'STAGE_BACKGROUND', 24: 'Q0RG_PLAYBACK', 25: 'FILL_GRADIENTS', 26: 'ANISOTROPIC_FX', 27: 'MANUAL_Q0RG_PLAYBACK', 28: 'SCENES', 29: 'LIBRARY_FOLDERS', 30: 'TIMELINE_MASKS', 31: 'LAYER_FRAME_COUNTS', 32: 'RIG_POSE_KEYS', 33: 'TINT', 34: 'AUDIO_EDITING', 35: 'Q0RG_CLOCK', 36: 'Q0RG_SPEED', 37: 'SHARED_MEDIA', 38: 'SHAPE_TWEENS', 39: 'PHYSICS', 40: 'PARTICLES', 41: 'TRANSFORM_PIVOTS', 42: 'PACKED'}
Q1S_CONTAINER_PACKED = 900
Q0S_VERSION_PACKED = 42
BODY_FLAG_PACKED_PATHS = 1


def str16(r: BinReader) -> str:
    n = r.u16()
    return r.read(n).decode("utf-8")


# ---------------------------------------------------------------- v1 files

def parse_q0s_v1(data: bytes, cov: Coverage) -> dict:
    r = BinReader(data)
    magic = r.read(4)
    version, fps, frame_count, record_count = r.u16(), r.u16(), r.u16(), r.u16()
    cov.mark(0, r.pos, "header")
    out = {"magic": magic.decode("latin-1"), "version": version, "fps": fps, "frame_count": frame_count,
           "record_count": record_count, "duration_seconds": frame_count / fps if fps else None,
           "background": {"r": 0, "g": 0, "b": 0, "a": 255, "default": True}, "records": [], "bitmaps": [],
           "frames": [{"frame": i, "placements": []} for i in range(frame_count)]}
    for i in range(record_count):
        start = r.pos
        tag = r.u8()
        if tag == 1:
            c = r.read(4)
            rec = {"tag": 1, "type": "SetBackground", "r": c[0], "g": c[1], "b": c[2], "a": c[3]}
            out["background"] = {"r": c[0], "g": c[1], "b": c[2], "a": c[3]}
        elif tag == 2:
            bid, w, h, ln = r.u16(), r.u16(), r.u16(), r.u32()
            px = r.read(ln)
            rec = {"tag": 2, "type": "DefineBitmap", "id": bid, "width": w, "height": h, "payload_len": ln,
                   "payload_matches_dimensions": ln == w * h * 4}
            out["bitmaps"].append({"id": bid, "width": w, "height": h, "rgba": Blob(px, r.pos - ln, f"bitmap {bid} RGBA8")})
        elif tag == 3:
            p = {"frame": r.u16(), "bitmap_id": r.u16(), "x": r.i16(), "y": r.i16(), "scale_x": r.f32(), "scale_y": r.f32()}
            rec = {"tag": 3, "type": "PlaceBitmap", **p}
            if p["frame"] < frame_count:
                out["frames"][p["frame"]]["placements"].append(p)
        else:
            raise ValueError(f"invalid q0s v1 record tag {tag} at offset {start}")
        rec["offset"] = start
        cov.mark(start, r.pos - start, rec["type"])
        out["records"].append(rec)
    if r.remaining:
        out["trailing_bytes"] = Blob(r.read(r.remaining), r.pos, "trailing")
    return out


def parse_q1s_v1(data: bytes, cov: Coverage) -> dict:
    r = BinReader(data)
    magic = r.read(4)
    version, flags = r.u16(), r.u16()
    meta = {"name": str16(r), "fps": r.u16(), "stage_width": r.u16(), "stage_height": r.u16(), "entry_scene_id": r.u16()}
    asset_count, scene_count = r.u16(), r.u16()
    cov.mark(0, r.pos, "header")
    assets = []
    for _ in range(asset_count):
        s = r.pos
        aid, kind, w, h, ln = r.u16(), r.u8(), r.u16(), r.u16(), r.u32()
        px = r.read(ln)
        assets.append({"asset_id": aid, "kind": kind, "kind_name": "bitmap_rgba" if kind == 1 else "unknown",
                       "width": w, "height": h, "payload_len": ln, "rgba": Blob(px, r.pos - ln, f"asset {aid} RGBA8"), "offset": s})
        cov.mark(s, r.pos - s, "asset")
    scenes = []
    for _ in range(scene_count):
        s = r.pos
        sc = {"scene_id": r.u16(), "name": str16(r), "frame_count": r.u16(), "layers": []}
        for _ in range(r.u16()):
            layer = {"layer_id": r.u16(), "name": str16(r), "placements": []}
            for _ in range(r.u16()):
                layer["placements"].append({"frame": r.u16(), "asset_id": r.u16(), "x": r.i16(), "y": r.i16(),
                                            "scale_x": r.f32(), "scale_y": r.f32()})
            sc["layers"].append(layer)
        cov.mark(s, r.pos - s, "scene")
        scenes.append(sc)
    out = {"magic": magic.decode("latin-1"), "version": version, "flags": flags, "meta": meta,
           "asset_count": asset_count, "scene_count": scene_count, "assets": assets, "scenes": scenes}
    if r.remaining:
        out["trailing_bytes"] = Blob(r.read(r.remaining), r.pos, "trailing")
    return out


# ---------------------------------------------------------------- v2 container

def open_container(data: bytes) -> dict:
    """Decode the wrapper and return {container, header_version, body_version, body, body_offset, packed}."""
    magic = data[:4]
    version = int.from_bytes(data[4:6], "little")
    info: dict = {"magic": magic.decode("latin-1").replace("\0", "\\0"), "header_version": version}
    if magic == b"Q1S\0":
        info["container"] = "q1s"
        if version == Q1S_CONTAINER_PACKED:
            bv = int.from_bytes(data[6:8], "little")
            ln = int.from_bytes(data[8:12], "little")
            raw = budget.inflate(data[12:], -15, max_out=ln + 1)
            info.update(layout="q1s packed container (900)", body_version=bv, body_length=ln, packed=True,
                        compressed_length=len(data) - 12, body=bytes(raw), body_offset=None,
                        inflate_ok=len(raw) == ln and raw.eof, trailing_after_deflate=len(raw.unused_data))
            if raw.budget_hit:
                info["budget_truncated"] = {"inflated": len(raw), "limit": raw.cap}
        else:
            info.update(layout="q1s unpacked", body_version=version, packed=False, body=data[6:], body_offset=6)
        info["header_version_name"] = "CONTAINER_PACKED" if version == 900 else Q1S_BODY_VERSIONS.get(version, "UNKNOWN")
    elif magic == b"Q0S\0":
        info["container"] = "q0s"
        info["header_version_name"] = Q0S_VERSIONS.get(version, "UNKNOWN")
        if version == Q0S_VERSION_PACKED:
            bv = int.from_bytes(data[6:8], "little")
            ln = int.from_bytes(data[8:12], "little")
            raw = budget.inflate(data[12:], -15, max_out=ln + 1)
            info.update(layout="q0s v42 packed", body_version=bv, body_length=ln, packed=True,
                        compressed_length=len(data) - 12, body=bytes(raw), body_offset=None,
                        inflate_ok=len(raw) == ln and raw.eof, trailing_after_deflate=len(raw.unused_data))
            if raw.budget_hit:
                info["budget_truncated"] = {"inflated": len(raw), "limit": raw.cap}
        else:
            info.update(layout="q0s unpacked vector", body_version=version + 1, packed=False, body=data[6:], body_offset=6)
    else:
        raise ValueError("not a q0idmation file")
    info["body_version_name"] = Q1S_BODY_VERSIONS.get(info.get("body_version"), "UNKNOWN")
    return info


def parse_body_header(body: bytes, version: int) -> tuple[dict, int]:
    r = BinReader(body)
    flags = r.u16()
    h = {"flags": flags, "packed_paths": bool(flags & BODY_FLAG_PACKED_PATHS),
         "unknown_flag_bits": flags & ~BODY_FLAG_PACKED_PATHS,
         "asset_count": r.u16(), "q0rg_count": r.u16(), "name": str16(r), "fps": r.u16(),
         "stage_width": r.u16(), "stage_height": r.u16(), "entry_q0rg_id": r.u16()}
    if version >= 24:
        c = r.read(4)
        h["background_color"] = {"r": c[0], "g": c[1], "b": c[2], "a": c[3]}
    else:
        h["background_color"] = {"r": 255, "g": 255, "b": 255, "a": 255, "implied": True}
    return h, r.pos


# ---------------------------------------------------------------- bridge

def find_bridge() -> str | None:
    env = os.environ.get("A2T_Q0DUMP")
    if env and os.path.exists(env):
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.abspath(os.path.join(here, "..", "..", ".."))
    for cand in (os.path.join(root, "bin", "q0dump"), os.path.join(root, "bridges", "q0dump", "target", "release", "q0dump")):
        if os.path.exists(cand):
            return cand
    return shutil.which("q0dump")


def _bridge_limits():  # child process: address-space cap (a hostile file must not take the machine down)
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (budget.BRIDGE_MAX_MEMORY, budget.BRIDGE_MAX_MEMORY))
    except Exception:
        pass


def run_bridge(path: str, data: bytes) -> dict | None:
    exe = find_bridge()
    if not exe:
        return None
    tmp = None
    if not os.path.exists(path):
        import tempfile

        fd, tmp = tempfile.mkstemp(suffix=".q0")
        os.write(fd, data)
        os.close(fd)
        path = tmp
    try:
        import tempfile
        with tempfile.TemporaryFile() as fo:
            p = subprocess.run([exe, "dump", path], stdout=fo, stderr=subprocess.PIPE, timeout=budget.BRIDGE_TIMEOUT_S,
                               preexec_fn=_bridge_limits)
            size = fo.tell()
            if size > budget.BRIDGE_MAX_OUTPUT:
                return {"error": f"budget exceeded: q0dump output of {size} bytes is over the {budget.BRIDGE_MAX_OUTPUT}-byte limit; native decode used"}
            fo.seek(0)
            out = fo.read().decode("utf-8", "replace").strip()
        return json.loads(out) if out else {"error": p.stderr.decode("utf-8", "replace")}
    except Exception as e:  # pragma: no cover
        return {"error": f"bridge failed: {e}"}
    finally:
        if tmp:
            os.unlink(tmp)


# ---------------------------------------------------------------- summaries

def color_hex(c: dict | None) -> str | None:
    if not isinstance(c, dict):
        return None
    return "#{:02x}{:02x}{:02x}{:02x}".format(c.get("r", 0), c.get("g", 0), c.get("b", 0), c.get("a", 255))


def asset_row(a: dict) -> dict:
    (kind, v), = a.items() if isinstance(a, dict) and len(a) == 1 else (("?", a),)
    row = {"kind": kind}
    if isinstance(v, dict):
        row["asset_id"] = v.get("asset_id")
        if kind == "Vector":
            paths = v.get("paths") or []
            row["paths"] = len(paths)
            row["anchors"] = sum(len(p.get("anchors", [])) for p in paths)
            row["closed_paths"] = sum(1 for p in paths if p.get("closed"))
            row["fill"] = color_hex(v.get("fill")) if isinstance(v.get("fill"), dict) and "r" in v.get("fill", {}) else json.dumps(v.get("fill"))[:80]
            st = v.get("stroke")
            if isinstance(st, dict):
                row["stroke"] = f"{st.get('width')}px {color_hex(st.get('color'))} cap={st.get('cap')} join={st.get('join')}"
        else:
            if kind == "Q0v" and isinstance(v.get("bytes"), str):
                row["q0v_bytes"] = len(v["bytes"]) * 3 // 4 - v["bytes"][-2:].count("=")
            for k in ("width", "height", "name", "frame_count", "sample_rate", "channels"):
                if k in v:
                    row[k] = v[k]
            extra = [k for k in v if k not in row and k != "asset_id"]
            row["fields"] = ", ".join(extra[:12])
    return row


def tw(t) -> str:
    if isinstance(t, str):
        return t
    return json.dumps(t)[:80]


def fx_changes(fx: dict, common: dict | None = None) -> str:
    """Only the fx fields that differ from the project's most common fx."""
    if not isinstance(fx, dict):
        return ""
    common = common or {}
    parts = []
    for k, v in fx.items():
        if k in common and common[k] == v:
            continue
        parts.append(f"{k}={json.dumps(v)[:100]}")
    return "; ".join(parts)


def target_str(t) -> str:
    if isinstance(t, dict) and len(t) == 1:
        (k, v), = t.items()
        return f"{k} {v}"
    return json.dumps(t)


def project_markdown(p: dict) -> list[tuple[str, str]]:
    from ..markdown import esc, table
    from ..core import Options

    o = Options(md_max_rows=500)
    sec = []
    m = p.get("meta", {})
    lines = [f"- **Name**: {esc(m.get('name'))}", f"- **FPS**: {m.get('fps')}",
             f"- **Stage**: {m.get('stage_width')}×{m.get('stage_height')}",
             f"- **Background**: {color_hex(m.get('background_color'))}",
             f"- **Entry q0rg (symbol/timeline) id**: {m.get('entry_q0rg_id')}"]
    sec.append(("Project", "\n".join(lines)))
    assets = p.get("assets", [])
    if assets:
        names = {}
        an = p.get("asset_names")
        if isinstance(an, dict):
            names = an
        elif isinstance(an, list):
            names = {str(k): v for k, v in an if isinstance(k, (int, str))}
        rows = []
        for a in assets:
            r = asset_row(a)
            nm = names.get(str(r.get("asset_id")))
            if nm:
                r["name"] = nm
            rows.append(r)
        sec.append((f"Library assets ({len(assets)})", table(rows, o)))
    from collections import Counter

    fxs = Counter(json.dumps(pl.get("fx"), sort_keys=True) for q in p.get("q0rgs", []) for l in q.get("layers", [])
                  for pl in l.get("placements", []))
    common_fx = json.loads(fxs.most_common(1)[0][0]) if fxs else {}
    if fxs:
        sec.append(("Placement effects baseline", "Most placements use these effect settings; tables below list only differences.\n\n```json\n"
                    + json.dumps(common_fx, indent=1) + "\n```"))
    for q in p.get("q0rgs", []):
        txt = [f"- **q0rg id**: {q.get('q0rg_id')}  **name**: {esc(q.get('name'))}  **frames**: {q.get('frame_count')}"
               f"  **layers**: {len(q.get('layers', []))}"]
        extra = {k: v for k, v in q.items() if k not in ("q0rg_id", "name", "frame_count", "layers", "script")}
        for k, v in extra.items():
            if v not in (None, [], {}, ""):
                txt.append(f"- **{esc(k)}**: {esc(json.dumps(v)[:300])}")
        if q.get("script"):
            txt.append("\nScript:\n\n```q0lang\n" + q["script"] + "\n```")
        for layer in q.get("layers", []):
            txt.append(f"\n**Layer {layer.get('layer_id')} “{esc(layer.get('name'))}”** — "
                       f"{len(layer.get('placements', []))} placements; keyframes {layer.get('explicit_keyframes')}"
                       + "".join(f"; {k}={json.dumps(v)[:120]}" for k, v in layer.items()
                                 if k not in ("layer_id", "name", "placements", "explicit_keyframes") and v not in (None, [], {})))
            rows = []
            for pl in layer.get("placements", []):
                t = pl.get("transform", {})
                rows.append({"frame": pl.get("frame"), "instance": pl.get("instance_id"), "target": target_str(pl.get("target")),
                             "tx": t.get("tx"), "ty": t.get("ty"), "sx": t.get("sx"), "sy": t.get("sy"),
                             "rot": t.get("rotation"), "skew": f"{t.get('skew_x')},{t.get('skew_y')}",
                             "tween": tw(pl.get("tween")), "pivot": json.dumps(pl.get("pivot")), "fx": fx_changes(pl.get("fx"), common_fx)})
            if rows:
                txt.append("\n" + table(rows, o))
        sec.append((f"q0rg {q.get('q0rg_id')}: {esc(q.get('name'))}", "\n".join(txt)))
    rt = p.get("runtime", {})
    nonempty = {k: v for k, v in rt.items() if v not in ([], {}, None) and not (isinstance(v, dict) and all(x in ([], {}, None, False) for x in v.values()))}
    if nonempty:
        sec.append(("Runtime data (non-empty parts)", "```json\n" + json.dumps(nonempty, indent=1)[:200000] + "\n```"))
    if p.get("audio_clips"):
        sec.append((f"Audio clips ({len(p['audio_clips'])})", "```json\n" + json.dumps(p["audio_clips"], indent=1)[:50000] + "\n```"))
    return sec


def bytes_fields_to_blobs(v):
    """q0dump emits pixel/media bytes as base64 strings (serde b64); leave as is."""
    return v


# ---------------------------------------------------------------- converter

class _Q0Base:
    extensions: tuple = ()

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        cov = Coverage(len(data))
        magic = data[:4]
        version = int.from_bytes(data[4:6], "little") if len(data) >= 6 else None
        if len(data) < 6:
            rep.errors.append({"converter": self.id, "error": f"file too short ({len(data)} bytes) for a q0 header"})
            rep.unparsed.append(Blob(data, 0, "file"))
            return rep
        native: dict = {}
        try:
            if magic == b"Q0S\0" and version == 1:
                native = {"kind": "q0s_v1_movie", **parse_q0s_v1(data, cov)}
            elif magic == b"Q1S\0" and version == 1:
                native = {"kind": "q1s_v1_project", **parse_q1s_v1(data, cov)}
            else:
                info = open_container(data)
                body = info.pop("body")
                cov.mark(0, 12 if info.get("packed") else 6, "container header")
                bh, used = parse_body_header(body, info["body_version"])
                native = {"kind": "project_v2_container", "container": info, "body_header": bh}
                if info.get("budget_truncated"):
                    budget.note(rep, "inflated q0 body bytes", info["budget_truncated"]["limit"], declared=info.get("body_length"),
                                inflated=info["budget_truncated"]["inflated"], kept="deflated body is covered by the file bytes; q0dump bridge skipped")
                if info.get("packed"):
                    cov.mark(12, len(data) - 12, "deflated body (inflated and parsed below)")
                    native["body_rest"] = Blob(body[used:], used, "inflated body after header (offsets relative to inflated body)")
                else:
                    cov.mark(6, used, "body header")
                    native["body_rest"] = Blob(body[used:], 6 + used, "body after header")
        except Exception as e:
            rep.errors.append({"converter": self.id, "error": f"native decode: {type(e).__name__}: {e}"})
        rep.data = {"native": native}

        skip_bridge = bool((native.get("container") or {}).get("budget_truncated"))
        bridged = run_bridge(path, data) if opts.use_bridge and native.get("kind") != "q0s_v1_movie" and not skip_bridge else None
        if bridged is not None:
            if "error" in bridged:
                rep.errors.append({"converter": "q0dump", "error": bridged["error"]})
            else:
                dec = bridged.get("decoded", {})
                rep.data["exact"] = dec
                rep.stats["exact_decoder"] = "q0dump (q0idmation q0s-format crate)"
                if dec.get("kind") == "project_v2":
                    # The exact decoder explains every byte of the body.
                    native.pop("body_rest", None)
                    cov.mark(0, len(data), "decoded by q0dump")
                    rep.markdown_sections.extend(project_markdown(dec["project"]))
                    self._embedded_q0v(rep, dec["project"], path, opts)
        elif native.get("kind") == "project_v2_container":
            if not self._native_v2(rep, native, data, cov, path, opts):
                rep.warn("q0dump helper not available: v2 body after the natively ported part is kept as raw bytes. "
                         "Build it with tools/build_q0dump.sh for full decoding.")
        self._summary(rep, native, rep.data.get("exact"))
        gaps = cov.gaps()
        for a, b in gaps:
            if native.get("kind", "").endswith("v1_movie") or native.get("kind", "").endswith("v1_project"):
                rep.unparsed.append(Blob(data[a:b], a, "not decoded"))
        rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(data)}"
        return rep

    def _native_v2(self, rep, native, data, cov, path, opts):
        """Native v2 decode (q0_v2.py, differential-tested against q0dump): the whole serde-shaped
        project when every section is ported (returns True), else the decoded prefix with the
        rest kept as a raw blob at its offset (returns False)."""
        from . import q0_v2

        rest = native.get("body_rest")
        if rest is None:
            return False
        info = native["container"]
        try:
            body = bytes(budget.inflate(data[12:], -15)) if info.get("packed") else data[6:]
            dec = q0_v2.parse_body(body, info["body_version"])
        except Exception as e:
            rep.warn(f"native v2 decoder (q0_v2) stopped: {type(e).__name__}: {e}")
            return False
        stop = dec["stopped_at"]
        native["decoded_v2"] = {"project": dec["project"], "complete_keys": dec["complete_keys"],
                                "assets_decoded": dec["assets_decoded"], "asset_count": dec["asset_count"],
                                "runtime_complete": dec.get("runtime_complete", []), "stopped_at": stop}
        if stop is not None:
            base = 0 if info.get("packed") else 6
            where = "inflated body" if info.get("packed") else "file"
            native["body_rest"] = Blob(dec["rest"], base + stop["body_offset"],
                                       f"body from {stop['section']} (offsets relative to {where})")
            if not info.get("packed"):
                cov.mark(rest.offset, 6 + stop["body_offset"] - rest.offset, "assets (native q0_v2)")
        else:  # every byte of the body decoded natively: same model q0dump gives
            native.pop("body_rest", None)
            native["decoded_v2"]["complete"] = True
            cov.mark(0, len(data), "decoded natively (q0_v2)")
            rep.stats["exact_decoder"] = "native q0_v2 (port of q0s-format v2.rs, differential-tested vs q0dump)"
            rep.markdown_sections.extend(project_markdown(dec["project"]))
        rep.stats["native_v2_assets"] = f"{dec['assets_decoded']}/{dec['asset_count']}"
        self._embedded_q0v(rep, dec["project"], path, opts)
        return stop is None

    def _embedded_q0v(self, rep, project, path, opts):
        """Q0V_ASSETS: every embedded .q0v payload becomes a fully decoded child report."""
        import base64
        from .containers import convert_child
        found = []
        for a in project.get("assets") or []:
            v = a.get("Q0v") if isinstance(a, dict) else None
            if not isinstance(v, dict) or not isinstance(v.get("bytes"), str):
                continue
            try:
                raw = base64.b64decode(v["bytes"])
            except Exception as e:
                rep.warn(f"q0v asset {v.get('asset_id')}: base64 payload undecodable: {e}")
                continue
            child = convert_child(raw, f"{path}!/asset_{v.get('asset_id')}.q0v", opts)
            rep.children.append(child)
            found.append({"asset_id": v.get("asset_id"), "bytes": len(raw), "child_index": len(rep.children) - 1,
                          "format": child.format_id, "summary": child.summary})
        if found:
            rep.data["embedded_q0v"] = found
            rep.markdown_sections.append(("Embedded q0v assets", "\n".join(
                f"- asset {f['asset_id']}: {f['bytes']} bytes → child {f['child_index']} ({f['format']}): "
                + "; ".join(f"{k}: {v}" for k, v in f["summary"].items()) for f in found)))

    def _summary(self, rep, native, exact):
        s = rep.summary
        k = native.get("kind")
        s["kind"] = k
        if k == "q0s_v1_movie":
            s.update({"version": native["version"], "fps": native["fps"], "frames": native["frame_count"],
                      "duration_seconds": native["duration_seconds"], "bitmaps": len(native["bitmaps"]),
                      "placements": sum(len(f["placements"]) for f in native["frames"]),
                      "background": color_hex(native["background"])})
        elif k == "q1s_v1_project":
            m = native["meta"]
            s.update({"version": 1, "name": m["name"], "fps": m["fps"], "stage": f"{m['stage_width']}x{m['stage_height']}",
                      "assets": native["asset_count"], "scenes": native["scene_count"]})
        elif k == "project_v2_container":
            c, h = native["container"], native["body_header"]
            s.update({"container": c["container"], "header_version": f"{c['header_version']} ({c['header_version_name']})",
                      "body_version": f"{c['body_version']} ({c['body_version_name']})", "packed": c.get("packed"),
                      "name": h["name"], "fps": h["fps"], "stage": f"{h['stage_width']}x{h['stage_height']}",
                      "background": color_hex(h["background_color"]), "assets": h["asset_count"],
                      "q0rgs (symbols/timelines)": h["q0rg_count"], "entry_q0rg_id": h["entry_q0rg_id"]})
        if exact and exact.get("kind") == "project_v2":
            p = exact["project"]
            kinds: dict = {}
            for a in p.get("assets", []):
                kk = next(iter(a)) if isinstance(a, dict) and a else "?"
                kinds[kk] = kinds.get(kk, 0) + 1
            s["asset_kinds"] = kinds
            s["layers_total"] = sum(len(q.get("layers", [])) for q in p.get("q0rgs", []))
            s["placements_total"] = sum(len(l.get("placements", [])) for q in p.get("q0rgs", []) for l in q.get("layers", []))
            s["max_frames"] = max([q.get("frame_count", 0) for q in p.get("q0rgs", [])] or [0])
            if s.get("fps"):
                s["entry_duration_seconds"] = next((q.get("frame_count", 0) / s["fps"] for q in p.get("q0rgs", [])
                                                     if q.get("q0rg_id") == p.get("meta", {}).get("entry_q0rg_id")), None)


@register
class Q0sConverter(_Q0Base):
    id = "q0s"
    name = "q0idmation movie (.q0s)"
    extensions = (".q0s",)
    description = "q0player movie: v1 bitmap movies and v2..v42 vector movies (packed or not)."

    def sniff(self, head, path):
        if head[:4] == b"Q0S\0":
            return 1.0
        return 0.6 if len(head) < 6 and b"Q0S\0".startswith(head[:4]) and head else 0.0


@register
class Q1sConverter(_Q0Base):
    id = "q1s"
    name = "q0idmation project (.q1s)"
    extensions = (".q1s",)
    description = "q0editor project: v1, v2..v51 and the packed container (900)."

    def sniff(self, head, path):
        if head[:4] == b"Q1S\0":
            return 1.0
        return 0.6 if len(head) < 6 and b"Q1S\0".startswith(head[:4]) and head else 0.0
