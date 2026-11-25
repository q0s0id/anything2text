"""Mach-O executables: thin 32/64-bit (LE/BE) and fat/universal (fat32 + fat64).

Header (cpu, file type, flags), every load command (unknown ones kept raw): segments with
sections (contents described by offset/size/sha256, C-string sections listed), symtab
(nlist names/types/sections/library ordinals), dysymtab (groups, indirect table), dylibs
(load/weak/reexport/lazy/upward + ID with versions), dylinker, rpaths, UUID, build version
(platform, min OS, SDK, tools) and version-min, source version, LC_MAIN, (UNIX)THREAD entry
PC, encryption info, linkedit data commands (function starts decoded, data-in-code entries,
exports trie walked, chained fixups header/segments/imports, dyld info rebase/bind/lazy/weak
bind opcode summaries + bound symbol names, export trie), linker options, notes, fileset entries.

LC_CODE_SIGNATURE: SuperBlob index; CodeDirectory (version, flags, identifier, team id,
hash type, page size, code limit, exec segment, runtime version, cdhash) with every code
page hash recomputed and the special slots we can see (requirements, entitlements, DER
entitlements) verified; Requirements decompiled to Apple's requirement language;
entitlements as XML plist and DER; CMS signature (certificates, signer, CDHashes attribute).
Info.plist / CodeResources slots are verified by the IPA converter (pass ``external``).

Bytes outside headers, load commands, section contents and the linkedit tables are kept
as unparsed blobs with offsets. Fat slices become child reports.
"""
from __future__ import annotations

import hashlib
import struct

from ..core import Blob, Coverage, Report
from ..markdown import table
from ..registry import register

MAX_SYMBOLS = 20000
MAX_CSTRINGS = 3000
MAX_LIST = 5000

CPU = {1: "vax", 6: "mc680x0", 7: "x86", 0x01000007: "x86_64", 10: "mc98000", 11: "hppa", 12: "arm", 0x0100000C: "arm64",
       0x0200000C: "arm64_32", 13: "mc88000", 14: "sparc", 15: "i860", 18: "ppc", 0x01000012: "ppc64"}
ARM_SUB = {0: "arm", 5: "armv4t", 6: "armv6", 7: "armv5", 8: "xscale", 9: "armv7", 10: "armv7f", 11: "armv7s", 12: "armv7k",
           13: "armv8", 14: "armv6m", 15: "armv7m", 16: "armv7em"}
ARM64_SUB = {0: "arm64", 1: "arm64v8", 2: "arm64e"}
X86_SUB = {3: "all", 4: "arch1", 8: "x86_64h"}
FILETYPE = {1: "OBJECT", 2: "EXECUTE", 3: "FVMLIB", 4: "CORE", 5: "PRELOAD", 6: "DYLIB", 7: "DYLINKER", 8: "BUNDLE",
            9: "DYLIB_STUB", 10: "DSYM", 11: "KEXT_BUNDLE", 12: "FILESET", 13: "GPU_EXECUTE", 14: "GPU_DYLIB"}
MH_FLAGS = ["NOUNDEFS", "INCRLINK", "DYLDLINK", "BINDATLOAD", "PREBOUND", "SPLIT_SEGS", "LAZY_INIT", "TWOLEVEL", "FORCE_FLAT",
            "NOMULTIDEFS", "NOFIXPREBINDING", "PREBINDABLE", "ALLMODSBOUND", "SUBSECTIONS_VIA_SYMBOLS", "CANONICAL",
            "WEAK_DEFINES", "BINDS_TO_WEAK", "ALLOW_STACK_EXECUTION", "ROOT_SAFE", "SETUID_SAFE", "NO_REEXPORTED_DYLIBS", "PIE",
            "DEAD_STRIPPABLE_DYLIB", "HAS_TLV_DESCRIPTORS", "NO_HEAP_EXECUTION", "APP_EXTENSION_SAFE",
            "NLIST_OUTOFSYNC_WITH_DYLDINFO", "SIM_SUPPORT", None, None, None, "DYLIB_IN_CACHE"]
LC = {0x1: "SEGMENT", 0x2: "SYMTAB", 0x3: "SYMSEG", 0x4: "THREAD", 0x5: "UNIXTHREAD", 0x6: "LOADFVMLIB", 0x7: "IDFVMLIB",
      0x8: "IDENT", 0x9: "FVMFILE", 0xA: "PREPAGE", 0xB: "DYSYMTAB", 0xC: "LOAD_DYLIB", 0xD: "ID_DYLIB", 0xE: "LOAD_DYLINKER",
      0xF: "ID_DYLINKER", 0x10: "PREBOUND_DYLIB", 0x11: "ROUTINES", 0x12: "SUB_FRAMEWORK", 0x13: "SUB_UMBRELLA",
      0x14: "SUB_CLIENT", 0x15: "SUB_LIBRARY", 0x16: "TWOLEVEL_HINTS", 0x17: "PREBIND_CKSUM", 0x80000018: "LOAD_WEAK_DYLIB",
      0x19: "SEGMENT_64", 0x1A: "ROUTINES_64", 0x1B: "UUID", 0x8000001C: "RPATH", 0x1D: "CODE_SIGNATURE",
      0x1E: "SEGMENT_SPLIT_INFO", 0x8000001F: "REEXPORT_DYLIB", 0x20: "LAZY_LOAD_DYLIB", 0x21: "ENCRYPTION_INFO",
      0x22: "DYLD_INFO", 0x80000022: "DYLD_INFO_ONLY", 0x80000023: "LOAD_UPWARD_DYLIB", 0x24: "VERSION_MIN_MACOSX",
      0x25: "VERSION_MIN_IPHONEOS", 0x26: "FUNCTION_STARTS", 0x27: "DYLD_ENVIRONMENT", 0x80000028: "MAIN",
      0x29: "DATA_IN_CODE", 0x2A: "SOURCE_VERSION", 0x2B: "DYLIB_CODE_SIGN_DRS", 0x2C: "ENCRYPTION_INFO_64",
      0x2D: "LINKER_OPTION", 0x2E: "LINKER_OPTIMIZATION_HINT", 0x2F: "VERSION_MIN_TVOS", 0x30: "VERSION_MIN_WATCHOS",
      0x31: "NOTE", 0x32: "BUILD_VERSION", 0x80000033: "DYLD_EXPORTS_TRIE", 0x80000034: "DYLD_CHAINED_FIXUPS",
      0x80000035: "FILESET_ENTRY", 0x36: "ATOM_INFO", 0x37: "FUNCTION_VARIANTS", 0x38: "FUNCTION_VARIANT_FIXUPS",
      0x39: "TARGET_TRIPLE"}
DYLIB_CMDS = {0xC, 0xD, 0x80000018, 0x8000001F, 0x20, 0x80000023}
STR_CMDS = {0xE: "name", 0xF: "name", 0x27: "name", 0x8000001C: "path", 0x12: "umbrella", 0x13: "sub_umbrella",
            0x14: "client", 0x15: "sub_library", 0x39: "triple"}
LINKEDIT_CMDS = {0x1D, 0x1E, 0x26, 0x29, 0x2B, 0x2E, 0x80000033, 0x80000034, 0x36, 0x37, 0x38}
PLATFORM = {0: "unknown", 1: "macOS", 2: "iOS", 3: "tvOS", 4: "watchOS", 5: "bridgeOS", 6: "macCatalyst", 7: "iOSSimulator",
            8: "tvOSSimulator", 9: "watchOSSimulator", 10: "DriverKit", 11: "visionOS", 12: "visionOSSimulator", 13: "firmware",
            14: "sepOS"}
TOOL = {1: "clang", 2: "swift", 3: "ld", 4: "lld", 1024: "metal", 1025: "airlld", 1026: "airnt", 1027: "airnt-plugin",
        1028: "airpack", 1031: "gpuarchiver", 1032: "metal-framework"}
SECT_TYPE = ["regular", "zerofill", "cstring_literals", "4byte_literals", "8byte_literals", "literal_pointers",
             "non_lazy_symbol_pointers", "lazy_symbol_pointers", "symbol_stubs", "mod_init_func_pointers",
             "mod_term_func_pointers", "coalesced", "gb_zerofill", "interposing", "16byte_literals", "dtrace_dof",
             "lazy_dylib_symbol_pointers", "thread_local_regular", "thread_local_zerofill", "thread_local_variables",
             "thread_local_variable_pointers", "thread_local_init_function_pointers", "init_func_offsets"]
SECT_ATTR = [(0x80000000, "pure_instructions"), (0x40000000, "no_toc"), (0x20000000, "strip_static_syms"),
             (0x10000000, "no_dead_strip"), (0x08000000, "live_support"), (0x04000000, "self_modifying_code"),
             (0x02000000, "debug"), (0x400, "some_instructions"), (0x200, "ext_reloc"), (0x100, "loc_reloc")]
ZEROFILL = {1, 12, 18}
ZEROFILL_NAMES = {"zerofill", "gb_zerofill", "thread_local_zerofill"}
N_TYPE = {0x0: "UNDF", 0x2: "ABS", 0xE: "SECT", 0xC: "PBUD", 0xA: "INDR"}
SEG_FLAGS = [(1, "HIGHVM"), (2, "FVMLIB"), (4, "NORELOC"), (8, "PROTECTED_VERSION_1"), (0x10, "READ_ONLY")]
EXPORT_KIND = {0: "regular", 1: "thread_local", 2: "absolute"}
DICE_KIND = {1: "data", 2: "jump_table8", 3: "jump_table16", 4: "jump_table32", 5: "abs_jump_table32"}

# code signing
CSMAGIC = {0xFADE0C00: "Requirement", 0xFADE0C01: "Requirements", 0xFADE0C02: "CodeDirectory", 0xFADE0CC0: "EmbeddedSignature",
           0xFADE0CC1: "DetachedSignature", 0xFADE0B01: "BlobWrapper (CMS)", 0xFADE7171: "Entitlements",
           0xFADE7172: "DER Entitlements", 0xFADE0C05: "LaunchConstraint"}
CSSLOT = {0: "CodeDirectory", 1: "Info", 2: "Requirements", 3: "ResourceDir", 4: "Application", 5: "Entitlements",
          6: "RepSpecific", 7: "DER Entitlements", 8: "LaunchConstraint (self)", 9: "LaunchConstraint (parent)",
          10: "LaunchConstraint (responsible)", 11: "LibraryConstraint",
          0x1000: "AlternateCodeDirectory #0", 0x1001: "AlternateCodeDirectory #1", 0x1002: "AlternateCodeDirectory #2",
          0x1003: "AlternateCodeDirectory #3", 0x1004: "AlternateCodeDirectory #4", 0x10000: "CMS Signature",
          0x10001: "Identification"}
SPECIAL_SLOT = {1: "Info.plist", 2: "Requirements", 3: "CodeResources", 4: "Application", 5: "Entitlements", 6: "RepSpecific",
                7: "DER Entitlements", 8: "LaunchConstraint self", 9: "LaunchConstraint parent", 10: "LaunchConstraint responsible",
                11: "LibraryConstraint"}
HASH_TYPE = {1: ("sha1", 20), 2: ("sha256", 32), 3: ("sha256_truncated", 20), 4: ("sha384", 48), 5: ("sha512", 64)}
CS_FLAGS = [(0x1, "host"), (0x2, "adhoc"), (0x4, "get-task-allow"), (0x8, "installer"), (0x10, "forced-lv"),
            (0x20, "invalid-allowed"), (0x100, "hard"), (0x200, "kill"), (0x400, "check-expiration"), (0x800, "restrict"),
            (0x1000, "enforcement"), (0x2000, "library-validation"), (0x10000, "runtime"), (0x20000, "linker-signed")]
EXEC_SEG = [(0x1, "main_binary"), (0x10, "allow_unsigned"), (0x20, "debugger"), (0x40, "jit"), (0x80, "skip_lv"),
            (0x100, "can_load_cdhash"), (0x200, "can_exec_cdhash")]
REQ_TYPE = {1: "host", 2: "guest", 3: "designated", 4: "library", 5: "plugin"}


class MachOError(ValueError):
    pass


def _flags(v, tbl):
    return [n for b, n in tbl if v & b]


def _ver(v: int) -> str:
    return f"{v >> 16}.{(v >> 8) & 0xFF}.{v & 0xFF}"


def _src_ver(v: int) -> str:
    return ".".join(str(x) for x in (v >> 40, (v >> 30) & 0x3FF, (v >> 20) & 0x3FF, (v >> 10) & 0x3FF, v & 0x3FF))


def _cstr(b: bytes, p: int, end: int | None = None) -> str:
    end = len(b) if end is None else end
    if p < 0 or p >= end:
        return ""
    q = b.find(b"\0", p, end)
    return b[p:q if q >= 0 else end].decode("utf-8", "replace")


def _fixed(b: bytes) -> str:
    return b.split(b"\0", 1)[0].decode("utf-8", "replace")


def _uleb(b: bytes, p: int, end: int):
    v = s = 0
    while True:
        if p >= end:
            raise MachOError("ULEB128 runs past end")
        x = b[p]; p += 1
        v |= (x & 0x7F) << s
        s += 7
        if not x & 0x80:
            return v, p
        if s > 70:
            raise MachOError("ULEB128 too long")


def _sleb(b: bytes, p: int, end: int):
    v = s = 0
    while True:
        if p >= end:
            raise MachOError("SLEB128 runs past end")
        x = b[p]; p += 1
        v |= (x & 0x7F) << s
        s += 7
        if not x & 0x80:
            if x & 0x40:
                v -= 1 << s
            return v, p
        if s > 70:
            raise MachOError("SLEB128 too long")


def cpu_name(ct: int, st: int) -> str:
    base = CPU.get(ct, f"cpu_0x{ct:x}")
    sub = st & 0x00FFFFFF
    if ct == 12:
        return ARM_SUB.get(sub, f"arm_sub{sub}")
    if ct == 0x0100000C:
        n = ARM64_SUB.get(sub, f"arm64_sub{sub}")
        return n
    if ct == 0x01000007 and sub == 8:
        return "x86_64h"
    if ct == 7:
        return "i386"
    return base


def sniff_macho(head: bytes) -> float:
    m = head[:4]
    if m in (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe"):
        return 0.95
    if len(head) < 8:
        return 0.0
    if m in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        n = struct.unpack(">I", head[4:8])[0]
        if not 0 < n < 30:
            return 0.0  # Java class: bytes 4-7 = minor/major version (major >= 45)
        if len(head) >= 16:
            ct = struct.unpack(">I", head[8:12])[0]
            return 0.93 if ct in CPU else 0.4
        return 0.6
    return 0.0


# ------------------------------------------------------------------------------ thin Mach-O
def parse_thin(data: bytes, base: int = 0, external: dict | None = None) -> dict:
    """Parse one Mach-O image (``data`` = the slice). Offsets in the output are absolute
    (slice offset ``base`` added). Never raises for damaged files after the magic check."""
    warnings: list = []
    if len(data) < 28:
        raise MachOError("too short for a Mach-O header")
    m = data[:4]
    if m in (b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe"):
        e = "<"
    elif m in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf"):
        e = ">"
    else:
        raise MachOError(f"bad Mach-O magic {m.hex()}")
    is64 = m in (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf")
    hsize = 32 if is64 else 28
    if len(data) < hsize:
        raise MachOError("Mach-O header truncated")
    magic, ct, st, ft, ncmds, sizeofcmds, flags = struct.unpack_from(e + "7I", data, 0)
    hdr = {"magic": f"0x{magic:08x}", "bits": 64 if is64 else 32, "endian": "little" if e == "<" else "big",
           "cputype": ct, "cpusubtype": st, "arch": cpu_name(ct, st), "cpu_caps": (st >> 24) & 0xFF,
           "filetype": FILETYPE.get(ft, ft), "ncmds": ncmds, "sizeofcmds": sizeofcmds,
           "flags": flags, "flag_names": [MH_FLAGS[i] or f"bit{i}" for i in range(32) if flags >> i & 1]}
    if is64:
        hdr["reserved"] = struct.unpack_from(e + "I", data, 28)[0]
    cov = Coverage(len(data))
    cov.mark(0, hsize, "Mach-O header")
    out: dict = {"image_offset": base, "header": hdr, "load_commands": [], "segments": []}
    lc_end = hsize + sizeofcmds
    if lc_end > len(data):
        warnings.append(f"load commands ({sizeofcmds} bytes) run past the end of the image ({len(data)})")
        lc_end = len(data)
    p = hsize
    sections_all: list = []
    dylibs: list = []
    rpaths: list = []
    linkedit: list = []
    symtab_cmd = dysym_cmd = None
    code_sig = None
    for i in range(ncmds):
        if p + 8 > lc_end:
            warnings.append(f"load command {i} header past end of load-command area (only {i} of {ncmds} read)")
            break
        cmd, cmdsize = struct.unpack_from(e + "II", data, p)
        name = LC.get(cmd, f"0x{cmd:x}")
        lc = {"index": i, "offset": base + p, "cmd": name, "cmdsize": cmdsize}
        if cmdsize < 8 or p + cmdsize > lc_end:
            warnings.append(f"load command {i} ({name}) has bad cmdsize {cmdsize} at {base + p}")
            lc["error"] = "bad cmdsize"
            out["load_commands"].append(lc)
            break
        if cmdsize % (8 if is64 else 4):
            warnings.append(f"load command {i} ({name}) cmdsize {cmdsize} not aligned")
        body = data[p:p + cmdsize]
        cov.mark(p, cmdsize, f"load command {name}")
        try:
            _decode_lc(cmd, body, e, is64, lc, base, data, warnings)
        except (struct.error, MachOError, IndexError) as ex:
            lc["error"] = f"truncated/malformed: {ex}"
            lc["raw"] = Blob(body, base + p, name)
            warnings.append(f"load command {i} ({name}): {ex}")
        if cmd in (0x1, 0x19) and "segname" in lc:
            out["segments"].append(lc)
            sections_all.extend(lc.get("sections", []))
        elif cmd in DYLIB_CMDS and "name" in lc:
            dylibs.append({"kind": name, "name": lc["name"], "current_version": lc.get("current_version"),
                           "compatibility_version": lc.get("compatibility_version")})
        elif cmd == 0x8000001C and "path" in lc:
            rpaths.append(lc["path"])
        elif cmd == 0x2 and "symoff" in lc:
            symtab_cmd = lc
        elif cmd == 0xB and "nindirectsyms" in lc:
            dysym_cmd = lc
        if cmd in LINKEDIT_CMDS and "dataoff" in lc:
            linkedit.append((cmd, lc))
            if cmd == 0x1D:
                code_sig = lc
        if cmd in (0x22, 0x80000022) and "rebase_off" in lc:
            linkedit.append((cmd, lc))
        out["load_commands"].append(lc)
        p += cmdsize
    if p < hsize + sizeofcmds and p < len(data) and len(out["load_commands"]) == ncmds:
        warnings.append(f"{hsize + sizeofcmds - p} bytes of sizeofcmds not used by the {ncmds} load commands")

    def rng(off, size, label):
        """Mark a slice-relative range covered; returns the bytes or None if out of range."""
        if size == 0:
            return b""
        if off < 0 or off + size > len(data):
            warnings.append(f"{label}: range {base + off}+{size} outside the image ({len(data)} bytes)")
            if 0 <= off < len(data):
                cov.mark(off, len(data) - off, label)
                return data[off:]
            return None
        cov.mark(off, size, label)
        return data[off:off + size]

    # section contents
    for s in sections_all:
        if s["type"] in ZEROFILL_NAMES or s["size"] == 0:
            continue
        off = s["offset"] - base
        body = rng(off, s["size"], f"section {s['segname']},{s['sectname']}")
        if body is None:
            continue
        s["sha256"] = hashlib.sha256(body).hexdigest()
        if s["type"] == "cstring_literals":
            strs = [x.decode("utf-8", "replace") for x in body.split(b"\0") if x]
            s["strings_total"] = len(strs)
            s["strings"] = strs[:MAX_CSTRINGS]
    # encryption
    for lc in out["load_commands"]:
        if lc["cmd"] in ("ENCRYPTION_INFO", "ENCRYPTION_INFO_64") and lc.get("cryptid"):
            warnings.append(f"encrypted range {lc['cryptoff']}+{lc['cryptsize']} (cryptid {lc['cryptid']}): contents are FairPlay-encrypted")
    # symbols
    syms = []
    if symtab_cmd:
        so, ns, stro, strsz = symtab_cmd["symoff"], symtab_cmd["nsyms"], symtab_cmd["stroff"], symtab_cmd["strsize"]
        esz = 16 if is64 else 12
        sb = rng(so, ns * esz, "symbol table") or b""
        strtab = rng(stro, strsz, "string table") or b""
        sect_names = [f"{s['segname']},{s['sectname']}" for s in sections_all]
        n_ok = len(sb) // esz
        if n_ok < ns:
            warnings.append(f"symbol table truncated: {n_ok} of {ns} entries")
        for k in range(min(n_ok, MAX_SYMBOLS)):
            if is64:
                strx, ty, sect, desc, val = struct.unpack_from(e + "IBBhQ", sb, k * esz)
            else:
                strx, ty, sect, desc, val = struct.unpack_from(e + "IBBhI", sb, k * esz)
            sym = {"name": _cstr(strtab, strx), "value": val}
            if ty & 0xE0:
                sym["type"] = f"STAB(0x{ty:02x})"
            else:
                sym["type"] = N_TYPE.get(ty & 0x0E, f"0x{ty & 0x0E:x}")
                if ty & 0x01:
                    sym["external"] = True
                if ty & 0x10:
                    sym["private_external"] = True
            if sect:
                sym["section"] = sect_names[sect - 1] if 0 < sect <= len(sect_names) else sect
            if desc:
                sym["desc"] = desc & 0xFFFF
            if sym["type"] == "UNDF" and sym.get("external"):
                lo = (desc >> 8) & 0xFF
                sym["library_ordinal"] = lo
                if 0 < lo <= len(dylibs):
                    sym["library"] = dylibs[lo - 1]["name"]
                elif lo == 0xFE:
                    sym["library"] = "<dynamic lookup>"
                elif lo == 0xFF:
                    sym["library"] = "<executable>"
            weak_bit = 0x40 if sym["type"] == "UNDF" else 0x80  # N_WEAK_REF / N_WEAK_DEF
            if desc & weak_bit:
                sym["weak"] = True
            syms.append(sym)
        if ns > MAX_SYMBOLS:
            warnings.append(f"symbol listing capped at {MAX_SYMBOLS} of {ns}")
        out["symbols"] = syms
    if dysym_cmd:
        if dysym_cmd["nindirectsyms"]:
            ib = rng(dysym_cmd["indirectsymoff"], dysym_cmd["nindirectsyms"] * 4, "indirect symbol table") or b""
            ind = [struct.unpack_from(e + "I", ib, k * 4)[0] for k in range(min(len(ib) // 4, MAX_LIST))]
            out["indirect_symbols"] = [syms[x]["name"] if x < len(syms) else ("LOCAL" if x & 0x80000000 else x) for x in ind]
        for key, nm in (("extreloff", "nextrel"), ("locreloff", "nlocrel")):
            if dysym_cmd.get(nm):
                rng(dysym_cmd[key], dysym_cmd[nm] * 8, f"dysymtab {key}")
        if dysym_cmd.get("ntoc"):
            rng(dysym_cmd["tocoff"], dysym_cmd["ntoc"] * 8, "dysymtab toc")
        if syms:
            g = dysym_cmd
            out["symbol_groups"] = {"local": [g["ilocalsym"], g["nlocalsym"]], "external_defined": [g["iextdefsym"], g["nextdefsym"]],
                                    "undefined": [g["iundefsym"], g["nundefsym"]]}
    # linkedit data
    for cmd, lc in linkedit:
        if cmd in (0x22, 0x80000022):
            info = {}
            for k in ("rebase", "bind", "weak_bind", "lazy_bind", "export"):
                off, size = lc[k + "_off"], lc[k + "_size"]
                b = rng(off, size, f"dyld info {k}")
                if not b:
                    continue
                if k == "export":
                    info["exports"] = walk_trie(b, warnings)
                elif k == "rebase":
                    info["rebase_bytes"] = size
                else:
                    info[k] = bind_summary(b, k == "lazy_bind", dylibs, warnings)
            lc["decoded"] = info
            continue
        off, size = lc["dataoff"], lc["datasize"]
        b = rng(off, size, f"{lc['cmd']} data")
        if b is None:
            continue
        lc["sha256"] = hashlib.sha256(b).hexdigest()
        try:
            if cmd == 0x26:
                fs, addr, q = [], _text_vmaddr(out["segments"]), 0
                while q < len(b) and b[q]:
                    dlt, q = _uleb(b, q, len(b))
                    addr += dlt
                    fs.append(addr)
                lc["function_starts_total"] = len(fs)
                lc["function_starts"] = [f"0x{x:x}" for x in fs[:MAX_LIST]]
            elif cmd == 0x29:
                lc["entries"] = [{"offset": struct.unpack_from(e + "I", b, q)[0], "length": struct.unpack_from(e + "H", b, q + 4)[0],
                                  "kind": DICE_KIND.get(struct.unpack_from(e + "H", b, q + 6)[0], "?")} for q in range(0, len(b) - 7, 8)][:MAX_LIST]
            elif cmd == 0x80000033:
                lc["exports"] = walk_trie(b, warnings)
            elif cmd == 0x80000034:
                lc["decoded"] = chained_fixups(b, warnings)
            elif cmd == 0x1D:
                lc["signature"] = parse_superblob(b, base + off, data, warnings, external)
        except (struct.error, MachOError, IndexError) as ex:
            warnings.append(f"{lc['cmd']} data: {ex}")
            lc["data_error"] = str(ex)
    out["dylibs"] = dylibs
    out["rpaths"] = rpaths
    out["warnings"] = warnings
    out["_coverage"] = cov
    out["summary"] = _thin_summary(out, code_sig)
    return out


def _text_vmaddr(segs) -> int:
    for s in segs:
        if s.get("segname") == "__TEXT":
            return s["vmaddr"]
    return 0


def _decode_lc(cmd, b, e, is64, lc, base, data, warnings):
    u = lambda fmt, off: struct.unpack_from(e + fmt, b, off)  # noqa: E731

    def lcstr(off_field_pos):
        o = u("I", off_field_pos)[0]
        if o >= len(b):
            raise MachOError(f"lc_str offset {o} outside command")
        return _cstr(b, o, len(b))

    if cmd in (0x1, 0x19):
        if cmd == 0x19:
            segname, vmaddr, vmsize, fileoff, filesize, maxprot, initprot, nsects, flags = u("16s4Q4I", 8)
            sp, ssz = 72, 80
        else:
            segname, vmaddr, vmsize, fileoff, filesize, maxprot, initprot, nsects, flags = u("16s8I", 8)
            sp, ssz = 56, 68
        prot = lambda v: ("r" if v & 1 else "-") + ("w" if v & 2 else "-") + ("x" if v & 4 else "-")  # noqa: E731
        lc.update({"segname": _fixed(segname), "vmaddr": vmaddr, "vmsize": vmsize, "fileoff": base + fileoff, "filesize": filesize,
                   "maxprot": prot(maxprot), "initprot": prot(initprot), "nsects": nsects, "flags": _flags(flags, SEG_FLAGS) or flags})
        secs = []
        for k in range(nsects):
            q = sp + k * ssz
            if q + ssz > len(b):
                warnings.append(f"segment {lc['segname']}: section {k} outside the command")
                break
            if cmd == 0x19:
                sn, sg, addr, size, off, align, reloff, nreloc, fl, r1, r2, r3 = u("16s16s2Q8I", q)
            else:
                sn, sg, addr, size, off, align, reloff, nreloc, fl, r1, r2 = u("16s16s9I", q)
                r3 = None
            t = fl & 0xFF
            s = {"sectname": _fixed(sn), "segname": _fixed(sg), "addr": addr, "size": size, "offset": base + off if off else 0,
                 "align": 1 << align if align < 32 else align, "type": SECT_TYPE[t] if t < len(SECT_TYPE) else t,
                 "attributes": _flags(fl, SECT_ATTR)}
            if nreloc:
                s["reloff"], s["nreloc"] = base + reloff, nreloc
            if r1 or r2:
                s["reserved1"], s["reserved2"] = r1, r2
            if r3:
                s["reserved3"] = r3
            secs.append(s)
        lc["sections"] = secs
    elif cmd == 0x2:
        lc.update(dict(zip(("symoff", "nsyms", "stroff", "strsize"), u("4I", 8))))
    elif cmd == 0xB:
        names = ("ilocalsym", "nlocalsym", "iextdefsym", "nextdefsym", "iundefsym", "nundefsym", "tocoff", "ntoc", "modtaboff",
                 "nmodtab", "extrefsymoff", "nextrefsyms", "indirectsymoff", "nindirectsyms", "extreloff", "nextrel", "locreloff", "nlocrel")
        lc.update(dict(zip(names, u("18I", 8))))
    elif cmd in DYLIB_CMDS:
        _o, ts, cur, compat = u("4I", 8)
        lc.update({"name": lcstr(8), "timestamp": ts, "current_version": _ver(cur), "compatibility_version": _ver(compat)})
    elif cmd in STR_CMDS:
        lc[STR_CMDS[cmd]] = lcstr(8)
    elif cmd == 0x1B:
        u_ = b[8:24]
        lc["uuid"] = f"{u_[:4].hex()}-{u_[4:6].hex()}-{u_[6:8].hex()}-{u_[8:10].hex()}-{u_[10:16].hex()}".upper()
        if len(u_) < 16:
            raise MachOError("UUID truncated")
    elif cmd in LINKEDIT_CMDS:
        lc["dataoff"], lc["datasize"] = u("2I", 8)
        lc["dataoff_abs"] = base + lc["dataoff"]
    elif cmd in (0x21, 0x2C):
        lc["cryptoff"], lc["cryptsize"], lc["cryptid"] = u("3I", 8)
        lc["encrypted"] = lc["cryptid"] != 0
        if cmd == 0x2C:
            lc["pad"] = u("I", 20)[0]
    elif cmd in (0x22, 0x80000022):
        v = u("10I", 8)
        for k, nm in enumerate(("rebase", "bind", "weak_bind", "lazy_bind", "export")):
            lc[nm + "_off"], lc[nm + "_size"] = v[2 * k], v[2 * k + 1]
    elif cmd in (0x24, 0x25, 0x2F, 0x30):
        ver, sdk = u("2I", 8)
        lc.update({"platform": {0x24: "macOS", 0x25: "iOS", 0x2F: "tvOS", 0x30: "watchOS"}[cmd], "minos": _ver(ver), "sdk": _ver(sdk)})
    elif cmd == 0x32:
        plat, minos, sdk, ntools = u("4I", 8)
        tools = []
        for k in range(ntools):
            t, v = u("2I", 24 + 8 * k)
            tools.append({"tool": TOOL.get(t, t), "version": _ver(v)})
        lc.update({"platform": PLATFORM.get(plat, plat), "minos": _ver(minos), "sdk": _ver(sdk), "tools": tools})
    elif cmd == 0x80000028:
        lc["entryoff"], lc["stacksize"] = u("2Q", 8)
    elif cmd == 0x2A:
        lc["version"] = _src_ver(u("Q", 8)[0])
    elif cmd in (0x4, 0x5):
        threads, q = [], 8
        while q + 8 <= len(b):
            flavor, count = u("2I", q)
            q += 8
            if count == 0 and flavor == 0:
                break
            st = b[q:q + count * 4]
            th = {"flavor": flavor, "count": count}
            words = [struct.unpack_from(e + "I", st, k * 4)[0] for k in range(len(st) // 4)]
            ct = struct.unpack_from(e + "I", data, 4)[0]
            pc = None
            if ct == 0x01000007 and flavor == 4 and len(words) >= 34:
                pc = words[32] | words[33] << 32
            elif ct == 0x0100000C and flavor == 6 and len(words) >= 66:
                pc = words[64] | words[65] << 32
            elif ct == 7 and flavor == 1 and len(words) >= 11:
                pc = words[10]
            elif ct == 12 and flavor == 1 and len(words) >= 16:
                pc = words[15]
            elif ct == 18 and flavor == 1 and words:
                pc = words[0]
            if pc is not None:
                th["entry_pc"] = f"0x{pc:x}"
            th["state_words"] = words[:80]
            threads.append(th)
            q += count * 4
        lc["threads"] = threads
    elif cmd == 0x2D:
        n = u("I", 8)[0]
        lc["options"] = [x.decode("utf-8", "replace") for x in b[12:].split(b"\0")[:n]]
    elif cmd == 0x31:
        owner, off, size = u("16s2Q", 8)
        lc.update({"data_owner": _fixed(owner), "offset": base + off, "size": size})
    elif cmd == 0x80000035:
        vm, fo, eo, _r = u("2Q2I", 8)
        lc.update({"vmaddr": vm, "fileoff": base + fo, "entry_id": _cstr(b, eo, len(b))})
    elif cmd == 0x16:
        lc["hints_offset"], lc["nhints"] = u("2I", 8)
    elif cmd == 0x17:
        lc["cksum"] = u("I", 8)[0]
    elif cmd in (0x11, 0x1A):
        lc["init_address"] = u("Q" if cmd == 0x1A else "I", 8)[0]
    elif cmd == 0x10:
        lc["name"] = lcstr(8)
        lc["nmodules"] = u("I", 12)[0]
    else:
        lc["raw"] = Blob(b[8:], lc["offset"] + 8, f"LC {lc['cmd']} body (not decoded)")


def walk_trie(b: bytes, warnings: list, limit: int = MAX_LIST) -> dict:
    """Walk a dyld export trie. Returns {count, symbols[:limit]}."""
    out, seen, stack, total = [], set(), [(0, "")], 0
    while stack:
        off, prefix = stack.pop()
        if off in seen or off >= len(b):
            if off >= len(b):
                warnings.append(f"export trie: node offset {off} past end")
            continue
        seen.add(off)
        tsize, q = _uleb(b, off, len(b))
        if tsize:
            t_end = q + tsize
            flags, q2 = _uleb(b, q, len(b))
            sym = {"name": prefix, "kind": EXPORT_KIND.get(flags & 3, flags & 3)}
            if flags & 0x4:
                sym["weak"] = True
            if flags & 0x8:
                lo, q2 = _uleb(b, q2, len(b))
                sym["reexport_ordinal"] = lo
                sym["imported_name"] = _cstr(b, q2, t_end)
            else:
                addr, q2 = _uleb(b, q2, len(b))
                sym["address"] = f"0x{addr:x}"
                if flags & 0x10:
                    res, q2 = _uleb(b, q2, len(b))
                    sym["resolver"] = f"0x{res:x}"
            total += 1
            if len(out) < limit:
                out.append(sym)
            q = t_end
        if q >= len(b):
            warnings.append("export trie: node truncated")
            continue
        nchild = b[q]; q += 1
        for _ in range(nchild):
            e = b.find(b"\0", q)
            if e < 0:
                warnings.append("export trie: edge label unterminated")
                break
            label = b[q:e].decode("utf-8", "replace")
            child, q = _uleb(b, e + 1, len(b))
            stack.append((child, prefix + label))
        if len(seen) > 200000:
            warnings.append("export trie: too many nodes")
            break
    out.sort(key=lambda s: s["name"])
    return {"count": total, "symbols": out}


def bind_summary(b: bytes, lazy: bool, dylibs: list, warnings: list) -> dict:
    """Decode a dyld bind opcode stream into bound symbols (name, library, count)."""
    p, n = 0, len(b)
    ordinal, name, typ, binds = 0, None, 1, {}
    ops = 0
    try:
        while p < n:
            op = b[p]; p += 1
            ops += 1
            hi, imm = op & 0xF0, op & 0x0F
            if hi == 0x00:
                if not lazy:
                    break
            elif hi == 0x10:
                ordinal = imm
            elif hi == 0x20:
                ordinal, p = _uleb(b, p, n)
            elif hi == 0x30:
                ordinal = (imm | 0xF0) - 0x100 if imm else 0  # 4-bit signed special ordinal
            elif hi == 0x40:
                e = b.find(b"\0", p)
                if e < 0:
                    raise MachOError("bind symbol name unterminated")
                name = b[p:e].decode("utf-8", "replace"); p = e + 1
            elif hi == 0x50:
                typ = imm
            elif hi == 0x60:
                _a, p = _sleb(b, p, n)
            elif hi in (0x70, 0x80):
                _v, p = _uleb(b, p, n)
            elif hi in (0x90, 0xA0, 0xB0, 0xC0):
                times = 1
                if hi == 0xA0:
                    _v, p = _uleb(b, p, n)
                elif hi == 0xC0:
                    times, p = _uleb(b, p, n)
                    _v, p = _uleb(b, p, n)
                k = (name, ordinal, typ)
                binds[k] = binds.get(k, 0) + times
            elif hi == 0xD0:
                if imm == 0:
                    _v, p = _uleb(b, p, n)
            else:
                raise MachOError(f"unknown bind opcode 0x{op:02x}")
    except MachOError as ex:
        warnings.append(f"bind opcodes: {ex}")

    def lib(o):
        if 0 < o <= len(dylibs):
            return dylibs[o - 1]["name"]
        return {0: "<self>", -1: "<main executable>", -2: "<flat lookup>", -3: "<weak lookup>"}.get(o, o)

    tname = {1: "pointer", 2: "text_absolute32", 3: "text_pcrel32"}
    syms = [{"name": k[0], "library": lib(k[1]), "type": tname.get(k[2], k[2]), "binds": c} for k, c in binds.items()]
    return {"bytes": n, "opcodes": ops, "symbols_total": len(syms), "symbols": syms[:MAX_LIST]}


def chained_fixups(b: bytes, warnings: list) -> dict:
    ver, starts, imports, symbols, icount, ifmt, sfmt = struct.unpack_from("<7I", b, 0)
    d = {"fixups_version": ver, "starts_offset": starts, "imports_offset": imports, "symbols_offset": symbols,
         "imports_count": icount, "imports_format": {1: "DYLD_CHAINED_IMPORT", 2: "DYLD_CHAINED_IMPORT_ADDEND",
                                                     3: "DYLD_CHAINED_IMPORT_ADDEND64"}.get(ifmt, ifmt),
         "symbols_format": "uncompressed" if sfmt == 0 else ("zlib" if sfmt == 1 else sfmt)}
    segs = []
    if starts + 4 <= len(b):
        nseg = struct.unpack_from("<I", b, starts)[0]
        for k in range(min(nseg, 64)):
            so = struct.unpack_from("<I", b, starts + 4 + 4 * k)[0]
            if so == 0:
                segs.append({"segment": k, "fixups": False})
                continue
            q = starts + so
            size, psz, pfmt, segoff, maxv, pcount = struct.unpack_from("<IHHQIH", b, q)
            segs.append({"segment": k, "page_size": psz, "pointer_format": pfmt, "segment_offset": segoff,
                         "max_valid_pointer": maxv, "page_count": pcount})
    d["segments"] = segs
    names = []
    esz = {1: 4, 2: 8, 3: 16}.get(ifmt)
    if esz and sfmt == 0:
        for k in range(min(icount, MAX_LIST)):
            q = imports + k * esz
            if q + esz > len(b):
                warnings.append("chained fixups: imports table truncated")
                break
            if ifmt == 3:
                v = struct.unpack_from("<Q", b, q)[0]
                lo, weak, no = v & 0xFFFF, (v >> 16) & 1, v >> 32
                if lo & 0x8000:
                    lo -= 0x10000
            else:
                v = struct.unpack_from("<I", b, q)[0]
                lo, weak, no = v & 0xFF, (v >> 8) & 1, v >> 9
                if lo >= 0xF0:
                    lo -= 0x100
            item = {"name": _cstr(b, symbols + no), "library_ordinal": lo}
            if weak:
                item["weak"] = True
            names.append(item)
    d["imports"] = names
    return d


# ------------------------------------------------------------------------------ code signing
def _be32(b, p):
    return struct.unpack_from(">I", b, p)[0]


def parse_superblob(b: bytes, abs_off: int, image: bytes, warnings: list, external: dict | None = None) -> dict:
    if len(b) < 12:
        raise MachOError("code signature too short")
    magic, length, count = struct.unpack_from(">3I", b, 0)
    sb = {"offset": abs_off, "magic": CSMAGIC.get(magic, f"0x{magic:08x}"), "length": length, "count": count, "blobs": []}
    if magic not in (0xFADE0CC0, 0xFADE0CC1):
        warnings.append(f"code signature: unexpected SuperBlob magic 0x{magic:08x}")
        return sb
    if length > len(b):
        warnings.append(f"code signature: SuperBlob length {length} > LC datasize {len(b)}")
    if 12 + 8 * count > len(b):
        warnings.append("code signature: blob index truncated")
        count = (len(b) - 12) // 8
    if any(b[min(length, len(b)):]):
        sb["trailing_nonzero"] = True
    blobs_raw = {}
    for k in range(count):
        typ, off = struct.unpack_from(">2I", b, 12 + 8 * k)
        entry = {"slot": CSSLOT.get(typ, f"0x{typ:x}"), "type": typ, "offset": off}
        if off + 8 > len(b):
            entry["error"] = "blob offset outside signature"
            warnings.append(f"code signature blob {k}: offset {off} outside signature")
            sb["blobs"].append(entry)
            continue
        bm, bl = struct.unpack_from(">2I", b, off)
        entry["magic"] = CSMAGIC.get(bm, f"0x{bm:08x}")
        entry["length"] = bl
        if bl < 8 or off + bl > len(b):
            entry["error"] = "blob length out of range"
            warnings.append(f"code signature blob {entry['slot']}: length {bl} out of range")
            bl = len(b) - off
        blob = b[off:off + bl]
        blobs_raw[typ] = blob
        try:
            if bm == 0xFADE0C02:
                entry["code_directory"] = code_directory(blob, image, warnings)
            elif bm == 0xFADE0C01:
                entry["requirements"] = requirements(blob)
            elif bm == 0xFADE7171:
                from .plist import loads, to_json
                pl = loads(blob[8:])
                entry["entitlements"] = to_json(pl["value"])
                entry["xml"] = blob[8:].decode("utf-8", "replace")
            elif bm == 0xFADE7172:
                from ..asn1 import der_entitlements
                entry["entitlements"] = der_entitlements(blob[8:])
                entry["der"] = Blob(blob[8:], abs_off + off + 8, "DER entitlements")
            elif bm == 0xFADE0B01:
                cms = blob[8:]
                entry["cms_length"] = len(cms)
                if cms:
                    from ..asn1 import parse_cms
                    c = parse_cms(cms, abs_off + off + 8)
                    for a in (c["signer_infos"][0].get("signed_attributes", []) if c["signer_infos"] else []):
                        if "value_bytes" in a:
                            try:
                                from .plist import loads, to_json
                                a["value"] = to_json(loads(a.pop("value_bytes"))["value"])
                            except Exception as ex:  # noqa: BLE001
                                a["value_error"] = str(ex)
                    c.pop("content", None)
                    entry["cms"] = c
                    entry["der"] = Blob(cms, abs_off + off + 8, "CMS signature (DER)")
                else:
                    entry["note"] = "empty CMS wrapper (ad-hoc signature)"
            elif bm == 0xFADE0C00:
                entry["requirement"] = requirement_text(blob)
            else:
                entry["raw"] = Blob(blob, abs_off + off, entry["slot"])
        except Exception as ex:  # noqa: BLE001 - never lose the file for a damaged blob
            entry["error"] = f"{type(ex).__name__}: {ex}"
            entry["raw"] = Blob(blob, abs_off + off, entry["slot"])
            warnings.append(f"code signature blob {entry['slot']}: {ex}")
        sb["blobs"].append(entry)
    # verify special slots of every code directory against blobs we have
    ext = dict(external or {})
    for e in sb["blobs"]:
        cd = e.get("code_directory")
        if not cd:
            continue
        checks = {}
        for slot_no, blob_type in ((2, 2), (5, 5), (7, 7)):
            if str(-slot_no) in cd.get("special_slots", {}) and blob_type in blobs_raw:
                checks[SPECIAL_SLOT[slot_no]] = _hash(cd["_htype"], blobs_raw[blob_type], cd["hash_size"]) == cd["special_slots"][str(-slot_no)]
        for slot_no, name in ((1, "Info.plist"), (3, "CodeResources")):
            if name in ext and str(-slot_no) in cd.get("special_slots", {}):
                checks[name] = _hash(cd["_htype"], ext[name], cd["hash_size"]) == cd["special_slots"][str(-slot_no)]
        cd["special_slot_checks"] = checks
        for k, ok in checks.items():
            if not ok:
                warnings.append(f"CodeDirectory ({cd['hash_type']}): {k} hash mismatch")
    for e in sb["blobs"]:
        if e.get("code_directory"):
            e["code_directory"].pop("_htype", None)
    return sb


def _hash(htype: int, data: bytes, size: int) -> str:
    name = {1: "sha1", 2: "sha256", 3: "sha256", 4: "sha384", 5: "sha512"}.get(htype)
    if not name:
        return ""
    return hashlib.new(name, data).digest()[:size].hex()


def code_directory(b: bytes, image: bytes, warnings: list) -> dict:
    (magic, length, version, flags, hash_off, ident_off, n_special, n_code, code_limit,
     hsize, htype, platform, page_log2, _spare2) = struct.unpack_from(">7I2I4BI", b, 0)
    d = {"version": f"0x{version:x}", "flags": flags, "flag_names": _flags(flags, CS_FLAGS), "hash_offset": hash_off,
         "identifier": _cstr(b, ident_off), "n_special_slots": n_special, "n_code_slots": n_code, "code_limit": code_limit,
         "hash_size": hsize, "hash_type": HASH_TYPE.get(htype, (f"type{htype}",))[0], "platform": platform,
         "page_size": (1 << page_log2) if page_log2 else 0, "_htype": htype}
    p = 44
    if version >= 0x20100:
        d["scatter_offset"] = _be32(b, p); p += 4
    if version >= 0x20200:
        to = _be32(b, p); p += 4
        d["team_id"] = _cstr(b, to) if to else None
    if version >= 0x20300:
        p += 4
        cl64 = struct.unpack_from(">Q", b, p)[0]; p += 8
        if cl64:
            d["code_limit_64"] = cl64
    if version >= 0x20400:
        base_, lim, fl = struct.unpack_from(">3Q", b, p); p += 24
        d["exec_seg_base"], d["exec_seg_limit"] = base_, lim
        d["exec_seg_flags"] = _flags(fl, EXEC_SEG) or fl
    if version >= 0x20500:
        rt, pre = struct.unpack_from(">2I", b, p); p += 8
        d["runtime_version"] = _ver(rt) if rt else None
        if pre:
            d["pre_encrypt_offset"] = pre
    if version >= 0x20600:
        lht, lat, last, lo, ls = struct.unpack_from(">BBHII", b, p); p += 12
        d["linkage"] = {"hash_type": lht, "application_type": lat, "application_subtype": last, "offset": lo, "size": ls}
    cdhash_full = _hash(htype, b[:length], 64)
    d["cdhash"] = cdhash_full[:40]
    specials = {}
    for k in range(1, n_special + 1):
        q = hash_off - k * hsize
        if q < 0 or q + hsize > len(b):
            break
        h = b[q:q + hsize]
        if h.strip(b"\0"):
            specials[str(-k)] = h.hex()
    d["special_slots"] = specials
    d["special_slot_names"] = {k: SPECIAL_SLOT.get(-int(k), k) for k in specials}
    # code page hashes
    psz = d["page_size"] or (code_limit or 1)
    bad, checked = [], 0
    limit = d.get("code_limit_64") or code_limit
    for k in range(n_code):
        q = hash_off + k * hsize
        if q + hsize > len(b):
            warnings.append("CodeDirectory: code hash slots truncated")
            break
        start = k * psz
        page = image[start:min(start + psz, limit)]
        if start >= len(image):
            bad.append(k)
            continue
        checked += 1
        if _hash(htype, page, hsize) != b[q:q + hsize].hex():
            bad.append(k)
    d["code_hashes_checked"] = checked
    d["code_hashes_ok"] = not bad and checked == n_code
    if bad:
        d["code_hash_mismatches"] = bad[:200]
        warnings.append(f"CodeDirectory ({d['hash_type']}): {len(bad)} of {n_code} code page hashes do not match")
    if limit > len(image):
        warnings.append(f"CodeDirectory code limit {limit} > image size {len(image)}")
    return d


def requirements(b: bytes) -> list:
    _m, _l, count = struct.unpack_from(">3I", b, 0)
    out = []
    for k in range(count):
        typ, off = struct.unpack_from(">2I", b, 12 + 8 * k)
        r = {"type": REQ_TYPE.get(typ, typ)}
        try:
            r["text"] = requirement_text(b[off:])
        except (struct.error, MachOError, IndexError) as ex:
            r["error"] = str(ex)
        out.append(r)
    return out


def requirement_text(b: bytes) -> str:
    magic, length, kind = struct.unpack_from(">3I", b, 0)
    if magic != 0xFADE0C00:
        raise MachOError(f"not a Requirement blob (0x{magic:08x})")
    if kind != 1:
        return f"<requirement kind {kind}>"
    txt, _p = _req_expr(b[:length], 12, 0)
    return txt


def _req_data(b, p):
    n = _be32(b, p)
    if p + 4 + n > len(b):
        raise MachOError("requirement data truncated")
    d = b[p + 4:p + 4 + n]
    return d, p + 4 + ((n + 3) & ~3)


def _req_str(d: bytes) -> str:
    try:
        s = d.decode("utf-8")
        if s and all(c.isprintable() for c in s):
            return '"' + s.replace('"', '\\"') + '"'
    except UnicodeDecodeError:
        pass
    return f"H\"{d.hex()}\""


def _slot(v):
    v = v - (1 << 32) if v & 0x80000000 else v
    return {0: "leaf", -1: "root"}.get(v, str(v))


def _req_match(b, p):
    op = _be32(b, p); p += 4
    if op == 0:
        return "/* exists */", p
    if op == 14:
        return "absent", p
    if op in (9, 10, 11, 12, 13):
        t = struct.unpack_from(">q", b, p)[0]; p += 8
        return {9: "=", 10: "<", 11: ">", 12: "<=", 13: ">="}[op] + f" timestamp {t}", p
    d, p = _req_data(b, p)
    s = _req_str(d)
    sym = {1: "= ", 2: "~ ", 5: "< ", 6: "> ", 7: "<= ", 8: ">= "}
    if op == 3:
        return "= " + s[:-1] + '*"' if s.startswith('"') else "= " + s + "*", p
    if op == 4:
        return '= "*' + s[1:] if s.startswith('"') else "= *" + s, p
    if op in sym:
        return sym[op] + s, p
    raise MachOError(f"unknown match op {op}")


def _req_expr(b, p, depth):
    if depth > 100:
        raise MachOError("requirement nested too deep")
    raw = _be32(b, p); p += 4
    op = raw & 0x00FFFFFF
    if op == 0:
        return "never", p
    if op == 1:
        return "always", p
    if op == 2:
        d, p = _req_data(b, p)
        return f"identifier {_req_str(d)}", p
    if op == 3:
        return "anchor apple", p
    if op == 4:
        s = _be32(b, p); d, p = _req_data(b, p + 4)
        return f"certificate {_slot(s)} = H\"{d.hex()}\"", p
    if op == 5:
        k, p = _req_data(b, p); v, p = _req_data(b, p)
        return f"info[{k.decode('utf-8', 'replace')}] = {_req_str(v)}", p
    if op in (6, 7):
        a, p = _req_expr(b, p, depth + 1)
        c, p = _req_expr(b, p, depth + 1)
        return f"({a} {'and' if op == 6 else 'or'} {c})" if depth else f"{a} {'and' if op == 6 else 'or'} {c}", p
    if op == 8:
        d, p = _req_data(b, p)
        return f"cdhash H\"{d.hex()}\"", p
    if op == 9:
        a, p = _req_expr(b, p, depth + 1)
        return f"! {a}", p
    if op == 10:
        k, p = _req_data(b, p); m, p = _req_match(b, p)
        return f"info[{k.decode('utf-8', 'replace')}] {m}", p
    if op == 11:
        s = _be32(b, p); k, p = _req_data(b, p + 4); m, p = _req_match(b, p)
        return f"certificate {_slot(s)}[{k.decode('utf-8', 'replace')}] {m}", p
    if op == 12:
        s = _be32(b, p)
        return f"certificate {_slot(s)} trusted", p + 4
    if op == 13:
        return "anchor trusted", p
    if op in (14, 17, 22):
        from ..asn1 import oid_str
        s = _be32(b, p); o, p = _req_data(b, p + 4); m, p = _req_match(b, p)
        kind = {14: "field", 17: "policy", 22: "timestamp"}[op]
        return f"certificate {_slot(s)}[{kind}.{oid_str(o)}] {m}", p
    if op == 15:
        return "anchor apple generic", p
    if op == 16:
        k, p = _req_data(b, p); m, p = _req_match(b, p)
        return f"entitlement[{k.decode('utf-8', 'replace')}] {m}", p
    if op == 18:
        d, p = _req_data(b, p)
        return f"anchor apple {d.decode('utf-8', 'replace')}", p
    if op == 19:
        d, p = _req_data(b, p)
        return f"({d.decode('utf-8', 'replace')})", p
    if op == 20:
        return f"platform = {_be32(b, p)}", p + 4
    if op == 21:
        return "notarized", p
    if op == 23:
        return "legacy", p
    raise MachOError(f"unknown requirement opcode {raw:#x}")


# ------------------------------------------------------------------------------ summary / fat
def _thin_summary(out: dict, code_sig) -> dict:
    h = out["header"]
    s = {"arch": h["arch"], "bits": h["bits"], "endian": h["endian"], "filetype": h["filetype"], "flags": h["flag_names"],
         "load_commands": len(out["load_commands"])}
    for lc in out["load_commands"]:
        c = lc["cmd"]
        if c == "UUID":
            s["uuid"] = lc.get("uuid")
        elif c == "BUILD_VERSION":
            s["platform"], s["minos"], s["sdk"] = lc.get("platform"), lc.get("minos"), lc.get("sdk")
        elif c.startswith("VERSION_MIN_") and "platform" not in s:
            s["platform"], s["minos"], s["sdk"] = lc.get("platform"), lc.get("minos"), lc.get("sdk")
        elif c == "MAIN":
            s["entryoff"] = lc.get("entryoff")
        elif c in ("UNIXTHREAD", "THREAD"):
            pcs = [t["entry_pc"] for t in lc.get("threads", []) if "entry_pc" in t]
            if pcs:
                s["entry_pc"] = pcs[0]
        elif c == "ID_DYLIB":
            s["install_name"] = lc.get("name")
        elif c in ("ENCRYPTION_INFO", "ENCRYPTION_INFO_64"):
            s["encrypted"] = bool(lc.get("cryptid"))
        elif c == "SOURCE_VERSION":
            s["source_version"] = lc.get("version")
    s["segments"] = [x["segname"] for x in out["segments"]]
    s["dylibs"] = [d["name"] for d in out["dylibs"]]
    if out["rpaths"]:
        s["rpaths"] = out["rpaths"]
    if "symbols" in out:
        s["symbols"] = len(out["symbols"])
        s["undefined_symbols"] = sum(1 for x in out["symbols"] if x["type"] == "UNDF")
    if code_sig and code_sig.get("signature"):
        sig = code_sig["signature"]
        cds = [b["code_directory"] for b in sig["blobs"] if "code_directory" in b]
        cs = {"blobs": [b["slot"] for b in sig["blobs"]]}
        if cds:
            cd = cds[0]
            cs.update({"identifier": cd["identifier"], "team_id": cd.get("team_id"), "flags": cd["flag_names"],
                       "hash_types": [c["hash_type"] for c in cds], "cdhash": cd["cdhash"],
                       "code_hashes_ok": all(c["code_hashes_ok"] for c in cds)})
            checks = {k: v for c in cds for k, v in c.get("special_slot_checks", {}).items()}
            if checks:
                cs["special_slots_ok"] = checks
        for b in sig["blobs"]:
            if "entitlements" in b and "entitlements" not in cs:
                cs["entitlements"] = b["entitlements"]
            if "requirements" in b:
                cs["requirements"] = {r["type"]: r.get("text") for r in b["requirements"]}
            if b.get("cms"):
                cs["cms_signers"] = [c.get("subject") for c in b["cms"]["certificates"]]
            elif "note" in b:
                cs["cms_signers"] = []
        cs["adhoc"] = bool(cds and "adhoc" in cds[0]["flag_names"])
        s["code_signature"] = cs
    return s


def thin_report(data: bytes, path: str, opts, base: int = 0, external: dict | None = None, name: str | None = None) -> Report:
    rep = Report("macho", MachoConverter.name)
    try:
        t = parse_thin(data, base, external)
    except (MachOError, struct.error) as ex:
        rep.errors.append({"converter": "macho", "error": str(ex)})
        rep.data = {"raw": Blob(data, base, "Mach-O bytes")}
        return rep
    for w in t.pop("warnings"):
        rep.warn(w)
    cov = t.pop("_coverage")
    rep.summary = t.pop("summary")
    rep.data = t
    for a, b in cov.gaps():
        chunk = data[a:b]
        rep.unparsed.append(Blob(chunk, base + a, "zero padding" if not chunk.strip(b"\0") else "bytes outside Mach-O headers/sections/linkedit tables"))
    rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(data)}"
    rep.markdown_sections.append(("Load commands", table([{"index": lc["index"], "cmd": lc["cmd"], "size": lc["cmdsize"],
                                                            "detail": _lc_detail(lc)} for lc in t["load_commands"]], opts)))
    secs = [s for seg in t["segments"] for s in seg.get("sections", [])]
    if secs:
        rep.markdown_sections.append(("Sections", table([{k: s.get(k) for k in ("segname", "sectname", "addr", "size", "offset", "type")} for s in secs], opts)))
    if t.get("symbols"):
        rep.markdown_sections.append(("Symbols", table([{k: s.get(k) for k in ("name", "type", "value", "section", "library", "external")} for s in t["symbols"]], opts)))
    if name:
        rep.source = {"path": name, "name": name.rsplit("/", 1)[-1], "size": len(data), "offset": base,
                      "sha256": hashlib.sha256(data).hexdigest()}
    return rep


def _lc_detail(lc: dict) -> str:
    for k in ("segname", "name", "path", "uuid", "platform", "entryoff", "version", "options", "triple"):
        if k in lc:
            v = lc[k]
            if k == "platform":
                return f"{v} {lc.get('minos')} (sdk {lc.get('sdk')})"
            if k == "segname":
                return f"{v} vm 0x{lc['vmaddr']:x}+0x{lc['vmsize']:x} file {lc['fileoff']}+{lc['filesize']} {lc['initprot']} ({lc['nsects']} sections)"
            return str(v)
    if "dataoff" in lc:
        return f"data {lc['dataoff_abs']}+{lc['datasize']}"
    if "cryptid" in lc:
        return f"cryptoff {lc['cryptoff']} size {lc['cryptsize']} cryptid {lc['cryptid']}"
    if "nsyms" in lc:
        return f"{lc['nsyms']} symbols, strtab {lc['strsize']} bytes"
    return ""


def parse_fat(data: bytes) -> dict:
    magic = data[:4]
    is64 = magic == b"\xca\xfe\xba\xbf"
    n = struct.unpack_from(">I", data, 4)[0]
    esz = 32 if is64 else 20
    archs, warnings = [], []
    if 8 + n * esz > len(data):
        warnings.append(f"fat arch table ({n} entries) truncated")
        n = (len(data) - 8) // esz
    for k in range(n):
        q = 8 + k * esz
        if is64:
            ct, st, off, size, align, res = struct.unpack_from(">IIQQII", data, q)
        else:
            ct, st, off, size, align = struct.unpack_from(">5I", data, q)
            res = None
        a = {"index": k, "cputype": ct, "cpusubtype": st, "arch": cpu_name(ct, st), "offset": off, "size": size, "align": 1 << align if align < 32 else align}
        if res:
            a["reserved"] = res
        if off + size > len(data):
            warnings.append(f"fat arch {k} ({a['arch']}): slice {off}+{size} past end of file ({len(data)})")
        if align < 32 and off % (1 << align):
            warnings.append(f"fat arch {k}: offset {off} not aligned to 2^{align}")
        archs.append(a)
    ss = sorted((a["offset"], a["offset"] + a["size"], a["index"]) for a in archs)
    for (a1, b1, i1), (a2, b2, i2) in zip(ss, ss[1:]):
        if a2 < b1:
            warnings.append(f"fat slices {i1} and {i2} overlap")
    return {"fat64": is64, "nfat_arch": n, "archs": archs, "table_size": 8 + n * esz, "warnings": warnings}


def convert_macho(data: bytes, path: str, opts, external: dict | None = None) -> Report:
    if data[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf") and len(data) < 8:
        rep = Report("macho", MachoConverter.name)
        rep.errors.append({"converter": "macho", "error": "fat header truncated"})
        rep.data = {"raw": Blob(data, 0, "truncated fat header")}
        return rep
    if data[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        rep = Report("macho", MachoConverter.name)
        f = parse_fat(data)
        for w in f.pop("warnings"):
            rep.warn(w)
        cov = Coverage(len(data))
        cov.mark(0, f["table_size"], "fat header + arch table")
        for a in f["archs"]:
            sl = data[a["offset"]:a["offset"] + a["size"]]
            cov.mark(a["offset"], len(sl), f"slice {a['arch']}")
            if not sl:
                continue
            ch = thin_report(sl, path, opts, a["offset"], external, f"{path}!/{a['arch']}")
            if ch.summary.get("arch") and ch.summary["arch"] != a["arch"]:
                rep.warn(f"fat arch {a['index']}: table says {a['arch']}, slice header says {ch.summary['arch']}")
            a["child"] = len(rep.children)
            rep.children.append(ch)
        for x, y in cov.gaps():
            chunk = data[x:y]
            rep.unparsed.append(Blob(chunk, x, "zero padding" if not chunk.strip(b"\0") else "bytes outside fat slices"))
        rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(data)}"
        rep.data = f
        rep.summary = {"kind": "fat64 (universal)" if f["fat64"] else "fat (universal)", "archs": [a["arch"] for a in f["archs"]],
                       "slices": [{"arch": a["arch"], "offset": a["offset"], "size": a["size"],
                                   **{k: rep.children[a["child"]].summary.get(k) for k in ("filetype", "platform", "minos", "uuid") if "child" in a}}
                                  for a in f["archs"]]}
        sigs = [c.summary.get("code_signature") for c in rep.children if c.summary.get("code_signature")]
        if sigs:
            rep.summary["code_signature"] = {k: sigs[0].get(k) for k in ("identifier", "team_id", "adhoc", "cdhash")}
            rep.summary["code_hashes_ok"] = all(s.get("code_hashes_ok") for s in sigs)
        rep.markdown_sections.append(("Fat architectures", table([{k: a.get(k) for k in ("index", "arch", "offset", "size", "align")} for a in f["archs"]], opts)))
        return rep
    return thin_report(data, path, opts, 0, external)


@register
class MachoConverter:
    id = "macho"
    name = "Mach-O executable / dylib (thin or universal)"
    extensions = (".dylib", ".macho", ".bundle", ".kext")
    description = ("Mach-O 32/64 LE/BE + fat/fat64: header, all load commands, segments/sections (C strings), symbols, dylibs, rpaths, "
                   "UUID, build/min version, entry, encryption, function starts, exports trie, chained fixups, dyld info binds, "
                   "code signature (CodeDirectory with page hashes verified, requirements decompiled, entitlements XML/DER, CMS).")

    def sniff(self, head, path):
        return sniff_macho(head)

    def convert(self, data, path, opts) -> Report:
        return convert_macho(data, path, opts)
