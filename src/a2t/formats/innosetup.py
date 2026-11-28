"""Inno Setup installers (setup.exe built by ISCC): decoded structure, installed files as children.

Layout of a single-file setup.exe (Inno Setup 5.1.5+):

* SetupLdr offset table (RCDATA resource 11111, ID ``rDlPtS\\xcd\\xe6\\xd7{\\x0b*``): revision, total size, offsets of
  the compressed setup.e32 (the real Setup program), setup-0 (headers) and setup-1 (file data), table CRC32.
  Revision 2 (Inno Setup 6.5+) widens the offsets to 64 bits.
* 6.5+: after the ID a CRC32-protected TSetupEncryptionHeader (none / files / full, KDF salt + iterations, nonce).
* setup-0: the 64-byte ``Inno Setup Setup Data (x.y.z)`` ID, then two compressed blocks — [crc32 of the next 5 / 9
  bytes] [stored size, 32-bit (64-bit from 6.7.0)][compressed flag] followed by CRC32-protected 4 KiB chunks holding an LZMA1 (zlib before 4.1.6)
  stream. Block 1: TSetupHeader, languages, custom messages, permissions, types, components, tasks, dirs, files,
  icons, ini, registry, install/uninstall delete, run / uninstall run entries, wizard images, decompressor DLL.
  Block 2: file location (data) entries. Records are Delphi packed records: their String fields (UTF-16LE in
  Unicode builds) and AnsiString fields first, length-prefixed, then the fixed part; the fixed layout depends on
  the setup data version, which is why each record reader below is version-conditional.
* setup-1: ``zlb\\x1a`` chunks (LZMA1 / LZMA2 / zlib / bzip2 / stored, solid chunks hold several files); a file is
  (chunk, offset in the decompressed chunk, size), optionally passed through the x86 CALL/JMP address filter, and
  verified with its stored SHA-256 / SHA-1 / MD5 / CRC32.

Record layouts follow innoextract's loaders (5.x – 6.4.0.1) and Inno Setup's own Shared.Struct.pas (+ the readers
in Setup.MainFunc.pas / Compression.Base.pas) at the jrsoftware/issrc tags for 6.4.2 and every later setup data
version: 6.5.0 (TSetupEncryptionHeader before block 1, [ISSigKeys] entries, 15-string file entries with a
TSetupFileVerification, 7-Zip DLL), 6.5.2 (64-bit chunk offsets, image back colours), 6.6.0 (dark-style images +
colours, 4-string languages), 6.6.1 (image opacity, count -1 = same images), 6.7.0 (UsePrevious* strings, 57-bit
option sets, 64-bit block sizes, back images, Byte levels), 7.0.0.1 ([Run] OnLog), 7.0.0.3 (CompiledCodeVersion,
per-entry Bitness instead of 32bit / 64bit flags), 7.1.1 (no BaseFilename), 7.2.0 (zstd, no PowerUser privileges).
Decoded: 4.2.2 – 6.4.x (ANSI and Unicode; pre-5.5 branches transcribed from innoextract) and the IDs in NEW_DECODED. Older and unknown newer installers get the
loader table, version and block checks with an explicit warning instead of a guessed decode."""
from __future__ import annotations

import bz2
import datetime
import hashlib
import lzma
import re
import struct
import zlib

from .. import budget
from ..markdown import table

LDR_IDS = {
    b"rDlPtS02\x87eVx": (1, 2, 10), b"rDlPtS04\x87eVx": (4, 0, 0), b"rDlPtS05\x87eVx": (4, 0, 3),
    b"rDlPtS06\x87eVx": (4, 0, 10), b"rDlPtS07\x87eVx": (4, 1, 6),
    b"rDlPtS\xcd\xe6\xd7{\x0b*": (5, 1, 5), b"nS5W7dT\x83\xaa\x1b\x0fj": (5, 1, 5),
}
_LDR_RE = re.compile(b"rDlPtS|nS5W7dT")
MIN_DECODED = (4, 2, 2, 0)
MAX_DECODED = (6, 4, 99, 99)
# Newer setup data versions whose layouts were transcribed from Shared.Struct.pas (issrc tags) and verified on real
# ISCC builds / Inno Setup's own setups; any other newer ID stays guarded (loader, ID, blocks, header strings only).
NEW_DECODED = {(6, 5, 0, 0): "6.5.0 - 6.5.1", (6, 5, 2, 0): "6.5.2 - 6.5.4", (6, 6, 0, 0): "6.6.0",
               (6, 6, 1, 0): "6.6.1", (6, 7, 0, 0): "6.7.0 - 6.7.4, 7.0.0 preview 1",
               (7, 0, 0, 1): "7.0.0 previews 2 - 3", (7, 0, 0, 3): "7.0.0 beta - 7.1.0", (7, 1, 1, 0): "7.1.1",
               (7, 2, 0, 0): "7.2.0 preview 1"}


class InnoError(ValueError):
    pass


def _v4(t):
    t = tuple(t) + (0,) * (4 - len(t))
    return t[:4]


def _vs(t) -> str:
    t = _v4(t)
    return ".".join(str(x) for x in (t if t[3] else t[:3]))


# ----------------------------------------------------------------------------------------------------- loader table
def find_loader(data: bytes):
    """-> dict for the first SetupLdr offset table whose CRC verifies (else the first one found), or None."""
    first = None
    for m in _LDR_RE.finditer(data):
        o = m.start()
        mid = bytes(data[o:o + 12])
        if mid not in LDR_IDS:
            continue
        try:
            t = parse_loader(data, o)
        except (struct.error, InnoError):
            continue
        if t.get("crc_ok") is not False:
            return t
        s0 = t.get("setup0_offset") or 0
        if not bytes(data[s0:s0 + 13]).startswith((b"Inno Setup", b"My Inno Setup")):
            continue  # bad CRC and no setup data where it points: the ID bytes are just a constant in code
        first = first or t
    return first


def parse_loader(data: bytes, o: int) -> dict:
    mid = bytes(data[o:o + 12])
    lv = LDR_IDS[mid]
    t = {"offset": o, "id": mid.hex(), "loader_version": _vs(lv)}
    p = o + 12
    if lv >= (5, 1, 5):
        rev = struct.unpack_from("<I", data, p)[0]
        t["revision"] = rev
        if rev == 2:
            (t["total_size"], t["exe_offset"], t["exe_uncompressed_size"], t["exe_crc32"], t["setup0_offset"],
             t["setup1_offset"], t["reserved"], stored) = struct.unpack_from("<qqIIqqII", data, p + 4)
            end = p + 4 + 44
        elif rev == 1:
            (t["total_size"], t["exe_offset"], t["exe_uncompressed_size"], t["exe_crc32"], t["setup0_offset"],
             t["setup1_offset"], stored) = struct.unpack_from("<7I", data, p + 4)
            end = p + 4 + 24
        else:
            raise InnoError(f"unknown SetupLdr offset table revision {rev}")
    else:
        f = []
        q = p
        names = ["total_size", "exe_offset"] + (["exe_compressed_size"] if lv < (4, 1, 6) else []) + \
                ["exe_uncompressed_size", "exe_crc32" if lv >= (4, 0, 3) else "exe_adler32"] + \
                (["messages_offset"] if lv < (4, 0, 0) else []) + ["setup0_offset", "setup1_offset"]
        for _ in names:
            f.append(struct.unpack_from("<I", data, q)[0])
            q += 4
        t.update(zip(names, f))
        stored = struct.unpack_from("<I", data, q)[0] if lv >= (4, 0, 10) else None
        end = q
    if stored is not None:
        calc = zlib.crc32(bytes(data[o:end]))
        t["table_crc32"] = f"{stored:08X}"
        t["crc_ok"] = calc == stored
    t["size"] = end - o + (4 if stored is not None else 0)
    return t


# ------------------------------------------------------------------------------------------------------- blocks
def _lzma1_raw(b: bytes, cap: int):
    if len(b) < 5:
        raise InnoError("LZMA properties truncated")
    p = b[0]
    if p >= 9 * 5 * 5:
        raise InnoError(f"bad LZMA properties byte {p:#x}")
    lc, lp, pb = p % 9, (p // 9) % 5, p // 45
    ds = max(struct.unpack_from("<I", b, 1)[0], 4096)
    dec = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA1, "dict_size": ds, "lc": lc, "lp": lp, "pb": pb}])
    out = dec.decompress(b[5:], max_length=cap)
    return out, dec.eof or not dec.needs_input and len(out) < cap


def _lzma2_raw(b: bytes, cap: int):
    if not b:
        raise InnoError("LZMA2 properties missing")
    p = b[0]
    if p > 40:
        raise InnoError(f"bad LZMA2 dictionary property {p}")
    ds = 0xFFFFFFFF if p == 40 else (2 | (p & 1)) << (p // 2 + 11)
    dec = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "dict_size": max(ds, 4096)}])
    out = dec.decompress(b[1:], max_length=cap)
    return out, dec.eof


def read_block(data: bytes, off: int, ver, what: str, rep, wide: bool = False, crypt=None):
    """setup-0 / setup.e32 block -> (decompressed bytes, end offset, info). ``wide``: 6.5+ 64-bit stored size.
    ``crypt``: XChaCha20 stream (Encryption=full) applied to the CRC-checked chunk payloads before decompression."""
    hl = 13 if wide else 9
    if off + hl > len(data):
        raise InnoError(f"{what}: block header past the end of the file")
    crc, stored, comp = struct.unpack_from("<IQB" if wide else "<IIB", data, off)
    info = {"offset": off, "stored_size": stored, "compressed": bool(comp),
            "header_crc_ok": zlib.crc32(bytes(data[off + 4:off + hl])) == crc}
    if not info["header_crc_ok"]:
        raise InnoError(f"{what}: block header CRC32 mismatch at {off}")
    pos, end = off + hl, off + hl + stored
    if end > len(data):
        rep.warn(f"Inno {what}: block truncated ({len(data) - pos} of {stored} bytes)")
        end = len(data)
    parts, bad = [], 0
    while pos + 4 < end:
        c = struct.unpack_from("<I", data, pos)[0]
        n = min(4096, end - pos - 4)
        ch = bytes(data[pos + 4:pos + 4 + n])
        if zlib.crc32(ch) != c:
            bad += 1
        parts.append(ch)
        pos += 4 + n
    info["chunks"], info["chunk_crc_errors"] = len(parts), bad
    if bad:
        rep.warn(f"Inno {what}: {bad} of {len(parts)} 4 KiB chunk CRC32 mismatches (data damaged)")
    raw = b"".join(parts)
    if crypt is not None:
        raw = crypt.crypt(raw)
        info["decrypted"] = True
    cap = budget.inflate_cap()
    if not comp:
        out, done = raw, True
    elif _v4(ver) >= (4, 1, 6):
        out, done = _lzma1_raw(raw, cap)
        info["method"] = "lzma1"
    else:
        d = zlib.decompressobj()
        out = d.decompress(raw, cap)
        done = d.eof
        info["method"] = "zlib"
    budget.charge(len(out))
    info["decompressed_size"], info["complete"] = len(out), bool(done)
    if not done:
        rep.warn(f"Inno {what}: compressed stream did not end ({len(out)} bytes decoded)")
    return out, end, info


# ------------------------------------------------------------------------------------------------------- reader
class _R:
    def __init__(self, b: bytes, unicode: bool, cp: str = "cp1252"):
        self.b, self.p, self.u, self.cp = b, 0, unicode, cp

    def take(self, n):
        if n < 0 or self.p + n > len(self.b):
            raise InnoError(f"record runs past the end of the block (need {n} bytes at {self.p} of {len(self.b)})")
        v = self.b[self.p:self.p + n]
        self.p += n
        return v

    def _u(self, f, n):
        return struct.unpack(f, self.take(n))[0]

    def u8(self): return self._u("<B", 1)
    def u16(self): return self._u("<H", 2)
    def i16(self): return self._u("<h", 2)
    def u32(self): return self._u("<I", 4)
    def i32(self): return self._u("<i", 4)
    def u64(self): return self._u("<Q", 8)
    def i64(self): return self._u("<q", 8)

    def bstr(self) -> bytes:
        n = self.u32()
        if n > len(self.b):
            raise InnoError(f"string length {n} at {self.p - 4} is larger than the block")
        return self.take(n)

    def s(self) -> str:  # Delphi String: UTF-16LE in Unicode builds, ANSI otherwise
        b = self.bstr()
        return b.decode("utf-16-le", "replace") if self.u else b.decode(self.cp, "replace")

    def w(self) -> str:  # WideString (language names in ANSI builds too)
        return self.bstr().decode("utf-16-le", "replace")

    def a(self) -> bytes:  # AnsiString
        return self.bstr()

    def flags(self, names, pad32=True, nbits=None) -> list:
        n = len(names)
        nb = ((nbits or n) + 7) // 8
        raw = self.take(nb)
        if nb == 3 and pad32:
            self.take(1)
        v = int.from_bytes(raw, "little")
        out = [nm for i, nm in enumerate(names) if v >> i & 1]
        if v >> n:
            out.append(f"unknown bits {v >> n << n:#x}")
        return out

    def enum(self, names):
        v = self.u8()
        return names[v] if v < len(names) else f"unknown({v})"

    def winver(self) -> dict:
        def one():
            b, mi, ma = self.u16(), self.u8(), self.u8()
            return f"{ma}.{mi}" + (f".{b}" if b else "")
        def ver():
            w, nt = one(), one()
            spmi, spma = self.u8(), self.u8()
            return {"win": w, "nt": nt, "nt_service_pack": f"{spma}.{spmi}"}
        return {"min_version": ver(), "only_below_version": ver()}


def _ft(v):
    if not v:
        return None
    try:
        return (datetime.datetime(1601, 1, 1) + datetime.timedelta(microseconds=v // 10)).isoformat() + "Z"
    except OverflowError:
        return None


HIVES = {0x80000000: "HKCR", 0x80000001: "HKCU", 0x80000002: "HKLM", 0x80000003: "HKU", 0x80000004: "HKPD",
         0x80000005: "HKCC", 0x80000006: "HKDD"}
BITNESS = ["install_default", "32bit", "64bit", "native", "current_process"]  # TSetupEntryBitness (7.0+)
ATTRS = [(1, "readonly"), (2, "hidden"), (4, "system"), (0x20, "archive"), (0x80, "normal"), (0x100, "temporary"), (0x800, "compressed")]


class _Layout:
    """Version-conditional record readers (setup data version ``v``)."""

    def __init__(self, v, unicode):
        self.v, self.u = _v4(v), unicode

    def ge(self, *t):
        return self.v >= _v4(t)

    def lt(self, *t):
        return self.v < _v4(t)

    # ------------------------------------------------------------------ TSetupHeader
    def header(self, r: _R) -> dict:
        h = {}
        S = ["app_name", "app_versioned_name", "app_id", "app_copyright", "app_publisher", "app_publisher_url"]
        if self.ge(5, 1, 13): S.append("app_support_phone")
        S += ["app_support_url", "app_updates_url", "app_version", "default_dir_name", "default_group_name", "base_filename"]
        old = self.lt(5, 2, 5)  # license / info texts and the compiled [Code] sat earlier in the header before 5.2.5
        if old: S += ["*license_text", "*info_before_text", "*info_after_text"]
        S += ["uninstall_files_dir", "uninstall_display_name", "uninstall_display_icon", "app_mutex",
              "default_user_info_name", "default_user_info_org", "default_user_info_serial"]
        if old: S.append("*compiled_code")
        if self.ge(4, 2, 4): S += ["app_readme_file", "app_contact", "app_comments", "app_modify_path"]
        if self.ge(5, 3, 8): S.append("create_uninstall_registry_key")
        if self.ge(5, 3, 10): S.append("uninstallable")
        if self.ge(5, 5, 0): S.append("close_applications_filter")
        if self.ge(5, 5, 6): S.append("setup_mutex")
        if self.ge(5, 6, 1): S += ["changes_environment", "changes_associations"]
        if self.ge(6, 3, 0): S += ["architectures_allowed", "architectures_install_in_64bit_mode"]
        if self.ge(6, 4, 2): S.append("close_applications_filter_excludes")
        if self.ge(6, 5, 0): S.append("seven_zip_library_name")
        if self.ge(6, 7, 0): S += ["use_previous_app_dir", "use_previous_group", "use_previous_setup_type",
                                   "use_previous_tasks", "use_previous_user_info"]  # were option flags before
        if self.ge(7, 1, 1): S.remove("base_filename")
        def code():
            cc = r.a()
            h["compiled_code"] = {"bytes": len(cc), "sha256": hashlib.sha256(cc).hexdigest()} if cc else None
            self.compiled_code = cc
        for k in S:
            if k == "*compiled_code":
                code()
            elif k.startswith("*"):
                h[k[1:]] = r.a().decode("cp1252", "replace")
            else:
                h[k] = r.s()
        if not old:
            for k in ("license_text", "info_before_text", "info_after_text"):
                h[k] = r.a().decode("cp1252", "replace")
        if self.ge(5, 2, 1) and self.lt(5, 3, 10):
            h["uninstaller_signature"] = r.s()
        if not old:
            code()
        if not self.u:
            lb = r.take(32)
            h["lead_bytes"] = [i for i in range(256) if lb[i // 8] >> (i % 8) & 1]
        C = ["language", "custom_message", "permission", "type", "component", "task", "directory"] + \
            (["issig_key"] if self.ge(6, 5, 0) else []) + \
            ["file", "file_location", "icon", "ini", "registry", "install_delete", "uninstall_delete", "run", "uninstall_run"]
        h["counts"] = {k: r.i32() for k in C}
        if self.ge(7, 0, 0, 3):  # version of the [Code] compiler (SetupBinVersion-style: major.minor.release.build)
            ccv = r.u32()
            h["compiled_code_version"] = f"{ccv >> 24}.{ccv >> 16 & 255}.{ccv >> 8 & 255}.{ccv & 255}"
        h.update(r.winver())
        if self.lt(6, 4, 0, 1):
            h["back_color"], h["back_color2"] = f"{r.u32():08X}", f"{r.u32():08X}"
        if self.lt(5, 5, 7):
            h["image_back_color"] = f"{r.u32():08X}"
        if self.lt(5, 0, 4):
            h["small_image_back_color"] = f"{r.u32():08X}"
        if self.ge(6, 0, 0):
            if self.lt(6, 6, 0):
                h["wizard_style"] = r.enum(["classic", "modern"])
            h["wizard_resize_percent_x"], h["wizard_resize_percent_y"] = r.u32(), r.u32()
        if self.ge(6, 6, 0):  # WizardStyle=modern etc. became option flags
            h["wizard_dark_style"] = r.enum(["light", "dark", "dynamic"])
        if self.ge(5, 5, 7):
            h["image_alpha_format"] = r.enum(["ignored", "defined", "premultiplied"])
        if self.ge(6, 5, 2):
            C = ["wizard_image_back_color", "wizard_small_image_back_color"] + (["wizard_back_color"] if self.ge(6, 7, 0) else [])
            if self.ge(6, 6, 0):
                C += [c + "_dynamic_dark" for c in C]
            for k in C:
                h[k] = f"{r.u32():08X}"
        if self.ge(6, 6, 1):
            h["wizard_image_opacity"] = r.u8()
        if self.ge(6, 7, 0):
            h["wizard_back_image_opacity"] = r.u8()
            h["wizard_light_control_styling"] = r.enum(["all", "all_but_buttons", "only_required"])
        if self.ge(6, 5, 0):
            pass  # password test, KDF salt / iterations and base nonce moved to the TSetupEncryptionHeader before block 1
        elif self.ge(6, 4, 0):
            h["password_test"] = r.take(4).hex()
            salt = r.take(44)
            h["encryption_kdf"] = {"salt": salt[:16].hex(), "iterations": struct.unpack_from("<i", salt, 16)[0],
                                   "base_nonce": salt[20:].hex()}
        elif self.ge(5, 3, 9):
            h["password_sha1"] = r.take(20).hex()
            h["password_salt"] = r.take(8).hex()
        else:
            h["password_md5"] = r.take(16).hex()
            h["password_salt"] = r.take(8).hex()
        h["extra_disk_space_required"] = r.i64()
        h["slices_per_disk"] = r.u32()
        if self.lt(5, 0, 0):
            h["install_mode"] = r.enum(["normal", "silent", "very_silent"])
        h["uninstall_log_mode"] = r.enum(["append", "new", "overwrite"])
        if self.lt(5, 0, 0):
            h["uninstall_style"] = r.enum(["classic", "modern"])
        h["dir_exists_warning"] = r.enum(["auto", "no", "yes"])
        if self.ge(7, 2, 0):
            h["privileges_required"] = r.enum(["none", "admin", "lowest"])
        elif self.ge(5, 3, 7):
            h["privileges_required"] = r.enum(["none", "poweruser", "admin", "lowest"])
        else:
            h["privileges_required"] = r.enum(["none", "poweruser", "admin"])
        if self.ge(5, 7, 0):
            h["privileges_required_overrides_allowed"] = r.flags(["commandline", "dialog"])
        h["show_language_dialog"] = r.enum(["yes", "no", "auto"])
        h["language_detection"] = r.enum(["uilanguage", "locale", "none"])
        h["compression"] = r.enum(["stored", "zlib", "bzip2", "lzma1", "lzma2"] + (["zstd"] if self.ge(7, 2, 0) else [])) \
            if self.ge(5, 3, 9) else r.enum(["stored", "zlib", "bzip2", "lzma1"]) if self.ge(4, 2, 6) \
            else r.enum(["stored", "bzip2", "lzma1"]) if self.ge(4, 2, 5) else r.enum(["zlib", "bzip2", "lzma1"])
        if self.lt(6, 3, 0) and self.ge(5, 1, 0):
            A = ["unknown", "x86", "x64", "ia64"] + (["arm64"] if self.ge(5, 6, 0) else [])
            h["architectures_allowed"] = r.flags(A)
            h["architectures_install_in_64bit_mode"] = r.flags(A)
        if self.ge(5, 2, 1) and self.lt(5, 3, 10):
            h["signed_uninstaller_original_size"], h["signed_uninstaller_header_checksum"] = r.u32(), r.u32()
        if self.ge(5, 3, 3):
            h["disable_dir_page"] = r.enum(["auto", "no", "yes"])
            h["disable_program_group_page"] = r.enum(["auto", "no", "yes"])
        if self.ge(5, 3, 6):
            h["uninstall_display_size"] = r.u64() if self.ge(5, 5, 0) else r.u32()
        F = ["DisableStartupPrompt"] + (["Uninstallable"] if self.lt(5, 3, 10) else []) + ["CreateAppDir"]
        if self.lt(5, 3, 3): F.append("DisableDirPage")
        if self.lt(5, 3, 3): F.append("DisableProgramGroupPage")
        F += ["AllowNoIcons", "AlwaysRestart", "AlwaysUsePersonalGroup"]
        if self.lt(6, 4, 0, 1): F += ["WindowVisible", "WindowShowCaption", "WindowResizable", "WindowStartMaximized"]
        F += ["EnableDirDoesntExistWarning", "Password", "AllowRootDirectory", "DisableFinishedPage"]
        if self.lt(5, 6, 1): F.append("ChangesAssociations")
        if self.lt(5, 3, 8): F.append("CreateUninstallRegKey")
        up = self.lt(6, 7, 0)  # UsePrevious* flags (strings from 6.7.0 on)
        if up: F.append("UsePreviousAppDir")
        if self.lt(6, 4, 0, 1): F.append("BackColorHorizontal")
        if up: F.append("UsePreviousGroup")
        F.append("UpdateUninstallLogAppName")
        if up: F.append("UsePreviousSetupType")
        F += ["DisableReadyMemo", "AlwaysShowComponentsList", "FlatComponentsList", "ShowComponentSizes"]
        if up: F.append("UsePreviousTasks")
        F += ["DisableReadyPage", "AlwaysShowDirOnReadyPage", "AlwaysShowGroupOnReadyPage", "AllowUNCPath", "UserInfoPage"]
        if up: F.append("UsePreviousUserInfo")
        F += ["UninstallRestartComputer", "RestartIfNeededByRun", "ShowTasksTreeLines", "AllowCancelDuringInstall",
              "WizardImageStretch", "AppendDefaultDirName", "AppendDefaultGroupName"]
        if self.lt(6, 5, 0): F.append("EncryptionUsed")
        if self.ge(5, 0, 4) and self.lt(5, 6, 1): F.append("ChangesEnvironment")
        if not self.u and self.ge(5, 1, 7): F.append("ShowUndisplayableLanguages")
        if self.ge(5, 1, 13): F.append("SetupLogging")
        if self.ge(5, 2, 1): F.append("SignedUninstaller")
        if self.ge(5, 3, 8): F.append("UsePreviousLanguage")
        if self.ge(5, 3, 9): F.append("DisableWelcomePage")
        if self.ge(5, 5, 0): F += ["CloseApplications", "RestartApplications", "AllowNetworkDrive"]
        if self.ge(5, 5, 7): F.append("ForceCloseApplications")
        if self.ge(6, 0, 0): F += ["AppNameHasConsts", "UsePreviousPrivileges"]
        if self.ge(6, 0, 0) and self.lt(6, 6, 0): F.append("WizardResizable")
        if self.ge(6, 3, 0): F.append("UninstallLogging")
        if self.ge(6, 6, 0): F += ["WizardModern", "WizardBorderStyled", "WizardKeepAspectRatio"]
        if self.ge(6, 6, 0) and self.lt(6, 7, 0): F.append("WizardLightButtonsUnstyled")
        if self.ge(6, 7, 0): F += ["RedirectionGuard", "WizardBevelsHidden"]
        # 6.7.0+: the set is padded to 57 members (shUnusedPadding = 56) so it is 8 bytes in 32- and 64-bit builds
        h["options"] = r.flags(F, nbits=57 if self.ge(6, 7, 0) else None)
        if self.lt(5, 3, 3):  # still option flags then
            h["disable_dir_page"] = "yes" if "DisableDirPage" in h["options"] else "no"
            h["disable_program_group_page"] = "yes" if "DisableProgramGroupPage" in h["options"] else "no"
        if self.lt(5, 5, 0):  # not stored: always on before the AllowNetworkDrive directive existed
            h["implied_options"] = ["AllowNetworkDrive"]
        return h

    def cond(self, r, e):
        for k in ("components", "tasks", "languages", "check", "after_install", "before_install"):
            e[k] = r.s()

    # ------------------------------------------------------------------ entries
    def language(self, r):
        e = {"name": r.s(), "language_name": r.w()}
        for k in (("dialog_font", "welcome_font") if self.ge(6, 6, 0) else ("dialog_font", "title_font", "welcome_font", "copyright_font")):
            e[k] = r.s()
        e["_data"] = r.a()
        for k in ("license_text", "info_before_text", "info_after_text"):
            e["_" + k] = r.a()
        if self.ge(6, 6, 0):  # LanguageID: Word; DialogFontSize, DialogFontBaseScaleHeight / Width, WelcomeFontSize
            e["language_id"] = r.u16()
            e["dialog_font_size"], e["dialog_font_base_scale_height"], e["dialog_font_base_scale_width"] = r.i32(), r.i32(), r.i32()
            e["welcome_font_size"] = r.i32()
            e["right_to_left"] = bool(r.u8())
            return e
        e["language_id"] = r.u32()
        if not self.u:
            e["codepage"] = r.u32() or 1252
        elif self.lt(5, 3, 0):
            r.u32()
        e["dialog_font_size"] = r.u32()
        e["title_font_size"], e["welcome_font_size"], e["copyright_font_size"] = r.u32(), r.u32(), r.u32()
        if self.ge(5, 2, 3):
            e["right_to_left"] = bool(r.u8())
        return e

    def message(self, r):
        return {"name": r.s(), "_value": r.bstr(), "language_index": r.i32()}

    def permission(self, r):
        p = r.a()
        out = []
        for i in range(0, len(p) - 19, 20):  # TGrantPermissionEntry: authority[6], count, pad, 2 sub-auths, mask
            auth = int.from_bytes(p[i:i + 6], "big")
            n = p[i + 6]
            subs = struct.unpack_from("<2I", p, i + 8)[:n]
            out.append({"sid": "S-1-" + str(auth) + "".join(f"-{s}" for s in subs),
                        "access_mask": f"{struct.unpack_from('<I', p, i + 16)[0]:08X}"})
        return {"entries": out, "bytes": len(p)}

    def type(self, r):
        e = {"name": r.s(), "description": r.s(), "languages": r.s(), "check": r.s()}
        e.update(r.winver())
        e["options"] = r.flags(["CustomSetupType"])
        e["type"] = r.enum(["user", "default_full", "default_compact", "default_custom"])
        e["size"] = r.u64()
        return e

    def component(self, r):
        e = {"name": r.s(), "description": r.s(), "types": r.s(), "languages": r.s(), "check": r.s()}
        e["extra_disk_space_required"] = r.u64()
        e["level"], e["used"] = (r.u8() if self.ge(6, 7, 0) else r.i32()), bool(r.u8())
        e.update(r.winver())
        e["options"] = r.flags(["Fixed", "Restart", "DisableNoUninstallWarning", "Exclusive"] +
                               (["DontInheritCheck"] if self.ge(4, 2, 3) else []))
        e["size"] = r.u64()
        return e

    def task(self, r):
        e = {"name": r.s(), "description": r.s(), "group_description": r.s(), "components": r.s(),
             "languages": r.s(), "check": r.s()}
        e["level"], e["used"] = (r.u8() if self.ge(6, 7, 0) else r.i32()), bool(r.u8())
        e.update(r.winver())
        e["options"] = r.flags(["Exclusive", "Unchecked", "Restart", "CheckedOnce"] +
                               (["DontInheritCheck"] if self.ge(4, 2, 3) else []))
        return e

    def directory(self, r):
        e = {"name": r.s()}
        self.cond(r, e)
        e["attributes"] = r.u32()
        e.update(r.winver())
        e["permission"] = r.i16()
        e["options"] = r.flags(["UninsNeverUninstall", "DeleteAfterInstall", "UninsAlwaysUninstall"] +
                               (["SetNtfsCompression", "UnsetNtfsCompression"] if self.ge(5, 2, 0) else []))
        return e

    def issig_key(self, r):
        return {"public_x": r.s(), "public_y": r.s(), "runtime_id": r.s()}

    def file(self, r):
        e = {"source": r.s(), "destination": r.s(), "install_font_name": r.s()}
        if self.ge(5, 2, 5):
            e["strong_assembly_name"] = r.s()
        self.cond(r, e)
        if self.ge(6, 5, 0):
            for k in ("excludes", "download_issig_source", "download_user_name", "download_password", "extract_archive_password"):
                e[k] = r.s()
            keys = r.a()  # TSetupFileVerification: ISSigAllowedKeys (bit set of [ISSigKeys] indexes), SHA-256, type
            hsh = r.take(32)
            V = e["verification"] = {"type": r.enum(["none", "hash", "issig"])}
            if V["type"] == "hash":
                V["sha256"] = hsh.hex()
            if V["type"] == "issig":
                V["issig_allowed_keys"] = [i for i in range(len(keys) * 8) if keys[i // 8] >> (i % 8) & 1] or "all"
        e.update(r.winver())
        e["location"], e["attributes"], e["external_size"], e["permission"] = r.i32(), r.u32(), r.u64(), r.i16()
        if self.ge(7, 0, 0, 3):
            e["bitness"] = r.enum(BITNESS)
        F = ["ConfirmOverwrite", "UninsNeverUninstall", "RestartReplace", "DeleteAfterInstall", "RegisterServer",
             "RegisterTypeLib", "SharedFile", "CompareTimeStamp", "FontIsNotTrueType", "SkipIfSourceDoesntExist",
             "OverwriteReadOnly", "OverwriteSameVersion", "CustomDestName", "OnlyIfDestFileExists", "NoRegError",
             "UninsRestartDelete", "OnlyIfDoesntExist", "IgnoreVersion", "PromptIfOlder", "DontCopy",
             "UninsRemoveReadOnly", "RecurseSubDirsExternal", "ReplaceSameVersionIfContentsDiffer"]
        if self.ge(4, 2, 5): F.append("DontVerifyChecksum")
        if self.ge(5, 0, 3): F.append("UninsNoSharedFilePrompt")
        if self.ge(5, 1, 0): F.append("CreateAllSubDirs")
        if self.ge(5, 1, 2) and self.lt(7, 0, 0, 3): F += ["32bit", "64bit"]
        if self.ge(5, 2, 0): F += ["ExternalSizePreset", "SetNtfsCompression", "UnsetNtfsCompression"]
        if self.ge(5, 2, 5): F.append("GacInstall")
        if self.ge(6, 5, 0): F += ["Download", "ExtractArchive"]
        e["options"] = r.flags(F, nbits=57 if self.ge(6, 7, 0) else None)  # 6.7.0+: padded to 57 members (8 bytes)
        e["file_type"] = r.enum(["user_file", "uninstaller_exe"] + (["regsvr_exe"] if self.lt(5, 0, 0) else []))
        return e

    def icon(self, r):
        e = {"name": r.s(), "filename": r.s(), "parameters": r.s(), "working_dir": r.s(), "icon_file": r.s(),
             "comment": r.s()}
        self.cond(r, e)
        if self.ge(5, 3, 5):
            e["app_user_model_id"] = r.s()
        if self.ge(6, 1, 0):
            g = r.take(16)
            e["toast_activator_clsid"] = "{%08X-%04X-%04X-%s-%s}" % (struct.unpack_from("<IHH", g) + (g[8:10].hex().upper(), g[10:].hex().upper()))
        e.update(r.winver())
        e["icon_index"], e["show_command"] = r.i32(), r.i32()
        e["close_on_exit"] = r.enum(["no_setting", "yes", "no"])
        e["hotkey"] = r.u16()
        F = ["UninsNeverUninstall", "CreateOnlyIfFileExists", "UseAppPaths"]
        if self.ge(5, 0, 3) and self.lt(6, 3, 0): F.append("FolderShortcut")
        if self.ge(5, 4, 2): F.append("ExcludeFromShowInNewInstall")
        if self.ge(5, 5, 0): F.append("PreventPinning")
        if self.ge(6, 1, 0): F.append("HasAppUserModelToastActivatorCLSID")
        e["options"] = r.flags(F)
        return e

    def ini(self, r):
        e = {"filename": r.s() or "{windows}/WIN.INI", "section": r.s(), "key": r.s(), "value": r.s()}
        self.cond(r, e)
        e.update(r.winver())
        e["options"] = r.flags(["CreateKeyIfDoesntExist", "UninsDeleteEntry", "UninsDeleteEntireSection",
                                "UninsDeleteSectionIfEmpty", "HasValue"])
        return e

    def registry(self, r):
        e = {"subkey": r.s(), "value_name": r.s(), "value_data": r.s()}
        self.cond(r, e)
        e.update(r.winver())
        hk = r.u32()
        e["root"] = HIVES.get(hk | 0x80000000, f"{hk:08X}")
        e["permission"] = r.i16()
        e["value_type"] = r.enum(["none", "string", "expandsz", "dword", "binary", "multisz"] + (["qword"] if self.ge(5, 2, 5) else []))
        if self.ge(7, 0, 0, 3):
            e["bitness"] = r.enum(BITNESS)
        e["options"] = r.flags(["CreateValueIfDoesntExist", "UninsDeleteValue", "UninsClearValue",
                                "UninsDeleteEntireKey", "UninsDeleteEntireKeyIfEmpty", "PreserveStringType",
                                "DeleteKey", "DeleteValue", "NoError", "DontCreateKey"] +
                               (["32bit", "64bit"] if self.ge(5, 1, 0) and self.lt(7, 0, 0, 3) else []))
        return e

    def delete(self, r):
        e = {"name": r.s()}
        self.cond(r, e)
        e.update(r.winver())
        e["type"] = r.enum(["files", "files_and_or_subdirs", "dir_if_empty"])
        return e

    def run(self, r):
        e = {"filename": r.s(), "parameters": r.s(), "working_dir": r.s(), "run_once_id": r.s(),
             "status_message": r.s()}
        if self.ge(5, 1, 13):
            e["verb"] = r.s()
        e["description"] = r.s()
        self.cond(r, e)
        if self.ge(7, 0, 0, 1):
            e["on_log"] = r.s()
        e.update(r.winver())
        e["show_command"] = r.i32()
        e["wait"] = r.enum(["until_terminated", "no_wait", "until_idle"])
        if self.ge(7, 0, 0, 3):
            e["bitness"] = r.enum(BITNESS)
        F = ["ShellExec", "SkipIfDoesntExist", "PostInstall", "Unchecked", "SkipIfSilent", "SkipIfNotSilent",
             "HideWizard"] + (["32bit", "64bit"] if self.ge(5, 1, 10) and self.lt(7, 0, 0, 3) else []) + \
            (["RunAsOriginalUser"] if self.ge(5, 2, 0) else [])
        if self.ge(6, 1, 0): F.append("DontLogParameters")
        if self.ge(6, 3, 0): F.append("LogOutput")
        e["options"] = r.flags(F)
        return e

    def data_entry(self, r):
        e = {"first_slice": r.u32(), "last_slice": r.u32(), "chunk_offset": r.u64() if self.ge(6, 5, 2) else r.u32(),
             "offset_in_chunk": r.u64(),
             "size": r.u64(), "chunk_compressed_size": r.u64()}
        if self.ge(6, 4, 0):
            e["sha256"] = r.take(32).hex()
        elif self.ge(5, 3, 9):
            e["sha1"] = r.take(20).hex()
        else:
            e["md5"] = r.take(16).hex()
        ft = r.i64()
        e["_filetime"] = ft
        ms, ls = r.u32(), r.u32()
        e["file_version"] = f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
        if self.ge(6, 4, 3):
            F = ["VersionInfoValid", "TimeStampInUTC", "CallInstructionOptimized", "ChunkEncrypted", "ChunkCompressed"]
        else:
            F = ["VersionInfoValid", "VersionInfoNotValid", "TimeStampInUTC", "IsUninstallerExe",
                 "CallInstructionOptimized", "Touch", "ChunkEncrypted", "ChunkCompressed"]
            if self.ge(5, 1, 13): F.append("SolidBreak")
            if self.ge(5, 5, 7) and self.lt(6, 3, 0):
                F += ["Sign", "SignOnce"]
        e["flags"] = r.flags(F)
        if self.ge(6, 3, 0) and self.lt(6, 4, 3):
            e["sign"] = r.enum(["no_setting", "yes", "once", "check"])
        if "VersionInfoValid" not in e["flags"]:
            e.pop("file_version")
        e["timestamp"] = _ft(ft) if "TimeStampInUTC" in e["flags"] else (_ft(ft) or "").rstrip("Z") + " (local time)"
        return e


ENTRY_ORDER = [("language", "languages"), ("custom_message", "custom_messages"), ("permission", "permissions"),
               ("type", "types"), ("component", "components"), ("task", "tasks"), ("directory", "directories"),
               ("issig_key", "issig_keys"), ("file", "files"), ("icon", "icons"), ("ini", "ini_entries"), ("registry", "registry_entries"),
               ("install_delete", "install_delete_entries"), ("uninstall_delete", "uninstall_delete_entries"),
               ("run", "run_entries"), ("uninstall_run", "uninstall_run_entries")]
READER = {"language": "language", "custom_message": "message", "permission": "permission", "type": "type",
          "component": "component", "task": "task", "directory": "directory", "issig_key": "issig_key", "file": "file", "icon": "icon",
          "ini": "ini", "registry": "registry", "install_delete": "delete", "uninstall_delete": "delete",
          "run": "run", "uninstall_run": "run"}


def parse_version_id(b: bytes):
    s = b.split(b"\0", 1)[0].decode("latin-1")
    m = re.match(r"Inno Setup Setup Data \((\d+)\.(\d+)\.(\d+)(?:\.(\d+))?\)", s)
    if not m:
        return s, None, False
    v = tuple(int(x or 0) for x in m.groups())
    uni = "(u)" in s.lower() or v >= (6, 3, 0, 0)
    return s, v, uni


def _messages(blob: bytes, unicode: bool, cp: str):
    """Compiled language messages (TMessagesHdrID + TMessagesHeader + NUL-terminated texts) -> dict."""
    out = {"bytes": len(blob)}
    if len(blob) < 80 or not blob.startswith(b"Inno Setup Messages"):
        out["note"] = "no compiled messages header"
        return out
    out["id"] = blob[:64].split(b"\0", 1)[0].decode("latin-1")
    n, tot, ntot, crc = struct.unpack_from("<IIIi", blob, 64)
    body = blob[80:]
    out.update({"count": n, "total_size_ok": tot == len(blob) and ntot == (~tot & 0xFFFFFFFF),
                "crc_ok": zlib.crc32(body) == crc & 0xFFFFFFFF})
    if unicode or out["id"].endswith("(u)"):
        texts = body.decode("utf-16-le", "replace").split("\0")
    else:
        texts = body.decode(cp, "replace").split("\0")
    out["texts"] = texts[:n]
    return out


# ------------------------------------------------------------------------------------------------------- x86 filter
def unfilter_calls(b: bytes, flip: bool, old4108: bool = False, block: int = 0x10000) -> bytes:
    """Undo Inno's CALL/JMP (E8/E9) address transform (5.2.0+; ``flip`` for 5.3.9+). Files are transformed in
    64 KiB buffers (an E8/E9 in a buffer's last 4 bytes is left alone); ``block=0``: one buffer."""
    a = bytearray(b)
    n = len(a)
    if old4108:
        left, addr = 0, 0
        for i in range(n):
            if left == 0:
                if a[i] in (0xE8, 0xE9):
                    addr = (-(i + 5)) & 0xFFFFFFFF  # the operand is relative to the end of the 5-byte instruction
                    left = 4
            else:
                addr = (addr + a[i]) & 0xFFFFFFFF
                a[i] = addr & 0xFF
                addr >>= 8
                left -= 1
        return bytes(a)
    i = 0
    find = a.find
    while True:
        j1, j2 = find(0xE8, i), find(0xE9, i)
        j = j1 if j2 < 0 or (0 <= j1 < j2) else j2
        if j < 0:
            break
        if (block - (j % block) < 5) if block else (j + 5 > n):
            i = j + 1
            continue
        if j + 5 > n:
            break
        if a[j + 4] in (0, 0xFF):
            addr = (j + 5) & 0xFFFFFF
            rel = (a[j + 1] | a[j + 2] << 8 | a[j + 3] << 16) - addr & 0xFFFFFFFF
            a[j + 1], a[j + 2], a[j + 3] = rel & 0xFF, rel >> 8 & 0xFF, rel >> 16 & 0xFF
            if flip and rel & 0x800000:
                a[j + 4] ^= 0xFF
        i = j + 5
    return bytes(a)


# ------------------------------------------------------------------------------------------------------- chunks
# ------------------------------------------------------------------------------------------------------- crypto
# Inno Setup 6.4+ (Shared.EncryptionFunc.pas): key = PBKDF2-HMAC-SHA256(password as UTF-16LE, 16-byte salt,
# iterations, 32 bytes); per-chunk XChaCha20 nonce = the 24-byte base nonce with its first Int64 XORed with the
# chunk's start offset and the following Int32 with its first slice; special contexts use start offset 0 and
# first slice -1 (password test: 4 zero bytes encrypted), -2 (setup-0 block 1), -3 (block 2) for Encryption=full.
def _nonce(base: bytes, start_offset: int, first_slice: int) -> bytes:
    a = struct.unpack_from("<Q", base, 0)[0] ^ (start_offset & 0xFFFFFFFFFFFFFFFF)
    b = struct.unpack_from("<I", base, 8)[0] ^ (first_slice & 0xFFFFFFFF)
    return struct.pack("<QI", a, b) + base[12:24]


def _find_key(kdf: dict, opts, rep, what: str):
    """-> (32-byte key, None) when one of the user's passwords passes the password test, else (None, tried count)."""
    from .. import chacha
    pws = [p for p in (getattr(opts, "passwords", ()) or ()) if p]
    if not pws:
        return None, 0
    salt, iters, base = kdf["salt"], kdf["iterations"], kdf["base_nonce"]
    if not 0 < iters <= 10_000_000 or len(salt) != 16 or len(base) != 24:
        rep.warn(f"Inno {what}: implausible KDF parameters (iterations {iters}): password not tried")
        return None, 0
    for pw in pws:
        key = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-16-le"), salt, iters, 32)
        if chacha.xchacha20(key, _nonce(base, 0, -1)).crypt(b"\0\0\0\0") == kdf["password_test"]:
            return key, None
    return None, len(pws)


def slice_filename(base: str, index: int, per_disk: int) -> str:
    """0-based slice number -> Inno's setup-1.bin / setup-1a.bin name (letters when SlicesPerDisk > 1)."""
    per_disk = max(per_disk, 1)
    if per_disk == 1:
        return f"{base}-{index + 1}.bin"
    return f"{base}-{index // per_disk + 1}{chr(97 + index % per_disk)}.bin"


class _Slices:
    """DiskSpanning=yes: setup-1 data in <base>-N[x].bin files next to the setup. Each starts with 'idska32'#26 +
    UInt32 size (up to 6.5.1) or 'idskb32'#26 + Int64 size (6.5.2+); file locations address (slice, offset from the
    start of that file); a chunk that reaches a slice's size continues after the next slice's header."""
    MAX = 1 << 31

    def __init__(self, path: str, bases: list, per_disk: int, rep):
        import os
        self.dir = os.path.dirname(os.path.abspath(path)) if path else ""
        self.bases = [b for b in dict.fromkeys(bases) if b]
        self.per_disk, self.rep = max(per_disk, 1), rep
        self.cache: dict = {}
        self.files: list = []
        try:
            self.listing = {n.lower(): n for n in os.listdir(self.dir)} if self.dir else {}
        except OSError:
            self.listing = {}

    def get(self, i: int):
        """-> (bytes, header size, valid size) or raises InnoError."""
        import os
        if i in self.cache:
            return self.cache[i]
        for b in self.bases:
            n = self.listing.get(slice_filename(b, i, self.per_disk).lower())
            if not n:
                continue
            fp = os.path.join(self.dir, n)
            if os.path.getsize(fp) > self.MAX:
                raise InnoError(f"slice {n} too big")
            with open(fp, "rb") as fh:
                d = fh.read()
            if d[:8] == b"idskb32\x1a" and len(d) >= 16:
                hl, size = 16, struct.unpack_from("<q", d, 8)[0]
            elif d[:8] in (b"idska32\x1a", b"idska16\x1a") and len(d) >= 12:
                hl, size = 12, struct.unpack_from("<I", d, 8)[0]
            else:
                raise InnoError(f"{n}: bad slice signature {d[:8]!r}")
            if not hl <= size <= len(d):
                self.rep.warn(f"Inno slice {n}: size field {size} outside the file ({len(d)} bytes)")
                size = max(hl, min(size, len(d)))
            self.cache[i] = (d, hl, size)
            self.files.append({"slice": i, "file": n, "bytes": len(d), "size_field": size, "signature": d[:7].decode("latin-1")})
            return self.cache[i]
        raise InnoError("slice file " + " / ".join(slice_filename(b, i, self.per_disk) for b in self.bases) + " not found next to the setup")

    def read(self, i: int, off: int, n: int) -> bytes:
        out = bytearray()
        d, hl, size = self.get(i)
        if off < hl or off > size:
            raise InnoError(f"offset {off} outside slice {i}")
        while len(out) < n:
            take = min(n - len(out), size - off)
            out += d[off:off + take]
            if len(out) < n:
                i += 1
                d, hl, size = self.get(i)
                off = hl
            else:
                break
        return bytes(out)


class _Chunks:
    """setup-1 chunk reader. Solid chunks are decoded incrementally: one streaming decompressor per chunk is kept and
    only extended as far as the file locations need (locations come in chunk order), so a big solid chunk is decoded
    once instead of once per file and only what is referenced is charged to the decompression budget."""
    STEP = 8 << 20

    def __init__(self, data, base, method, rep, slices=None):
        self.data, self.base, self.method, self.rep, self.slices = data, base, method, rep, slices
        self.key, self.state = None, None  # state: [decoder | None, output bytearray, done, pending input]
        self.crypt_key = self.base_nonce = None  # XChaCha20 (6.4+) when the password is known
        self.arc4 = None  # (hash name, password bytes): ARC4 (4.2 - 6.3) when the password is known

    def _decoder(self, raw: bytes):
        m = self.method
        if m == "lzma1":
            if len(raw) < 5:
                raise InnoError("LZMA properties truncated")
            p = raw[0]
            if p >= 9 * 5 * 5:
                raise InnoError(f"bad LZMA properties byte {p:#x}")
            ds = max(struct.unpack_from("<I", raw, 1)[0], 4096)
            return lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA1, "dict_size": ds, "lc": p % 9,
                                                                    "lp": (p // 9) % 5, "pb": p // 45}]), raw[5:]
        if m == "lzma2":
            if not raw:
                raise InnoError("LZMA2 properties missing")
            p = raw[0]
            if p > 40:
                raise InnoError(f"bad LZMA2 dictionary property {p}")
            ds = 0xFFFFFFFF if p == 40 else (2 | (p & 1)) << (p // 2 + 11)
            return lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "dict_size": max(ds, 4096)}]), raw[1:]
        if m == "zlib":
            return zlib.decompressobj(), raw
        if m == "bzip2":
            return bz2.BZ2Decompressor(), raw
        raise InnoError(f"unknown compression {m}")

    def get(self, off: int, csize: int, need: int, compressed: bool, encrypted: bool, first_slice: int = 0):
        key = (first_slice, off, compressed)
        st = self.state if self.key == key else None
        if st is None:
            salt = None
            if self.slices is not None:  # DiskSpanning: the chunk may continue in the following slice files
                sl = 8 if encrypted and self.arc4 is not None else 0
                blob = self.slices.read(first_slice, off, 4 + sl + csize)
                if blob[:4] != b"zlb\x1a":
                    raise InnoError(f"no zlb chunk magic at slice {first_slice} offset {off}")
                if sl:
                    salt = blob[4:12]
                raw = blob[4 + sl:]
                p = off
            else:
                p = self.base + off
                if bytes(self.data[p:p + 4]) != b"zlb\x1a":
                    raise InnoError(f"no zlb chunk magic at {p}")
                if encrypted and self.arc4 is not None:  # 8-byte per-chunk salt after the magic, outside the chunk size
                    salt, p = bytes(self.data[p + 4:p + 12]), p + 8
                raw = self.data[p + 4:p + 4 + csize]
            if len(raw) < csize:
                raise InnoError(f"chunk at {p} truncated ({len(raw)} of {csize} bytes)")
            if encrypted:
                if salt is not None:  # key = SHA-1 (5.3.9+) / MD5 of salt + password, first 1000 keystream bytes dropped
                    from ..arc4 import ARC4
                    rc4 = ARC4(hashlib.new(self.arc4[0], salt + self.arc4[1]).digest())
                    rc4.discard(1000)
                    raw = rc4.crypt(bytes(raw))
                elif self.crypt_key is None:
                    raise InnoError("chunk is encrypted (password-protected installer)")
                else:
                    from .. import chacha
                    raw = chacha.xchacha20(self.crypt_key, _nonce(self.base_nonce, off, first_slice)).crypt(bytes(raw))
            self.key = key
            if not compressed or self.method == "stored":
                out = bytes(raw)
                budget.charge(len(out))
                self.state = st = [None, out, True, b""]
            elif self.method == "zstd":
                from .. import zstd
                try:
                    out = zstd.decompress(bytes(raw), max_output=max(budget.inflate_cap(floor=need), need))
                except zstd.ZstdError as ex:
                    raise InnoError(f"zstd: {ex}") from None
                budget.charge(len(out))
                self.state = st = [None, out, True, b""]
            else:
                dec, inp = self._decoder(bytes(raw))
                self.state = st = [dec, bytearray(), False, inp]
        dec, out, done, inp = st
        if not done and len(out) < need:
            # never past the per-stream / total caps (the cap is lifted to what the locations need)
            limit = len(out) + min(budget.remaining(), max(budget.inflate_cap(floor=need), need) - len(out))
            while not done and len(out) < need and len(out) < limit:
                want = min(max(need - len(out), self.STEP), limit - len(out))
                if want <= 0:
                    break
                if isinstance(dec, lzma.LZMADecompressor) or isinstance(dec, bz2.BZ2Decompressor):
                    got = dec.decompress(inp, max_length=want)
                    inp = b""
                    done = dec.eof or (dec.needs_input and not got)
                else:  # zlib
                    got = dec.decompress(inp, want)
                    inp = dec.unconsumed_tail
                    done = dec.eof or (not inp and not got)
                if not got and not done:
                    done = True
                out += got
                budget.charge(len(got))
            st[1], st[2], st[3] = out, done, inp
        return out


# String fields of TSetupHeader for data versions newer than the decoded range (from Inno Setup's Shared.Struct.pas);
# other versions >= 5.1.13 share the first 12 (AppName .. DefaultGroupName).
_NEW_HEADER_STRINGS = {
    (6, 7, 0, 0): ["app_name", "app_versioned_name", "app_id", "app_copyright", "app_publisher", "app_publisher_url",
                   "app_support_phone", "app_support_url", "app_updates_url", "app_version", "default_dir_name",
                   "default_group_name", "base_filename", "uninstall_files_dir", "uninstall_display_name",
                   "uninstall_display_icon", "app_mutex", "default_user_info_name", "default_user_info_org",
                   "default_user_info_serial", "app_readme_file", "app_contact", "app_comments", "app_modify_path",
                   "create_uninstall_registry_key", "uninstallable", "close_applications_filter", "setup_mutex",
                   "changes_environment", "changes_associations", "architectures_allowed",
                   "architectures_install_in_64bit_mode", "close_applications_filter_excludes",
                   "seven_zip_library_name", "use_previous_app_dir", "use_previous_group", "use_previous_setup_type",
                   "use_previous_tasks", "use_previous_user_info"],
}
_NEW_HEADER_STRINGS[(7, 1, 1, 0)] = [k for k in _NEW_HEADER_STRINGS[(6, 7, 0, 0)] if k != "base_filename"]
_COMMON12 = _NEW_HEADER_STRINGS[(6, 7, 0, 0)][:12]


def _leading_strings(b1: bytes, ver, uni, rep) -> dict:
    names = _NEW_HEADER_STRINGS.get(_v4(ver)) or (_COMMON12 if _v4(ver) >= (5, 1, 13, 0) else [])
    r = _R(b1, uni)
    out = {}
    try:
        for k in names:
            out[k] = r.s()
        if _v4(ver) in _NEW_HEADER_STRINGS:
            for k in ("license_text", "info_before_text", "info_after_text"):
                out[k] = r.a().decode("cp1252", "replace")
            out["compiled_code_bytes"] = len(r.a())
    except InnoError as ex:
        rep.warn(f"Inno setup header strings not decoded: {ex}")
    return out


AMBIGUOUS = {(5, 5, 7, 0): [(5, 6, 0, 0)]}  # innoextract: a 5.5.7 ID may be 5.6.0 data


def _parse_block1(b1: bytes, ver, uni) -> dict:
    """Parse setup-0 block 1 with the layout of ``ver`` (no side effects; used to try ambiguous versions)."""
    L = _Layout(ver, uni)
    r = _R(b1, uni)
    W = []
    P = {"version": _v4(ver), "layout": L, "reader": r, "warnings": W, "entries": {}, "images": [], "dlls": [],
         "ok": True, "left": None}
    try:
        H = L.header(r)
    except (InnoError, struct.error) as ex:
        raise InnoError(f"setup header not decoded: {ex}") from None
    P["header"] = H
    cnt = H["counts"]
    ok = True
    for key, name in ENTRY_ORDER:
        n = cnt.get(key, 0)
        lst = []
        P["entries"][name] = lst
        if not ok:
            continue
        if n < 0 or n > len(b1):
            W.append(f"Inno {name}: implausible count {n}; records from here on not decoded")
            ok = False
            continue
        fn = getattr(L, READER[key])
        for i in range(n):
            st = r.p
            try:
                e = fn(r)
            except (InnoError, struct.error) as ex:
                W.append(f"Inno {name}[{i}] at header byte {st} not decoded: {ex}; the rest of the header block is not decoded")
                ok = False
                break
            e["index"] = i
            lst.append(e)
        if key == "language" and lst and not uni:
            r.cp = "cp1252" if any(x.get("codepage") == 1252 for x in lst) else f"cp{lst[0]['codepage']}"
    if ok:
        try:
            kinds = ["wizard_image", "wizard_small_image"] + (["wizard_back_image"] if L.ge(6, 7, 0) else [])
            if L.ge(6, 6, 0):  # then the same lists for the dynamic dark style; 6.6.1+: count -1 = same as above
                kinds += [k + "_dynamic_dark" for k in kinds]
            for kind in kinds:
                k = r.i32() if L.ge(5, 6, 0) else 1
                if k == -1 and L.ge(6, 6, 1):
                    P.setdefault("same_images", []).append(kind)
                    continue
                if not 0 <= k <= 64:
                    raise InnoError(f"implausible {kind} count {k}")
                for j in range(k):
                    P["images"].append((kind, j, r.bstr()))
            if H["compression"] in ("bzip2", "zlib", "zstd"):
                P["dlls"].append(("decompressor.dll", r.bstr()))
            if "EncryptionUsed" in H["options"] and L.lt(6, 4, 0):
                P["dlls"].append(("decrypt.dll", r.bstr()))
            if H.get("seven_zip_library_name"):
                P["dlls"].append((H["seven_zip_library_name"].replace("\\", "/").split("/")[-1] or "7z.dll", r.bstr()))
            P["left"] = len(b1) - r.p
        except (InnoError, struct.error) as ex:
            W.append(f"Inno wizard images / DLLs not decoded: {ex}")
            ok = False
    P["ok"] = ok
    return P


# ------------------------------------------------------------------------------------------------------- decode
def decode(data: bytes, ldr: dict, path: str, opts, rep, cov=None):
    """-> (info dict, end offset of the installer data). Children are appended to rep.children."""
    from .containers import convert_child
    info = {"setup_ldr": {k: v for k, v in ldr.items()}}
    if cov is not None:
        cov.mark(ldr["offset"], ldr["size"], "Inno SetupLdr offset table")
    if ldr.get("crc_ok") is False:
        rep.warn(f"Inno SetupLdr offset table CRC32 mismatch (stored {ldr['table_crc32']})")
    if ldr.get("total_size") and len(data) < ldr["total_size"]:
        rep.warn(f"Inno installer truncated: {len(data)} of {ldr['total_size']} bytes")
    s0 = ldr["setup0_offset"]
    if not 0 < s0 < len(data) - 64:
        raise InnoError(f"setup-0 offset {s0} outside the file")
    vid, ver, uni = parse_version_id(bytes(data[s0:s0 + 64]))
    info["setup_data_version_id"] = vid
    if ver is None:
        raise InnoError(f"no 'Inno Setup Setup Data' ID at setup-0 offset {s0} (found {vid[:40]!r})")
    info["setup_data_version"], info["unicode"] = _vs(ver), uni
    ends = [ldr["offset"] + ldr["size"], s0 + 64]
    if cov is not None:
        cov.mark(s0, 64, "Inno setup-0 version ID")
    supported = MIN_DECODED <= _v4(ver) <= MAX_DECODED or _v4(ver) in NEW_DECODED
    if _v4(ver) in NEW_DECODED:
        info["setup_data_layout"] = f"Inno Setup {NEW_DECODED[_v4(ver)]}"
    wide = _v4(ver) >= (6, 7, 0, 0)  # TCompressedBlockHeader.StoredSize: Int64 from 6.7.0 (LongWord before)
    if not supported:
        rep.warn(f"Inno Setup data version {_vs(ver)} is outside the decoded range ({_vs(MIN_DECODED)} - 6.4.x, "
                 f"{', '.join(_vs(v) for v in NEW_DECODED)}): loader table, version ID, block checks and the leading "
                 "setup-header strings are reported; setup records and files are not decoded")
    p0 = s0 + 64
    full_enc = False
    crypt = None  # (key, base nonce) once a password passed the password test
    if _v4(ver) >= (6, 5, 0, 0):  # TSetupEncryptionHeader, CRC32-protected, before the blocks
        if p0 + 53 > len(data):
            raise InnoError("setup-0 encryption header truncated")
        crc, use = struct.unpack_from("<IB", data, p0)
        eh = bytes(data[p0 + 4:p0 + 53])
        n_off, n_slice, *n_rest = struct.unpack_from("<qi3i", eh, 21)
        info["encryption_header"] = {
            "crc_ok": zlib.crc32(eh) == crc, "use": ["none", "files", "full"][use] if use < 3 else f"unknown({use})",
            "kdf_salt": eh[1:17].hex(), "kdf_iterations": struct.unpack_from("<i", eh, 17)[0],
            "base_nonce": {"random_xor_start_offset": n_off, "random_xor_first_slice": n_slice,
                           "remaining_random": [x & 0xFFFFFFFF for x in n_rest]},
            "password_test": f"{struct.unpack_from('<I', eh, 45)[0]:08X}"}
        if not info["encryption_header"]["crc_ok"]:
            rep.warn("Inno setup-0 encryption header CRC32 mismatch")
        p0 += 53
        ends.append(p0)
        use_s = info["encryption_header"]["use"]
        if use_s in ("files", "full"):
            kdf = {"salt": eh[1:17], "iterations": struct.unpack_from("<i", eh, 17)[0], "base_nonce": eh[21:45],
                   "password_test": eh[45:49]}
            crypt_key, tried = _find_key(kdf, opts, rep, "setup-0")
            info["encryption_header"]["password"] = "ok" if crypt_key else ("wrong" if tried else "not given")
            if crypt_key:
                crypt = (crypt_key, kdf["base_nonce"])
            miss = f" ({tried} password(s) tried, none passed the password test)" if tried else " (use --password)"
            if use_s == "files" and not crypt_key:
                rep.warn("Inno installer uses Encryption=yes (XChaCha20, PBKDF2-SHA256 key): file chunks are encrypted "
                         f"and need the password{miss}; records are decoded, file contents are not")
            if use_s == "full":
                full_enc = not crypt_key
                if not crypt_key:
                    rep.warn("Inno setup-0 is fully encrypted (Encryption=full, XChaCha20): headers and files need the "
                             f"password{miss}; only the loader, setup.e32 and the block extents are decoded")
    b1 = b2 = i2 = None
    e2 = p0
    if full_enc:  # the block headers (CRC32, size, compressed flag) are plain; their contents are not
        info["blocks"] = []
        q = p0
        for what in ("setup-0 block 1 (headers, encrypted)", "setup-0 block 2 (file locations, encrypted)"):
            hl = 13 if wide else 9
            if q + hl > len(data):
                rep.warn(f"Inno {what}: header past the end of the file")
                break
            crc, stored, comp = struct.unpack_from("<IQB" if wide else "<IIB", data, q)
            ok = zlib.crc32(bytes(data[q + 4:q + hl])) == crc
            info["blocks"].append({"offset": q, "stored_size": stored, "compressed": bool(comp), "header_crc_ok": ok,
                                   "encrypted": True})
            if not ok or q + hl + stored > len(data):
                rep.warn(f"Inno {what}: bad block header or truncated")
                break
            q += hl + stored
            ends.append(q)
            e2 = q
        if cov is not None and e2 > p0:
            cov.mark(s0 + 64, e2 - s0 - 64, "Inno setup-0 blocks (encrypted)")
    else:
        from .. import chacha
        full_dec = crypt is not None and info["encryption_header"]["use"] == "full"
        c1 = chacha.xchacha20(crypt[0], _nonce(crypt[1], 0, -2)) if full_dec else None
        c2 = chacha.xchacha20(crypt[0], _nonce(crypt[1], 0, -3)) if full_dec else None
        try:
            b1, e1, i1 = read_block(data, p0, ver, "setup-0 block 1 (headers)", rep, wide, c1)
        except (InnoError, lzma.LZMAError, zlib.error) as ex:
            if supported:
                raise
            try:  # unknown newer version: the block header width is a guess, try the other one
                b1, e1, i1 = read_block(data, p0, ver, "setup-0 block 1 (headers)", rep, not wide)
                wide = not wide
            except (InnoError, lzma.LZMAError, zlib.error):
                rep.warn(f"Inno setup-0 block 1 not read: {ex}")
                return info, max(ends)
        ends.append(e1)
        e2 = e1
        try:
            b2, e2, i2 = read_block(data, e1, ver, "setup-0 block 2 (file locations)", rep, wide, c2)
            ends.append(e2)
        except (InnoError, lzma.LZMAError, zlib.error) as ex:
            rep.warn(f"Inno setup-0 block 2 not read: {ex}")
        info["blocks"] = [i1] + ([i2] if i2 else [])
        if cov is not None:
            cov.mark(s0 + 64, e2 - s0 - 64, "Inno setup-0 blocks (decoded)")
    # setup.e32
    eo = ldr.get("exe_offset")
    if eo:
        try:
            exe, ee, ie = read_block(data, eo, ver if _v4(ver) >= (4, 1, 6) else (5, 0, 0), "setup.e32", rep, wide)
            want = ldr["exe_crc32"] & 0xFFFFFFFF
            ie["crc_ok"] = False
            if _v4(ver) >= (4, 1, 8):  # setup.e32 is stored with the CALL/JMP address filter
                un = unfilter_calls(exe, flip=_v4(ver) >= (5, 3, 9), old4108=_v4(ver) < (5, 2, 0), block=0)
                if zlib.crc32(un) == want:
                    exe, ie["crc_ok"], ie["call_filter"] = un, True, True
            if not ie["crc_ok"]:
                ie["crc_ok"] = zlib.crc32(exe) == want
            ie["size_ok"] = len(exe) == ldr["exe_uncompressed_size"]
            info["setup_e32"] = ie
            ends.append(ee)
            if cov is not None:
                cov.mark(eo, ee - eo, "Inno setup.e32 (compressed Setup program)")
            if not ie["crc_ok"]:
                rep.warn("Inno setup.e32 CRC32 does not match the loader table")
            ch = convert_child(exe, f"{path}!/$inno/setup.e32", opts)
            ie["child"], ie["detected"] = len(rep.children), ch.format_id
            rep.children.append(ch)
        except (InnoError, lzma.LZMAError, zlib.error, struct.error) as ex:
            rep.warn(f"Inno setup.e32 not decoded: {type(ex).__name__}: {ex}")
    if full_enc:
        return info, max(ends)
    if not supported:
        info["header_block_bytes"] = len(b1)
        info["header_strings"] = _leading_strings(b1, ver, uni, rep)
        return info, max(ends)
    cands = [_v4(ver)] + [c for c in AMBIGUOUS.get(_v4(ver), []) if c not in (_v4(ver),)]
    tries = []
    for c in cands:
        P = _parse_block1(b1, c, uni)
        tries.append(P)
        if P["ok"] and P["left"] == 0:
            break
    P = next((t for t in tries if t["ok"] and t["left"] == 0), tries[0])
    if P["version"] != _v4(ver):
        info["layout_version"] = _vs(P["version"])
        rep.warn(f"Inno setup data ID says {_vs(ver)} but the records parse as {_vs(P['version'])} "
                 "(known ambiguity of this ID); decoded with that layout")
    for w in P["warnings"]:
        rep.warn(w)
    L, r, H = P["layout"], P["reader"], P["header"]
    info["header"] = H
    cnt = H["counts"]
    for key, name in ENTRY_ORDER:
        info[name] = P["entries"].get(name, [])
    if P.get("same_images"):
        info["wizard_images_same_as_light"] = P["same_images"]  # count -1: dynamic-dark list = the light one
    if P["ok"]:
        info["wizard_images"] = []
        for kind, j, b in P["images"]:
            rec = {"kind": kind, "index": j, "size": len(b)}
            if b:
                ch = convert_child(b, f"{path}!/$inno/{kind}_{j}.bmp", opts)
                rec["child"], rec["detected"] = len(rep.children), ch.format_id
                rep.children.append(ch)
            info["wizard_images"].append(rec)
        info["embedded_dlls"] = []
        for nm, b in P["dlls"]:
            rec = {"name": nm, "size": len(b)}
            if b:
                ch = convert_child(b, f"{path}!/$inno/{nm}", opts)
                rec["child"], rec["detected"] = len(rep.children), ch.format_id
                rep.children.append(ch)
            info["embedded_dlls"].append(rec)
        if P["left"]:
            rep.warn(f"Inno header block: {P['left']} bytes left after the last record (layout mismatch?)")
            info["header_block_unparsed"] = {"offset": r.p, "bytes": P["left"]}
    info["header_block_bytes"] = len(b1)
    cp = r.cp
    # languages: messages + license texts
    for e in info["languages"]:
        lcp = f"cp{e['codepage']}" if "codepage" in e else cp
        e["messages"] = _messages(e.pop("_data"), uni, lcp)
        for k in ("license_text", "info_before_text", "info_after_text"):
            b = e.pop("_" + k)
            e[k] = b.decode(lcp, "replace") if b else ""
    for m in info["custom_messages"]:
        v = m.pop("_value")
        li = m["language_index"]
        lcp = info["languages"][li]["codepage"] if not uni and 0 <= li < len(info["languages"]) and "codepage" in info["languages"][li] else 1252
        m["value"] = v.decode("utf-16-le", "replace") if uni else v.decode(f"cp{lcp}", "replace")
        m["language"] = info["languages"][li]["name"] if 0 <= li < len(info["languages"]) else "(all)"
    if L.ge(5, 2, 5) and getattr(L, "compiled_code", b""):
        cc = L.compiled_code
        ch = convert_child(cc, f"{path}!/$inno/CompiledCode.bin", opts)
        H["compiled_code"]["child"], H["compiled_code"]["detected"] = len(rep.children), ch.format_id
        rep.children.append(ch)
    # data entries
    de = []
    if b2 is not None:
        r2 = _R(b2, uni)
        n = cnt.get("file_location", 0)
        for i in range(max(0, n)):
            try:
                e = L.data_entry(r2)
            except (InnoError, struct.error) as ex:
                rep.warn(f"Inno file location {i} not decoded: {ex}")
                break
            e["index"] = i
            de.append(e)
        if r2.p != len(b2):
            rep.warn(f"Inno file-location block: {len(b2) - r2.p} bytes left after {len(de)} entries (layout mismatch?)")
    info["data_entries"] = de
    if crypt is None and "encryption_kdf" in H and "Password" in H.get("options", []):  # 6.4.x: KDF in the header
        k = H["encryption_kdf"]
        kdf = {"salt": bytes.fromhex(k["salt"]), "iterations": k["iterations"], "base_nonce": bytes.fromhex(k["base_nonce"]),
               "password_test": bytes.fromhex(H["password_test"])}
        if any("ChunkEncrypted" in e["flags"] for e in de):
            key, tried = _find_key(kdf, opts, rep, "header")
            H["password"] = "ok" if key else ("wrong" if tried else "not given")
            if key:
                crypt = (key, kdf["base_nonce"])
    elif crypt is None and ("password_sha1" in H or "password_md5" in H) and "Password" in H.get("options", []) \
            and any("ChunkEncrypted" in e["flags"] for e in de):  # 4.2 - 6.3: ARC4, password hash in the header
        crypt = _find_arc4(H, uni, opts)
        H["password"] = "ok" if crypt else ("wrong" if [p for p in (getattr(opts, "passwords", ()) or ()) if p] else "not given")
    _files(data, info, de, L, ldr, path, opts, rep, cov, ends, crypt)
    return info, max(ends)


def _find_arc4(H: dict, unicode: bool, opts):
    """4.2.2 - 6.3: the header holds HASH("PasswordCheckHash" + 8-byte salt + password) (SHA-1 from 5.3.9, MD5 before);
    the password bytes are UTF-16LE in Unicode setups, the ANSI code page otherwise. -> ("arc4", hash, bytes) | None."""
    alg = "sha1" if "password_sha1" in H else "md5"
    want, salt = bytes.fromhex(H["password_" + alg]), bytes.fromhex(H.get("password_salt", ""))
    for pw in (p for p in (getattr(opts, "passwords", ()) or ()) if p):
        cands = [pw.encode("utf-16-le")]
        if not unicode:  # the compiling machine's ANSI code page is unknown: try the common ones
            cands = []
            for cp in ("cp1252", "cp1251", "cp1250", "cp932", "cp936", "utf-8"):
                try:
                    b = pw.encode(cp)
                except UnicodeEncodeError:
                    continue
                if b not in cands:
                    cands.append(b)
        for b in cands:
            if hashlib.new(alg, b"PasswordCheckHash" + salt + b).digest() == want:
                return ("arc4", alg, b)
    return None


def _files(data, info, de, L, ldr, path, opts, rep, cov, ends, crypt=None):
    from .containers import convert_child
    H = info["header"]
    base = ldr.get("setup1_offset") or 0
    slices = None
    if not base:
        if not de:
            return
        import os
        stem = os.path.splitext(os.path.basename(path.split("!/")[0]))[0] if path else ""
        slices = _Slices(path.split("!/")[0] if path and "!/" not in path else "", [stem, H.get("base_filename"), "setup"],
                         H.get("slices_per_disk") or 1, rep)
        info["disk_slices"] = slices.files
    chunks = _Chunks(data, base, H["compression"], rep, slices)
    if crypt and crypt[0] == "arc4":
        chunks.arc4 = crypt[1:]
    elif crypt:
        chunks.crypt_key, chunks.base_nonce = crypt
    by_loc = {}
    for f in info["files"]:
        by_loc.setdefault(f["location"], []).append(f)
    done = {}
    seen_chunks = {}
    missing_slices: dict = {}
    enc = 0
    for e in de:
        compressed = "ChunkCompressed" in e["flags"]
        if L.lt(4, 2, 5):
            compressed = True
        arc4_salt = 8 if "ChunkEncrypted" in e["flags"] and L.lt(6, 4, 0) else 0  # salt between magic and data
        seen_chunks[e["chunk_offset"]] = max(seen_chunks.get(e["chunk_offset"], 0), e["chunk_compressed_size"] + arc4_salt)
        targets = by_loc.get(e["index"], [])
        name = targets[0]["destination"] if targets else f"$inno_data/location_{e['index']}"
        if not name and targets and targets[0].get("file_type") == "uninstaller_exe":
            name = "$inno/uninstaller.exe"  # pre-5.0 setups store the uninstaller as a file entry without a destination
        if (e["first_slice"] or e["last_slice"]) and slices is None:
            rep.warn(f"Inno file location {e['index']} is in disk slice {e['first_slice']}..{e['last_slice']}: not read")
            continue
        if "ChunkEncrypted" in e["flags"] and crypt:
            e["encrypted"] = e["decrypted"] = True
        elif "ChunkEncrypted" in e["flags"]:
            e["encrypted"] = True
            for f in targets:
                f["encrypted"], f["size"], f["timestamp"] = True, e["size"], e["timestamp"]
            enc += 1
            continue
        try:
            ck = chunks.get(e["chunk_offset"], e["chunk_compressed_size"], e["offset_in_chunk"] + e["size"],
                            compressed, "ChunkEncrypted" in e["flags"], e["first_slice"])
        except (InnoError, lzma.LZMAError, zlib.error, OSError, EOFError) as ex:
            if slices is not None and "not found next to the setup" in str(ex):
                missing_slices.setdefault(str(ex), []).append(e["index"])
                continue
            rep.warn(f"Inno {name!r}: chunk not decoded: {type(ex).__name__}: {ex}")
            continue
        b = bytes(ck[e["offset_in_chunk"]:e["offset_in_chunk"] + e["size"]])
        if len(b) < e["size"]:
            rep.warn(f"Inno {name!r}: only {len(b)} of {e['size']} bytes decoded")
            e["complete"] = False
        if "CallInstructionOptimized" in e["flags"]:
            b = unfilter_calls(b, flip=L.ge(5, 3, 9), old4108=L.lt(5, 2, 0))
        for alg in ("sha256", "sha1", "md5"):
            if alg in e:
                e["checksum_ok"] = hashlib.new(alg, b).hexdigest() == e[alg]
                break
        if e.get("checksum_ok") is False and e.get("complete", True):
            rep.warn(f"Inno {name!r}: checksum mismatch")
        ch = convert_child(b, f"{path}!/" + name.replace("\\", "/"), opts)
        ch.source["inno_destination"] = name
        e["child"], e["detected"] = len(rep.children), ch.format_id
        rep.children.append(ch)
        for f in targets:
            f["data_child"], f["size"], f["detected"] = e["child"], e["size"], ch.format_id
            f["checksum_ok"] = e.get("checksum_ok")
            f["timestamp"] = e["timestamp"]
        done[e["index"]] = e
    if enc:
        pw = H.get("password") or (info.get("encryption_header") or {}).get("password")
        why = "none of the given passwords passed the password test" if pw == "wrong" else \
            "password needed, use --password" if pw == "not given" else "not decrypted"
        rep.warn(f"Inno: {enc} file location(s) are in encrypted chunks ({why}): contents not extracted")
    for msg, locs in missing_slices.items():
        rep.warn(f"Inno setup-1 data is external (DiskSpanning): {len(locs)} file location(s) not read: {msg}")
    end1 = base
    for o, cs in seen_chunks.items():
        end1 = max(end1, base + o + 4 + cs)
    if seen_chunks and slices is None:
        ends.append(end1)
        if cov is not None:
            cov.mark(base, end1 - base, "Inno setup-1 file data chunks (decoded)")
    unref = [e["index"] for e in de if e["index"] not in by_loc]
    if unref:
        info["unreferenced_locations"] = unref
        rep.warn(f"{len(unref)} Inno file location(s) not referenced by any [Files] entry: kept as $inno_data children")
    missing = sorted({f["location"] for f in info["files"] if f["location"] >= len(de)} - {-1})
    if missing:
        rep.warn(f"Inno [Files] entries reference {len(missing)} missing file location(s): {missing[:10]}")


# ------------------------------------------------------------------------------------------------------- markdown
def _attrs(v):
    return ", ".join(n for b, n in ATTRS if v & b) or None


def markdown(info: dict, opts, rep) -> None:
    L = info["setup_ldr"]
    H = info.get("header") or info.get("header_strings") or {}
    rows = [("setup data", info["setup_data_version_id"]), ("loader", f"{L['loader_version']} rev {L.get('revision', '-')}"),
            ("loader table CRC", L.get("crc_ok")), ("app", H.get("app_name")), ("version", H.get("app_version")),
            ("publisher", H.get("app_publisher")), ("app id", H.get("app_id")), ("default dir", H.get("default_dir_name")),
            ("group", H.get("default_group_name")), ("compression", H.get("compression")),
            ("privileges", H.get("privileges_required")),
            ("encryption", (lambda e: e and e.get("use") != "none" and f"{e['use']} (password {e.get('password', 'not given')})")(info.get("encryption_header"))
             or (H.get("password") and f"files (password {H['password']})")), ("options", ", ".join(H.get("options", [])) or None),
            ("files", len(info.get("files", [])) or None), ("file locations", len(info.get("data_entries", [])) or None),
            ("languages", ", ".join(x["name"] for x in info.get("languages", [])) or None)]
    rep.markdown_sections.append(("Inno Setup installer", table([{"field": k, "value": v} for k, v in rows if v not in (None, "")], opts)))
    if info.get("files"):
        rep.markdown_sections.append(("Inno Setup [Files]", table([
            {"destination": f["destination"], "source": f["source"], "size": f.get("size", f.get("external_size")),
             "time": f.get("timestamp"), "components": f["components"] or None, "tasks": f["tasks"] or None,
             "flags": ", ".join(f["options"]) or None, **({"bitness": f["bitness"]} if "bitness" in f else {}),
             **({"verification": f["verification"]["type"]} if "verification" in f else {}),
             **({"encrypted": True} if f.get("encrypted") else {}),
             "checksum_ok": f.get("checksum_ok"), "detected": f.get("detected")}
            for f in info["files"]], opts)))
    for key, title, cols in (("directories", "[Dirs]", ("name", "components", "tasks", "options")),
                             ("issig_keys", "[ISSigKeys]", ("public_x", "public_y", "runtime_id")),
                             ("icons", "[Icons]", ("name", "filename", "parameters", "working_dir", "comment", "tasks")),
                             ("ini_entries", "[INI]", ("filename", "section", "key", "value")),
                             ("registry_entries", "[Registry]", ("root", "subkey", "value_name", "value_type", "value_data", "options")),
                             ("install_delete_entries", "[InstallDelete]", ("name", "type")),
                             ("uninstall_delete_entries", "[UninstallDelete]", ("name", "type")),
                             ("run_entries", "[Run]", ("filename", "parameters", "working_dir", "description", "options")),
                             ("uninstall_run_entries", "[UninstallRun]", ("filename", "parameters", "run_once_id", "options")),
                             ("types", "[Types]", ("name", "description", "type")),
                             ("components", "[Components]", ("name", "description", "types", "options")),
                             ("tasks", "[Tasks]", ("name", "description", "group_description", "options")),
                             ("custom_messages", "[CustomMessages]", ("language", "name", "value"))):
        lst = info.get(key) or []
        if lst:
            rep.markdown_sections.append((f"Inno Setup {title}", table([
                {c: (", ".join(e[c]) if isinstance(e.get(c), list) else e.get(c)) or None for c in cols} for e in lst], opts)))
    for lg in info.get("languages", []):
        m = lg.get("messages", {})
        if m.get("texts"):
            rep.markdown_sections.append((f"Inno Setup messages ({lg['name']}, LANGID {lg['language_id']})",
                                          table([{"index": i, "text": t} for i, t in enumerate(m["texts"])], opts)))
    for k in ("license_text", "info_before_text", "info_after_text"):
        if H.get(k):
            rep.markdown_sections.append((f"Inno Setup {k.replace('_', ' ')}", "```\n" + H[k] + "\n```"))
