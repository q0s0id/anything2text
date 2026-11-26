"""RPG Maker (stdlib only).

* ``rgssad``: encrypted archives — XP ``.rgssad`` / VX ``.rgss2a`` (``RGSSAD\\0`` v1, 0xDEADCAFE key stream
  advanced ``key = key*7+3``) and VX Ace ``.rgss3a`` (v3, per-file keys, ``key*9+3`` header key); every member
  decrypted -> child report (Data/*.rvdata2 then decode as Ruby Marshal).
* ``ruby_marshal``: Ruby Marshal 4.8 (``.rxdata`` / ``.rvdata`` / ``.rvdata2``): nil/bools/fixnums/bignums/floats,
  strings with encoding ivars, symbols + symlinks, object links (kept as ``{"$link": n}`` references, no copies),
  arrays, hashes (+default), objects with ivars, structs, user classes, extended modules, regexps, classes/modules,
  ``_dump`` user types — Table (dims + int16 data), Color, Tone, Rect decoded, others kept raw — and ``marshal_load``
  types.  Scripts.r*data* script bodies (zlib) are inflated and emitted as Ruby source children.
* ``rpgmv_encrypted``: MV/MZ ``.rpgmvp/.rpgmvo/.rpgmvm/.png_/.ogg_/.m4a_`` — 16-byte ``RPGMV`` header, first 16
  bytes XOR'ed with ``encryptionKey`` from a nearby ``System.json``; PNGs are recovered without the key from the known
  PNG signature + IHDR header (the recovered key is reported); otherwise the payload is kept raw with a note.
"""
from __future__ import annotations

import json
import os
import struct

from .. import budget
from ..core import Blob, Report, partial_convert as _partial
from ..markdown import esc
from ..registry import register
from .containers import convert_child

MAX_MEMBERS = 200_000
MAX_DEPTH = 300
MAX_VALUES = 5_000_000


def _keystream_xor(data, key, step=lambda k: (k * 7 + 3) & 0xFFFFFFFF):
    """XOR data with the 32-bit LE key stream (key advanced once per 4 bytes)."""
    n = (len(data) + 3) // 4
    ks = []
    app = ks.append
    for _ in range(n):
        app(key)
        key = (key * 7 + 3) & 0xFFFFFFFF
    stream = struct.pack(f"<{n}I", *ks)[:len(data)]
    x = int.from_bytes(data, "little") ^ int.from_bytes(stream, "little")
    return x.to_bytes(len(data), "little")


def _adv(k):
    return (k * 7 + 3) & 0xFFFFFFFF


def parse_rgssad(data):
    if data[:7] != b"RGSSAD\0":
        raise ValueError("not an RGSSAD archive")
    ver = data[7]
    entries = []
    if ver == 1:
        key, pos = 0xDEADCAFE, 8
        while pos + 4 <= len(data) and len(entries) < MAX_MEMBERS:
            start = pos
            nlen = struct.unpack_from("<I", data, pos)[0] ^ key
            key = _adv(key)
            pos += 4
            if nlen > 4096 or pos + nlen + 4 > len(data):
                raise ValueError(f"implausible name length {nlen} at {start}")
            nb = bytearray()
            for b in data[pos:pos + nlen]:
                nb.append(b ^ (key & 0xFF))
                key = _adv(key)
            pos += nlen
            size = struct.unpack_from("<I", data, pos)[0] ^ key
            key = _adv(key)
            pos += 4
            entries.append({"name": nb.decode("utf-8", "replace"), "entry_offset": start, "offset": pos, "size": size,
                            "key": key})
            pos += size
            if pos > len(data):
                entries[-1]["error"] = "member extends past end of archive"
                break
        return {"version": 1, "entries": entries, "end": min(pos, len(data))}
    if ver == 3:
        raw_key = struct.unpack_from("<I", data, 8)[0]
        key = (raw_key * 9 + 3) & 0xFFFFFFFF
        pos = 12
        kb = struct.pack("<I", key)
        while pos + 16 <= len(data) and len(entries) < MAX_MEMBERS:
            off, size, fkey, nlen = (v ^ key for v in struct.unpack_from("<4I", data, pos))
            if off == 0:  # terminator entry (16 bytes, offset field XORs to 0)
                pos += 16
                break
            if nlen > 4096:
                raise ValueError(f"implausible name length {nlen} at {pos}")
            nm = bytes(b ^ kb[i % 4] for i, b in enumerate(data[pos + 16:pos + 16 + nlen]))
            entries.append({"name": nm.decode("utf-8", "replace"), "entry_offset": pos, "offset": off, "size": size, "key": fkey})
            pos += 16 + nlen
        return {"version": 3, "header_key": raw_key, "key": key, "entries": entries, "table_end": pos}
    raise ValueError(f"unsupported RGSSAD version {ver}")


@register
class RgssadConverter:
    id = "rgssad"
    name = "RPG Maker encrypted archive (RGSSAD)"
    extensions = (".rgssad", ".rgss2a", ".rgss3a")
    description = "XP/VX (v1) and VX Ace (v3) archives: entry table + every member decrypted as a child report."

    def sniff(self, head, path):
        return 0.97 if head[:7] == b"RGSSAD\0" and head[7:8] in (b"\x01", b"\x03") else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        a = parse_rgssad(data)
        rows = []
        covered = []
        for e in a["entries"]:
            o, n = e["offset"], e["size"]
            row = {k: e[k] for k in ("name", "offset", "size")}
            row["key"] = f"0x{e['key']:08x}"
            if o + n > len(data):
                row["error"] = "outside the archive"
                rows.append(row)
                continue
            covered.append((o, o + n))
            body = _keystream_xor(data[o:o + n], e["key"])
            ch = convert_child(body, f"{path}!/{e['name'].replace(chr(92), '/')}", opts)
            row["child"], row["detected"] = len(rep.children), ch.format_id
            rep.children.append(ch)
            rows.append(row)
        if a["version"] == 3:
            covered.append((0, a["table_end"]))
        else:
            covered.append((0, 8))
            for e in a["entries"]:
                covered.append((e["entry_offset"], e["offset"]))
        covered.sort()
        pos = 0
        for s, t in covered:
            if s > pos:
                rep.unparsed.append(Blob(data[pos:s], pos, "bytes not referenced by the entry table"))
            pos = max(pos, t)
        if pos < len(data):
            rep.unparsed.append(Blob(data[pos:], pos, "trailing bytes"))
        hdr = {"version": a["version"]}
        if a["version"] == 3:
            hdr.update(header_key=f"0x{a['header_key']:08x}", key=f"0x{a['key']:08x}")
        rep.data = {"header": hdr, "members": rows}
        rep.summary = {"version": a["version"], "members": len(rows), "detected": sorted({r.get("detected", "?") for r in rows})}
        cols = ["name", "offset", "size", "key", "detected"]
        rep.markdown_sections.append(("Members", "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n" + "\n".join(
            "| " + " | ".join(esc(str(r.get(c, ""))) for c in cols) + " |" for r in rows[:2000])))


# ---------------------------------------------------------------------------------- Ruby Marshal
class MarshalReader:
    def __init__(self, data, pos=0):
        self.d, self.p = data, pos
        self.syms = []
        self.objs = []
        self.count = 0
        self.scripts = []

    def byte(self):
        if self.p >= len(self.d):
            raise ValueError("unexpected end of Marshal data")
        b = self.d[self.p]
        self.p += 1
        return b

    def take(self, n):
        if n < 0 or self.p + n > len(self.d):
            raise ValueError(f"Marshal: {n} bytes at {self.p} past end")
        b = self.d[self.p:self.p + n]
        self.p += n
        return b

    def long(self):
        c = self.byte()
        if c >= 128:
            c -= 256
        if c == 0:
            return 0
        if 5 <= c:
            return c - 5
        if c <= -5:
            return c + 5
        if c > 0:
            return int.from_bytes(self.take(c), "little")
        n = -c
        return int.from_bytes(self.take(n), "little") - (1 << (8 * n))

    def bytes_(self):
        return self.take(self.long())

    def sym(self):
        t = self.byte()
        if t == 0x3A:  # ':'
            s = self.bytes_().decode("utf-8", "replace")
            self.syms.append(s)
            return s
        if t == 0x3B:  # ';'
            i = self.long()
            if not 0 <= i < len(self.syms):
                raise ValueError(f"bad symlink {i}")
            return self.syms[i]
        if t == 0x49:  # 'I' symbol with encoding
            s = self.sym()
            for _ in range(self.long()):
                self.sym()
                self.read()
            return s
        raise ValueError(f"expected symbol, got {chr(t)!r} at {self.p - 1}")

    def _entry(self, v):
        self.objs.append(v)
        return len(self.objs) - 1

    def read(self, depth=0):
        self.count += 1
        if depth > MAX_DEPTH or self.count > MAX_VALUES:
            raise ValueError("Marshal nesting/value budget exceeded")
        t = chr(self.byte())
        if t == "0":
            return None
        if t == "T":
            return True
        if t == "F":
            return False
        if t == "i":
            return self.long()
        if t in ":;":
            self.p -= 1
            return {"$sym": self.sym()}
        if t == "@":
            i = self.long()
            if not 0 <= i < len(self.objs):
                raise ValueError(f"bad object link {i}")
            tgt = self.objs[i]
            if isinstance(tgt, (float, int)) and not isinstance(tgt, bool):
                return tgt  # immutable Float/Bignum: the value itself (no identity worth keeping)
            ref = {"$link": i}
            if isinstance(tgt, str):
                ref["$value"] = tgt  # same String object again: identity kept, text inlined for readers
            elif isinstance(tgt, dict) and "$class" in tgt:
                ref["$class"] = tgt["$class"]
            return ref
        if t == "I":
            if self.p < len(self.d) and self.d[self.p] == 0x22:  # I" : string with encoding ivars
                self.p += 1
                b = self.bytes_()
                idx = self._entry({"$raw_string": b})
                ivars = {}
                for _ in range(self.long()):
                    k = self.sym()
                    ivars[k] = self.read(depth + 1)
                v = self._fin_string({"$raw_string": b}, ivars)
                self.objs[idx] = v
                extra = {k: x for k, x in ivars.items() if k not in ("E", "encoding")}
                return {"$string": v, "$ivars": extra} if extra else v
            v = self.read(depth + 1)
            ivars = {}
            for _ in range(self.long()):
                k = self.sym()
                ivars[k] = self.read(depth + 1)
            if ivars:
                if isinstance(v, dict):
                    v.setdefault("$ivars", {}).update(ivars)
                else:
                    v = {"$value": v, "$ivars": ivars}
            return v
        if t == '"':
            v = self._plain_string(self.bytes_())
            self._entry(v)
            return v
        if t == "[":
            arr = []
            self._entry(arr)
            for _ in range(self.long()):
                arr.append(self.read(depth + 1))
            return arr
        if t in "{}":
            h = {"$hash": []}
            self._entry(h)
            for _ in range(self.long()):
                k = self.read(depth + 1)
                h["$hash"].append([k, self.read(depth + 1)])
            if t == "}":
                h["$default"] = self.read(depth + 1)
            return h
        if t == "f":
            s = self.bytes_().split(b"\0")[0].decode("latin-1")
            v = {"inf": float("inf"), "-inf": float("-inf"), "nan": float("nan")}.get(s)
            v = float(s) if v is None else v
            self._entry(v)
            return v
        if t == "l":
            sign = self.byte()
            n = self.long()
            v = int.from_bytes(self.take(2 * n), "little")
            v = -v if sign == 0x2D else v
            self._entry(v)
            return v
        if t == "o":
            o = {"$class": self.sym()}
            self._entry(o)
            for _ in range(self.long()):
                k = self.sym()
                o[k] = self.read(depth + 1)
            return o
        if t == "S":
            o = {"$class": self.sym(), "$struct": True}
            self._entry(o)
            for _ in range(self.long()):
                k = self.sym()
                o[k] = self.read(depth + 1)
            return o
        if t == "u":
            cls = self.sym()
            b = self.bytes_()
            v = user_dump(cls, b)
            self._entry(v)
            return v
        if t == "U":
            o = {"$class": self.sym(), "$marshal_load": None}
            self._entry(o)
            o["$marshal_load"] = self.read(depth + 1)
            return o
        if t == "e":
            mod = self.sym()
            v = self.read(depth + 1)
            return {"$extended": mod, "$value": v}
        if t == "C":
            cls = self.sym()
            v = self.read(depth + 1)
            return {"$user_class": cls, "$value": v}
        if t == "/":
            b = self.bytes_()
            opt = self.byte()
            v = {"$regexp": b.decode("utf-8", "replace"), "options": opt}
            self._entry(v)
            return v
        if t in "cmM":
            v = {{"c": "$class_ref", "m": "$module_ref", "M": "$old_module_ref"}[t]: self.bytes_().decode("utf-8", "replace")}
            self._entry(v)
            return v
        if t == "d":
            o = {"$class": self.sym(), "$data": None}
            self._entry(o)
            o["$data"] = self.read(depth + 1)
            return o
        raise ValueError(f"unknown Marshal type {t!r} at {self.p - 1}")

    @staticmethod
    def _plain_string(b):
        # strings without ivars are binary (ASCII-8BIT) in Ruby; keep text if ASCII, else bytes
        try:
            s = b.decode("ascii")
            return s
        except UnicodeDecodeError:
            return {"$binary": Blob(b)}

    @staticmethod
    def _fin_string(v, ivars):
        b = v["$raw_string"]
        enc = "utf-8" if ivars.get("E") is True else ("ascii" if ivars.get("E") is False else None)
        if "encoding" in ivars:
            e = ivars["encoding"]
            enc = e if isinstance(e, str) else None
        if enc:
            try:
                return b.decode({"Windows-31J": "cp932", "Shift_JIS": "shift_jis"}.get(enc, enc))
            except (UnicodeDecodeError, LookupError):
                return {"$string": Blob(b), "encoding": enc}
        return MarshalReader._plain_string(b)


def user_dump(cls, b):
    try:
        if cls == "Table" and len(b) >= 20:
            dim, x, y, z, n = struct.unpack_from("<5i", b)
            if 0 <= n and 20 + 2 * n <= len(b):
                vals = list(struct.unpack_from(f"<{n}h", b, 20))
                v = {"$class": "Table", "dim": dim, "xsize": x, "ysize": y, "zsize": z, "size": n}
                if n <= 1_000_000:
                    v["data"] = vals
                else:
                    v["data_raw"] = Blob(b[20:20 + 2 * n])
                if len(b) > 20 + 2 * n:
                    v["trailing"] = Blob(b[20 + 2 * n:])
                return v
        if cls in ("Color", "Tone") and len(b) == 32:
            names = ("red", "green", "blue", "alpha" if cls == "Color" else "gray")
            return {"$class": cls, **dict(zip(names, struct.unpack("<4d", b)))}
        if cls == "Rect" and len(b) == 16:
            return {"$class": cls, **dict(zip(("x", "y", "width", "height"), struct.unpack("<4i", b)))}
    except struct.error:
        pass
    return {"$class": cls, "$dump": Blob(b)}


def marshal_load(data, pos=0):
    if data[pos:pos + 2] != b"\x04\x08":
        raise ValueError("not Ruby Marshal 4.8")
    r = MarshalReader(data, pos + 2)
    v = r.read()
    return v, r


@register
class RubyMarshalConverter:
    id = "ruby_marshal"
    name = "Ruby Marshal 4.8 (RPG Maker .rxdata/.rvdata/.rvdata2)"
    extensions = (".rxdata", ".rvdata", ".rvdata2", ".marshal")
    description = "Full Marshal 4.8 object graph as JSON (links as references, Table/Color/Tone decoded); Scripts bodies as children."

    def sniff(self, head, path):
        if head[:2] != b"\x04\x08" or len(head) < 3:
            return 0.0
        ext = os.path.splitext(path)[1].lower()
        if ext in self.extensions:
            return 0.95
        return 0.3 if chr(head[2]) in "[{o\"Iu" else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        v, r = marshal_load(data)
        rep.data = {"value": v, "objects": len(r.objs), "symbols": len(r.syms)}
        if r.p < len(data):
            rep.unparsed.append(Blob(data[r.p:], r.p, "bytes after the Marshal value"))
        base = os.path.basename(path.replace("\\", "/")).lower()
        scripts = []
        if base.startswith("scripts.") and isinstance(v, list):
            for i, it in enumerate(v):
                if isinstance(it, list) and len(it) >= 3:
                    title = it[1] if isinstance(it[1], str) else f"script_{i}"
                    raw = it[2].get("$binary").data if isinstance(it[2], dict) and "$binary" in it[2] else \
                        it[2]["$string"].data if isinstance(it[2], dict) and isinstance(it[2].get("$string"), Blob) else \
                        it[2].encode("latin-1") if isinstance(it[2], str) else None
                    if raw is None:
                        continue
                    try:
                        src = bytes(budget.inflate(raw))
                    except Exception as e:  # noqa: BLE001
                        scripts.append({"index": i, "title": title, "error": str(e)})
                        continue
                    ch = convert_child(src, f"{path}!/{i:03d}_{title or 'untitled'}.rb", opts)
                    scripts.append({"index": i, "id": it[0], "title": title, "length": len(src), "child": len(rep.children)})
                    rep.children.append(ch)
            rep.data["scripts"] = scripts
        top = type(v).__name__ if not isinstance(v, dict) else v.get("$class", "Hash" if "$hash" in v else "object")
        rep.summary = {"top_level": top, "length": len(v) if isinstance(v, list) else len(v.get("$hash", [])) if isinstance(v, dict) and "$hash" in v else None,
                       "objects": len(r.objs), "symbols": len(r.syms), "scripts": len(scripts) if scripts else None}
        if isinstance(v, list):
            classes = {}
            for it in v:
                if isinstance(it, dict) and "$class" in it:
                    classes[it["$class"]] = classes.get(it["$class"], 0) + 1
            if classes:
                rep.summary["element_classes"] = classes
            names = [f"{it.get('@id', i)}: {it.get('@name')}" for i, it in enumerate(v) if isinstance(it, dict) and isinstance(it.get("@name"), str)]
            if names:
                rep.markdown_sections.append(("Entries (@id: @name)", "\n".join("- " + esc(n) for n in names[:2000])))


# ------------------------------------------------------------------------------- MV/MZ encrypted
MV_HEADER = b"RPGMV\0\0\0"
PNG16 = bytes.fromhex("89504e470d0a1a0a0000000d49484452")
_MV_EXT = {".rpgmvp": ".png", ".png_": ".png", ".rpgmvo": ".ogg", ".ogg_": ".ogg", ".rpgmvm": ".m4a", ".m4a_": ".m4a"}


def _find_system_json(path):
    try:
        d = os.path.dirname(os.path.abspath(path))
    except (TypeError, ValueError):
        return None, None
    for _ in range(5):
        for cand in (os.path.join(d, "data", "System.json"), os.path.join(d, "www", "data", "System.json"), os.path.join(d, "System.json")):
            if os.path.isfile(cand) and os.path.getsize(cand) < 64 << 20:
                try:
                    k = json.load(open(cand, encoding="utf-8-sig")).get("encryptionKey")
                    if isinstance(k, str) and len(k) == 32:
                        try:
                            rel = os.path.relpath(cand, os.path.dirname(os.path.abspath(path)))
                        except ValueError:
                            rel = cand
                        return bytes.fromhex(k), rel
                except (OSError, ValueError, AttributeError):
                    pass
        nd = os.path.dirname(d)
        if nd == d:
            break
        d = nd
    return None, None


@register
class RpgMvEncryptedConverter:
    id = "rpgmv_encrypted"
    name = "RPG Maker MV/MZ encrypted asset"
    extensions = tuple(_MV_EXT)
    description = "RPGMV header + XOR of the first 16 bytes (key from System.json, or recovered for PNGs) -> decrypted child."

    def sniff(self, head, path):
        return 0.97 if head[:8] == MV_HEADER and len(head) >= 32 else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        hdr = data[:16]
        body = data[16:]
        ext = os.path.splitext(path)[1].lower()
        real_ext = _MV_EXT.get(ext)
        key, src = _find_system_json(path)
        how = None
        if key:
            how = f"encryptionKey from {src}"
        elif real_ext in (".png", None) and len(body) >= 16:
            k = bytes(a ^ b for a, b in zip(body[:16], PNG16))
            if True:
                key, how = k, "recovered from the known PNG signature + IHDR header (no System.json found)"
        info = {"header": {"signature": hdr[:5].decode("latin-1"), "version": hdr[8:12].hex(), "raw": hdr.hex()},
                "original_extension": real_ext}
        if key:
            dec = bytes(a ^ b for a, b in zip(body[:16], key)) + body[16:]
            if real_ext in (".png", None) and dec[:8] != PNG16[:8] and how.startswith("encryptionKey"):
                rep.warn("decrypted header is not a PNG signature: System.json key may not belong to this game")
            info.update(key=key.hex(), key_source=how)
            ch = convert_child(dec, f"{path}!/decrypted{real_ext or ''}", opts)
            info.update(child=0, detected=ch.format_id)
            rep.children.append(ch)
        else:
            info["note"] = ("no System.json with encryptionKey found near the file; only the first 16 bytes are encrypted, "
                            "payload kept raw")
            rep.unparsed.append(Blob(body[:16], 16, "encrypted first 16 bytes"))
            rep.unparsed.append(Blob(body[16:], 32, "payload after the encrypted block (plain)"))
        rep.data = info
        rep.summary = {"original_extension": real_ext, "decrypted": bool(key), "key_source": how}
