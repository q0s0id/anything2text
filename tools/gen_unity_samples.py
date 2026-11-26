#!/usr/bin/env python3
"""Generate synthetic Unity SerializedFile samples (dev tool; deterministic) -> tests/samples/unity/

* tt_v22.assets (+ tt_v22.assets.resS, tt_v22.resource)  SerializedFile v22 (64-bit header), type trees with
  common + local strings: TextAsset, Texture2D RGBA32 2x2 inline, Texture2D RGB24 3x2 streamed from .resS, AudioClip
  with m_Resource -> FSB5 bytes in .resource, GameObject (vector<pair<int,PPtr>> component list), one ref type
* tt_bundle.unity3d    UnityFS v7 (LZ4 blocks) with the v22 file as CAB node + its .resS + .resource nodes
* notree_v17.assets    v17, type trees disabled: TextAsset (hand-decoded), Texture2D + AudioClip (layout heuristics)
* pcm16.fsb            FSB5 PCM16 bank (2 samples, loop chunk, names) - also the AudioClip payload above
* tt_v15_be.assets     v15 big-endian, type tree, TextAsset (class id per object, script index, stripped byte)
* tt_compressed_tex.assets  v22, block-compressed Texture2D objects: DXT1 8x8 (solid red / blue / 3-colour blocks),
  DXT5 6x5 (non-multiple-of-4 size, alpha ramp), ETC_RGB4 8x4, ETC2_RGBA8 4x4, EAC_R 4x4, plus pseudo-random blocks
  per format (DXT1/DXT5/BC4/BC5/BC7/ETC/ETC2/EAC 8x8) for the texture2ddecoder cross-check; ASTC 4x4..12x12
  (astcenc-encoded), ASTC feature blocks (partitions / dual plane / trits / quints), void extent + reserved block,
  crunched DXT1 / DXT5 / ETC_RGB4 / ETC2_RGBA8 12x8 (Unity-variant crunch, 4 mip levels)
* tt_mobile_tex.assets  v22, BC6H (ramp into the HDR range + constant block, random blocks), ATC RGB4 (both colour
  methods) / ATC RGBA8 (interpolated alpha) + random blocks, PVRTC 4bpp (solid / punch-through) + random PVRTC
  RGB/RGBA 2bpp/4bpp (Morton-ordered power-of-two block grids) for the texture2ddecoder / PVRTDecompress cross-check
* tt_sprite_crop.assets  v22 / Unity 2020.3: 8x8 RGBA32 sheet + R8 alpha texture, Sprites (with m_RenderDataKey /
  m_AtlasTags / m_SpriteAtlas) cropped plain, packed with flip H / flip V / rotate 180 / rotate 90, fractional rect,
  split alpha, tight mesh (one triangle), via SpriteAtlas PPtr and via atlas tag, external texture; SpriteAtlas with
  m_RenderDataMap (pair<GUID, SInt64> keys)
* tt_skinned_mesh.assets  v17 / Unity 2018.4: Mesh "skinned" (m_Skin BoneWeights4 with 1-3 influences, 3 bind poses,
  bone name hashes + root hash, blend shapes: 2 channels / 3 frames with position + normal deltas) + Avatar m_TOS
  (hash -> transform path) so bone names resolve
* tt_crunch_legacy.assets  v17 / Unity 2017.1: DXT1Crunched + DXT5Crunched in the legacy (Binomial v1.04) layout
* tt_mesh.assets       v22 / Unity 2020.3 type trees (written by a generic tree serializer): Mesh "mixed" (two vertex
  streams, Float/Float16/UNorm8/UNorm16/UInt8 channels, 32-bit indices, triangles + quads (baseVertex) + lines
  submeshes), Mesh "strip16" (16-bit triangle strip), Mesh "packed" (m_CompressedMesh PackedBitVectors only),
  Sprite "icon" (rect/pivot/border/settings, m_RD vertex data + indices, texture PPtr) + its Texture2D
"""
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "unity")
sys.path.insert(0, os.path.join(ROOT, "src"))
from a2t.formats.unity_tables import COMMON_STRINGS  # noqa: E402

COMMON = {}
_p = 0
for _s in COMMON_STRINGS.split("\0")[:-1]:
    COMMON.setdefault(_s, _p)
    _p += len(_s.encode()) + 1
AL = 0x4000


# ---------------------------------------------------------------- tree helpers: node = (type, name, size, flags, meta, children)
def N(t, n, size=-1, meta=0, children=(), arr=0):
    return (t, n, size, arr, meta, list(children))


def S(name, meta=0):  # string
    return N("string", name, -1, meta | 0x8000, [N("Array", "Array", -1, AL, [N("int", "size", 4), N("char", "data", 1)], arr=1)])


def V(name, elem, meta=0):  # vector<elem>
    return N("vector", name, -1, meta, [N("Array", "Array", -1, AL if meta & AL else 0, [N("int", "size", 4), elem], arr=1)])


def PPTR(name, cls="Object"):
    return N(f"PPtr<{cls}>", name, 12, 0, [N("int", "m_FileID", 4), N("SInt64", "m_PathID", 8)])


def flatten(root):
    out = []

    def rec(nd, lv):
        out.append((lv,) + nd[:5])
        for c in nd[5]:
            rec(c, lv + 1)
    rec(root, 0)
    return out


def tree_blob(root, e, ver):
    nodes = flatten(root)
    sb = bytearray()
    local = {}

    def off(s):
        if s in COMMON:
            return COMMON[s] | 0x80000000
        if s not in local:
            local[s] = len(sb)
            sb.extend(s.encode() + b"\0")
        return local[s]
    raw = b""
    for i, (lv, t, n, size, arr, meta) in enumerate(nodes):
        raw += struct.pack(e + "hBBIIiii", 1, lv, arr, off(t), off(n), size, i, meta)
        if ver >= 19:
            raw += struct.pack(e + "Q", 0)
    return struct.pack(e + "ii", len(nodes), len(sb)) + raw + bytes(sb)


class W:
    def __init__(self, e):
        self.e, self.b = e, bytearray()

    def p(self, f, *v):
        self.b += struct.pack(self.e + f, *v)

    def align(self):
        while len(self.b) % 4:
            self.b.append(0)

    def s(self, txt):
        b = txt if isinstance(txt, bytes) else txt.encode()
        self.p("i", len(b))
        self.b += b
        self.align()


TEXT_TREE = N("TextAsset", "Base", -1, 0, [S("m_Name"), S("m_Script")])
TEX_TREE = N("Texture2D", "Base", -1, 0, [
    S("m_Name"), N("int", "m_ForcedFallbackFormat", 4), N("bool", "m_DownscaleFallback", 1, AL),
    N("int", "m_Width", 4), N("int", "m_Height", 4), N("int", "m_CompleteImageSize", 4), N("int", "m_TextureFormat", 4),
    N("int", "m_MipCount", 4), N("bool", "m_IsReadable", 1, AL), N("int", "m_ImageCount", 4), N("int", "m_TextureDimension", 4),
    N("GLTextureSettings", "m_TextureSettings", -1, 0, [N("int", "m_FilterMode", 4), N("int", "m_Aniso", 4),
                                                         N("float", "m_MipBias", 4), N("int", "m_WrapU", 4)]),
    N("int", "m_LightmapFormat", 4), N("int", "m_ColorSpace", 4),
    N("TypelessData", "image data", -1, AL, [N("int", "size", 4), N("UInt8", "data", 1)]),
    N("StreamingInfo", "m_StreamData", -1, 0, [N("UInt64", "offset", 8), N("unsigned int", "size", 4), S("path")])])
AUDIO_TREE = N("AudioClip", "Base", -1, 0, [
    S("m_Name"), N("int", "m_LoadType", 4), N("int", "m_Channels", 4), N("int", "m_Frequency", 4),
    N("int", "m_BitsPerSample", 4), N("float", "m_Length", 4), N("bool", "m_IsTrackerFormat", 1, AL),
    N("int", "m_SubsoundIndex", 4), N("bool", "m_PreloadAudioData", 1), N("bool", "m_LoadInBackground", 1, AL),
    N("StreamedResource", "m_Resource", -1, 0, [S("m_Source"), N("UInt64", "m_Offset", 8), N("UInt64", "m_Size", 8)]),
    N("int", "m_CompressionFormat", 4)])
GO_TREE = N("GameObject", "Base", -1, 0, [
    V("m_Component", N("pair", "data", -1, 0, [N("int", "first", 4), PPTR("second", "Component")])),
    N("unsigned int", "m_Layer", 4), S("m_Name"), N("UInt16", "m_Tag", 2), N("bool", "m_IsActive", 1, AL),
    V("m_Floats", N("float", "data", 4)), N("map", "m_Map", -1, 0, [N("Array", "Array", -1, 0, [
        N("int", "size", 4), N("pair", "data", -1, 0, [S("first"), N("int", "second", 4)])], arr=1)])])


def text_obj(e, name, script):
    w = W(e)
    w.s(name)
    w.s(script)
    return bytes(w.b)


def tex_obj(e, name, wd, ht, fmt, data, stream=None):
    w = W(e)
    w.s(name)
    w.p("i", 0); w.p("?", False); w.align()
    w.p("iiiii", wd, ht, len(data) if data else stream[1], fmt, 1)
    w.p("?", True); w.align()
    w.p("ii", 1, 2)
    w.p("iifi", 1, 1, 0.0, 1)
    w.p("ii", 0, 1)
    w.p("i", len(data)); w.b += data; w.align()
    off, size, path = stream or (0, 0, "")
    w.p("QI", off, size)
    w.s(path)
    return bytes(w.b)


def audio_obj(e, name, src, off, size):
    w = W(e)
    w.s(name)
    w.p("iiiif", 1, 2, 44100, 16, 1.5)
    w.p("?", False); w.align()
    w.p("i", 0); w.p("??", True, False); w.align()
    w.s(src)
    w.p("QQ", off, size)
    w.p("i", 1)
    return bytes(w.b)


def go_obj(e):
    w = W(e)
    w.p("i", 2)
    w.p("iiq", 4, 0, 5); w.p("iiq", 114, 0, -7)
    w.p("I", 0)
    w.s("Player")
    w.p("H", 0); w.p("?", True); w.align()
    w.p("i", 3); w.p("fff", 1.0, -2.5, 0.25)
    w.p("i", 2); w.s("hp"); w.p("i", 10); w.s("mp"); w.p("i", 3)
    return bytes(w.b)


RGBA = bytes([255, 0, 0, 255, 0, 255, 0, 255, 0, 0, 255, 128, 255, 255, 255, 0])
RGB = bytes(range(10, 28))
def fsb5_pcm16():
    """FSB5 v1, PCM16: two samples (mono 44100 Hz with a loop chunk, stereo 22050 Hz via frequency index), name table."""
    s0 = struct.pack("<20h", *[(i * 1500) % 30000 - 15000 for i in range(20)])
    s1 = struct.pack("<16h", *[(-i * 900) for i in range(16)])
    d1 = (len(s0) + 31) // 32 * 32
    data = s0.ljust(d1, b"\0") + s1
    def mode(extra, rate_idx, ch, off, ns):
        return extra | (rate_idx << 1) | ((ch - 1) << 5) | ((off // 32) << 7) | (ns << 34)
    loop = struct.pack("<I", 0 | (8 << 1) | (3 << 25)) + struct.pack("<II", 2, 19)
    sh = struct.pack("<Q", mode(1, 8, 1, 0, 20)) + loop + struct.pack("<Q", mode(0, 5, 2, d1, 8))
    names = [b"jump\0", b"land\0"]
    nt = struct.pack("<II", 8, 8 + len(names[0])) + b"".join(names)
    nt = nt.ljust((len(nt) + 31) // 32 * 32, b"\0")
    hdr = b"FSB5" + struct.pack("<6I", 1, 2, len(sh), len(nt), len(data), 2) + bytes(0x3C - 28)
    return hdr + sh + nt + data


FSB = fsb5_pcm16()


def serialized(ver, e, types, objs, tt=True, uver="2021.3.16f1", externals=(), ref_types=()):
    """types: list of (class_id, tree|None); objs: list of (path_id, type_index, bytes)."""
    m = W(e)
    m.b += uver.encode() + b"\0"
    m.p("i", 19)  # StandaloneWindows64
    if ver >= 13:
        m.p("?", tt)
    m.p("i", len(types))

    def ser_type(cid, tree, is_ref=False):
        m.p("i", cid)
        if ver >= 16:
            m.p("?", False)
        if ver >= 17:
            m.p("h", 0 if (cid == 114 or is_ref) else -1)
        if ver >= 13:
            if cid == 114 or is_ref:
                m.b += bytes(range(16))
            m.b += bytes([cid & 255]) * 16
        if tt:
            m.b += tree_blob(tree, e, ver)
            if ver >= 21:
                if is_ref:
                    m.b += b"MyRef\0Game\0Assembly-CSharp\0"
                else:
                    m.p("i", 0)
    for cid, tree in types:
        ser_type(cid, tree)
    if 7 <= ver < 14:
        m.p("i", 0)
    m.p("i", len(objs))
    hdr_len = 48 if ver >= 22 else 20
    # data offsets relative to data_offset; objects 8-aligned
    rel, body = [], bytearray()
    for pid, ti, b in objs:
        while len(body) % 8:
            body.append(0)
        rel.append(len(body))
        body += b
    for (pid, ti, b), r in zip(objs, rel):
        if ver >= 14:
            while (hdr_len + len(m.b)) % 4:
                m.b.append(0)
            m.p("q", pid)
        else:
            m.p("i", pid)
        m.p("q" if ver >= 22 else "I", r)
        m.p("I", len(b))
        if ver >= 16:
            m.p("i", ti)
        else:
            m.p("i", types[ti][0])
            m.p("H", types[ti][0])
        if 11 <= ver < 17:
            m.p("h", -1)
        if ver in (15, 16):
            m.p("B", 0)
    if ver >= 11:
        m.p("i", 0)
    m.p("i", len(externals))
    for path in externals:
        m.b += b"\0" + bytes(16)
        m.p("i", 0)
        m.b += path.encode() + b"\0"
    if ver >= 20:
        m.p("i", len(ref_types))
        for tree in ref_types:
            ser_type(0, tree, True)
    m.b += b"\0"
    md = len(m.b)
    doff = (hdr_len + md + 15) & ~15
    doff = max(doff, 4096) if ver >= 22 else doff
    fsz = doff + len(body)
    if ver >= 22:
        h = struct.pack(">4I", 0, 0, ver, 0) + bytes([e == ">"]) + bytes(3) + struct.pack(">IQQQ", md, fsz, doff, 0)
    else:
        h = struct.pack(">4I", md, fsz, ver, doff) + bytes([e == ">"]) + bytes(3)
    out = h + bytes(m.b)
    return out + bytes(doff - len(out)) + bytes(body)


def v22():
    e = "<"
    types = [(49, TEXT_TREE), (28, TEX_TREE), (83, AUDIO_TREE), (1, GO_TREE)]
    objs = [(1, 0, text_obj(e, "readme", "Hello from Unity\nline 2 — юникод\n")),
            (2, 1, tex_obj(e, "red_green", 2, 2, 4, RGBA)),
            (3, 1, tex_obj(e, "streamed_rgb", 3, 2, 3, b"", (16, len(RGB), "archive:/CAB-tt/tt_v22.assets.resS"))),
            (4, 2, audio_obj(e, "jump", "tt_v22.resource", 32, len(FSB))),
            (-9000000000, 3, go_obj(e))]
    return serialized(22, e, types, objs, externals=["library/unity default resources"], ref_types=[TEXT_TREE])


def resS():
    return bytes(16) + RGB + bytes(6)


def resource():
    return b"\xee" * 32 + FSB


def lz4_literals(data):
    n = len(data)
    tok = min(n, 15) << 4
    out = bytes([tok])
    if n >= 15:
        r = n - 15
        while r >= 255:
            out += b"\xff"
            r -= 255
        out += bytes([r])
    return out + data


def bundle():
    cab, rs, rc = v22(), resS(), resource()
    stream = cab + rs + rc
    blocks = [stream[i:i + 4096] for i in range(0, len(stream), 4096)]
    comp = [lz4_literals(b) for b in blocks]
    nodes = [(0, len(cab), 4, b"CAB-tt"), (len(cab), len(rs), 0, b"tt_v22.assets.resS"), (len(cab) + len(rs), len(rc), 0, b"tt_v22.resource")]
    bi = bytes(16) + struct.pack(">I", len(blocks)) + b"".join(struct.pack(">IIH", len(b), len(c), 2) for b, c in zip(blocks, comp))
    bi += struct.pack(">I", len(nodes)) + b"".join(struct.pack(">QQI", o, s, f) + n + b"\0" for o, s, f, n in nodes)
    head = b"UnityFS\0" + struct.pack(">I", 7) + b"5.x.x\0" + b"2021.3.16f1\0"
    pre = len(head) + 20
    pad = ((pre + 15) & ~15) - pre
    total = pre + pad + len(bi) + sum(map(len, comp))
    head += struct.pack(">QIII", total, len(bi), len(bi), 0x40)
    return head + bytes(pad) + bi + b"".join(comp)


def notree():
    e = "<"
    return serialized(17, e, [(49, None), (28, None), (83, None)], [(1, 0, text_obj(e, "config", '{"lives": 3}')),
                                                                     (2, 1, tex_obj(e, "raw_tex", 2, 2, 4, RGBA)),
                                                                     (3, 2, audio_obj(e, "coin", "notree.resource", 0, 64))], tt=False)


def v15_be():
    e = ">"
    return serialized(15, e, [(49, TEXT_TREE)], [(7, 0, text_obj(e, "be_text", "big endian text asset"))], uver="5.3.4f1")


def compressed_tex_blocks():
    """(name, width, height, unity format id, data) for tt_compressed_tex.assets."""
    import random
    red, blue = 0xF800, 0x001F
    dxt1 = (struct.pack("<HHI", red, blue, 0) + struct.pack("<HHI", red, blue, 0x55555555)   # all c0 / all c1
            + struct.pack("<HHI", blue, red, 0xAAAAAAAA) + struct.pack("<HHI", blue, red, 0xFFFFFFFF))  # 3-colour: mid / black
    # DXT5 6x5 -> 2x2 blocks: alpha a0=255 a1=0 indices 0..7 ramp, colour white
    ab = bytes([255, 0]) + (sum(((i % 8) << (3 * i)) for i in range(16))).to_bytes(6, "little")
    dxt5 = (ab + struct.pack("<HHI", 0xFFFF, 0, 0)) * 4
    # ETC1 individual mode: block 1 base (15,0,0)/(0,15,0) table 0 no flip, all pixel indices 0 (+2)
    etc = struct.pack(">II", (15 << 28) | (0 << 24) | (0 << 20) | (15 << 16), 0) * 2
    # ETC2 RGBA8: EAC alpha base 128 mult 1 table 0, indices 0 (-3) ; colour differential mode R=31 others 0
    eac_a = struct.pack(">Q", (128 << 56) | (1 << 52))
    etc2 = eac_a + struct.pack(">II", (31 << 27) | 2, 0)
    eacr = struct.pack(">Q", (100 << 56) | (2 << 52) | (0 << 48) | sum(4 << (45 - 3 * i) for i in range(16)))
    out = [("dxt1_8x8", 8, 8, 10, dxt1), ("dxt5_6x5", 6, 5, 12, dxt5), ("etc1_8x4", 8, 4, 34, etc),
           ("etc2rgba8_4x4", 4, 4, 47, etc2), ("eacr_4x4", 4, 4, 41, eacr)]
    rnd = random.Random(2026)
    for name, fid, bs in (("DXT1", 10, 8), ("DXT5", 12, 16), ("BC4", 26, 8), ("BC5", 27, 16), ("ETC_RGB4", 34, 8),
                          ("ETC2_RGB", 45, 8), ("ETC2_RGBA1", 46, 8), ("ETC2_RGBA8", 47, 16), ("EAC_R", 41, 8), ("EAC_RG", 43, 16), ("BC7", 25, 16)):
        out.append((f"random_{name}", 8, 8, fid, bytes(rnd.getrandbits(8) for _ in range(4 * bs))))
    out += astc_tex_blocks()
    out += [(f"crunch_{k[2:]}", 12, 8, fid, crn(k)) for k, fid in (("u_DXT1", 28), ("u_DXT5", 29), ("u_ETC1", 64), ("u_ETC2A", 65))]
    return out


# .crn files of one 12x8 test pattern (RGB gradients, checker in B, alpha ramp), quality 128, all mips: "u_" written by
# the Unity/Daemon crunch encoder (crunch-ref daemon build), "l_" by Binomial crunch v1.04 (legacy layout);
# transcoded blocks re-checked against texture2ddecoder.unpack_unity_crunch / unpack_crunch (tools/crosscheck_crunch.py)
CRUNCH_ENCODED = {
    "u_DXT1": (
        "48780056770b000000f9e673000c00080401000000000000000000000100000000000056000053000f0000a900001f0007000000"
        "0000000000000000000000000000240000c8000000ec000000f0000000f3000000f70081e000800820c3f06b0f370819a9790f01"
        "022a0080002104131aa082c986cd1d83e01443a1c2686ea1948a530e40c0651e2d62f4579efd2c7da7ffdac2c9fe4e5bbbac9b54"
        "62fc3f1f76ea1ca52918640c0600426c0080000044004e51894f0090037730b95bf9c5294afbfbfbfbcc24dd0206608000000000"
        "082d2320800f9c0010000020c011caf14c6001e20000000008108be0a0d00180681f0075b73a00fd54"
    ),
    "u_DXT5": (
        "48780056d365000001451ff9000c0008040102000000000000000000010000000000005600004b000d0000a100001d00060000be"
        "00001900060000d7000023000600370000fa00000131000001380000013c0000014100823001000820841346ec606f6f971a2401"
        "022a00c000208013a08e1cc1f00ec054b122463f9c191ec6d84e0d51377ce8ed9a7d7139f32b35cd68a7da04135ff7ed6b9e4ac4"
        "473697408000426c0080003083003885dcb82a01dc01bbef13b36fbe6318cb2cb2c003b5e900c00000c2861bc0fc6c577fac1111"
        "228240c7bfd2a000d62e0080000082112083b7b187c4392924924318c7f3e7cf86186194a529bdbdbdbc020629000000000005c4"
        "41a0001916006000000084b274001a6000000000810022f000d30004000000104105b800d10000000000082b806118e205236100"
        "c1c76f67df69517580aec63180"
    ),
    "u_ETC1": (
        "48780056a0440000011d63bb000c000804010a000000000000000000010000000000005600004a001e0000a00000350010000000"
        "00000000000000000000000000002a0000d5000000ff0000010d000001140000011a00823040c20c30c4131eb74a442389e2695b"
        "24da5c41809f1ee572b5038c775be4f2b807ba139348724c6b20880afb69f5d279bedd6ca6c2c33107ff8060192ff45a360587ab"
        "02c3737400426000800830c3003947541c71e016f7a016da6e839dd8ee989c2031390e405a54328130984c32b2567d6e489cb77f"
        "8fb7c7b7c002862c80000000020f9a038c31a604801e7c00300004211d35678b33c3115c0083c0080000410530e2002d20952762"
        "4463843fa1936f6dc04e2af7cd39dfe8e9cf814413788a2800"
    ),
    "u_ETC2A": (
        "487800562b760000018d4586000c000804010c000000000000000000010000000000005600004a001e0000a000003500100000d5"
        "00001c00080000f10000350008003e0001260000016400000176000001800000018900823040c20c30c4131eb74a442389e2695b"
        "24da5c41809f1ee572b5038c775be4f2b807ba139348724c6b20880afb69f5d279bedd6ca6c2c33107ff8060192ff45a360587ab"
        "02c3737400426000800830c3003947541c71e016f7a016da6e839dd8ee989c2031390e405a54328130984c32b2567d6e489cb77f"
        "8fb7c7b7c003f9e98100000044fc11349f8920a26dffb88b0e29947991dae6e3100101e800800c30c3843261534caa193d1c8df5"
        "1c2b332cb2cdcdcdcdcf9ee8686825dea400096f7ce4ff1f32c8a14285464646460002862900000000020a2b77686d0c2200f3e0"
        "018000210974d59e2ccf0c44e0041e004000020829871000888002000000081ae60011100000000021058e4013c80a561394142a"
        "c9bf40f9a83118fd75b04b9ecc179bc8fc747f7eeb758c313329574de48c068421"
    ),
    "l_DXT1": (
        "487800569b6e000000ffe43b000c00080401000000000000000000000000000000000056000054000f0000aa0000270007000000"
        "0000000000000000000000000000230000d1000000f4000000f8000000fa000000fd007df000c0082084eb2622ccf913b42c6404"
        "08a102000083145f6060f116a9b0304c0cda34fe7b2fc2d748cf52dcc6b4c231ffd5f3bf19586c43b5dd66d416dea8140485485a"
        "0500d84210fb33bf585fe21d4ca800c628000000304411a6a7e93d3ea1377660371090773694cc400006624925ff6dededba74e9"
        "d00102690000000000082646b5003e6c00400000030c3c62f90007980000000010800a1bc197028041f0723780b700"
    ),
    "l_DXT5": (
        "487800567e8d000001466618000c0008040102000000000000000000000000000000005600004d000d0000a300002100060000c4"
        "00001900060000dd000021000600360000fe000001340000013a0000013e00000142007e2000800c20800f724bbce240d44c4900"
        "811500400018428be43431b475707c182c19bc11bd43c657898f790dd6fed44539adfdede63197b876fdf2f4d147dc84822aa2ac"
        "8485a5ad2c204000aa2800c00030830e758c3ab5175800000aaabbaa176155761ff767676108420003b5e900c00000c2861bc0fc"
        "6c577fac1111228240c7bfd2a002822100c00000010eaa823100f04410db6db6739ce739ce4210996596575d75c000ea69000000"
        "00000826469d00366c00400000030c3c62f50004980000000000420a60016200000000001054002c4000000000020e00e0f41298"
        "14102904288068e3d338bedb3300"
    ),
}


def crn(key):
    return bytes.fromhex("".join(CRUNCH_ENCODED[key]))


# ASTC blocks made with ARM astcenc (astc_encoder package, quality 60) from a small test pattern, one 2-block texture
# per Unity block size; decoded pixels re-checked against astcenc's own decoder (tools/crosscheck_astc.py).
ASTC_ENCODED = {
    4: (7, 4, "3384b1d80918c8df50187d60089e4000528803b460f0495218fca3c45f4e2610"),
    5: (8, 5, "92e8831188811f709418f80f89f92e143384159f0940d9dfbb175d9b0b9aab03"),
    6: (9, 6, "028907188b9d0020019d5ba432bf5201028987918a81dfe1a8f8f9a18effa70a"),
    8: (11, 8, "158887075b470064e0ab3088432fb005158887c75f45006be63b38cb437fae2d"),
    10: (13, 10, "df85b1d9094c3cbf877c0e7c9bc065002e846d9f09c436fddc4f7f1c03331003"),
    12: (15, 12, "0d86e193509a24866dad5da9000ec0019b819be65ec07bcaffc7899d90000000"),
}
# 6x6 blocks covering 1-4 partitions x single/dual plane x bits/trits/quints weight ranges (random blocks that astcenc
# decodes without error), laid out 7 x 3 blocks
ASTC_FEATURES = (
    "7f01a91575a74768ff8dfeeed715b541", "1e223fb419020f77cc7c2dae8f307282", "4fa08cf1d18c7ada427ce367eaf457a9",
    "33842bc0e757a8ee717fe43d5367aa40", "0d261001e4c24fab14012e567b23ffc9", "4fc568332512a1446c5fd19c68477422",
    "4ea865f03ce111ffe9bbf7dfaa5edd8b", "01ca7b4c83d42575bb9540e167043f51", "bdcb15002af5a6b29fc9bde740a9cff8",
    "028d53ea590ffe9165504610b0e01893", "9e0dd2f6323d305037518845e4e7594e", "2f4f3b104d8254bdb934ac08ca3f8a17",
    "dff12e854abf8d1099def45ead7e0bfe", "3eb3000c1eda152b814413e8796cc13c", "0f5069775db237b4f8f50a207dc1c299",
    "61f4106cea2824113428e07ef539ee51", "5e156dca7a625ba66e55731d0c4fd587", "fdd59caab4a873aa3b5edee667d56588",
    "3f5b052c89e340aa4b49408f21437c13", "6d3b86d60eb43ebdb79f2af979f8fec4", "f198a458a1db57e317f554103b99a1f0",
)


def astc_void_extent(r, g, b, a):
    """LDR void-extent block (constant colour, UNORM16 channels, coordinates all ones)."""
    return (0x1FC | (3 << 10) | (((1 << 52) - 1) << 12) | (r << 64) | (g << 80) | (b << 96) | (a << 112)).to_bytes(16, "little")


def astc_tex_blocks():
    ids = {4: 54, 5: 55, 6: 56, 8: 57, 10: 58, 12: 59}
    out = [(f"astc_{n}x{n}", w, h, ids[n], bytes.fromhex(d)) for n, (w, h, d) in ASTC_ENCODED.items()]
    out.append(("astc_features_6x6", 42, 18, 56, b"".join(bytes.fromhex(x) for x in ASTC_FEATURES)))
    # void extent (red, half-transparent) + reserved block mode (error colour) as ASTC_RGB_4x4
    out.append(("astc_void_4x4", 8, 4, 48, astc_void_extent(0xFFFF, 0x0000, 0x8000, 0x8080) + bytes(16)))
    return out


def compressed_tex():
    e = "<"
    objs = [(10 + i, 0, tex_obj(e, n, wd, ht, fid, data)) for i, (n, wd, ht, fid, data) in enumerate(compressed_tex_blocks())]
    return serialized(22, e, [(28, TEX_TREE)], objs)


def bc6h_mode10(e0, e1, idx):
    """BC6H mode 10 block (code 00011: two explicit 10-bit RGB endpoints, one subset, 4-bit indices; pixel 0 3 bits)."""
    v, pos = 0b00011, 5
    for val in (e0[0], e0[1], e0[2], e1[0], e1[1], e1[2]):
        v |= val << pos
        pos += 10
    for i, x in enumerate(idx):
        v |= x << pos
        pos += 3 if i == 0 else 4
    assert pos == 128
    return v.to_bytes(16, "little")


def pvrtc_block(mod, ca, cb, mode=0):
    """PVRTC1 word: 32 modulation bits, colour A (15 bits + mode bit), colour B (16 bits)."""
    return struct.pack("<IHH", mod, (ca & 0xFFFE) | mode, cb)


def mobile_tex_blocks():
    """(name, width, height, unity format id, data) for tt_mobile_tex.assets: BC6H / ATC / PVRTC."""
    import random
    rnd = random.Random(26)
    out = []
    # BC6H: 4x4 ramp black -> 1.0 white (endpoint 1023 = 0x7BFF half max -> HDR, clipped) in one block, second block
    # a dim constant colour (8x4)
    ramp = bc6h_mode10((0, 0, 0), (1023, 1023, 1023), [0] + list(range(1, 16)))
    dim = bc6h_mode10((200, 100, 50), (200, 100, 50), [0] * 16)
    out.append(("bc6h_ramp_8x4", 8, 4, 24, ramp + dim))
    out.append(("random_BC6H", 8, 8, 24, bytes(rnd.getrandbits(8) for _ in range(4 * 16))))
    # ATC RGB: method 0 (red c0 / green c1, indices 0,1,2,3 per row), method 1 block (black / c0 - c1/4 / c0 / c1)
    atc0 = struct.pack("<HHI", 0x7C00, 0x07E0, sum(((i % 4) << (2 * i)) for i in range(16)))
    atc1 = struct.pack("<HHI", 0x8000 | 0x001F, 0xF800, sum(((i % 4) << (2 * i)) for i in range(16)))
    out.append(("atc_rgb4_8x4", 8, 4, 35, atc0 + atc1))
    alpha = bytes([255, 0]) + (sum(((i % 8) << (3 * i)) for i in range(16))).to_bytes(6, "little")
    out.append(("atc_rgba8_4x4", 4, 4, 36, alpha + atc0))
    out.append(("random_ATC_RGB4", 8, 8, 35, bytes(rnd.getrandbits(8) for _ in range(4 * 8))))
    out.append(("random_ATC_RGBA8", 8, 8, 36, bytes(rnd.getrandbits(8) for _ in range(4 * 16))))
    # PVRTC 4bpp 8x8 (2x2 blocks): every block A = opaque red, B = opaque blue; block (0,0) all weight 0, the others
    # all weight 8 -> neighbours blend only through A/B, which are uniform: block 0 red, the rest blue
    red, blue = 0x8000 | (31 << 10), 0x8000 | 31
    out.append(("pvrtc4_solid_8x8", 8, 8, 33, pvrtc_block(0, red, blue) + pvrtc_block(0xFFFFFFFF, red, blue) * 3))
    # punch-through block: modulation 2 everywhere -> alpha 0
    out.append(("pvrtc4_punch_8x8", 8, 8, 33, pvrtc_block(0xAAAAAAAA, red, blue, 1) * 4))
    out.append(("random_PVRTC_RGBA4", 16, 16, 33, bytes(rnd.getrandbits(8) for _ in range(16 * 8))))
    out.append(("random_PVRTC_RGB4", 16, 8, 32, bytes(rnd.getrandbits(8) for _ in range(8 * 8))))
    out.append(("random_PVRTC_RGBA2", 32, 16, 31, bytes(rnd.getrandbits(8) for _ in range(16 * 8))))
    out.append(("random_PVRTC_RGB2", 16, 16, 30, bytes(rnd.getrandbits(8) for _ in range(8 * 8))))
    return out


def mobile_tex():
    e = "<"
    objs = [(10 + i, 0, tex_obj(e, n, wd, ht, fid, data)) for i, (n, wd, ht, fid, data) in enumerate(mobile_tex_blocks())]
    return serialized(22, e, [(28, TEX_TREE)], objs)


def crunch_legacy():
    e = "<"
    objs = [(10, 0, tex_obj(e, "legacy_DXT1", 12, 8, 28, crn("l_DXT1"))), (11, 0, tex_obj(e, "legacy_DXT5", 12, 8, 29, crn("l_DXT5")))]
    return serialized(17, e, [(28, TEX_TREE)], objs, uver="2017.1.0f3")


# ---------------------------------------------------------------- generic type-tree serializer (meshes / sprites)
_PRIM = {"int": "i", "unsigned int": "I", "UInt32": "I", "SInt32": "i", "UInt8": "B", "SInt8": "b", "UInt16": "H",
         "SInt16": "h", "SInt64": "q", "UInt64": "Q", "float": "f", "bool": "?", "char": "c"}


def ser(nd, val, w):
    t, name, size, arr, meta, ch = nd
    if t in _PRIM:
        w.p(_PRIM[t], val)
    elif t == "string":
        w.s(val)
    elif t == "TypelessData":
        w.p("i", len(val)); w.b += val
    elif t == "pair":
        ser(ch[0], val[0], w)
        ser(ch[1], val[1], w)
    elif t in ("vector", "map"):
        elem = ch[0][5][1]
        if elem[0] == "UInt8":
            w.p("i", len(val)); w.b += bytes(val)
        else:
            w.p("i", len(val))
            for x in val:
                ser(elem, x, w)
    else:
        for c in ch:
            ser(c, val[c[1]], w)
    if meta & AL:
        w.align()


def _vec(name, n=3):
    return N({2: "Vector2f", 3: "Vector3f", 4: "Vector4f"}[n], name, -1, 0, [N("float", c, 4) for c in "xyzw"[:n]])


def _aabb_node(name):
    return N("AABB", name, -1, 0, [_vec("m_Center"), _vec("m_Extent")])


def _pbv(name, floats=True):
    kids = [N("unsigned int", "m_NumItems", 4)] + ([N("float", "m_Range", 4), N("float", "m_Start", 4)] if floats else [])
    return N("PackedBitVector", name, -1, 0, kids + [V("m_Data", N("UInt8", "data", 1), AL), N("UInt8", "m_BitSize", 1, AL)])


SUBMESH = N("SubMesh", "data", -1, 0, [N("unsigned int", "firstByte", 4), N("unsigned int", "indexCount", 4),
                                       N("int", "topology", 4), N("unsigned int", "baseVertex", 4),
                                       N("unsigned int", "firstVertex", 4), N("unsigned int", "vertexCount", 4),
                                       _aabb_node("localAABB")])
VERTEXDATA = N("VertexData", "m_VertexData", -1, 0, [
    N("unsigned int", "m_VertexCount", 4),
    V("m_Channels", N("ChannelInfo", "data", 4, 0, [N("UInt8", k, 1) for k in ("stream", "offset", "format", "dimension")])),
    N("TypelessData", "m_DataSize", -1, AL, [N("int", "size", 4), N("UInt8", "data", 1)])])
MESH_TREE = N("Mesh", "Base", -1, 0, [
    S("m_Name"), V("m_SubMeshes", SUBMESH),
    V("m_BindPose", N("Matrix4x4f", "data", 64, 0, [N("float", f"e{r}{c}", 4) for c in range(4) for r in range(4)])),
    N("UInt8", "m_MeshCompression", 1), N("bool", "m_IsReadable", 1),
    N("bool", "m_KeepVertices", 1), N("bool", "m_KeepIndices", 1, AL), N("int", "m_IndexFormat", 4),
    V("m_IndexBuffer", N("UInt8", "data", 1), AL), VERTEXDATA,
    N("CompressedMesh", "m_CompressedMesh", -1, 0, [
        _pbv("m_Vertices"), _pbv("m_UV"), _pbv("m_Normals"), _pbv("m_Tangents"), _pbv("m_Weights", False),
        _pbv("m_NormalSigns", False), _pbv("m_TangentSigns", False), _pbv("m_FloatColors"), _pbv("m_BoneIndices", False),
        _pbv("m_Triangles", False), N("unsigned int", "m_UVInfo", 4)]),
    _aabb_node("m_LocalAABB"), N("int", "m_MeshUsageFlags", 4),
    N("StreamingInfo", "m_StreamData", -1, 0, [N("UInt64", "offset", 8), N("unsigned int", "size", 4), S("path")])])
RECT = N("Rectf", "m_Rect", -1, 0, [N("float", k, 4) for k in ("x", "y", "width", "height")])
SPRITE_TREE = N("Sprite", "Base", -1, 0, [
    S("m_Name"), RECT, _vec("m_Offset", 2), _vec("m_Border", 4), N("float", "m_PixelsToUnits", 4), _vec("m_Pivot", 2),
    N("unsigned int", "m_Extrude", 4), N("bool", "m_IsPolygon", 1, AL),
    N("SpriteRenderData", "m_RD", -1, 0, [
        PPTR("texture", "Texture2D"), PPTR("alphaTexture", "Texture2D"), V("m_SubMeshes", SUBMESH),
        V("m_IndexBuffer", N("UInt8", "data", 1), AL), VERTEXDATA,
        N("Rectf", "textureRect", -1, 0, [N("float", k, 4) for k in ("x", "y", "width", "height")]),
        _vec("textureRectOffset", 2), _vec("atlasRectOffset", 2), N("unsigned int", "settingsRaw", 4),
        _vec("uvTransform", 4), N("float", "downscaleMultiplier", 4)]),
    V("m_PhysicsShape", V("data", _vec("data", 2)))])


def _pack_bits(vals, bits):
    big = 0
    for i, v in enumerate(vals):
        big |= v << (i * bits)
    return list(big.to_bytes((len(vals) * bits + 7) // 8, "little"))


def _pv(vals=(), bits=0, rng=0.0, start=0.0, floats=True):
    d = {"m_NumItems": len(vals), "m_Data": _pack_bits(vals, bits) if bits else [], "m_BitSize": bits}
    if floats:
        d.update(m_Range=rng, m_Start=start)
    return d


def _empty_cm():
    return {k: _pv(floats=k not in ("m_Weights", "m_NormalSigns", "m_TangentSigns", "m_BoneIndices", "m_Triangles"))
            for k in ("m_Vertices", "m_UV", "m_Normals", "m_Tangents", "m_Weights", "m_NormalSigns", "m_TangentSigns",
                      "m_FloatColors", "m_BoneIndices", "m_Triangles")} | {"m_UVInfo": 0}


def _box(c, x):
    return {"m_Center": dict(zip("xyz", c)), "m_Extent": dict(zip("xyz", x))}


def _channels(spec):
    """{channel index: (stream, offset, format, dim)} -> 14 ChannelInfo dicts."""
    return [dict(zip(("stream", "offset", "format", "dimension"), spec.get(i, (0, 0, 0, 0)))) for i in range(14)]


def _sub(first_byte, count, topo, base=0, fv=0, vc=0):
    return {"firstByte": first_byte, "indexCount": count, "topology": topo, "baseVertex": base, "firstVertex": fv,
            "vertexCount": vc, "localAABB": _box((0, 0, 0), (1, 1, 1))}


# expected decoded values (tests compare against these)
MESH_MIXED = {
    "position": [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0), (0.5, 2.0, -0.25), (1.5, 2.0, 0.125)],
    "normal": [(0.0, 0.0, -1.0, 0.0)] * 4 + [(0.5, 0.5, 0.0, 0.0), (-1.0, 0.25, 0.0, 0.0)],
    "color": [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255, 255, 255, 128), (1, 2, 3, 4), (250, 251, 252, 253)],
    "uv0": [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.25, 0.75), (0.75, 0.25)],
    "uv1": [(0, 0), (65535, 0), (65535, 65535), (0, 65535), (32768, 1), (2, 3)],
    "blend_indices": [(0, 1, 2, 3), (1, 0, 0, 0), (2, 0, 0, 0), (3, 0, 0, 0), (4, 5, 0, 0), (255, 254, 253, 252)],
}
MESH_MIXED_INDICES = [0, 1, 2, 0, 2, 3, 0, 1, 2, 3, 4, 5]          # tris | quad (baseVertex 2) | line
PACKED = {"verts": [0, 255, 128, 255, 0, 64, 10, 20, 30], "uv": [0, 15, 15, 0, 7, 8], "tris": [0, 1, 2]}


def mesh_mixed(e):
    vc = 6
    s0, s1 = bytearray(), bytearray()
    for i in range(vc):
        s0 += struct.pack(e + "3f4e4B", *MESH_MIXED["position"][i], *MESH_MIXED["normal"][i], *MESH_MIXED["color"][i])
        s1 += struct.pack(e + "2f2H4B", *MESH_MIXED["uv0"][i], *MESH_MIXED["uv1"][i], *MESH_MIXED["blend_indices"][i])
    data = bytes(s0) + bytes((-len(s0)) % 16) + bytes(s1)
    # 2019+ VertexFormat codes: Float 0, Float16 1, UNorm8 2, UNorm16 4, UInt8 6
    ch = _channels({0: (0, 0, 0, 3), 1: (0, 12, 1, 4), 3: (0, 20, 2, 4), 4: (1, 0, 0, 2), 5: (1, 8, 4, 2), 13: (1, 12, 6, 4)})
    ib = list(struct.pack(e + "12I", *MESH_MIXED_INDICES))
    v = {"m_Name": "mixed", "m_SubMeshes": [_sub(0, 6, 0, 0, 0, 4), _sub(24, 4, 2, 2, 2, 4), _sub(40, 2, 3, 0, 4, 2)],
         "m_BindPose": [],
         "m_MeshCompression": 0, "m_IsReadable": True, "m_KeepVertices": False, "m_KeepIndices": False, "m_IndexFormat": 1,
         "m_IndexBuffer": ib, "m_VertexData": {"m_VertexCount": vc, "m_Channels": ch, "m_DataSize": data},
         "m_CompressedMesh": _empty_cm(), "m_LocalAABB": _box((0.75, 1.0, -0.0625), (0.75, 1.0, 0.1875)),
         "m_MeshUsageFlags": 0, "m_StreamData": {"offset": 0, "size": 0, "path": ""}}
    w = W(e); ser(MESH_TREE, v, w)
    return bytes(w.b)


def mesh_strip(e):
    pos = [(0.0, 0.0, 0.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0)]
    data = b"".join(struct.pack(e + "3f", *p) for p in pos)
    v = {"m_Name": "strip16", "m_SubMeshes": [_sub(0, 4, 1, 0, 0, 4)], "m_BindPose": [], "m_MeshCompression": 0, "m_IsReadable": True,
         "m_KeepVertices": False, "m_KeepIndices": False, "m_IndexFormat": 0, "m_IndexBuffer": list(struct.pack(e + "4H", 0, 1, 2, 3)),
         "m_VertexData": {"m_VertexCount": 4, "m_Channels": _channels({0: (0, 0, 0, 3)}), "m_DataSize": data},
         "m_CompressedMesh": _empty_cm(), "m_LocalAABB": _box((0.5, 0.5, 0), (0.5, 0.5, 0)), "m_MeshUsageFlags": 0,
         "m_StreamData": {"offset": 0, "size": 0, "path": ""}}
    w = W(e); ser(MESH_TREE, v, w)
    return bytes(w.b)


def mesh_packed(e):
    cm = _empty_cm()
    cm["m_Vertices"] = _pv(PACKED["verts"], 8, 2.0, -1.0)
    cm["m_UV"] = _pv(PACKED["uv"], 4, 1.0, 0.0)
    cm["m_Triangles"] = _pv(PACKED["tris"], 2, floats=False)
    v = {"m_Name": "packed", "m_SubMeshes": [_sub(0, 3, 0, 0, 0, 3)], "m_BindPose": [], "m_MeshCompression": 2, "m_IsReadable": False,
         "m_KeepVertices": False, "m_KeepIndices": False, "m_IndexFormat": 0, "m_IndexBuffer": [],
         "m_VertexData": {"m_VertexCount": 0, "m_Channels": _channels({}), "m_DataSize": b""}, "m_CompressedMesh": cm,
         "m_LocalAABB": _box((0, 0, 0), (1, 1, 1)), "m_MeshUsageFlags": 0, "m_StreamData": {"offset": 0, "size": 0, "path": ""}}
    w = W(e); ser(MESH_TREE, v, w)
    return bytes(w.b)


def sprite_icon(e, tex_pid):
    pos = [(-0.5, -0.5, 0.0), (0.5, -0.5, 0.0), (0.5, 0.5, 0.0), (-0.5, 0.5, 0.0)]
    uv = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    s0 = b"".join(struct.pack(e + "3f", *p) for p in pos)
    data = s0 + bytes((-len(s0)) % 16) + b"".join(struct.pack(e + "2f", *t) for t in uv)
    rd = {"texture": {"m_FileID": 0, "m_PathID": tex_pid}, "alphaTexture": {"m_FileID": 0, "m_PathID": 0},
          "m_SubMeshes": [_sub(0, 6, 0, 0, 0, 4)], "m_IndexBuffer": list(struct.pack(e + "6H", 0, 1, 2, 2, 3, 0)),
          "m_VertexData": {"m_VertexCount": 4, "m_Channels": _channels({0: (0, 0, 0, 3), 4: (1, 0, 0, 2)}), "m_DataSize": data},
          "textureRect": {"x": 0.0, "y": 0.0, "width": 2.0, "height": 2.0}, "textureRectOffset": {"x": 0.0, "y": 0.0},
          "atlasRectOffset": {"x": -1.0, "y": -1.0}, "settingsRaw": 64 | (4 << 2) | 1, "uvTransform": dict(zip("xyzw", (100.0, 1.0, 100.0, 1.0))),
          "downscaleMultiplier": 1.0}
    v = {"m_Name": "icon", "m_Rect": {"x": 0.0, "y": 0.0, "width": 2.0, "height": 2.0}, "m_Offset": {"x": 0.0, "y": 0.0},
         "m_Border": dict(zip("xyzw", (1.0, 0.0, 1.0, 0.0))), "m_PixelsToUnits": 2.0, "m_Pivot": {"x": 0.5, "y": 0.25},
         "m_Extrude": 1, "m_IsPolygon": False, "m_RD": rd,
         "m_PhysicsShape": [[{"x": -0.5, "y": -0.5}, {"x": 0.5, "y": -0.5}, {"x": 0.0, "y": 0.5}]]}
    w = W(e); ser(SPRITE_TREE, v, w)
    return bytes(w.b)


def mesh_file():
    e = "<"
    objs = [(1, 0, mesh_mixed(e)), (2, 0, mesh_strip(e)), (3, 0, mesh_packed(e)), (4, 1, sprite_icon(e, 5)),
            (5, 2, tex_obj(e, "icon_tex", 2, 2, 4, bytes(range(16))))]
    return serialized(22, e, [(43, MESH_TREE), (213, SPRITE_TREE), (28, TEX_TREE)], objs, uver="2020.3.1f1")


# ---------------------------------------------------------------- sprites cropped from textures / SpriteAtlas
GUID_NODE = N("GUID", "first", -1, 0, [N("unsigned int", f"data[{i}]", 4) for i in range(4)])
RDKEY = N("pair", "m_RenderDataKey", -1, 0, [GUID_NODE, N("SInt64", "second", 8)])
SPRITE_TREE2 = N("Sprite", "Base", -1, 0, SPRITE_TREE[5][:8] + [
    RDKEY, V("m_AtlasTags", S("data")), PPTR("m_SpriteAtlas", "SpriteAtlas")] + SPRITE_TREE[5][8:])
ATLAS_DATA = N("SpriteAtlasData", "second", -1, 0, [
    PPTR("texture", "Texture2D"), PPTR("alphaTexture", "Texture2D"),
    N("Rectf", "textureRect", -1, 0, [N("float", k, 4) for k in ("x", "y", "width", "height")]),
    _vec("textureRectOffset", 2), _vec("atlasRectOffset", 2), _vec("uvTransform", 4), N("float", "downscaleMultiplier", 4),
    N("unsigned int", "settingsRaw", 4)])
ATLAS_TREE = N("SpriteAtlas", "Base", -1, 0, [
    S("m_Name"), V("m_PackedSprites", PPTR("data", "Sprite")), V("m_PackedSpriteNamesToIndex", S("data")),
    N("map", "m_RenderDataMap", -1, 0, [N("Array", "Array", -1, 0, [
        N("int", "size", 4), N("pair", "data", -1, 0, [N("pair", "first", -1, 0, [GUID_NODE, N("SInt64", "second", 8)]),
                                                         ATLAS_DATA])], arr=1)]),
    S("m_Tag"), N("bool", "m_IsVariant", 1, AL)])
SHEET = bytes(c for y in range(8) for x in range(8) for c in (x * 30 + 1, y * 30 + 1, 77, 255))   # bottom-up rows
SPRITE_SPECS = (  # name, textureRect (x, y, w, h), settingsRaw, atlas key / tags, texture pid, alpha pid
    ("plain", (1, 2, 3, 2), 2 | 64, None, 1, 0),
    ("flip_h", (0, 0, 3, 2), 1 | 2 | (1 << 2) | 64, None, 1, 0),
    ("flip_v", (0, 0, 3, 2), 1 | 2 | (2 << 2) | 64, None, 1, 0),
    ("rot180", (0, 0, 3, 2), 1 | 2 | (3 << 2) | 64, None, 1, 0),
    ("rot90", (4, 4, 2, 3), 1 | 2 | (4 << 2) | 64, None, 1, 0),
    ("fractional", (0.6, 1.4, 2.5, 2.2), 2 | 64, None, 1, 0),
    ("split_alpha", (2, 2, 4, 4), 2 | 64, None, 1, 2),
    ("tight", (0, 4, 4, 4), 1, None, 1, 0),
    ("atlased", (0, 0, 0, 0), 2 | 64, ("ptr", (1, 2, 3, 4)), 0, 0),
    ("by_tag", (0, 0, 0, 0), 2 | 64, ("tag", (5, 6, 7, 8)), 0, 0),
    ("external", (0, 0, 2, 2), 2 | 64, None, ("ext", 7), 0),
)
ATLAS_RECTS = {(1, 2, 3, 4): (5, 0, 3, 3), (5, 6, 7, 8): (2, 5, 2, 2)}


def _rect(r):
    return dict(zip(("x", "y", "width", "height"), map(float, r)))


def sprite_obj(e, name, rect, settings, atlas, tex, alpha):
    """Sprite (SPRITE_TREE2): 4-vertex quad (tight: one triangle) whose UVs cover ``rect`` of the 8x8 sheet."""
    x, y, w_, h_ = rect
    if name == "tight":
        uv = [(x / 8, y / 8), ((x + w_) / 8, y / 8), (x / 8, (y + h_) / 8)]
        idx = (0, 1, 2)
    else:
        uv = [(x / 8, y / 8), ((x + w_) / 8, y / 8), ((x + w_) / 8, (y + h_) / 8), (x / 8, (y + h_) / 8)]
        idx = (0, 1, 2, 2, 3, 0)
    pos = [((u * 8 - x) / 2, (v * 8 - y) / 2, 0.0) for u, v in uv]
    s0 = b"".join(struct.pack(e + "3f", *p) for p in pos)
    data = s0 + bytes((-len(s0)) % 16) + b"".join(struct.pack(e + "2f", *t) for t in uv)
    fid, pid = (tex[1], 1) if isinstance(tex, tuple) else (0, tex)
    rd = {"texture": {"m_FileID": fid, "m_PathID": pid}, "alphaTexture": {"m_FileID": 0, "m_PathID": alpha},
          "m_SubMeshes": [_sub(0, len(idx), 0, 0, 0, len(uv))], "m_IndexBuffer": list(struct.pack(e + f"{len(idx)}H", *idx)),
          "m_VertexData": {"m_VertexCount": len(uv), "m_Channels": _channels({0: (0, 0, 0, 3), 4: (1, 0, 0, 2)}), "m_DataSize": data},
          "textureRect": _rect(rect), "textureRectOffset": {"x": 0.0, "y": 0.0}, "atlasRectOffset": {"x": -1.0, "y": -1.0},
          "settingsRaw": settings, "uvTransform": dict(zip("xyzw", (2.0, 0.0, 2.0, 0.0))), "downscaleMultiplier": 1.0}
    key = atlas[1] if atlas else (0, 0, 0, 0)
    v = {"m_Name": name, "m_Rect": _rect((0, 0, w_, h_)), "m_Offset": {"x": 0.0, "y": 0.0},
         "m_Border": dict(zip("xyzw", (0.0,) * 4)), "m_PixelsToUnits": 2.0, "m_Pivot": {"x": 0.5, "y": 0.5},
         "m_Extrude": 1, "m_IsPolygon": False,
         "m_RenderDataKey": [{f"data[{i}]": key[i] for i in range(4)}, 21300000 if atlas else 0],
         "m_AtlasTags": ["sheet_atlas"] if atlas and atlas[0] == "tag" else [],
         "m_SpriteAtlas": {"m_FileID": 0, "m_PathID": 3 if atlas and atlas[0] == "ptr" else 0},
         "m_RD": rd, "m_PhysicsShape": []}
    w = W(e); ser(SPRITE_TREE2, v, w)
    return bytes(w.b)


def atlas_obj(e, sprite_pids):
    data = []
    for key, r in ATLAS_RECTS.items():
        data.append([[{f"data[{i}]": key[i] for i in range(4)}, 21300000],
                     {"texture": {"m_FileID": 0, "m_PathID": 1}, "alphaTexture": {"m_FileID": 0, "m_PathID": 0},
                      "textureRect": _rect(r), "textureRectOffset": {"x": 0.0, "y": 0.0}, "atlasRectOffset": {"x": 0.0, "y": 0.0},
                      "uvTransform": dict(zip("xyzw", (2.0, 0.0, 2.0, 0.0))), "downscaleMultiplier": 1.0, "settingsRaw": 3 | 64}])
    v = {"m_Name": "sheet_atlas", "m_PackedSprites": [{"m_FileID": 0, "m_PathID": p} for p in sprite_pids],
         "m_PackedSpriteNamesToIndex": ["atlased", "by_tag"], "m_RenderDataMap": data, "m_Tag": "sheet_atlas", "m_IsVariant": False}
    w = W(e); ser(ATLAS_TREE, v, w)
    return bytes(w.b)


def sprite_crop_file():
    e = "<"
    objs = [(1, 0, tex_obj(e, "sheet", 8, 8, 4, SHEET)), (2, 0, tex_obj(e, "alpha_tex", 8, 8, 63, bytes(range(0, 256, 4))))]
    pids = {}
    for i, (name, rect, st, atlas, tex, alpha) in enumerate(SPRITE_SPECS):
        pids[name] = 10 + i
        objs.append((10 + i, 1, sprite_obj(e, name, rect, st, atlas, tex, alpha)))
    objs.append((3, 2, atlas_obj(e, [pids["atlased"], pids["by_tag"]])))
    objs.sort()
    return serialized(22, e, [(28, TEX_TREE), (213, SPRITE_TREE2), (687078895, ATLAS_TREE)], objs, uver="2020.3.1f1",
                      externals=("other.assets",))


# ---------------------------------------------------------------- skinned mesh (Unity 2018.4: m_Skin, bind poses, blend shapes)
V3 = {n: _vec(n) for n in ("vertex", "normal", "tangent")}
SHAPES_NODE = N("BlendShapeData", "m_Shapes", -1, 0, [
    V("vertices", N("BlendShapeVertex", "data", 40, 0, [_vec("vertex"), _vec("normal"), _vec("tangent"), N("unsigned int", "index", 4)])),
    V("shapes", N("MeshBlendShape", "data", 12, 0, [N("unsigned int", "firstVertex", 4), N("unsigned int", "vertexCount", 4),
                                                    N("bool", "hasNormals", 1), N("bool", "hasTangents", 1, AL)])),
    V("channels", N("MeshBlendShapeChannel", "data", -1, 0, [S("name"), N("unsigned int", "nameHash", 4),
                                                              N("int", "frameIndex", 4), N("int", "frameCount", 4)])),
    V("fullWeights", N("float", "data", 4))])
BONEWEIGHTS = N("BoneWeights4", "data", 32, 0, [N("float", f"weight[{i}]", 4) for i in range(4)]
                + [N("int", f"boneIndex[{i}]", 4) for i in range(4)])
_mt = MESH_TREE[5]
MESH_TREE_2018 = N("Mesh", "Base", -1, 0, [_mt[0], _mt[1], SHAPES_NODE, _mt[2], V("m_BoneNameHashes", N("unsigned int", "data", 4)),
                                           N("unsigned int", "m_RootBoneNameHash", 4)] + _mt[3:9]
                   + [V("m_Skin", BONEWEIGHTS)] + _mt[9:])
AVATAR_TREE = N("Avatar", "Base", -1, 0, [S("m_Name"), N("unsigned int", "m_AvatarSize", 4), N("map", "m_TOS", -1, 0, [
    N("Array", "Array", -1, 0, [N("int", "size", 4), N("pair", "data", -1, 0, [N("unsigned int", "first", 4), S("second")])], arr=1)])])
BONE_PATHS = ("root", "root/arm", "root/arm/hand")


def _mat(tx=0.0, ty=0.0, tz=0.0):
    m = {f"e{r}{c}": float(r == c) for r in range(4) for c in range(4)}
    m.update(e03=tx, e13=ty, e23=tz)
    return m


def skinned_mesh(e):
    import zlib
    pos = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)]
    uv = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    s0 = b"".join(struct.pack(e + "3f", *p) for p in pos)
    data = s0 + bytes((-len(s0)) % 16) + b"".join(struct.pack(e + "2f", *t) for t in uv)
    skin = [((1.0, 0.0, 0.0, 0.0), (0, 0, 0, 0)), ((0.5, 0.5, 0.0, 0.0), (0, 1, 0, 0)),
            ((0.25, 0.25, 0.5, 0.0), (0, 1, 2, 0)), ((0.0, 0.0, 0.0, 1.0), (0, 0, 0, 2))]
    shapes = {"vertices": [{"vertex": dict(zip("xyz", (0.0, 0.25, 0.0))), "normal": dict(zip("xyz", (0.0, 0.0, 0.0))),
                            "tangent": dict(zip("xyz", (0.0, 0.0, 0.0))), "index": 2},
                           {"vertex": dict(zip("xyz", (0.0, 0.5, 0.0))), "normal": dict(zip("xyz", (0.0, 0.0, 0.0))),
                            "tangent": dict(zip("xyz", (0.0, 0.0, 0.0))), "index": 2},
                           {"vertex": dict(zip("xyz", (-0.5, 0.0, 0.0))), "normal": dict(zip("xyz", (0.0, 0.0, 1.0))),
                            "tangent": dict(zip("xyz", (0.0, 0.0, 0.0))), "index": 3}],
              "shapes": [{"firstVertex": 0, "vertexCount": 1, "hasNormals": False, "hasTangents": False},
                         {"firstVertex": 1, "vertexCount": 1, "hasNormals": False, "hasTangents": False},
                         {"firstVertex": 2, "vertexCount": 1, "hasNormals": True, "hasTangents": False}],
              "channels": [{"name": "blendShape.smile", "nameHash": zlib.crc32(b"blendShape.smile"), "frameIndex": 0, "frameCount": 2},
                           {"name": "blendShape.squash", "nameHash": zlib.crc32(b"blendShape.squash"), "frameIndex": 2, "frameCount": 1}],
              "fullWeights": [50.0, 100.0, 100.0]}
    v = {"m_Name": "skinned", "m_SubMeshes": [_sub(0, 6, 0, 0, 0, 4)], "m_Shapes": shapes,
         "m_BindPose": [_mat(), _mat(-1.0), _mat(-1.0, -1.0)], "m_BoneNameHashes": [zlib.crc32(p.encode()) for p in BONE_PATHS],
         "m_RootBoneNameHash": zlib.crc32(b"root"), "m_MeshCompression": 0, "m_IsReadable": True,
         "m_KeepVertices": False, "m_KeepIndices": False, "m_IndexFormat": 0, "m_IndexBuffer": list(struct.pack(e + "6H", 0, 1, 2, 2, 3, 0)),
         "m_Skin": [{**{f"weight[{i}]": w[i] for i in range(4)}, **{f"boneIndex[{i}]": b[i] for i in range(4)}} for w, b in skin],
         "m_VertexData": {"m_VertexCount": 4, "m_Channels": _channels({0: (0, 0, 0, 3), 4: (1, 0, 0, 2)}), "m_DataSize": data},
         "m_CompressedMesh": _empty_cm(), "m_LocalAABB": _box((0.5, 0.5, 0), (0.5, 0.5, 0)), "m_MeshUsageFlags": 0,
         "m_StreamData": {"offset": 0, "size": 0, "path": ""}}
    w = W(e); ser(MESH_TREE_2018, v, w)
    return bytes(w.b)


def avatar_obj(e):
    import zlib
    v = {"m_Name": "rig", "m_AvatarSize": 0, "m_TOS": [[0, ""]] + [[zlib.crc32(p.encode()), p] for p in BONE_PATHS]}
    w = W(e); ser(AVATAR_TREE, v, w)
    return bytes(w.b)


def skinned_file():
    e = "<"
    return serialized(17, e, [(43, MESH_TREE_2018), (90, AVATAR_TREE)], [(1, 0, skinned_mesh(e)), (2, 1, avatar_obj(e))],
                      uver="2018.4.36f1")


FILES = {"pcm16.fsb": fsb5_pcm16, "tt_v22.assets": v22, "tt_v22.assets.resS": resS, "tt_v22.resource": resource, "tt_bundle.unity3d": bundle,
         "notree_v17.assets": notree, "tt_v15_be.assets": v15_be, "tt_compressed_tex.assets": compressed_tex, "tt_crunch_legacy.assets": crunch_legacy,
         "tt_mesh.assets": mesh_file, "tt_mobile_tex.assets": mobile_tex, "tt_sprite_crop.assets": sprite_crop_file,
         "tt_skinned_mesh.assets": skinned_file}


def main():
    os.makedirs(OUT, exist_ok=True)
    for n, f in FILES.items():
        with open(os.path.join(OUT, n), "wb") as fh:
            fh.write(f())
    print("wrote", len(FILES), "files to", OUT)


if __name__ == "__main__":
    main()
