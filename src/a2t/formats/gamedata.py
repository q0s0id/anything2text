"""Well-known .dat/.bin/.pck/.rpa/.img containers from games and firmware (stdlib only).

* ``renpy_rpa``: Ren'Py archives RPA-2.0 / RPA-3.0 / RPA-3.2 (zlib-compressed pickle index read
  with a restricted unpickler that refuses every global; XOR key undone) -> one child per member.
* ``godot_pck``: Godot resource packs (format 1 = Godot 3, 2 = Godot 4.0-4.3, 3 = 4.4+ with a
  directory offset); every file entry (path, offset, size, md5, flags) -> children (md5 verified).
* ``gamemaker_win``: GameMaker data.win / game.unx / game.ios (IFF FORM with GEN8 first):
  chunk list, GEN8 header fields, every STRG string, TXTR embedded PNGs as children, chunks raw.
* ``android_bootimg``: Android boot/recovery/vendor images ("ANDROID!", header v0-v4):
  header fields, cmdline, kernel/ramdisk/second/dtbo/dtb sections as children.
* ``uimage``: U-Boot legacy uImage (0x27051956): header (CRC checked), OS/arch/type/compression,
  data (CRC checked; multi-file images split) as children.
* ``unityfs``: Unity asset bundles (UnityFS): header, blocks info (none/LZMA/LZ4/LZ4HC, pure
  Python LZ4), directory nodes -> children; serialized files (CAB-*, *.assets) get their header
  decoded by ``unity_serialized``.
"""
from __future__ import annotations

import hashlib
import io
import lzma
import pickle
import re
import struct
import time
import zlib

from .. import budget
from ..core import Blob, Report, partial_convert as _partial
from ..markdown import esc
from ..registry import register
from .containers import convert_child
from .psp import lz4_block_decompress

MAX_MEMBERS = 200_000




def _members_md(rows, cols):
    head = "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n"
    return head + "\n".join("| " + " | ".join(esc(str(r.get(c, ""))) for c in cols) + " |" for r in rows[:2000])


# ------------------------------------------------------------------------------------------ Ren'Py
def _safe_encode(s, enc="utf-8"):
    if enc not in ("latin1", "latin-1", "utf-8", "utf8", "ascii"):
        raise pickle.UnpicklingError(f"codec {enc!r} refused")
    return s.encode(enc)


class _SafeUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        if (module, name) in (("__builtin__", "unicode"), ("builtins", "str")):
            return str
        if (module, name) in (("__builtin__", "bytes"), ("builtins", "bytes")):
            return bytes
        if (module, name) == ("_codecs", "encode"):  # protocol-2 pickles of bytes: encode(str, "latin1")
            return _safe_encode
        raise pickle.UnpicklingError(f"global {module}.{name} refused")


@register
class RenpyRpaConverter:
    id = "renpy_rpa"
    name = "Ren'Py archive (RPA)"
    extensions = (".rpa",)
    description = "RPA-2.0/3.0/3.2 index (safe unpickler, XOR key) and every member as a child report."

    def sniff(self, head, path):
        return 0.97 if re.match(rb"RPA-[23]\.\d ", head[:8]) else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        nl = data.find(b"\n")
        line = data[:nl if nl > 0 else 64].decode("latin-1")
        parts = line.split()
        ver = parts[0][4:]
        off = int(parts[1], 16)
        key = 0
        if ver.startswith("3"):
            for k in parts[2:]:
                key ^= int(k, 16)
        idx_raw = data[off:]
        inf = budget.inflate(idx_raw)
        index = _SafeUnpickler(io.BytesIO(bytes(inf)), encoding="latin-1").load()
        members = []
        covered = [(0, nl + 1), (off, len(data))]
        for name, entries in sorted(index.items(), key=lambda kv: str(kv[0])):
            if len(members) >= MAX_MEMBERS:
                budget.note(rep, "RPA members", MAX_MEMBERS)
                break
            name = name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)
            for ent in entries:
                o, ln = ent[0] ^ key, ent[1] ^ key
                prefix = ent[2] if len(ent) > 2 else b""
                if isinstance(prefix, str):
                    prefix = prefix.encode("latin-1")
                m = {"name": name, "offset": o, "length": ln, "prefix_bytes": len(prefix)}
                if not (0 <= o and o + ln <= len(data)):
                    m["error"] = "outside the archive"
                    members.append(m)
                    continue
                body = prefix + data[o:o + ln]
                covered.append((o, o + ln))
                ch = convert_child(body, f"{path}!/{name}", opts)
                m["child"], m["detected"] = len(rep.children), ch.format_id
                rep.children.append(ch)
                members.append(m)
        covered.sort()
        pos = 0
        for a, b in covered:
            if a > pos and data[pos:a].strip(b"\0"):
                rep.unparsed.append(Blob(data[pos:a], pos, "bytes not referenced by the index"))
            pos = max(pos, b)
        rep.unparsed.append(Blob(idx_raw, off, "index (zlib-compressed pickle)"))
        rep.data = {"header": {"version": ver, "index_offset": off, "key": key}, "members": members}
        rep.summary = {"version": ver, "members": len(members), "index_offset": off, "xor_key": f"0x{key:x}"}
        rep.markdown_sections.append(("Members", _members_md(members, ["name", "offset", "length", "detected"])))


# ------------------------------------------------------------------------------------------- Godot
@register
class GodotPckConverter:
    id = "godot_pck"
    name = "Godot resource pack (.pck)"
    extensions = (".pck",)
    description = "PCK header (format 1/2/3, engine version, flags) and every file entry as a child report."

    def sniff(self, head, path):
        return 0.97 if head[:4] == b"GDPC" and len(head) >= 24 else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        fmt, major, minor, patch = struct.unpack_from("<4I", data, 4)
        pos = 20
        flags, base, diroff = 0, 0, None
        if fmt >= 2:
            flags, base = struct.unpack_from("<IQ", data, pos)
            pos += 12
        if fmt >= 3:
            diroff, = struct.unpack_from("<Q", data, pos)
            pos += 8
        pos += 64  # reserved
        hdr = {"pack_format": fmt, "engine": f"{major}.{minor}.{patch}", "flags": flags, "file_base": base}
        if diroff is not None:
            hdr["directory_offset"] = diroff
            pos = diroff
        rep.data = {"header": hdr}
        rep.summary = {"pack_format": fmt, "engine_version": hdr["engine"]}
        if flags & 1:
            rep.warn("directory is encrypted (needs the project's encryption key); kept raw")
            rep.unparsed.append(Blob(data[pos:], pos, "encrypted directory + files"))
            rep.summary["encrypted_directory"] = True
            return rep
        count, = struct.unpack_from("<I", data, pos)
        pos += 4
        files = []
        for i in range(count):
            if i >= MAX_MEMBERS:
                budget.note(rep, "PCK entries", MAX_MEMBERS)
                break
            if pos + 4 > len(data):
                rep.warn(f"directory truncated after {i} of {count} entries")
                break
            pl, = struct.unpack_from("<I", data, pos)
            if pl > 1 << 16 or pos + 4 + pl + 32 > len(data):
                rep.warn(f"entry {i}: bad path length {pl}")
                break
            name = data[pos + 4:pos + 4 + pl].rstrip(b"\0").decode("utf-8", "replace")
            pos += 4 + pl
            o, sz = struct.unpack_from("<QQ", data, pos)
            md5 = data[pos + 16:pos + 32]
            pos += 32
            fl = 0
            if fmt >= 2:
                fl, = struct.unpack_from("<I", data, pos)
                pos += 4
            ao = o + base
            f = {"path": name, "offset": ao, "size": sz, "md5": md5.hex(), "flags": fl}
            if ao + sz > len(data):
                f["error"] = "outside the pack"
            elif fl & 1:
                f["encrypted"] = True
                rep.unparsed.append(Blob(data[ao:ao + sz], ao, f"{name} (encrypted)"))
            else:
                body = data[ao:ao + sz]
                f["md5_ok"] = hashlib.md5(body).digest() == md5 if md5.strip(b"\0") else None
                ch = convert_child(body, f"{path}!/{name.replace('res://', '')}", opts)
                f["child"], f["detected"] = len(rep.children), ch.format_id
                rep.children.append(ch)
            files.append(f)
        rep.data["files"] = files
        rep.summary["files"] = len(files)
        bad = sum(1 for f in files if f.get("md5_ok") is False)
        if bad:
            rep.warn(f"{bad} file(s) fail the md5 check")
        rep.markdown_sections.append(("Files", _members_md(files, ["path", "offset", "size", "md5_ok", "detected"])))


# --------------------------------------------------------------------------------------- GameMaker
def _gm_str(data, ptr):
    if not (4 <= ptr < len(data)):
        return None
    ln, = struct.unpack_from("<I", data, ptr - 4)
    if ln > 1 << 20:
        return None
    return data[ptr:ptr + ln].decode("utf-8", "replace")


@register
class GameMakerConverter:
    id = "gamemaker_win"
    name = "GameMaker data file (data.win)"
    extensions = (".win", ".unx", ".ios", ".droid")
    description = "IFF FORM chunk list, GEN8 header, every STRG string, TXTR PNG textures as children."

    def sniff(self, head, path):
        return 0.96 if head[:4] == b"FORM" and head[8:12] == b"GEN8" else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        total, = struct.unpack_from("<I", data, 4)
        end = min(len(data), 8 + total)
        pos = 8
        chunks = []
        strings = []
        gen8 = {}
        while pos + 8 <= end:
            tag = data[pos:pos + 4].decode("latin-1")
            sz, = struct.unpack_from("<I", data, pos + 4)
            body_off = pos + 8
            if body_off + sz > end:
                rep.warn(f"chunk {tag} at 0x{pos:x} runs past the FORM end; truncated")
                sz = end - body_off
            body = data[body_off:body_off + sz]
            c = {"tag": tag, "offset": pos, "size": sz}
            if tag == "GEN8" and sz >= 60:
                dbg, bcv = body[0], body[1]
                fn, cfg, lastobj, lasttile, gid = struct.unpack_from("<5I", body, 4)
                guid = body[24:40]
                name_ptr, mj, mn, rel, bld, ww, wh = struct.unpack_from("<7I", body, 40)
                gen8 = {"debug": dbg, "bytecode_version": bcv, "filename": _gm_str(data, fn), "config": _gm_str(data, cfg),
                        "game_id": gid, "guid": guid.hex(), "name": _gm_str(data, name_ptr),
                        "version": f"{mj}.{mn}.{rel}.{bld}", "window": [ww, wh], "last_object_id": lastobj,
                        "last_tile_id": lasttile}
                c["fields"] = gen8
            elif tag == "STRG" and sz >= 4:
                n, = struct.unpack_from("<I", body, 0)
                for i in range(min(n, (sz - 4) // 4, budget.MAX_TABLE_ENTRIES)):
                    p, = struct.unpack_from("<I", body, 4 + 4 * i)
                    s = _gm_str(data, p + 4)
                    strings.append({"index": i, "offset": p, "text": s})
                c["strings"] = len(strings)
            elif tag == "TXTR" and sz >= 4:
                k, q = 0, 0
                while True:
                    q = body.find(b"\x89PNG\r\n\x1a\n", q)
                    if q < 0:
                        break
                    e = body.find(b"IEND", q)
                    e = e + 8 if e >= 0 else len(body)
                    ch = convert_child(body[q:e], f"{path}!/TXTR/{k}.png", opts)
                    rep.children.append(ch)
                    k, q = k + 1, e
                c["textures"] = k
            chunks.append(c)
            rep.unparsed.append(Blob(body, body_off, f"chunk {tag}"))
            pos = body_off + sz
        if pos < len(data):
            rep.unparsed.append(Blob(data[pos:], pos, "after FORM"))
        rep.data = {"chunks": chunks, "gen8": gen8, "strings": strings}
        rep.summary = {"game": gen8.get("name"), "filename": gen8.get("filename"), "bytecode_version": gen8.get("bytecode_version"),
                       "chunks": [c["tag"] for c in chunks], "strings": len(strings), "textures": len(rep.children)}
        rep.markdown_sections.append(("Chunks", _members_md(chunks, ["tag", "offset", "size"])))
        if strings:
            rep.markdown_sections.append(("Strings (STRG)", "\n".join(f"- {s['index']}: {esc(str(s['text'])[:300])}" for s in strings[:5000])))


# ------------------------------------------------------------------------------------ Android boot
def _cstr(b):
    return b.split(b"\0", 1)[0].decode("latin-1")


def _os_version(v):
    if not v:
        return None
    a, b, c = v >> 25, (v >> 18) & 0x7F, (v >> 11) & 0x7F
    y, m = ((v >> 4) & 0x7F) + 2000, v & 0xF
    return {"version": f"{a}.{b}.{c}", "patch_level": f"{y}-{m:02d}"}


@register
class AndroidBootImgConverter:
    id = "android_bootimg"
    name = "Android boot image"
    extensions = (".img",)
    description = "boot/recovery image header v0-v4, cmdline, kernel/ramdisk/second/dtbo/dtb sections as children."

    def sniff(self, head, path):
        return 0.97 if head[:8] == b"ANDROID!" and len(head) >= 1632 else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        hv, = struct.unpack_from("<I", data, 40)
        secs = []
        if hv >= 3:
            ksz, rsz, osv, hsz = struct.unpack_from("<4I", data, 8)
            page = 4096
            h = {"header_version": hv, "kernel_size": ksz, "ramdisk_size": rsz, "os_version": _os_version(osv),
                 "header_size": hsz, "cmdline": _cstr(data[44:44 + 1536]), "page_size": page}
            if hv >= 4:
                h["signature_size"], = struct.unpack_from("<I", data, 1580)
            sizes = [("kernel", ksz), ("ramdisk", rsz)] + ([("boot_signature", h.get("signature_size", 0))] if hv >= 4 else [])
        else:
            ksz, kaddr, rsz, raddr, ssz, saddr, tags, page, _hv, osv = struct.unpack_from("<10I", data, 8)
            h = {"header_version": hv, "kernel_size": ksz, "kernel_addr": hex(kaddr), "ramdisk_size": rsz,
                 "ramdisk_addr": hex(raddr), "second_size": ssz, "second_addr": hex(saddr), "tags_addr": hex(tags),
                 "page_size": page, "os_version": _os_version(osv), "name": _cstr(data[48:64]),
                 "cmdline": _cstr(data[64:576]) + _cstr(data[608:1632]), "id": data[576:608].hex()}
            sizes = [("kernel", ksz), ("ramdisk", rsz), ("second", ssz)]
            if hv >= 1:
                dsz, doff, hsz = struct.unpack_from("<IQI", data, 1632)
                h.update(recovery_dtbo_size=dsz, recovery_dtbo_offset=doff, header_size=hsz)
                sizes.append(("recovery_dtbo", dsz))
            if hv >= 2:
                dtsz, dtaddr = struct.unpack_from("<IQ", data, 1648)
                h.update(dtb_size=dtsz, dtb_addr=hex(dtaddr))
                sizes.append(("dtb", dtsz))
        if page < 512 or page & (page - 1) or page > 1 << 20:
            raise ValueError(f"bad page size {page}")
        pos = page
        covered = page
        for name, sz in sizes:
            s = {"name": name, "offset": pos, "size": sz}
            if sz:
                body = data[pos:pos + sz]
                if len(body) < sz:
                    s["truncated"] = True
                ch = convert_child(body, f"{path}!/{name}", opts)
                s["child"], s["detected"] = len(rep.children), ch.format_id
                rep.children.append(ch)
                pos += (sz + page - 1) // page * page
                covered = pos
            secs.append(s)
        rep.unparsed.append(Blob(data[:page], 0, "header page"))
        if covered < len(data):
            rep.unparsed.append(Blob(data[covered:], covered, "after the last section (signature/AVB footer?)"))
        rep.data = {"header": h, "sections": secs}
        rep.summary = {"header_version": hv, "cmdline": h.get("cmdline"), "os_version": h.get("os_version"),
                       "sections": {s["name"]: s.get("detected") for s in secs if s["size"]}}
        rep.markdown_sections.append(("Sections", _members_md(secs, ["name", "offset", "size", "detected"])))


# ------------------------------------------------------------------------------------------ uImage
UIMG_OS = {0: "invalid", 1: "OpenBSD", 2: "NetBSD", 3: "FreeBSD", 4: "4.4BSD", 5: "Linux", 6: "SVR4", 7: "Esix",
           8: "Solaris", 9: "Irix", 10: "SCO", 11: "Dell", 12: "NCR", 13: "LynxOS", 14: "VxWorks", 15: "pSOS",
           16: "QNX", 17: "U-Boot", 18: "RTEMS", 19: "ARTOS", 20: "Unity OS", 21: "INTEGRITY", 22: "OSE", 23: "Plan 9",
           24: "OpenRTOS", 25: "ARM Trusted Firmware", 26: "Trusted Execution Environment", 27: "OpenSBI", 28: "EFI"}
UIMG_ARCH = {0: "invalid", 1: "Alpha", 2: "ARM", 3: "x86", 4: "IA64", 5: "MIPS", 6: "MIPS64", 7: "PowerPC", 8: "S390",
             9: "SuperH", 10: "SPARC", 11: "SPARC64", 12: "M68K", 13: "Nios-32", 14: "MicroBlaze", 15: "Nios-II",
             16: "Blackfin", 17: "AVR32", 18: "ST200", 19: "Sandbox", 20: "NDS32", 21: "OpenRISC", 22: "ARM64",
             23: "ARC", 24: "x86_64", 25: "Xtensa", 26: "RISC-V"}
UIMG_TYPE = {0: "invalid", 1: "standalone", 2: "kernel", 3: "ramdisk", 4: "multi-file", 5: "firmware", 6: "script",
             7: "filesystem", 8: "flat device tree"}
UIMG_COMP = {0: "none", 1: "gzip", 2: "bzip2", 3: "lzma", 4: "lzo", 5: "lz4", 6: "zstd"}


@register
class UImageConverter:
    id = "uimage"
    name = "U-Boot legacy image (uImage)"
    extensions = (".uimg", ".ub")
    description = "64-byte header (CRCs verified), OS/arch/type/compression, payload(s) as children."

    def sniff(self, head, path):
        return 0.95 if head[:4] == b"\x27\x05\x19\x56" and len(head) >= 64 else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        hcrc, ts, size, load, ep, dcrc, os_, arch, typ, comp = struct.unpack_from(">6I4B", data, 4)
        name = _cstr(data[32:64])
        hdr = bytearray(data[:64])
        hdr[4:8] = b"\0\0\0\0"
        h = {"header_crc_ok": zlib.crc32(hdr) == hcrc, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)),
             "data_size": size, "load_address": hex(load), "entry_point": hex(ep), "os": UIMG_OS.get(os_, os_),
             "arch": UIMG_ARCH.get(arch, arch), "type": UIMG_TYPE.get(typ, typ), "compression": UIMG_COMP.get(comp, comp),
             "name": name}
        body = data[64:64 + size]
        h["data_crc_ok"] = zlib.crc32(body) == dcrc and len(body) == size
        for k in ("header_crc_ok", "data_crc_ok"):
            if not h[k]:
                rep.warn(f"{k.replace('_ok', '')} mismatch")
        parts = []
        if typ == 4:
            p, sizes = 0, []
            while p + 4 <= len(body):
                s, = struct.unpack_from(">I", body, p)
                p += 4
                if s == 0:
                    break
                sizes.append(s)
            for i, s in enumerate(sizes):
                parts.append((f"image{i}", p, body[p:p + s]))
                p += (s + 3) & ~3
        else:
            parts.append(("data", 0, body))
        out = []
        for nm, off, b in parts:
            ext = {"gzip": ".gz", "bzip2": ".bz2", "lzma": ".lzma", "zstd": ".zst", "lz4": ".lz4"}.get(h["compression"], "")
            ch = convert_child(b, f"{path}!/{nm}{ext}", opts)
            out.append({"name": nm, "offset": 64 + off, "size": len(b), "child": len(rep.children), "detected": ch.format_id})
            rep.children.append(ch)
        rep.unparsed.append(Blob(data[:64], 0, "header"))
        if 64 + size < len(data):
            rep.unparsed.append(Blob(data[64 + size:], 64 + size, "after the image"))
        rep.data = {"header": h, "parts": out}
        rep.summary = {k: h[k] for k in ("name", "os", "arch", "type", "compression", "header_crc_ok", "data_crc_ok")}


# ------------------------------------------------------------------------------------------- Unity
def _cz(data, pos):
    e = data.find(b"\0", pos)
    if e < 0:
        raise ValueError("unterminated string")
    return data[pos:e].decode("utf-8", "replace"), e + 1


def _unity_decompress(comp, src, usize):
    if comp == 0:
        return src
    if comp == 1:
        props, ds = src[0], struct.unpack_from("<I", src, 1)[0]
        lc, lp, pb = props % 9, (props // 9) % 5, props // 45
        d = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA1, "dict_size": ds, "lc": lc, "lp": lp, "pb": pb}])
        out = d.decompress(src[5:], usize)
        return out
    if comp in (2, 3):
        out, _ = lz4_block_decompress(src, usize)
        return out
    raise ValueError(f"unsupported compression {comp}")


@register
class UnityFSConverter:
    id = "unityfs"
    name = "Unity asset bundle (UnityFS)"
    extensions = (".unity3d", ".bundle", ".ab")
    description = "UnityFS header, blocks info + storage blocks (LZMA/LZ4/LZ4HC), directory nodes as children."

    def sniff(self, head, path):
        return 0.97 if head[:8] == b"UnityFS\0" else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        fv, = struct.unpack_from(">I", data, 8)
        uver, pos = _cz(data, 12)
        rev, pos = _cz(data, pos)
        size, csz, usz, flags = struct.unpack_from(">QIII", data, pos)
        pos += 20
        if fv >= 7:
            pos = (pos + 15) & ~15
        hdr = {"format_version": fv, "unity_version": uver, "unity_revision": rev, "size": size,
               "blocks_info_compressed": csz, "blocks_info_uncompressed": usz, "flags": flags,
               "compression": {0: "none", 1: "lzma", 2: "lz4", 3: "lz4hc"}.get(flags & 0x3F, flags & 0x3F)}
        if flags & 0x80:
            bi_off = len(data) - csz
            data_off = pos
        else:
            bi_off = pos
            data_off = pos + csz
        if flags & 0x200:
            data_off = (data_off + 15) & ~15
        bi = _unity_decompress(flags & 0x3F, data[bi_off:bi_off + csz], usz)
        p = 16
        nb, = struct.unpack_from(">I", bi, p)
        p += 4
        blocks = []
        for _ in range(min(nb, budget.MAX_TABLE_ENTRIES)):
            bu, bc, bf = struct.unpack_from(">IIH", bi, p)
            p += 10
            blocks.append({"uncompressed": bu, "compressed": bc, "flags": bf, "compression": bf & 0x3F})
        nn, = struct.unpack_from(">I", bi, p)
        p += 4
        nodes = []
        for _ in range(min(nn, MAX_MEMBERS)):
            no, ns, nf = struct.unpack_from(">QQI", bi, p)
            p += 20
            name, p = _cz(bi, p)
            nodes.append({"path": name, "offset": no, "size": ns, "flags": nf})
        stream = bytearray()
        q = data_off
        total_u = sum(b["uncompressed"] for b in blocks)
        if total_u > budget.inflate_cap():
            raise ValueError(f"bundle data {total_u} bytes exceeds the decompression budget")
        for b in blocks:
            src = data[q:q + b["compressed"]]
            b["offset"] = q
            try:
                out = _unity_decompress(b["compression"], src, b["uncompressed"])
                budget.charge(len(out))
                if len(out) != b["uncompressed"]:
                    b["error"] = f"decompressed {len(out)} bytes"
                stream += out[:b["uncompressed"]].ljust(b["uncompressed"], b"\0")
            except Exception as e:  # damaged block: keep raw, zero-fill
                b["error"] = f"{type(e).__name__}: {e}"
                rep.unparsed.append(Blob(src, q, "undecodable storage block"))
                stream += bytes(b["uncompressed"])
            q += b["compressed"]
        for n in nodes:
            body = bytes(stream[n["offset"]:n["offset"] + n["size"]])
            ch = convert_child(body, f"{path}!/{n['path']}", opts)
            n["child"], n["detected"] = len(rep.children), ch.format_id
            rep.children.append(ch)
        if flags & 0x3F == 0 and not any(b["compression"] for b in blocks):
            pass
        else:
            rep.unparsed.append(Blob(data[bi_off:bi_off + csz], bi_off, "blocks info (compressed form)"))
        rep.data = {"header": hdr, "blocks": blocks, "nodes": nodes}
        rep.summary = {"unity_version": uver, "format_version": fv, "blocks": len(blocks), "nodes": [n["path"] for n in nodes]}
        rep.markdown_sections.append(("Nodes", _members_md(nodes, ["path", "offset", "size", "flags", "detected"])))


def _parse_serialized_header(data):
    md, fs, ver, doff = struct.unpack_from(">4I", data, 0)
    if ver < 9 or ver > 50:
        return None
    endian = data[16]
    pos = 20
    if ver >= 22:
        md, fs, doff, _unk = struct.unpack_from(">IQQQ", data, 20)
        pos = 48
    if not (0 < doff <= fs and fs <= len(data) + 16 and endian in (0, 1)):
        return None
    e = ">" if endian else "<"
    uver, pos = _cz(data, pos)
    if not re.match(r"\d+\.\d", uver):
        return None
    plat, = struct.unpack_from(e + "I", data, pos)
    pos += 4
    tt = None
    if ver >= 13:
        tt = bool(data[pos])
        pos += 1
    ntypes, = struct.unpack_from(e + "I", data, pos)
    return {"version": ver, "metadata_size": md, "file_size": fs, "data_offset": doff, "big_endian": bool(endian),
            "unity_version": uver, "target_platform": plat, "type_tree_enabled": tt, "type_count": ntypes}


@register
class UnitySerializedConverter:
    id = "unity_serialized"
    name = "Unity serialized file (.assets / CAB)"
    extensions = (".assets", ".sharedassets", ".resS")
    description = "SerializedFile header (version, sizes, endianness, Unity version, platform, type count); body raw + strings."

    def sniff(self, head, path):
        try:
            return 0.9 if len(head) >= 48 and _parse_serialized_header(head) else 0.0
        except (struct.error, ValueError):
            return 0.0

    def convert(self, data, path, opts) -> Report:
        from .generic import analyse_binary
        rep = Report(self.id, self.name)
        h = _parse_serialized_header(data)
        if not h:
            raise ValueError("not a Unity serialized file")
        analyse_binary(rep, data, path, opts, carve_children=False)
        rep.data["serialized_header"] = h
        rep.summary = {"unity_version": h["unity_version"], "serialized_version": h["version"],
                       "target_platform": h["target_platform"], "type_count": h["type_count"], "size": len(data)}
        rep.warn("object table / type trees not decoded yet (header only); body kept raw")
        return rep
