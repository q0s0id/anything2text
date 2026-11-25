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
        raise Unported("asset:Rig (read_rig_asset v2.rs 8483-8803)", start)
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
           "packed_paths": packed, "header_end": c.offset, "stopped_at": None}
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
        raise Unported("q0rgs (parse_q0rg v2.rs 8912-)", c.offset)
    except Unported as u:
        out["stopped_at"] = {"section": u.section, "body_offset": u.pos}
        out["rest"] = body[u.pos:]
    out["assets_decoded"] = len(project["assets"])
    return out
