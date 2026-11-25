"""Sony PSP: PARAM.SFO, PBP (EBOOT.PBP), ~PSP modules, DATA.PSAR, CSO/ZSO images, UMD discs.

- ``sfo``: PARAM.SFO (PSF) header, index table, key table, data table; every entry with its
  format (utf8 / utf8-S / int32), used and maximum length, padding bytes kept, known keys
  explained (CATEGORY, DISC_ID product code, PSP_SYSTEM_VER, PARENTAL_LEVEL, REGION, ATTRIBUTE...).
- ``pbp``: PBP header (version + the 8 section offsets); PARAM.SFO, ICON0/PIC0/PIC1 (PNG),
  ICON1.PMF, SND0.AT3, DATA.PSP and DATA.PSAR become child reports. Plain ELF DATA.PSP
  (homebrew) goes to the ELF converter (+ the PSP ``sceModuleInfo`` is decoded here).
- ``psp-prx``: the 0x150-byte ``~PSP`` header of encrypted executables (EBOOT.BIN, PRX)
  decoded field by field (layout of PPSSPP's ``PSP_Header``); the payload is not decrypted.
- ``psar``: DATA.PSAR of PS1 classics (``PSISOIMG0000`` / ``PSTITLEIMG000000``): disc ids,
  block index, and for unencrypted (popstation-style) images every 0x9300-byte block is inflated
  and the raw 2352-byte disc image is converted as a child; ``NPUMDIMG`` (PSN) recognised.
- ``cso``: CISO v0/v1/v2 (deflate, v2 + LZ4) and ZISO (LZ4) compressed images: header, block
  index (index_shift alignment, plain flag bit, sizes, monotonicity, v2 rules), every block
  decompressed, the ISO handed to the ISO 9660 converter as a child. LZ4 uses the ``lz4``
  module when installed, otherwise the pure-Python block decoder below. Images larger than
  ``IN_MEMORY_LIMIT`` are decompressed into a temporary file and mapped (mmap).
- ``psp_disc_info`` is called by the ISO 9660 converter: PSP UMD detection (system id
  ``PSP GAME``, ``UMD_DATA.BIN``, ``PSP_GAME/``) and the PSP summary section.
"""
from __future__ import annotations

import hashlib
import mmap
import os
import struct
import tempfile
import zlib

from ..core import Blob, Coverage, Report, iter_strings
from ..markdown import table
from ..registry import register

# --------------------------------------------------------------------------------- LZ4 block

try:  # optional fast path
    import lz4.block as _lz4block  # type: ignore
except Exception:  # pragma: no cover - depends on the environment
    _lz4block = None


class Lz4Error(ValueError):
    pass


def lz4_block_decompress(src: bytes, out_size: int) -> tuple[bytes, int]:
    """Pure-Python LZ4 *block* decoder. Stops as soon as ``out_size`` bytes were produced
    (CSO/ZSO blocks may carry alignment padding after the compressed data).
    Returns (output, input bytes consumed)."""
    out = bytearray()
    ip, n = 0, len(src)
    while ip < n:
        token = src[ip]
        ip += 1
        lit = token >> 4
        if lit == 15:
            while True:
                if ip >= n:
                    raise Lz4Error(f"literal length runs past the end of input at {ip}")
                b = src[ip]
                ip += 1
                lit += b
                if b != 255:
                    break
        if ip + lit > n:
            raise Lz4Error(f"literals ({lit} bytes) at {ip} run past the end of input ({n})")
        out += src[ip:ip + lit]
        ip += lit
        if len(out) >= out_size:
            break
        if ip + 2 > n:
            if ip == n:
                break
            raise Lz4Error(f"match offset truncated at {ip}")
        off = src[ip] | (src[ip + 1] << 8)
        ip += 2
        if off == 0 or off > len(out):
            raise Lz4Error(f"invalid match offset {off} at input {ip - 2} (output {len(out)})")
        ml = token & 15
        if ml == 15:
            while True:
                if ip >= n:
                    raise Lz4Error(f"match length runs past the end of input at {ip}")
                b = src[ip]
                ip += 1
                ml += b
                if b != 255:
                    break
        ml += 4
        start = len(out) - off
        if ml <= off:
            out += out[start:start + ml]
        else:  # overlapping copy: repeat the period
            pat = bytes(out[start:])
            reps, rem = divmod(ml, off)
            out += pat * reps + pat[:rem]
        if len(out) >= out_size:
            break
    if len(out) > out_size:
        raise Lz4Error(f"decoded {len(out)} bytes, more than the expected {out_size}")
    return bytes(out), ip


def lz4_decompress(src: bytes, out_size: int) -> tuple[bytes, int, str]:
    if _lz4block is not None:
        try:
            out = _lz4block.decompress(src, uncompressed_size=out_size)
            if len(out) == out_size:
                return out, len(src), "lz4 module"
        except Exception:
            pass  # e.g. alignment padding after the data: the pure decoder copes with that
    out, used = lz4_block_decompress(src, out_size)
    return out, used, "pure-python"


# --------------------------------------------------------------------------------- PARAM.SFO

SFO_FMT = {0x0004: "utf8-S", 0x0204: "utf8", 0x0404: "int32"}
SFO_CATEGORY = {
    "UG": "UMD game", "UV": "UMD video", "UA": "UMD audio", "UC": "UMD cleaning disc",
    "MG": "Memory Stick game (homebrew / PSN eboot)", "MS": "Memory Stick save data", "ME": "PS1 classic (PSone eboot)",
    "EG": "PSN PSP game (eboot)", "PG": "game update / patch", "MA": "Memory Stick application",
    "PE": "PSP Remaster (PS3)", "PP": "PSP package (PS3, export only)", "MN": "PSP minis (PS3)",
}
SFO_KEYS = {
    "APP_VER": "application version (PSN titles / updates)",
    "ATTRIBUTE": "boot attribute bitmask",
    "BOOTABLE": "1 = the content can be launched",
    "CATEGORY": "kind of content (see category)",
    "DISC_ID": "product code (e.g. ULUS-10041 without the dash)",
    "DISC_NUMBER": "which disc of DISC_TOTAL this is (from 1)",
    "DISC_TOTAL": "number of discs of the title",
    "DISC_VERSION": "version of the disc / game",
    "DRIVER_PATH": "driver path (Memory Stick games; purpose undocumented)",
    "HRKGMP_VER": "undocumented version field (PSN titles)",
    "LANGUAGE": "language code",
    "MEMSIZE": "1 = request the extended (64 MB) user memory of PSP-2000 and later",
    "PARENTAL_LEVEL": "minimum parental-control level (1-11; 1 general, 5 ~12 years, 7 ~15 years, 9 ~18 years)",
    "PBOOT_TITLE": "title of a PBOOT.PBP overlay",
    "PSP_SYSTEM_VER": "minimum PSP system software (firmware) version",
    "REGION": "region bitmask (0x8000 on practically all PSP titles)",
    "SAVEDATA_DETAIL": "save menu 'Details' text",
    "SAVEDATA_DIRECTORY": "subdirectory under SAVEDATA/",
    "SAVEDATA_FILE_LIST": "list of save files (binary)",
    "SAVEDATA_PARAMS": "save parameters / hashes (binary)",
    "SAVEDATA_TITLE": "save menu 'Saved Data' text",
    "TITLE": "title shown in the XMB",
    "UPDATER_VER": "firmware version an updater installs",
    "USE_USB": "1 = uses USB",
}
PSP_LANG = {0: "Japanese", 1: "English", 2: "French", 3: "Spanish", 4: "German", 5: "Italian", 6: "Dutch",
            7: "Portuguese", 8: "Russian", 9: "Korean", 10: "Chinese (traditional)", 11: "Chinese (simplified)"}
# PS3 wiki meaning of ATTRIBUTE bits (the PSP firmware's own use is undocumented)
SFO_ATTRIBUTE_BITS = {0x1: "PSP Remote Play (v1)", 0x2: "PSP Export", 0x4: "PSP Remote Play (v2)",
                      0x8: "XMB in-game forced enabled", 0x10: "XMB in-game disabled", 0x20: "XMB in-game background music",
                      0x40: "system voice chat (?)", 0x80: "PS Vita Remote Play", 0x10000: "install disc", 0x20000: "install packages"}
ID_MEDIA = {"U": "PSP UMD", "S": "CD/DVD (PS1/PS2/PS3)", "B": "PS3 Blu-ray", "N": "PSN download (NP)"}
ID_LICENSE = {"C": "copyrighted by Sony (first party)", "L": "licensed to Sony (third party)"}
ID_REGION = {"A": "Asia", "C": "China", "E": "Europe", "H": "Hong Kong", "J": "Japan", "K": "Korea", "P": "Japan", "U": "USA"}
ID_KIND = {"S": "retail", "D": "demo", "M": "Malaysian release", "T": "pre-release / beta", "B": "peripheral software",
           "C": "system firmware", "X": "install disc / extras"}
NP_KIND = {"G": "first-party PSP", "H": "licensed PSP", "W": "first-party PSP Remaster", "X": "first-party PSP minis",
           "Y": "third-party PSP Remaster", "Z": "third-party PSP minis", "E": "licensed PS1 classic (PAL)",
           "F": "first-party PS1 classic (PAL)", "I": "first-party PS1 classic (NTSC)", "J": "licensed PS1 classic (NTSC)"}


class SfoError(ValueError):
    pass


def decode_disc_id(s: str) -> dict | None:
    """Product code like ULUS10041 / ULUS-10041 / NPUG80001."""
    t = s.replace("-", "").replace("_", "").strip()
    if len(t) < 9 or not t[:4].isalpha() or not t[4:9].isdigit():
        return None
    p = t[:4].upper()
    d = {"code": f"{p}-{t[4:9]}"}
    if p.startswith("NP"):
        d.update(media=ID_MEDIA["N"], region=ID_REGION.get(p[2], p[2]), content=NP_KIND.get(p[3], f"unknown ({p[3]})"))
    else:
        d.update(media=ID_MEDIA.get(p[0], f"unknown ({p[0]})"), licensing=ID_LICENSE.get(p[1], f"unknown ({p[1]})"),
                 region=ID_REGION.get(p[2], f"unknown ({p[2]})"), kind=ID_KIND.get(p[3], f"unknown ({p[3]})"))
    d["number"] = t[4:9]
    return d


def explain_sfo(key: str, value) -> dict | str | None:
    if key is None:
        return None
    if key == "CATEGORY" and isinstance(value, str):
        return SFO_CATEGORY.get(value.strip(), "unknown category")
    if key == "DISC_ID" and isinstance(value, str):
        return decode_disc_id(value) or "not a standard product code"
    if key == "REGION" and isinstance(value, int):
        return f"0x{value:04x}" + (" (standard PSP value)" if value == 0x8000 else "")
    if key == "ATTRIBUTE" and isinstance(value, int):
        bits = [name for bit, name in SFO_ATTRIBUTE_BITS.items() if value & bit]
        rest = value & ~sum(SFO_ATTRIBUTE_BITS)
        return {"hex": f"0x{value:08x}", "bits_ps3_meaning": bits, **({"other_bits": f"0x{rest:x}"} if rest else {}),
                "note": "bit names are the PS3 wiki's (PSP-side meaning undocumented)"}
    if key.startswith("TITLE_") and key[6:].isdigit():
        return f"localized title: {PSP_LANG.get(int(key[6:]), 'language ' + key[6:])}"
    if key == "BOOTABLE" and isinstance(value, int):
        return "bootable" if value else "not bootable"
    if key == "PARENTAL_LEVEL" and isinstance(value, int):
        return {0: "none", 1: "general audience"}.get(value, f"level {value} of 11")
    return SFO_KEYS.get(key)


def parse_sfo(data: bytes) -> dict:
    """Returns {'header', 'entries', 'values', 'errors', 'warnings', 'cov', ...}. Raises SfoError
    only when the magic is missing."""
    if len(data) < 4 or data[:4] != b"\0PSF":
        raise SfoError("not a PARAM.SFO: missing '\\0PSF' magic at offset 0")
    errors, warnings = [], []
    cov = Coverage(len(data))
    if len(data) < 20:
        errors.append({"offset": 0, "error": f"header needs 20 bytes, file has {len(data)}"})
        return {"header": {"magic": "\\0PSF"}, "entries": [], "values": {}, "errors": errors, "warnings": warnings, "cov": cov}
    kt, dt, n = struct.unpack_from("<III", data, 8)
    v = data[4:8]
    hdr = {"magic": "\\0PSF", "version": f"{v[0]}.{v[1]:02d}", "version_bytes": v.hex(), "key_table_start": kt,
           "data_table_start": dt, "entries": n}
    cov.mark(0, 20, "SFO header")
    idx_end = 20 + 16 * n
    avail = n
    if idx_end > len(data):
        avail = max(0, (len(data) - 20) // 16)
        errors.append({"offset": 20, "error": f"index table of {n} entries needs {16 * n} bytes, only {len(data) - 20} left; {avail} entries read"})
    if kt < min(idx_end, len(data)):
        errors.append({"offset": 8, "error": f"key_table_start {kt} overlaps the index table (ends at {idx_end})"})
    if kt > len(data):
        errors.append({"offset": 8, "error": f"key_table_start {kt} is past the end of the file ({len(data)})"})
    if dt > len(data):
        errors.append({"offset": 12, "error": f"data_table_start {dt} is past the end of the file ({len(data)})"})
    elif dt < kt:
        errors.append({"offset": 12, "error": f"data_table_start {dt} is before key_table_start {kt}"})
    if dt % 4:
        warnings.append(f"data_table_start {dt} is not 4-byte aligned")
    entries, values = [], {}
    key_end = kt
    spans = []
    for i in range(avail):
        o = 20 + 16 * i
        koff, fmt, ln, mx, doff = struct.unpack_from("<HHIII", data, o)
        cov.mark(o, 16, f"index entry {i}")
        e = {"index": i, "index_offset": o, "key_offset": koff, "fmt": f"0x{fmt:04x}", "fmt_name": SFO_FMT.get(fmt, "unknown"),
             "len": ln, "max_len": mx, "data_offset": doff, "data_abs_offset": dt + doff}
        ka = kt + koff
        key = None
        if ka >= len(data) or ka >= dt:
            errors.append({"offset": o, "error": f"entry {i}: key offset {koff} (absolute {ka}) is outside the key table"})
        else:
            z = data.find(b"\0", ka, dt if dt > ka else len(data))
            if z < 0:
                errors.append({"offset": ka, "error": f"entry {i}: key is not NUL-terminated inside the key table"})
                z = min(dt, len(data))
                key = data[ka:z].decode("utf-8", "replace")
            else:
                key = data[ka:z].decode("utf-8", "replace")
                cov.mark(ka, z + 1 - ka, f"key {key}")
                key_end = max(key_end, z + 1)
        e["key"] = key
        da = dt + doff
        if ln > mx:
            errors.append({"offset": o + 4, "error": f"entry {i} ({key}): len {ln} > max_len {mx}"})
        span = max(ln, mx)
        if da + span > len(data):
            errors.append({"offset": da, "error": f"entry {i} ({key}): data ({span} bytes at {da}) runs past the end of the file ({len(data)})"})
        for a, b, k in spans:
            if da < b and a < da + span:
                errors.append({"offset": da, "error": f"entry {i} ({key}): data overlaps entry {k}"})
                break
        spans.append((da, da + span, i))
        raw = data[da:da + ln]
        value = None
        if fmt == 0x0404:
            if ln != 4 or mx != 4:
                warnings.append(f"entry {i} ({key}): int32 with len {ln} / max_len {mx} (expected 4/4)")
            if len(raw) >= 4:
                value = struct.unpack_from("<I", raw)[0]
                e["value_hex"] = f"0x{value:08x}"
        elif fmt == 0x0204:
            if raw.endswith(b"\0"):
                text = raw[:-1]
            else:
                text = raw
                if ln:
                    warnings.append(f"entry {i} ({key}): utf8 value is not NUL-terminated (offset {da})")
            value = text.decode("utf-8", "replace")
            if b"\0" in text:
                e["embedded_nul"] = True
        elif fmt == 0x0004:
            try:
                value = raw.decode("utf-8")
                if "\0" in value:
                    raise UnicodeDecodeError("utf-8", raw, 0, 1, "nul")
            except UnicodeDecodeError:
                value = Blob(raw, da, f"{key} (utf8-S binary)")
        else:
            warnings.append(f"entry {i} ({key}): unknown data format 0x{fmt:04x}")
            value = Blob(raw, da, f"{key} (unknown format)")
        e["value"] = value
        pad = data[da + ln:da + max(ln, mx)]
        if pad:
            if pad.strip(b"\0"):
                e["padding"] = Blob(pad, da + ln, f"{key} padding (non-zero)")
            else:
                e["padding_zero_bytes"] = len(pad)
        cov.mark(da, min(span, max(0, len(data) - da)), f"data {key}")
        x = explain_sfo(key, value)
        if x is not None:
            e["meaning"] = x
        entries.append(e)
        if key is not None:
            values[key] = value
    keys = [e["key"] for e in entries if e["key"] is not None]
    if keys != sorted(keys):
        warnings.append("keys are not sorted alphabetically (the PSP expects sorted keys)")
    kpad = data[key_end:dt] if dt <= len(data) and dt > key_end else b""
    if kpad and not kpad.strip(b"\0"):
        cov.mark(key_end, len(kpad), "key table padding")
        hdr["key_table_padding"] = len(kpad)
    if key_end % 4 and dt == key_end:
        warnings.append(f"key table ends at {key_end}, not 4-byte aligned")
    return {"header": hdr, "entries": entries, "values": values, "errors": errors, "warnings": warnings, "cov": cov}


def sfo_summary(values: dict) -> dict:
    s = {}
    for k, name in (("TITLE", "title"), ("DISC_ID", "disc_id"), ("DISC_VERSION", "disc_version"), ("CATEGORY", "category"),
                    ("PSP_SYSTEM_VER", "firmware_required"), ("PARENTAL_LEVEL", "parental_level"), ("REGION", "region"),
                    ("DISC_NUMBER", "disc_number"), ("DISC_TOTAL", "disc_total"), ("APP_VER", "app_version"),
                    ("SAVEDATA_TITLE", "savedata_title"), ("SAVEDATA_DIRECTORY", "savedata_directory")):
        v = values.get(k)
        if isinstance(v, (str, int)):
            s[name] = f"0x{v:04x}" if k == "REGION" and isinstance(v, int) else v
    if isinstance(s.get("category"), str):
        s["category_name"] = SFO_CATEGORY.get(s["category"].strip(), "unknown")
    return s


def _sfo_rows(entries):
    rows = []
    for e in entries:
        v = e.get("value")
        rows.append({"key": e["key"], "fmt": e["fmt_name"], "len": e["len"], "max_len": e["max_len"],
                     "value": v if not isinstance(v, Blob) else f"<{len(v)} bytes binary>",
                     "meaning": e.get("meaning") if not isinstance(e.get("meaning"), dict) else ", ".join(f"{k}={v}" for k, v in e["meaning"].items())})
    return rows


def _gaps_to_unparsed(rep: Report, data: bytes, cov: Coverage, what: str, base: int = 0) -> None:
    for a, b in cov.gaps():
        chunk = data[a:b]
        rep.unparsed.append(Blob(chunk, base + a, "zero padding" if not chunk.strip(b"\0") else what))
    rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(data)}"


@register
class SfoConverter:
    id = "sfo"
    name = "PlayStation PARAM.SFO (PSF system file object)"
    extensions = (".sfo",)
    description = ("PARAM.SFO: header, index/key/data tables, every entry (utf8 / utf8-S / int32, len/max_len, padding), "
                   "known PSP keys explained (category, product code, firmware, region, parental level, attributes).")

    def sniff(self, head, path):
        return (0.95 if len(head) >= 20 else 0.8) if head[:4] == b"\0PSF" else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            s = parse_sfo(data)
        except SfoError as e:
            rep.errors.append({"converter": self.id, "offset": 0, "error": str(e)})
            rep.data = {"raw": Blob(data, 0, "not a PARAM.SFO")}
            return rep
        rep.errors.extend({"converter": self.id, **x} for x in s["errors"])
        for w in s["warnings"]:
            rep.warn(w)
        rep.data = {"header": s["header"], "entries": s["entries"], "values": s["values"]}
        rep.summary = {**sfo_summary(s["values"]), "entries": len(s["entries"]), "version": s["header"].get("version")}
        _gaps_to_unparsed(rep, data, s["cov"], "bytes outside SFO tables")
        rep.markdown_sections.append(("PARAM.SFO entries", table(_sfo_rows(s["entries"]), opts)))
        return rep


# ------------------------------------------------------------------------------ ~PSP header

PSP_HDR_SIZE = 0x150
MOD_ATTR = {0x0001: "no stop", 0x0002: "single load", 0x0004: "single start", 0x1000: "kernel", 0x0800: "VSH"}


def parse_psp_header(data: bytes, base: int = 0) -> dict:
    """``~PSP`` header (PPSSPP ``PSP_Header`` layout). Raises ValueError if truncated."""
    if data[:4] != b"~PSP":
        raise ValueError(f"missing ~PSP magic at offset {base}")
    if len(data) < PSP_HDR_SIZE:
        raise ValueError(f"truncated ~PSP header at offset {base}: need {PSP_HDR_SIZE} bytes, have {len(data)}")
    u16 = lambda o: struct.unpack_from("<H", data, o)[0]  # noqa: E731
    u32 = lambda o: struct.unpack_from("<I", data, o)[0]  # noqa: E731
    attr, comp = u16(4), u16(6)
    h = {
        "signature": "~PSP", "mod_attribute": f"0x{attr:04x}",
        "mod_attribute_flags": [n for b, n in MOD_ATTR.items() if attr & b] or ["user"],
        "comp_attribute": f"0x{comp:04x}", "compressed": bool(comp & 1),
        "module_version": f"{data[9]}.{data[8]}", "modname": data[0x0A:0x26].split(b"\0")[0].decode("latin-1"),
        "modname_raw_tail": data[0x0A:0x26].split(b"\0", 1)[1].hex() if b"\0" in data[0x0A:0x26] else "",
        "mod_version": data[0x26], "nsegments": data[0x27], "elf_size": u32(0x28), "psp_size": u32(0x2C),
        "boot_entry": f"0x{u32(0x30):08x}", "modinfo_offset": f"0x{u32(0x34):08x}", "bss_size": struct.unpack_from("<i", data, 0x38)[0],
        "seg_align": list(struct.unpack_from("<4H", data, 0x3C)), "seg_address": [f"0x{x:08x}" for x in struct.unpack_from("<4I", data, 0x44)],
        "seg_size": list(struct.unpack_from("<4i", data, 0x54)), "reserved": data[0x64:0x78].hex(),
        "devkit_version": f"0x{u32(0x78):08x}", "decrypt_mode": data[0x7C], "pad_7d": data[0x7D], "overlap_size": u16(0x7E),
        "aes_key": data[0x80:0x90].hex(), "cmac_key": data[0x90:0xA0].hex(), "cmac_header_hash": data[0xA0:0xB0].hex(),
        "comp_size": u32(0xB0), "comp_offset": u32(0xB4), "unk_b8": u32(0xB8), "unk_bc": u32(0xBC),
        "cmac_data_hash": data[0xC0:0xD0].hex(), "tag": f"0x{u32(0xD0):08x}", "sig_check": data[0xD4:0x12C].hex(),
        "sha1_hash": data[0x12C:0x140].hex(), "key_data4": data[0x140:0x150].hex(),
    }
    dk = u32(0x78)
    if dk:
        h["devkit_version_text"] = f"{dk >> 24}.{(dk >> 16) & 0xFF}{(dk >> 8) & 0xFF:x}"
    return h


@register
class PspModuleConverter:
    id = "psp-prx"
    name = "PSP encrypted module (~PSP: EBOOT.BIN / PRX)"
    extensions = (".prx",)
    description = "~PSP header (module name/attributes, sizes, segments, devkit, decrypt mode, tag, keys/hashes); encrypted payload kept raw (not decrypted)."

    def sniff(self, head, path):
        if head[:4] == b"~PSP":
            return 0.95
        if head[:4] == b"~SCE" and head[0x40:0x44] == b"~PSP":
            return 0.95
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        cov = Coverage(len(data))
        base = 0
        out = {}
        if data[:4] == b"~SCE" and data[0x40:0x44] == b"~PSP":
            out["sce_header"] = {"magic": "~SCE", "raw": Blob(data[:0x40], 0, "~SCE header")}
            cov.mark(0, 0x40, "~SCE header")
            base = 0x40
        body = data[base:]
        try:
            h = parse_psp_header(body, base)
        except ValueError as e:
            rep.errors.append({"converter": self.id, "offset": base, "error": str(e)})
            rep.data = {**out, "raw": Blob(body, base, "truncated ~PSP header")}
            return rep
        cov.mark(base, PSP_HDR_SIZE, "~PSP header")
        out["header"] = h
        psz = h["psp_size"]
        end = base + psz if psz >= PSP_HDR_SIZE else len(data)
        if psz < PSP_HDR_SIZE:
            rep.warn(f"psp_size {psz} is smaller than the header; payload taken to end of file")
        if end > len(data):
            rep.errors.append({"converter": self.id, "offset": base + 0x2C,
                               "error": f"psp_size {psz} says the module ends at {end}, file has only {len(data)} bytes (truncated)"})
            end = len(data)
        payload = data[base + PSP_HDR_SIZE:end]
        out["payload"] = Blob(payload, base + PSP_HDR_SIZE, "encrypted payload (not decrypted)")
        cov.mark(base + PSP_HDR_SIZE, len(payload), "payload")
        if end < len(data):
            out["trailing"] = Blob(data[end:], end, "bytes after psp_size")
            cov.mark(end, len(data) - end, "trailing")
        rep.data = out
        rep.summary = {"modname": h["modname"], "module_version": h["module_version"], "attributes": h["mod_attribute_flags"],
                       "elf_size": h["elf_size"], "psp_size": psz, "decrypt_mode": h["decrypt_mode"], "tag": h["tag"],
                       "compressed": h["compressed"], "payload_bytes": len(payload), "encrypted": True}
        rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(data)}"
        return rep


def psp_elf_module_info(elf: bytes) -> dict | None:
    """sceModuleInfo of a plain PSP ELF/PRX (ELF32 LE MIPS), found via its section name."""
    try:
        if elf[:4] != b"\x7fELF" or elf[4] != 1 or elf[5] != 1:
            return None
        etype, mach = struct.unpack_from("<HH", elf, 16)
        flags = struct.unpack_from("<I", elf, 36)[0]
        info = {"e_type": f"0x{etype:04x}", "kind": "PRX (relocatable PSP module)" if etype == 0xFFA0 else "static executable" if etype == 2 else "other",
                "machine": "MIPS (Allegrex)" if mach == 8 else mach, "e_flags": f"0x{flags:08x}"}
        shoff = struct.unpack_from("<I", elf, 32)[0]
        shentsize, shnum, shstrndx = struct.unpack_from("<HHH", elf, 46)
        if shoff and shentsize >= 40 and shstrndx < shnum and shoff + shnum * shentsize <= len(elf):
            def sh(i):
                return struct.unpack_from("<IIIIII", elf, shoff + i * shentsize)
            stro = sh(shstrndx)[4]
            for i in range(shnum):
                name_off, _t, _f, _a, off, size = sh(i)
                z = elf.find(b"\0", stro + name_off)
                if elf[stro + name_off:z] == b".rodata.sceModuleInfo" and size >= 52 and off + 52 <= len(elf):
                    attr, v0, v1 = struct.unpack_from("<HBB", elf, off)
                    gp, et, ee, st, se = struct.unpack_from("<5I", elf, off + 32)
                    info["module_info"] = {"offset": off, "attribute": f"0x{attr:04x}",
                                           "attribute_flags": [n for b, n in MOD_ATTR.items() if attr & b] or ["user"],
                                           "version": f"{v1}.{v0}", "name": elf[off + 4:off + 32].split(b"\0")[0].decode("latin-1"),
                                           "gp": f"0x{gp:08x}", "ent_top": f"0x{et:08x}", "ent_end": f"0x{ee:08x}",
                                           "stub_top": f"0x{st:08x}", "stub_end": f"0x{se:08x}"}
                    break
        return info
    except (struct.error, IndexError):
        return None


# ---------------------------------------------------------------------------------- DATA.PSAR

PS1_BLOCK = 0x9300  # 16 raw CD sectors
MAX_PSAR_IMAGE = 1 << 30


def _strings(b: bytes, base: int, limit: int = 32) -> list:
    out = []
    for off, enc, s in iter_strings(b, 4):
        if enc == "ascii":
            out.append({"offset": base + off, "text": s})
            if len(out) >= limit:
                break
    return out


def parse_psisoimg(data: bytes, base: int, end: int, cov: Coverage, errors: list, warnings: list) -> tuple[dict, bytes | None]:
    """One PSISOIMG section at data[base:end]. Returns (info, decompressed raw disc image or None)."""
    sec = data[base:end]
    info = {"offset": base, "magic": sec[:12].decode("latin-1")}
    cov.mark(base, 16, "PSISOIMG magic + size")
    if len(sec) >= 16:
        info["section_size_u32_0x0c"] = struct.unpack_from("<I", sec, 12)[0]
    did = sec[0x400:0x410]
    if len(did) == 16 and did.split(b"\0")[0] and all(32 <= c < 127 for c in did.split(b"\0")[0]):
        info["disc_id"] = did.split(b"\0")[0].decode("ascii")
        info["disc_id_decoded"] = decode_disc_id(info["disc_id"])
        cov.mark(base + 0x400, 16, "disc id")
    info["header_strings"] = [s for s in _strings(sec[0x410:0x4000], base + 0x410)]
    if len(sec) < 0x4000 + 32:
        errors.append({"offset": base, "error": f"PSISOIMG section too short for the block index at +0x4000 ({len(sec)} bytes)"})
        return info, None
    entries = []
    p = 0x4000
    while p + 32 <= min(len(sec), 0x100000):
        off, ln = struct.unpack_from("<IH", sec, p)
        if off == 0 and ln == 0 and entries:
            break
        entries.append((off, ln, sec[p + 6:p + 32]))
        p += 32
    cov.mark(base + 0x4000, p - 0x4000, "PSISOIMG block index")
    info["index"] = {"offset": base + 0x4000, "entries": len(entries), "raw": Blob(sec[0x4000:p], base + 0x4000, "index (32-byte entries: u32 offset, u16 length, 26 bytes flags/hash)")}
    noncontig = sum(1 for i in range(1, len(entries)) if entries[i][0] != entries[i - 1][0] + entries[i - 1][1])
    if noncontig:
        warnings.append(f"PSISOIMG @{base}: {noncontig} index entries are not contiguous with the previous block")
    stored = sum(1 for e in entries if e[1] == PS1_BLOCK)
    info["index"].update(stored_blocks=stored, deflate_blocks=len(entries) - stored,
                         compressed_bytes=sum(e[1] for e in entries), first_entries=[{"offset": o, "length": ln} for o, ln, _ in entries[:16]])
    iso0 = 0x100000
    if len(entries) * PS1_BLOCK > MAX_PSAR_IMAGE:
        warnings.append(f"PS1 image of {len(entries) * PS1_BLOCK} bytes exceeds the {MAX_PSAR_IMAGE}-byte limit; not decompressed")
        return info, None
    parts, bad = [], 0
    for i, (off, ln, _) in enumerate(entries):
        a = iso0 + off
        blk = sec[a:a + ln]
        if a + ln > len(sec):
            errors.append({"offset": base + a, "error": f"PS1 block {i}: {ln} bytes at +{a} run past the end of the section"})
            bad += 1
            parts.append(bytes(PS1_BLOCK))
            continue
        cov.mark(base + a, ln, f"PS1 block {i}")
        if ln == PS1_BLOCK:
            parts.append(blk)
            continue
        try:
            d = zlib.decompressobj(-15)
            out = d.decompress(blk, PS1_BLOCK)
            if len(out) != PS1_BLOCK:
                raise zlib.error(f"inflated to {len(out)} bytes, expected {PS1_BLOCK}")
            parts.append(out)
        except zlib.error as e:
            bad += 1
            if bad <= 20:
                errors.append({"offset": base + a, "error": f"PS1 block {i}: inflate failed ({e}) - encrypted or damaged"})
            parts.append(bytes(PS1_BLOCK))
    info["blocks_failed"] = bad
    if bad == len(entries):
        info["note"] = "no block could be inflated: image is encrypted (official PSN eboot) or not a PS1 image"
        return info, None
    img = b"".join(parts)
    info["image_bytes"] = len(img)
    info["image_sha256"] = hashlib.sha256(img).hexdigest()
    info["image_raw_sync"] = img[:12] == b"\x00" + b"\xff" * 10 + b"\x00"
    sd = data.find(b"STARTDAT", base + iso0, end)
    if sd >= 0 and sd + 24 <= end:
        a, b, hs, ds = struct.unpack_from("<4I", data, sd + 8)
        st = {"offset": sd, "u32_08": a, "u32_0c": b, "header_size": hs, "data_size": ds}
        cov.mark(sd, 24, "STARTDAT header")
        png = data.find(b"\x89PNG\r\n\x1a\n", sd, min(end, sd + 0x200))
        if png >= 0:
            iend = data.find(b"IEND", png, end)
            pend = iend + 8 if iend >= 0 else end
            st["png_offset"], st["png_size"] = png, pend - png
        info["startdat"] = st
    return info, img


def parse_psar(data: bytes) -> tuple[dict, list, Coverage, list, list]:
    """Returns (info, [(name, image bytes)], coverage, errors, warnings)."""
    cov = Coverage(len(data))
    errors, warnings, images = [], [], []
    if data[:16] == b"PSTITLEIMG000000":
        cov.mark(0, 16, "PSTITLEIMG magic")
        offs = list(struct.unpack_from("<25I", data, 0x200)) if len(data) >= 0x264 else []
        cov.mark(0x200, 100, "disc start offsets")
        gid = data[0x264:0x274].split(b"\0")[0].decode("latin-1")
        cov.mark(0x264, 16, "game id")
        discs = [o for o in offs if o]
        info = {"kind": "PSTITLEIMG (multi-disc PS1 classic)", "game_id": gid, "disc_offsets": discs,
                "header_strings": _strings(data[0x274:0x400], 0x274), "discs": []}
        for k, o in enumerate(discs):
            nxt = discs[k + 1] if k + 1 < len(discs) else len(data)
            if o >= len(data) or data[o:o + 12] != b"PSISOIMG0000":
                errors.append({"offset": 0x200 + 4 * k, "error": f"disc {k + 1}: offset {o} does not point at a PSISOIMG section"})
                continue
            d, img = parse_psisoimg(data, o, nxt, cov, errors, warnings)
            info["discs"].append(d)
            if img is not None:
                images.append((f"disc{k + 1}.bin", img, d))
        return info, images, cov, errors, warnings
    if data[:12] == b"PSISOIMG0000":
        d, img = parse_psisoimg(data, 0, len(data), cov, errors, warnings)
        info = {"kind": "PSISOIMG (single-disc PS1 classic)", **d}
        if img is not None:
            images.append(("disc1.bin", img, info))
        return info, images, cov, errors, warnings
    if data[:8] == b"NPUMDIMG":
        cov.mark(0, 8, "NPUMDIMG magic")
        info = {"kind": "NPUMDIMG (PSN PSP game image, encrypted)", "header_strings": _strings(data[8:0x100], 8),
                "note": "content is encrypted with per-title keys; kept raw"}
        return info, images, cov, errors, warnings
    return {"kind": "unrecognised (encrypted or unknown DATA.PSAR)", "magic_hex": data[:16].hex()}, images, cov, errors, warnings


@register
class PsarConverter:
    id = "psar"
    name = "PSP DATA.PSAR (PS1 classic PSISOIMG / PSTITLEIMG, NPUMDIMG)"
    extensions = (".psar",)
    description = "PS1 classic disc images inside EBOOT.PBP: disc ids, block index, unencrypted blocks inflated and the raw disc image converted (ISO 9660); NPUMDIMG recognised."

    def sniff(self, head, path):
        if head[:12] == b"PSISOIMG0000" or head[:16] == b"PSTITLEIMG000000":
            return 0.9
        return 0.7 if head[:8] == b"NPUMDIMG" else 0.0

    def convert(self, data, path, opts) -> Report:
        from .containers import convert_child
        rep = Report(self.id, self.name)
        info, images, cov, errors, warnings = parse_psar(data)
        rep.errors.extend({"converter": self.id, **e} for e in errors)
        for w in warnings:
            rep.warn(w)
        for name, img, d in images:
            d["child"] = len(rep.children)
            rep.children.append(convert_child(img, f"{path}!/{name}", opts))
            st = d.get("startdat")
            if st and "png_offset" in st:
                cov.mark(st["png_offset"], st["png_size"], "STARTDAT PNG")
                st["png_child"] = len(rep.children)
                rep.children.append(convert_child(data[st["png_offset"]:st["png_offset"] + st["png_size"]], f"{path}!/STARTDAT.PNG", opts))
        rep.data = info
        rep.summary = {"kind": info["kind"], "discs": len(images)}
        for k in ("game_id", "disc_id"):
            if info.get(k):
                rep.summary[k] = info[k]
        _gaps_to_unparsed(rep, data, cov, "PSAR bytes not decoded")
        return rep


# ------------------------------------------------------------------------------------- PBP

PBP_SECTIONS = ("PARAM.SFO", "ICON0.PNG", "ICON1.PMF", "PIC0.PNG", "PIC1.PNG", "SND0.AT3", "DATA.PSP", "DATA.PSAR")
PBP_HDR = 0x28


def classify_data_psp(b: bytes) -> str:
    if not b:
        return "absent"
    if b[:4] == b"~PSP" or (b[:4] == b"~SCE" and b[0x40:0x44] == b"~PSP"):
        return "~PSP encrypted module"
    if b[:4] == b"\x7fELF":
        return "plain ELF (unencrypted homebrew)"
    return "unknown"


def classify_psar(b: bytes) -> str:
    if not b:
        return "absent"
    for magic, name in ((b"PSTITLEIMG000000", "PSTITLEIMG"), (b"PSISOIMG0000", "PSISOIMG"), (b"NPUMDIMG", "NPUMDIMG")):
        if b.startswith(magic):
            return name
    return "unrecognised"


@register
class PbpConverter:
    id = "pbp"
    name = "PSP PBP package (EBOOT.PBP)"
    extensions = (".pbp",)
    description = ("PBP header + 8 sections (PARAM.SFO, ICON0/ICON1/PIC0/PIC1/SND0, DATA.PSP ~PSP or ELF, DATA.PSAR "
                   "PS1 PSISOIMG/PSTITLEIMG), every section converted as a child.")

    def sniff(self, head, path):
        return (0.95 if len(head) >= PBP_HDR else 0.8) if head[:4] == b"\0PBP" else 0.0

    def convert(self, data, path, opts) -> Report:
        from .containers import convert_child
        rep = Report(self.id, self.name)
        if len(data) < PBP_HDR or data[:4] != b"\0PBP":
            rep.errors.append({"converter": self.id, "offset": 0, "error": f"PBP header needs {PBP_HDR} bytes with '\\0PBP' magic; file has {len(data)} bytes"})
            rep.data = {"raw": Blob(data, 0, "not a PBP")}
            return rep
        cov = Coverage(len(data))
        cov.mark(0, PBP_HDR, "PBP header")
        ver = struct.unpack_from("<I", data, 4)[0]
        offs = list(struct.unpack_from("<8I", data, 8))
        hdr = {"magic": "\\0PBP", "version": f"{ver >> 16}.{ver & 0xFFFF}", "version_raw": f"0x{ver:08x}",
               "offsets": dict(zip(PBP_SECTIONS, offs))}
        secs = []
        for i, name in enumerate(PBP_SECTIONS):
            start = offs[i]
            end = offs[i + 1] if i < 7 else len(data)
            e = {"name": name, "offset": start, "header_field_offset": 8 + 4 * i}
            if start < PBP_HDR:
                rep.errors.append({"converter": self.id, "offset": 8 + 4 * i, "error": f"{name} offset {start} points inside the PBP header"})
            if start > len(data):
                rep.errors.append({"converter": self.id, "offset": 8 + 4 * i, "error": f"{name} offset {start} is past the end of the file ({len(data)} bytes; truncated?)"})
                start = len(data)
            if end > len(data):
                end = len(data)
            if end < start:
                rep.errors.append({"converter": self.id, "offset": 8 + 4 * (i + 1),
                                   "error": f"{name}: next section offset {offs[i + 1] if i < 7 else end} is before its start {start} (offsets must not decrease)"})
                end = start
            body = data[start:end]
            e["size"] = len(body)
            if body:
                e["sha256"] = hashlib.sha256(body).hexdigest()
                cov.mark(start, len(body), name)
                if name == "DATA.PSP":
                    e["kind"] = classify_data_psp(body)
                    mi = psp_elf_module_info(body) if body[:4] == b"\x7fELF" else None
                    if mi:
                        e["psp_elf"] = mi
                elif name == "DATA.PSAR":
                    e["kind"] = classify_psar(body)
                child = convert_child(body, f"{path}!/{name}", opts)
                e["child"] = len(rep.children)
                e["detected"] = child.format_id
                rep.children.append(child)
            else:
                e["present"] = False
            secs.append(e)
        sfo = {}
        if secs[0]["size"]:
            try:
                ps = parse_sfo(data[offs[0]:offs[0] + secs[0]["size"]])
                sfo = sfo_summary(ps["values"])
            except SfoError as ex:
                rep.warn(f"PARAM.SFO section: {ex}")
        else:
            rep.warn("PBP has no PARAM.SFO section")
        rep.data = {"header": hdr, "sections": secs}
        rep.summary = {**{k: v for k, v in sfo.items() if k in ("title", "disc_id", "category", "category_name", "firmware_required", "disc_version")},
                       "version": hdr["version"], "sections_present": [s["name"] for s in secs if s["size"]],
                       "data_psp": secs[6].get("kind", "absent"), "data_psar": secs[7].get("kind", "absent")}
        _gaps_to_unparsed(rep, data, cov, "bytes outside PBP sections")
        rep.markdown_sections.append(("PBP sections", table([{k: s.get(k) for k in ("name", "offset", "size", "detected", "kind")} for s in secs], opts)))
        return rep


# -------------------------------------------------------------------------------- CSO / ZSO

IN_MEMORY_LIMIT = 256 << 20  # larger images are decompressed into a temp file + mmap
MAX_IMAGE_BYTES = 8 << 30  # beyond this the image is indexed/validated but not decompressed
MAX_LISTED = 200


class _Sink:
    """Decompressed image: bytearray in memory, or a temp file mapped afterwards."""

    def __init__(self, size: int):
        self.size = size
        self.file = None
        self.buf = None
        self.map = None
        self.sha = hashlib.sha256()
        if size > IN_MEMORY_LIMIT:
            self.file = tempfile.TemporaryFile(prefix="a2t-cso-")
        else:
            self.buf = bytearray()

    def write(self, b: bytes) -> None:
        self.sha.update(b)
        if self.file is not None:
            self.file.write(b)
        else:
            self.buf += b

    def result(self):
        if self.file is None:
            return bytes(self.buf)
        self.file.flush()
        if self.size == 0:
            return b""
        self.map = mmap.mmap(self.file.fileno(), 0, access=mmap.ACCESS_READ)
        return self.map

    def close(self) -> None:
        if self.map is not None:
            try:
                self.map.close()
            except BufferError:  # a view is still alive somewhere; let GC unmap it
                pass
        if self.file is not None:
            self.file.close()


def parse_ciso(data: bytes, decompress: bool = True, sink: _Sink | None = None) -> dict:
    """Header + index + (optionally) every block streamed into ``sink``."""
    errors, warnings = [], []
    cov = Coverage(len(data))
    if len(data) < 24 or data[:4] not in (b"CISO", b"ZISO"):
        raise ValueError("not a CSO/ZSO image (missing CISO/ZISO magic or header shorter than 24 bytes)")
    magic = data[:4].decode()
    hsize, usize, bs, ver, shift = struct.unpack_from("<IQIBB", data, 4)
    unused = data[22:24]
    hdr = {"magic": magic, "header_size": hsize, "uncompressed_size": usize, "block_size": bs, "version": ver,
           "index_shift": shift, "alignment": 1 << shift, "unused": unused.hex()}
    cov.mark(0, 24, "header")
    fmt = "ZSO (LZ4)" if magic == "ZISO" else f"CSO v{ver}" + (" (deflate + LZ4)" if ver == 2 else " (deflate)")
    hdr["format"] = fmt
    if hsize not in (0x18, 0):
        warnings.append(f"header_size {hsize} (offset 4) is not 0x18")
    if magic == "CISO" and ver == 2:
        if hsize != 0x18:
            errors.append({"offset": 4, "error": f"CSO v2 requires header_size 0x18, found {hsize}"})
        if unused != b"\0\0":
            errors.append({"offset": 22, "error": "CSO v2 requires the two unused header bytes to be 0"})
    elif ver > 2:
        warnings.append(f"unknown version {ver} (offset 20)")
    if bs == 0 or bs & (bs - 1) or bs < 512:
        errors.append({"offset": 16, "error": f"block_size {bs} is not a power of two >= 512"})
        return {"header": hdr, "errors": errors, "warnings": warnings, "cov": cov, "blocks": 0}
    nblocks = -(-usize // bs)
    hdr["blocks"] = nblocks
    idx_len = 4 * (nblocks + 1)
    if 24 + idx_len > len(data):
        errors.append({"offset": 24, "error": f"block index needs {idx_len} bytes ({nblocks + 1} entries), only {len(data) - 24} left (truncated)"})
        return {"header": hdr, "errors": errors, "warnings": warnings, "cov": cov, "blocks": nblocks, "index_truncated": True}
    idx = struct.unpack_from(f"<{nblocks + 1}I", data, 24)
    cov.mark(24, idx_len, "block index")
    first = (idx[0] & 0x7FFFFFFF) << shift
    if first < 24 + idx_len:
        errors.append({"offset": 24, "error": f"first block offset {first} lies inside the header/index (ends at {24 + idx_len})"})
    else:
        pad = data[24 + idx_len:first]
        if pad and not pad.strip(b"\0"):
            cov.mark(24 + idx_len, len(pad), "index alignment padding")
    last = (idx[-1] & 0x7FFFFFFF) << shift
    if idx[-1] & 0x80000000 and magic == "CISO" and ver == 2:
        errors.append({"offset": 24 + 4 * nblocks, "error": "CSO v2: the final index entry must not have the high bit set"})
    if last > len(data):
        errors.append({"offset": 24 + 4 * nblocks, "error": f"final index entry points to {last}, past the end of the file ({len(data)}): truncated image"})
    elif last < len(data):
        warnings.append(f"{len(data) - last} bytes after the end of the last block (offset {last})")
    stats = {"plain": 0, "deflate": 0, "lz4": 0, "failed": 0, "nonzero_padding_blocks": 0, "padding_bytes": 0}
    anomalies, padding_blobs = [], []
    lz4_impl = set()
    do = decompress and sink is not None
    for i in range(nblocks):
        raw, nxt = idx[i], idx[i + 1]
        pos = (raw & 0x7FFFFFFF) << shift
        end = (nxt & 0x7FFFFFFF) << shift
        flag = bool(raw & 0x80000000)
        want = min(bs, usize - i * bs)
        region_len = end - pos
        if magic == "ZISO":
            method = "plain" if flag else "lz4"
        elif ver == 2:
            method = "plain" if region_len >= bs else ("lz4" if flag else "deflate")
        else:
            method = "plain" if flag else "deflate"
        problem = None
        if end < pos:
            problem = f"index entry {i + 1} ({end}) is below entry {i} ({pos}): offsets must increase"
        elif end > len(data):
            problem = f"block data {pos}..{end} runs past the end of the file ({len(data)})"
        elif method == "plain" and region_len < want:
            problem = f"plain block has {region_len} bytes, needs {want}"
        out = None
        if problem is None:
            region = data[pos:end]
            cov.mark(pos, region_len, f"block {i}")
            try:
                if method == "plain":
                    out, used = region[:want], want
                elif method == "deflate":
                    d = zlib.decompressobj(-15)
                    out = d.decompress(region, want + 1)
                    if len(out) != want:
                        raise zlib.error(f"inflated to {'more than ' + str(want) if len(out) > want else len(out)} bytes, expected {want}")
                    used = region_len - len(d.unused_data) if d.eof else region_len
                else:
                    out, used, impl = lz4_decompress(region, want)
                    lz4_impl.add(impl)
                    if len(out) != want:
                        raise Lz4Error(f"decoded {len(out)} bytes, expected {want}")
                stats[method] += 1
                padb = region[used:]
                stats["padding_bytes"] += len(padb)
                if padb.strip(b"\0"):
                    stats["nonzero_padding_blocks"] += 1
                    if len(padding_blobs) < MAX_LISTED:
                        padding_blobs.append(Blob(padb, pos + used, f"block {i} padding (non-zero)"))
            except (zlib.error, Lz4Error) as e:
                problem = f"{method} decompression failed: {e}"
                out = None
        if problem is not None:
            stats["failed"] += 1
            if len(anomalies) < MAX_LISTED:
                anomalies.append({"block": i, "index_offset": 24 + 4 * i, "data_offset": pos, "stored_length": region_len, "method": method, "error": problem})
            if stats["failed"] <= 20:
                errors.append({"offset": pos, "error": f"block {i}: {problem}"})
            out = bytes(want)
        if do:
            sink.write(out)
    if stats["failed"] > 20:
        errors.append({"offset": None, "error": f"... {stats['failed'] - 20} more failing blocks (see blocks_with_errors)"})
    sample = []
    for i in range(min(nblocks, 32)):
        raw = idx[i]
        sample.append({"block": i, "raw": f"0x{raw:08x}", "flag": bool(raw & 0x80000000), "offset": (raw & 0x7FFFFFFF) << shift,
                       "stored_length": ((idx[i + 1] & 0x7FFFFFFF) - (raw & 0x7FFFFFFF)) << shift})
    return {"header": hdr, "errors": errors, "warnings": warnings, "cov": cov, "blocks": nblocks, "stats": stats,
            "index_raw": Blob(data[24:24 + idx_len], 24, "block index (u32 LE: bit 31 flag, bits 0-30 offset >> index_shift)"),
            "index_first_entries": sample, "blocks_with_errors": anomalies, "padding_blobs": padding_blobs,
            "lz4_decoder": sorted(lz4_impl), "data_end": last}


def decompress_ciso(data: bytes) -> tuple[bytes, dict]:
    """Convenience: whole decompressed image (in memory) + parse info."""
    sink = _Sink(0)
    info = parse_ciso(data, True, sink)
    return bytes(sink.buf), info


@register
class CsoConverter:
    id = "cso"
    name = "CSO / ZSO compressed disc image (CISO v1/v2, ZISO)"
    extensions = (".cso", ".ciso", ".zso")
    description = ("CISO/ZISO header, block index (index_shift alignment, plain/LZ4 flag bit, sizes, consistency), every block "
                   "inflated (deflate) or LZ4-decoded, the ISO converted as a child (PSP UMD summary via the ISO 9660 converter).")

    def sniff(self, head, path):
        if head[:4] in (b"CISO", b"ZISO") and len(head) >= 24:
            bs = struct.unpack_from("<I", head, 16)[0]
            return 0.95 if bs and not bs & (bs - 1) else 0.6
        return 0.0

    def convert(self, data, path, opts) -> Report:
        from .containers import convert_child
        rep = Report(self.id, self.name)
        try:
            usize = struct.unpack_from("<Q", data, 8)[0]
        except struct.error:
            usize = 0
        too_big = usize > MAX_IMAGE_BYTES
        sink = None if too_big else _Sink(usize)
        try:
            try:
                info = parse_ciso(data, not too_big, sink)
            except ValueError as e:
                rep.errors.append({"converter": self.id, "offset": 0, "error": str(e)})
                rep.data = {"raw": Blob(data, 0, "not a CSO/ZSO image")}
                return rep
            if too_big:
                rep.warn(f"uncompressed size {usize} exceeds MAX_IMAGE_BYTES ({MAX_IMAGE_BYTES}); index checked, blocks not decompressed")
            rep.errors.extend({"converter": self.id, **e} for e in info["errors"])
            for w in info["warnings"]:
                rep.warn(w)
            hdr, st = info["header"], info.get("stats") or {}
            rep.data = {"header": hdr, "index": info.get("index_raw"), "index_first_entries": info.get("index_first_entries"),
                        "block_stats": st, "blocks_with_errors": info.get("blocks_with_errors"),
                        "nonzero_block_padding": info.get("padding_blobs")}
            if info.get("lz4_decoder"):
                rep.data["lz4_decoder"] = info["lz4_decoder"]
            rep.summary = {"format": hdr["format"], "uncompressed_size": hdr["uncompressed_size"], "block_size": hdr["block_size"],
                           "blocks": info.get("blocks"), "index_shift": hdr["index_shift"], "compressed_size": len(data),
                           "ratio": round(len(data) / hdr["uncompressed_size"], 4) if hdr["uncompressed_size"] else None}
            for k in ("plain", "deflate", "lz4", "failed"):
                if st.get(k):
                    rep.summary[f"{k}_blocks"] = st[k]
            rep.summary["index_consistent"] = not info["errors"]
            if sink is not None and not info.get("index_truncated") and "stats" in info:
                img = sink.result()
                rep.summary["decompressed_sha256"] = sink.sha.hexdigest()
                rep.summary["decompressed_in"] = "temp file (mmap)" if sink.file is not None else "memory"
                base = os.path.splitext(os.path.basename(path))[0] or "image"
                child = convert_child(img, f"{path}!/{base}.iso", opts)
                rep.children.append(child)
                rep.summary["image_detected"] = child.format_id
                if child.summary.get("psp"):
                    rep.summary["psp"] = child.summary["psp"]
                del img
            _gaps_to_unparsed(rep, data, info["cov"], "bytes outside CSO header/index/blocks")
            rep.markdown_sections.append(("Block index (first entries)", table(info.get("index_first_entries") or [], opts)))
            return rep
        finally:
            if sink is not None:
                sink.close()


# --------------------------------------------------------------------------------- UMD disc

PSP_PATHS = {
    "/UMD_DATA.BIN": "disc header: product code, disc key/hash, disc number, content type",
    "/PSP_GAME/PARAM.SFO": "game metadata (PARAM.SFO)",
    "/PSP_GAME/ICON0.PNG": "XMB icon (144x80)",
    "/PSP_GAME/ICON1.PMF": "XMB animated icon (PSMF)",
    "/PSP_GAME/PIC0.PNG": "XMB info overlay",
    "/PSP_GAME/PIC1.PNG": "XMB background (480x272)",
    "/PSP_GAME/SND0.AT3": "XMB background music (ATRAC3)",
    "/PSP_GAME/SYSDIR/EBOOT.BIN": "main executable (normally ~PSP encrypted)",
    "/PSP_GAME/SYSDIR/BOOT.BIN": "unencrypted executable copy (often zero-filled; unused by retail firmware)",
    "/PSP_GAME/SYSDIR/UPDATE/EBOOT.BIN": "bundled system software update",
    "/PSP_GAME/SYSDIR/UPDATE/PARAM.SFO": "update metadata",
    "/PSP_GAME/SYSDIR/UPDATE/DATA.BIN": "update data",
    "/PSP_GAME/USRDIR": "game data directory",
    "/PSP_GAME/INSDIR": "data-install files",
    "/UMD_VIDEO": "UMD video content",
    "/UMD_AUDIO": "UMD audio content",
}
KEEP_BODIES = {"/UMD_DATA.BIN", "/PSP_GAME/PARAM.SFO", "/PSP_GAME/SYSDIR/UPDATE/PARAM.SFO"}


def parse_umd_data(b: bytes) -> dict:
    end = b.find(b"\0")
    text = b[:end if end >= 0 else len(b)].decode("latin-1")
    parts = text.split("|")
    d = {"text": text, "fields": parts}
    names = ["disc_id", "disc_key_or_hash", "disc_number", "content_type"]
    for i, name in enumerate(names):
        if i < len(parts):
            d[name] = parts[i]
    if d.get("disc_id"):
        d["disc_id_decoded"] = decode_disc_id(d["disc_id"])
    if d.get("content_type"):
        d["content_type_meaning"] = {"G": "game", "V": "video (inferred)", "A": "audio (inferred)"}.get(d["content_type"], "unknown")
    d["note"] = "field 2 (16 hex digits) is undocumented; field 3 is the disc number (0001 = disc 1)"
    tail = b[len(text):]
    if tail:
        d["trailing_bytes"] = len(tail)
        if tail.strip(b"\0"):
            d["trailing"] = Blob(tail, len(text), "UMD_DATA.BIN bytes after the text")
    return d


def psp_disc_info(pvd: dict, listing: list, bodies: dict, dirs: list) -> dict | None:
    paths = {x["path"].upper(): x for x in listing}
    dir_paths = {d["path"].upper() for d in dirs}
    by = []
    if (pvd.get("system_id") or "").strip() == "PSP GAME":
        by.append("system_id 'PSP GAME'")
    if "/UMD_DATA.BIN" in paths:
        by.append("UMD_DATA.BIN")
    if "/PSP_GAME" in dir_paths or any(p.startswith("/PSP_GAME/") for p in paths):
        by.append("PSP_GAME/")
    if "/UMD_VIDEO" in dir_paths:
        by.append("UMD_VIDEO/")
    if not by:
        return None
    info = {"detected_by": by, "system_id": pvd.get("system_id"), "volume_id": pvd.get("volume_id"), "application_id": pvd.get("application_id")}
    checks = []
    if "/UMD_DATA.BIN" in bodies:
        info["umd_data"] = parse_umd_data(bodies["/UMD_DATA.BIN"])
    sfo_vals = None
    if "/PSP_GAME/PARAM.SFO" in bodies:
        try:
            ps = parse_sfo(bodies["/PSP_GAME/PARAM.SFO"])
            sfo_vals = ps["values"]
            info["param_sfo"] = sfo_summary(sfo_vals)
            if ps["errors"]:
                checks.append(f"PARAM.SFO has {len(ps['errors'])} structural errors (see its child report)")
        except SfoError as e:
            checks.append(f"PSP_GAME/PARAM.SFO: {e}")
    elif "PSP_GAME/" in by:
        checks.append("PSP_GAME/PARAM.SFO is missing")
    if "/UMD_DATA.BIN" not in paths and "PSP_GAME/" in by:
        checks.append("UMD_DATA.BIN is missing (some dumps omit it)")
    sfo = info.get("param_sfo", {})
    umd = info.get("umd_data", {})
    did_sfo = str(sfo.get("disc_id", "")).replace("-", "")
    did_umd = str(umd.get("disc_id", "")).replace("-", "")
    if did_sfo and did_umd:
        info["disc_id_match"] = did_sfo == did_umd
        if did_sfo != did_umd:
            checks.append(f"DISC_ID in PARAM.SFO ({did_sfo}) differs from UMD_DATA.BIN ({did_umd})")
    layout = []
    for p, role in PSP_PATHS.items():
        x = paths.get(p)
        if x:
            row = {"path": x["path"], "role": role, "size": x["size"], "offset": x["offset"], "detected": x.get("detected")}
            if x.get("zero_filled"):
                row["zero_filled"] = True
            layout.append(row)
        elif p in dir_paths:
            n = sum(1 for q in paths if q.startswith(p + "/"))
            layout.append({"path": p, "role": role, "files": n})
    info["layout"] = layout
    info["checks"] = checks
    disc_id = sfo.get("disc_id") or umd.get("disc_id")
    cat = sfo.get("category")
    kind = "UMD video" if "UMD_VIDEO/" in by or cat == "UV" else "UMD audio" if cat == "UA" else "UMD game"
    info["summary"] = {k: v for k, v in (("platform", f"Sony PSP ({kind})"), ("title", sfo.get("title")), ("disc_id", disc_id),
                                         ("disc_version", sfo.get("disc_version")), ("app_version", sfo.get("app_version")),
                                         ("category", cat),
                                         ("region", sfo.get("region")), ("firmware_required", sfo.get("firmware_required")),
                                         ("parental_level", sfo.get("parental_level")),
                                         ("umd_content_type", umd.get("content_type")), ("disc_number", umd.get("disc_number")))
                       if v is not None}
    if disc_id:
        dd = decode_disc_id(str(disc_id))
        if dd:
            info["summary"]["disc_id_region"] = dd.get("region")
    return info
