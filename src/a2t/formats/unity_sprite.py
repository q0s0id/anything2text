"""Unity Sprite -> image: crop of the decoded texture / SpriteAtlas page (stdlib only; used by ``unity``).

Follows UnityPy's ``SpriteHelper.get_image_from_sprite`` (what AssetStudio does too) so exported sprites match:
* render data = the SpriteAtlas entry (``m_RenderDataMap[m_RenderDataKey]``) when the sprite has an atlas (``m_SpriteAtlas``
  PPtr, else the atlas whose name equals ``m_AtlasTags[0]``), otherwise the sprite's own ``m_RD``;
* texture (+ ``alphaTexture``: its red channel replaces alpha, ETC1 split-alpha) cropped at ``textureRect`` in Unity's
  bottom-up texture space, coordinates rounded like PIL's ``crop`` (``round()``), pixels outside the texture -> 0;
* packed sprites un-rotated by ``settingsRaw`` packing rotation (flip H / flip V / 180 / 90 -> PIL transposes
  FLIP_LEFT_RIGHT / FLIP_TOP_BOTTOM / ROTATE_180 / ROTATE_270 on the bottom-up image), then flipped to top-down;
* tight packing with a tight mesh: texels outside the sprite mesh's triangles (UVs mapped to texture pixels, pixel
  centres tested) become transparent - UnityPy instead re-renders the triangles at their vertex positions, which gives
  the same pixels for unrotated meshes but can differ by a pixel row/column at the rect edges.
"""
from __future__ import annotations


def guid_key(k):
    """m_RenderDataKey / map key (pair<GUID, SInt64>) -> hashable tuple."""
    if isinstance(k, (list, tuple)) and len(k) == 2:
        g, n = k
        if isinstance(g, dict):
            g = tuple(g.get(f"data[{i}]", g.get(f"data_{i}_")) for i in range(4))
        elif isinstance(g, list):
            g = tuple(g)
        return (g, n)
    return None


def atlas_entry(atlas, key):
    """SpriteAtlasData dict for ``key`` in a decoded SpriteAtlas, or None."""
    m = atlas.get("m_RenderDataMap") if isinstance(atlas, dict) else None
    want = guid_key(key)
    if not isinstance(m, dict) or want is None:
        return None
    for kv in m.get("$map", []):
        if isinstance(kv, list) and len(kv) == 2 and guid_key(kv[0]) == want and isinstance(kv[1], dict):
            return kv[1]
    return None


def _pil_round(x):
    return int(round(float(x)))


def crop(tw, th, rgba, rect):
    """Crop (x, y, w, h) in bottom-up texture pixels -> (w, h, rows bottom-up as list of bytes)."""
    x0, y0 = _pil_round(rect[0]), _pil_round(rect[1])
    x1, y1 = _pil_round(rect[0] + rect[2]), _pil_round(rect[1] + rect[3])
    w, h = max(0, x1 - x0), max(0, y1 - y0)
    rows = []
    stride = tw * 4
    for y in range(y0, y1):
        if 0 <= y < th and x0 < tw and x1 > 0:
            a, b = max(0, x0), min(tw, x1)
            row = bytes((a - x0) * 4) + rgba[y * stride + a * 4:y * stride + b * 4] + bytes((x1 - b) * 4)
        else:
            row = bytes(w * 4)
        rows.append(row)
    return w, h, rows


def _px(row, i):
    return row[i * 4:i * 4 + 4]


def transform(w, h, rows, rotation):
    """Undo the atlas packing rotation (rotation codes: 1 flip H, 2 flip V, 3 rotate 180, 4 rotate 90)."""
    if rotation == 1:
        return w, h, [b"".join(_px(r, i) for i in range(w - 1, -1, -1)) for r in rows]
    if rotation == 2:
        return w, h, rows[::-1]
    if rotation == 3:
        return w, h, [b"".join(_px(r, i) for i in range(w - 1, -1, -1)) for r in rows[::-1]]
    if rotation == 4:   # PIL ROTATE_270 (90 degrees clockwise): new[y][x] = old[h - 1 - x][y]
        return h, w, [b"".join(_px(rows[h - 1 - x], y) for x in range(h)) for y in range(w)]
    return w, h, rows


def merge_alpha(rgba, alpha_rgba):
    out = bytearray(rgba)
    out[3::4] = alpha_rgba[0::4][:len(out) // 4]
    return bytes(out)


def mask_triangles(tw, th, rgba, uvs, tris):
    """Copy of ``rgba`` with every texel whose centre lies outside all UV triangles made transparent (0, 0, 0, 0)."""
    keep = bytearray(tw * th)
    for t in tris:
        if len(t) < 3:
            continue
        try:
            (ax, ay), (bx, by), (cx, cy) = [(uvs[i][0] * tw, uvs[i][1] * th) for i in t[:3]]
        except (IndexError, TypeError):
            continue
        d = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if d == 0:
            continue
        eps = 1e-6 * abs(d)
        for y in range(max(0, int(min(ay, by, cy))), min(th, int(max(ay, by, cy)) + 1)):
            py = y + 0.5
            for x in range(max(0, int(min(ax, bx, cx))), min(tw, int(max(ax, bx, cx)) + 1)):
                px = x + 0.5
                w0 = (bx - px) * (cy - py) - (by - py) * (cx - px)
                w1 = (cx - px) * (ay - py) - (cy - py) * (ax - px)
                w2 = (ax - px) * (by - py) - (ay - py) * (bx - px)
                if d > 0 and w0 >= -eps and w1 >= -eps and w2 >= -eps or d < 0 and w0 <= eps and w1 <= eps and w2 <= eps:
                    keep[y * tw + x] = 1
    out = bytearray(rgba)
    for i, k in enumerate(keep):
        if not k:
            out[i * 4:i * 4 + 4] = b"\0\0\0\0"
    return bytes(out), sum(keep)


def sprite_image(tex, rd, alpha=None, mesh=None):
    """tex / alpha = (w, h, rgba bottom-up); rd = render data dict (textureRect, settingsRaw); mesh = (uv0 list, triangle
    index tuples) for tight sprites. -> (w, h, rgba top-down, notes dict)."""
    tw, th, rgba = tex
    notes = {}
    if alpha and alpha[0] == tw and alpha[1] == th:
        rgba = merge_alpha(rgba, alpha[2])
        notes["alpha_from"] = "alphaTexture red channel"
    s = rd.get("settingsRaw")
    s = s if isinstance(s, int) else 0
    packed, tight_pack, rotation, tight_mesh = s & 1, not (s >> 1 & 1), s >> 2 & 15, not (s >> 6 & 1)
    if tight_pack and tight_mesh and mesh and mesh[0] and mesh[1]:
        rgba, n = mask_triangles(tw, th, rgba, mesh[0], mesh[1])
        notes["mask"] = f"tight mesh: {len(mesh[1])} triangles, {n} texels kept"
    r = rd.get("textureRect") or {}
    rect = [r.get("x", 0.0), r.get("y", 0.0), r.get("width", 0.0), r.get("height", 0.0)]
    w, h, rows = crop(tw, th, rgba, rect)
    notes["crop"] = [_pil_round(rect[0]), _pil_round(rect[1]), w, h]
    notes["settings_raw"] = s
    if packed and rotation in (1, 2, 3, 4):
        w, h, rows = transform(w, h, rows, rotation)
        notes["unrotated"] = {1: "flip_horizontal", 2: "flip_vertical", 3: "rotate_180", 4: "rotate_90"}[rotation]
    return w, h, b"".join(rows[::-1]), notes
