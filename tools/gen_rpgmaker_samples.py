#!/usr/bin/env python3
"""Generate RPG Maker samples (dev tool; deterministic) -> tests/samples/rpgmaker/

* Actors.rvdata2   Marshal 4.8: [nil, RPG::Actor x2] (UTF-8 names via E ivar, shared @features array -> object
                   link, symbols + symlinks, Float, Bignum +/-, negative/multi-byte fixnums, Hash with default)
* Map001.rvdata2   RPG::Map with Table @data (3-D int16), @events Hash{1=>RPG::Event}, RPG::BGM, Tone, Color, Rect,
                   unknown _dump class kept raw, Struct, regexp, class ref, user class (C), extended (e), marshal_load (U)
* Scripts.rvdata2  [[id, title, zlib(source)]] x2 (binary strings)
* Game.rgss3a      v3 archive: Data/Actors.rvdata2, Data/Scripts.rvdata2, Graphics/Pictures/dot.png
* Game.rgssad      v1 archive (XP): Data/Actors.rxdata, Data/readme.txt ; Game.rgss2a same layout (VX)
* mvgame/          MV project: data/System.json (encryptionKey), img/pictures/hero.rpgmvp, audio/se/beep.rpgmvo,
                   img/faces/face.png_ (MZ naming)
* nokey.rpgmvo     encrypted OGG without System.json (kept raw) ; lonely.rpgmvp PNG recovered without a key
"""
import json
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "rpgmaker")


class Sym(str):
    pass


class Obj:
    def __init__(self, cls, **iv):
        self.cls, self.iv = cls, iv


class UDump:
    def __init__(self, cls, data):
        self.cls, self.data = cls, data


class Raw:  # pre-encoded marshal fragment (exotic types); n = object-table entries it creates
    def __init__(self, b, n=0):
        self.b, self.n = b, n


class BinStr(bytes):
    pass


class M:
    def __init__(self):
        self.out = bytearray(b"\x04\x08")
        self.syms = {}
        self.objs = {}
        self.n = 0

    def long(self, v):
        o = self.out
        if v == 0:
            o.append(0)
        elif 0 < v < 123:
            o.append(v + 5)
        elif -124 < v < 0:
            o.append((v - 5) & 0xFF)
        else:
            for n in range(1, 5):
                if (v >= 0 and v < 1 << (8 * n)) or (v < 0 and v >= -(1 << (8 * n))):
                    o.append(n if v >= 0 else 256 - n)
                    o += (v & ((1 << 8 * n) - 1)).to_bytes(n, "little")
                    return
            raise ValueError(v)

    def sym(self, s):
        if s in self.syms:
            self.out += b";"
            self.long(self.syms[s])
        else:
            self.syms[s] = len(self.syms)
            self.out += b":"
            b = s.encode()
            self.long(len(b))
            self.out += b

    def entry(self, v):
        self.objs[id(v)] = self.n
        self.n += 1

    def w(self, v):
        o = self.out
        if v is None:
            o += b"0"
        elif v is True:
            o += b"T"
        elif v is False:
            o += b"F"
        elif isinstance(v, Sym):
            self.sym(v)
        elif isinstance(v, int):
            if -(1 << 30) <= v < (1 << 30):
                o += b"i"
                self.long(v)
            else:
                self.n += 1
                o += b"l" + (b"-" if v < 0 else b"+")
                a = abs(v)
                nb = (a.bit_length() + 15) // 16
                self.long(nb)
                o += a.to_bytes(nb * 2, "little")
        elif isinstance(v, Raw):
            o += v.b
            self.n += v.n
        elif id(v) in self.objs and not isinstance(v, (str, float)):
            o += b"@"
            self.long(self.objs[id(v)])
        elif isinstance(v, float):
            self.n += 1
            o += b"f"
            s = repr(v).encode()
            self.long(len(s))
            o += s
        elif isinstance(v, BinStr):
            self.n += 1
            o += b'"'
            self.long(len(v))
            o += v
        elif isinstance(v, str):
            self.n += 1
            b = v.encode()
            o += b'I"'
            self.long(len(b))
            o += b
            self.long(1)
            self.sym("E")
            o += b"T"
        elif isinstance(v, list):
            self.entry(v)
            o += b"["
            self.long(len(v))
            for x in v:
                self.w(x)
        elif isinstance(v, dict):
            self.entry(v)
            dflt = v.pop("__default__", None) if "__default__" in v else None
            o += b"}" if dflt is not None else b"{"
            self.long(len(v))
            for k, x in v.items():
                self.w(k)
                self.w(x)
            if dflt is not None:
                self.w(dflt)
        elif isinstance(v, Obj):
            self.entry(v)
            o += b"o"
            self.sym(v.cls)
            self.long(len(v.iv))
            for k, x in v.iv.items():
                self.sym("@" + k)
                self.w(x)
        elif isinstance(v, UDump):
            o += b"u"
            self.sym(v.cls)
            self.long(len(v.data))
            o += v.data
            self.n += 1
        else:
            raise TypeError(type(v))


def dump(v):
    m = M()
    m.w(v)
    return bytes(m.out)


def table(x, y, z, vals):
    dim = 1 + (y > 1) + (z > 1)
    return UDump("Table", struct.pack("<5i", dim, x, y, z, x * y * z) + struct.pack(f"<{len(vals)}h", *vals))


def actors(compat=False):
    feats = [Obj("RPG::BaseItem::Feature", code=23, data_id=0, value=1.0)]
    a1 = Obj("RPG::Actor", id=1, name="Эрик", nickname="", class_id=1, initial_level=1, max_level=99,
             features=feats, note="hero\nline2", equips=[1, 1, 2, 3, 0], exp=123456789012, debt=-987654321098,
             small=-3, big=300, neg=-129, flags={Sym("fast"): True, 2: None} if compat else {Sym("fast"): True, 2: None, "__default__": 0})
    a2 = Obj("RPG::Actor", id=2, name="Natalie", nickname="Nat", class_id=Sym("fast"), initial_level=5, max_level=99,
             features=feats, note="", equips=[], exp=0.5, debt=float("inf"), small=0, big=1 << 40, neg=-(1 << 31), flags={})
    return dump([None, a1, a2])


def map001(compat=False):
    m = M()
    ev = Obj("RPG::Event", id=1, name="EV001", x=3, y=4, pages=[])
    mp = Obj("RPG::Map", display_name="Town", tileset_id=1, width=3, height=2,
             data=table(3, 2, 2, list(range(-6, 6))), events={1: ev},
             bgm=Obj("RPG::BGM", name="Town1", volume=100, pitch=100),
             tone=UDump("Tone", struct.pack("<4d", -34.0, 0.0, 68.0, 170.0)),
             color=UDump("Color", struct.pack("<4d", 255.0, 128.0, 0.0, 255.0)),
             rect=UDump("Rect", struct.pack("<4i", 0, 0, 32, 48)), mystery=UDump("Mystery", b"\x01\x02\x03"),
             exotic=Raw(b"[\x0b" + b"S:\x0aPoint\x07:\x06xi\x06:\x06yi\x07" + b"/\x08ab+\x01" + b"c\x0dRPG::Map" + b"C:\x0aMyStr\"\x06z"
                        + b"e:\x09Kind[\x00" + b"U:\x08Vec[\x07i\x06i\x07", 8),
             again=None)
    if compat:  # rubymarshal (cross-check) lacks Struct/regexp/class refs/user class
        del mp.iv["exotic"]
    mp.iv["again"] = ev  # link to an already-written object
    m.w(mp)
    return bytes(m.out)


SRC1 = b"# Main\nrgss_main { SceneManager.run }\n"
SRC2 = "# Window_Base\nclass Window_Base < Window\n  def initialize; super; end # ünïcode\nend\n".encode()


def scripts():
    return dump([[12345678, "Window_Base", BinStr(zlib.compress(SRC2))], [87654321, "Main", BinStr(zlib.compress(SRC1))]])


def _adv(k):
    return (k * 7 + 3) & 0xFFFFFFFF


def _xor_stream(data, key):
    out = bytearray()
    for i in range(0, len(data), 4):
        kb = struct.pack("<I", key)
        out += bytes(a ^ b for a, b in zip(data[i:i + 4], kb))
        key = _adv(key)
    return bytes(out)


def png():
    raw = b"\0\xff\x00\x00\0\x00\xff\x00"
    def ch(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", 1, 2, 8, 0, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw[:2] + raw[4:6])) + ch(b"IEND", b"")


def rgssad_v1(files, ver=1):
    out = bytearray(b"RGSSAD\0" + bytes([ver]))
    key = 0xDEADCAFE
    for name, body in files:
        nb = name.encode()
        out += struct.pack("<I", len(nb) ^ key)
        key = _adv(key)
        for b in nb:
            out.append(b ^ (key & 0xFF))
            key = _adv(key)
        out += struct.pack("<I", len(body) ^ key)
        key = _adv(key)
        out += _xor_stream(body, key)
    return bytes(out)


def rgss3a(files):
    raw_key = 0x12345678
    key = (raw_key * 9 + 3) & 0xFFFFFFFF
    kb = struct.pack("<I", key)
    table_len = 12 + sum(16 + len(n.encode()) for n, _ in files) + 16
    out = bytearray(b"RGSSAD\0\x03" + struct.pack("<I", raw_key))
    pos = table_len
    datas = bytearray()
    for i, (name, body) in enumerate(files):
        nb = name.encode()
        fkey = (0x1000 + i * 77) & 0xFFFFFFFF
        out += struct.pack("<4I", pos ^ key, len(body) ^ key, fkey ^ key, len(nb) ^ key)
        out += bytes(b ^ kb[j % 4] for j, b in enumerate(nb))
        datas += _xor_stream(body, fkey)
        pos += len(body)
    out += struct.pack("<I", 0 ^ key) + bytes(12)
    assert len(out) == table_len, (len(out), table_len)
    return bytes(out + datas)


MV_KEY = bytes.fromhex("d41d8cd98f00b204e9800998ecf8427e")
OGG = b"OggS\x00\x02" + bytes(8) + b"\x01\x02\x03\x04" + bytes(4) + b"\x00\x00\x00\x00\x01\x1e\x01vorbis" + bytes(30)


def mv(body, key=MV_KEY):
    return b"RPGMV\0\0\0\0\x03\x01\0\0\0\0\0" + bytes(a ^ b for a, b in zip(body[:16], key)) + body[16:]


def files():
    act = actors()
    return {
        "Actors.rvdata2": act, "Map001.rvdata2": map001(), "Scripts.rvdata2": scripts(),
        "Game.rgss3a": rgss3a([("Data\\Actors.rvdata2", act), ("Data\\Scripts.rvdata2", scripts()), ("Graphics\\Pictures\\dot.png", png())]),
        "Game.rgssad": rgssad_v1([("Data\\Actors.rxdata", act), ("Data\\readme.txt", b"XP archive member\n")]),
        "Game.rgss2a": rgssad_v1([("Data\\Actors.rvdata", act), ("Data\\readme.txt", b"VX archive member\n")]),
        "mvgame/data/System.json": json.dumps({"gameTitle": "MV Test", "hasEncryptedImages": True,
                                               "hasEncryptedAudio": True, "encryptionKey": MV_KEY.hex()}).encode(),
        "mvgame/img/pictures/hero.rpgmvp": mv(png()), "mvgame/audio/se/beep.rpgmvo": mv(OGG),
        "mvgame/img/faces/face.png_": mv(png()),
        "nokey.rpgmvo": mv(OGG, bytes(range(16))), "lonely.rpgmvp": mv(png(), bytes(range(100, 116))),
    }


def main():
    for n, b in files().items():
        p = os.path.join(OUT, n)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(b)
    print("wrote", len(files()), "files")


if __name__ == "__main__":
    main()
