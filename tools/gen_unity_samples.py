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
  per format (DXT1/DXT5/BC4/BC5/BC7/ETC/ETC2/EAC 8x8) for the texture2ddecoder cross-check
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
    return out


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


FILES = {"pcm16.fsb": fsb5_pcm16, "tt_v22.assets": v22, "tt_v22.assets.resS": resS, "tt_v22.resource": resource, "tt_bundle.unity3d": bundle,
         "notree_v17.assets": notree, "tt_v15_be.assets": v15_be, "tt_compressed_tex.assets": compressed_tex}


def main():
    os.makedirs(OUT, exist_ok=True)
    for n, f in FILES.items():
        with open(os.path.join(OUT, n), "wb") as fh:
            fh.write(f())
    print("wrote", len(FILES), "files to", OUT)


if __name__ == "__main__":
    main()
