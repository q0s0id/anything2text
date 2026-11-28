"""Executables: ELF (32/64-bit, little/big endian) and PE/COFF (PE32 / PE32+).

Headers and tables are decoded; section *contents* are described by offset/size/sha256 (not
dumped). Bytes outside every header/table/section (padding, unknown areas) are kept as
unparsed blobs with offsets.

ELF: file header, program headers (PT_INTERP path), section headers with names, .symtab /
.dynsym (name, value, size, binding, type, visibility, section), .dynamic (every tag; NEEDED,
SONAME, RPATH, RUNPATH as strings), notes (GNU build-id, ABI tag, gold version, property),
.comment strings.
PE: DOS header, DOS stub, Rich header (decoded with checksum check), COFF header,
optional header with all data directories, section table, imports (DLL + names/ordinals/
hints), delay imports are listed as a directory only, exports (names, ordinals, forwarders),
resource tree (types/names/langs; VS_VERSION_INFO decoded incl. StringFileInfo; manifests as
text; icons/bitmaps kept as data offsets), debug directory (CodeView RSDS/NB10 PDB path + GUID
+ age), base relocation block count, overlay data handed to the registry as a child.
A Q0QIR bundle appended to an exe is still detected by the QIR converter's trailer hook
(that converter wins over this one).
"""
from __future__ import annotations

import hashlib
import os
import struct

from ..core import Blob, Coverage, Report
from ..markdown import esc, table
from ..registry import register

# ---------------------------------------------------------------------------------------- ELF
ELF_CLASS = {1: "ELF32", 2: "ELF64"}
ELF_DATA = {1: "little-endian", 2: "big-endian"}
ELF_OSABI = {0: "System V", 1: "HP-UX", 2: "NetBSD", 3: "Linux", 6: "Solaris", 7: "AIX", 8: "IRIX", 9: "FreeBSD",
             12: "OpenBSD", 64: "ARM EABI", 97: "ARM", 255: "standalone"}
ELF_TYPE = {0: "NONE", 1: "REL", 2: "EXEC", 3: "DYN", 4: "CORE"}
ELF_MACHINE = {0: "none", 2: "SPARC", 3: "x86", 8: "MIPS", 20: "PowerPC", 21: "PowerPC64", 22: "S390", 40: "ARM",
               42: "SuperH", 50: "IA-64", 62: "x86-64", 183: "AArch64", 243: "RISC-V", 247: "BPF", 258: "LoongArch"}
PT = {0: "NULL", 1: "LOAD", 2: "DYNAMIC", 3: "INTERP", 4: "NOTE", 5: "SHLIB", 6: "PHDR", 7: "TLS",
      0x6474E550: "GNU_EH_FRAME", 0x6474E551: "GNU_STACK", 0x6474E552: "GNU_RELRO", 0x6474E553: "GNU_PROPERTY"}
SHT = {0: "NULL", 1: "PROGBITS", 2: "SYMTAB", 3: "STRTAB", 4: "RELA", 5: "HASH", 6: "DYNAMIC", 7: "NOTE", 8: "NOBITS",
       9: "REL", 10: "SHLIB", 11: "DYNSYM", 14: "INIT_ARRAY", 15: "FINI_ARRAY", 16: "PREINIT_ARRAY", 17: "GROUP",
       18: "SYMTAB_SHNDX", 0x6FFFFFF6: "GNU_HASH", 0x6FFFFFFD: "GNU_verdef", 0x6FFFFFFE: "GNU_verneed",
       0x6FFFFFFF: "GNU_versym", 0x6FFFFFF5: "GNU_ATTRIBUTES", 0x70000003: "ARM_ATTRIBUTES"}
SHF = [(1, "W"), (2, "A"), (4, "X"), (0x10, "M"), (0x20, "S"), (0x40, "I"), (0x80, "L"), (0x100, "O"), (0x200, "G"), (0x400, "T"), (0x800, "C")]
STB = {0: "LOCAL", 1: "GLOBAL", 2: "WEAK", 10: "GNU_UNIQUE"}
STT = {0: "NOTYPE", 1: "OBJECT", 2: "FUNC", 3: "SECTION", 4: "FILE", 5: "COMMON", 6: "TLS", 10: "GNU_IFUNC"}
STV = {0: "DEFAULT", 1: "INTERNAL", 2: "HIDDEN", 3: "PROTECTED"}
DT = {0: "NULL", 1: "NEEDED", 2: "PLTRELSZ", 3: "PLTGOT", 4: "HASH", 5: "STRTAB", 6: "SYMTAB", 7: "RELA", 8: "RELASZ",
      9: "RELAENT", 10: "STRSZ", 11: "SYMENT", 12: "INIT", 13: "FINI", 14: "SONAME", 15: "RPATH", 16: "SYMBOLIC",
      17: "REL", 18: "RELSZ", 19: "RELENT", 20: "PLTREL", 21: "DEBUG", 22: "TEXTREL", 23: "JMPREL", 24: "BIND_NOW",
      25: "INIT_ARRAY", 26: "FINI_ARRAY", 27: "INIT_ARRAYSZ", 28: "FINI_ARRAYSZ", 29: "RUNPATH", 30: "FLAGS",
      32: "PREINIT_ARRAY", 33: "PREINIT_ARRAYSZ", 0x6FFFFEF5: "GNU_HASH", 0x6FFFFFF0: "VERSYM", 0x6FFFFFF9: "RELACOUNT",
      0x6FFFFFFA: "RELCOUNT", 0x6FFFFFFB: "FLAGS_1", 0x6FFFFFFC: "VERDEF", 0x6FFFFFFD: "VERDEFNUM", 0x6FFFFFFE: "VERNEED",
      0x6FFFFFFF: "VERNEEDNUM", 0x6FFFFDF5: "GNU_PRELINKED"}
DT_STR = {1, 14, 15, 29}
NT_GNU = {1: "GNU_ABI_TAG", 2: "GNU_HWCAP", 3: "GNU_BUILD_ID", 4: "GNU_GOLD_VERSION", 5: "GNU_PROPERTY_TYPE_0"}
ABI_OS = {0: "Linux", 1: "GNU/Hurd", 2: "Solaris", 3: "FreeBSD"}


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _cstr(data: bytes, off: int) -> str:
    if off < 0 or off >= len(data):
        return ""
    e = data.find(b"\0", off)
    return data[off:e if e >= 0 else len(data)].decode("utf-8", "replace")


def parse_notes(b: bytes, base: int, e: str, align: int = 4) -> list:
    out, p = [], 0
    while p + 12 <= len(b):
        nsz, dsz, typ = struct.unpack_from(e + "III", b, p)
        name = b[p + 12:p + 12 + nsz].rstrip(b"\0").decode("latin-1")
        dp = p + 12 + ((nsz + 3) & ~3)
        desc = b[dp:dp + dsz]
        n = {"offset": base + p, "name": name, "type": typ, "desc_size": dsz}
        if name == "GNU":
            n["type_name"] = NT_GNU.get(typ, f"0x{typ:x}")
            if typ == 3:
                n["build_id"] = desc.hex()
            elif typ == 1 and len(desc) >= 16:
                os_, a, bb, c = struct.unpack_from(e + "IIII", desc)
                n["abi_tag"] = {"os": ABI_OS.get(os_, os_), "min_kernel": f"{a}.{bb}.{c}"}
            elif typ == 4:
                n["gold_version"] = desc.rstrip(b"\0").decode("latin-1")
            else:
                n["desc_hex"] = desc.hex()
        else:
            n["desc_hex"] = desc.hex()
        out.append(n)
        np_ = dp + ((dsz + (align - 1)) & ~(align - 1))
        if np_ <= p:
            break
        p = np_
    return out


def convert_elf(data: bytes, path: str, opts, rep: Report) -> None:
    cov = Coverage(len(data))
    if len(data) < 16:
        rep.warn("truncated ELF identification")
        rep.unparsed.append(Blob(data, 0, "file"))
        return
    cls, dat, ver, osabi, abiv = data[4], data[5], data[6], data[7], data[8]
    is64 = cls == 2
    e = ">" if dat == 2 else "<"
    if cls not in (1, 2) or dat not in (1, 2):
        rep.warn(f"invalid ELF class {cls} / data {dat} at offset 4")
    hfmt = e + ("HHIQQQIHHHHHH" if is64 else "HHIIIIIHHHHHH")
    hsize = 16 + struct.calcsize(hfmt)
    if len(data) < hsize:
        rep.warn(f"file ends inside the ELF header (need {hsize} bytes, have {len(data)})")
        rep.data = {"ident": {"class": ELF_CLASS.get(cls, cls), "data": ELF_DATA.get(dat, dat)}}
        rep.unparsed.append(Blob(data, 0, "truncated ELF"))
        return
    (etype, mach, ever, entry, phoff, shoff, flags, ehsize, phentsize, phnum, shentsize, shnum, shstrndx) = struct.unpack_from(hfmt, data, 16)
    cov.mark(0, hsize, "ELF header")
    hdr = {"class": ELF_CLASS.get(cls, cls), "data": ELF_DATA.get(dat, dat), "ident_version": ver,
           "osabi": ELF_OSABI.get(osabi, osabi), "abi_version": abiv, "ident_padding": data[9:16].hex(),
           "type": ELF_TYPE.get(etype, f"0x{etype:x}"), "machine": ELF_MACHINE.get(mach, mach), "machine_raw": mach,
           "version": ever, "entry": f"0x{entry:x}", "phoff": phoff, "shoff": shoff, "flags": f"0x{flags:x}",
           "ehsize": ehsize, "phentsize": phentsize, "phnum": phnum, "shentsize": shentsize, "shnum": shnum, "shstrndx": shstrndx}
    out = {"header": hdr}
    # program headers
    phs = []
    pfmt = e + ("IIQQQQQQ" if is64 else "IIIIIIII")
    psz = struct.calcsize(pfmt)
    interp = None
    if phnum and phentsize >= psz:
        if phoff + phnum * phentsize > len(data):
            rep.warn(f"program header table at {phoff} runs past the end of the file")
        for i in range(phnum):
            o = phoff + i * phentsize
            if o + psz > len(data):
                break
            v = struct.unpack_from(pfmt, data, o)
            if is64:
                ptype, pflags, poff, vaddr, paddr, filesz, memsz, palign = v
            else:
                ptype, poff, vaddr, paddr, filesz, memsz, pflags, palign = v
            ph = {"index": i, "type": PT.get(ptype, f"0x{ptype:x}"), "offset": poff, "vaddr": f"0x{vaddr:x}", "paddr": f"0x{paddr:x}",
                  "filesz": filesz, "memsz": memsz, "flags": "".join(c for bit, c in ((4, "R"), (2, "W"), (1, "X")) if pflags & bit),
                  "align": palign}
            if ptype == 3 and poff + filesz <= len(data):
                interp = data[poff:poff + filesz].rstrip(b"\0").decode("latin-1")
                ph["interpreter"] = interp
            phs.append(ph)
        cov.mark(phoff, min(phnum * phentsize, max(0, len(data) - phoff)), "program headers")
    out["program_headers"] = phs
    # section headers
    sfmt = e + ("IIQQQQIIQQ" if is64 else "IIIIIIIIII")
    ssz = struct.calcsize(sfmt)
    secs = []
    if shnum and shentsize >= ssz:
        if shoff + shnum * shentsize > len(data):
            rep.warn(f"section header table at {shoff} ({shnum} x {shentsize}) runs past the end of the file (truncated)")
        for i in range(shnum):
            o = shoff + i * shentsize
            if o + ssz > len(data):
                break
            name, stype, sflags, addr, off, size, link, info, align, entsz = struct.unpack_from(sfmt, data, o)
            secs.append({"index": i, "name_offset": name, "type": SHT.get(stype, f"0x{stype:x}"), "type_raw": stype,
                         "flags": "".join(c for bit, c in SHF if sflags & bit), "addr": f"0x{addr:x}", "offset": off, "size": size,
                         "link": link, "info": info, "addralign": align, "entsize": entsz})
        cov.mark(shoff, min(shnum * shentsize, max(0, len(data) - shoff)), "section headers")
    strtab = b""
    if 0 < shstrndx < len(secs):
        s = secs[shstrndx]
        strtab = data[s["offset"]:s["offset"] + s["size"]]
    for s in secs:
        s["name"] = _cstr(strtab, s["name_offset"]) if strtab else ""
        if s["type_raw"] != 8 and s["size"]:
            end = s["offset"] + s["size"]
            if end > len(data):
                rep.warn(f"section {s['name'] or s['index']} [{s['offset']}, {end}) extends past the end of the file")
                s["truncated"] = True
            body = data[s["offset"]:end]
            s["sha256"] = _sha(body)
            cov.mark(s["offset"], len(body), f"section {s['name']}")
    out["sections"] = secs

    def sec_bytes(s):
        return data[s["offset"]:s["offset"] + s["size"]] if s["type_raw"] != 8 else b""

    # symbols
    symtabs = {}
    yfmt = e + ("IBBHQQ" if is64 else "IIIBBH")
    ysz = struct.calcsize(yfmt)
    for s in secs:
        if s["type_raw"] not in (2, 11):
            continue
        strs = sec_bytes(secs[s["link"]]) if s["link"] < len(secs) else b""
        b = sec_bytes(s)
        ent = s["entsize"] or ysz
        syms = []
        for k in range(len(b) // ent):
            v = struct.unpack_from(yfmt, b, k * ent)
            if is64:
                nm, info, other, shndx, value, size = v
            else:
                nm, value, size, info, other, shndx = v
            syms.append({"index": k, "name": _cstr(strs, nm), "value": f"0x{value:x}", "size": size,
                         "bind": STB.get(info >> 4, info >> 4), "type": STT.get(info & 15, info & 15),
                         "visibility": STV.get(other & 3), "section": {0: "UND", 0xFFF1: "ABS", 0xFFF2: "COMMON"}.get(shndx, shndx)})
        symtabs[s["name"] or f"section{s['index']}"] = syms
    out["symbols"] = symtabs
    # dynamic
    dyn = []
    dfmt = e + ("qQ" if is64 else "iI")
    dsz = struct.calcsize(dfmt)
    dsec = next((s for s in secs if s["type_raw"] == 6), None)
    if dsec is not None:
        b = sec_bytes(dsec)
        dstr = sec_bytes(secs[dsec["link"]]) if dsec["link"] < len(secs) else b""
        for k in range(len(b) // dsz):
            tag, val = struct.unpack_from(dfmt, b, k * dsz)
            d = {"tag": DT.get(tag, f"0x{tag:x}"), "value": val}
            if tag in DT_STR:
                d["string"] = _cstr(dstr, val)
            dyn.append(d)
            if tag == 0:
                break
    out["dynamic"] = dyn
    # notes
    notes = []
    for s in secs:
        if s["type_raw"] == 7:
            for n in parse_notes(sec_bytes(s), s["offset"], e, 8 if s["addralign"] == 8 else 4):
                n["section"] = s["name"]
                notes.append(n)
    if not secs:
        for ph in phs:
            if ph["type"] == "NOTE":
                notes.extend(parse_notes(data[ph["offset"]:ph["offset"] + ph["filesz"]], ph["offset"], e, 8 if ph["align"] == 8 else 4))
    out["notes"] = notes
    comment = next((s for s in secs if s["name"] == ".comment"), None)
    if comment is not None:
        out["comment"] = [x.decode("utf-8", "replace") for x in sec_bytes(comment).split(b"\0") if x]
    if interp is None:
        isec = next((s for s in secs if s["name"] == ".interp"), None)
        if isec:
            interp = sec_bytes(isec).rstrip(b"\0").decode("latin-1")
    out["interpreter"] = interp
    for a, b in cov.gaps():
        rep.unparsed.append(Blob(data[a:b], a, "zero padding" if not data[a:b].strip(b"\0") else "bytes outside ELF headers/sections"))
    rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(data)}"
    rep.data = out
    needed = [d["string"] for d in dyn if d["tag"] == "NEEDED"]
    bid = next((n["build_id"] for n in notes if "build_id" in n), None)
    rep.summary = {"class": hdr["class"], "endianness": hdr["data"], "type": hdr["type"], "machine": hdr["machine"],
                   "entry": hdr["entry"], "interpreter": interp, "needed": needed,
                   "soname": next((d["string"] for d in dyn if d["tag"] == "SONAME"), None),
                   "runpath": [d["string"] for d in dyn if d["tag"] in ("RPATH", "RUNPATH")],
                   "build_id": bid, "sections": len(secs), "segments": len(phs),
                   "symbols": {k: len(v) for k, v in symtabs.items()}, "comment": out.get("comment")}
    rep.markdown_sections.append(("Sections", table([{k: s.get(k) for k in ("index", "name", "type", "flags", "addr", "offset", "size")} for s in secs], opts)))
    rep.markdown_sections.append(("Program headers", table([{k: p.get(k) for k in ("type", "offset", "vaddr", "filesz", "memsz", "flags")} for p in phs], opts)))
    for k, v in symtabs.items():
        rep.markdown_sections.append((f"Symbols {esc(k)}", table([{x: s[x] for x in ("index", "name", "value", "size", "bind", "type", "section")} for s in v], opts)))


# ----------------------------------------------------------------------------------------- PE
MACHINES = {0x0: "unknown", 0x14C: "i386", 0x8664: "AMD64", 0x1C0: "ARM", 0x1C4: "ARMv7 Thumb-2", 0xAA64: "ARM64",
            0x200: "IA-64", 0xEBC: "EFI byte code", 0x5064: "RISC-V64", 0x5032: "RISC-V32", 0x6264: "LoongArch64"}
COFF_CHARS = [(1, "RELOCS_STRIPPED"), (2, "EXECUTABLE_IMAGE"), (4, "LINE_NUMS_STRIPPED"), (8, "LOCAL_SYMS_STRIPPED"),
              (0x20, "LARGE_ADDRESS_AWARE"), (0x100, "32BIT_MACHINE"), (0x200, "DEBUG_STRIPPED"),
              (0x400, "REMOVABLE_RUN_FROM_SWAP"), (0x800, "NET_RUN_FROM_SWAP"), (0x1000, "SYSTEM"), (0x2000, "DLL"),
              (0x4000, "UP_SYSTEM_ONLY")]
DLL_CHARS = [(0x20, "HIGH_ENTROPY_VA"), (0x40, "DYNAMIC_BASE"), (0x80, "FORCE_INTEGRITY"), (0x100, "NX_COMPAT"),
             (0x200, "NO_ISOLATION"), (0x400, "NO_SEH"), (0x800, "NO_BIND"), (0x1000, "APPCONTAINER"), (0x2000, "WDM_DRIVER"),
             (0x4000, "GUARD_CF"), (0x8000, "TERMINAL_SERVER_AWARE")]
SUBSYSTEMS = {1: "NATIVE", 2: "WINDOWS_GUI", 3: "WINDOWS_CUI", 5: "OS2_CUI", 7: "POSIX_CUI", 9: "WINDOWS_CE_GUI",
              10: "EFI_APPLICATION", 11: "EFI_BOOT_SERVICE_DRIVER", 12: "EFI_RUNTIME_DRIVER", 13: "EFI_ROM", 14: "XBOX",
              16: "WINDOWS_BOOT_APPLICATION"}
DIR_NAMES = ["EXPORT", "IMPORT", "RESOURCE", "EXCEPTION", "SECURITY", "BASERELOC", "DEBUG", "ARCHITECTURE", "GLOBALPTR",
             "TLS", "LOAD_CONFIG", "BOUND_IMPORT", "IAT", "DELAY_IMPORT", "CLR_RUNTIME", "RESERVED"]
SEC_CHARS = [(0x20, "CODE"), (0x40, "INITIALIZED_DATA"), (0x80, "UNINITIALIZED_DATA"), (0x200, "LNK_INFO"), (0x800, "LNK_REMOVE"),
             (0x1000, "LNK_COMDAT"), (0x2000000, "DISCARDABLE"), (0x4000000, "NOT_CACHED"), (0x8000000, "NOT_PAGED"),
             (0x10000000, "SHARED"), (0x20000000, "EXECUTE"), (0x40000000, "READ"), (0x80000000, "WRITE")]
RT = {1: "CURSOR", 2: "BITMAP", 3: "ICON", 4: "MENU", 5: "DIALOG", 6: "STRING", 7: "FONTDIR", 8: "FONT", 9: "ACCELERATOR",
      10: "RCDATA", 11: "MESSAGETABLE", 12: "GROUP_CURSOR", 14: "GROUP_ICON", 16: "VERSION", 17: "DLGINCLUDE",
      19: "PLUGPLAY", 20: "VXD", 21: "ANICURSOR", 22: "ANIICON", 23: "HTML", 24: "MANIFEST"}
DEBUG_TYPES = {0: "UNKNOWN", 1: "COFF", 2: "CODEVIEW", 3: "FPO", 4: "MISC", 5: "EXCEPTION", 6: "FIXUP", 9: "BORLAND",
               10: "RESERVED10", 11: "CLSID", 12: "VC_FEATURE", 13: "POGO", 14: "ILTCG", 16: "REPRO", 20: "EX_DLLCHARACTERISTICS"}
DOS_FIELDS = ["e_cblp", "e_cp", "e_crlc", "e_cparhdr", "e_minalloc", "e_maxalloc", "e_ss", "e_sp", "e_csum", "e_ip", "e_cs",
              "e_lfarlc", "e_ovno"]


def _flags(v, table_):
    return [n for bit, n in table_ if v & bit]


def _rol(v, n):
    n &= 31
    return ((v << n) | (v >> (32 - n))) & 0xFFFFFFFF if n else v


def parse_rich(data: bytes, lfanew: int) -> dict | None:
    end = data.find(b"Rich", 0x40, max(0x40, lfanew))
    if end < 0 or end + 8 > len(data):
        return None
    key = struct.unpack_from("<I", data, end + 4)[0]
    p = end - 4
    dans = None
    while p >= 0x40:
        if struct.unpack_from("<I", data, p)[0] ^ key == 0x536E6144:  # "DanS"
            dans = p
            break
        p -= 4
    if dans is None:
        return {"offset": end, "key": f"0x{key:08x}", "error": "DanS start marker not found"}
    entries = []
    for q in range(dans + 16, end, 8):
        cid, cnt = struct.unpack_from("<II", data, q)
        cid ^= key
        cnt ^= key
        entries.append({"product_id": cid >> 16, "build": cid & 0xFFFF, "count": cnt})
    csum = dans
    for i in range(dans):
        if 0x3C <= i < 0x40:
            continue
        csum = (csum + _rol(data[i], i)) & 0xFFFFFFFF
    for en in entries:
        csum = (csum + _rol((en["product_id"] << 16) | en["build"], en["count"])) & 0xFFFFFFFF
    return {"offset": dans, "length": end + 8 - dans, "key": f"0x{key:08x}", "checksum_ok": csum == key,
            "checksum_computed": f"0x{csum:08x}", "entries": entries}


def pe_checksum(data: bytes, csum_off: int) -> int:
    b = bytearray(data)
    if csum_off + 4 <= len(b):
        b[csum_off:csum_off + 4] = b"\0\0\0\0"
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack(f"<{len(b) // 2}H", b))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return (s + len(data)) & 0xFFFFFFFF


class _PE:
    def __init__(self, data, sections, size_of_headers):
        self.data, self.sections, self.soh = data, sections, size_of_headers

    def off(self, rva):
        for s in self.sections:
            span = max(s["virtual_size"], s["raw_size"])
            if s["virtual_address"] <= rva < s["virtual_address"] + span:
                o = rva - s["virtual_address"] + s["raw_pointer"]
                return o if o < len(self.data) else None
        return rva if rva < self.soh else None

    def read(self, rva, n):
        o = self.off(rva)
        return None if o is None else self.data[o:o + n]

    def cstr(self, rva, limit=4096):
        o = self.off(rva)
        if o is None:
            return None
        e = self.data.find(b"\0", o, o + limit)
        return self.data[o:e if e >= 0 else o + limit].decode("latin-1")

    def u32(self, rva):
        b = self.read(rva, 4)
        return struct.unpack("<I", b)[0] if b and len(b) == 4 else None


def pe_imports(pe: _PE, rva, is64, rep, delay=False) -> list:
    out = []
    tsz, flag = (8, 1 << 63) if is64 else (4, 1 << 31)
    for k in range(4096):
        d = pe.read(rva + k * (32 if delay else 20), 32 if delay else 20)
        if not d or len(d) < (32 if delay else 20):
            rep.warn(f"import descriptor {k} at RVA 0x{rva + k * 20:x} is outside the file")
            break
        if delay:
            attrs, name_rva, hmod, iat, int_, bound, unload, ts = struct.unpack("<8I", d)
            oft, ft = int_, iat
        else:
            oft, ts, fwd, name_rva, ft = struct.unpack("<5I", d)
        if not any(d):
            break
        dll = {"dll": pe.cstr(name_rva), "timestamp": ts, "first_thunk_rva": f"0x{ft:x}", "original_first_thunk_rva": f"0x{oft:x}", "functions": []}
        t = oft or ft
        for j in range(65536):
            b = pe.read(t + j * tsz, tsz)
            if not b or len(b) < tsz:
                rep.warn(f"import thunk array of {dll['dll']} runs outside the file")
                break
            v = struct.unpack("<Q" if is64 else "<I", b)[0]
            if v == 0:
                break
            if v & flag:
                dll["functions"].append({"ordinal": v & 0xFFFF})
            else:
                h = pe.read(v & 0x7FFFFFFF, 2)
                dll["functions"].append({"hint": struct.unpack("<H", h)[0] if h and len(h) == 2 else None, "name": pe.cstr((v & 0x7FFFFFFF) + 2)})
        out.append(dll)
    return out


def pe_exports(pe: _PE, rva, size, rep) -> dict | None:
    d = pe.read(rva, 40)
    if not d or len(d) < 40:
        rep.warn(f"export directory at RVA 0x{rva:x} is outside the file")
        return None
    ch, ts, mj, mn, name, base, nfun, nnames, afun, anames, aords = struct.unpack("<IIHHIIIIIII", d)
    out = {"name": pe.cstr(name), "timestamp": ts, "version": f"{mj}.{mn}", "ordinal_base": base, "function_count": nfun,
           "name_count": nnames, "functions": []}
    names = {}
    for i in range(min(nnames, 65536)):
        nr, o = pe.u32(anames + 4 * i), pe.read(aords + 2 * i, 2)
        if nr is None or not o or len(o) < 2:
            rep.warn("export name table runs outside the file")
            break
        names.setdefault(struct.unpack("<H", o)[0], []).append(pe.cstr(nr))
    for i in range(min(nfun, 65536)):
        f = pe.u32(afun + 4 * i)
        if f is None:
            rep.warn("export address table runs outside the file")
            break
        if f == 0:
            continue
        e = {"ordinal": base + i, "rva": f"0x{f:x}", "names": names.get(i, [])}
        if rva <= f < rva + size:
            e["forwarder"] = pe.cstr(f)
        out["functions"].append(e)
    return out


def _vs_node(b: bytes, p: int, end: int, depth=0):
    if p + 6 > end or depth > 8:
        return None, end
    wl, wvl, wt = struct.unpack_from("<HHH", b, p)
    if wl < 6:
        return None, end
    nend = min(p + wl, end)
    q = p + 6
    k = q
    while k + 1 < nend and b[k:k + 2] != b"\0\0":
        k += 2
    key = b[q:k].decode("utf-16-le", "replace")
    q = (k + 2 + 3) & ~3
    node = {"key": key, "type": "text" if wt == 1 else "binary"}
    vbytes = wvl * 2 if wt == 1 else wvl
    val = b[q:min(q + vbytes, nend)]
    if key == "VS_VERSION_INFO" and len(val) >= 52:
        f = struct.unpack_from("<13I", val)
        node["fixed"] = {"signature": f"0x{f[0]:08x}", "struct_version": f"0x{f[1]:08x}",
                         "file_version": f"{f[2] >> 16}.{f[2] & 0xFFFF}.{f[3] >> 16}.{f[3] & 0xFFFF}",
                         "product_version": f"{f[4] >> 16}.{f[4] & 0xFFFF}.{f[5] >> 16}.{f[5] & 0xFFFF}",
                         "file_flags_mask": f"0x{f[6]:x}", "file_flags": f"0x{f[7]:x}", "file_os": f"0x{f[8]:x}",
                         "file_type": f[9], "file_subtype": f[10], "file_date": (f[11] << 32) | f[12]}
    elif wt == 1:
        node["value"] = val.decode("utf-16-le", "replace").rstrip("\0")
    elif key == "Translation":
        node["value"] = [f"{a:04x}{c:04x}" for a, c in struct.iter_unpack("<HH", val[:len(val) // 4 * 4])]
    elif val:
        node["value_hex"] = val.hex()
    q = (q + vbytes + 3) & ~3
    kids = []
    while q + 6 <= nend:
        c, nq = _vs_node(b, q, nend, depth + 1)
        if c is None:
            break
        kids.append(c)
        q = (nq + 3) & ~3
    if kids:
        node["children"] = kids
    return node, nend


def version_strings(node) -> dict:
    out = {}

    def walk(n, table_=None):
        if n.get("key") == "StringFileInfo":
            for t in n.get("children", []):
                for s in t.get("children", []):
                    out[s["key"]] = s.get("value")
        for c in n.get("children", []):
            walk(c)
    walk(node)
    return out



def _bmp_file(dib: bytes) -> bytes:
    """RT_BITMAP holds a bare DIB: prepend the BITMAPFILEHEADER (see bmpico.dib_to_bmp_file)."""
    from .bmpico import dib_to_bmp_file
    return dib_to_bmp_file(dib)


def _icon_groups(leaves, rep, path, opts, convert_child):
    """RT_GROUP_ICON / RT_GROUP_CURSOR + their RT_ICON / RT_CURSOR members -> rebuilt .ico / .cur children.
    Returns the ids of member leaf entries consumed (so they are not converted twice)."""
    by = {}
    for trail, ent, body, _f in leaves:
        if len(trail) >= 2 and trail[0] in (1, 3) and isinstance(trail[1], int):
            by.setdefault((trail[0], trail[1]), (ent, body))
    used = set()
    for trail, ent, body, _f in leaves:
        if not trail or trail[0] not in (12, 14) or len(body) < 6:
            continue
        cursor = trail[0] == 12
        _r, typ, n = struct.unpack_from("<HHH", body)
        if n == 0 or 6 + 14 * n > len(body):
            ent["problem"] = "group directory truncated"
            continue
        imgs, missing = [], []
        for i in range(n):
            e = body[6 + 14 * i:20 + 14 * i]
            rid = struct.unpack_from("<H", e, 12)[0]
            m = by.get((1 if cursor else 3, rid))
            if not m:
                missing.append(rid)
                continue
            mb = m[1]
            if cursor:
                w, h, planes, bpp = struct.unpack_from("<HHHH", e)
                if len(mb) < 4:
                    missing.append(rid)
                    continue
                hx, hy = struct.unpack_from("<HH", mb)
                mb = mb[4:]
                d = struct.pack("<BBBBHH", w & 255, (h // 2) & 255, 0, 0, hx, hy)
            else:
                w, h, cc, res, planes, bpp = struct.unpack_from("<BBBBHH", e)
                d = struct.pack("<BBBBHH", w, h, cc, res, planes, bpp)
            imgs.append((d, mb))
            used.add(id(m[0]))
        if missing:
            rep.warn(f"resource group {'/'.join(map(str, trail))}: member id(s) {missing} not found")
        if not imgs:
            continue
        hdr = struct.pack("<HHH", 0, 2 if cursor else 1, len(imgs))
        off = 6 + 16 * len(imgs)
        dirs, blob = b"", b""
        for d, mb in imgs:
            dirs += d + struct.pack("<II", len(mb), off + len(blob))
            blob += mb
        ext = ".cur" if cursor else ".ico"
        child = convert_child(hdr + dirs + blob, f"{path}!/rsrc/{'/'.join(map(str, trail))}{ext}", opts)
        rep.children.append(child)
        ent["child_index"], ent["child_format"] = len(rep.children) - 1, child.format_id
        ent["rebuilt"] = f"{ext} from {len(imgs)} RT_{'CURSOR' if cursor else 'ICON'} member(s)"
        ent["icon_group_type"] = typ
    return used

def pe_resources(pe: _PE, rva, rep, path, opts) -> dict:
    base = rva
    leaves = []
    seen = set()

    def name_of(v):
        if v & 0x80000000:
            b = pe.read(base + (v & 0x7FFFFFFF), 2)
            if not b or len(b) < 2:
                return "?"
            n = struct.unpack("<H", b)[0]
            s = pe.read(base + (v & 0x7FFFFFFF) + 2, 2 * n) or b""
            return s.decode("utf-16-le", "replace")
        return v

    def walk(off, depth, trail):
        if depth > 3 or off in seen:
            rep.warn(f"resource directory at +0x{off:x} loops or nests too deep")
            return []
        seen.add(off)
        d = pe.read(base + off, 16)
        if not d or len(d) < 16:
            rep.warn(f"resource directory at RVA 0x{base + off:x} is outside the file")
            return []
        _, ts, mj, mn, nn, ni = struct.unpack("<IIHHHH", d)
        out = []
        for i in range(nn + ni):
            e = pe.read(base + off + 16 + 8 * i, 8)
            if not e or len(e) < 8:
                break
            nm, od = struct.unpack("<II", e)
            ident = name_of(nm)
            ent = {"id" if isinstance(ident, int) else "name": ident}
            if depth == 0 and isinstance(ident, int):
                ent["type"] = RT.get(ident, ident)
            if od & 0x80000000:
                ent["entries"] = walk(od & 0x7FFFFFFF, depth + 1, trail + [ident])
            else:
                de = pe.read(base + od, 16)
                if de and len(de) == 16:
                    drva, dsize, cp, _r = struct.unpack("<IIII", de)
                    foff = pe.off(drva)
                    ent.update({"data_rva": f"0x{drva:x}", "size": dsize, "codepage": cp, "file_offset": foff})
                    if foff is not None:
                        body = pe.data[foff:foff + dsize]
                        ent["sha256"] = _sha(body)
                        leaves.append((trail + [ident], ent, body, foff))
            out.append(ent)
        return out

    tree = walk(0, 0, [])
    version, manifest = None, None
    from ..registry import pick
    from .containers import convert_child
    grouped = _icon_groups(leaves, rep, path, opts, convert_child)
    for trail, ent, body, foff in leaves:
        t = trail[0] if trail else None
        if id(ent) in grouped:
            continue
        if t == 2 and len(body) >= 16 and struct.unpack_from("<I", body)[0] in (12, 40, 52, 56, 64, 108, 124):
            child = convert_child(_bmp_file(body), f"{path}!/rsrc/{'/'.join(map(str, trail))}.bmp", opts)
            rep.children.append(child)
            ent["child_index"], ent["child_format"] = len(rep.children) - 1, child.format_id
            continue
        if t == 16 and version is None:
            node, _ = _vs_node(body, 0, len(body))
            version = {"tree": node, "strings": version_strings(node) if node else {}}
            ent["decoded"] = "version"
        elif t == 24:
            manifest = body.decode("utf-8", "replace")
            ent["text"] = manifest
        elif t == 6:
            strs, p, idx = [], 0, 0
            while p + 2 <= len(body) and idx < 16:
                n = struct.unpack_from("<H", body, p)[0]
                s = body[p + 2:p + 2 + 2 * n].decode("utf-16-le", "replace")
                if n and isinstance(trail[1], int):
                    strs.append({"id": (trail[1] - 1) * 16 + idx, "text": s})
                p += 2 + 2 * n
                idx += 1
            ent["strings"] = strs
        elif len(body) >= 8 and pick(body, "res.bin").id != "generic":
            child = convert_child(body, f"{path}!/rsrc/{'/'.join(map(str, trail))}", opts)
            rep.children.append(child)
            ent["child_index"] = len(rep.children) - 1
            ent["child_format"] = child.format_id
    return {"tree": tree, "leaf_count": len(leaves), "version_info": version, "manifest": manifest}


def _wix_burn(data, secs, out, rep, path, opts, cov) -> int:
    """WiX Burn bundle: containers after the stub converted as cabinet children, manifest decoded, payload names
    attached to the cabinet members. Returns the end offset of the last container (0 when not a Burn bundle)."""
    from . import wixburn as W
    from .containers import convert_child
    sec = next((s for s in secs if s["name"] == ".wixburn" and s["raw_size"]), None)
    if sec is None:
        return 0
    h = W.burn_header(data[sec["raw_pointer"]:sec["raw_pointer"] + sec["raw_size"]])
    if h is None:
        rep.warn(".wixburn section present but its header is not valid")
        return 0
    out["wix_burn"] = h
    end, conts, manifest = 0, [], None
    sig = h.get("original_signature")
    if sig and sig["offset"] + sig["size"] <= len(data):
        cov.mark(sig["offset"], sig["size"], "Burn engine original signature")
        h["original_signature"]["bytes"] = Blob(data[sig["offset"]:sig["offset"] + sig["size"]], sig["offset"],
                                                "engine's original Authenticode signature (PKCS#7)")
    for i, off, n in W.container_layout(h, len(data)):
        c = {"index": i, "kind": "UX container" if i == 0 else "attached container", "offset": off, "size": n}
        if n < h["container_sizes"][i]:
            rep.warn(f"Burn container {i} truncated ({n} of {h['container_sizes'][i]} bytes)")
        body = data[off:off + n]
        ch = convert_child(body, f"{path}!/burn/{'ux' if i == 0 else f'container{i}'}.cab", opts)
        c["child"], c["detected"] = len(rep.children), ch.format_id
        rep.children.append(ch)
        cov.mark(off, n, f"Burn container {i} (child)")
        end = max(end, off + n)
        conts.append((c, ch))
        if i == 0 and isinstance(ch.data, dict):
            m = next((f for f in ch.data.get("files", []) if f.get("name") == "0" and "child" in f), None)
            if m is not None:
                try:
                    from .firmware import cab_folder_data, cab_parse
                    hh, folders, files, cfd = cab_parse(body)
                    fi = next(f for f in files if f["name"] == "0")
                    mb = cab_folder_data(body, folders[fi["folder"]], cfd, 64 << 20)[fi["folder_offset"]:fi["folder_offset"] + fi["size"]]
                    manifest = W.burn_manifest(mb)
                except Exception as ex:  # noqa: BLE001  a damaged manifest must not lose the containers
                    rep.warn(f"Burn manifest not decoded: {type(ex).__name__}: {ex}")
    h["containers"] = [c for c, _ in conts]
    if manifest:
        h["manifest"] = manifest
        by_src = {(p.get("container"), p.get("source_path")): p for p in manifest["payloads"]}
        attached = [x.get("id") for x in sorted(manifest["containers"], key=lambda x: int(x.get("attachedindex") or 0))]
        for c, ch in conts:
            cid = None if c["index"] == 0 else (attached[c["index"] - 1] if c["index"] - 1 < len(attached) else None)
            redo = None
            for f in (ch.data.get("files", []) if isinstance(ch.data, dict) else []):
                if c["index"] == 0 and f.get("name") == "0":
                    f["burn_file_path"] = "(Burn manifest)"
                    continue
                p = by_src.get((cid, f.get("name")))
                if p is None and c["index"] == 0:
                    p = next((q for q in manifest["payloads"] if q.get("source_path") == f.get("name") and q.get("packaging") == "embedded"
                              and not q.get("container")), None)
                if p is None:
                    continue
                f["burn_file_path"], f["burn_payload"] = p["file_path"], p["id"]
                if "child" not in f or f["child"] >= len(ch.children):
                    continue
                if ch.children[f["child"]].format_id == "generic" and "." in (p["file_path"] or "").rsplit("\\", 1)[-1]:
                    # detected by content only under its container name (a1...): convert again under the real name
                    try:
                        from .firmware import cab_folder_data, cab_parse
                        if redo is None:
                            hh, folders, files, cfd = cab_parse(data[c["offset"]:c["offset"] + c["size"]])
                            redo = (folders, cfd, {})
                        folders, cfd, cache = redo
                        if f["folder"] not in cache:
                            cache[f["folder"]] = cab_folder_data(data[c["offset"]:c["offset"] + c["size"]], folders[f["folder"]],
                                                                 cfd, 64 << 20)
                        piece = cache[f["folder"]][f["folder_offset"]:f["folder_offset"] + f["size"]]
                        new = convert_child(piece, f"{ch.source.get('path', path)}!/{p['file_path'].replace(chr(92), '/')}", opts)
                        if new.format_id != "generic":
                            ch.children[f["child"]] = new
                            f["detected"] = new.format_id
                    except Exception:  # noqa: BLE001  keep the first conversion
                        pass
                try:
                    ch.children[f["child"]].source["burn_file_path"] = p["file_path"]
                except (IndexError, AttributeError):
                    pass
        arp = manifest.get("arp", {})
        rep.markdown_sections.append(("WiX Burn bundle", table([{"field": k, "value": v} for k, v in (
            ("bundle_id", h["bundle_id"]), ("name", arp.get("DisplayName")), ("version", arp.get("DisplayVersion")),
            ("publisher", arp.get("Publisher")), ("containers", len(conts)), ("payloads", len(manifest["payloads"])),
            ("packages", len(manifest["packages"]))) if v is not None], opts)))
        rep.markdown_sections.append(("Burn packages", table([{k: p.get(k) for k in ("type", "id", "product_code", "version",
                                                                                   "install_condition")} for p in manifest["packages"]], opts)))
        rep.markdown_sections.append(("Burn payloads", table([{k: p.get(k) for k in ("id", "file_path", "size", "source_path",
                                                                                   "container", "packaging")} for p in manifest["payloads"]], opts)))
    return end


def _nsis(data, start, out, rep, path, opts, cov) -> int:
    """NSIS installer data block after the PE image: decoded (header, script, strings, languages), installed files
    + uninstaller as children. Returns the end offset of the data block (0 when there is none)."""
    from . import nsis as N
    hit = N.find_firstheader(data, start)
    if hit is None:
        return 0
    off, aligned = hit
    try:
        info, end = N.decode(data, off, path, opts, rep, cov)
    except Exception as ex:  # noqa: BLE001  an undecodable data block stays overlay
        rep.warn(f"NSIS firstheader at {off} but the data block was not decoded: {type(ex).__name__}: {ex}")
        return 0
    if not aligned:
        rep.warn(f"NSIS firstheader at {off} is not on a 512-byte boundary (exehead would not find it)")
    out["nsis"] = info
    N.markdown(info, opts, rep)
    return end


def _inno(data, out, rep, path, opts, cov) -> int:
    """Inno Setup installer (SetupLdr offset table): setup records decoded, files as children. Returns the end
    offset of the installer data (0 when this is not an Inno Setup installer)."""
    from . import innosetup as I
    ldr = I.find_loader(data)
    if ldr is None:
        return 0
    try:
        info, end = I.decode(data, ldr, path, opts, rep, cov)
    except Exception as ex:  # noqa: BLE001  an undecodable installer stays overlay
        rep.warn(f"Inno Setup offset table at {ldr['offset']} but the setup data was not decoded: {type(ex).__name__}: {ex}")
        out["inno_setup"] = {"setup_ldr": ldr}
        return 0
    out["inno_setup"] = info
    I.markdown(info, opts, rep)
    return end


def convert_pe(data: bytes, path: str, opts, rep: Report) -> None:
    cov = Coverage(len(data))
    out: dict = {}
    if len(data) < 64:
        rep.warn("file ends inside the 64-byte DOS header")
        rep.unparsed.append(Blob(data, 0, "file"))
        return
    v = struct.unpack_from("<13H4HHH10Hi", data, 2)
    dos = dict(zip(DOS_FIELDS, v[:13]))
    dos.update({"e_res": list(v[13:17]), "e_oemid": v[17], "e_oeminfo": v[18], "e_res2": list(v[19:29]), "e_lfanew": v[29]})
    out["dos_header"] = dos
    cov.mark(0, 64, "DOS header")
    lfanew = v[29]
    rich = parse_rich(data, lfanew) if 0x40 < lfanew <= len(data) else None
    if rich:
        out["rich_header"] = rich
        if "length" in rich:
            cov.mark(rich["offset"], rich["length"], "Rich header")
            if not rich["checksum_ok"]:
                rep.warn(f"Rich header checksum mismatch at {rich['offset']} (key {rich['key']}, computed {rich['checksum_computed']})")
    stub_end = rich["offset"] if rich and "length" in rich else min(max(lfanew, 64), len(data))
    if stub_end > 64:
        stub = data[64:stub_end]
        out["dos_stub"] = {"offset": 64, "length": len(stub), "sha256": _sha(stub),
                           "message": next((s.decode("latin-1") for s in stub.split(b"$") if b"program" in s), None),
                           "bytes": Blob(stub, 64, "DOS stub")}
        cov.mark(64, len(stub), "DOS stub")
    if lfanew <= 0 or lfanew + 24 > len(data) or data[lfanew:lfanew + 4] != b"PE\0\0":
        rep.warn(f"no PE signature at e_lfanew={lfanew}; plain DOS (MZ) executable or damaged")
        out["kind"] = "DOS MZ executable"
        rep.data = out
        for a, b in cov.gaps():
            rep.unparsed.append(Blob(data[a:b], a, "unparsed"))
        rep.summary = {"kind": "DOS MZ", "valid_pe": False}
        return
    mach, nsec, ts, psym, nsym, soh_opt, chars = struct.unpack_from("<HHIIIHH", data, lfanew + 4)
    coff = {"offset": lfanew, "machine": MACHINES.get(mach, f"0x{mach:x}"), "machine_raw": mach, "number_of_sections": nsec,
            "timestamp": ts, "pointer_to_symbol_table": psym, "number_of_symbols": nsym, "size_of_optional_header": soh_opt,
            "characteristics": _flags(chars, COFF_CHARS), "characteristics_raw": chars}
    out["coff_header"] = coff
    cov.mark(lfanew, 24, "PE signature + COFF header")
    oo = lfanew + 24
    magic = struct.unpack_from("<H", data, oo)[0] if oo + 2 <= len(data) else 0
    is64 = magic == 0x20B
    names32 = ["magic", "linker_major", "linker_minor", "size_of_code", "size_of_initialized_data", "size_of_uninitialized_data",
               "address_of_entry_point", "base_of_code", "base_of_data", "image_base", "section_alignment", "file_alignment",
               "os_major", "os_minor", "image_major", "image_minor", "subsystem_major", "subsystem_minor", "win32_version_value",
               "size_of_image", "size_of_headers", "checksum", "subsystem", "dll_characteristics", "size_of_stack_reserve",
               "size_of_stack_commit", "size_of_heap_reserve", "size_of_heap_commit", "loader_flags", "number_of_rva_and_sizes"]
    fmt = "<HBBIIIIIQIIHHHHHHIIIIHHQQQQII" if is64 else "<HBBIIIIIIIIIHHHHHHIIIIHHIIIIII"
    names = [n for n in names32 if not (is64 and n == "base_of_data")]
    osz = struct.calcsize(fmt)
    if magic not in (0x10B, 0x20B):
        rep.warn(f"unknown optional header magic 0x{magic:x} at {oo}")
    if oo + osz > len(data) or soh_opt < osz:
        rep.warn(f"optional header at {oo} truncated (size_of_optional_header {soh_opt}, need {osz})")
        rep.data = out
        for a, b in cov.gaps():
            rep.unparsed.append(Blob(data[a:b], a, "unparsed"))
        rep.summary = {"kind": "PE (truncated)", "valid_pe": False, "machine": coff["machine"]}
        return
    opt = dict(zip(names, struct.unpack_from(fmt, data, oo)))
    opt["format"] = "PE32+" if is64 else "PE32"
    opt["subsystem_name"] = SUBSYSTEMS.get(opt["subsystem"], opt["subsystem"])
    opt["dll_characteristics_flags"] = _flags(opt["dll_characteristics"], DLL_CHARS)
    opt["image_base"] = f"0x{opt['image_base']:x}"
    opt["checksum_computed"] = pe_checksum(data, oo + 64)
    dirs = []
    nd = min(opt["number_of_rva_and_sizes"], 16, (soh_opt - osz) // 8)
    for i in range(nd):
        r, s = struct.unpack_from("<II", data, oo + osz + 8 * i)
        dirs.append({"index": i, "name": DIR_NAMES[i], "rva": r, "size": s})
    opt["data_directories"] = dirs
    out["optional_header"] = opt
    cov.mark(oo, soh_opt, "optional header")
    so = oo + soh_opt
    secs = []
    for i in range(nsec):
        o = so + 40 * i
        if o + 40 > len(data):
            rep.warn(f"section table entry {i} at {o} is past the end of the file")
            break
        nm, vs, va, rs, rp, prel, plin, nrel, nlin, sch = struct.unpack_from("<8sIIIIIIHHI", data, o)
        s = {"index": i, "name": nm.rstrip(b"\0").decode("latin-1"), "virtual_size": vs, "virtual_address": va,
             "raw_size": rs, "raw_pointer": rp, "pointer_to_relocations": prel, "pointer_to_linenumbers": plin,
             "number_of_relocations": nrel, "number_of_linenumbers": nlin, "characteristics": _flags(sch, SEC_CHARS),
             "characteristics_raw": f"0x{sch:08x}"}
        if rs and rp:
            if rp + rs > len(data):
                rep.warn(f"section {s['name']} raw data [{rp}, {rp + rs}) runs past the end of the file ({len(data)})")
                s["truncated"] = True
            body = data[rp:rp + rs]
            s["sha256"] = _sha(body)
            cov.mark(rp, len(body), f"section {s['name']}")
        secs.append(s)
    cov.mark(so, 40 * len(secs), "section table")
    out["sections"] = secs
    pe = _PE(data, secs, opt["size_of_headers"])
    dd = {d["name"]: d for d in dirs}

    def has(n):
        return n in dd and dd[n]["rva"] and dd[n]["size"]

    try:
        if has("IMPORT"):
            out["imports"] = pe_imports(pe, dd["IMPORT"]["rva"], is64, rep)
        if has("DELAY_IMPORT"):
            out["delay_imports"] = pe_imports(pe, dd["DELAY_IMPORT"]["rva"], is64, rep, delay=True)
        if has("EXPORT"):
            out["exports"] = pe_exports(pe, dd["EXPORT"]["rva"], dd["EXPORT"]["size"], rep)
        if has("RESOURCE"):
            out["resources"] = pe_resources(pe, dd["RESOURCE"]["rva"], rep, path, opts)
        if has("DEBUG"):
            dbg = []
            for k in range(dd["DEBUG"]["size"] // 28):
                b = pe.read(dd["DEBUG"]["rva"] + 28 * k, 28)
                if not b or len(b) < 28:
                    rep.warn("debug directory runs outside the file")
                    break
                ch, dts, mj, mn, typ, size, arva, ptr = struct.unpack("<IIHHIIII", b)
                e = {"type": DEBUG_TYPES.get(typ, typ), "timestamp": dts, "version": f"{mj}.{mn}", "size": size,
                     "address_of_raw_data": f"0x{arva:x}", "pointer_to_raw_data": ptr}
                raw = data[ptr:ptr + size]
                if typ == 2 and raw[:4] == b"RSDS" and len(raw) >= 24:
                    g = raw[4:20]
                    d1, d2, d3 = struct.unpack_from("<IHH", g)
                    e["codeview"] = {"signature": "RSDS", "guid": f"{d1:08X}-{d2:04X}-{d3:04X}-{g[8:10].hex().upper()}-{g[10:].hex().upper()}",
                                     "age": struct.unpack_from("<I", raw, 20)[0], "pdb_path": raw[24:].split(b"\0")[0].decode("utf-8", "replace")}
                elif typ == 2 and raw[:4] == b"NB10" and len(raw) >= 16:
                    e["codeview"] = {"signature": "NB10", "timestamp": struct.unpack_from("<I", raw, 8)[0],
                                     "age": struct.unpack_from("<I", raw, 12)[0], "pdb_path": raw[16:].split(b"\0")[0].decode("latin-1")}
                dbg.append(e)
            out["debug"] = dbg
        if has("BASERELOC"):
            r, n, blocks = dd["BASERELOC"]["rva"], dd["BASERELOC"]["size"], 0
            p, entries = 0, 0
            while p + 8 <= n and blocks < 100000:
                hdr = pe.read(r + p, 8)
                if not hdr or len(hdr) < 8:
                    break
                page, bs = struct.unpack("<II", hdr)
                if bs < 8:
                    break
                blocks += 1
                entries += (bs - 8) // 2
                p += bs
            out["base_relocations"] = {"blocks": blocks, "entries": entries}
    except Exception as e:  # noqa: BLE001  directory parse errors must not lose the headers
        rep.warn(f"PE directory parsing stopped: {type(e).__name__}: {e}")
    # certificate table (file offset, not RVA)
    end_img = max([s["raw_pointer"] + s["raw_size"] for s in secs if s["raw_size"]] + [opt["size_of_headers"]])
    if has("SECURITY"):
        co, cs = dd["SECURITY"]["rva"], dd["SECURITY"]["size"]
        out["certificate_table"] = {"offset": co, "size": cs, "sha256": _sha(data[co:co + cs])}
        if co + cs > len(data):
            rep.warn("certificate table runs past the end of the file")
        cov.mark(co, max(0, min(cs, len(data) - co)), "certificate table")
    overlay_start = end_img
    if has("SECURITY") and dd["SECURITY"]["rva"] == end_img:  # signature directly after the image is not overlay
        overlay_start = end_img + dd["SECURITY"]["size"]
    burn_end = _wix_burn(data, secs, out, rep, path, opts, cov)
    if burn_end:
        overlay_start = max(overlay_start, burn_end)
    nsis_end = 0 if burn_end else _nsis(data, end_img, out, rep, path, opts, cov)
    if nsis_end:
        overlay_start = max(overlay_start, nsis_end)
    inno_end = 0 if burn_end or nsis_end else _inno(data, out, rep, path, opts, cov)
    if inno_end:
        overlay_start = max(overlay_start, inno_end)
    if has("SECURITY"):  # only zero padding + the certificate table left: no overlay
        co, cs = dd["SECURITY"]["rva"], dd["SECURITY"]["size"]
        if overlay_start <= co and co + cs >= len(data) and not data[overlay_start:co].strip(b"\0"):
            cov.mark(overlay_start, co - overlay_start, "padding before the certificate table")
            overlay_start = len(data)
    if overlay_start < len(data):
        ov = data[overlay_start:]
        info = {"offset": overlay_start, "length": len(ov), "sha256": _sha(ov)}
        from ..registry import pick
        from .containers import convert_child
        if pick(ov, "overlay.bin").id != "generic":
            child = convert_child(ov, f"{path}!/overlay", opts)
            rep.children.append(child)
            info["child_index"] = len(rep.children) - 1
            info["child_format"] = child.format_id
            cov.mark(overlay_start, len(ov), "overlay (child)")
        else:
            info["bytes"] = Blob(ov, overlay_start, "overlay")
            cov.mark(overlay_start, len(ov), "overlay")
        out["overlay"] = info
    for a, b in cov.gaps():
        rep.unparsed.append(Blob(data[a:b], a, "zero padding" if not data[a:b].strip(b"\0") else "bytes outside PE headers/sections"))
    rep.stats["coverage_bytes"] = f"{cov.covered_bytes()}/{len(data)}"
    rep.data = out
    res = out.get("resources") or {}
    rep.summary = {
        "kind": "DLL" if chars & 0x2000 else "EXE", "format": opt["format"], "machine": coff["machine"],
        "subsystem": opt["subsystem_name"], "entry_point": f"0x{opt['address_of_entry_point']:x}", "image_base": opt["image_base"],
        "sections": [s["name"] for s in secs], "imports": {d["dll"]: len(d["functions"]) for d in out.get("imports", [])},
        "exports": len((out.get("exports") or {}).get("functions", [])),
        "version_strings": (res.get("version_info") or {}).get("strings"),
        "pdb": next((d["codeview"]["pdb_path"] for d in out.get("debug", []) if "codeview" in d), None),
        "rich_header": bool(rich and rich.get("entries")), "overlay_bytes": len(data) - overlay_start if overlay_start < len(data) else 0,
        "checksum_ok": opt["checksum"] in (0, opt["checksum_computed"]), "valid_pe": True,
    }
    ns = out.get("nsis")
    if ns:
        rep.summary["nsis_installer"] = {"kind": ns["installer_kind"], "version": ns["version_guess"],
                                         "compression": ns["compression"]["method"] + (" solid" if ns["compression"]["solid"] else ""),
                                         "install_dir": ns["header"].get("install_directory"), "sections": len(ns["sections"]),
                                         "files": len(ns["files"]), "uninstallers": len(ns["uninstallers"])}
    ino = out.get("inno_setup")
    if ino and ino.get("header"):
        H = ino["header"]
        rep.summary["inno_setup_installer"] = {"setup_data": ino["setup_data_version_id"], "app": H.get("app_name"),
                                               "app_version": H.get("app_version"), "compression": H.get("compression"),
                                               "default_dir": H.get("default_dir_name"), "files": len(ino.get("files", [])),
                                               "file_locations": len(ino.get("data_entries", []))}
    elif ino:
        hs = ino.get("header_strings") or {}
        rep.summary["inno_setup_installer"] = {"setup_data": ino.get("setup_data_version_id"), "app": hs.get("app_name"),
                                               "app_version": hs.get("app_version"), "decoded": False}
    wb = out.get("wix_burn")
    if wb:
        arp = (wb.get("manifest") or {}).get("arp", {})
        rep.summary["wix_burn_bundle"] = {"name": arp.get("DisplayName"), "version": arp.get("DisplayVersion"),
                                          "containers": len(wb.get("containers", [])),
                                          "packages": len((wb.get("manifest") or {}).get("packages", []))}
    rep.markdown_sections.append(("Sections", table([{k: s.get(k) for k in ("name", "virtual_address", "virtual_size", "raw_pointer", "raw_size", "characteristics_raw")} for s in secs], opts)))
    if out.get("imports"):
        rep.markdown_sections.append(("Imports", table([{"dll": d["dll"], "function": f.get("name") or f"#{f.get('ordinal')}"} for d in out["imports"] for f in d["functions"]], opts)))


@register
class ElfConverter:
    id = "elf"
    name = "ELF executable / shared object"
    extensions = (".so", ".o", ".elf", ".ko", ".axf")
    description = "ELF 32/64 LE/BE: header, program headers, sections (offset/size/sha256), symbols, dynamic (NEEDED/SONAME/RUNPATH), notes (build-id, ABI tag), interpreter, .comment."

    def sniff(self, head, path):
        return 0.95 if head[:4] == b"\x7fELF" else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        convert_elf(data, path, opts, rep)
        if data[4:6] == b"\x01\x01" and data[18:20] == b"\x08\x00":  # ELF32 LE MIPS: maybe a PSP EBOOT.BIN / PRX
            from .psp import psp_elf_module_info
            mi = psp_elf_module_info(data)
            if mi and (mi.get("module_info") or os.path.basename(path).upper() in ("EBOOT.BIN", "BOOT.BIN")):
                if isinstance(rep.data, dict):
                    rep.data["psp"] = mi
                rep.summary["psp_module"] = (mi.get("module_info") or {}).get("name") or mi["kind"]
        return rep


@register
class PeConverter:
    id = "pe"
    name = "PE/COFF executable (Windows EXE/DLL)"
    extensions = (".exe", ".dll", ".sys", ".ocx", ".scr", ".cpl", ".efi", ".mui")
    description = "MZ/PE32/PE32+: DOS header+stub, Rich header, COFF + optional header, data directories, sections, imports, exports, resources (VS_VERSION_INFO, manifest), debug (PDB/GUID), relocations, overlay as child; WiX Burn bundles; NSIS installers (header, script listing, strings, languages, installed files + uninstaller as children); Inno Setup installers (setup records, installed files as children)."

    def sniff(self, head, path):
        if head[:2] != b"MZ":
            return 0.0
        if len(head) >= 64:
            lf = struct.unpack_from("<I", head, 60)[0]
            if lf + 4 <= len(head) and head[lf:lf + 4] == b"PE\0\0":
                return 0.9
        return 0.2  # bare MZ: only wins with an .exe/.dll extension hint (text starting with "MZ" stays text)

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        convert_pe(data, path, opts, rep)
        return rep
