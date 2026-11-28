"""NSIS installers (Nullsoft Scriptable Install System, makensis): the data block appended to the exehead stub.
Written from the NSIS 3.x sources (Source/exehead/fileform.h, fileform.c, exec.c, util.c) and checked against
real makensis 3.11 builds and 7-Zip's NSIS handler (tools/crosscheck_nsis.py).

Layout:

* firstheader (28 bytes, at a 512-byte boundary after the stub): flags (uninstaller / silent / no-CRC /
  force-CRC), 0xDEADBEEF, ``NullsoftInst``, uncompressed header size, length of all following data (firstheader
  + data + CRC32). The CRC32 covers the file from offset 512 up to the CRC.
* data: either *solid* (one zlib/deflate, bzip2 or LZMA stream holding [u32 size][header][u32 size][item]...) or
  *non-solid* (every item is [u32 size | 0x80000000 if compressed][bytes], each compressed on its own). The
  header is the first item; item offsets used by instructions are relative to the end of the header item.
* header: flags, block table (pages, sections, entries, strings, language tables, control colours, background
  font, data), InstallDirRegKey, colours, callbacks (.onInit ...), install types, InstallDir.
* entries: 7 ints (opcode + 6 parameters) -- decoded into a script-like listing (Section / Function blocks,
  labels for jump targets).
* strings: ANSI or UTF-16LE, with special codes for variables, shell folders and language strings (NSIS 3:
  1..4; NSIS 2 ANSI: 252..255; NSIS 2 "Unicode" fork: 0xE000..0xE003).

Installed files (``File`` -> EW_EXTRACTFILE) are converted as children named by their target path; the uninstaller
(EW_WRITEUNINSTALLER) is rebuilt like exehead does (stub with the uninstaller icon patched in + the uninstaller's
own data block) and converted as a child; data items no instruction references (ReserveFile, plug-ins) are
children too."""
from __future__ import annotations

import lzma
import struct
import zlib

from .. import budget
from ..core import Blob
from ..markdown import table

FH_MAGIC = b"\xef\xbe\xad\xdeNullsoftInst"
FH_FLAGS = {1: "uninstaller", 2: "silent", 4: "no_crc", 8: "force_crc"}
CH_FLAGS = {1: "details_showdetails", 2: "details_nevershow", 4: "progress_colored", 8: "silent", 16: "silent_log",
            32: "auto_close", 64: "dir_no_show", 128: "no_root_dir", 256: "comp_only_on_custom", 512: "no_custom"}
BLOCKS = ("pages", "sections", "entries", "strings", "langtables", "ctlcolors", "bgfont", "data")
CALLBACKS = (".onInit", ".onInstSuccess", ".onInstFailed", ".onUserAbort", ".onGUIInit", ".onGUIEnd",
             ".onMouseOverSection", ".onVerifyInstDir", ".onSelChange", ".onRebootFailed")
UN_CALLBACKS = tuple("un" + c for c in CALLBACKS)
SF_FLAGS = {1: "selected", 2: "section_group", 4: "section_group_end", 8: "bold", 16: "read_only", 32: "expand",
            64: "partially_selected", 128: "toggled", 256: "name_changed"}
PAGE_TYPES = {0: "license", 1: "components", 2: "directory", 3: "instfiles", 4: "uninstConfirm", 5: "completed", 6: "custom"}
PF_FLAGS = {1: "license_selected", 2: "next_enable", 4: "cancel_enable", 8: "back_show", 16: "license_stream",
            32: "license_force_selection", 64: "license_no_force_selection", 128: "no_next_focus", 256: "back_enable",
            512: "page_ex", 1024: "dir_no_btn_disable"}
VARS = [f"${i}" for i in range(10)] + [f"$R{i}" for i in range(10)] + [
    "$CMDLINE", "$INSTDIR", "$OUTDIR", "$EXEDIR", "$LANGUAGE", "$TEMP", "$PLUGINSDIR", "$EXEPATH", "$EXEFILE",
    "$HWNDPARENT", "$_CLICK", "$_OUTDIR"]
LANG_NAMES = ["^Branding", "^Caption", "^Name", "^SpaceAvailable", "^SpaceRequired", "^CantWrite", "^CopyFailed",
              "^CopyTo", "^SymbolNotFound", "^CouldNotLoad", "^CreateFolder", "^CreateShortcut", "^CreatedUninstaller",
              "^Delete", "^DeleteOnReboot", "^ErrorCreatingShortcut", "^ErrorCreating", "^ErrorDecompressing",
              "^ErrorRegistering", "^ExecShell", "^Exec", "^Extract", "^ErrorWriting", "^InstCorrupted", "^NoOLE",
              "^OutputFolder", "^RemoveFolder", "^RenameOnReboot", "^Rename", "^Skipped", "^CopyDetails",
              "^LogInstall", "^Byte", "^Kilo", "^Mega", "^Giga"]
# CSIDL -> NSIS constant (current-user byte); the all-users byte picks the "common" variant at run time
CSIDL = {0x00: "DESKTOP", 0x02: "SMPROGRAMS", 0x05: "DOCUMENTS", 0x06: "FAVORITES", 0x07: "SMSTARTUP", 0x08: "RECENT",
         0x09: "SENDTO", 0x0B: "STARTMENU", 0x0D: "MUSIC", 0x0E: "VIDEOS", 0x10: "DESKTOP", 0x13: "NETHOOD",
         0x14: "FONTS", 0x15: "TEMPLATES", 0x16: "COMMONSTARTMENU", 0x17: "COMMONPROGRAMS", 0x18: "COMMONSTARTUP",
         0x19: "COMMONDESKTOP", 0x1A: "APPDATA", 0x1B: "PRINTHOOD", 0x1C: "LOCALAPPDATA", 0x1F: "COMMONFAVORITES",
         0x20: "INTERNET_CACHE", 0x21: "COOKIES", 0x22: "HISTORY", 0x23: "COMMONAPPDATA", 0x24: "WINDIR",
         0x25: "SYSDIR", 0x26: "PROGRAMFILES", 0x27: "PICTURES", 0x28: "PROFILE", 0x2B: "COMMONFILES",
         0x2D: "COMMONTEMPLATES", 0x2E: "COMMONDOCUMENTS", 0x2F: "COMMONADMINTOOLS", 0x30: "ADMINTOOLS",
         0x35: "COMMONMUSIC", 0x36: "COMMONPICTURES", 0x37: "COMMONVIDEOS", 0x38: "RESOURCES",
         0x39: "RESOURCES_LOCALIZED", 0x3B: "CDBURN_AREA"}
ROOTS = {0: "SHCTX", 0x80000000: "HKCR", 0x80000001: "HKCU", 0x80000002: "HKLM", 0x80000003: "HKU",
         0x80000004: "HKPD", 0x80000005: "HKCC", 0x80000006: "HKDD"}
OPS = ["Invalid", "Return", "Nop", "Abort", "Quit", "Call", "DetailPrint", "Sleep", "BringToFront", "SetDetailsView",
       "SetFileAttributes", "CreateDirectory", "IfFileExists", "SetFlag", "IfFlag", "GetFlag", "Rename",
       "GetFullPathName", "SearchPath", "GetTempFileName", "File", "Delete", "MessageBox", "RMDir", "StrLen", "StrCpy",
       "StrCmp", "ReadEnvStr", "IntCmp", "IntOp", "IntFmt", "PushPop", "FindWindow", "SendMessage", "IsWindow",
       "GetDlgItem", "SetCtlColors", "LoadAndSetImage", "CreateFont", "ShowWindow", "ExecShell", "Exec",
       "GetFileTime", "GetDLLVersion", "RegisterDLL", "CreateShortCut", "CopyFiles", "Reboot", "WriteINIStr",
       "ReadINIStr", "DeleteReg", "WriteReg", "ReadReg", "RegEnum", "FileClose", "FileOpen", "FileWrite", "FileRead",
       "FileSeek", "FindClose", "FindNext", "FindFirst", "WriteUninstaller", "SectionSet", "InstTypeSet",
       "GetOSInfo", "Reserved", "LockWindow", "FileWriteUTF16LE", "FileReadUTF16LE"]
EXEC_FLAGS = ["autoclose", "all_user_var", "exec_error", "abort", "exec_reboot", "reboot_called", "cur_insttype",
              "plugin_api_version", "silent", "instdir_error", "rtl", "errlvl", "alter_reg_view", "status_update"]
INTOPS = ["+", "-", "*", "/", "|", "&", "^", "~", "||", "&&", "%", "<<", ">>", ">>>"]
OVERWRITE = {0: "on", 1: "off", 2: "try", 3: "ifnewer", 4: "ifdiff", 5: "lastused"}
MB_RET = {1: "IDOK", 2: "IDCANCEL", 3: "IDABORT", 4: "IDRETRY", 5: "IDIGNORE", 6: "IDYES", 7: "IDNO"}
LANG_CP = {1049: "cp1251", 1058: "cp1251", 1059: "cp1251", 1026: "cp1251", 2074: "cp1251", 3098: "cp1251", 1071: "cp1251",
           1087: "cp1251", 1092: "cp1251", 1104: "cp1251", 1029: "cp1250", 1045: "cp1250", 1038: "cp1250",
           1050: "cp1250", 1051: "cp1250", 1060: "cp1250", 1048: "cp1250", 1052: "cp1250", 1032: "cp1253",
           1055: "cp1254", 1068: "cp1254", 1091: "cp1254", 1037: "cp1255", 1025: "cp1256", 1065: "cp1256", 1056: "cp1256",
           1061: "cp1257", 1062: "cp1257", 1063: "cp1257", 1066: "cp1258", 1054: "cp874", 1041: "cp932", 2052: "cp936",
           1042: "cp949", 1028: "cp950", 3076: "cp950"}


class NsisError(ValueError):
    pass


def _flags(v, names):
    return [n for b, n in names.items() if v & b]


def find_firstheader(data: bytes, start: int = 0):
    """-> (offset, aligned) of the first firstheader at or after ``start`` (exehead only looks at 512-byte
    boundaries; an unaligned one is still returned, flagged), or None."""
    p = data.find(FH_MAGIC, max(start, 0) + 4)
    first = None
    while p >= 0:
        o = p - 4
        fl, tot = struct.unpack_from("<I", data, o)[0], (struct.unpack_from("<I", data, o + 24)[0] if o + 28 <= len(data) else 0)
        if o >= start and (fl & ~15) == 0 and tot >= 28:
            if o % 512 == 0:
                return o, True
            if first is None:
                first = o
        p = data.find(FH_MAGIC, p + 1)
    return (first, False) if first is not None else None


def parse_firstheader(data: bytes, off: int) -> dict:
    fl, _sig, hl, tot = struct.unpack_from("<II12xII", data, off)
    return {"offset": off, "flags": fl, "flags_decoded": _flags(fl, FH_FLAGS), "header_size": hl,
            "length_of_all_following_data": tot}


# ----------------------------------------------------------------------------------------------- decompression

def _lzma_filters(p: bytes, bcj: bool):
    d = p[0]
    if d >= 9 * 5 * 5:
        raise NsisError("bad LZMA properties")
    f = {"id": lzma.FILTER_LZMA1, "lc": d % 9, "lp": d // 9 % 5, "pb": d // 45, "dict_size": max(struct.unpack_from("<I", p, 1)[0], 4096)}
    return ([{"id": lzma.FILTER_X86}] if bcj else []) + [f]


def _is_lzma(b: bytes) -> bool:
    return len(b) >= 5 and b[0] == 0x5D and b[1] == 0 and b[2] == 0 and b[4] in (0, 1, 2, 4, 8, 16, 32, 64, 128)


def _lzma_kind(b: bytes):
    """-> (bcj_flag or None) when ``b`` starts an NSIS LZMA stream ([filter flag byte] + props + data)."""
    if _is_lzma(b):
        return False
    if len(b) >= 6 and b[0] in (0, 1) and _is_lzma(b[1:]):
        return bool(b[0])
    return None


def _decompress(method: str, b: bytes, cap: int, bcj: bool = False):
    """-> (bytes, complete). Never raises for truncated input; raises for damaged data."""
    if method == "zlib":
        d = zlib.decompressobj(-15)
        out = d.decompress(b, cap)
        return out, d.eof
    if method == "lzma":
        hdr = 6 if b[:1] in (b"\0", b"\1") and not _is_lzma(b) else 5
        dec = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=_lzma_filters(b[hdr - 5:hdr], bcj))
        out = dec.decompress(b[hdr:], cap)
        return out, dec.eof or dec.needs_input
    if method == "bzip2":
        from ..nsis_bzip2 import NsisBzip2Error, decompress
        try:
            out, eos, _ = decompress(b, cap)
        except NsisBzip2Error as e:
            if getattr(e, "partial", b"") and "ended early" in str(e):
                return e.partial, False
            raise
        return out, eos
    raise NsisError(f"unknown method {method}")


def _method_of(b: bytes):
    k = _lzma_kind(b)
    if k is not None:
        return "lzma", k
    if b[:1] == b"\x31":
        return "bzip2", False
    return "zlib", False


class _Data:
    """Access to the header and the data-block items of one NSIS data block."""

    def __init__(self, raw: bytes, hl: int, rep):
        self.raw, self.hl, self.rep = raw, hl, rep
        self.solid = None
        self.method = None
        self.bcj = False
        self.stream = None  # solid: decompressed stream
        self.complete = True
        self.header = None
        self.base = 0
        errs = []
        for cand in self._candidates():
            try:
                if self._try(*cand):
                    return
            except Exception as e:  # noqa: BLE001  try the next layout
                errs.append(f"{cand[0]}/{cand[1]}: {type(e).__name__}: {e}")
        raise NsisError("header block not decodable (" + "; ".join(errs[:4]) + ")")

    def _candidates(self):
        r = self.raw
        if len(r) < 4:
            return []
        n = struct.unpack_from("<I", r)[0]
        c = []
        if n == self.hl:
            c.append(("none", False, False))
        k = _lzma_kind(r)
        if k is not None:
            c.append(("lzma", True, k))
        if n & 0x80000000 and (n & 0x7FFFFFFF) <= len(r) - 4:
            m, k2 = _method_of(r[4:])
            c.append((m, False, k2))
        if r[:1] == b"\x31":
            c.append(("bzip2", True, False))
        c.append(("zlib", True, False))
        if n & 0x80000000:
            for m in ("zlib", "bzip2", "lzma"):
                if (m, False, False) not in c:
                    c.append((m, False, False))
        return c

    def _try(self, method, solid, bcj):
        hl = self.hl
        if solid:
            cap = budget.inflate_cap(floor=hl + 4)
            out, done = _decompress(method, self.raw, cap, bcj)
            if len(out) < 4 + hl or struct.unpack_from("<I", out)[0] != hl:
                return False
            if not _sane_header(out[4:4 + hl]):
                return False
            budget.charge(len(out))
            if not done and len(out) >= cap:
                budget.note(self.rep, "NSIS solid stream", cap, kept="the rest of the stream undecoded")
                self.complete = False
            elif not done:
                self.complete = False
            self.stream, self.header, self.base = out, out[4:4 + hl], 4 + hl
        else:
            n = struct.unpack_from("<I", self.raw)[0]
            if method == "none":
                h = self.raw[4:4 + hl]
                self.base = 4 + hl
            else:
                if not n & 0x80000000:
                    return False
                h, _ = _decompress(method, self.raw[4:4 + (n & 0x7FFFFFFF)], hl, bcj)
                self.base = 4 + (n & 0x7FFFFFFF)
            if len(h) != hl or not _sane_header(h):
                return False
            self.header = h
        self.method, self.solid, self.bcj = method, solid, bcj
        return True

    def item(self, off: int, cap: int | None = None):
        """-> dict(offset, stored_size, compressed, data, complete) for the data-block item at ``off``."""
        buf = self.stream if self.solid else self.raw
        p = self.base + off
        if off < 0 or p + 4 > len(buf):
            raise NsisError(f"data offset {off} past the end of the data block")
        n = struct.unpack_from("<I", buf, p)[0]
        comp = bool(n & 0x80000000) and not self.solid
        size = n & 0x7FFFFFFF if comp else n
        body = buf[p + 4:p + 4 + size]
        it = {"offset": off, "stored_size": size, "compressed": comp, "complete": len(body) == size}
        if comp:
            c = budget.inflate_cap(cap)
            d, done = _decompress(self.method if self.method != "none" else "zlib", body, c, self.bcj)
            budget.charge(len(d))
            it["data"], it["complete"] = d, bool(done) and len(body) == size
            if not done and len(d) >= c:
                budget.note(self.rep, "NSIS data item", c, item=off)
        else:
            it["data"] = body
        return it

    def walk(self, limit: int = 100000):
        """-> list of (offset, stored_size, compressed) for every item after the header, in order."""
        buf = self.stream if self.solid else self.raw
        out, p = [], self.base
        while p + 4 <= len(buf) and len(out) < limit:
            n = struct.unpack_from("<I", buf, p)[0]
            comp = bool(n & 0x80000000) and not self.solid
            size = n & 0x7FFFFFFF if comp else n
            if p + 4 + size > len(buf):
                out.append((p - self.base, size, comp, False))
                break
            out.append((p - self.base, size, comp, True))
            p += 4 + size
        return out, p


def _blocks(h: bytes, bs: int):
    """Block table with 32-bit (bs=8) or 64-bit (bs=12, amd64 targets: pointer-sized offsets) entries, or None."""
    if len(h) < 4 + bs * 8:
        return None
    out = []
    for i in range(8):
        if bs == 8:
            off, num = struct.unpack_from("<iI", h, 4 + 8 * i)
        else:
            off, num = struct.unpack_from("<qI", h, 4 + 12 * i)
        if off < 0 or off > len(h) or num > 1 << 24:
            return None
        out.append((off, num))
    return out


def block_size(h: bytes) -> int:
    """8 or 12: the layout whose first block starts right after the full common header (300 / 332 bytes); else
    the first layout that is merely sane; 0 when neither is."""
    sane = []
    for bs in (8, 12):
        b = _blocks(h, bs)
        if b is None:
            continue
        first = min([o for i, (o, _n) in enumerate(b) if i != 7 and o > 0] or [len(h)])
        if first == 4 + bs * 8 + 58 * 4:
            return bs
        sane.append(bs)
    return sane[0] if sane else 0


def _sane_header(h: bytes) -> bool:
    return block_size(h) != 0


# ----------------------------------------------------------------------------------------------- strings

class _Strings:
    def __init__(self, blob: bytes, unicode: bool):
        self.b, self.u = blob, unicode
        self.codes = "nsis3"
        # a code is followed by a CODE_SHORT value (both bytes have bit 7 set for variables / language strings):
        # count such patterns for each code family and take the more frequent one
        import re
        if unicode:
            n3 = len(re.findall(rb"(?s)[\x01\x03]\x00[\x80-\xff][\x80-\xff]", blob))
            np_ = len(re.findall(rb"(?s)[\x01\x03]\xe0[\x80-\xff][\x80-\xff]", blob))
            if np_ > n3:
                self.codes = "park"
        else:
            n3 = len(re.findall(rb"[\x01\x03][\x80-\xff][\x80-\xff]", blob))
            n2 = len(re.findall(rb"[\xfd\xff][\x80-\xff][\x80-\xff]", blob))
            if n2 > n3:
                self.codes = "nsis2"
        self.cp = "cp1252"
        self.lang_name = None  # callable id -> text

    def raw(self, off: int, cp=None) -> list:
        """-> list of tokens: str (text) or ("var", n) / ("shell", b0, b1) / ("lang", n)."""
        toks, txt = [], []
        if self.u:
            p = off * 2
            b = self.b
            while p + 2 <= len(b):
                c = b[p] | b[p + 1] << 8
                p += 2
                if c == 0:
                    break
                code = None
                if self.codes == "park" and 0xE000 <= c <= 0xE003:
                    code = {0xE000: 4, 0xE001: 3, 0xE002: 2, 0xE003: 1}[c]
                elif self.codes != "park" and 1 <= c <= 4:
                    code = c
                if code is None:
                    txt.append(chr(c))
                    continue
                if p + 2 > len(b):
                    break
                b0, b1 = b[p], b[p + 1]
                p += 2
                if code == 4:
                    txt.append(chr(b0 | b1 << 8))
                    continue
                if txt:
                    toks.append(self._fix("".join(txt)))
                    txt = []
                toks.append(self._tok(code, b0, b1))
            if txt:
                toks.append(self._fix("".join(txt)))
            return toks
        b, p = self.b, off
        cp = cp or self.cp
        seg = bytearray()
        lo, hi = (1, 4) if self.codes == "nsis3" else (252, 255)
        while p < len(b):
            c = b[p]
            p += 1
            if c == 0:
                break
            if lo <= c <= hi:
                code = c if self.codes == "nsis3" else {252: 4, 253: 3, 254: 2, 255: 1}[c]
                if code == 4:
                    if p < len(b):
                        seg.append(b[p])
                        p += 1
                    continue
                if p + 2 > len(b):
                    break
                b0, b1 = b[p], b[p + 1]
                p += 2
                if seg:
                    toks.append(seg.decode(cp, "replace"))
                    seg = bytearray()
                toks.append(self._tok(code, b0, b1))
                continue
            seg.append(c)
        if seg:
            toks.append(seg.decode(cp, "replace"))
        return toks

    @staticmethod
    def _fix(s):
        return s

    def literal(self, off: int, cp=None) -> str:
        """String read without special-code processing (license data: SF_* format char + file text)."""
        if self.u:
            b = self.b[off * 2:]
            n = next((i for i in range(0, len(b) - 1, 2) if b[i] == 0 and b[i + 1] == 0), len(b) & ~1)
            return b[:n].decode("utf-16-le", "replace")
        b = self.b[off:]
        n = b.find(b"\0")
        return b[:n if n >= 0 else len(b)].decode(cp or self.cp, "replace")

    @staticmethod
    def _tok(code, b0, b1):
        v = ((b1 & 0x7F) << 7) | (b0 & 0x7F)
        if code == 3:
            return ("var", v)
        if code == 1:
            return ("lang", v)
        return ("shell", b0, b1)

    def plain(self, off: int) -> str:
        """String with codes rendered NSIS-script style but no escaping (for paths / names)."""
        return "".join(t if isinstance(t, str) else self.render_tok(t) for t in self.raw(off))

    def render_tok(self, t) -> str:
        if t[0] == "var":
            return var_name(t[1])
        if t[0] == "lang":
            return f"$({lang_name(t[1])})"
        b0, b1 = t[1], t[2]
        if b0 & 0x80:
            name = self.plain(b0 & 0x3F)
            base = {"ProgramFilesDir": "$PROGRAMFILES", "CommonFilesDir": "$COMMONFILES"}.get(name, f"$(reg:{name})")
            return base + ("64" if b0 & 0x40 and base[1] != "(" else "")
        if b0 == 0x1A and b1 == 0x1A:
            return "$QUICKLAUNCH"
        n = CSIDL.get(b0)
        return f"${n}" if n else f"$CSIDL_0x{b0:02X}"


def var_name(i: int) -> str:
    return VARS[i] if 0 <= i < len(VARS) else f"$_{i - len(VARS)}_"


def lang_name(i: int) -> str:
    return LANG_NAMES[i] if 0 <= i < len(LANG_NAMES) else f"LSTR_{i}"


def _esc(s: str) -> str:
    return s.replace("\r", "$\\r").replace("\n", "$\\n").replace("\t", "$\\t").replace('"', '$\\"')


# ----------------------------------------------------------------------------------------------- header

def _filetime(lo, hi):
    if lo == 0xFFFFFFFF and hi == 0xFFFFFFFF or (lo == 0 and hi == 0):
        return None
    try:
        import datetime
        v = (hi << 32 | lo) / 10_000_000 - 11644473600
        return datetime.datetime.fromtimestamp(v, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def decode_header(h: bytes, rep) -> dict:
    """Header block -> dict with raw structures (strings resolved later)."""
    out = {"flags": struct.unpack_from("<I", h)[0]}
    out["flags_decoded"] = _flags(out["flags"], CH_FLAGS)
    bs = block_size(h) or 8
    out["pointer_size"] = 4 if bs == 8 else 8
    blocks = {}
    for name, (off, num) in zip(BLOCKS, _blocks(h, bs) or [(0, 0)] * 8):
        blocks[name] = {"offset": off, "num": num}
    out["blocks"] = blocks
    first = min([b["offset"] for k, b in blocks.items() if k != "data" and b["offset"] > 0] or [len(h)])
    out["common_header_size"] = first
    full = 4 + bs * 8 + 58 * 4
    if first >= full:
        f = list(struct.unpack_from("<58i", h, 4 + bs * 8))
        out.update({"install_reg_rootkey": f[0] & 0xFFFFFFFF, "install_reg_key_ptr": f[1], "install_reg_value_ptr": f[2],
                    "bg_color1": f[3], "bg_color2": f[4], "bg_textcolor": f[5], "lb_bg": f[6], "lb_fg": f[7],
                    "langtable_size": f[8], "license_bg": f[9], "callbacks": dict(zip(CALLBACKS, f[10:20])),
                    "install_types_ptr": f[20:53], "install_directory_ptr": f[53], "install_directory_auto_append": f[54],
                    "str_uninstchild": f[55], "str_uninstcmd": f[56], "str_wininit": f[57]})
        if first > full:
            rep.warn(f"NSIS common header is {first} bytes (expected {full} for NSIS 3); fields after byte {full} kept raw")
    else:
        rep.warn(f"NSIS common header is {first} bytes (not the {full}-byte NSIS 3 layout); header fields kept raw")
    return out


# ----------------------------------------------------------------------------------------------- script

class _Script:
    def __init__(self, ent, S: _Strings, ui):
        self.ent, self.S, self.ui = ent, S, ui
        self.labels = set()
        self.funcs = {}
        self.regbin = {}

    def s(self, v) -> str:
        if v < 0:
            return f'"$({lang_name(-(v + 1))})"'
        t = self.S.plain(v) if v < len(self.S.b) // (2 if self.S.u else 1) else f"<bad string {v}>"
        return f'"{_esc(t)}"'

    def p(self, v) -> str:  # plain string value
        return self.S.plain(v) if v >= 0 else f"$({lang_name(-(v + 1))})"

    def j(self, v) -> str:
        if v == 0:
            return "0"
        if v < 0:
            return var_name(-(v + 1))
        return f"label_{v - 1}"

    def v(self, i) -> str:
        return var_name(i)

    @staticmethod
    def root(r) -> str:
        r &= 0xFFFFFFFF
        view = {0x40000000: "32", 0x20000000: "64", 0x60000000: "ANY"}.get(r & 0x60000000, "")
        return ROOTS.get(r & ~0x60000000, f"0x{r:08X}") + view

    def line(self, i) -> str:
        e = self.ent[i]
        op, a = e[0], e[1:]
        s, j, v, P = self.s, self.j, self.v, self.p
        try:
            if op == 1:
                return "Return"
            if op == 2:
                return f"Goto {j(a[0])}" if a[0] else "Nop"
            if op == 3:
                return f"Abort {s(a[0])}" if a[0] else "Abort"
            if op == 4:
                return "Quit"
            if op == 5:
                if a[1]:
                    return f"Call :{j(a[0])}"
                return f"Call {self.funcs.get(a[0] - 1, j(a[0]))}" if a[0] > 0 else f"Call {v(-(a[0] + 1))}"
            if op == 6:
                return f"DetailPrint {s(a[0])}" if a[0] or not a[1] else f"SetDetailsPrint 0x{a[1]:X}"
            if op == 7:
                return f"Sleep {s(a[0])}"
            if op == 8:
                return "BringToFront"
            if op == 9:
                return f"SetDetailsView {a[0]} {a[1]}"
            if op == 10:
                return f"SetFileAttributes {s(a[0])} 0x{a[1]:X}"
            if op == 11:
                return f"SetOutPath {s(a[0])}" if a[1] else f"CreateDirectory {s(a[0])}"
            if op == 12:
                return f"IfFileExists {s(a[0])} {j(a[1])} {j(a[2])}"
            if op == 13:
                fl = EXEC_FLAGS[a[0]] if 0 <= a[0] < len(EXEC_FLAGS) else a[0]
                if fl == "exec_error":
                    return "ClearErrors" if self.p(a[1]) == "0" else "SetErrors"
                if fl == "all_user_var":
                    return f"SetShellVarContext {'all' if self.p(a[1]) == '1' else 'current'}"
                return f"SetFlag {fl} {'(last used)' if a[2] else s(a[1])}"
            if op == 14:
                fl = EXEC_FLAGS[a[2]] if 0 <= a[2] < len(EXEC_FLAGS) else a[2]
                return f"IfFlag {fl} {j(a[0])} {j(a[1])} mask=0x{a[3] & 0xFFFFFFFF:X}"
            if op == 15:
                fl = EXEC_FLAGS[a[1]] if 0 <= a[1] < len(EXEC_FLAGS) else a[1]
                return f"GetFlag {v(a[0])} {fl}"
            if op == 16:
                return f"Rename{' /REBOOTOK' if a[2] else ''} {s(a[0])} {s(a[1])}"
            if op == 17:
                return f"GetFullPathName{' /SHORT' if not a[2] else ''} {v(a[1])} {s(a[0])}"
            if op == 18:
                return f"SearchPath {v(a[0])} {s(a[1])}"
            if op == 19:
                return f"GetTempFileName {v(a[0])} {s(a[1])}"
            if op == 20:
                t = _filetime(a[3] & 0xFFFFFFFF, a[4] & 0xFFFFFFFF)
                return (f"File {s(a[1])}  ; data @{a[2]}, overwrite {OVERWRITE.get(a[0] & 7, a[0] & 7)}"
                        + (f", time {t}" if t else ""))
            if op == 21:
                return f"Delete{' /REBOOTOK' if a[1] & 4 else ''} {s(a[0])}"
            if op == 22:
                r = f"MessageBox 0x{a[0] & 0xFFFFFFFF:X} {s(a[1])}"
                if a[2]:
                    r += f" {MB_RET.get(a[2], a[2])} {j(a[3])}"
                if a[4]:
                    r += f" {MB_RET.get(a[4], a[4])} {j(a[5])}"
                return r
            if op == 23:
                return f"RMDir{' /r' if a[1] & 2 else ''}{' /REBOOTOK' if a[1] & 4 else ''} {s(a[0])}"
            if op == 24:
                return f"StrLen {v(a[0])} {s(a[1])}"
            if op == 25:
                r = f"StrCpy {v(a[0])} {s(a[1])}"
                if a[2] or a[3]:
                    r += f" {s(a[2])}" + (f" {s(a[3])}" if a[3] else "")
                return r
            if op == 26:
                return f"StrCmp{'S' if a[4] else ''} {s(a[0])} {s(a[1])} {j(a[2])} {j(a[3])}"
            if op == 27:
                return f"{'ReadEnvStr' if a[2] else 'ExpandEnvStrings'} {v(a[0])} {s(a[1])}"
            if op == 28:
                return f"IntCmp{'U' if a[5] & 1 else ''}{'64' if a[5] & 0x8000 else ''} {s(a[0])} {s(a[1])} {j(a[2])} {j(a[3])} {j(a[4])}"
            if op == 29:
                o = INTOPS[a[3]] if 0 <= a[3] < len(INTOPS) else a[3]
                return f"IntOp {v(a[0])} {s(a[1])} {o}" + ("" if o == "~" else f" {s(a[2])}")
            if op == 30:
                return f"IntFmt {v(a[0])} {s(a[1])} {s(a[2])}"
            if op == 31:
                if a[2]:
                    return f"Exch {a[2]}" if a[2] != 1 else "Exch"
                return f"Pop {v(a[0])}" if a[1] else f"Push {s(a[0])}"
            if op == 32:
                return f"FindWindow {v(a[0])} {s(a[1])} {s(a[2])} {s(a[3])} {s(a[4])}"
            if op == 33:
                return f"SendMessage {s(a[1])} {s(a[2])} {s(a[3])} {s(a[4])} {v(a[0]) if a[0] >= 0 else ''} flags=0x{a[5]:X}"
            if op == 34:
                return f"IsWindow {s(a[0])} {j(a[1])} {j(a[2])}"
            if op == 35:
                return f"GetDlgItem {v(a[0])} {s(a[1])} {s(a[2])}"
            if op == 36:
                return f"SetCtlColors {s(a[0])} colors@{a[1]}"
            if op == 37:
                return f"LoadAndSetImage ctrl={s(a[0])} type={a[1]} lr=0x{a[2]:X} image={s(a[3])}" + (f" {v(a[4])}" if a[4] >= 0 else "")
            if op == 38:
                return f"CreateFont {v(a[0])} {s(a[1])} {s(a[2])} {s(a[3])} 0x{a[4]:X}"
            if op == 39:
                return f"ShowWindow {s(a[0])} {s(a[1])}" + (" ; HideWindow" if a[2] else "") + (" ; EnableWindow" if a[3] else "")
            if op == 40:
                return f"ExecShell {s(a[0])} {s(a[1])} {s(a[2])} SW={a[3]} mask=0x{a[4]:X}"
            if op == 41:
                return f"{'ExecWait' if a[2] else 'Exec'} {s(a[0])}" + (f" {v(a[1])}" if a[2] and a[1] >= 0 else "")
            if op == 42:
                return f"GetFileTime {s(a[2])} {v(a[0])} {v(a[1])}"
            if op == 43:
                return f"GetDLLVersion{' /ProductVersion' if a[3] == 2 else ''} {s(a[2])} {v(a[0])} {v(a[1])}"
            if op == 44:
                dll, fn = P(a[0]), P(a[1])
                if dll.startswith("$PLUGINSDIR\\") and not a[2]:
                    return f"{dll[12:].rsplit('.', 1)[0]}::{fn}"
                if a[2]:
                    return f"RegDLL {s(a[0])} {s(a[1])}"
                return f"CallInstDLL {s(a[0])} {s(a[1])}"
            if op == 45:
                pk = a[4] & 0xFFFFFFFF
                return (f"CreateShortCut {s(a[0])} {s(a[1])} {s(a[2])} {s(a[3])} {pk & 0xFFF}"
                        f" SW={(pk >> 12) & 7} hotkey=0x{pk >> 16:X}" + (" /NoWorkingDir" if pk & 0x8000 else "")
                        + (f" {s(a[5])}" if a[5] else ""))
            if op == 46:
                return f"CopyFiles {s(a[0])} {s(a[1])} flags=0x{a[2]:X}"
            if op == 47:
                return "Reboot"
            if op == 48:
                if not a[1]:
                    return f"DeleteINISec {s(a[3])} {s(a[0])}"
                if not a[2]:
                    return f"DeleteINIStr {s(a[3])} {s(a[0])} {s(a[1])}"
                return f"WriteINIStr {s(a[3])} {s(a[0])} {s(a[1])} {s(a[2])}"
            if op == 49:
                return f"ReadINIStr {v(a[0])} {s(a[3])} {s(a[1])} {s(a[2])}"
            if op == 50:
                if a[4] & 1:
                    fl = {1: " /ifnosubkeys", 2: " /ifnovalues", 3: " /ifempty"}.get((a[4] >> 1) & 3, "")
                    return f"DeleteRegKey{fl} {self.root(a[1])} {s(a[2])}"
                return f"DeleteRegValue {self.root(a[1])} {s(a[2])} {s(a[3])}"
            if op == 51:
                t, rt = a[4], a[5]
                if t == 1:
                    return f"{'WriteRegStr' if rt == 1 else 'WriteRegExpandStr'} {self.root(a[0])} {s(a[1])} {s(a[2])} {s(a[3])}"
                if t == 4:
                    return f"WriteRegDWORD {self.root(a[0])} {s(a[1])} {s(a[2])} {s(a[3])}"
                if t == 3:
                    kind = {0: "WriteRegNone", 7: "WriteRegMultiStr"}.get(rt, "WriteRegBin")
                    hx = self.regbin.get(a[3])
                    return f"{kind} {self.root(a[0])} {s(a[1])} {s(a[2])} " + (hx if hx is not None else f"data@{a[3]}")
                return f"WriteReg type={t} {self.root(a[0])} {s(a[1])} {s(a[2])} {s(a[3])}"
            if op == 52:
                return f"{'ReadRegDWORD' if a[4] == 1 else 'ReadRegStr'} {v(a[0])} {self.root(a[1])} {s(a[2])} {s(a[3])}"
            if op == 53:
                return f"{'EnumRegKey' if a[4] else 'EnumRegValue'} {v(a[0])} {self.root(a[1])} {s(a[2])} {s(a[3])}"
            if op == 54:
                return f"FileClose {v(a[0])}"
            if op == 55:
                mode = {0x80000000: "r", 0x40000000: "w", 0xC0000000: "a"}.get(a[1] & 0xFFFFFFFF, f"access=0x{a[1] & 0xFFFFFFFF:X}")
                return f"FileOpen {v(a[0])} {s(a[3])} {mode}"
            if op == 56:
                return f"{'FileWriteByte' if a[2] else 'FileWrite'} {v(a[0])} {s(a[1])}"
            if op == 57:
                return f"{'FileReadByte' if a[3] else 'FileRead'} {v(a[0])} {v(a[1])} {s(a[2])}"
            if op == 58:
                mode = {0: "SET", 1: "CUR", 2: "END"}.get(a[3], a[3])
                return f"FileSeek {v(a[0])} {s(a[2])} {mode}" + (f" {v(a[1])}" if a[1] >= 0 else "")
            if op == 59:
                return f"FindClose {v(a[0])}"
            if op == 60:
                return f"FindNext {v(a[1])} {v(a[0])}"
            if op == 61:
                return f"FindFirst {v(a[1])} {v(a[0])} {s(a[2])}"
            if op == 62:
                return f"WriteUninstaller {s(a[0])}  ; data @{a[1]}, icon patch {a[2]} bytes"
            if op == 63:
                fld = {0: "Text", 1: "InstTypes", 2: "Flags", 5: "Size"}
                if a[2] >= 0:
                    return f"SectionGet{fld.get(a[2], f'Field{a[2]}')} {s(a[0])} {v(a[1])}"
                f = -a[2] - 1
                return f"SectionSet{fld.get(f, f'Field{f}')} {s(a[0])} {s(a[4]) if f == 0 else s(a[1])}"
            if op == 64:
                return f"InstTypeSetText {s(a[0])} {s(a[1])}" if a[2] else f"InstTypeGetText {s(a[0])} {v(a[1])}"
            if op == 65:
                return f"GetOSInfo op={a[0]} {' '.join(str(x) for x in a[1:])}"
            if op == 67:
                return f"LockWindow {'off' if a[0] else 'on'}"
            if op == 68:
                return f"{'FileWriteWord' if a[2] else 'FileWriteUTF16LE'}{' /BOM' if a[3] else ''} {v(a[0])} {s(a[1])}"
            if op == 69:
                return f"{'FileReadWord' if a[3] else 'FileReadUTF16LE'} {v(a[0])} {v(a[1])} {s(a[2])}"
        except (IndexError, KeyError):
            pass
        return f"{OPS[op] if 0 <= op < len(OPS) else 'opcode_' + str(op)} " + " ".join(str(x) for x in a)


JUMPS = {2: (0,), 12: (1, 2), 14: (0, 1), 22: (3, 5), 26: (2, 3), 28: (2, 3, 4), 34: (1, 2)}


def build_script(ent, S, sections, callbacks, pages, ui_names, regbin=None):
    """-> (script lines, functions dict entry->name, labels)."""
    sc = _Script(ent, S, ui_names)
    sc.regbin = regbin or {}
    n = len(ent)
    labels = set()
    starts = {}
    for i, e in enumerate(ent):
        for k in JUMPS.get(e[0], ()):
            if e[1 + k] > 0:
                labels.add(e[1 + k] - 1)
        if e[0] == 5 and e[1] > 0:
            if e[2]:
                labels.add(e[1] - 1)
            else:
                starts.setdefault(e[1] - 1, f"func_{e[1] - 1}")
    for name, a in callbacks.items():
        if 0 <= a < n:
            starts[a] = name
    for pg in pages:
        for k in ("prefunc", "showfunc", "leavefunc"):
            a = pg.get(k, -1)
            if 0 <= a < n:
                starts.setdefault(a, f"func_{a}")
    sec_at = {}
    for si, s in enumerate(sections):
        if 0 <= s["code"] < n:
            sec_at.setdefault(s["code"], []).append((si, s))
    sc.funcs = dict(starts)
    lines = []
    i = 0
    in_block = None
    while i < n:
        if i in sec_at and in_block is None:
            for si, s in sec_at[i]:
                lines.append(f'Section "{_esc(s["name_text"])}" ; section {si}, entries {s["code"]}..{s["code"] + s["code_size"] - 1}')
            stop = i + max(s["code_size"] for _, s in sec_at[i])
            if stop < n and ent[stop][0] == 1 and stop not in starts and stop not in sec_at:
                stop += 1  # the Return makensis appends after the section body
            in_block = ("section", stop)
        elif i in starts and in_block is None:
            lines.append(f"Function {starts[i]}")
            in_block = ("function", None)
        elif in_block is None:
            lines.append("; --- code outside any section / known function")
            in_block = ("orphan", None)
        if i in labels:
            lines.append(f"  label_{i}:")
        lines.append(f"  {sc.line(i)}  ; #{i}")
        op = ent[i][0]
        i += 1
        if in_block[0] == "section" and i >= in_block[1]:
            lines.append("SectionEnd")
            in_block = None
        elif in_block[0] in ("function", "orphan") and (op == 1 or i in sec_at or (i in starts and in_block[0] == "orphan")):
            lines.append("FunctionEnd" if in_block[0] == "function" else "; --- end")
            in_block = None
    if in_block is not None:
        lines.append({"section": "SectionEnd", "function": "FunctionEnd"}.get(in_block[0], "; --- end"))
    return lines, starts, labels, sc


# ----------------------------------------------------------------------------------------------- main

def decode(data: bytes, fh_off: int, path: str, opts, rep, cov=None, base: int = 0):
    """Decode the NSIS data block whose firstheader is at ``fh_off``; children (files, uninstaller, unreferenced
    items) are appended to rep.children. ``base``: offset of the installer exe inside ``data`` (CRC range start).
    Returns (info dict, end offset)."""
    from .containers import convert_child
    fh = parse_firstheader(data, fh_off)
    tot = fh["length_of_all_following_data"]
    end = fh_off + tot
    info = {"firstheader": fh}
    if end > len(data):
        rep.warn(f"NSIS data block truncated: {len(data) - fh_off} of {tot} bytes present")
        end = len(data)
    no_crc = bool(fh["flags"] & 4) and not fh["flags"] & 8
    data_end = end if no_crc else end - 4
    if not no_crc and fh_off + tot <= len(data):
        stored = struct.unpack_from("<I", data, end - 4)[0]
        calc = zlib.crc32(data[base + 512:end - 4]) if end - 4 > base + 512 else None
        info["crc32"] = {"stored": f"{stored:08X}", "computed": f"{calc:08X}" if calc is not None else None,
                         "range": [base + 512, end - 4], "ok": calc == stored}
        if calc != stored:
            rep.warn(f"NSIS CRC32 mismatch (stored {stored:08X}, computed {calc:08X} over bytes {base + 512}..{end - 4})")
        if cov:
            cov.mark(end - 4, 4, "NSIS CRC32")
    if cov:
        cov.mark(fh_off, 28, "NSIS firstheader")
        cov.mark(fh_off + 28, max(0, data_end - fh_off - 28), "NSIS data block (decoded)")
    raw = data[fh_off + 28:data_end]
    D = _Data(raw, fh["header_size"], rep)
    info["compression"] = {"method": D.method, "solid": D.solid, "x86_filter": D.bcj,
                           "compressed_size": len(raw)}
    if D.solid:
        info["compression"]["solid_stream_size"] = len(D.stream)
    if D.method == "lzma":
        p = raw[(4 if not D.solid else 0) + (1 if raw[(4 if not D.solid else 0)] in (0, 1) else 0):][:5]
        info["compression"]["lzma_dict_size"] = struct.unpack_from("<I", p, 1)[0]
    if not D.complete:
        rep.warn("NSIS solid stream ended early or was cut by the budget; items past that point are missing")
    h = D.header
    H = decode_header(h, rep)
    B = H["blocks"]
    # section size -> character width
    sec_size = None
    if B["sections"]["num"]:
        sec_size = (B["entries"]["offset"] - B["sections"]["offset"]) // B["sections"]["num"]
    sb = h[B["strings"]["offset"]:B["langtables"]["offset"]] if B["langtables"]["offset"] >= B["strings"]["offset"] else h[B["strings"]["offset"]:]
    if sec_size in (24 + 2048, 24 + 1024):
        uni = sec_size == 24 + 2048
    else:
        odd = sb[1::2]
        uni = len(sb) >= 4 and sb[:2] == b"\0\0" and odd.count(0) > 0.6 * max(1, len(odd))
    S = _Strings(sb, uni)
    nchar = len(sb) // (2 if uni else 1)
    is_un = bool(fh["flags"] & 1)
    info["installer_kind"] = "uninstaller" if is_un else "installer"
    info["character_set"] = "Unicode (UTF-16LE)" if uni else "ANSI"
    info["string_codes"] = {"nsis3": "NSIS 3 (1..4)", "nsis2": "NSIS 2 ANSI (252..255)", "park": "NSIS 2 Unicode fork (0xE000..)"}[S.codes]
    info["version_guess"] = ("NSIS 3" if S.codes == "nsis3" else "NSIS 2") + (" Unicode" if uni else " ANSI")
    # language tables
    langs = []
    lts = H.get("langtable_size") or 0
    lt_off = B["langtables"]["offset"]
    if lts >= 10:
        for k in range(B["langtables"]["num"]):
            o = lt_off + k * lts
            if o + lts > len(h):
                rep.warn(f"NSIS language table {k} runs past the header")
                break
            lid, dlg, rtl = struct.unpack_from("<Hii", h, o)
            ptrs = list(struct.unpack_from(f"<{(lts - 10) // 4}i", h, o + 10))
            langs.append({"lang_id": lid, "dialog_offset": dlg, "rtl": rtl, "ptrs": ptrs})
    if langs and not uni:
        S.cp = LANG_CP.get(langs[0]["lang_id"], "cp1252")

    def sp(v):
        if v is None:
            return None
        if v < 0:
            return f"$({lang_name(-(v + 1))})"
        return S.plain(v) if v < nchar else None
    # header fields
    if "callbacks" in H:
        cbn = UN_CALLBACKS if is_un else CALLBACKS
        H["callbacks"] = {cbn[k]: a for k, (_, a) in enumerate(H["callbacks"].items()) if a >= 0}
        H["install_directory"] = sp(H["install_directory_ptr"]) if H["install_directory_ptr"] else None
        H["install_dir_reg"] = ({"root": _Script.root(H["install_reg_rootkey"]), "key": sp(H["install_reg_key_ptr"]),
                                 "value": sp(H["install_reg_value_ptr"])} if H["install_reg_key_ptr"] else None)
        H["install_types"] = [{"index": k, "name": sp(p)} for k, p in enumerate(H["install_types_ptr"][:32]) if p]
        H["custom_install_type"] = sp(H["install_types_ptr"][32]) if H["install_types_ptr"][32] else None
        for k in ("str_uninstchild", "str_uninstcmd", "str_wininit"):
            H[k + "_text"] = sp(H[k]) if H[k] else None
    # pages
    pages = []
    po = B["pages"]["offset"]
    for k in range(B["pages"]["num"]):
        if po + 64 * (k + 1) > len(h):
            break
        f = struct.unpack_from("<16i", h, po + 64 * k)
        pg = {"index": k, "dialog_id": f[0], "type": PAGE_TYPES.get(f[1], f[1]), "prefunc": f[2], "showfunc": f[3],
              "leavefunc": f[4], "flags": f[5], "flags_decoded": _flags(f[5], PF_FLAGS)}
        for nm, val in zip(("caption", "back", "next", "clicknext", "cancel"), f[6:11]):
            if val:
                pg[nm] = sp(val)
        pg["parms"] = list(f[11:16])
        pg["parms_text"] = [sp(x) if x and (x < 0 or x < nchar) else None for x in f[11:16]]
        pages.append(pg)
    # sections
    sections = []
    so = B["sections"]["offset"]
    for k in range(B["sections"]["num"]):
        o = so + k * (sec_size or 0)
        if not sec_size or o + 24 > len(h):
            break
        np, it, fl, code, csz, kb = struct.unpack_from("<6i", h, o)
        nm = h[o + 24:o + sec_size]
        name_buf = (nm.decode("utf-16-le", "replace") if uni else nm.decode(S.cp, "replace")).split("\0", 1)[0]
        sections.append({"index": k, "name_ptr": np, "name_text": sp(np) if np else "", "name_buffer": name_buf,
                         "install_types": [b for b in range(32) if it & (1 << b)], "flags": fl & 0xFFFFFFFF,
                         "flags_decoded": _flags(fl, SF_FLAGS), "code": code, "code_size": csz, "size_kb": kb})
    # entries
    eo, en = B["entries"]["offset"], B["entries"]["num"]
    en = min(en, max(0, (len(h) - eo) // 28))
    ent = [struct.unpack_from("<7i", h, eo + 28 * k) for k in range(en)]
    if en < B["entries"]["num"]:
        rep.warn(f"NSIS entries block truncated: {en} of {B['entries']['num']}")
    hi_op = max([e[0] for e in ent] or [0])
    if hi_op >= len(OPS):
        rep.warn(f"NSIS opcode {hi_op} is beyond the NSIS 3.x table (different NSIS build / logging build); "
                 "the listing may name instructions wrongly")
    regbin = {}
    for e in ent:
        if e[0] == 51 and e[5] == 3 and e[4] not in regbin:
            try:
                it = D.item(e[4], 1 << 16)
                regbin[e[4]] = it["data"].hex().upper() if len(it["data"]) <= 256 else it["data"][:256].hex().upper() + f"... ({len(it['data'])} bytes)"
            except (NsisError, zlib.error, lzma.LZMAError, ValueError):
                pass
    script, funcs, labels, SC = build_script(ent, S, sections, H.get("callbacks", {}), pages, None, regbin)
    # walk entries for files / outdir / uninstaller / binary registry data
    sec_of = {}
    for s in sections:
        for k in range(max(0, s["code"]), min(en, s["code"] + max(0, s["code_size"]))):
            sec_of.setdefault(k, s["index"])
    outdir = "$INSTDIR"
    _outdir_var = "$_OUTDIR"
    files, refs, uninst = [], {}, []
    for k, e in enumerate(ent):
        op, a = e[0], e[1:]
        if op == 11 and a[1]:
            outdir = sp(a[0]) or outdir
            if outdir.startswith("$_OUTDIR"):  # File /r: SetOutPath "$_OUTDIR\sub" after StrCpy $_OUTDIR $OUTDIR
                outdir = _outdir_var + outdir[8:]
        elif op == 25 and a[0] == 31 and not a[2] and not a[3]:
            _outdir_var = (sp(a[1]) or "").replace("$OUTDIR", outdir)
        elif op == 20:
            nm = sp(a[1]) or f"file_{a[2]}"
            full = nm if (":" in nm[:3] or nm.startswith(("$", "\\"))) else outdir.rstrip("\\") + "\\" + nm
            f = {"entry": k, "name": nm, "target_path": full, "data_offset": a[2],
                 "overwrite": OVERWRITE.get(a[0] & 7, a[0] & 7), "time": _filetime(a[3] & 0xFFFFFFFF, a[4] & 0xFFFFFFFF)}
            if k in sec_of:
                f["section"] = sec_of[k]
            files.append(f)
            refs.setdefault(a[2], []).append(f"File #{k}")
        elif op == 62:
            uninst.append({"entry": k, "target_path": sp(a[0]), "data_offset": a[1], "icon_patch_size": a[2]})
            refs.setdefault(a[1], []).append(f"WriteUninstaller #{k} (icon patch)")
        elif op == 51 and a[4] == 3:
            refs.setdefault(a[3], []).append(f"WriteRegBin #{k}")
    # data items
    items, walk_end = D.walk()
    by_off = {o: (sz, c, ok) for o, sz, c, ok in items}
    for u in uninst:  # the item after the icon patch is the uninstaller's data block
        if not u["icon_patch_size"]:  # no icon patch: the item is the finished uninstaller exe (!uninstfinalize)
            u["prebuilt"] = True
            refs[u["data_offset"]][-1] = f"WriteUninstaller #{u['entry']} (complete uninstaller)"
            continue
        nx = next((o for o, *_ in items if o > u["data_offset"]), None)
        if nx is not None:
            u["uninstaller_data_offset"] = nx
            refs.setdefault(nx, []).append(f"WriteUninstaller #{u['entry']} (uninstaller data)")
    # children: files
    done = {}
    for f in files:
        o = f["data_offset"]
        if o in done:
            f["child"], f["same_data_as_entry"] = done[o]
            first = next((g for g in files if g["entry"] == done[o][1]), {})
            for k in ("size", "stored_size", "compressed", "detected"):
                if k in first:
                    f[k] = first[k]
            continue
        try:
            it = D.item(o)
        except (NsisError, zlib.error, lzma.LZMAError, ValueError) as ex:
            rep.warn(f"NSIS file {f['target_path']!r}: data not decoded: {type(ex).__name__}: {ex}")
            continue
        f["size"] = len(it["data"])
        f["stored_size"], f["compressed"] = it["stored_size"], it["compressed"]
        if not it["complete"]:
            rep.warn(f"NSIS file {f['target_path']!r} is incomplete ({len(it['data'])} bytes decoded)")
        ch = convert_child(it["data"], f"{path}!/{f['target_path'].replace(chr(92), '/')}", opts)
        ch.source["nsis_target_path"] = f["target_path"]
        f["child"], f["detected"] = len(rep.children), ch.format_id
        done[o] = (f["child"], f["entry"])
        rep.children.append(ch)
    # uninstaller(s)
    for u in uninst:
        if u.get("prebuilt"):
            try:
                exe = D.item(u["data_offset"])["data"]
            except (NsisError, zlib.error, lzma.LZMAError, ValueError) as ex:
                rep.warn(f"NSIS uninstaller not read: {type(ex).__name__}: {ex}")
                continue
            u["size"] = len(exe)
            if u["data_offset"] in done:
                u["child"] = done[u["data_offset"]][0]
                continue
            ch = convert_child(exe, f"{path}!/{(u['target_path'] or 'uninstall.exe').replace(chr(92), '/')}", opts)
            ch.source["nsis_target_path"] = u["target_path"]
            ch.source["nsis_note"] = "complete uninstaller stored in the data block (no icon patch)"
            u["child"], u["detected"] = len(rep.children), ch.format_id
            done[u["data_offset"]] = (u["child"], u["entry"])
            rep.children.append(ch)
            continue
        if u.get("uninstaller_data_offset") is None or fh_off <= base:
            continue
        try:
            icon = D.item(u["data_offset"])["data"]
            udata = D.item(u["uninstaller_data_offset"])["data"]
            stub = bytearray(data[base:fh_off])
            q, patches = 0, 0
            while q < len(icon) and icon[q] != 0 and q + 8 <= len(icon):
                sz, of = struct.unpack_from("<II", icon, q)
                q += 8
                if of + sz <= len(stub):
                    stub[of:of + sz] = icon[q:q + sz]
                    patches += 1
                q += sz
            u["icon_patches"] = patches
            exe = bytes(stub) + udata
            u["size"] = len(exe)
            if u["data_offset"] in done:
                continue
            nm = (u["target_path"] or "uninstall.exe").replace("\\", "/")
            ch = convert_child(exe, f"{path}!/{nm}", opts)
            ch.source["nsis_target_path"] = u["target_path"]
            ch.source["nsis_note"] = "uninstaller rebuilt like exehead: installer stub + uninstaller icon patch + uninstaller data block"
            u["child"], u["detected"] = len(rep.children), ch.format_id
            done[u["data_offset"]] = (u["child"], u["entry"])
            rep.children.append(ch)
        except (NsisError, zlib.error, lzma.LZMAError, ValueError) as ex:
            rep.warn(f"NSIS uninstaller not rebuilt: {type(ex).__name__}: {ex}")
    # unreferenced items
    unref = []
    for o, sz, c, ok in items:
        if o in refs:
            continue
        rec = {"offset": o, "stored_size": sz, "compressed": c}
        try:
            it = D.item(o)
            rec["size"] = len(it["data"])
            ch = convert_child(it["data"], f"{path}!/$nsis_data/item_{o}", opts)
            rec["child"], rec["detected"] = len(rep.children), ch.format_id
            rep.children.append(ch)
        except (NsisError, zlib.error, lzma.LZMAError, ValueError) as ex:
            rec["error"] = f"{type(ex).__name__}: {ex}"
        unref.append(rec)
    if unref:
        rep.warn(f"{len(unref)} NSIS data item(s) not referenced by any File / WriteUninstaller / WriteRegBin instruction "
                 "(ReserveFile, plug-in or license data): converted as $nsis_data children")
    missing = [o for o in refs if o not in by_off]
    if missing:
        rep.warn(f"NSIS instructions reference {len(missing)} data offset(s) that are not item starts: {missing[:10]}")
    tail = (D.stream if D.solid else raw)[walk_end:]
    if tail:
        info["data_tail"] = Blob(tail, None, "bytes after the last data-block item" + (" (solid stream)" if D.solid else ""))
        rep.warn(f"{len(tail)} bytes after the last NSIS data item")
    # strings table: every string
    strings = []
    p = 0
    lic_ptrs = {L["ptrs"][-(pg["parms"][1] + 1)] for pg in pages if pg["type"] == "license" and pg["parms"][1] < 0
                for L in langs if -(pg["parms"][1] + 1) < len(L["ptrs"])}
    while p < nchar and len(strings) < 200000:
        if p in lic_ptrs:
            lit = S.literal(p)
            strings.append({"offset": p, "text": lit[1:], "license_data": True})
            if uni:
                p += len(lit.encode("utf-16-le")) // 2 + 1
            else:
                q = sb.find(b"\0", p)
                p = (q if q >= 0 else nchar) + 1
            continue
        txt = S.plain(p)
        strings.append({"offset": p, "text": txt})
        if uni:
            q = p
            while q < nchar and (sb[2 * q] | sb[2 * q + 1] << 8) != 0:
                c = sb[2 * q] | sb[2 * q + 1] << 8
                q += 2 if (S.codes != "park" and 1 <= c <= 4) or (S.codes == "park" and 0xE000 <= c <= 0xE003) else 1
            p = q + 1
        else:
            q = p
            lo, hi = (1, 4) if S.codes == "nsis3" else (252, 255)
            while q < nchar and sb[q] != 0:
                q += 3 if lo <= sb[q] <= hi and not (S.codes == "nsis3" and sb[q] == 4) else (2 if sb[q] in (4, 252) else 1)
            p = q + 1
    # language strings (license data: first char = SF_TEXT 1 / SF_RTF 2 | SF_UNICODE 0x10, rest = file text, no codes)
    lic_ids = {-(p["parms"][1] + 1) for p in pages if p["type"] == "license" and p["parms"][1] < 0}
    for L in langs:
        cp = LANG_CP.get(L["lang_id"], "cp1252") if not uni else None
        out = []
        for i, ptr in enumerate(L["ptrs"]):
            if 0 <= ptr < nchar:
                if i in lic_ids:
                    lit = S.literal(ptr, cp)
                    fmt = ord(lit[0]) if lit else 0
                    out.append({"id": i, "name": lang_name(i), "text": lit[1:], "license_data": True,
                                "license_format": ("rtf" if fmt & 2 else "text") + (" (unicode)" if fmt & 0x10 else "")})
                    continue
                txt = "".join(t if isinstance(t, str) else S.render_tok(t) for t in S.raw(ptr, cp))
                out.append({"id": i, "name": lang_name(i), "text": txt})
        L["strings"] = out
        L["codepage"] = cp
    # ctlcolors / bgfont blocks
    extra = {}
    cc = B["ctlcolors"]
    if cc["num"]:
        lst = []
        ccs = 24 if H["pointer_size"] == 4 else 28
        for k in range(cc["num"]):
            o = cc["offset"] + ccs * k
            if o + ccs <= len(h):
                if ccs == 24:
                    t, bk, ls, bkb, mode, fl = struct.unpack_from("<6I", h, o)
                else:
                    t, bk, bkb, ls, mode, fl = struct.unpack_from("<IIQIII", h, o)
                lst.append({"offset": o - cc["offset"], "text": f"{t:06X}", "bkc": f"{bk:06X}", "lbStyle": ls, "bkb": bkb,
                            "bkmode": mode, "flags": fl})
        extra["ctlcolors"] = lst
    bf = B["bgfont"]
    if bf["offset"] and bf["offset"] + 28 <= len(h):
        lf = struct.unpack_from("<5i8B", h, bf["offset"])
        face = h[bf["offset"] + 28:bf["offset"] + 28 + (64 if uni else 32)]
        extra["bgfont"] = {"height": lf[0], "width": lf[1], "weight": lf[4], "italic": lf[5], "charset": lf[8],
                           "face": (face.decode("utf-16-le", "replace") if uni else face.decode("latin-1")).split("\0")[0]}
    # coverage of the header block
    spans = [(0, H["common_header_size"]), (po, 64 * len(pages)), (so, (sec_size or 0) * len(sections)), (eo, 28 * en),
             (B["strings"]["offset"], len(sb)), (lt_off, lts * len(langs)), (cc["offset"], (24 if H["pointer_size"] == 4 else 28) * cc["num"])]
    if "bgfont" in extra:
        spans.append((bf["offset"], 28 + (64 if uni else 32)))
    cover = bytearray(len(h))
    for o, n in spans:
        if o >= 0 and n > 0:
            cover[o:o + n] = b"\1" * len(cover[o:o + n])
    gaps, k = [], 0
    while k < len(h):
        if not cover[k]:
            j = k
            while j < len(h) and not cover[j]:
                j += 1
            gaps.append(Blob(h[k:j], k, "NSIS header bytes outside every known block"))
            k = j
        else:
            k += 1
    if gaps:
        info["header_unparsed"] = gaps
    clean_pages = pages
    info.update({
        "header": {k: v for k, v in H.items() if k not in ("install_types_ptr",)},
        "pages": clean_pages, "sections": sections, "entry_count": en,
        "script": script, "files": files, "uninstallers": uninst, "data_items": [
            {"offset": o, "stored_size": sz, "compressed": c, "complete": ok, "referenced_by": refs.get(o, [])} for o, sz, c, ok in items],
        "unreferenced_items": unref, "strings": strings, "language_tables": [
            {k: v for k, v in L.items() if k != "ptrs"} for L in langs], **extra})
    return info, end


def markdown(info: dict, opts, rep) -> None:
    H = info["header"]
    c = info["compression"]
    rows = [("kind", info["installer_kind"]), ("version", info["version_guess"]),
            ("compression", f"{c['method']}{' (solid)' if c['solid'] else ''}{' + x86 filter' if c['x86_filter'] else ''}"),
            ("header size", info["firstheader"]["header_size"]), ("data size", info["firstheader"]["length_of_all_following_data"]),
            ("CRC32", (info.get("crc32") or {}).get("ok", "not stored")), ("install dir", H.get("install_directory")),
            ("InstallDirRegKey", " ".join(str(x) for x in (H.get("install_dir_reg") or {}).values()) or None),
            ("flags", ", ".join(H.get("flags_decoded", [])) or None), ("sections", len(info["sections"])),
            ("pages", len(info["pages"])), ("instructions", info["entry_count"]), ("files", len(info["files"])),
            ("languages", ", ".join(str(L["lang_id"]) for L in info["language_tables"]) or None)]
    rep.markdown_sections.append(("NSIS installer", table([{"field": k, "value": v} for k, v in rows if v not in (None, "")], opts)))
    if info["pages"]:
        rep.markdown_sections.append(("NSIS pages", table([{"index": p["index"], "type": p["type"], "flags": ", ".join(p["flags_decoded"]),
                                                            "caption": p.get("caption")} for p in info["pages"]], opts)))
    if info["sections"]:
        rep.markdown_sections.append(("NSIS sections", table([{"index": s["index"], "name": s["name_text"], "flags": ", ".join(s["flags_decoded"]),
                                                               "install_types": s["install_types"], "size_kb": s["size_kb"],
                                                               "entries": f"{s['code']}+{s['code_size']}"} for s in info["sections"]], opts)))
    if info["files"] or info["uninstallers"]:
        rows = [{"target_path": f["target_path"], "size": f.get("size"), "time": f.get("time"), "overwrite": f.get("overwrite"),
                 "section": f.get("section"), "detected": f.get("detected")} for f in info["files"]]
        rows += [{"target_path": u["target_path"], "size": u.get("size"), "time": None, "overwrite": None, "section": None,
                  "detected": (u.get("detected") or "") + " (uninstaller)"} for u in info["uninstallers"]]
        rep.markdown_sections.append(("NSIS installed files", table(rows, opts)))
    if H.get("callbacks"):
        rep.markdown_sections.append(("NSIS callbacks", table([{"callback": k, "entry": v} for k, v in H["callbacks"].items()], opts)))
    rep.markdown_sections.append(("NSIS script (decoded instructions)", "```nsis\n" + "\n".join(info["script"]) + "\n```"))
    for L in info["language_tables"]:
        rep.markdown_sections.append((f"NSIS language strings ({L['lang_id']})",
                                      table([{"id": s["id"], "name": s["name"], "text": s["text"]} for s in L["strings"]], opts)))
