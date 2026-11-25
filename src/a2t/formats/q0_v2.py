"""Native Python port of the q1s v2 body reader (q0s-format crate `v2.rs`).

Source: github.com/q0s0id/q0idmation tag v0.1.0-beta.7, crate `q0s-format`,
file `src/v2.rs` (line numbers below refer to that file):

* ``parse_body``        7768-8285  (ported: header + asset table; stops at q0rgs)
* ``parse_asset``       8286-8482  (ported: Bitmap, Vector unpacked/packed, Q0v,
                                    Q0v reference, Raster, Model envelope; NOT yet: Rig)
* ``three::wire::inflate_from`` wire.rs 165 (ported; inner ``read_model_raw`` not yet)
* ``pixels::read_raster`` pixels.rs 826-863 (ported, + from_packed validity check)
* ``read_packed_path``  6671-6775  (ported) + ``packed_value``/``nudged``/
  ``quadratic_handle`` 6471-6538 (ported), ``read_optional_vec2`` 8883 (ported)
* ``Cursor::read_varint/read_zigzag``  io.rs 63-83 (ported)

Values are produced in exactly the shape ``serde_json::to_value(ProjectV2)``
gives (what ``bin/q0dump dump`` prints under ``decoded.project``): externally
tagged enums (``{"Vector": {...}}``), unit enums as strings (``"Round"``),
``Option`` as ``null``, bytes as standard padded base64, map keys as strings,
object keys sorted (serde_json ``Value`` without ``preserve_order``).  f32
values are Python floats holding the exact f32 value: q0dump goes through
``to_value``, which widens f32 to f64, so its JSON prints the same digits as
Python's ``repr`` (e.g. ``1.100000023841858``).  Non-finite floats become
``None`` like serde_json does.

The reader decodes as far as the port goes and then stops: the result carries
the decoded prefix, the list of top-level keys that are complete, and the
remaining body bytes (``rest``) with their body offset, so a caller can keep
them as a raw blob.
"""
from __future__ import annotations

import base64
import copy
import math
import struct
import zlib

BODY_FLAG_PACKED_PATHS = 1
Q1S_VERSION_ASSET_NAMES = 5
Q1S_VERSION_Q0V_ASSETS = 7
Q1S_VERSION_RIGGING = 15
Q1S_VERSION_STAGE_BACKGROUND = 24
Q1S_VERSION_SHARED_MEDIA = 38
Q1S_VERSION_THREE_D = 44
Q1S_VERSION_RASTER = 49

ASSET_KIND_BITMAP = 1
ASSET_KIND_VECTOR = 2
ASSET_KIND_Q0V = 3
ASSET_KIND_RIG = 4
ASSET_KIND_Q0V_REFERENCE = 5
ASSET_KIND_MODEL = 6
ASSET_KIND_RASTER = 7

PACKED_PATHS_HERE = 0
PACKED_PATHS_REPEATED = 1
PACKED_HAS_IN = 1
PACKED_HAS_OUT = 2
PACKED_POINT_ON_GRID = 4
PACKED_IN_SHIFT = 3
PACKED_OUT_SHIFT = 5
PACKED_NUDGED = 0x80
PACKED_GRID = 40.0
PACKED_MAX_NUDGE = 1 << 10
HANDLE_RAW, HANDLE_ON_GRID, HANDLE_QUADRATIC, HANDLE_SHARED = 0, 1, 2, 3

CAP_SHAPES = {0: "Round", 1: "Butt", 2: "Square"}
JOIN_SHAPES = {0: "Bevel", 1: "Miter", 2: "Round"}

# Set to a set() to collect every packed anchor header byte decoded (tests).
PACKED_TRACE = None

_F32 = struct.Struct("<f")
_U32 = struct.Struct("<I")


class V2Error(ValueError):
    """Mirrors the crate's `Error` (Validation / InvalidAssetKind / UnexpectedEof...)."""


class Unported(Exception):
    """Raised internally when the reader reaches a construct not ported yet."""

    def __init__(self, section: str, pos: int):
        super().__init__(section)
        self.section = section
        self.pos = pos


# ---------------------------------------------------------------- f32 helpers

def f32(x: float) -> float:
    """Round a Python float to the nearest f32 (exact for single +,-,*,/ of f32s)."""
    try:
        return _F32.unpack(_F32.pack(x))[0]
    except OverflowError:
        return math.copysign(math.inf, x)


def f32_bits(x: float) -> int:
    return _U32.unpack(_F32.pack(x))[0]


def f32_from_bits(b: int) -> float:
    return _F32.unpack(_U32.pack(b & 0xFFFFFFFF))[0]


def json_f32(x: float):
    """serde_json writes non-finite floats as null."""
    return x if math.isfinite(x) else None


def is_sign_negative(x: float) -> bool:
    return math.copysign(1.0, x) < 0


def packed_value(steps: int) -> float:  # v2.rs 6471
    return f32(f32(steps) / PACKED_GRID)


def nudged(steps: int, nudge: int) -> float:  # v2.rs 6497
    base = packed_value(steps)
    if nudge == 0:
        return base
    if base == 0.0 or abs(nudge) > PACKED_MAX_NUDGE:
        raise V2Error("invalid packed nudge")
    value = f32_from_bits(f32_bits(base) + nudge)
    if math.isfinite(value) and is_sign_negative(value) == is_sign_negative(base):
        return value
    raise V2Error("invalid packed nudge")


_TWO_THIRDS = f32(2.0 / 3.0)


def quadratic_handle(point: float, control: float) -> float:  # v2.rs 6514
    return f32(point + f32(f32(control - point) * _TWO_THIRDS))


# ---------------------------------------------------------------- cursor

class Cursor:
    """Port of q0s-format io.rs `Cursor` (little-endian, bounds-checked)."""

    def __init__(self, data: bytes, offset: int = 0):
        self.data = data
        self.offset = offset

    def remaining(self) -> int:
        return max(0, len(self.data) - self.offset)

    def read_exact(self, n: int) -> bytes:
        if n > self.remaining():
            raise V2Error(f"unexpected end of data at body offset {self.offset} (need {n})")
        b = self.data[self.offset:self.offset + n]
        self.offset += n
        return b

    def read_u8(self) -> int:
        return self.read_exact(1)[0]

    def read_u16(self) -> int:
        return int.from_bytes(self.read_exact(2), "little")

    def read_u32(self) -> int:
        return int.from_bytes(self.read_exact(4), "little")

    def read_i16(self) -> int:
        return int.from_bytes(self.read_exact(2), "little", signed=True)

    def read_f32(self) -> float:
        return _F32.unpack(self.read_exact(4))[0]

    def read_string_u16(self) -> str:
        b = self.read_exact(self.read_u16())
        try:
            return b.decode("utf-8")
        except UnicodeDecodeError as e:
            raise V2Error("invalid utf-8") from e

    def read_varint(self) -> int:  # io.rs 63
        value = 0
        for shift in range(0, 35, 7):
            byte = self.read_u8()
            bits = byte & 0x7F
            if shift == 28 and bits > 0x0F:
                raise V2Error("varint exceeds 32 bits")
            value |= bits << shift
            if byte & 0x80 == 0:
                return value
        raise V2Error("varint exceeds 32 bits")

    def read_zigzag(self) -> int:  # io.rs 80
        v = self.read_varint()
        r = (v >> 1) ^ -(v & 1)
        return ((r + (1 << 31)) % (1 << 32)) - (1 << 31)  # as i32

    def read_bool(self, what: str) -> bool:
        b = self.read_u8()
        if b > 1:
            raise V2Error(f"invalid {what} flag")
        return b == 1


# ---------------------------------------------------------------- value shapes

def rgba(b: bytes) -> dict:
    return {"a": b[3], "b": b[2], "g": b[1], "r": b[0]}


def vec2(x: float, y: float) -> dict:
    return {"x": json_f32(x), "y": json_f32(y)}


def anchor(point: dict, in_handle, out_handle) -> dict:
    return {"in_handle": in_handle, "out_handle": out_handle, "point": point}


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def read_optional_vec2(c: Cursor):  # v2.rs 8883
    flag = c.read_u8()
    if flag == 0:
        return None
    if flag == 1:
        return vec2(c.read_f32(), c.read_f32())
    raise V2Error("invalid optional-vec2 flag")


# ---------------------------------------------------------------- packed paths

def _step(a: int, b: int) -> int:
    r = a + b
    if not -(1 << 31) <= r < (1 << 31):
        raise V2Error("packed path step overflows")
    return r


def read_packed_path(c: Cursor, state: dict) -> dict:  # v2.rs 6671
    """`state` holds `previous` (i32, i32) and `control` Option<(i32, i32)> across paths of one asset."""
    closed = c.read_u8()
    if closed > 1:
        raise V2Error("invalid path closed flag")
    anchors = []
    for _ in range(c.read_u16()):
        header = c.read_u8()
        if "seen" in state:  # optional instrumentation for tests
            state["seen"].add(header)
        has = [bool(header & PACKED_HAS_IN), bool(header & PACKED_HAS_OUT)]
        modes = [(header >> PACKED_IN_SHIFT) & 3, (header >> PACKED_OUT_SHIFT) & 3]
        for side in range(2):
            if not has[side] and modes[side] != HANDLE_RAW:
                raise V2Error("invalid packed anchor flags")
        if header & PACKED_POINT_ON_GRID == 0:
            if modes != [HANDLE_RAW, HANDLE_RAW] or header & PACKED_NUDGED:
                raise V2Error("invalid packed anchor flags")
            point = vec2(c.read_f32(), c.read_f32())
            handles = [None, None]
            for i in range(2):
                if has[i]:
                    handles[i] = vec2(c.read_f32(), c.read_f32())
            state["control"] = None
            anchors.append(anchor(point, handles[0], handles[1]))
            continue
        nudge = bool(header & PACKED_NUDGED)

        def read_nudge() -> int:
            return c.read_zigzag() if nudge else 0

        px, py = state["previous"]
        x = _step(px, c.read_zigzag())
        y = _step(py, c.read_zigzag())
        state["previous"] = (x, y)
        ax = nudged(x, read_nudge())
        ay = nudged(y, read_nudge())
        shared, state["control"] = state["control"], None
        handles = [None, None]
        for side in range(2):
            if not has[side]:
                continue
            mode = modes[side]
            if mode == HANDLE_RAW:
                handles[side] = vec2(c.read_f32(), c.read_f32())
            elif mode == HANDLE_ON_GRID:
                sx = _step(x, c.read_zigzag())
                sy = _step(y, c.read_zigzag())
                hx = nudged(sx, read_nudge())
                hy = nudged(sy, read_nudge())
                handles[side] = vec2(hx, hy)
            elif mode == HANDLE_QUADRATIC:
                sx = _step(x, c.read_zigzag())
                sy = _step(y, c.read_zigzag())
                if side == 1:
                    state["control"] = (sx, sy)
                handles[side] = vec2(quadratic_handle(ax, packed_value(sx)), quadratic_handle(ay, packed_value(sy)))
            else:
                if shared is None or side != 0:
                    raise V2Error("packed handle has no curve to share")
                handles[side] = vec2(quadratic_handle(ax, packed_value(shared[0])),
                                     quadratic_handle(ay, packed_value(shared[1])))
        anchors.append(anchor(vec2(ax, ay), handles[0], handles[1]))
    return {"anchors": anchors, "closed": closed == 1}


# ---------------------------------------------------------------- raster (pixels.rs)

TILE = 64
TILE_BYTES = TILE * TILE * 4
MAX_TILES_PER_DRAWING = 8192
MAX_TILES_PER_FILE = 131_072
TILE_DATA, TILE_REPEAT = 0, 1


def check_raster_tile(packed: bytes) -> None:
    """`RasterTile::from_packed` (pixels.rs 207) validity: raw deflate to exactly one tile."""
    d = zlib.decompressobj(-15)
    try:
        out = d.decompress(packed, TILE_BYTES + 1)
    except zlib.error as e:
        raise V2Error("raster tile is damaged") from e
    if not d.eof or len(out) != TILE_BYTES or d.unused_data or d.unconsumed_tail:
        raise V2Error("raster tile is damaged")


def read_raster(c: Cursor, asset_id: int, seen: list) -> dict:  # pixels.rs 826
    """Serde shape (pixels.rs `json::Shape`): {asset_id, tiles: [[x, y, b64(packed)]...]} in
    BTreeMap (x, y) order; `packed()` returns the bytes as read from the file."""
    count = c.read_u32()
    if count > MAX_TILES_PER_DRAWING:
        raise V2Error("raster drawing holds too many tiles")
    tiles: dict = {}
    for _ in range(count):
        tx, ty = c.read_i16(), c.read_i16()
        tag = c.read_u8()
        if tag == TILE_DATA:
            if len(seen) >= MAX_TILES_PER_FILE:
                raise V2Error("file holds too many raster tiles")
            packed = c.read_exact(c.read_u32())
            check_raster_tile(packed)
            seen.append(packed)
        elif tag == TILE_REPEAT:
            index = c.read_u32()
            if index >= len(seen):
                raise V2Error("raster tile repeats one not yet read")
            packed = seen[index]
        else:
            raise V2Error("invalid raster tile tag")
        if (tx, ty) in tiles:
            raise V2Error("raster drawing repeats a tile position")
        tiles[(tx, ty)] = packed
    return {"asset_id": asset_id, "tiles": [[x, y, b64(tiles[(x, y)])] for x, y in sorted(tiles)]}


# ---------------------------------------------------------------- 3D model (three/wire.rs)

MAX_MODEL_BYTES = 1 << 30


def read_model_envelope(c: Cursor) -> bytes:
    """`three::wire::inflate_from` (wire.rs 165): u32 raw_len, u32 packed_len, raw deflate.

    serde (`wire::serde_model`) emits base64 of `model_to_bytes(model)`, i.e. the
    model re-written and re-deflated (miniz level 6). For files written by the
    crate that equals the envelope bytes as stored, which is what is returned
    (the differential test checks it). NOT yet ported: `read_model_raw`
    (wire.rs ~330-) -- the inner node/material/texture/mesh/clip structure is
    inflated and length-checked but not validated or decoded.
    """
    start = c.offset
    ln, packed_len = c.read_u32(), c.read_u32()
    packed = c.read_exact(packed_len)
    if ln > MAX_MODEL_BYTES or ln > len(packed) * 1032 + 64:
        raise V2Error("3D data is too large")
    d = zlib.decompressobj(-15)
    try:
        raw = d.decompress(packed, ln + 1)
    except zlib.error as e:
        raise V2Error("3D data is damaged") from e
    if len(raw) != ln:
        raise V2Error("3D data is damaged")
    return c.data[start:c.offset]


# ---------------------------------------------------------------- assets

def _read_stroke(c: Cursor):
    flag = c.read_u8()
    if flag == 0:
        return None
    if flag == 1:  # legacy, implicit round cap / bevel join
        color = rgba(c.read_exact(4))
        width = c.read_f32()
        return {"cap": "Round", "color": color, "join": "Bevel", "width": json_f32(width)}
    if flag in (2, 3):
        color = rgba(c.read_exact(4))
        width = c.read_f32()
        cb = c.read_u8()
        if cb == 0:
            cap = "Round"
        elif cb == 1:
            cap = "Butt"
        elif cb == 2 and flag == 3:
            cap = "Square"
        else:
            raise V2Error("invalid stroke cap byte")
        join = "Bevel"
        if flag == 3:
            jb = c.read_u8()
            if jb not in JOIN_SHAPES:
                raise V2Error("invalid stroke join byte")
            join = JOIN_SHAPES[jb]
        return {"cap": cap, "color": color, "join": join, "width": json_f32(width)}
    raise V2Error("invalid has_stroke flag")


def parse_asset(c: Cursor, version: int, packed: bool, earlier: list, media: dict):  # v2.rs 8286
    """Returns (asset_json, asset_name_or_None). Raises Unported for Rig/Model/Raster."""
    start = c.offset
    asset_id = c.read_u16()
    kind = c.read_u8()
    asset_name = None
    if version >= Q1S_VERSION_ASSET_NAMES:
        n = c.read_string_u16()
        asset_name = n or None
    if kind == ASSET_KIND_BITMAP:
        width, height = c.read_u16(), c.read_u16()
        data = c.read_exact(c.read_u32())
        asset = {"Bitmap": {"asset_id": asset_id, "height": height, "rgba": b64(data), "width": width}}
    elif kind == ASSET_KIND_VECTOR:
        fl = c.read_u8()
        if fl == 0:
            fill = None
        elif fl == 1:
            fill = rgba(c.read_exact(4))
        else:
            raise V2Error("invalid has_fill flag")
        stroke = _read_stroke(c)
        repeated = False
        if packed:
            k = c.read_u8()
            if k not in (PACKED_PATHS_HERE, PACKED_PATHS_REPEATED):
                raise V2Error("invalid packed paths kind")
            repeated = k == PACKED_PATHS_REPEATED
        path_count = 0 if repeated else c.read_u16()
        paths = []
        if repeated:
            rid = c.read_u16()
            for a in earlier:
                v = a.get("Vector")
                if v is not None and v["asset_id"] == rid:
                    paths = copy.deepcopy(v["paths"])
                    break
            else:
                raise V2Error("packed paths repeat a missing drawing")
        state = {"previous": (0, 0), "control": None}
        if PACKED_TRACE is not None:
            state["seen"] = PACKED_TRACE
        for _ in range(path_count):
            if packed:
                paths.append(read_packed_path(c, state))
                continue
            closed = c.read_u8()
            if closed > 1:
                raise V2Error("invalid path closed flag")
            anchors = []
            for _ in range(c.read_u16()):
                point = vec2(c.read_f32(), c.read_f32())
                ih = read_optional_vec2(c)
                oh = read_optional_vec2(c)
                anchors.append(anchor(point, ih, oh))
            paths.append({"anchors": anchors, "closed": closed == 1})
        asset = {"Vector": {"asset_id": asset_id, "fill": fill, "paths": paths, "stroke": stroke}}
    elif kind == ASSET_KIND_Q0V and version >= Q1S_VERSION_Q0V_ASSETS:
        data = c.read_exact(c.read_u32())
        asset = {"Q0v": {"asset_id": asset_id, "bytes": b64(data)}}
    elif kind == ASSET_KIND_Q0V_REFERENCE and version >= Q1S_VERSION_SHARED_MEDIA:
        original = c.read_u16()
        if original not in media["by_id"]:
            raise V2Error("shared media reference must name an earlier media asset")
        asset = {"Q0v": {"asset_id": asset_id, "bytes": media["by_id"][original]}}
    elif kind == ASSET_KIND_RIG and version >= Q1S_VERSION_RIGGING:
        asset = {"Rig": read_rig_asset(c, asset_id, version, start)}
    elif kind == ASSET_KIND_MODEL and version >= Q1S_VERSION_THREE_D:
        asset = {"Model": {"asset_id": asset_id, "data": b64(read_model_envelope(c))}}
    elif kind == ASSET_KIND_RASTER and version >= Q1S_VERSION_RASTER:
        asset = {"Raster": read_raster(c, asset_id, media["tiles"])}
    else:
        raise V2Error(f"invalid asset kind {kind}")
    if "Q0v" in asset:
        if asset_id in media["by_id"]:
            raise V2Error("duplicate media asset id")
        media["by_id"][asset_id] = asset["Q0v"]["bytes"]
    return asset, asset_name


# ---------------------------------------------------------------- q0rgs (stage 2)

Q1S_VERSION_SKEW = 3
Q1S_VERSION_KEYFRAMES = 4
Q1S_VERSION_LAYER_FOLDERS = 6
Q1S_VERSION_EASING = 8
Q1S_VERSION_APPEARANCE_MASKS = 9
Q1S_VERSION_LAYER_STATE = 12
Q1S_VERSION_PLACEMENT_FX = 14
Q1S_VERSION_AUDIO_CLIP_FX = 19
Q1S_VERSION_Q0RG_PLAYBACK = 25
Q1S_VERSION_ANISOTROPIC_FX = 27
Q1S_VERSION_MANUAL_Q0RG_PLAYBACK = 28
Q1S_VERSION_TIMELINE_MASKS = 31
Q1S_VERSION_LAYER_FRAME_COUNTS = 32
Q1S_VERSION_TINT = 34
Q1S_VERSION_Q0RG_CLOCK = 36
Q1S_VERSION_Q0RG_SPEED = 37
Q1S_VERSION_SHAPE_TWEENS = 39
Q1S_VERSION_TRANSFORM_PIVOTS = 42
Q1S_VERSION_SHADOW_QUALITY = 43
Q1S_VERSION_MASK_PREVIEW = 46
Q1S_VERSION_LAYER_FX = 50
Q1S_VERSION_OUTLINE_FX = 51

EASING_FAMILIES = ["Quad", "Cubic", "Quart", "Quint", "Sine", "Expo", "Circ", "Back", "Elastic", "Bounce"]
EASING_MODES = ["In", "Out", "InOut"]
BLEND_MODES = {0: "Normal", 1: "Multiply", 2: "Screen", 3: "Add", 4: "Overlay"}
PLAYBACK_MODES = {0: "Loop", 1: "PlayOnce", 2: "LoopReversed", 3: "PlayReversedOnce", 4: "SingleFrame",
                  5: "Manual"}
FX_OPACITY, FX_BLEND, FX_BLUR, FX_GLOW, FX_SHADOW = 1, 2, 4, 8, 16
FX_AUDIO_GAIN, FX_AUDIO_MUTED, FX_Q0RG_PLAYBACK = 32, 64, 128


def _f(c: Cursor):
    return json_f32(c.read_f32())


def _rgba4(c: Cursor) -> dict:
    return rgba(c.read_exact(4))


def read_easing(c: Cursor):  # v2.rs 8891
    k = c.read_u8()
    if k == 0:
        return "Linear"
    if k == 3:
        return "Hold"
    if k == 1:
        fam, mode = c.read_u8(), c.read_u8()
        if fam >= len(EASING_FAMILIES):
            raise V2Error("invalid easing family")
        if mode >= len(EASING_MODES):
            raise V2Error("invalid easing mode")
        return {"Preset": {"family": EASING_FAMILIES[fam], "mode": EASING_MODES[mode]}}
    if k == 2:
        x1, y1, x2, y2 = (_f(c) for _ in range(4))
        return {"CubicBezier": {"x1": x1, "x2": x2, "y1": y1, "y2": y2}}
    raise V2Error("invalid easing kind")


def read_space(c: Cursor):  # three/wire.rs 620
    flag = c.read_u8()
    if flag == 0:
        return None
    if flag != 1:
        raise V2Error("invalid 3D placement flag")
    z, tx, ty = c.read_f32(), c.read_f32(), c.read_f32()
    clip = c.read_u16()
    ct, cs = c.read_f32(), c.read_f32()
    flags = c.read_u8()
    if flags & ~3:
        raise V2Error("invalid 3D placement flags")
    fin = lambda v, d: v if math.isfinite(v) else d  # Space3d::sanitize
    return {"clip": clip, "clip_loop": bool(flags & 1), "clip_speed": fin(cs, 1.0), "clip_time": fin(ct, 0.0),
            "lit": bool(flags & 2), "tilt_x": fin(tx, 0.0), "tilt_y": fin(ty, 0.0), "z": fin(z, 0.0)}


def read_outline_opt(c: Cursor, what: str):
    flag = c.read_u8()
    if flag == 0:
        return None
    if flag != 1:
        raise V2Error(f"invalid {what} outline flag")
    w = c.read_f32()
    if not math.isfinite(w) or not (0.0 <= w <= 64.0):
        raise V2Error(f"invalid {what} outline width")
    return {"color": _rgba4(c), "width": w}


def default_playback() -> dict:
    return {"first_frame": 0, "last_frame": None, "mode": "Loop", "placement_relative": False,
            "single_frame": 0, "speed_percent": 100}


def read_placement_fx(c: Cursor, version: int) -> dict:  # v2.rs 7360-7571
    flags = c.read_u8()
    allowed = FX_OPACITY | FX_BLEND | FX_BLUR | FX_GLOW | FX_SHADOW
    if version >= Q1S_VERSION_AUDIO_CLIP_FX:
        allowed |= FX_AUDIO_GAIN | FX_AUDIO_MUTED
    if version >= Q1S_VERSION_Q0RG_PLAYBACK:
        allowed |= FX_Q0RG_PLAYBACK
    if flags & ~allowed:
        raise V2Error("invalid placement fx flags")
    aniso = version >= Q1S_VERSION_ANISOTROPIC_FX
    opacity = _f(c) if flags & FX_OPACITY else 1.0
    blend = "Normal"
    if flags & FX_BLEND:
        b = c.read_u8()
        if b not in BLEND_MODES:
            raise V2Error("invalid placement blend mode")
        blend = BLEND_MODES[b]
    blur = None
    if flags & FX_BLUR:
        rx = _f(c)
        ry, q = (_f(c), c.read_u8()) if aniso else (rx, 3)
        blur = {"quality": q, "radius_x": rx, "radius_y": ry}
    glow = None
    if flags & FX_GLOW:
        col = _rgba4(c)
        rx = _f(c)
        ry = _f(c) if aniso else rx
        st = _f(c)
        q = c.read_u8() if aniso else 3
        glow = {"color": col, "quality": q, "radius_x": rx, "radius_y": ry, "strength": st}
    gain = _f(c) if flags & FX_AUDIO_GAIN else 1.0
    muted = bool(flags & FX_AUDIO_MUTED)
    shadow = None
    if flags & FX_SHADOW:
        col = _rgba4(c)
        br, ox, oy, st = _f(c), _f(c), _f(c), _f(c)
        q = c.read_u8() if version >= Q1S_VERSION_SHADOW_QUALITY else 3
        shadow = {"blur_radius": br, "color": col, "offset_x": ox, "offset_y": oy, "quality": q, "strength": st}
    playback = default_playback()
    if flags & FX_Q0RG_PLAYBACK:
        m = c.read_u8()
        if m not in PLAYBACK_MODES or (m == 5 and version < Q1S_VERSION_MANUAL_Q0RG_PLAYBACK):
            raise V2Error("invalid q0rg playback mode")
        first = c.read_u16()
        lf = c.read_u8()
        if lf not in (0, 1):
            raise V2Error("invalid q0rg playback last-frame flag")
        last = c.read_u16() if lf else None
        single = c.read_u16()
        rel = c.read_bool("q0rg playback clock") if version >= Q1S_VERSION_Q0RG_CLOCK else False
        speed = 100
        if version >= Q1S_VERSION_Q0RG_SPEED:
            speed = c.read_u16()
            if not 1 <= speed <= 10000:
                raise V2Error("invalid q0rg playback speed")
        playback = {"first_frame": first, "last_frame": last, "mode": PLAYBACK_MODES[m],
                    "placement_relative": rel, "single_frame": single, "speed_percent": speed}
    tint = None
    if version >= Q1S_VERSION_TINT:
        t = c.read_u8()
        if t == 1:
            r, g, b_ = c.read_u8(), c.read_u8(), c.read_u8()
            tint = {"amount": _f(c), "color": {"a": 255, "b": b_, "g": g, "r": r}}
        elif t != 0:
            raise V2Error("invalid placement tint flag")
    three = read_space(c) if version >= Q1S_VERSION_THREE_D else None
    outline = read_outline_opt(c, "instance") if version >= Q1S_VERSION_OUTLINE_FX else None
    return {"audio_gain": gain, "audio_muted": muted, "blend_mode": blend, "blur": blur, "glow": glow,
            "opacity": opacity, "outline": outline, "q0rg_playback": playback, "shadow": shadow,
            "three": three, "tint": tint}


def default_placement_fx() -> dict:
    return {"audio_gain": 1.0, "audio_muted": False, "blend_mode": "Normal", "blur": None, "glow": None,
            "opacity": 1.0, "outline": None, "q0rg_playback": default_playback(), "shadow": None,
            "three": None, "tint": None}


def parse_q0rg(c: Cursor, version: int) -> dict:  # v2.rs 8912
    q0rg_id = c.read_u16()
    name = c.read_string_u16()
    frame_count = c.read_u16()
    script = c.read_string_u16()
    layers = []
    for _ in range(c.read_u16()):
        layer_id = c.read_u16()
        layer_name = c.read_string_u16()
        placements = []
        for _ in range(c.read_u16()):
            instance_id = c.read_u32() if version >= Q1S_VERSION_RIGGING else 0
            frame = c.read_u16()
            tk, tid = c.read_u8(), c.read_u16()
            if tk == 1:
                target = {"Asset": tid}
            elif tk == 2:
                target = {"Q0rg": tid}
            else:
                raise V2Error("invalid target kind")
            tx, ty, sx, sy, rot = (_f(c) for _ in range(5))
            skx, sky = (_f(c), _f(c)) if version >= Q1S_VERSION_SKEW else (0.0, 0.0)
            transform = {"rotation": rot, "skew_x": skx, "skew_y": sky, "sx": sx, "sy": sy, "tx": tx, "ty": ty}
            tw = c.read_u8()
            if tw == 0:
                tween = "None"
            elif tw == 1:
                tween = {"Linear": {"to_frame": c.read_u16()}}
            elif tw == 2 and version >= Q1S_VERSION_EASING:
                to = c.read_u16()
                tween = {"Eased": {"easing": read_easing(c), "to_frame": to}}
            elif tw == 3 and version >= Q1S_VERSION_SHAPE_TWEENS:
                to = c.read_u16()
                tween = {"Shape": {"easing": read_easing(c), "to_frame": to}}
            else:
                raise V2Error("invalid tween kind")
            fx = read_placement_fx(c, version) if version >= Q1S_VERSION_PLACEMENT_FX else default_placement_fx()
            pivot = None
            if version >= Q1S_VERSION_TRANSFORM_PIVOTS:
                pf = c.read_u8()
                if pf == 1:
                    x = _f(c)
                    pivot = vec2(x, _f(c))
                elif pf != 0:
                    raise V2Error("invalid transform anchor flag")
            placements.append({"frame": frame, "fx": fx, "instance_id": instance_id, "pivot": pivot,
                               "target": target, "transform": transform, "tween": tween})
        keys = [c.read_u16() for _ in range(c.read_u16())] if version >= Q1S_VERSION_KEYFRAMES else []
        tfc = None
        if version >= Q1S_VERSION_LAYER_FRAME_COUNTS:
            lfc = c.read_u16()
            tfc = lfc if lfc != frame_count else None
        layers.append({"explicit_keyframes": keys, "layer_id": layer_id, "name": layer_name,
                       "placements": placements, "timeline_frame_count": tfc})
    return {"frame_count": frame_count, "layers": layers, "name": name, "q0rg_id": q0rg_id, "script": script}


def read_layer_metadata(c: Cursor, version: int) -> list:  # v2.rs 7815-7916
    out, seen = [], set()
    for _ in range(c.read_u16()):
        q0rg_id, layer_id = c.read_u16(), c.read_u16()
        k = c.read_u8()
        if k == 0:
            kind = "Normal"
        elif k == 1:
            kind = "Folder"
        elif k == 2 and version >= Q1S_VERSION_TIMELINE_MASKS:
            kind = "Mask"
        else:
            raise V2Error("invalid layer metadata kind")
        pf = c.read_u8()
        if pf not in (0, 1):
            raise V2Error("invalid layer parent flag")
        parent = c.read_u16() if pf else None
        collapsed = c.read_bool("layer collapsed")
        hidden = locked = False
        if version >= Q1S_VERSION_LAYER_STATE:
            hidden = c.read_bool("layer hidden")
            locked = c.read_bool("layer locked")
        mask = None
        if version >= Q1S_VERSION_TIMELINE_MASKS:
            mf = c.read_u8()
            if mf not in (0, 1):
                raise V2Error("invalid layer mask flag")
            mask = c.read_u16() if mf else None
        preview = c.read_bool("layer mask preview") if version >= Q1S_VERSION_MASK_PREVIEW else False
        raster = c.read_bool("layer graphics type") if version >= Q1S_VERSION_RASTER else False
        if version >= Q1S_VERSION_LAYER_FX:
            filters = read_placement_fx(c, version)
            fx = {"filters": filters, "outline": read_outline_opt(c, "layer")}
        else:
            fx = {"filters": default_placement_fx(), "outline": None}
        if (q0rg_id, layer_id) in seen:
            raise V2Error("duplicate layer metadata entry")
        seen.add((q0rg_id, layer_id))
        out.append([{"layer_id": layer_id, "q0rg_id": q0rg_id},
                    {"collapsed": collapsed, "fx": fx, "hidden": hidden, "kind": kind, "locked": locked,
                     "mask_layer_id": mask, "mask_preview": preview, "parent_folder_id": parent,
                     "raster": raster}])
    return out


Q1S_VERSION_APPEARANCE_FRAGMENTS = 10
Q1S_VERSION_APPEARANCE_AFFINE = 11
Q1S_VERSION_AUDIO_TIMELINE_CLIPS = 20
Q1S_VERSION_FILL_GRADIENTS = 26
Q1S_VERSION_AUDIO_EDITING = 35
AFFINE_IDENTITY = {"a11": 1.0, "a12": 0.0, "a21": 0.0, "a22": 1.0, "tx": 0.0, "ty": 0.0}


def read_affine(c: Cursor) -> dict:  # v2.rs 8855
    a11, a12, a21, a22, tx, ty = (_f(c) for _ in range(6))
    return {"a11": a11, "a12": a12, "a21": a21, "a22": a22, "tx": tx, "ty": ty}


def read_mask_path(c: Cursor) -> dict:  # v2.rs 8865
    closed = c.read_bool("appearance mask closed")
    anchors = []
    for _ in range(c.read_u16()):
        x = c.read_f32()
        pt = vec2(x, c.read_f32())
        i = read_optional_vec2(c)
        anchors.append(anchor(pt, i, read_optional_vec2(c)))
    return {"anchors": anchors, "closed": closed}


def read_asset_appearances(c: Cursor, version: int) -> dict:  # v2.rs 7918-8020
    out: dict = {}
    for _ in range(c.read_u16()):
        asset_id = c.read_u16()
        m = c.read_u8()
        if m == 0:
            material = "Solid"
        elif m == 1:
            r = _f(c)
            material = {"SoftHalo": {"opacity": _f(c), "radius": r}}
        else:
            raise V2Error("invalid vector material kind")
        erase = [read_mask_path(c) for _ in range(c.read_u16())]
        source, clip = [], []
        if version >= Q1S_VERSION_APPEARANCE_FRAGMENTS:
            source = [read_mask_path(c) for _ in range(c.read_u16())]
            clip = [read_mask_path(c) for _ in range(c.read_u16())]
        ft = read_affine(c) if version >= Q1S_VERSION_APPEARANCE_AFFINE else dict(AFFINE_IDENTITY)
        grad = None
        if version >= Q1S_VERSION_FILL_GRADIENTS:
            k = c.read_u8()
            if k in (1, 2):
                stops = []
                for _ in range(c.read_u16()):
                    pos = _f(c)
                    stops.append({"color": _rgba4(c), "position": pos})
                grad = {"kind": "Linear" if k == 1 else "Radial", "stops": stops, "transform": read_affine(c)}
            elif k != 0:
                raise V2Error("invalid fill gradient kind")
        if str(asset_id) in out:
            raise V2Error("duplicate vector appearance entry")
        out[str(asset_id)] = {"clip_mask": clip, "erase_mask": erase, "field_transform": ft,
                              "fill_gradient": grad, "material": material, "material_source": source}
    return dict(sorted(out.items()))


def read_audio_clips(c: Cursor, version: int) -> list:  # v2.rs 8022-8080
    clips = []
    edit = version >= Q1S_VERSION_AUDIO_EDITING
    for _ in range(c.read_u16()):
        q0rg_id, layer_id, start, asset_id = c.read_u16(), c.read_u16(), c.read_u16(), c.read_u16()
        gain = _f(c)
        muted = c.read_bool("audio clip mute")
        off = struct.unpack("<Q", c.read_exact(8))[0] if edit else 0
        dur = (c.read_u16() or None) if edit else None
        pan = _f(c) if edit else 0.0
        fi = c.read_u32() if edit else 0
        fo = c.read_u32() if edit else 0
        clips.append({"asset_id": asset_id, "duration_frames": dur, "fade_in_ms": fi, "fade_out_ms": fo,
                      "gain": gain, "layer_id": layer_id, "muted": muted, "pan": pan, "q0rg_id": q0rg_id,
                      "source_offset_samples": off, "start_frame": start})
    return clips


Q1S_VERSION_PROJECT_RUNTIME = 21
Q1S_VERSION_FRAME_LABELS = 22
Q1S_VERSION_CAMERA_TRACK = 23
Q1S_VERSION_SCENES = 29
Q1S_VERSION_LIBRARY_FOLDERS = 30
Q1S_VERSION_PHYSICS = 40
Q1S_VERSION_CAMERA_LENGTHS = 48
Q1S_VERSION_LAYER_PARENTS = 45
Q1S_VERSION_SCENE_CAMERAS = 47


def read_camera_track(c: Cursor) -> dict:  # v2.rs 6224 (frame_count comes from read_camera_lengths, v48+)
    enabled = c.read_bool("camera enabled")
    keys = []
    for _ in range(c.read_u16()):
        frame = c.read_u16()
        cx, cy, zoom, rot = (_f(c) for _ in range(4))
        tw = c.read_u8()
        if tw == 0:
            tween = "None"
        elif tw == 1:
            tween = {"Linear": {"to_frame": c.read_u16()}}
        elif tw == 2:
            to = c.read_u16()
            tween = {"Eased": {"easing": read_easing(c), "to_frame": to}}
        else:
            raise V2Error("invalid camera tween kind")
        keys.append({"frame": frame, "state": {"center_x": cx, "center_y": cy, "rotation": rot, "zoom": zoom},
                     "tween": tween})
    return {"enabled": enabled, "keys": keys}


def read_runtime_prefix(c: Cursor, version: int, rt: dict, done: list) -> None:  # v2.rs 8082-8180
    """Fills ``rt`` with the runtime sub-keys before physics; appends finished ones to ``done``."""
    nodes, scripts, inames = [], [], []
    if version >= Q1S_VERSION_PROJECT_RUNTIME:
        for _ in range(c.read_u16()):
            node_id = c.read_u16()
            pf = c.read_u8()
            if pf not in (0, 1):
                raise V2Error("invalid project dependency parent flag")
            parent = c.read_u16() if pf else None
            alias = c.read_string_u16()
            k = c.read_u8()
            if k not in (0, 1):
                raise V2Error("invalid project dependency kind")
            s = c.read_u8()
            if s == 0:
                source = {"External": c.read_string_u16()}
            elif s == 1:
                source = {"Embedded": list(c.read_exact(c.read_u32()))}  # Vec<u8>, no b64 attr
            else:
                raise V2Error("invalid project dependency source kind")
            nodes.append({"alias": alias, "kind": ("Movie", "Q0lang")[k], "node_id": node_id,
                          "parent_node_id": parent, "source": source})
        for _ in range(c.read_u16()):
            q, l, f = c.read_u16(), c.read_u16(), c.read_u16()
            scripts.append({"frame": f, "layer_id": l, "q0rg_id": q, "source": c.read_string_u16()})
        seen = set()
        for _ in range(c.read_u16()):
            q, i = c.read_u16(), c.read_u32()
            if (q, i) in seen:
                raise V2Error("duplicate runtime instance name entry")
            seen.add((q, i))
            inames.append([{"instance_id": i, "q0rg_id": q}, c.read_string_u16()])
    rt.update(project_graph={"nodes": nodes}, frame_scripts=scripts, instance_names=inames)
    done += ["project_graph", "frame_scripts", "instance_names"]
    labels = []
    if version >= Q1S_VERSION_FRAME_LABELS:
        seen = set()
        for _ in range(c.read_u16()):
            q, f = c.read_u16(), c.read_u16()
            if (q, f) in seen:
                raise V2Error("duplicate frame label entry")
            seen.add((q, f))
            labels.append([{"frame": f, "q0rg_id": q}, c.read_string_u16()])
    rt["frame_labels"] = labels
    done.append("frame_labels")
    rt["camera"] = read_camera_track(c) if version >= Q1S_VERSION_CAMERA_TRACK else {"enabled": False, "keys": []}
    if version < Q1S_VERSION_CAMERA_LENGTHS:  # else frame_count is set after physics/particles/...
        done.append("camera")
    if version >= Q1S_VERSION_SCENES:
        n = c.read_u16()
        if n == 0:
            raise V2Error("at least one project scene is required")
        rt["scenes"] = []
        for _ in range(n):
            sid, q = c.read_u16(), c.read_u16()
            rt["scenes"].append({"name": c.read_string_u16(), "q0rg_id": q, "scene_id": sid})
    else:
        rt["scenes"] = []  # pre-v29: legacy single scene, inferred from meta.entry_q0rg_id
    done.append("scenes")
    folders, items = [], []
    if version >= Q1S_VERSION_LIBRARY_FOLDERS:
        folders = [c.read_string_u16() for _ in range(c.read_u16())]
        seen = set()
        for _ in range(c.read_u16()):
            k, i = c.read_u8(), c.read_u16()
            if k not in (0, 1):
                raise V2Error("invalid library item reference kind")
            if (k, i) in seen:
                raise V2Error("duplicate library item folder entry")
            seen.add((k, i))
            items.append([{("Q0rg", "Asset")[k]: i}, c.read_string_u16()])
    rt.update(library_folders=folders, library_item_folders=items)
    done += ["library_folders", "library_item_folders"]


# ---------------------------------------------------------------- physics.rs

PHYS_LAYOUT_MARK = 0xFFFF
PHYS_LAYOUT_VERSION = 3
WALLS_ALL = 15
MAX_COLLISION_GROUP = 31
MAX_OUTLINE_POINTS = 4096
MAX_LINK_SEGMENTS = 64
Q1S_VERSION_PARTICLES = 41


def finite_clamp(v: float, lo: float, hi: float, fb: float) -> float:  # physics.rs 1113
    return min(max(v, f32(lo)), f32(hi)) if math.isfinite(v) else f32(fb)


def _trunc64(s: str) -> str:
    return s[:64]  # chars().take(64): Python str indexes code points


def _phys_code(code: int, names: tuple, what: str) -> str:
    if code >= len(names):
        raise V2Error(f"unknown {what}")
    return names[code]


def _opt_layer(c: Cursor):
    return None if c.read_u8() == 0 else c.read_u16()


def read_physics(c: Cursor, extended: bool) -> dict:  # physics.rs 957 (+ sanitize 147)
    layout = 1
    n = c.read_u16()
    if extended and n == PHYS_LAYOUT_MARK:
        layout = c.read_u8()
        if not 2 <= layout <= PHYS_LAYOUT_VERSION:
            raise V2Error("unknown physics layout")
        n = c.read_u16()
    F = c.read_f32
    scenes, bodies, liquids, links = [], [], [], []
    for _ in range(n):
        s = {"q0rg_id": c.read_u16(), "start_frame": c.read_u16(), "end_frame": c.read_u16(),
             "gravity": [F(), F()], "air_drag": F(), "substeps": c.read_u8(), "time_scale": F(),
             "walls": c.read_u8(), "wall_bounce": F(), "wall_friction": F()}
        s["live"] = extended and c.read_u8() != 0
        scenes.append(s)
    for _ in range(c.read_u16()):
        q, iid = c.read_u16(), c.read_u32()
        kind = _phys_code(c.read_u8(), ("Dynamic", "Static", "Animated"), "physics body kind")
        shape = _phys_code(c.read_u8(), ("Box", "Circle", "Capsule", "Hull", "Outline"), "physics collider shape")
        b = {"q0rg_id": q, "instance_id": iid, "kind": kind, "shape": shape, "shape_scale": F(), "mass": F(),
             "bounce": F(), "friction": F(), "linear_damping": F(), "angular_damping": F(), "gravity_scale": F(),
             "size": [1.0, 1.0], "offset": [0.0, 0.0], "turn": 0.0, "follow_art": False, "outline": [],
             "bounds": None}
        b["fixed_rotation"] = c.read_u8() != 0
        b["group"] = c.read_u8()
        m = c.read_u8()
        if m == 0:
            b["momentum"] = "FromMotion"
        elif m == 1:
            b["momentum"] = {"Manual": {"velocity": [F(), F()], "spin": F()}}
        else:
            raise V2Error("unknown physics momentum kind")
        if extended and c.read_u8() != 0:
            b["bounds"] = [F(), F(), F(), F()]
        if extended and layout >= 2:
            b["size"] = [F(), F()]
            b["offset"] = [F(), F()]
            b["turn"] = F()
            b["follow_art"] = c.read_u8() != 0
            for _ in range(c.read_u16()):
                b["outline"].append([[F(), F()] for _ in range(c.read_u16())])
        bodies.append(b)
    if extended:
        for _ in range(c.read_u16()):
            q, lid = c.read_u16(), c.read_u16()
            name = c.read_string_u16()
            source = _phys_code(c.read_u8(), ("Block", "Stream"), "liquid source")
            region = [F(), F(), F(), F()]
            lq = {"q0rg_id": q, "liquid_id": lid, "name": name, "source": source, "region": region,
                  "stream_velocity": [F(), F()], "stream_rate": F(), "max_particles": c.read_u16(), "spacing": F(),
                  "color": rgba(c.read_exact(4)), "viscosity": F(), "stiffness": F(), "cohesion": F(),
                  "gravity_scale": F(), "buoyancy": F(), "group": c.read_u8(), "smoothness": F()}
            lq["layer_id"] = _opt_layer(c)
            liquids.append(lq)
    if extended and layout >= 3:
        for _ in range(c.read_u16()):
            q, lid = c.read_u16(), c.read_u16()
            name = c.read_string_u16()
            kind = _phys_code(c.read_u8(), ("Rope", "Spring", "Hinge", "Weld"), "link kind")
            fr, to = c.read_u32(), c.read_u32()
            lk = {"q0rg_id": q, "link_id": lid, "name": name, "kind": kind, "from": fr, "to": to,
                  "from_anchor": [F(), F()], "to_anchor": [F(), F()], "length": F(), "stiffness": F(),
                  "damping": F(), "stretch": F(), "segments": c.read_u8(), "mass": F(), "swing_limit": F(),
                  "break_force": F(), "collide": c.read_u8() != 0, "group": c.read_u8()}
            lk["look"] = _phys_code(c.read_u8(), ("Hidden", "Line", "Chain", "Coil"), "link look")
            lk["color"] = rgba(c.read_exact(4))
            lk["width"] = F()
            lk["layer_id"] = _opt_layer(c)
            links.append(lk)
    # PhysicsData::sanitize (physics.rs 147)
    fc = finite_clamp
    seen = set()
    scenes = [s for s in scenes if not (s["q0rg_id"] in seen or seen.add(s["q0rg_id"]))]
    for s in scenes:  # 219
        if s["end_frame"] < s["start_frame"]:
            s["start_frame"], s["end_frame"] = s["end_frame"], s["start_frame"]
        s["gravity"] = [fc(v, -100000.0, 100000.0, 0.0) for v in s["gravity"]]
        s["air_drag"] = fc(s["air_drag"], 0.0, 100.0, 0.0)
        s["substeps"] = min(max(s["substeps"], 1), 16)
        s["time_scale"] = fc(s["time_scale"], 0.05, 8.0, 1.0)
        s["walls"] &= WALLS_ALL
        s["wall_bounce"] = fc(s["wall_bounce"], 0.0, 1.0, 0.3)
        s["wall_friction"] = fc(s["wall_friction"], 0.0, 4.0, 0.5)
    seen = set()
    bodies = [b for b in bodies if b["instance_id"] != 0
              and not ((b["q0rg_id"], b["instance_id"]) in seen or seen.add((b["q0rg_id"], b["instance_id"])))]
    for b in bodies:  # 412
        b["shape_scale"] = fc(b["shape_scale"], 0.05, 20.0, 1.0)
        b["size"] = [fc(v, 0.05, 20.0, 1.0) for v in b["size"]]
        b["offset"] = [fc(v, -100000.0, 100000.0, 0.0) for v in b["offset"]]
        b["turn"] = fc(b["turn"], -36000.0, 36000.0, 0.0)
        parts = [p for p in b["outline"] if len(p) >= 3 and all(math.isfinite(v) for pt in p for v in pt)]
        kept, pts = [], 0
        for p in parts:
            pts += len(p)
            if pts <= MAX_OUTLINE_POINTS:
                kept.append(p)
        b["outline"] = kept
        b["mass"] = fc(b["mass"], 0.001, 100000.0, 1.0)
        b["bounce"] = fc(b["bounce"], 0.0, 1.0, 0.3)
        b["friction"] = fc(b["friction"], 0.0, 4.0, 0.5)
        b["linear_damping"] = fc(b["linear_damping"], 0.0, 100.0, 0.0)
        b["angular_damping"] = fc(b["angular_damping"], 0.0, 100.0, 0.05)
        b["gravity_scale"] = fc(b["gravity_scale"], -20.0, 20.0, 1.0)
        b["group"] = min(b["group"], MAX_COLLISION_GROUP)
        bd = b["bounds"]
        if bd is not None and (not all(math.isfinite(v) for v in bd) or bd[2] < bd[0] or bd[3] < bd[1]):
            b["bounds"] = None
        if isinstance(b["momentum"], dict):
            mm = b["momentum"]["Manual"]
            mm["velocity"] = [fc(v, -1000000.0, 1000000.0, 0.0) for v in mm["velocity"]]
            mm["spin"] = fc(mm["spin"], -100000.0, 100000.0, 0.0)
    seen = set()
    liquids = [x for x in liquids
               if not ((x["q0rg_id"], x["liquid_id"]) in seen or seen.add((x["q0rg_id"], x["liquid_id"])))]
    for x in liquids:  # 546
        r = [fc(v, -100000.0, 100000.0, 0.0) for v in x["region"]]
        r[2], r[3] = max(r[2], 1.0), max(r[3], 1.0)
        x["region"] = r
        x["stream_velocity"] = [fc(v, -100000.0, 100000.0, 0.0) for v in x["stream_velocity"]]
        x["stream_rate"] = fc(x["stream_rate"], 0.0, 10000.0, 120.0)
        x["max_particles"] = min(max(x["max_particles"], 1), 20000)
        x["spacing"] = fc(x["spacing"], 1.0, 200.0, 8.0)
        x["viscosity"] = fc(x["viscosity"], 0.0, 20.0, 0.1)
        x["stiffness"] = fc(x["stiffness"], 0.05, 20.0, 1.0)
        x["cohesion"] = fc(x["cohesion"], 0.0, 5.0, 0.5)
        x["gravity_scale"] = fc(x["gravity_scale"], -20.0, 20.0, 1.0)
        x["buoyancy"] = fc(x["buoyancy"], 0.0, 10.0, 0.5)
        x["group"] = min(x["group"], MAX_COLLISION_GROUP)
        x["smoothness"] = fc(x["smoothness"], 0.3, 4.0, 1.0)
        x["name"] = _trunc64(x["name"])
    seen = set()
    links = [k for k in links if k["to"] != 0 and k["from"] != k["to"]
             and not ((k["q0rg_id"], k["link_id"]) in seen or seen.add((k["q0rg_id"], k["link_id"])))]
    for k in links:  # 754
        k["from_anchor"] = [fc(v, -100000.0, 100000.0, 0.0) for v in k["from_anchor"]]
        k["to_anchor"] = [fc(v, -100000.0, 100000.0, 0.0) for v in k["to_anchor"]]
        k["length"] = fc(k["length"], 1.0, 100000.0, 100.0)
        k["stiffness"] = fc(k["stiffness"], 0.0, 1.0, 0.0)
        k["damping"] = fc(k["damping"], 0.0, 1.0, 0.15)
        k["stretch"] = fc(k["stretch"], 0.0, 1.0, 0.0)
        k["segments"] = min(k["segments"], MAX_LINK_SEGMENTS)
        k["mass"] = fc(k["mass"], 0.001, 100000.0, 0.2)
        k["swing_limit"] = fc(k["swing_limit"], 0.0, 180.0, 0.0)
        k["break_force"] = fc(k["break_force"], 0.0, 1.0e9, 0.0)
        k["group"] = min(k["group"], MAX_COLLISION_GROUP)
        k["width"] = fc(k["width"], 0.1, 500.0, 3.0)
        k["name"] = _trunc64(k["name"])
    return {"scenes": scenes, "bodies": bodies, "liquids": liquids, "links": links}


# ---------------------------------------------------------------- particles.rs

PART_LAYOUT_VERSION = 2
_EMITTER_SHAPES = ("Point", "Line", "Box", "Circle", "Ring")


def _varied(v, var) -> dict:
    return {"value": v, "variance": var}


def emitter_new(q: int, eid: int) -> dict:  # particles.rs 323
    V = lambda a, b=0.0: _varied(f32(a), f32(b))
    return {"q0rg_id": q, "emitter_id": eid, "name": f"emitter{eid}", "start_frame": 0, "end_frame": 47,
            "shape": "Point", "position": [0.0, 0.0], "size": [80.0, 40.0], "angle": 0.0, "follow": None,
            "space": "Free", "rate": 60.0, "burst": 0, "max_particles": 400, "emit_seconds": 0.0,
            "quick_start": False, "lifetime": V(1.0, 0.3), "motion": "Gravity", "direction": V(270.0, 30.0),
            "speed": V(160.0, 50.0), "gravity": [0.0, -60.0], "radial_accel": V(0.0), "tangential_accel": V(0.0),
            "drag": V(0.4), "start_radius": V(100.0), "end_radius": V(0.0), "orbit": V(180.0, 30.0),
            "face_motion": False, "look": "Glow", "additive": True, "size_start": V(26.0, 8.0),
            "size_end": V(6.0, 2.0), "size_end_same": False, "spin_start": V(0.0), "spin_end": V(0.0),
            "spin_end_same": False, "color_start": rgba(bytes((255, 190, 70, 255))),
            "color_start_variance": rgba(bytes((0, 40, 30, 0))), "color_end": rgba(bytes((230, 50, 30, 0))),
            "color_end_variance": rgba(bytes(4)), "color_sync": False, "fade_in": V(0.05), "fade_out": V(0.2),
            "stretch": 0.0, "newest_on_top": True, "edge_bounce": 0.0, "seed": (eid * 2654435761) & 0xFFFFFFFF,
            "live": False, "layer_id": None}


def _read_look(c: Cursor, first: bool):
    k = c.read_u8()
    simple = {0: "Circle", 1: "Square", 2: "Star", 3: "Spark"}
    if not first:
        simple.update({6: "Glow", 7: "Ring"})
    if k in simple:
        return simple[k]
    if k == 4:
        return {"Item": {"Asset": c.read_u16()}}
    if k == 5:
        return {"Item": {"Q0rg": c.read_u16()}}
    raise V2Error("unknown particle look")


def _read_emitter(c: Cursor) -> dict:  # particles.rs 567
    F = c.read_f32
    V = lambda: _varied(F(), F())
    flag = lambda: c.read_u8() != 0
    q, eid = c.read_u16(), c.read_u16()
    e = emitter_new(q, eid)
    e["name"] = c.read_string_u16()
    e["start_frame"], e["end_frame"] = c.read_u16(), c.read_u16()
    e["shape"] = _phys_code(c.read_u8(), _EMITTER_SHAPES, "particle emitter shape")
    e["position"] = [F(), F()]
    e["size"] = [F(), F()]
    e["angle"] = F()
    e["follow"] = None if c.read_u8() == 0 else c.read_u32()
    e["space"] = _phys_code(c.read_u8(), ("Free", "Relative"), "particle space")
    e["rate"] = F(); e["burst"] = c.read_u16(); e["max_particles"] = c.read_u16(); e["emit_seconds"] = F()
    e["quick_start"] = flag(); e["lifetime"] = V()
    e["motion"] = _phys_code(c.read_u8(), ("Gravity", "Radius"), "particle motion")
    for k in ("direction", "speed"):
        e[k] = V()
    e["gravity"] = [F(), F()]
    for k in ("radial_accel", "tangential_accel", "drag", "start_radius", "end_radius", "orbit"):
        e[k] = V()
    e["face_motion"] = flag()
    e["look"] = _read_look(c, False)
    e["additive"] = flag(); e["size_start"] = V(); e["size_end"] = V(); e["size_end_same"] = flag()
    e["spin_start"] = V(); e["spin_end"] = V(); e["spin_end_same"] = flag()
    for k in ("color_start", "color_start_variance", "color_end", "color_end_variance"):
        e[k] = rgba(c.read_exact(4))
    e["color_sync"] = flag(); e["fade_in"] = V(); e["fade_out"] = V(); e["stretch"] = F()
    e["newest_on_top"] = flag(); e["edge_bounce"] = F(); e["seed"] = c.read_u32(); e["live"] = flag()
    e["layer_id"] = _opt_layer(c)
    return e


def _read_first_layout(c: Cursor) -> dict:  # particles.rs 646
    F = c.read_f32
    q, eid = c.read_u16(), c.read_u16()
    e = emitter_new(q, eid)
    e["name"] = c.read_string_u16()
    e["start_frame"], e["end_frame"] = c.read_u16(), c.read_u16()
    sc = c.read_u8()
    if sc >= 4:
        raise V2Error("unknown particle emitter shape")
    e["shape"] = _EMITTER_SHAPES[sc]
    e["position"] = [F(), F()]; e["size"] = [F(), F()]; e["angle"] = F(); e["rate"] = F(); e["burst"] = c.read_u16()
    lt, ltv = F(), F()
    e["lifetime"] = _varied(lt, f32(lt * ltv))
    sp, spv = F(), F()
    e["speed"] = _varied(sp, f32(abs(sp) * spv))
    d, spread = F(), F()
    e["direction"] = _varied(d, spread)
    e["gravity"] = [F(), F()]
    e["drag"] = _varied(F(), 0.0)
    e["size_start"] = _varied(F(), 0.0)
    e["size_end"] = _varied(F(), 0.0)
    e["color_start"] = rgba(c.read_exact(4)); e["color_end"] = rgba(c.read_exact(4))
    e["color_start_variance"] = rgba(bytes(4))
    spin, spin_v = F(), F()
    turn = f32(spin * lt)
    e["spin_start"] = _varied(0.0, 0.0 if spin == 0.0 else 180.0)
    e["spin_end"] = _varied(turn, f32(abs(turn) * spin_v))
    e["look"] = _read_look(c, True)
    if e["look"] == "Spark":
        e["face_motion"] = True
        e["stretch"] = f32(0.8)
    e["additive"] = False
    e["fade_in"] = _varied(0.0, 0.0); e["fade_out"] = _varied(0.0, 0.0)
    e["edge_bounce"] = F(); e["max_particles"] = c.read_u16(); e["seed"] = c.read_u32()
    e["live"] = c.read_u8() != 0
    e["layer_id"] = _opt_layer(c)
    return e


def _sanitize_varied(v: dict, lo: float, hi: float, fb: float) -> None:  # particles.rs 86
    v["value"] = finite_clamp(v["value"], lo, hi, fb)
    v["variance"] = finite_clamp(v["variance"], 0.0, f32(f32(hi) - f32(lo)), 0.0)


def read_particles(c: Cursor) -> dict:  # particles.rs 548 (+ sanitize 54/397)
    first = c.read_u16()
    if first == 0xFFFF:
        if c.read_u8() != PART_LAYOUT_VERSION:
            raise V2Error("unknown particle layout")
        ems = [_read_emitter(c) for _ in range(c.read_u16())]
    else:
        ems = [_read_first_layout(c) for _ in range(first)]
    seen = set()
    ems = [e for e in ems if not ((e["q0rg_id"], e["emitter_id"]) in seen or seen.add((e["q0rg_id"], e["emitter_id"])))]
    fc, FAR = finite_clamp, 100000.0
    for e in ems:
        if e["end_frame"] < e["start_frame"]:
            e["start_frame"], e["end_frame"] = e["end_frame"], e["start_frame"]
        e["position"] = [fc(v, -FAR, FAR, 0.0) for v in e["position"]]
        e["gravity"] = [fc(v, -FAR, FAR, 0.0) for v in e["gravity"]]
        e["size"] = [fc(v, 0.0, FAR, 0.0) for v in e["size"]]
        e["angle"] = fc(e["angle"], -36000.0, 36000.0, 0.0)
        e["rate"] = fc(e["rate"], 0.0, 5000.0, 40.0)
        e["max_particles"] = min(max(e["max_particles"], 1), 20000)
        e["emit_seconds"] = fc(e["emit_seconds"], 0.0, 3600.0, 0.0)
        for k, lo, hi, fb in (("lifetime", 0.02, 600.0, 1.0), ("direction", -36000.0, 36000.0, 270.0),
                              ("speed", -FAR, FAR, 0.0), ("radial_accel", -FAR, FAR, 0.0),
                              ("tangential_accel", -FAR, FAR, 0.0), ("drag", 0.0, 100.0, 0.0),
                              ("start_radius", 0.0, FAR, 100.0), ("end_radius", 0.0, FAR, 0.0),
                              ("orbit", -FAR, FAR, 180.0), ("size_start", 0.0, 10000.0, 10.0),
                              ("size_end", 0.0, 10000.0, 2.0), ("spin_start", -FAR, FAR, 0.0),
                              ("spin_end", -FAR, FAR, 0.0), ("fade_in", 0.0, 600.0, 0.0),
                              ("fade_out", 0.0, 600.0, 0.0)):
            _sanitize_varied(e[k], lo, hi, fb)
            if k == "direction":
                e[k]["variance"] = min(e[k]["variance"], 180.0)
        e["stretch"] = fc(e["stretch"], 0.0, 20.0, 0.0)
        e["edge_bounce"] = fc(e["edge_bounce"], 0.0, 1.0, 0.0)
        e["name"] = _trunc64(e["name"])
    return {"emitters": ems}


# ---------------------------------------------------------------- lighting.rs

MAX_LIGHTS = 32


def read_lighting(c: Cursor) -> dict:  # lighting.rs 573 (+ sanitize 54/149/340)
    if c.read_u8() != 1:
        raise V2Error("unknown lighting layout")
    F = c.read_f32
    setups = []
    for _ in range(c.read_u16()):
        s = {"q0rg_id": c.read_u16(), "enabled": c.read_u8() != 0, "layer_id": _opt_layer(c), "darkness": F(),
             "ambient": rgba(c.read_exact(4)), "lights": []}
        for _ in range(c.read_u16()):
            lid = c.read_u16()
            lt = {"light_id": lid, "name": c.read_string_u16()}
            lt["kind"] = _phys_code(c.read_u8(), ("Point", "Spot"), "light kind")
            lt["enabled"] = c.read_u8() != 0
            lt["position"] = [F(), F()]
            lt["follow"] = None if c.read_u8() == 0 else c.read_u32()
            lt["color"] = rgba(c.read_exact(4))
            for k in ("intensity", "radius", "softness", "direction", "cone", "cone_softness", "glow", "flicker",
                      "flicker_speed"):
                lt[k] = F()
            lt["keys"] = [{"frame": c.read_u16(), "position": [F(), F()], "color": rgba(c.read_exact(4)),
                           "intensity": F(), "radius": F(), "direction": F()} for _ in range(c.read_u16())]
            s["lights"].append(lt)
        setups.append(s)
    fc, FAR = finite_clamp, 100000.0
    seen = set()
    setups = [s for s in setups if not (s["q0rg_id"] in seen or seen.add(s["q0rg_id"]))]
    for s in setups:
        s["darkness"] = fc(s["darkness"], 0.0, 1.0, 0.75)
        seen = set()
        s["lights"] = [x for x in s["lights"] if not (x["light_id"] in seen or seen.add(x["light_id"]))][:MAX_LIGHTS]
        for x in s["lights"]:
            x["position"] = [fc(v, -FAR, FAR, 0.0) for v in x["position"]]
            x["intensity"] = fc(x["intensity"], 0.0, 8.0, 1.0)
            x["radius"] = fc(x["radius"], 0.0, FAR, 180.0)
            x["softness"] = fc(x["softness"], 0.0, 1.0, 0.8)
            x["direction"] = fc(x["direction"], -36000.0, 36000.0, 90.0)
            x["cone"] = fc(x["cone"], 1.0, 360.0, 50.0)
            x["cone_softness"] = fc(x["cone_softness"], 0.0, 1.0, 0.4)
            x["glow"] = fc(x["glow"], 0.0, 4.0, 0.15)
            x["flicker"] = fc(x["flicker"], 0.0, 1.0, 0.0)
            x["flicker_speed"] = fc(x["flicker_speed"], 0.0, 60.0, 8.0)
            x["name"] = _trunc64(x["name"])
            keys = sorted(x["keys"], key=lambda k: k["frame"])  # stable sort_by_key
            x["keys"] = [k for i, k in enumerate(keys) if i == 0 or keys[i - 1]["frame"] != k["frame"]]
            for k in x["keys"]:
                k["position"] = [fc(v, -FAR, FAR, 0.0) for v in k["position"]]
                k["intensity"] = fc(k["intensity"], 0.0, 8.0, 1.0)
                k["radius"] = fc(k["radius"], 0.0, FAR, 180.0)
                k["direction"] = fc(k["direction"], -36000.0, 36000.0, 90.0)
    return {"setups": setups}


# ---------------------------------------------------------------- three/wire.rs read_scene

SCENE_LAYOUT = 2


def _rust_max(a: float, b: float) -> float:  # f32::max ignores a NaN side
    if math.isnan(a):
        return b
    if math.isnan(b):
        return a
    return max(a, b)


def _rust_clamp(v: float, lo: float, hi: float) -> float:  # f32::clamp keeps NaN
    return v if math.isnan(v) else min(max(v, lo), hi)


class _In:  # wire.rs 85
    def __init__(self, c: Cursor):
        self.c = c

    def bool(self) -> bool:
        b = self.c.read_u8()
        if b > 1:
            raise V2Error("invalid 3D flag")
        return b == 1

    def v3(self) -> dict:
        x, y, z = self.c.read_f32(), self.c.read_f32(), self.c.read_f32()
        return {"x": json_f32(x), "y": json_f32(y), "z": json_f32(z)}

    def rgba(self) -> dict:
        return rgba(self.c.read_exact(4))

    def f(self):
        return json_f32(self.c.read_f32())

    def count(self, each: int, u32: bool = False) -> int:
        n = self.c.read_u32() if u32 else self.c.read_u16()
        if n * max(each, 1) > self.c.remaining():
            raise V2Error("3D data count runs past the end")
        return n


def _read_pose(i: _In) -> dict:  # wire.rs 654
    return {"position": i.v3(), "target": i.v3(), "roll": i.f(), "zoom": i.c.read_f32()}


def _quat_normalized(x, y, z, w) -> dict:  # math.rs 214
    d = f32(f32(f32(f32(x * x) + f32(y * y)) + f32(z * z)) + f32(w * w))
    ln = f32(math.sqrt(d)) if d >= 0 else math.nan
    if ln > 1.0e-12 and math.isfinite(ln):
        x, y, z, w = (f32(v / ln) for v in (x, y, z, w))
    else:
        x, y, z, w = 0.0, 0.0, 0.0, 1.0
    return {"x": x, "y": y, "z": z, "w": w}


def _read_trs(i: _In) -> dict:  # wire.rs 669
    t = i.v3()
    F = i.c.read_f32
    q = _quat_normalized(F(), F(), F(), F())
    return {"translation": t, "rotation": q, "scale": i.v3()}


def _dedup_sorted(keys: list) -> list:
    keys = sorted(keys, key=lambda k: k["frame"])
    return [k for n, k in enumerate(keys) if n == 0 or keys[n - 1]["frame"] != k["frame"]]


def read_scene3d(c: Cursor) -> dict:  # wire.rs 885 (+ Scene3dData::sanitize scene.rs 798)
    i = _In(c)
    layout = c.read_u8()
    if not 1 <= layout <= SCENE_LAYOUT:
        raise V2Error("unknown 3D setup layout")
    setups = []
    for _ in range(i.count(2 + 2 + 32 + 2)):
        q = c.read_u16()
        enabled, ortho = i.bool(), i.bool()
        pose = _read_pose(i)
        keys = [{"frame": c.read_u16(), "pose": _read_pose(i)} for _ in range(i.count(2 + 32))]
        lights = []
        for _ in range(i.count(2 + 2 + 2 + 24)):
            lt = {"light_id": c.read_u16(), "name": c.read_string_u16()}
            k = c.read_u8()
            if k > 2:
                raise V2Error("invalid 3D light kind")
            lt["kind"] = ("Point", "Spot", "Sun")[k]
            lt["enabled"] = i.bool()
            lt["position"], lt["target"] = i.v3(), i.v3()
            fl = c.read_u8()
            if fl > 1:
                raise V2Error("invalid 3D light follow flag")
            lt["follow"] = c.read_u32() if fl else None
            lt["color"] = i.rgba()
            lt["intensity"], lt["range"], lt["cone"], lt["softness"] = (c.read_f32() for _ in range(4))
            lt["shadows"] = i.bool()
            lt["keys"] = [{"frame": c.read_u16(), "position": i.v3(), "target": i.v3(), "color": i.rgba(),
                           "intensity": i.f(), "range": i.f()} for _ in range(i.count(2 + 24 + 4 + 8))]
            lights.append(lt)
        s = {"q0rg_id": q, "camera": {"enabled": enabled, "orthographic": ortho, "pose": pose, "keys": keys},
             "lights": lights, "ambient": i.rgba(), "ambient_intensity": i.f(), "light_flat": i.bool()}
        fl = c.read_u8()
        if fl > 1:
            raise V2Error("invalid 3D layer flag")
        s["light_flat_layer"] = c.read_u16() if fl else None
        s["shadows"] = i.bool()
        if layout >= 2:
            ph = {"gravity": i.f(), "floor": i.bool(), "floor_offset": i.f(), "bodies": []}
            for _ in range(i.count(4 + 1 + 1 + 12 + 24)):
                b = {"instance_id": c.read_u32(), "falls": i.bool()}
                sh = c.read_u8()
                if sh > 1:
                    raise V2Error("invalid 3D body shape")
                b["shape"] = ("Box", "Ball")[sh]
                b.update(bounce=i.f(), friction=i.f(), weight=i.f(), push=i.v3(), spin=i.v3())
                ph["bodies"].append(b)
            liquids = []
            for _ in range(i.count(2 + 2 + 2 + 4 + 1 + 24 + 4 + 12 + 8 + 1 + 2 + 2)):
                lq = {"liquid_id": c.read_u16(), "name": c.read_string_u16(), "layer_id": c.read_u16(),
                      "color": i.rgba(), "clear": i.bool(), "from": i.v3(), "to": i.v3(), "spacing": i.f(),
                      "splash": i.v3(), "thickness": i.f(), "cling": i.f(), "tank": i.bool(),
                      "start_frame": c.read_u16()}
                frames = []
                for _ in range(i.count(4)):
                    frames.append([[c.read_i16(), c.read_i16(), c.read_i16()] for _ in range(i.count(6, True))])
                lq["frames"] = frames
                liquids.append(lq)
            fog = {"on": i.bool(), "color": i.rgba(), "near": i.f(), "far": i.f()}
        else:
            ph = {"gravity": 980.0, "floor": True, "floor_offset": 0.0, "bodies": []}
            liquids = []
            fog = {"on": False, "color": rgba(bytes((196, 206, 222, 255))), "near": 900.0, "far": 4000.0}  # Fog3d::default
        s.update(physics=ph, liquids=liquids, fog=fog)
        setups.append(s)
    poses = []
    for _ in range(i.count(2 + 4 + 2)):
        q, iid = c.read_u16(), c.read_u32()
        pk = []
        for _ in range(i.count(4)):
            fr = c.read_u16()
            pk.append({"frame": fr, "bones": [[c.read_u16(), _read_trs(i)] for _ in range(i.count(2 + 40))]})
        poses.append({"q0rg_id": q, "instance_id": iid, "keys": pk})
    seen = set()
    setups = [s for s in setups if not (s["q0rg_id"] in seen or seen.add(s["q0rg_id"]))]
    for s in setups:
        cam = s["camera"]
        cam["keys"] = _dedup_sorted(cam["keys"])
        z = cam["pose"]["zoom"]
        if not math.isfinite(z) or z < 1.0:
            cam["pose"]["zoom"] = 1.0
        for k in cam["keys"]:
            k["pose"]["zoom"] = _rust_max(k["pose"]["zoom"], 1.0)
        ids = set()
        s["lights"] = [x for x in s["lights"] if not (x["light_id"] in ids or ids.add(x["light_id"]))]
        for x in s["lights"]:
            x["keys"] = _dedup_sorted(x["keys"])
            x["intensity"] = _rust_clamp(x["intensity"], 0.0, 100.0)
            x["range"] = _rust_max(x["range"], 0.0)
            x["cone"] = _rust_clamp(x["cone"], 1.0, 179.0)
            x["softness"] = _rust_clamp(x["softness"], 0.0, 1.0)
            for k in ("intensity", "range", "cone", "softness"):
                x[k] = json_f32(x[k])
    for s in setups:
        s["camera"]["pose"]["zoom"] = json_f32(s["camera"]["pose"]["zoom"])
        for k in s["camera"]["keys"]:
            k["pose"]["zoom"] = json_f32(k["pose"]["zoom"])
    poses = [t for t in poses if t["instance_id"] != 0 and t["keys"]]
    for t in poses:
        t["keys"] = _dedup_sorted(t["keys"])
    return {"setups": setups, "poses": poses}


RIG_PROPERTY_REFS = ("ControlX", "ControlY", "ControlValue", "NodeRotation", "ConstraintWeight", "NodeTx", "NodeTy",
                     "NodeScaleX", "NodeScaleY", "BindingA11", "BindingA12", "BindingA21", "BindingA22", "BindingTx",
                     "BindingTy")


def read_rig_property_ref(c: Cursor) -> dict:  # v2.rs 8804
    kind, i = c.read_u8(), c.read_u16()
    if kind >= len(RIG_PROPERTY_REFS):
        raise V2Error("invalid rig property reference")
    return {RIG_PROPERTY_REFS[kind]: i}


def read_rig_asset(c: Cursor, asset_id: int, version: int, start: int) -> dict:  # v2.rs 8483 (partial)
    """Full port: header, nodes, controls, constraints, channels, drivers, poses, deformers, pose drivers, mirror pairs, variants."""
    owner = c.read_u16()
    counts = [c.read_u16() for _ in range(6)]  # nodes, controls, constraints, channels, drivers, poses
    counts.append(c.read_u16() if version >= 17 else 0)  # Q1S_VERSION_RIG_DEFORMERS
    counts += [c.read_u16() for _ in range(3)] if version >= 18 else [0, 0, 0]  # RIG_POSE_VARIANTS
    nodes = []
    for _ in range(counts[0]):
        nid, name = c.read_u16(), c.read_string_u16()
        f = c.read_u8()
        if f > 1:
            raise V2Error("invalid optional u16 flag")
        parent = c.read_u16() if f else None
        tx, ty, sx, sy, rot, skx, sky = (_f(c) for _ in range(7))
        rest = {"rotation": rot, "skew_x": skx, "skew_y": sky, "sx": sx, "sy": sy, "tx": tx, "ty": ty}
        length = _f(c)
        b = c.read_u8()
        if b > 1:
            raise V2Error("invalid rig binding flag")
        binding = {"instance_id": c.read_u32(), "bind_offset": read_affine(c)} if b else None
        nodes.append({"node_id": nid, "name": name, "parent": parent, "rest": rest, "length": length,
                      "binding": binding})
    controls = []
    for _ in range(counts[1]):  # v2.rs 8527
        cid, name = c.read_u16(), c.read_string_u16()
        k = c.read_u8()
        if k > 3:
            raise V2Error("invalid rig control kind")
        f = c.read_u8()
        if f > 1:
            raise V2Error("invalid optional u16 flag")
        target = c.read_u16() if f else None
        rx, ry, rv, mn, mx = (_f(c) for _ in range(5))
        controls.append({"control_id": cid, "name": name, "kind": ("Position2D", "Rotation", "Slider", "Toggle")[k],
                         "target_node": target, "rest_x": rx, "rest_y": ry, "rest_value": rv, "min_value": mn,
                         "max_value": mx, "public_in_simple": c.read_bool("rig control public")})
    constraints = []
    U16, F_, OPT, BOOL = "u16", "f32", "opt", "bool"
    layouts = {  # v2.rs 8559-8612: (variant, [(field, type)...]) after the shared kind + constraint_id
        0: ("RotationLimit", [("node_id", U16), ("min_radians", F_), ("max_radians", F_)]),
        1: ("TwoBoneIk", [("root_node", U16), ("mid_node", U16), ("tip_node", U16), ("target_control", U16),
                          ("pole_control", OPT), ("weight", F_), ("allow_stretch", BOOL), ("max_stretch", F_)]),
        2: ("PositionLimit", [("node_id", U16), ("min_x", F_), ("max_x", F_), ("min_y", F_), ("max_y", F_)]),
        3: ("Aim", [("node_id", U16), ("target_control", U16), ("angle_offset", F_), ("weight", F_)]),
        4: ("Transform", [("node_id", U16), ("target_node", U16), ("position_weight", F_), ("rotation_weight", F_)]),
        5: ("Distance", [("node_id", U16), ("target_control", U16), ("min_distance", F_), ("max_distance", F_),
                         ("weight", F_)]),
    }
    for _ in range(counts[2]):
        kind, cid = c.read_u8(), c.read_u16()
        if kind not in layouts:
            raise V2Error("invalid rig constraint kind")
        variant, fields = layouts[kind]
        body = {"constraint_id": cid}
        for name, ty in fields:
            if ty == U16:
                body[name] = c.read_u16()
            elif ty == F_:
                body[name] = _f(c)
            elif ty == BOOL:
                body[name] = c.read_bool("rig ik stretch")
            else:
                f = c.read_u8()
                if f > 1:
                    raise V2Error("invalid optional u16 flag")
                body[name] = c.read_u16() if f else None
        constraints.append({variant: body})
    channels = []
    for _ in range(counts[3]):  # v2.rs 8616
        prop = read_rig_property_ref(c)
        keys = []
        for _ in range(c.read_u16()):
            fr, val = c.read_u16(), _f(c)
            keys.append({"frame": fr, "value": val, "easing": read_easing(c)})
        channels.append({"property": prop, "keys": keys})
    drivers = []
    for _ in range(counts[4]):  # v2.rs 8631
        d = {"driver_id": c.read_u16(), "source_control": c.read_u16(), "source_min": _f(c), "source_max": _f(c)}
        d["target"] = read_rig_property_ref(c)
        d["target_min"], d["target_max"] = _f(c), _f(c)
        drivers.append(d)
    poses = []
    for _ in range(counts[5]):  # v2.rs 8643
        pid, name = c.read_u16(), c.read_string_u16()
        values = []
        for _ in range(c.read_u16()):
            prop = read_rig_property_ref(c)
            values.append({"property": prop, "value": _f(c)})
        poses.append({"pose_id": pid, "name": name, "values": values})
    deformers = []
    for _ in range(counts[6]):  # v2.rs 8661
        kind, did, iid, aid = c.read_u8(), c.read_u16(), c.read_u32(), c.read_u16()
        d = {"deformer_id": did, "instance_id": iid, "asset_id": aid, "bind_transform": read_affine(c)}
        if kind == 0:
            d["bones"] = [{"node_id": c.read_u16(), "inverse_rest_world": read_affine(c)} for _ in range(c.read_u16())]
            anchors = []
            for _ in range(c.read_u16()):
                pi, ai = c.read_u16(), c.read_u16()
                ws = []
                for _ in range(c.read_u8()):
                    nid = c.read_u16()
                    ws.append({"node_id": nid, "weight": _f(c)})
                anchors.append({"path_index": pi, "anchor_index": ai, "weights": ws})
            d["anchors"] = anchors
            deformers.append({"Skin": d})
        elif kind == 1:
            d["axis_start"] = vec2(c.read_f32(), c.read_f32())
            d["axis_end"] = vec2(c.read_f32(), c.read_f32())
            d["start_control"], d["middle_control"], d["end_control"] = c.read_u16(), c.read_u16(), c.read_u16()
            deformers.append({"Bend": d})
        elif kind == 2:
            d["rest_min"] = vec2(c.read_f32(), c.read_f32())
            d["rest_max"] = vec2(c.read_f32(), c.read_f32())
            d["controls"] = [c.read_u16() for _ in range(4)]
            deformers.append({"Cage": d})
        else:
            raise V2Error("invalid rig deformer kind")
    return {"asset_id": asset_id, "owner_q0rg_id": owner, "nodes": nodes, "controls": controls,
            "constraints": constraints, "channels": channels, "drivers": drivers, "poses": poses, "deformers": deformers,
            **read_rig_tail(c, counts[7], counts[8], counts[9])}


def read_rig_tail(c: Cursor, n_pose_drivers: int, n_mirror: int, n_variants: int) -> dict:  # v2.rs read_rig_asset after deformers
    pose_drivers = []
    for _ in range(n_pose_drivers):
        d = {"driver_id": c.read_u16(), "source_control": c.read_u16(), "pose_id": c.read_u16()}
        d["source_min"], d["source_max"], d["weight_min"], d["weight_max"] = (_f(c) for _ in range(4))
        m = c.read_u8()
        if m > 1:
            raise V2Error("invalid rig pose blend mode")
        d["mode"] = ("Override", "Additive")[m]
        pose_drivers.append(d)
    mirror_pairs = []
    for _ in range(n_mirror):
        left = read_rig_property_ref(c)
        right = read_rig_property_ref(c)
        mirror_pairs.append({"left": left, "right": right, "multiplier": _f(c), "offset": _f(c)})
    variants = []
    for _ in range(n_variants):
        v = {"variant_id": c.read_u16(), "name": c.read_string_u16(), "instance_id": c.read_u32(), "source_control": c.read_u16()}
        choices = []
        for _ in range(c.read_u16()):
            name = c.read_string_u16()
            kind, i = c.read_u8(), c.read_u16()
            if kind > 1:
                raise V2Error("invalid rig variant target kind")
            choices.append({"name": name, "target": {("Asset", "Q0rg")[kind]: i}})
        v["choices"] = choices
        variants.append(v)
    return {"pose_drivers": pose_drivers, "mirror_pairs": mirror_pairs, "variants": variants}


# ---------------------------------------------------------------- body

def parse_body(body: bytes, version: int) -> dict:  # v2.rs 7768
    """Decode a v2 body as far as ported.

    Returns ``{"project": {...decoded keys...}, "complete_keys": [...],
    "assets_decoded": n, "asset_count": n, "q0rg_count": n,
    "stopped_at": {"section", "body_offset"} | None, "rest": bytes}``.
    ``project`` only holds keys in serde shape; ``assets`` may be a prefix
    (see ``assets_decoded``/``complete_keys``).
    """
    c = Cursor(body)
    flags = c.read_u16()
    if flags & ~BODY_FLAG_PACKED_PATHS:
        raise V2Error(f"unsupported flags {flags:#x}")
    packed = bool(flags & BODY_FLAG_PACKED_PATHS)
    asset_count, q0rg_count = c.read_u16(), c.read_u16()
    name = c.read_string_u16()
    fps, sw, sh, entry = c.read_u16(), c.read_u16(), c.read_u16(), c.read_u16()
    bg = rgba(c.read_exact(4)) if version >= Q1S_VERSION_STAGE_BACKGROUND else rgba(b"\xff\xff\xff\xff")
    meta = {"background_color": bg, "entry_q0rg_id": entry, "fps": fps, "name": name,
            "stage_height": sh, "stage_width": sw}
    project: dict = {"meta": meta, "assets": []}
    complete = ["meta"]
    out = {"project": project, "complete_keys": complete, "asset_count": asset_count, "q0rg_count": q0rg_count,
           "packed_paths": packed, "header_end": c.offset, "stopped_at": None,
           "runtime_complete": []}
    names: dict = {}
    media: dict = {"by_id": {}, "tiles": []}  # MediaPayloads: shared q0v bytes + raster tiles
    try:
        for _ in range(asset_count):
            asset, an = parse_asset(c, version, packed, project["assets"], media)
            if an is not None:
                aid = next(iter(asset.values()))["asset_id"]
                names[str(aid)] = an
            project["assets"].append(asset)
        complete.append("assets")
        project["asset_names"] = dict(sorted(names.items()))  # Value map: string-key order
        complete.append("asset_names")
        project["q0rgs"] = [parse_q0rg(c, version) for _ in range(q0rg_count)]
        complete.append("q0rgs")
        project["layer_metadata"] = read_layer_metadata(c, version) if version >= Q1S_VERSION_LAYER_FOLDERS else []
        complete.append("layer_metadata")
        project["asset_appearances"] = (read_asset_appearances(c, version)
                                        if version >= Q1S_VERSION_APPEARANCE_MASKS else {})
        complete.append("asset_appearances")
        project["audio_clips"] = read_audio_clips(c, version) if version >= Q1S_VERSION_AUDIO_TIMELINE_CLIPS else []
        complete.append("audio_clips")
        rt: dict = {}
        project["runtime"] = rt  # partial: see out["runtime_complete"]
        read_runtime_prefix(c, version, rt, out["runtime_complete"])
        if version >= Q1S_VERSION_PHYSICS:
            rt["physics"] = read_physics(c, version >= Q1S_VERSION_PARTICLES)
        else:
            rt["physics"] = {"bodies": [], "liquids": [], "links": [], "scenes": []}
        out["runtime_complete"].append("physics")
        rt["particles"] = read_particles(c) if version >= Q1S_VERSION_PARTICLES else {"emitters": []}
        out["runtime_complete"].append("particles")
        rt["lighting"] = (read_lighting(c) if version >= Q1S_VERSION_PARTICLES and c.remaining() > 0
                          else {"setups": []})  # the first particle builds wrote no lighting block
        out["runtime_complete"].append("lighting")
        rt["scene3d"] = read_scene3d(c) if version >= Q1S_VERSION_THREE_D else {"poses": [], "setups": []}
        out["runtime_complete"].append("scene3d")
        parents = []
        if version >= Q1S_VERSION_LAYER_PARENTS:  # parenting.rs 628 (HashMap -> serde_support::pairs)
            seen = set()
            for _ in range(c.read_u16()):
                q, lid, par = c.read_u16(), c.read_u16(), c.read_u16()
                if (q, lid) in seen:
                    raise V2Error("a layer has two parents")
                seen.add((q, lid))
                parents.append([{"layer_id": lid, "q0rg_id": q}, par])
        rt["layer_parents"] = parents
        out["runtime_complete"].append("layer_parents")
        cams: dict = {}
        if version >= Q1S_VERSION_SCENE_CAMERAS:
            for _ in range(c.read_u16()):
                q = c.read_u16()
                track = read_camera_track(c)
                if q in cams:
                    raise V2Error("duplicate scene camera")
                cams[q] = track
        if version >= Q1S_VERSION_CAMERA_LENGTHS:  # read_camera_lengths v2.rs 6167
            f = c.read_u8()
            if f > 1:
                raise V2Error("invalid camera length flag")
            if f:
                rt["camera"]["frame_count"] = c.read_u16()  # skip_serializing_if None
            for _ in range(c.read_u16()):
                q, frames = c.read_u16(), c.read_u16()
                cams.setdefault(q, {"enabled": False, "keys": []})["frame_count"] = frames
        rt["scene_cameras"] = {str(k): cams[k] for k in sorted(cams, key=str)}  # BTreeMap -> Value map
        out["runtime_complete"] += ["scene_cameras", "camera"]
        if c.remaining():
            raise V2Error(f"trailing bytes at body offset {c.offset} ({c.remaining()} remaining)")
        complete.append("runtime")
        if version < Q1S_VERSION_Q0RG_CLOCK:  # v2.rs 8245: old loop ranges become placement-relative
            lengths = {q["q0rg_id"]: q["frame_count"] for q in project["q0rgs"]}
            for q in project["q0rgs"]:
                for layer in q["layers"]:
                    for pl in layer["placements"]:
                        tid = pl["target"].get("Q0rg") if isinstance(pl["target"], dict) else None
                        if tid is None or tid not in lengths:
                            continue
                        frames = lengths[tid]
                        pb = pl["fx"]["q0rg_playback"]
                        last_def = max(frames - 1, 0)
                        if pb["mode"] in ("Loop", "LoopReversed") and (
                                (pb["first_frame"] == 0 and pb["last_frame"] == last_def)
                                or (pb["first_frame"] != 0 and pb["last_frame"] is None)):
                            last = pb["last_frame"] if pb["last_frame"] is not None else last_def
                            pb["placement_relative"] = True  # PlaybackRange::set_range v2.rs 1221
                            pb["first_frame"] = min(pb["first_frame"], last)
                            pb["last_frame"] = None if pb["first_frame"] == 0 and last == last_def else last
    except Unported as u:
        out["stopped_at"] = {"section": u.section, "body_offset": u.pos}
        out["rest"] = body[u.pos:]
    out["assets_decoded"] = len(project["assets"])
    out["project"] = _sorted_keys(project)  # serde_json Value: object keys sorted
    return out


def _sorted_keys(v):
    if isinstance(v, dict):
        return {k: _sorted_keys(v[k]) for k in sorted(v)}
    if isinstance(v, list):
        return [_sorted_keys(x) for x in v]
    return v
