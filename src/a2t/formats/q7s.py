"""Schema-aware q0idmation JSON files: ``.q7s`` themes and ``.q0build`` profiles.

.q7s — ``q0editor/src/settings.rs`` (``Q7sFile``/``Theme``/``write_q7s``/``read_q7s``) and
``q0player/src/ui/theme.rs`` (player's smaller ``Theme``; editor-only fields are ignored there, its
``viewport_bg`` is ignored by the editor). Envelope: ``{magic:"q7s", version:1, kind:"theme", name,
theme, canvas_backdrop?:{extension, data_base64}}``.

.q0build — ``q0build/src/profile.rs`` (``Profile``, every struct ``#[serde(default)]``), with the
embedded ``q0qir::Manifest`` checked by ``Manifest::problems``.
"""
from __future__ import annotations

import base64
import binascii
import json
import os

from ..core import Blob, Report
from ..registry import register

MAX_THEME_BYTES = 96 * 1024 * 1024
MAX_THEME_BACKDROP_BYTES = 64 * 1024 * 1024
BACKDROP_EXTS = ("png", "jpg", "jpeg", "webp")


def _rgb(r, g, b):
    return {"r": r, "g": g, "b": b}


# q0theme::default_theme() == BUILTIN_THEMES[0] "Dark (default)"
DEFAULT_THEME = {
    "accent": _rgb(0xC8, 0x10, 0x2E), "panel": _rgb(0x3C, 0x3C, 0x3C), "window": _rgb(0x2F, 0x2F, 0x2F),
    "deep_bg": _rgb(0x22, 0x22, 0x22), "text": _rgb(0xE6, 0xE6, 0xE6), "text_dim": _rgb(0x9F, 0x9F, 0x9F),
    "stroke_dark": _rgb(0x20, 0x20, 0x20), "viewport_bg": _rgb(0x18, 0x18, 0x18),
}
BASE_FIELDS = ("accent", "panel", "window", "deep_bg", "text", "text_dim", "stroke_dark")  # required in both apps

# editor Theme fields after the base palette: name -> (kind, serde default) ; kind: rgb | opt_rgb | path | u8 | gradients | cursors
EDITOR_FIELDS = {
    "canvas_bg": ("rgb", _rgb(0x29, 0x29, 0x29)),
    "canvas_background_image": ("path", None),
    "canvas_background_darkening": ("u8", 0),
    "stage_border": ("rgb", _rgb(0x80, 0x80, 0x80)),
    "symbol_edit_mask": ("rgb", _rgb(0x18, 0x18, 0x18)),
    "library_preview_light": ("rgb", _rgb(0xE8, 0xE8, 0xE8)),
    "library_preview_dark": ("rgb", _rgb(0x24, 0x24, 0x24)),
    "timeline_grid": ("rgb", _rgb(0x22, 0x22, 0x22)),
    "timeline_grid_5": ("rgb", _rgb(0x3A, 0x3A, 0x3A)),
    "timeline_header": ("rgb", _rgb(0x2A, 0x2A, 0x2A)),
    "playhead": ("rgb", _rgb(0xC8, 0x10, 0x2E)),
    "keyframe": ("rgb", _rgb(0x10, 0x10, 0x10)),
    "extension": ("rgb", _rgb(0xCF, 0xCF, 0xCF)),
    "extension_active": ("rgb", _rgb(0xE0, 0xE6, 0xEC)),
    "tween_fill": ("rgb", _rgb(0xC8, 0xB8, 0xE6)),
    "tween_arrow": ("rgb", _rgb(0x3A, 0x1A, 0x55)),
    "shape_tween_fill": ("opt_rgb", None),
    "shape_tween_arrow": ("opt_rgb", None),
    "empty_inside": ("rgb", _rgb(0x40, 0x40, 0x40)),
    "empty_inside_active": ("rgb", _rgb(0x4A, 0x4A, 0x4A)),
    "empty_beyond": ("rgb", _rgb(0x1F, 0x1F, 0x1F)),
    "empty_beyond_5": ("rgb", _rgb(0x2A, 0x2A, 0x2A)),
    "onion_past": ("rgb", _rgb(0x70, 0x90, 0xC8)),
    "onion_future": ("rgb", _rgb(0xC8, 0x90, 0x70)),
    "syntax_keyword": ("rgb", _rgb(0x6F, 0xB1, 0xFF)),
    "syntax_builtin": ("rgb", _rgb(0x9C, 0xDC, 0xFE)),
    "syntax_string": ("rgb", _rgb(0xCE, 0x91, 0x78)),
    "syntax_number": ("rgb", _rgb(0xB5, 0xCE, 0xA8)),
    "syntax_comment": ("rgb", _rgb(0x6A, 0x99, 0x55)),
    "syntax_operator": ("rgb", _rgb(0xD4, 0xD4, 0xD4)),
    "syntax_identifier": ("rgb", _rgb(0xDC, 0xDC, 0xDC)),
    "syntax_signal": ("rgb", _rgb(0xE6, 0x6E, 0x6E)),
    "syntax_gutter_bg": ("rgb", _rgb(0x1A, 0x1A, 0x1A)),
    "syntax_gutter_fg": ("rgb", _rgb(0x70, 0x70, 0x70)),
    "syntax_current_line": ("rgb", _rgb(0x2A, 0x2A, 0x2A)),
    "gradients": ("gradients", None),
    "cursors": ("cursors", None),
}
PLAYER_FIELDS = {"viewport_bg": ("rgb", DEFAULT_THEME["viewport_bg"])}


def _is_u8(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255


def _color_problem(v):
    if not isinstance(v, dict):
        return f"expected struct ColorRgb, got {type(v).__name__}"
    for k in ("r", "g", "b"):
        if k not in v:
            return f"missing field `{k}`"
        if not _is_u8(v[k]):
            return f"`{k}` = {v[k]!r} is not a u8"
    return None


def color_info(v) -> dict:
    """ColorRgb as hex + rgba (alpha is always 255: the theme colours are opaque)."""
    return {"hex": "#%02X%02X%02X" % (v["r"], v["g"], v["b"]), "rgba": [v["r"], v["g"], v["b"], 255],
            "css": f"rgba({v['r']}, {v['g']}, {v['b']}, 1)"}


def _check(kind, v, where, errs):
    """Mirror serde: return a display value, append the serde-level error if the crate would reject it."""
    if kind == "rgb":
        p = _color_problem(v)
        if p:
            errs.append(f"{where}: {p}")
            return {"invalid": v}
        return color_info(v)
    if kind == "opt_rgb":
        return None if v is None else _check("rgb", v, where, errs)
    if kind == "path":
        if v is not None and not isinstance(v, str):
            errs.append(f"{where}: expected a path string or null")
        return v
    if kind == "u8":
        if not _is_u8(v):
            errs.append(f"{where}: {v!r} is not a u8")
        return v
    if kind == "bool":
        if not isinstance(v, bool):
            errs.append(f"{where}: expected a boolean, got {v!r}")
        return v
    if kind == "str":
        if not isinstance(v, str):
            errs.append(f"{where}: expected a string, got {v!r}")
        return v
    if kind == "gradients":
        if v is None:
            return None
        if not isinstance(v, dict):
            errs.append(f"{where}: expected struct ThemeGradients")
            return {"invalid": v}
        out = {"enabled": v.get("enabled", True), "enabled_defaulted": "enabled" not in v}
        if not isinstance(out["enabled"], bool):
            errs.append(f"{where}.enabled: expected a boolean")
        for s in ("bar", "panel", "hover", "selected"):
            g = v.get(s)
            if not isinstance(g, dict):
                errs.append(f"{where}: missing field `{s}`" if g is None else f"{where}.{s}: expected struct GradientStops")
                continue
            out[s] = {}
            for e in ("top", "bottom"):
                if e not in g:
                    errs.append(f"{where}.{s}: missing field `{e}`")
                else:
                    out[s][e] = _check("rgb", g[e], f"{where}.{s}.{e}", errs)
        return out
    if kind == "cursors":
        if v is None:
            return None
        if not isinstance(v, dict):
            errs.append(f"{where}: expected struct CursorColors")
            return {"invalid": v}
        out = {}
        for s in ("fill", "outline", "accent"):
            if s not in v:
                errs.append(f"{where}: missing field `{s}`")
            else:
                out[s] = _check("rgb", v[s], f"{where}.{s}", errs)
        out["shadow"] = v.get("shadow", 45)
        out["shadow_defaulted"] = "shadow" not in v
        if not _is_u8(out["shadow"]):
            errs.append(f"{where}.shadow: {out['shadow']!r} is not a u8")
        return out
    return v


def analyse_theme(theme: dict):
    """Returns (fields rows, editor_errors, player_errors, unknown keys)."""
    rows, ed, pl = [], [], []
    if not isinstance(theme, dict):
        return rows, ["theme: expected struct Theme"], ["theme: expected struct Theme"], []
    for f in BASE_FIELDS:
        if f not in theme:
            ed.append(f"theme: missing field `{f}`")
            pl.append(f"theme: missing field `{f}`")
            rows.append({"field": f, "used_by": "editor+player", "state": "MISSING (required)"})
            continue
        e = []
        val = _check("rgb", theme[f], f"theme.{f}", e)
        ed += e
        pl += e
        rows.append({"field": f, "used_by": "editor+player", "state": "set", "value": val})
    for table_, who, errs in ((EDITOR_FIELDS, "editor", ed), (PLAYER_FIELDS, "player", pl)):
        for f, (kind, default) in table_.items():
            if f in theme:
                val = _check(kind, theme[f], f"theme.{f}", errs)
                rows.append({"field": f, "used_by": who, "state": "set", "value": val})
            else:
                dv = _check(kind, default, f, []) if default is not None else None
                rows.append({"field": f, "used_by": who, "state": "default", "value": dv})
    known = set(BASE_FIELDS) | set(EDITOR_FIELDS) | set(PLAYER_FIELDS)
    unknown = [k for k in theme if k not in known]
    return rows, ed, pl, unknown


_MAGIC_RE = __import__("re").compile(rb'"magic"\s*:\s*"q7s"')
_KIND_RE = __import__("re").compile(rb'"kind"\s*:\s*"theme"')


def looks_q7s(head: bytes) -> bool:
    """Cheap: a JSON object whose envelope says magic "q7s" and kind "theme" (serde writes them first)."""
    s = head[:4096].lstrip()
    return s[:1] == b"{" and bool(_MAGIC_RE.search(s)) and bool(_KIND_RE.search(s))


def _fmt_val(v):
    if isinstance(v, dict) and "hex" in v:
        return f"{v['hex']} rgba({', '.join(map(str, v['rgba']))})"
    if isinstance(v, dict) and "invalid" in v:
        return f"INVALID {json.dumps(v['invalid'])}"
    if v is None:
        return "none"
    return json.dumps(v, ensure_ascii=False)


@register
class Q7sConverter:
    id = "q7s"
    name = "q0editor / q0player theme (.q7s)"
    extensions = (".q7s",)
    description = ("q7s theme JSON envelope per q0editor settings.rs / q0player theme.rs: every Theme field with "
                   "hex + rgba, serde defaults, unknown fields, read_q7s validation, base64 canvas backdrop as an image child.")

    def sniff(self, head, path):
        if looks_q7s(head):
            return 1.2  # beats the generic JSON converter (max 0.75 + 0.25 ext hint)
        return 0.8 if path.lower().endswith(".q7s") else 0.0  # + ext hint beats JSON

    def convert(self, data, path, opts) -> Report:
        from .containers import convert_child
        rep = Report(self.id, self.name)
        problems = []  # read_q7s-equivalent failures (editor); player failures listed separately
        try:
            doc = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            rep.warn(f"not valid JSON: {e}")
            rep.data = {"raw": Blob(data, 0, "file")}
            rep.summary = {"valid": False}
            return rep
        if len(data) > MAX_THEME_BYTES:
            problems.append("theme exceeds the size limit (96 MiB)")
        if not isinstance(doc, dict):
            doc = {}
            problems.append("expected struct Q7sFile")
        env_errs = []
        for k, kind in (("magic", "str"), ("version", "u8"), ("kind", "str"), ("name", "str")):
            if k not in doc:
                env_errs.append(f"missing field `{k}`")
            else:
                _check(kind, doc[k], k, env_errs)
        if "theme" not in doc:
            env_errs.append("missing field `theme`")
        rows, ed, pl, unknown = analyse_theme(doc.get("theme"))
        serde_errs = env_errs + ed
        problems += serde_errs
        if not serde_errs:
            if doc["magic"] != "q7s":
                problems.append("not a q7s file")
            elif doc["kind"] != "theme":
                problems.append("q7s kind is not 'theme'")
            elif doc["version"] != 1:
                problems.append(f"unsupported q7s version {doc['version']}")
        theme = doc.get("theme") if isinstance(doc.get("theme"), dict) else {}
        dark = theme.get("canvas_background_darkening")
        if _is_u8(dark) and dark > 100:
            rep.warn(f"canvas_background_darkening {dark} is clamped to 100 on load")
        if theme.get("canvas_background_image") is not None:
            rep.warn("theme.canvas_background_image is a local path; write_q7s never stores one (it embeds canvas_backdrop instead)")
        backdrop = None
        bd = doc.get("canvas_backdrop")
        if bd is not None:
            backdrop = {}
            if not isinstance(bd, dict) or not isinstance(bd.get("extension"), str) or not isinstance(bd.get("data_base64"), str):
                problems.append("canvas_backdrop: expected {extension: string, data_base64: string}")
            else:
                ext = bd["extension"]
                backdrop["extension"] = ext
                backdrop["base64_chars"] = len(bd["data_base64"])
                if ext not in BACKDROP_EXTS:
                    problems.append("q7s canvas backdrop has an unsupported image extension")
                else:
                    try:
                        img = base64.b64decode(bd["data_base64"], validate=True)
                    except (binascii.Error, ValueError) as e:
                        problems.append(f"canvas backdrop base64: {e}")
                        img = None
                    if img is not None:
                        backdrop["bytes"] = len(img)
                        if len(img) > MAX_THEME_BACKDROP_BYTES:
                            problems.append("q7s canvas backdrop exceeds the image size limit")
                        child = convert_child(img, f"{path}!/canvas_backdrop.{ext}", opts)
                        backdrop["child_format"] = child.format_id
                        rep.children.append(child)
                        if child.format_id in ("generic",) or child.errors:
                            problems.append("canvas backdrop does not decode as an image")
        known_env = {"magic", "version", "kind", "name", "theme", "canvas_backdrop"}
        unknown_env = [k for k in doc if k not in known_env]
        valid_editor = not problems
        player_ok = not (env_errs or pl) and doc.get("magic") == "q7s" and doc.get("kind") == "theme" and doc.get("version") == 1
        rep.data = {
            "envelope": {k: doc.get(k) for k in ("magic", "version", "kind", "name")},
            "theme_fields": rows,
            "unknown_theme_fields": unknown,
            "unknown_envelope_fields": unknown_env,
            "canvas_backdrop": backdrop,
            "problems": problems,
            "player_problems": pl if not env_errs else env_errs + pl,
            "valid_for_q0editor": valid_editor,
            "valid_for_q0player": player_ok,
        }
        for p in problems:
            rep.warn(p)
        set_n = sum(1 for r in rows if r["state"] == "set")
        rep.summary = {"name": doc.get("name"), "version": doc.get("version"), "fields_set": set_n,
                       "fields_defaulted": sum(1 for r in rows if r["state"] == "default"),
                       "unknown_fields": unknown + unknown_env, "has_backdrop": backdrop is not None,
                       "valid_for_q0editor": valid_editor, "valid_for_q0player": player_ok, "valid": valid_editor}
        lines = ["| field | used by | state | value |", "|---|---|---|---|"]
        for r in rows:
            lines.append(f"| {r['field']} | {r['used_by']} | {r['state']} | {_fmt_val(r.get('value'))} |")
        rep.markdown_sections.append(("Theme fields", "\n".join(lines)))
        if unknown or unknown_env:
            rep.markdown_sections.append(("Unknown fields (ignored by both apps)", "\n".join(f"- {k}" for k in unknown_env + ["theme." + k for k in unknown])))
        if problems or pl:
            rep.markdown_sections.append(("Problems", "\n".join([f"- editor: {p}" for p in problems] + [f"- player: {p}" for p in pl])))
        return rep


# ---------------------------------------------------------------- .q0build
PROFILE_SCHEMA = {
    "movie": ("opt_path", None), "icon": ("opt_path", None), "repack": ("bool", True),
    "manifest": ("manifest", None),
    "targets": ("struct", {"windows_x64": ("bool", True), "windows_arm64": ("bool", False),
                           "linux_appimage": ("bool", False), "android_apk": ("bool", False)}),
    "windows": ("struct", {"file_info": ("bool", True)}),
    "linux": ("struct", {"category": ("str", "Game")}),
    "android": ("struct", {"drop_open_with": ("bool", True)}),
    "output": ("struct", {"folder": ("opt_path", None), "pattern": ("str", "{name}-{version}-{target}"),
                          "zip": ("bool", False), "checksums": ("bool", True), "verify": ("bool", True),
                          "open_folder": ("bool", True), "keep_log": ("bool", True)}),
}


def _check_scalar(kind, v, where, errs):
    if kind == "opt_path":
        if v is not None and not isinstance(v, str):
            errs.append(f"{where}: expected a path string or null")
        return
    _check(kind, v, where, errs)


def looks_q0build(head: bytes, path: str) -> bool:
    if path.lower().endswith(".q0build"):
        return True
    s = head[:4096].lstrip()
    return s[:1] == b"{" and b'"targets"' in s and b'"manifest"' in s and (b'"windows_x64"' in head or b'"repack"' in head)


@register
class Q0BuildProfileConverter:
    id = "q0build"
    name = "Q0Build profile (.q0build)"
    extensions = (".q0build",)
    description = "Q0Build profile JSON per q0build/src/profile.rs: every option with serde default/state, unknown keys, output file stems, embedded Manifest::problems."

    def sniff(self, head, path):
        if path.lower().endswith(".q0build"):
            return 0.95 if head.lstrip()[:1] == b"{" else 0.4
        return 0.8 if looks_q0build(head, path) else 0.0

    def convert(self, data, path, opts) -> Report:
        from .qvm import manifest_problems
        rep = Report(self.id, self.name)
        try:
            doc = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            rep.warn(f"Profile::load would fail: {e}")
            rep.data = {"raw": Blob(data, 0, "file")}
            rep.summary = {"valid": False}
            return rep
        errs, rows, unknown, eff = [], [], [], {}
        if not isinstance(doc, dict):
            errs.append("expected struct Profile")
            doc = {}
        for k, (kind, d) in PROFILE_SCHEMA.items():
            if kind == "struct":
                sub = doc.get(k, {})
                if not isinstance(sub, dict):
                    errs.append(f"{k}: expected a struct")
                    sub = {}
                eff[k] = {}
                for f, (fk, fd) in d.items():
                    present = f in sub
                    v = sub[f] if present else fd
                    if present:
                        _check_scalar(fk, v, f"{k}.{f}", errs)
                    eff[k][f] = v
                    rows.append({"field": f"{k}.{f}", "type": fk, "state": "set" if present else "default", "value": v, "default": fd})
                unknown += [f"{k}.{x}" for x in sub if x not in d]
            elif kind == "manifest":
                m = doc.get(k)
                rows.append({"field": k, "type": "q0qir::Manifest", "state": "set" if k in doc else "default",
                             "value": "(see Manifest)" if k in doc else "Manifest::default()"})
                eff[k] = m
            else:
                present = k in doc
                v = doc[k] if present else d
                if present:
                    _check_scalar(kind, v, k, errs)
                eff[k] = v
                rows.append({"field": k, "type": kind, "state": "set" if present else "default", "value": v, "default": d})
        unknown += [x for x in doc if x not in PROFILE_SCHEMA]
        man = doc.get("manifest")
        mprob = manifest_problems(man) if isinstance(man, dict) else []
        app = (man or {}).get("app", {}) if isinstance(man, dict) else {}
        name, ver = app.get("name", "My q0 App"), app.get("version", "1.0.0")
        movie = eff.get("movie")
        out_folder = eff["output"]["folder"] or (os.path.join(os.path.dirname(movie), "build") if isinstance(movie, str) else None)
        pat = eff["output"]["pattern"] if isinstance(eff["output"]["pattern"], str) else ""
        targets = [t for t, on in (("windows-x64", eff["targets"]["windows_x64"]), ("windows-arm64", eff["targets"]["windows_arm64"]),
                                    ("linux-x86_64", eff["targets"]["linux_appimage"]), ("android-arm64", eff["targets"]["android_apk"])) if on is True]
        stems = {t: pat.replace("{name}", str(name)).replace("{version}", str(ver)).replace("{target}", t).replace(" ", "-") for t in targets}
        rep.data = {"fields": rows, "effective": eff, "unknown_fields": unknown, "load_errors": errs,
                    "manifest": man, "manifest_problems": mprob, "output_folder": out_folder,
                    "file_stems_without_date": stems, "valid_for_q0build": not errs}
        for e in errs:
            rep.warn(f"Profile::load would fail: {e}")
        for p in mprob:
            rep.warn(f"manifest: {p}")
        if unknown:
            rep.warn(f"unknown fields (ignored by serde): {unknown}")
        rep.summary = {"movie": movie, "app": name, "version": ver, "targets": targets,
                       "fields_set": sum(1 for r in rows if r["state"] == "set"), "unknown_fields": unknown,
                       "manifest_problems": len(mprob), "valid": not errs}
        lines = ["| field | type | state | value | default |", "|---|---|---|---|---|"]
        for r in rows:
            lines.append(f"| {r['field']} | {r['type']} | {r['state']} | {json.dumps(r['value'], ensure_ascii=False)} | {json.dumps(r.get('default'), ensure_ascii=False)} |")
        rep.markdown_sections.append(("Profile", "\n".join(lines)))
        if isinstance(man, dict):
            rep.markdown_sections.append(("Manifest", "```json\n" + json.dumps(man, indent=2, ensure_ascii=False) + "\n```"))
        return rep
