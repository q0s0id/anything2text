"""PDF (Portable Document Format) — native, stdlib-only reader.

Decodes the header/version, every cross-reference section (classic tables and xref streams, object
streams, incremental updates via /Prev chains, brute-force object scan when the xref is broken), the
trailer and /Info, XMP metadata, the page tree (inherited MediaBox/CropBox/Rotate/Resources), per-page
text from content streams (Tj/TJ/'/" with simple-font encodings: Standard/WinAnsi/MacRoman/PDFDoc +
/Differences, ToUnicode CMaps, Type0/CID fonts) laid out in reading order, outlines, annotations and
links, AcroForm fields, embedded files (child reports), image XObjects and inline images (JPEG streams are
handed to the JPEG converter as children), the font list and encryption (detected and reported; the
empty-user-password RC4 / AESV2 case is decrypted). Filters: Flate/LZW (with PNG/TIFF predictors),
ASCIIHex, ASCII85, RunLength. Every stream that is not decoded+interpreted is kept raw with its offset,
and bytes not covered by any object / xref / trailer stay in ``unparsed``.
"""
from __future__ import annotations

import codecs
import hashlib
import re
import unicodedata
import struct

from .. import budget
from ..core import Blob, Coverage, Report
from ..markdown import esc, table
from ..registry import register

MAX_OBJECTS = 2_000_000
MAX_XREF_SECTIONS = 1000
MAX_PAGES = 100_000
MAX_DEPTH = 64
MAX_OPS = 5_000_000          # content-stream operators interpreted per file
MAX_TEXT_CHARS = 20_000_000
MAX_OUTLINE_ITEMS = 100_000
MAX_FIELDS = 100_000
MAX_LZW_OUT = 128 << 20

WS = b"\x00\t\n\x0c\r "
DELIM = b"()<>[]{}/%"


class Name(str):
    pass


class PStr(bytes):
    hexform = False


class Ref:
    __slots__ = ("num", "gen")

    def __init__(self, num, gen):
        self.num, self.gen = num, gen

    def __eq__(self, o):
        return isinstance(o, Ref) and (o.num, o.gen) == (self.num, self.gen)

    def __hash__(self):
        return hash((self.num, self.gen))

    def __repr__(self):
        return f"{self.num} {self.gen} R"


class Stream:
    __slots__ = ("dict", "raw", "offset", "ref")

    def __init__(self, d, raw, offset, ref=None):
        self.dict, self.raw, self.offset, self.ref = d, raw, offset, ref


class Op(str):
    pass


class PdfSyntax(ValueError):
    pass


# ------------------------------------------------------------------ lexer / parser

_TOKEN_RE = re.compile(rb"[^\x00\t\n\x0c\r ()<>\[\]{}/%]+")


class Lexer:
    def __init__(self, b: bytes, pos: int = 0, end: int | None = None):
        self.b, self.p = b, pos
        self.end = len(b) if end is None else min(end, len(b))

    def skip_ws(self):
        b, p, e = self.b, self.p, self.end
        while p < e:
            c = b[p]
            if c in WS:
                p += 1
            elif c == 37:  # %
                while p < e and b[p] not in b"\r\n":
                    p += 1
            else:
                break
        self.p = p

    def token(self):
        """Next raw token: ('num'|'name'|'str'|'hex'|'['|']'|'<<'|'>>'|'{'|'}'|'kw', value) or None."""
        self.skip_ws()
        b, p = self.b, self.p
        if p >= self.end:
            return None
        c = b[p]
        if c == 0x2F:  # /
            m = _TOKEN_RE.match(b, p + 1, self.end)
            raw = m.group(0) if m else b""
            self.p = p + 1 + len(raw)
            return ("name", Name(_unhash(raw)))
        if c == 0x28:
            return ("str", self._literal())
        if c == 0x3C:
            if b[p + 1:p + 2] == b"<":
                self.p = p + 2
                return ("<<", None)
            q = b.find(b">", p + 1, self.end)
            if q < 0:
                q = self.end
            hx = re.sub(rb"[^0-9A-Fa-f]", b"", b[p + 1:q])
            if len(hx) & 1:
                hx += b"0"
            self.p = q + 1
            s = PStr(bytes.fromhex(hx.decode()))
            s.hexform = True
            return ("hex", s)
        if c == 0x3E:
            self.p = p + (2 if b[p + 1:p + 2] == b">" else 1)
            return (">>", None)
        if c in b"[]{}":
            self.p = p + 1
            return (chr(c), None)
        if c in b")":
            self.p = p + 1
            return ("kw", Op(")"))
        m = _TOKEN_RE.match(b, p, self.end)
        if not m:
            self.p = p + 1
            return ("kw", Op(chr(c)))
        t = m.group(0)
        self.p = m.end()
        if t[:1] in b"+-.0123456789":
            try:
                return ("num", int(t))
            except ValueError:
                try:
                    return ("num", float(t))
                except ValueError:
                    pass
        return ("kw", Op(t.decode("latin-1")))

    def _literal(self):
        b, p, e = self.b, self.p + 1, self.end
        out = bytearray()
        depth = 1
        while p < e:
            c = b[p]
            if c == 0x5C:  # backslash
                p += 1
                if p >= e:
                    break
                c = b[p]
                if c in b"nrtbf":
                    out.append(b"\n\r\t\b\x0c"[b"nrtbf".index(c)])
                    p += 1
                elif 0x30 <= c <= 0x37:
                    n, k = 0, 0
                    while k < 3 and p < e and 0x30 <= b[p] <= 0x37:
                        n = n * 8 + b[p] - 0x30
                        p += 1
                        k += 1
                    out.append(n & 0xFF)
                elif c == 0x0D:
                    p += 1
                    if p < e and b[p] == 0x0A:
                        p += 1
                elif c == 0x0A:
                    p += 1
                else:
                    out.append(c)
                    p += 1
                continue
            if c == 0x28:
                depth += 1
            elif c == 0x29:
                depth -= 1
                if depth == 0:
                    p += 1
                    break
            out.append(c)
            p += 1
        self.p = p
        return PStr(bytes(out))


def _unhash(raw: bytes) -> str:
    if b"#" in raw:
        raw = re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), raw)
    return raw.decode("latin-1")


def parse_object(lx: Lexer, depth: int = 0):
    """Parse one PDF object (incl. 'n g R'); returns the value or raises PdfSyntax."""
    if depth > MAX_DEPTH:
        raise PdfSyntax("object nesting too deep")
    t = lx.token()
    if t is None:
        raise PdfSyntax("unexpected end of data")
    k, v = t
    if k == "num":
        if isinstance(v, int) and v >= 0:
            save = lx.p
            t2 = lx.token()
            if t2 and t2[0] == "num" and isinstance(t2[1], int) and t2[1] >= 0:
                t3 = lx.token()
                if t3 and t3[0] == "kw" and t3[1] == "R":
                    return Ref(v, t2[1])
            lx.p = save
        return v
    if k in ("name", "str", "hex"):
        return v
    if k == "[":
        arr = []
        while True:
            lx.skip_ws()
            if lx.p >= lx.end:
                raise PdfSyntax("unterminated array")
            if lx.b[lx.p] == 0x5D:
                lx.p += 1
                return arr
            arr.append(parse_object(lx, depth + 1))
            if len(arr) > budget.MAX_TABLE_ENTRIES:
                raise PdfSyntax("array too long")
    if k == "<<":
        d = {}
        while True:
            t = lx.token()
            if t is None:
                raise PdfSyntax("unterminated dictionary")
            if t[0] == ">>":
                return d
            if t[0] != "name":
                if t[0] == "kw" and t[1] in ("endobj", "stream"):
                    raise PdfSyntax("dictionary not closed")
                continue
            lx.skip_ws()
            if lx.p < lx.end and lx.b[lx.p:lx.p + 2] == b">>":
                d[t[1]] = None
                continue
            d[t[1]] = parse_object(lx, depth + 1)
    if k == "kw":
        if v == "true":
            return True
        if v == "false":
            return False
        if v == "null":
            return None
        return v
    raise PdfSyntax(f"unexpected token {k}")


# ------------------------------------------------------------------ filters

class FilterError(ValueError):
    pass


def _predict(data: bytes, parms: dict) -> bytes:
    pred = _int(parms.get("Predictor"), 1)
    if pred <= 1:
        return data
    cols = max(1, _int(parms.get("Columns"), 1))
    colors = max(1, min(32, _int(parms.get("Colors"), 1)))
    bpc = _int(parms.get("BitsPerComponent"), 8)
    if bpc not in (1, 2, 4, 8, 16) or cols > 1 << 24:
        raise FilterError(f"bad predictor parameters {cols=} {colors=} {bpc=}")
    bpp = max(1, colors * bpc // 8)
    row = (cols * colors * bpc + 7) // 8
    if pred == 2:  # TIFF
        if bpc != 8:
            raise FilterError("TIFF predictor only for 8-bit components")
        out = bytearray(data)
        for r0 in range(0, len(out) - row + 1, row):
            for i in range(r0 + bpp, r0 + row):
                out[i] = (out[i] + out[i - bpp]) & 0xFF
        return bytes(out)
    out = bytearray()
    prev = bytearray(row)
    p = 0
    n = len(data)
    while p < n:
        ft = data[p]
        cur = bytearray(data[p + 1:p + 1 + row])
        p += 1 + row
        if len(cur) < row:
            cur += bytes(row - len(cur))
        if ft == 1:
            for i in range(bpp, row):
                cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
        elif ft == 2:
            for i in range(row):
                cur[i] = (cur[i] + prev[i]) & 0xFF
        elif ft == 3:
            for i in range(row):
                a = cur[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ft == 4:
            for i in range(row):
                a = cur[i - bpp] if i >= bpp else 0
                c = prev[i - bpp] if i >= bpp else 0
                bb = prev[i]
                pa, pb, pc = abs(bb - c), abs(a - c), abs(a + bb - 2 * c)
                cur[i] = (cur[i] + (a if pa <= pb and pa <= pc else bb if pb <= pc else c)) & 0xFF
        elif ft != 0:
            raise FilterError(f"bad PNG predictor row filter {ft}")
        out += cur
        prev = cur
    return bytes(out)


def ascii_hex(data: bytes) -> bytes:
    e = data.find(b">")
    hx = re.sub(rb"[^0-9A-Fa-f]", b"", data if e < 0 else data[:e])
    if len(hx) & 1:
        hx += b"0"
    return bytes.fromhex(hx.decode())


def ascii85(data: bytes) -> bytes:
    data = re.sub(rb"[\x00\t\n\x0c\r ]", b"", data)
    if data.startswith(b"<~"):
        data = data[2:]
    e = data.find(b"~>")
    if e >= 0:
        data = data[:e]
    out = bytearray()
    grp = []
    for c in data:
        if c == 0x7A and not grp:  # z
            out += b"\0\0\0\0"
            continue
        if not 33 <= c <= 117:
            raise FilterError(f"bad ASCII85 byte {c}")
        grp.append(c - 33)
        if len(grp) == 5:
            n = 0
            for x in grp:
                n = n * 85 + x
            out += struct.pack(">I", n & 0xFFFFFFFF)
            grp = []
    if grp:
        k = len(grp)
        grp += [84] * (5 - k)
        n = 0
        for x in grp:
            n = n * 85 + x
        out += struct.pack(">I", n & 0xFFFFFFFF)[:k - 1]
    return bytes(out)


def lzw(data: bytes, early: int = 1) -> bytes:
    out = bytearray()
    table = [bytes([i]) for i in range(256)] + [b"", b""]
    width, buf, nbits, prev = 9, 0, 0, None
    for byte in data:
        buf = (buf << 8) | byte
        nbits += 8
        while nbits >= width:
            nbits -= width
            code = (buf >> nbits) & ((1 << width) - 1)
            buf &= (1 << nbits) - 1
            if code == 256:
                table = table[:258]
                width, prev = 9, None
                continue
            if code == 257:
                return bytes(out)
            if prev is None:
                if code >= len(table):
                    raise FilterError("LZW code out of range")
                entry = table[code]
            elif code < len(table):
                entry = table[code]
                table.append(prev + entry[:1])
            elif code == len(table):
                entry = prev + prev[:1]
                table.append(entry)
            else:
                raise FilterError("LZW code out of range")
            out += entry
            if len(out) > MAX_LZW_OUT:
                raise FilterError("LZW output budget")
            prev = entry
            if len(table) + early >= (1 << width) and width < 12:
                width += 1
    return bytes(out)


def run_length(data: bytes) -> bytes:
    out = bytearray()
    p, n = 0, len(data)
    while p < n:
        L = data[p]
        p += 1
        if L == 128:
            break
        if L < 128:
            out += data[p:p + L + 1]
            p += L + 1
        else:
            out += data[p:p + 1] * (257 - L)
            p += 1
    return bytes(out)


ABBR = {"AHx": "ASCIIHexDecode", "A85": "ASCII85Decode", "LZW": "LZWDecode", "Fl": "FlateDecode",
        "RL": "RunLengthDecode", "CCF": "CCITTFaxDecode", "DCT": "DCTDecode"}
IMAGE_FILTERS = {"DCTDecode", "JPXDecode", "CCITTFaxDecode", "JBIG2Decode"}


def _int(v, default=0):
    return v if isinstance(v, int) and not isinstance(v, bool) else int(v) if isinstance(v, float) else default


def _num(v, default=0.0):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


# ------------------------------------------------------------------ crypto (empty user password)

PAD = bytes.fromhex("28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A")


def rc4(key: bytes, data: bytes) -> bytes:
    S = list(range(256))
    j = 0
    kl = len(key)
    for i in range(256):
        j = (j + S[i] + key[i % kl]) & 0xFF
        S[i], S[j] = S[j], S[i]
    out = bytearray(len(data))
    i = j = 0
    for n, c in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + S[i]) & 0xFF
        S[i], S[j] = S[j], S[i]
        out[n] = c ^ S[(S[i] + S[j]) & 0xFF]
    return bytes(out)


def aes_cbc_decrypt(key: bytes, data: bytes) -> bytes:
    """PDF AES string/stream: 16-byte IV + CBC ciphertext + PKCS#5 padding (a2t.aes; pure Python or `cryptography`)."""
    from .. import aes
    if len(data) < 32 or len(data) % 16:
        raise FilterError("AES data length")
    out = aes.cbc_decrypt(key, data[:16], data[16:])
    pad = out[-1] if out else 0
    if 1 <= pad <= 16 and out.endswith(bytes([pad]) * pad):
        out = out[:-pad]
    return out


def _legacy_pw(pw: str) -> bytes:
    """Password bytes for R2-R4 (PDFDocEncoding ~ Latin-1; anything else as cp1252 / UTF-8 best effort), padded to 32."""
    for enc in ("latin-1", "cp1252"):
        try:
            b = pw.encode(enc)
            break
        except UnicodeEncodeError:
            continue
    else:
        b = pw.encode("utf-8")
    return (b[:32] + PAD)[:32]


def _r6_hash(pw: bytes, salt: bytes, udata: bytes, R: int) -> bytes:
    """ISO 32000-2 algorithm 2.B (R6) / plain SHA-256 (R5)."""
    from .. import aes
    k = hashlib.sha256(pw + salt + udata).digest()
    if R < 6:
        return k
    r = 0
    while True:
        k1 = (pw + k + udata) * 64
        e = aes.cbc_encrypt(k[:16], k[16:32], k1)
        h = ("sha256", "sha384", "sha512")[sum(e[:16]) % 3]
        k = hashlib.new(h, e).digest()
        r += 1
        if r >= 64 and e[-1] <= r - 32:
            return k[:32]


class Crypt:
    def __init__(self, enc: dict, file_id: bytes, passwords=()):
        self.info = {}
        self.key = None
        self.method = "RC4"
        flt = enc.get("Filter")
        V, R = _int(enc.get("V")), _int(enc.get("R"))
        length = _int(enc.get("Length"), 40)
        self.info = {"filter": flt, "V": V, "R": R, "length_bits": length, "P": _int(enc.get("P")),
                     "encrypt_metadata": enc.get("EncryptMetadata", True) is not False}
        self.stmf = "Identity"
        self.strf = "Identity"
        self.eff = "Identity"
        self.filter_methods = {"Identity": "Identity"}  # crypt filter name -> method (V4/V5 /CF dictionary)
        if V >= 4:
            cf = enc.get("CF") if isinstance(enc.get("CF"), dict) else {}
            self.stmf = enc.get("StmF", "Identity")
            self.strf = enc.get("StrF", "Identity")
            self.eff = enc.get("EFF", self.stmf)
            for name, d in cf.items():
                if isinstance(d, dict) and name != "Identity":
                    cfm = d.get("CFM")
                    self.filter_methods[name] = {"AESV2": "AES-128", "AESV3": "AES-256", "V2": "RC4",
                                                 "None": "Identity"}.get(cfm, str(cfm))
            m = (cf.get(self.stmf) or {}).get("CFM") if isinstance(cf.get(self.stmf), dict) else None
            self.method = {"AESV2": "AES-128", "AESV3": "AES-256", "V2": "RC4"}.get(m, str(m))
            ms = (cf.get(self.strf) or {}).get("CFM") if isinstance(cf.get(self.strf), dict) else None
            self.info["crypt_filter"] = {"StmF": self.stmf, "StrF": self.strf, "CFM": m}
            if ms != m:
                self.info["crypt_filter"]["StrF_CFM"] = ms
            if m == "AESV2" or ms == "AESV2":
                length = 128
        self.info["method"] = self.method
        if flt != "Standard":
            self.info["decrypted"] = False
            self.info["why_not"] = f"security handler {flt} not supported"
            return
        tries = []
        for pw in ("",) + tuple(passwords or ()):
            if isinstance(pw, str) and pw not in tries:
                tries.append(pw)
        O, U = bytes(enc.get("O") or b""), bytes(enc.get("U") or b"")
        P = _int(enc.get("P")) & 0xFFFFFFFF
        self.info["P"] = P - (1 << 32) if P & 0x80000000 else P
        found = None
        if R >= 5:
            self.method = "AES-256"
            self.info["method"] = self.method
            OE, UE = bytes(enc.get("OE") or b""), bytes(enc.get("UE") or b"")
            if len(O) < 48 or len(U) < 48 or len(OE) < 32 or len(UE) < 32:
                self.info["decrypted"] = False
                self.info["why_not"] = "R5/R6 O/U/OE/UE entries truncated"
                return
            from .. import aes
            for pw in tries:
                b = pw.encode("utf-8")[:127]
                if _r6_hash(b, U[32:40], b"", R) == U[:32]:
                    found = (pw, "user", aes.cbc_decrypt(_r6_hash(b, U[40:48], b"", R), bytes(16), UE[:32]))
                elif _r6_hash(b, O[32:40], U[:48], R) == O[:32]:
                    found = (pw, "owner", aes.cbc_decrypt(_r6_hash(b, O[40:48], U[:48], R), bytes(16), OE[:32]))
                if found:
                    break
            if found:
                perms = bytes(enc.get("Perms") or b"")
                if len(perms) >= 16:
                    pd = aes.ecb_decrypt(found[2], perms[:16])
                    self.info["perms_valid"] = pd[9:12] == b"adb" and int.from_bytes(pd[:4], "little") == P
        else:
            n = 5 if R == 2 else max(5, min(16, length // 8))
            for pw in tries:
                key = self._user_key(_legacy_pw(pw), O, P, file_id, R, n)
                if self._check_user(key, U, file_id, R):
                    found = (pw, "user", key)
                    break
                # owner password: RC4-decrypt O to recover the padded user password
                h = hashlib.md5(_legacy_pw(pw)).digest()
                if R >= 3:
                    for _ in range(50):
                        h = hashlib.md5(h).digest()
                okey = h[:n]
                upw = O[:32]
                if R == 2:
                    upw = rc4(okey, upw)
                else:
                    for i in range(19, -1, -1):
                        upw = rc4(bytes(c ^ i for c in okey), upw)
                key = self._user_key(upw, O, P, file_id, R, n)
                if self._check_user(key, U, file_id, R):
                    found = (pw, "owner", key)
                    break
        self.info["empty_user_password"] = bool(found and found[0] == "" and found[1] == "user")
        if found:
            self.key = found[2]
            self.info["decrypted"] = True
            self.info["opened_with"] = ("empty user password" if found[0] == "" and found[1] == "user"
                                        else f"{found[1]} password" + (" (empty)" if found[0] == "" else " (supplied)"))
        else:
            self.info["decrypted"] = False
            self.info["why_not"] = ("user password is not empty" + ("; supplied passwords did not match" if len(tries) > 1 else
                                    " (supply it with --password)"))

    def _user_key(self, padded: bytes, O: bytes, P: int, file_id: bytes, R: int, n: int) -> bytes:
        h = hashlib.md5(padded + O[:32] + struct.pack("<I", P) + file_id)
        if R >= 4 and not self.info["encrypt_metadata"]:
            h.update(b"\xff\xff\xff\xff")
        key = h.digest()[:n]
        if R >= 3:
            for _ in range(50):
                key = hashlib.md5(key[:n]).digest()[:n]
        return key

    @staticmethod
    def _check_user(key: bytes, U: bytes, file_id: bytes, R: int) -> bool:
        if R == 2:
            return rc4(key, PAD) == U[:32]
        x = rc4(key, hashlib.md5(PAD + file_id).digest())
        for i in range(1, 20):
            x = rc4(bytes(c ^ i for c in key), x)
        return x == U[:16]

    def obj_key(self, num, gen, aes):
        k = self.key + struct.pack("<I", num)[:3] + struct.pack("<I", gen)[:2] + (b"sAlT" if aes else b"")
        return hashlib.md5(k).digest()[:min(16, len(self.key) + 5)]

    def method_of(self, name) -> str:
        """Method of a named crypt filter (StmF / StrF / a stream's /Crypt /Name): V4+ /CF entry, 'Identity' for
        Identity or an unknown name; before V4 every object uses the document method."""
        if self.info.get("V", 0) < 4:
            return self.method
        if name not in self.filter_methods:
            return self.method  # a name missing from /CF: the document method (what readers fall back to)
        m = self.filter_methods[name]
        if m == "AES-128" and self.method == "AES-256":
            return "AES-256"  # R5/R6 documents: the file key is the 32-byte AES-256 key
        return m

    def decrypt(self, data: bytes, num, gen, method: str | None = None) -> bytes:
        """Decrypt with the stream method (default), or the given method (strings: method_of(StrF))."""
        if self.key is None:
            return data
        method = method or self.method
        if method == "Identity":
            return data
        if method == "AES-256":
            return aes_cbc_decrypt(self.key, data)
        if method == "AES-128":
            return aes_cbc_decrypt(self.obj_key(num, gen, True), data)
        if method in ("RC4", "None") or method.startswith("RC4"):
            return rc4(self.obj_key(num, gen, False), data)
        return data


# ------------------------------------------------------------------ encodings

STD_DIFF = {0x27: "\u2019", 0x60: "\u2018", 0xA1: "¡", 0xA2: "¢", 0xA3: "£", 0xA4: "⁄", 0xA5: "¥", 0xA6: "ƒ", 0xA7: "§",
            0xA8: "¤", 0xA9: "'", 0xAA: "“", 0xAB: "«", 0xAC: "‹", 0xAD: "›", 0xAE: "ﬁ", 0xAF: "ﬂ", 0xB1: "–",
            0xB2: "†", 0xB3: "‡", 0xB4: "·", 0xB6: "¶", 0xB7: "•", 0xB8: "‚", 0xB9: "„", 0xBA: "”", 0xBB: "»",
            0xBC: "…", 0xBD: "‰", 0xBF: "¿", 0xC1: "`", 0xC2: "´", 0xC3: "ˆ", 0xC4: "˜", 0xC5: "¯", 0xC6: "˘",
            0xC7: "˙", 0xC8: "¨", 0xCA: "˚", 0xCB: "¸", 0xCD: "˝", 0xCE: "˛", 0xCF: "ˇ", 0xD0: "—", 0xE1: "Æ",
            0xE3: "ª", 0xE8: "Ł", 0xE9: "Ø", 0xEA: "Œ", 0xEB: "º", 0xF1: "æ", 0xF5: "ı", 0xF8: "ł", 0xF9: "ø",
            0xFA: "œ", 0xFB: "ß"}
PDFDOC_HI = "•†‡…—–ƒ⁄‹›−‰„“”‘’‚™ﬁﬂŁŒŠŸŽıłœšž\ufffd"
PDFDOC_LO = {0x18: "˘", 0x19: "ˇ", 0x1A: "ˆ", 0x1B: "˙", 0x1C: "˝", 0x1D: "˛", 0x1E: "˚", 0x1F: "˜"}


def std_table(name: str) -> list:
    if name == "WinAnsiEncoding":
        t = [bytes([i]).decode("cp1252", "replace") for i in range(256)]
        for i in (0x81, 0x8D, 0x8F, 0x90, 0x9D):
            t[i] = "\ufffd"
        t[0xA0] = " "
        t[0xAD] = "-"
        return t
    if name == "MacRomanEncoding":
        return [bytes([i]).decode("mac_roman") for i in range(256)]
    if name == "PDFDocEncoding":
        return [pdfdoc_char(i) for i in range(256)]
    t = [chr(i) if 32 <= i < 127 else "\ufffd" for i in range(256)]  # StandardEncoding
    for k, v in STD_DIFF.items():
        t[k] = v
    return t


def pdfdoc_char(i: int) -> str:
    if 0x80 <= i <= 0x9F:
        return PDFDOC_HI[i - 0x80]
    if i in PDFDOC_LO:
        return PDFDOC_LO[i]
    if i == 0xAD:
        return "\ufffd"
    return chr(i)


def text_string(v) -> str | None:
    """PDF text string (UTF-16BE/LE with BOM, UTF-8 with BOM (PDF 2.0), otherwise PDFDocEncoding)."""
    if not isinstance(v, bytes):
        return v if isinstance(v, str) else None
    if v[:2] == b"\xfe\xff":
        return v[2:].decode("utf-16-be", "replace")
    if v[:2] == b"\xff\xfe":
        return v[2:].decode("utf-16-le", "replace")
    if v[:3] == b"\xef\xbb\xbf":
        return v[3:].decode("utf-8", "replace")
    return "".join(pdfdoc_char(c) for c in v)


GLYPHS = {"space": " ", "exclam": "!", "quotedbl": '"', "numbersign": "#", "dollar": "$", "percent": "%", "ampersand": "&",
          "quotesingle": "'", "quoteright": "’", "parenleft": "(", "parenright": ")", "asterisk": "*", "plus": "+",
          "comma": ",", "hyphen": "-", "period": ".", "slash": "/", "colon": ":", "semicolon": ";", "less": "<", "equal": "=",
          "greater": ">", "question": "?", "at": "@", "bracketleft": "[", "backslash": "\\", "bracketright": "]",
          "asciicircum": "^", "underscore": "_", "grave": "`", "quoteleft": "‘", "braceleft": "{", "bar": "|",
          "braceright": "}", "asciitilde": "~", "bullet": "•", "endash": "–", "emdash": "—", "ellipsis": "…",
          "quotedblleft": "“", "quotedblright": "”", "quotesinglbase": "‚", "quotedblbase": "„", "fi": "fi", "fl": "fl",
          "ff": "ff", "ffi": "ffi", "ffl": "ffl", "trademark": "™", "copyright": "©", "registered": "®", "degree": "°",
          "section": "§", "paragraph": "¶", "dagger": "†", "daggerdbl": "‡", "Euro": "€", "minus": "−", "multiply": "×",
          "divide": "÷", "nbspace": "\u00a0", "germandbls": "ß", "dotlessi": "ı", "florin": "ƒ", "perthousand": "‰",
          "guillemotleft": "«", "guillemotright": "»", "guilsinglleft": "‹", "guilsinglright": "›", "sterling": "£",
          "yen": "¥", "cent": "¢", "currency": "¤", "brokenbar": "¦", "dieresis": "¨", "macron": "¯", "acute": "´",
          "cedilla": "¸", "ordfeminine": "ª", "ordmasculine": "º", "logicalnot": "¬", "plusminus": "±", "mu": "µ",
          "periodcentered": "·", "onehalf": "½", "onequarter": "¼", "threequarters": "¾", "questiondown": "¿",
          "exclamdown": "¡", "AE": "Æ", "ae": "æ", "OE": "Œ", "oe": "œ", "Oslash": "Ø", "oslash": "ø", "Lslash": "Ł",
          "lslash": "ł", "Eth": "Ð", "eth": "ð", "Thorn": "Þ", "thorn": "þ", "circumflex": "ˆ", "tilde": "˜",
          "fraction": "⁄", "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
          "seven": "7", "eight": "8", "nine": "9", "uni00A0": "\u00a0", "softhyphen": "\u00ad", "Scaron": "Š",
          "scaron": "š", "Zcaron": "Ž", "zcaron": "ž", "Ydieresis": "Ÿ"}
_ACC = {"acute": "\u0301", "grave": "\u0300", "circumflex": "\u0302", "dieresis": "\u0308", "tilde": "\u0303",
        "ring": "\u030a", "cedilla": "\u0327", "caron": "\u030c"}


# Glyph names of the Computer Modern / AMS (CMSY, CMMI, CMEX, MSAM/MSBM) Type 1 fonts that are not in the Adobe Glyph
# List (pdfTeX output without ToUnicode); size / extension variants of CMEX (parenleftbig, summationdisplay,
# braceleftmid ...) resolve to their base name in _tex_variant.
TEX_GLYPHS = {
    "epsilon1": "ε", "pi1": "ϖ", "rho1": "ϱ", "sigma1": "ς", "phi1": "φ", "theta1": "ϑ", "omega1": "ϖ", "prime": "′",
    "owner": "∋", "triangle": "△", "triangleinv": "▽", "negationslash": "\u0338", "mapsto": "↦", "Rfractur": "ℜ",
    "Ifractur": "ℑ", "latticetop": "⊤", "unionmulti": "⊎", "turnstileleft": "⊢", "turnstileright": "⊣",
    "floorleft": "⌊", "floorright": "⌋", "ceilingleft": "⌈", "ceilingright": "⌉", "angbracketleft": "⟨",
    "angbracketright": "⟩", "bardbl": "‖", "arrowbothv": "↕", "arrowdblbothv": "⇕", "wreathproduct": "≀",
    "coproduct": "∐", "unionsq": "⊔", "intersectionsq": "⊓", "subsetsqequal": "⊑", "supersetsqequal": "⊒",
    "diamondmath": "⋄", "circleminus": "⊖", "circledivide": "⊘", "circledot": "⊙", "circlecopyrt": "◯",
    "equivasymptotic": "≍", "precedesequal": "⪯", "followsequal": "⪰", "lessmuch": "≪", "greatermuch": "≫",
    "precedes": "≺", "follows": "≻", "arrownortheast": "↗", "arrowsoutheast": "↘", "arrownorthwest": "↖",
    "arrowsouthwest": "↙", "similarequal": "≃", "star": "⋆", "vector": "\u20d7", "tie": "\u0361", "flat": "♭",
    "natural": "♮", "sharp": "♯", "slurbelow": "⌣", "slurabove": "⌢", "harpoonleftup": "↼", "harpoonleftdown": "↽",
    "harpoonrightup": "⇀", "harpoonrightdown": "⇁", "arrowlefttophalf": "↼", "arrowleftbothalf": "↽",
    "arrowrighttophalf": "⇀", "arrowrightbothalf": "⇁", "contintegral": "∮", "visiblespace": "␣", "cwm": "\u200c",
    "suppress": "\u0337", "hatwide": "ˆ", "tildewide": "˜", "arrowvertex": "⏐", "arrowdblvertex": "‖",
    "radicalvertex": "⎷", "bracehtipdownleft": "⏝", "bracehtipdownright": "⏝", "bracehtipupleft": "⏜",
    "bracehtipupright": "⏜", "squaresolid": "■", "square": "□", "lozenge": "◊", "lozengesolid": "⧫",
    "dotlessj": "ȷ", "longs": "ſ", "Ifraktur": "ℑ", "Rfraktur": "ℜ", "checkmark": "✓", "maltesecross": "✠",
    "emptyset": "∅", "diamondsolid": "◆", "tildewider": "˜", "tildewidest": "˜", "hatwider": "ˆ", "hatwidest": "ˆ",
    "arrowhookleft": "↩", "arrowhookright": "↪", "subsetnoteql": "⊊", "supersetnoteql": "⊋", "notexistential": "∄",
    "vextendsingle": "∣", "vextenddouble": "∥", "measuredangle": "∡", "sphericalangle": "∢", "dotplus": "∔",
    "circlering": "⊚", "circleasterisk": "⊛", "circleminus1": "⊖", "squareplus": "⊞", "squareminus": "⊟",
    "squaremultiply": "⊠", "squaredot": "⊡", "intercal": "⊺", "lessorequalslant": "⩽", "greaterorequalslant": "⩾",
    "lessorsimilar": "≲", "greaterorsimilar": "≳", "lessequalgreater": "⋚", "greaterequalless": "⋛",
    "subsetdblequal": "⫅", "supersetdbl": "⋑", "subsetdbl": "⋐", "uniondbl": "⋓", "intersectiondbl": "⋒",
    "notsubseteql": "⊈", "notsupersetequal": "⊉", "notlessequal": "≰", "notgreaterequal": "≱", "notless": "≮",
    "notgreater": "≯", "notelement": "∉", "notequal": "≠", "notarrowright": "↛", "notarrowleft": "↚",
    "arrowtailright": "↣", "arrowtailleft": "↢", "arrowtwoheadright": "↠", "arrowtwoheadleft": "↞",
    "arrowsquiggleright": "⇝", "arrowparrleftright": "⇆", "arrowparrrightleft": "⇄", "arrowdblright1": "⇒",
    "therefore": "∴", "because": "∵", "Finv": "Ⅎ", "Game": "⅁", "complement": "∁", "eth": "ð", "Bbbk": "𝕜",
    "planckover2pi": "ℏ", "planckover2pi1": "ℏ", "mho": "℧", "angle": "∠", "backprime": "‵", "lessdot": "⋖",
    "greaterdot": "⋗", "multicloseleft": "⋉", "multicloseright": "⋊", "followsorequal": "≽", "precedesorequal": "≼",
    "trianglerightequal": "⊵", "triangleleftequal": "⊴", "triangleright": "▷", "triangleleft": "◁",
    "triangleup": "△", "triangledown": "▽", "trianglesolid": "▲", "triangleinvsolid": "▼", "trianglerightsolid": "▶",
    "triangleleftsolid": "◀", "checkmark1": "✓", "yen1": "¥", "circleR": "®", "circleS": "Ⓢ", "forces": "⊩",
    "satisfies": "⊨", "defines": "≜", "equalsdots": "≑", "orunderscore": "⊻", "barwedge": "⊼", "curlyvee": "⋎",
    "curlywedge": "⋏", "smile": "⌣", "frown": "⌢", "mapstochar": "\u21a6", "lscript": "ℓ", "dotlessjmath": "ȷ",
}
_TEX_VARIANT = re.compile(r"(.+?)(?:big|Big|bigg|Bigg|text|display|tp|bt|ex|mid|bigtp|bigbt|Bigtp|Bigbt)$")


def _tex_variant(name: str) -> str | None:
    m = _TEX_VARIANT.fullmatch(name)
    if not m or len(m.group(1)) < 3:
        return None
    b = m.group(1)
    if b in TEX_GLYPHS:
        return TEX_GLYPHS[b]
    if b in GLYPHS:
        return GLYPHS[b]
    return _agl().get(b)


_AGL = None


def _agl() -> dict:
    """Adobe Glyph List + TeX font names: name -> Unicode string, parsed on first use from agl_data (the ZapfDingbats
    names a1..a191 are kept apart in _zapf(): generic subset fonts use names like /a12 for unrelated glyphs)."""
    global _AGL
    if _AGL is None:
        from . import agl_data
        d = {}
        for txt in (agl_data.AGL_TEXT,):
            for ln in txt.splitlines():
                nm, _, cps = ln.partition(";")
                try:
                    d[nm] = "".join(chr(int(h, 16)) for h in cps.split("+"))
                except ValueError:
                    continue
        d.update(TEX_GLYPHS)
        _AGL = d
    return _AGL


_ZAPF = None


def _zapf() -> dict:
    global _ZAPF
    if _ZAPF is None:
        from . import agl_data
        d = {}
        for ln in agl_data.ZAPF_TEXT.splitlines():
            nm, _, cps = ln.partition(";")
            d[nm] = "".join(chr(int(h, 16)) for h in cps.split("+"))
        _ZAPF = d
    return _ZAPF


def builtin_std14_table(which: str) -> list:
    """Built-in encoding of the standard-14 Symbol / ZapfDingbats fonts as a 256-entry Unicode table."""
    from . import agl_data
    enc = agl_data.SYMBOL_ENCODING if which == "Symbol" else agl_data.ZAPF_ENCODING
    t = ["\ufffd"] * 256
    for c, nm in enc.items():
        u = (_zapf().get(nm) if which != "Symbol" else None) or glyph_to_unicode(nm)
        if u is not None:
            t[c] = u
    return t


def _glyph_component(base: str) -> str | None:
    if base in GLYPHS:
        return GLYPHS[base]
    agl = _agl()
    if base in agl:
        return agl[base]
    m = re.fullmatch(r"uni((?:[0-9A-F]{4})+)", base)
    if m:
        h = m.group(1)
        cps = [int(h[i:i + 4], 16) for i in range(0, len(h), 4)]
        if all(not 0xD800 <= c <= 0xDFFF for c in cps):
            return "".join(chr(c) for c in cps)
        return None
    m = re.fullmatch(r"u([0-9A-F]{4,6})", base)
    if m and int(m.group(1), 16) <= 0x10FFFF and not 0xD800 <= int(m.group(1), 16) <= 0xDFFF:
        return chr(int(m.group(1), 16))
    if len(base) == 1:
        return base
    u = _tex_variant(base)
    if u is not None:
        return u
    for acc, comb in _ACC.items():
        if base.endswith(acc) and len(base) == len(acc) + 1:
            import unicodedata
            return unicodedata.normalize("NFC", base[0] + comb)
    return None


def glyph_to_unicode(name: str) -> str | None:
    """Glyph name -> Unicode following the AGL specification: the part before the first '.' is split at '_' into
    components (ligatures), each looked up in the built-in table, the Adobe Glyph List, the TeX font names, then as
    uniXXXX[XXXX...] / uXXXX[XX] / single characters / letter + accent; None when any component is unknown."""
    if name in GLYPHS:
        return GLYPHS[name]
    agl = _agl()
    if name in agl:
        return agl[name]
    base = name.split(".")[0]
    if not base:
        return None
    parts = base.split("_")
    out = []
    for comp in parts:
        u = _glyph_component(comp)
        if u is None:
            return None
        out.append(u)
    return "".join(out)


def _code_named_glyph(name: str, code: int) -> str | None:
    """Glyph names that just spell their own code (/C41, /G2c, /g65, /cid32 ...),
    common in Type3 and subset fonts from real producers. Only trusted when the
    number in the name equals the code it is assigned to (hex or decimal), the
    same heuristic poppler/pdf.js apply; the code is then read as WinAnsi."""
    m = re.fullmatch(r"(?:[A-Za-z]{1,2}|cid|Cid|index)([0-9A-Fa-f]{2,4})", name.split(".")[0])
    if not m:
        return None
    digits = m.group(1)
    ok = int(digits, 16) == code or (digits.isdigit() and int(digits) == code)
    if not ok:
        return None
    ch = std_table("WinAnsiEncoding")[code]
    return None if ch in (None, "\ufffd") or (code < 32) else ch


# ------------------------------------------------------------------ CMaps

def parse_cmap(data: bytes) -> dict:
    """ToUnicode CMap -> {'map': {code_bytes: str}, 'ranges': [(len, lo, hi)], 'name'}"""
    lx = Lexer(data)
    out = {"map": {}, "codespace": [], "bfranges": 0}
    stack = []
    n_ops = 0
    while True:
        t = lx.token()
        if t is None:
            break
        n_ops += 1
        if n_ops > 2_000_000:
            break
        k, v = t
        if k == "kw" and v in ("begincodespacerange", "beginbfchar", "beginbfrange", "begincidchar", "begincidrange"):
            stack = []
            mode = v
            items = []
            while True:
                lx.skip_ws()
                if lx.b[lx.p:lx.p + 3] == b"end":
                    lx.token()
                    break
                try:
                    items.append(parse_object(lx))
                except PdfSyntax:
                    break
                if len(items) > 400_000:
                    break
            if mode == "begincodespacerange":
                for i in range(0, len(items) - 1, 2):
                    a, b = items[i], items[i + 1]
                    if isinstance(a, bytes) and isinstance(b, bytes) and a:
                        out["codespace"].append((len(a), int.from_bytes(a, "big"), int.from_bytes(b, "big")))
            elif mode == "beginbfchar":
                for i in range(0, len(items) - 1, 2):
                    a, b = items[i], items[i + 1]
                    if isinstance(a, bytes):
                        out["map"][bytes(a)] = _utf16(b) if isinstance(b, bytes) else str(b)
            elif mode == "beginbfrange":
                for i in range(0, len(items) - 2, 3):
                    a, b, dst = items[i], items[i + 1], items[i + 2]
                    if not (isinstance(a, bytes) and isinstance(b, bytes) and a):
                        continue
                    lo, hi = int.from_bytes(a, "big"), int.from_bytes(b, "big")
                    if hi < lo or hi - lo > 65535:
                        continue
                    out["bfranges"] += 1
                    for j, code in enumerate(range(lo, hi + 1)):
                        key = code.to_bytes(len(a), "big")
                        if isinstance(dst, list):
                            if j < len(dst) and isinstance(dst[j], bytes):
                                out["map"][key] = _utf16(dst[j])
                        elif isinstance(dst, bytes) and dst:
                            base = int.from_bytes(dst, "big") + j
                            out["map"][key] = _utf16(base.to_bytes(len(dst), "big"))
            elif mode == "begincidchar":
                cm = out.setdefault("cid", {})
                for i in range(0, len(items) - 1, 2):
                    a, b = items[i], items[i + 1]
                    if isinstance(a, bytes) and a and isinstance(b, int):
                        cm[bytes(a)] = b
            elif mode == "begincidrange":
                cm = out.setdefault("cid", {})
                for i in range(0, len(items) - 2, 3):
                    a, b, dst = items[i], items[i + 1], items[i + 2]
                    if not (isinstance(a, bytes) and isinstance(b, bytes) and a and isinstance(dst, int)):
                        continue
                    lo, hi = int.from_bytes(a, "big"), int.from_bytes(b, "big")
                    if hi < lo or hi - lo > 65535:
                        continue
                    for j, code in enumerate(range(lo, hi + 1)):
                        cm[code.to_bytes(len(a), "big")] = dst + j
        elif k == "kw" and v == "usecmap" and stack:
            out["usecmap"] = str(stack[-1])
        elif k == "name":
            stack.append(v)
            if len(stack) >= 2 and stack[-2] == "CMapName":
                out["name"] = v
    return out


def _utf16(b: bytes) -> str:
    if len(b) == 1:
        return chr(b[0])
    return bytes(b[:len(b) & ~1]).decode("utf-16-be", "replace")


# ------------------------------------------------------------------ document

class Doc:
    def __init__(self, data: bytes, rep: Report, cov: Coverage):
        self.b = data
        self.rep = rep
        self.cov = cov
        self.xref: dict = {}       # num -> ('n', offset, gen) | ('c', stmnum, idx)
        self.cache: dict = {}
        self.objstm_cache: dict = {}
        self.sections = []
        self.trailer: dict = {}
        self.crypt: Crypt | None = None
        self.encrypt_ref = None
        self.streams_used: set = set()   # stream nums decoded+interpreted
        self.stream_info: dict = {}
        self.resolving: set = set()
        self._scan_index = None  # num -> offset of the last "num gen obj" (built when an xref entry is wrong)
        self.scan_fixes = 0      # xref entries repaired through the scan index
        self.decoded_total = 0
        self.superseded = []    # (num, offset, section index) of older revisions
        self.opts = None
        self.font_programs: list = []      # embedded font programs (FontFile/2/3), one per distinct stream content
        self.font_program_keys: dict = {}  # stream object num / sha256 of decoded bytes -> index in font_programs

    # ---- xref
    def load_xref(self):
        b = self.b
        for mm in re.finditer(rb"startxref\s+\d+", b):
            self.cov.mark(mm.start(), mm.end() - mm.start(), "startxref")
        sx = b.rfind(b"startxref", max(0, len(b) - 4096))
        if sx < 0:
            sx = b.rfind(b"startxref")
        offs = []
        if sx >= 0:
            m = re.match(rb"startxref\s+(\d+)", b[sx:sx + 40])
            if m:
                offs.append(int(m.group(1)))
                self.cov.mark(sx, m.end(), "startxref")
        seen = set()
        trailers = []
        while offs and len(self.sections) < MAX_XREF_SECTIONS:
            off = offs.pop(0)
            if off in seen:
                continue  # two sections naming the same /Prev (hybrid XRefStm + table): the chain goes on
            if not 0 <= off < len(b):
                self.rep.warn(f"xref offset {off} outside file")
                continue
            seen.add(off)
            try:
                sec = self._read_section(off)
            except (PdfSyntax, ValueError, IndexError, struct.error) as ex:
                # tolerate a slightly wrong startxref: look for 'xref' nearby
                alt = b.find(b"xref", max(0, off - 64), off + 64)
                if alt >= 0 and alt != off and alt not in seen:
                    offs.insert(0, alt)
                    self.rep.warn(f"xref at {off} unreadable ({ex}); using 'xref' at {alt}")
                    continue
                self.rep.errors.append({"converter": "pdf", "error": f"xref section at {off}: {ex}", "offset": off})
                break
            self.sections.append(sec)
            tr = sec["trailer"]
            trailers.append(tr)
            for k in ("XRefStm", "Prev"):
                v = tr.get(k)
                if isinstance(v, int) and v not in seen:
                    offs.append(v) if k == "Prev" else offs.insert(0, v)
        merged = {}
        for tr in reversed(trailers):
            merged.update(tr)
        for k in ("Prev", "XRefStm", "Index", "W", "Length", "Filter", "DecodeParms", "Type"):
            merged.pop(k, None)
        self.trailer = merged
        if not self.xref or "Root" not in self.trailer:
            self.rep.warn("cross-reference data missing or broken; objects recovered by scanning the file")
            self.scan_objects()

    def _read_section(self, off: int) -> dict:
        b = self.b
        lx = Lexer(b, off)
        lx.skip_ws()
        if b.startswith(b"xref", lx.p):
            start = lx.p
            lx.p += 4
            entries = 0
            subs = []
            while True:
                lx.skip_ws()
                m = re.match(rb"(\d+)\s+(\d+)[ \t]*\r?\n?", b[lx.p:lx.p + 40])
                if not m:
                    break
                first, cnt = int(m.group(1)), int(m.group(2))
                lx.p += m.end()
                subs.append([first, cnt])
                if cnt > MAX_OBJECTS:
                    raise PdfSyntax(f"xref subsection count {cnt}")
                for i in range(cnt):
                    lx.skip_ws()
                    ent = b[lx.p:lx.p + 20]
                    m2 = re.match(rb"(\d{1,10})\s+(\d{1,5})\s+([nf])", ent)
                    if not m2:
                        raise PdfSyntax(f"bad xref entry at {lx.p}")
                    lx.p += m2.end()
                    num = first + i
                    if num in self.xref and m2.group(3) == b"n" and self.xref[num][:2] != ("n", int(m2.group(1))):
                        self.superseded.append((num, int(m2.group(1)), len(self.sections)))
                    if num not in self.xref and m2.group(3) == b"n":
                        self.xref[num] = ("n", int(m2.group(1)), int(m2.group(2)))
                    elif num not in self.xref:
                        self.xref[num] = ("f", int(m2.group(1)), int(m2.group(2)))
                    entries += 1
            lx.skip_ws()
            if not b.startswith(b"trailer", lx.p):
                raise PdfSyntax("trailer keyword missing")
            lx.p += 7
            tr = parse_object(lx)
            if not isinstance(tr, dict):
                raise PdfSyntax("trailer is not a dictionary")
            self.cov.mark(start, lx.p - start, "xref table + trailer")
            return {"offset": off, "kind": "table", "subsections": subs, "entries": entries, "trailer": tr}
        # xref stream
        num, gen, obj, end = self.parse_indirect(off)
        if not isinstance(obj, Stream) or obj.dict.get("Type") != "XRef":
            raise PdfSyntax("neither 'xref' nor an XRef stream")
        d = obj.dict
        raw = self.decode_stream(obj, num, gen, crypt=False)
        if raw is None:
            raise PdfSyntax("xref stream not decodable")
        W = d.get("W")
        if not (isinstance(W, list) and len(W) == 3 and all(isinstance(w, int) and 0 <= w <= 8 for w in W)):
            raise PdfSyntax(f"bad /W {W}")
        size = _int(d.get("Size"))
        idx = d.get("Index") if isinstance(d.get("Index"), list) else [0, size]
        rl = sum(W)
        p = 0
        entries = 0
        for si in range(0, len(idx) - 1, 2):
            first, cnt = _int(idx[si]), _int(idx[si + 1])
            for i in range(min(cnt, MAX_OBJECTS)):
                if p + rl > len(raw):
                    break
                f = []
                q = p
                for w in W:
                    f.append(int.from_bytes(raw[q:q + w], "big") if w else None)
                    q += w
                p += rl
                t = 1 if f[0] is None else f[0]
                n = first + i
                entries += 1
                if n in self.xref:
                    if t == 1 and self.xref[n][:2] != ("n", f[1]):
                        self.superseded.append((n, f[1] or 0, len(self.sections)))
                    continue
                if t == 1:
                    self.xref[n] = ("n", f[1] or 0, f[2] or 0)
                elif t == 2:
                    self.xref[n] = ("c", f[1] or 0, f[2] or 0)
                elif t == 0:
                    self.xref[n] = ("f", f[1] or 0, f[2] or 0)
        self.streams_used.add(num)
        self.cov.mark(off, end - off, f"xref stream {num}")
        return {"offset": off, "kind": "stream", "object": num, "W": W, "index": idx, "entries": entries, "trailer": dict(d)}

    def scan_objects(self):
        for m in re.finditer(rb"(?<![0-9])(\d{1,10})\s+(\d{1,5})\s+obj\b", self.b):
            n = int(m.group(1))
            self.xref[n] = ("n", m.start(), int(m.group(2)))
            if len(self.xref) > MAX_OBJECTS:
                break
        if "Root" not in self.trailer:
            for m in re.finditer(rb"trailer\s*<<", self.b):
                try:
                    tr = parse_object(Lexer(self.b, m.start() + 7))
                    if isinstance(tr, dict):
                        self.trailer.update(tr)
                except PdfSyntax:
                    pass
        if "Root" not in self.trailer:
            for n, e in sorted(self.xref.items()):
                o = self.get(n)
                if isinstance(o, dict) and o.get("Type") == "Catalog":
                    self.trailer["Root"] = Ref(n, e[2])
                if isinstance(o, Stream) and o.dict.get("Type") == "ObjStm":
                    self._index_objstm(n)

    def _index_objstm(self, n):
        st = self.get(n)
        hdr = self._objstm(n, st)
        if hdr:
            for i, (on, _) in enumerate(hdr[0]):
                self.xref.setdefault(on, ("c", n, i))

    # ---- objects
    def parse_indirect(self, off: int):
        lx = Lexer(self.b, off)
        lx.skip_ws()
        m = re.match(rb"(\d+)\s+(\d+)\s+obj", self.b[lx.p:lx.p + 32])
        if not m:
            raise PdfSyntax(f"no 'n g obj' at {off}")
        num, gen = int(m.group(1)), int(m.group(2))
        lx.p += m.end()
        obj = parse_object(lx)
        lx.skip_ws()
        if isinstance(obj, dict) and self.b.startswith(b"stream", lx.p):
            p = lx.p + 6
            if self.b[p:p + 2] == b"\r\n":
                p += 2
            elif self.b[p:p + 1] in (b"\n", b"\r"):
                p += 1
            ln = obj.get("Length")
            if isinstance(ln, Ref):
                ln = self._resolve_length(ln)
            ok = False
            if isinstance(ln, int) and 0 <= ln <= len(self.b) - p:
                q = p + ln
                tail = self.b[q:q + 32]
                ok = re.match(rb"\s*endstream", tail) is not None
            if not ok:
                q = self.b.find(b"endstream", p)
                if q < 0:
                    q = len(self.b)
                    raw_end = q
                else:
                    raw_end = q
                    # strip the EOL before endstream
                    if self.b[q - 2:q] == b"\r\n":
                        raw_end = q - 2
                    elif self.b[q - 1:q] in (b"\n", b"\r"):
                        raw_end = q - 1
                if ln is not None:
                    self.rep.warn(f"object {num}: /Length {ln!r} wrong, stream end found by searching 'endstream'")
                q = raw_end
            obj = Stream(obj, self.b[p:q], p, Ref(num, gen))
            e = self.b.find(b"endstream", q)
            lx.p = e + 9 if e >= 0 else len(self.b)
            lx.skip_ws()
        if self.b.startswith(b"endobj", lx.p):
            lx.p += 6
        return num, gen, obj, lx.p

    def _resolve_length(self, ref):
        e = self.xref.get(ref.num)
        if not e or e[0] != "n" or ref.num in self.resolving:
            return None
        self.resolving.add(ref.num)
        try:
            lx = Lexer(self.b, e[1])
            m = re.match(rb"\s*(\d+)\s+(\d+)\s+obj\s*(\d+)", self.b[e[1]:e[1] + 64])
            return int(m.group(3)) if m else None
        finally:
            self.resolving.discard(ref.num)

    def get(self, num: int):
        if num in self.cache:
            return self.cache[num]
        e = self.xref.get(num)
        obj = None
        if e is None or e[0] == "f":
            return None
        if num in self.resolving:
            return None
        self.resolving.add(num)
        try:
            if e[0] == "n":
                try:
                    off = e[1]
                    try:
                        n2, gen, obj, end = self.parse_indirect(off)
                    except (PdfSyntax, ValueError, IndexError) as ex:
                        alt = self._scanned_offset(num)
                        if alt is None or alt == off:
                            raise
                        self._scan_fix_warn(f"object {num}: xref offset {off} wrong ({ex}); object found by scanning at {alt}")
                        off = alt
                        n2, gen, obj, end = self.parse_indirect(off)
                    if n2 != num:
                        alt = self._scanned_offset(num)
                        if alt is not None and alt != off:
                            self._scan_fix_warn(f"xref for object {num} points at object {n2} (offset {off}); "
                                                f"object {num} found by scanning at {alt}")
                            off = alt
                            n2, gen, obj, end = self.parse_indirect(off)
                        else:
                            self.rep.warn(f"xref for object {num} points at object {n2} (offset {off})")
                    self.cov.mark(off, end - off, f"object {num}")
                    if self.crypt and self.crypt.key and Ref(num, gen) != self.encrypt_ref:
                        obj = self._decrypt_strings(obj, num, gen)
                except (PdfSyntax, ValueError, IndexError) as ex:
                    self.rep.errors.append({"converter": "pdf", "error": f"object {num}: {ex}", "offset": e[1]})
                    obj = None
            else:
                obj = self._from_objstm(e[1], e[2], num)
        finally:
            self.resolving.discard(num)
        self.cache[num] = obj
        return obj

    def find_catalog(self):
        """Ref of a /Type /Catalog object with /Pages among the objects a file scan finds (trailer /Root missing or
        pointing at another object, e.g. pdf.js issue9418 where every xref number is shifted), else None."""
        self._scanned_offset(0)
        for n in sorted(self._scan_index):
            o = self.get(n)
            if isinstance(o, dict) and o.get("Type") == "Catalog" and o.get("Pages") is not None:
                return Ref(n, self.xref.get(n, ("n", 0, 0))[2] if self.xref.get(n, ("",))[0] == "n" else 0)
        return None

    def _scan_fix_warn(self, msg: str):
        """Warn about an xref entry repaired by the scan index — the first 20 listed, the rest only counted."""
        self.scan_fixes += 1
        if self.scan_fixes <= 20:
            self.rep.warn(msg)
        elif self.scan_fixes == 21:
            self.rep.warn("more xref entries were wrong and repaired by scanning (count in xref.entries_repaired_by_scan)")

    def _scanned_offset(self, num: int):
        """Offset of the last 'num gen obj' in the file (index built on first use) — the fallback when an xref entry
        points at garbage or at another object (shifted offsets after an edit, wrong first number of a subsection)."""
        if self._scan_index is None:
            self._scan_index = {}
            for m in re.finditer(rb"(?<![0-9])(\d{1,10})\s+(\d{1,5})\s+obj\b", self.b):
                self._scan_index[int(m.group(1))] = m.start()
                if len(self._scan_index) > MAX_OBJECTS:
                    break
        return self._scan_index.get(num)

    def _decrypt_strings(self, obj, num, gen, depth=0):
        if depth > MAX_DEPTH:
            return obj
        if isinstance(obj, PStr):
            try:
                s = PStr(self.crypt.decrypt(bytes(obj), num, gen, self.crypt.method_of(self.crypt.strf)))
            except FilterError:
                return obj
            s.hexform = obj.hexform
            return s
        if isinstance(obj, list):
            return [self._decrypt_strings(x, num, gen, depth + 1) for x in obj]
        if isinstance(obj, dict):
            return {k: self._decrypt_strings(v, num, gen, depth + 1) for k, v in obj.items()}
        if isinstance(obj, Stream):
            obj.dict = self._decrypt_strings(obj.dict, num, gen, depth + 1)
        return obj

    def _objstm(self, stnum, st):
        if stnum in self.objstm_cache:
            return self.objstm_cache[stnum]
        self.objstm_cache[stnum] = None
        if not isinstance(st, Stream):
            return None
        data = self.decode_stream(st, stnum, st.ref.gen if st.ref else 0)
        if data is None:
            return None
        n, first = _int(st.dict.get("N")), _int(st.dict.get("First"))
        lx = Lexer(data, 0, first)
        pairs = []
        for _ in range(min(n, MAX_OBJECTS)):
            t1, t2 = lx.token(), lx.token()
            if not (t1 and t2 and t1[0] == "num" and t2[0] == "num"):
                break
            pairs.append((int(t1[1]), int(t2[1])))
        self.streams_used.add(stnum)
        self.objstm_cache[stnum] = (pairs, data, first)
        return self.objstm_cache[stnum]

    def _from_objstm(self, stnum, idx, num):
        hdr = self._objstm(stnum, self.get(stnum))
        if not hdr or idx >= len(hdr[0]):
            return None
        pairs, data, first = hdr
        on, off = pairs[idx]
        try:
            return parse_object(Lexer(data, first + off))
        except PdfSyntax as ex:
            self.rep.errors.append({"converter": "pdf", "error": f"object {num} in object stream {stnum}: {ex}"})
            return None

    def r(self, v, depth=0):
        """Resolve references (one level)."""
        while isinstance(v, Ref) and depth < 32:
            v = self.get(v.num)
            depth += 1
        return v

    def rd(self, d, key, default=None):
        if isinstance(d, Stream):
            d = d.dict
        if not isinstance(d, dict):
            return default
        v = self.r(d.get(key))
        return default if v is None else v

    # ---- streams
    def filters(self, st: Stream):
        f = self.r(st.dict.get("Filter"))
        p = self.r(st.dict.get("DecodeParms", st.dict.get("DP")))
        fl = f if isinstance(f, list) else [f] if f else []
        pl = p if isinstance(p, list) else [p] * len(fl) if p else [None] * len(fl)
        fl = [ABBR.get(self.r(x), self.r(x)) for x in fl]
        pl = [self.r(x) if isinstance(self.r(x), dict) else {} for x in pl] + [{}] * len(fl)
        return fl, pl[:len(fl)]

    def decode_stream(self, st: Stream, num=None, gen=0, crypt=True, stop_at_image=True):
        """Decoded bytes, or None when a filter is unsupported/failed (reason in stream_info)."""
        if not isinstance(st, Stream):
            return None
        if num is None and st.ref is not None:
            num, gen = st.ref.num, st.ref.gen
        data = st.raw
        info = self.stream_info.setdefault(num, {})
        if crypt and self.crypt is not None and st.dict.get("Type") != "XRef":
            if self.crypt.key is None:
                info["problem"] = "encrypted (no key)"
                return None
            fl0 = self.r(st.dict.get("Filter"))
            has_crypt = fl0 == "Crypt" or (isinstance(fl0, list) and "Crypt" in fl0)
            # V4+: StmF (embedded files: EFF) unless the stream names its own crypt filter (/Crypt, handled below)
            method = (self.crypt.method if self.crypt.info["V"] < 4 else
                      self.crypt.method_of(self.crypt.eff if st.dict.get("Type") == "EmbeddedFile" else self.crypt.stmf))
            if not has_crypt and method != "Identity":
                if not (st.dict.get("Type") == "Metadata" and not self.crypt.info["encrypt_metadata"]):
                    try:
                        data = self.crypt.decrypt(data, num or 0, gen or 0, method)
                    except FilterError as ex:
                        info["problem"] = f"decrypt: {ex}"
                        return None
        fl, pl = self.filters(st)
        info["filters"] = fl
        for f, parms in zip(fl, pl):
            try:
                if f == "FlateDecode":
                    res = budget.inflate(data, 15)
                    out = bytes(res)
                    if not out and data:
                        res = budget.inflate(data, -15)
                        out = bytes(res)
                    if getattr(res, "truncated", False):
                        budget.note(self.rep, "PDF stream inflate", budget.MAX_INFLATE_STREAM, object=num)
                    data = _predict(out, parms)
                elif f == "LZWDecode":
                    data = _predict(lzw(data, _int(parms.get("EarlyChange"), 1)), parms)
                    budget.charge(len(data))
                elif f == "ASCIIHexDecode":
                    data = ascii_hex(data)
                elif f == "ASCII85Decode":
                    data = ascii85(data)
                elif f == "RunLengthDecode":
                    data = run_length(data)
                elif f == "Crypt":
                    # /DecodeParms << /Name /RC4CF >> picks a /CF entry; no name = Identity (data left as is)
                    if crypt and self.crypt is not None and self.crypt.key is not None:
                        nm = self.r(parms.get("Name")) if isinstance(parms, dict) else None
                        m = self.crypt.method_of(nm or "Identity")
                        if m != "Identity":
                            data = self.crypt.decrypt(data, num or 0, gen or 0, m)
                            info["crypt_filter"] = nm
                    continue
                elif f in IMAGE_FILTERS and stop_at_image:
                    info["image_filter"] = f
                    info["partially_decoded"] = data
                    return None
                else:
                    info["problem"] = f"unsupported filter {f}"
                    return None
            except Exception as ex:  # noqa: BLE001
                info["problem"] = f"{f}: {type(ex).__name__}: {ex}"
                # zlib streams cut short: keep what inflates
                if f == "FlateDecode":
                    try:
                        part = _inflate_partial(data, budget.MAX_INFLATE_STREAM)
                        if part:
                            info["problem"] += f" (partial: {len(part)} bytes recovered)"
                            data = _predict(part, parms)
                            continue
                    except Exception:  # noqa: BLE001
                        pass
                return None
        info["decoded_length"] = len(data)
        return data


def _inflate_partial(data: bytes, limit: int) -> bytes:
    """Inflate a damaged zlib stream as far as it goes (bad distance / checksum / truncation midway): fed in chunks,
    the chunk holding the error byte by byte, so everything before the damage is kept (what poppler/pdf.js show)."""
    import zlib
    for wbits in (15, -15):
        d = zlib.decompressobj(wbits)
        out = []
        n = 0
        pos = 0
        try:
            while pos < len(data) and n < limit:
                chunk = data[pos:pos + 4096]
                try:
                    probe = d.copy()
                    piece = d.decompress(chunk)
                except zlib.error:
                    d = probe
                    for i in range(len(chunk)):
                        try:
                            piece = d.decompress(chunk[i:i + 1])
                        except zlib.error:
                            raise
                        out.append(piece)
                        n += len(piece)
                    break
                out.append(piece)
                n += len(piece)
                pos += 4096
                if d.eof:
                    break
        except zlib.error:
            pass
        res = b"".join(out)[:limit]
        if res:
            return res
    return b""


# ------------------------------------------------------------------ fonts

# ------------------------------------------------------------------ standard-14 metrics

_STD14_W = {}


def std14_name(base) -> str | None:
    """Base font name -> the standard-14 font whose metrics apply (subset prefix stripped; Arial / Helvetica,
    TimesNewRoman / Times, CourierNew / Courier with Bold / Italic / Oblique styles, Symbol, ZapfDingbats); None for
    narrow / condensed variants and unrelated families."""
    if not isinstance(base, str):
        return None
    n = base.split("+", 1)[-1]
    low = n.lower().replace(" ", "")
    if low.startswith("symbol"):
        return "Symbol"
    if "dingbat" in low:
        return "ZapfDingbats"
    if any(k in low for k in ("narrow", "condensed", "compressed", "unicode")):
        return None  # Arial Narrow / Helvetica Condensed / Arial Unicode MS: other advances than the base-14 face
    fam = ("Helvetica" if low.startswith(("helvetica", "arial")) else "Times" if low.startswith(("times", "timesnewroman"))
           else "Courier" if low.startswith(("courier", "couriernew")) else None)
    if fam is None:
        return None
    bold = "bold" in low or "black" in low or "heavy" in low
    ital = "italic" in low or "oblique" in low
    if fam == "Times":
        return "Times-" + ("BoldItalic" if bold and ital else "Bold" if bold else "Italic" if ital else "Roman")
    return fam + ("-BoldOblique" if bold and ital else "-Bold" if bold else "-Oblique" if ital else "")


def std14_widths(name: str) -> dict:
    """{glyph text: advance in 1/1000 em} of a standard-14 font (Adobe Core14 AFMs), parsed on first use."""
    if name not in _STD14_W:
        from . import std14_metrics
        d = {}
        for ln in "".join(std14_metrics.WIDTHS.get(name, ())).split("\n"):
            if "\t" in ln:
                u, w = ln.rsplit("\t", 1)
                d[u.encode("ascii").decode("unicode_escape")] = float(w)
        _STD14_W[name] = d
    return _STD14_W[name]


# ------------------------------------------------------------------ predefined CJK CMaps + Adobe CID collections

_CS_UNI = {
    "UCS2": [(2, 0x0000, 0xFFFF)],
    "UTF16": [(2, 0x0000, 0xD7FF), (2, 0xE000, 0xFFFF), (4, 0xD800DC00, 0xDBFFDFFF)],
    "UTF8": [(1, 0x00, 0x7F), (2, 0xC280, 0xDFBF), (3, 0xE08080, 0xEFBFBF), (4, 0xF0808080, 0xF48FBFBF)],
    "UTF32": [(4, 0x0000, 0x10FFFF)],
}
_PREDEF_UNI = re.compile(r"Uni(?:JIS|JIS2004|JISX0213|JISX02132004|JISPro|GB|CNS|KS|AKR)-(UCS2|UTF16|UTF8|UTF32)(?:-HW)?-[HV]")
_ISO2022 = [(2, 0x2121, 0x7E7E)]
# (name pattern, Python codec, ISO-2022 form (add 0x80 to each byte), codespace)
_PREDEF_LEGACY = [
    (r"(?:78|78ms|83pv|90ms|90msp|90pv|Add|Ext)-RKSJ-[HV]", "cp932", False,
     [(1, 0x00, 0x80), (1, 0xA0, 0xDF), (1, 0xFD, 0xFF), (2, 0x8140, 0x9FFC), (2, 0xE040, 0xFCFC)]),
    (r"(?:78-)?EUC-[HV]", "euc_jp", False, [(1, 0x00, 0x80), (2, 0x8EA0, 0x8EDF), (2, 0xA1A1, 0xFEFE)]),
    (r"(?:78|Add|Ext|NWP|Hojo|Hankaku|Hiragana|Katakana|Roman|WP-Symbol)?-?[HV]", "euc_jp", True, _ISO2022),
    (r"(?:GB|GBpc|GBT|GBTpc)-EUC-[HV]", "gb2312", False, [(1, 0x00, 0x80), (1, 0xFD, 0xFF), (2, 0xA1A1, 0xFEFE)]),
    (r"(?:GB|GBT)-[HV]", "gb2312", True, _ISO2022),
    (r"GBKp?-EUC-[HV]", "gbk", False, [(1, 0x00, 0x80), (2, 0x8140, 0xFEFE)]),
    (r"GBK2K-[HV]", "gb18030", False, [(1, 0x00, 0x80), (2, 0x8140, 0xFEFE), (4, 0x81308130, 0xFE39FE39)]),
    (r"(?:B5|B5pc|ETen-B5|ETenms-B5)-[HV]", "cp950", False, [(1, 0x00, 0x80), (1, 0xFD, 0xFF), (2, 0xA140, 0xFEFE)]),
    (r"HKscs-B5-[HV]", "big5hkscs", False, [(1, 0x00, 0x80), (2, 0x8740, 0xFEFE)]),
    (r"(?:KSC|KSCpc)-EUC-[HV]", "euc_kr", False, [(1, 0x00, 0x80), (2, 0xA1A1, 0xFEFE)]),
    (r"KSCms-UHC(?:-HW)?-[HV]", "cp949", False, [(1, 0x00, 0x80), (2, 0x8141, 0xFEFE)]),
    (r"KSC-[HV]", "euc_kr", True, _ISO2022),
    (r"KSC-Johab-[HV]", "johab", False, [(1, 0x00, 0x80), (2, 0x8441, 0xFFFF)]),
]


def predefined_cmap(name: str):
    """Predefined CJK CMap name -> (kind, codec or UTF form, iso2022, codespace) or None. The text of codes in these
    CMaps is decoded directly (Unicode CMaps by their UTF form, legacy CMaps with the matching Python codec) — the
    code -> CID tables themselves are not built in."""
    if not isinstance(name, str):
        return None
    m = _PREDEF_UNI.fullmatch(name)
    if m:
        return ("unicode", m.group(1), False, _CS_UNI[m.group(1)])
    for pat, codec, iso, cs in _PREDEF_LEGACY:
        if re.fullmatch(pat, name):
            return ("codec", codec, iso, cs)
    return None


_COLLECTIONS = {}


def adobe_collection(ordering: str):
    """Adobe-<ordering> CID -> Unicode (Japan1, GB1, CNS1, Korea1, KR) decoded on first use, else None."""
    if ordering in _COLLECTIONS:
        return _COLLECTIONS[ordering]
    from . import cid_unicode_data
    parts = cid_unicode_data.TABLES.get(ordering)
    m = None
    if parts:
        import base64
        import zlib
        txt = zlib.decompress(base64.b85decode("".join(parts))).decode()
        m = {}
        prev_c, prev_u = -1, 0
        for ln in txt.split("\n"):
            gap, cnt, val = ln.split(",")
            c = prev_c + 1 + int(gap, 16)
            n = int(cnt, 16)
            if n == 0:
                m[c] = "".join(chr(int(h, 16)) for h in val.split("+"))
                prev_c = c
                continue
            u = prev_u + int(val, 16)
            for k in range(n):
                m[c + k] = chr(u + k)
            prev_c, prev_u = c + n - 1, u + n - 1
    _COLLECTIONS[ordering] = m
    return m


class Font:
    def __init__(self, doc: Doc, fd, name):
        self.name = name
        self.doc = doc
        r = doc.r
        self.d = fd if isinstance(fd, dict) else {}
        self.subtype = r(self.d.get("Subtype"))
        self.base = r(self.d.get("BaseFont"))
        self.cmap = None
        self.two_byte = False
        self.codespace = []
        self.widths = {}
        self.default_w = 0.0
        self.table = None
        self.encoding_desc = None
        self.embedded = None
        self.scale = 0.001
        self._df = {}
        self._enc = None
        self._code_cid = None      # embedded CMap: {code bytes: CID}
        self.cid_unicode = {}      # CID -> Unicode guessed from the embedded program (no ToUnicode entry)
        self.code_map = None       # simple TrueType: code -> glyph record from the embedded cmap / post names
        self.cid_glyphs = None     # CID fonts: per-CID glyph records
        self.cid_to_gid_desc = None
        self.width_check = None
        self._code_names = {}      # simple fonts: code -> glyph name (Differences / built-in / StandardEncoding)
        self._tu_codespace = None  # ToUnicode codespace when it disagrees with the Encoding CMap's (reported)
        self._tu_base = None       # ToUnicode 'usecmap' of an Adobe-<Ordering>-UCS2 CMap: that table
        self.predef = None         # Type0 with a predefined CJK CMap: (kind, codec, iso2022, codespace)
        self.collection = None     # Type0: Adobe character collection (CIDSystemInfo Registry Adobe) with a CID table
        self.collection_name = None
        enc = r(self.d.get("Encoding"))
        self._enc = enc
        tu = r(self.d.get("ToUnicode"))
        if isinstance(tu, Stream):
            data = doc.decode_stream(tu)
            if data is not None:
                try:
                    self.cmap = parse_cmap(data)
                    self.codespace = self.cmap["codespace"]
                    um = re.fullmatch(r"Adobe-(Japan1|GB1|CNS1|Korea1|KR)-UCS2", self.cmap.get("usecmap") or "")
                    if um:  # ToUnicode built on Adobe's CID -> Unicode CMap: codes it does not list come from that table
                        self._tu_base = adobe_collection(um.group(1))
                    if tu.ref:
                        doc.streams_used.add(tu.ref.num)
                except Exception as ex:  # noqa: BLE001
                    doc.rep.warn(f"font {name}: ToUnicode CMap: {ex}")
        if self.subtype == "Type0":
            self.two_byte = True
            self.encoding_desc = enc if isinstance(enc, str) else "embedded CMap" if isinstance(enc, Stream) else None
            desc = r(self.d.get("DescendantFonts"))
            df = r(desc[0]) if isinstance(desc, list) and desc else {}
            df = df if isinstance(df, dict) else {}
            self.cid_subtype = r(df.get("Subtype"))
            self._df = df
            self.default_w = _num(r(df.get("DW")), 1000.0)
            W = r(df.get("W"))
            if isinstance(W, list):
                i = 0
                n = 0
                while i < len(W) - 1 and n < 200_000:
                    a, b = r(W[i]), r(W[i + 1])
                    if isinstance(b, list):
                        for j, w in enumerate(b):
                            self.widths[_int(a) + j] = _num(r(w))
                        i += 2
                        n += len(b)
                    elif i + 2 < len(W):
                        for c in range(_int(a), min(_int(b), _int(a) + 65536) + 1):
                            self.widths[c] = _num(r(W[i + 2]))
                        i += 3
                        n += 1
                    else:
                        break
            self.fd = r(df.get("FontDescriptor"))
            if isinstance(enc, Stream):
                # embedded CMap stream: report its name and take its codespace for code splitting
                cname = r(enc.dict.get("CMapName"))
                data = doc.decode_stream(enc)
                ecs = []
                if data is not None:
                    try:
                        ec = parse_cmap(data)
                        ecs = ec["codespace"]
                        if ec.get("cid"):
                            self._code_cid = ec["cid"]
                        base_pre = predefined_cmap(ec.get("usecmap"))
                        if base_pre:  # embedded CMap on top of a predefined one ('usecmap'): its codespace + text
                            ecs = list(ecs) + [r_ for r_ in base_pre[3] if r_ not in ecs]
                            if not self._code_cid:
                                self.predef = base_pre
                        if not cname:
                            m = re.search(rb"/CMapName\s*/([^\s/\[\]<>(){}]+)", data)
                            cname = m.group(1).decode("latin-1") if m else None
                    except Exception as ex:  # noqa: BLE001
                        doc.rep.warn(f"font {name}: embedded CMap: {ex}")
                if enc.ref:
                    doc.streams_used.add(enc.ref.num)
                if ecs:
                    if self.codespace and self.codespace != ecs:
                        self._tu_codespace = self.codespace
                    self.codespace = ecs
                self.encoding_desc = f"embedded CMap {cname or '(unnamed)'}"
                if not self.cmap:
                    self.encoding_desc += " (no ToUnicode — codes shown as CIDs)"
            elif enc in ("Identity-H", "Identity-V"):
                # the Encoding CMap splits the codes, not the ToUnicode CMap (whose codespace is often bogus, e.g.
                # <00>-<FF> + <0100>-<FFFF> while every code is 2 bytes)
                if self.codespace and self.codespace != [(2, 0, 0xFFFF)]:
                    self._tu_codespace = self.codespace
                self.codespace = [(2, 0, 0xFFFF)]
            else:
                self.predef = predefined_cmap(enc)
                if self.predef:
                    self.codespace = self.predef[3]
                    if not self.cmap:
                        how = (f"{self.predef[1]} code units" if self.predef[0] == "unicode"
                               else f"the {self.predef[1]} codec")
                        self.encoding_desc = f"{enc} (predefined CMap, no ToUnicode — text decoded from {how})"
                elif not self.cmap:
                    self.encoding_desc = f"{enc} (predefined CMap, no ToUnicode — codes shown as CIDs)"
            csi = r(df.get("CIDSystemInfo"))
            if isinstance(csi, dict):
                reg, ordg = text_string(r(csi.get("Registry"))), text_string(r(csi.get("Ordering")))
                if reg and ordg:
                    self.collection_name = f"{reg}-{ordg}-{_int(r(csi.get('Supplement')))}"
                if reg == "Adobe" and ordg in ("Japan1", "GB1", "CNS1", "Korea1", "KR") and not self.predef:
                    try:
                        self.collection = adobe_collection(ordg)
                    except Exception as ex:  # noqa: BLE001
                        doc.rep.warn(f"font {name}: Adobe-{ordg} CID table not loaded: {type(ex).__name__}: {ex}")
        else:
            self.fd = r(self.d.get("FontDescriptor"))
            fc = _int(r(self.d.get("FirstChar")))
            ws = r(self.d.get("Widths"))
            if isinstance(ws, list):
                for i, w in enumerate(ws[:256]):
                    self.widths[fc + i] = _num(r(w))
            if self.subtype == "Type3":
                fm = r(self.d.get("FontMatrix"))
                if isinstance(fm, list) and fm:
                    self.scale = abs(_num(r(fm[0]), 0.001))
            base_name = None
            diffs = None
            if isinstance(enc, str):
                base_name = enc
            elif isinstance(enc, dict):
                base_name = r(enc.get("BaseEncoding"))
                diffs = r(enc.get("Differences"))
            std14 = str(self.base or "").split("+")[-1]
            if base_name is None:
                base_name = ("Symbolic (built-in)" if std14.startswith(("Symbol", "ZapfDingbats")) else "StandardEncoding")
            self.table = std_table(base_name if isinstance(base_name, str) else "StandardEncoding")
            if base_name == "Symbolic (built-in)":
                self.table = builtin_std14_table("Symbol" if std14.startswith("Symbol") else "ZapfDingbats")
            self.encoding_desc = base_name
            self._diffs = diffs
            self._base_given = isinstance(enc, str) or (isinstance(enc, dict) and enc.get("BaseEncoding") is not None)
            self._apply_diffs()
        self.width_guessed = False  # set once a glyph width had to be guessed (word-gap threshold loosened)
        self.std14 = std14_name(self.base) if self.subtype in ("Type1", "TrueType", "MMType1") else None
        self.has_widths = bool(self.widths) and not self.two_byte
        self.missing_w = (_num(r(self.fd.get("MissingWidth")), 0.0) if isinstance(self.fd, dict) else 0.0)
        self.program = None
        self.builtin_encoding = None
        if isinstance(self.fd, dict):
            for k in ("FontFile", "FontFile2", "FontFile3"):
                if self.fd.get(k) is not None:
                    st = r(self.fd.get(k))
                    sub = r(st.dict.get("Subtype")) if isinstance(st, Stream) else None
                    self.embedded = {"FontFile": "Type1", "FontFile2": "TrueType", "FontFile3": sub or "CFF"}[k]
                    try:
                        self.program = embedded_font_program(doc, self, k, self.fd.get(k), st, sub)
                    except Exception as ex:  # noqa: BLE001 — never let a broken font program stop the PDF
                        doc.rep.warn(f"font {name}: embedded {k} not converted: {type(ex).__name__}: {ex}")
                        self.program = {"key": k, "problem": f"{type(ex).__name__}: {ex}"}
                    break
        self._use_builtin_encoding()
        if self.program and self.program.get("_glyph_info"):
            try:
                if self.two_byte:
                    self._cid_program_maps(self.program["_glyph_info"])
                elif self.subtype != "Type3":
                    self._simple_program_maps(self.program["_glyph_info"])
            except Exception as ex:  # noqa: BLE001 — glyph maps are extra information; never fail the font
                doc.rep.warn(f"font {name}: glyph map from the embedded program not built: {type(ex).__name__}: {ex}")

    def _apply_diffs(self):
        r = self.doc.r
        diffs = getattr(self, "_diffs", None)
        self._diff_names = {}
        if isinstance(diffs, list):
            code = 0
            nd = 0
            for x in diffs:
                x = r(x)
                if isinstance(x, int):
                    code = x
                elif isinstance(x, str) and 0 <= code < 256:
                    u = glyph_to_unicode(x)
                    if u is None and "dingbat" in str(self.base or "").lower():
                        u = _zapf().get(x)
                    if u is None:
                        u = _code_named_glyph(x, code)
                    self.table[code] = u if u is not None else "\ufffd"
                    self._diff_names[code] = x
                    code += 1
                    nd += 1
            self.encoding_desc = f"{self.encoding_desc} + {nd} Differences"

    def _use_builtin_encoding(self):
        """Embedded Type 1 / CFF program with its own (custom) Encoding: record glyph name -> code(s); when the PDF gives
        no base encoding (no /Encoding or no /BaseEncoding) that built-in encoding is the base the Differences apply to
        (PDF 32000 9.6.6.2), so the text table is rebuilt from it."""
        prog = self.program
        if not prog or not prog.get("builtin_map"):
            return
        bm = prog["builtin_map"]  # {code: glyph name}
        g2c = {}
        for c, nm in bm.items():
            g2c.setdefault(nm, []).append(c)
        self.builtin_encoding = {nm: (cs[0] if len(cs) == 1 else cs) for nm, cs in g2c.items()}
        if self.table is None or self.subtype == "Type3" or getattr(self, "_base_given", True):
            return
        tbl = ["\ufffd"] * 256
        for c, nm in bm.items():
            if 0 <= c < 256:
                u = glyph_to_unicode(nm)
                if u is None and "dingbat" in str(self.base or "").lower():
                    u = _zapf().get(nm)
                if u is None:
                    u = _code_named_glyph(nm, c)
                tbl[c] = u if u is not None else "\ufffd"
        self.table = tbl
        self.encoding_desc = f"built-in encoding of the embedded {prog.get('kind', 'font')} ({len(bm)} codes)"
        self._apply_diffs()

    # ---- embedded program glyph maps (TrueType cmap / post names, CFF charset, CIDToGIDMap) + width cross-check
    def _flags(self) -> int:
        return _int(self.doc.r(self.fd.get("Flags"))) if isinstance(self.fd, dict) else 0

    def _simple_program_maps(self, gi: dict):
        """Simple fonts with an embedded program: code -> glyph (gid, name, Unicode) records.
        TrueType follows PDF 32000 9.6.6.4: symbolic fonts / fonts without /Encoding look codes up in the (3,0) cmap
        (code, 0xF000 + code, 0xF100 + code, 0xF200 + code) else the (1,0) cmap; nonsymbolic fonts with an encoding map
        code -> character (encoding) -> (3,1) cmap. The glyph's Unicode comes from its post / CFF glyph name, else from
        the program's Unicode cmap. Without a ToUnicode CMap these Unicode values are used for text: for every code
        when the PDF gives no /Encoding, otherwise only for codes the encoding left unmapped (U+FFFD)."""
        cm = gi.get("cmaps") or {}
        enc_given = self._enc is not None
        symbolic = bool(self._flags() & 4)
        recs = {}
        if self.subtype == "TrueType" or (gi.get("sfnt") and cm and not gi.get("cff")):
            c31 = cm.get((3, 1)) or cm.get((0, 3)) or cm.get((0, 4))
            for c in range(256):
                gid, via = None, None
                if not symbolic and enc_given and c31 and self.table is not None:
                    u = self.table[c]
                    if u and u != "\ufffd" and len(u) == 1 and c31.get(ord(u)):
                        gid, via = c31[ord(u)], "encoding -> (3,1) cmap"
                dn = getattr(self, "_diff_names", {}).get(c)
                if gid is None and dn and dn in (gi.get("gid_of") or {}):
                    gid, via = gi["gid_of"][dn], "Differences glyph name (post table)"
                if gid is None and (3, 0) in cm:
                    for off in (0, 0xF000, 0xF100, 0xF200):
                        if cm[(3, 0)].get(off + c):
                            gid, via = cm[(3, 0)][off + c], "(3,0) cmap" if not off else f"(3,0) cmap U+{off + c:04X}"
                            break
                if gid is None and (1, 0) in cm and cm[(1, 0)].get(c):
                    gid, via = cm[(1, 0)][c], "(1,0) cmap"
                if gid is None and (symbolic or not enc_given) and c31 and c31.get(c):
                    gid, via = c31[c], "(3,1) cmap by code"
                if gid:
                    recs[c] = {"gid": gid, "via": via}
        else:
            # Type 1 / CFF: code -> glyph name (Differences, built-in encoding, StandardEncoding) -> gid by name
            from .cff_data import STANDARD_ENCODING
            gid_of = gi.get("gid_of") or {}
            bm = (self.program or {}).get("builtin_map") or {}
            base_std = self.encoding_desc is None or str(self.encoding_desc).startswith(("StandardEncoding", "built-in"))
            for c in range(256):
                nm = self._diff_names.get(c) if hasattr(self, "_diff_names") else None
                via = "Differences" if nm else None
                if nm is None and bm.get(c) and not getattr(self, "_base_given", True):
                    nm, via = bm[c], "built-in encoding"
                if nm is None and base_std and not isinstance(self._enc, str) and STANDARD_ENCODING[c] != ".notdef":
                    nm, via = STANDARD_ENCODING[c], "StandardEncoding"
                if nm and nm in gid_of:
                    recs[c] = {"gid": gid_of[nm], "via": via}
        if not recs:
            return
        filled = 0
        for c, rr in recs.items():
            g = rr["gid"]
            nm = gi["names"].get(g)
            if nm:
                rr["glyph"] = nm
            u, how = _program_unicode(gi, g)
            if u:
                rr["unicode"] = u
                rr["unicode_from"] = how
            adv = gi["adv"].get(g)
            if adv is not None:
                rr["program_advance"] = round(adv, 3)
            if c in self.widths:
                rr["pdf_width"] = self.widths[c]
            if u and not self.cmap and self.table is not None and self.subtype == "TrueType" and \
                    (not enc_given or self.table[c] == "\ufffd") and self.table[c] != u:
                self.table[c] = u
                filled += 1
        self.code_map = {c: recs[c] for c in sorted(recs)}
        if filled:
            self.encoding_desc = (f"{self.encoding_desc or 'none'}; {filled} codes from the embedded TrueType cmap / glyph names")
        self.width_check = _width_check({c: (self.widths[c], r_.get("program_advance")) for c, r_ in recs.items()
                                         if c in self.widths}, "code")

    def _cid_program_maps(self, gi: dict):
        """Type 0 fonts: CID -> GID (CIDToGIDMap for CIDFontType2, CFF charset for CID-keyed CIDFontType0), per-CID
        glyph records (glyph name, Unicode guess from the program, /W width vs program advance)."""
        r = self.doc.r
        df = self._df
        ng = gi.get("num_glyphs") or 0
        c2g = None
        if self.cid_subtype == "CIDFontType2" or (gi.get("sfnt") and not gi.get("cff")):
            m = r(df.get("CIDToGIDMap"))
            if isinstance(m, Stream):
                data = self.doc.decode_stream(m)
                if data is None:
                    self.doc.rep.warn(f"font {self.name}: CIDToGIDMap stream not decoded; Identity assumed")
                else:
                    if m.ref:
                        self.doc.streams_used.add(m.ref.num)
                    n = min(len(data) // 2, MAX_CID_RECORDS)
                    vals = struct.unpack_from(f">{n}H", data, 0)
                    c2g = {cid: g for cid, g in enumerate(vals) if g or cid == 0}
                    self.cid_to_gid_desc = f"stream ({len(data) // 2} CIDs, {len(c2g)} mapped)"
                    if len(data) % 2:
                        self.doc.rep.warn(f"font {self.name}: CIDToGIDMap stream has an odd length ({len(data)})")
            elif m is not None and m != "Identity":
                self.doc.rep.warn(f"font {self.name}: CIDToGIDMap {m!r} is neither /Identity nor a stream; Identity assumed")
            if c2g is None:
                c2g = {g: g for g in range(min(ng, MAX_CID_RECORDS))}
                self.cid_to_gid_desc = "Identity" + ("" if m == "Identity" else " (default, no CIDToGIDMap)")
        elif gi.get("cid_to_gid"):
            c2g = dict(gi["cid_to_gid"])
            self.cid_to_gid_desc = f"CFF charset ({len(c2g)} CIDs)"
        else:
            c2g = {g: g for g in range(min(ng, MAX_CID_RECORDS))}
            self.cid_to_gid_desc = "CID = GID (the embedded CFF is not CID-keyed)"
        recs = []
        for cid in sorted(c2g)[:MAX_CID_RECORDS]:
            g = c2g[cid]
            rr = {"cid": cid, "gid": g}
            nm = gi["names"].get(g)
            if nm:
                rr["glyph"] = nm
            u, how = _program_unicode(gi, g)
            if u:
                rr["unicode"] = u
                rr["unicode_from"] = how
                self.cid_unicode[cid] = u
            if cid in self.widths:
                rr["pdf_width"] = self.widths[cid]
            adv = gi["adv"].get(g)
            if adv is not None:
                rr["program_advance"] = round(adv, 3)
            if g >= ng > 0:
                rr["problem"] = f"GID {g} beyond the program's {ng} glyphs"
            recs.append(rr)
        self.cid_glyphs = recs
        if len(c2g) > MAX_CID_RECORDS:
            self.doc.rep.warn(f"font {self.name}: only the first {MAX_CID_RECORDS} of {len(c2g)} CIDs listed")
        self.width_check = _width_check({cid: (w, gi["adv"].get(c2g[cid])) for cid, w in self.widths.items() if cid in c2g},
                                        "cid")
        if self.cid_unicode and not self.cmap:
            enc = self._enc
            if self._code_cid is None and enc not in ("Identity-H", "Identity-V"):
                self.encoding_desc = f"{self.encoding_desc}; code -> CID unknown for this CMap, program Unicode not used"
                self.cid_unicode = {}
            else:
                self.encoding_desc = (f"{str(self.encoding_desc).replace(' — codes shown as CIDs', '')}; Unicode from the embedded "
                                      f"program for {len(self.cid_unicode)} CIDs")

    def code_to_cid(self, c: bytes) -> int | None:
        if self._code_cid is not None:
            return self._code_cid.get(c)
        if self._enc in ("Identity-H", "Identity-V"):
            return int.from_bytes(c, "big")
        return None

    def codes(self, s: bytes):
        if not self.two_byte:
            return [bytes([c]) for c in s]
        if self.codespace:
            out = []
            i = 0
            lens = sorted({c[0] for c in self.codespace})
            while i < len(s):
                for L in lens:
                    v = int.from_bytes(s[i:i + L], "big")
                    if any(cl == L and lo <= v <= hi for cl, lo, hi in self.codespace) and i + L <= len(s):
                        out.append(s[i:i + L])
                        i += L
                        break
                else:
                    out.append(s[i:i + 2])
                    i += 2
            return out
        return [s[i:i + 2] for i in range(0, len(s), 2)]

    def decode(self, s: bytes):
        """-> list of (unicode, width_in_text_space, is_space)"""
        out = []
        for c in self.codes(s):
            code = int.from_bytes(c, "big")
            u = None
            if self.cmap and c in self.cmap["map"]:
                u = self.cmap["map"][c]
            elif self.cmap and self._tu_by_int().get((code, len(c))) is not None:
                u = self._tu_by_int()[(code, len(c))]
            elif self._tu_base is not None and code in self._tu_base:
                u = self._tu_base[code]
            elif self.table is not None:
                u = self.table[code & 0xFF]
            elif self.predef is not None:
                u = self._predef_text(c, code)
            elif self.two_byte:
                cid = self.code_to_cid(c)
                u = self.cid_unicode.get(cid) if self.cid_unicode else None
                if u is None and self.collection:
                    u = self.collection.get(cid)
                if u is None:
                    u = "\ufffd"
            if u == "\ufffd" and code == 32 and len(c) == 1:
                u = " "  # code 32 without a glyph / named .notdef: drawn as (word-spaced) blank by every viewer
            wkey = code
            if self.two_byte and self._code_cid is not None:  # /W is indexed by CID: map the code through the embedded CMap
                cid = self._code_cid.get(c)
                wkey = cid if cid is not None else code
            elif self.predef is not None:
                # code -> CID tables of predefined CMaps are not built in: ASCII in the Unicode CMaps and single-byte
                # codes of the legacy CMaps take the width of CID code - 31 (the roman CIDs 1-95 of every Adobe
                # collection) when /W has it, else half the default width; other codes the default width
                wkey = None
                if (len(c) == 1 or (self.predef[0] == "unicode" and code < 0x7F)) and 0x20 <= code < 0x7F:
                    wkey = code - 31 if code - 31 in self.widths else -1
            if wkey == -1:
                w = self.default_w / 2
            elif not self.two_byte and wkey not in self.widths:
                w = self._simple_fallback_width(code, u)
            else:
                w = self.widths.get(wkey, self.default_w if self.two_byte else 0.0)
            if not w:
                w = 500.0 if not self.two_byte else 1000.0
                self.width_guessed = True
            out.append((u or "", w * self.scale, len(c) == 1 and code == 32))
        return out

    def _simple_fallback_width(self, code: int, u: str) -> float:
        """Width of a simple-font code missing from /Widths: the descriptor's MissingWidth when /Widths exists,
        else the embedded program's advance, else the standard-14 AFM width of the glyph (fonts that omit /Widths,
        Arial/TimesNewRoman/CourierNew aliases included), else 0 (the caller then guesses 500)."""
        if self.has_widths and self.missing_w:
            return self.missing_w
        if self.code_map and code in self.code_map:
            adv = self.code_map[code].get("program_advance")
            if adv:
                return float(adv)
        if self.std14 and u:
            ws = std14_widths(self.std14)
            w = ws.get(u)
            if w is None and len(u) > 1:
                w = sum(ws.get(ch, 0.0) for ch in u) or None
            if w is not None:
                return w
        return self.missing_w

    def _tu_by_int(self) -> dict:
        """ToUnicode entries whose source code has another byte length than the font's codes (<29> vs <0029>):
        {(code value, code length): text}, built once; only keys that do not collide with a real entry."""
        t = getattr(self, "_tu_int", None)
        if t is None:
            t = {}
            lens = {n for n, _, _ in self.codespace} or {1, 2}
            for k, v in self.cmap["map"].items():
                for n in lens:
                    if n != len(k) and (len(k) < n or k[:len(k) - n].strip(b"\0") == b""):
                        kk = int.from_bytes(k, "big").to_bytes(n, "big") if int.from_bytes(k, "big") < 256 ** n else None
                        if kk is not None and kk not in self.cmap["map"]:
                            t.setdefault((int.from_bytes(k, "big"), n), v)
            self._tu_int = t
        return t

    def _predef_text(self, c: bytes, code: int) -> str:
        kind, form, iso, _ = self.predef
        try:
            if kind == "unicode":
                if form == "UCS2" or form == "UTF32":
                    return chr(code) if code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else "\ufffd"
                return c.decode("utf-16-be" if form == "UTF16" else "utf-8")
            if iso:
                c = bytes(b | 0x80 for b in c)
            return c.decode(form)
        except (UnicodeDecodeError, ValueError, LookupError):
            return "\ufffd"

    def type3_em(self) -> float:
        """text-space em of one unit of font size: 1 for normal fonts; for Type3 the FontMatrix scale times the
        FontBBox height (glyph space has no fixed 1000-unit em), falling back to FontMatrix * 1000"""
        if self.subtype != "Type3":
            return 1.0
        r = self.doc.r
        bb = r(self.d.get("FontBBox"))
        try:
            hgt = abs(float(r(bb[3])) - float(r(bb[1])))
        except Exception:
            hgt = 0.0
        return self.scale * (hgt if hgt > 0 else 1000.0)

    def describe(self):
        d = {"resource": self.name, "base_font": self.base, "subtype": self.subtype,
             "encoding": self.encoding_desc, "to_unicode": bool(self.cmap),
             "embedded": self.embedded or False,
             "descendant": getattr(self, "cid_subtype", None)}
        if self._tu_codespace:
            d["to_unicode_codespace_ignored"] = [[n, f"{lo:0{2 * n}X}", f"{hi:0{2 * n}X}"] for n, lo, hi in self._tu_codespace]
        if self.collection_name:
            d["cid_system_info"] = self.collection_name
            if self.collection and not self.cmap:
                d["cid_unicode_fallback"] = f"Adobe {self.collection_name.split('-')[1]} CID -> Unicode table"
        if self.predef:
            d["predefined_cmap"] = {"kind": self.predef[0], "decoded_with": self.predef[1],
                                    "codespace": [[n, f"{lo:0{2 * n}X}", f"{hi:0{2 * n}X}"] for n, lo, hi in self.predef[3]]}
        if self.program:
            d["font_program"] = {("used_by" if k == "fonts" else k): v for k, v in self.program.items()
                                 if k not in ("builtin_map", "report") and not k.startswith("_")}
        if self.builtin_encoding:
            d["builtin_encoding"] = self.builtin_encoding
        if getattr(self, "found_in", None) is not None:
            d["used_in_text"] = False
            d["found_in"] = self.found_in
        if self.code_map:
            d["code_map"] = {str(c): v for c, v in self.code_map.items()}
        if self.cid_to_gid_desc:
            d["cid_to_gid"] = self.cid_to_gid_desc
        if self.cid_glyphs is not None:
            d["cid_glyphs"] = self.cid_glyphs
        if self.width_check:
            d["width_check"] = self.width_check
        return d


MAX_CID_RECORDS = 65536
MD_CID_GLYPHS = 2000
MAX_WIDTH_MISMATCHES = 200
_GENERIC_GLYPH = re.compile(r"(?:\.notdef|\.null|nonmarkingreturn|(?:cid|gid|glyph|index)\d+|U\+[0-9A-F]{4,6})")


def _program_unicode(gi: dict, gid: int):
    """Unicode for one glyph of an embedded program: its glyph name (post table / CFF charset / Type 1 CharStrings)
    through the glyph-name table, else the program's own Unicode cmap. -> (text, source) or (None, None)."""
    nm = gi["names"].get(gid)
    if nm and not _GENERIC_GLYPH.fullmatch(nm):
        u = glyph_to_unicode(nm)
        if u:
            return u, "glyph name"
    u = gi.get("uni_rev", {}).get(gid)
    if u:
        return u, "program Unicode cmap"
    return None, None


def _width_check(pairs: dict, key: str):
    """{code or CID: (PDF width, program advance in 1/1000 em)} -> summary; differences above 1 unit are listed as
    information (PDF widths win for layout; a mismatch usually means a re-encoded / substituted program)."""
    if not pairs:
        return None
    out = {"pdf_widths": len(pairs), "compared": 0, "matching": 0, "mismatching": 0, "no_program_glyph": 0}
    mm = []
    for k in sorted(pairs):
        w, a = pairs[k]
        if a is None:
            out["no_program_glyph"] += 1
            continue
        out["compared"] += 1
        if abs(float(w) - float(a)) <= 1.0:
            out["matching"] += 1
        else:
            out["mismatching"] += 1
            if len(mm) < MAX_WIDTH_MISMATCHES:
                mm.append({key: k, "pdf_width": w, "program_advance": round(float(a), 3)})
    if mm:
        out["mismatches"] = mm
    out["note"] = "program advances scaled to 1/1000 em; |difference| <= 1 counts as matching; PDF widths are used for layout"
    return out


def _glyph_info(data: bytes, child) -> dict:
    """Glyph-level facts of an embedded font program for the PDF font: gid -> name, gid -> advance (1/1000 em),
    raw cmap subtables {(platform, encoding): {code: gid}}, gid -> Unicode from the best Unicode cmap, CID -> GID
    from a CID-keyed CFF charset."""
    from . import fonts as F
    cd = child.data if isinstance(child.data, dict) else {}
    gi = {"names": {}, "adv": {}, "cmaps": {}, "uni_rev": {}}
    gl = (cd.get("glyphs") or {}).get("list") or []
    upem = (cd.get("head") or {}).get("unitsPerEm") or 0
    cff = cd.get("cff") if isinstance(cd.get("cff"), dict) else {}
    fm = (cff.get("top_dict") or {}).get("FontMatrix")
    cff_scale = 1000.0 * fm[0] if isinstance(fm, list) and fm and isinstance(fm[0], (int, float)) and fm[0] else 1.0
    fdm = {tuple(f.get("FontMatrix") or ()) for f in cff.get("fd_array") or []}
    if len(fdm) == 1 and next(iter(fdm)) and isinstance(next(iter(fdm))[0], (int, float)):
        # CID-keyed CFF: glyph space = FDArray FontMatrix x Top DICT FontMatrix (default 0.001)
        top0 = fm[0] if isinstance(fm, list) and fm and isinstance(fm[0], (int, float)) and fm[0] else 0.001
        cff_scale = 1000.0 * next(iter(fdm))[0] * top0 / 0.001
    t1 = cd.get("type1") if isinstance(cd.get("type1"), dict) else {}
    t1m = t1.get("FontMatrix") or (t1.get("font_dict") or {}).get("FontMatrix") if t1 else None
    if isinstance(t1m, list) and t1m and isinstance(t1m[0], (int, float)) and t1m[0]:
        cff_scale = 1000.0 * t1m[0]
    for rr in gl:
        g = rr.get("gid")
        if not isinstance(g, int):
            continue
        if rr.get("name"):
            gi["names"][g] = str(rr["name"])
        if rr.get("advance") is not None and upem:
            gi["adv"][g] = float(rr["advance"]) * 1000.0 / upem
        elif rr.get("width") is not None:
            gi["adv"][g] = float(rr["width"]) * cff_scale
    if not gl and upem:
        for mt in (cd.get("hmtx") or {}).get("metrics") or []:
            gi["adv"][mt["gid"]] = float(mt["advance"]) * 1000.0 / upem
    gi["num_glyphs"] = (cd.get("maxp") or {}).get("numGlyphs") or len(gl)
    gi["cff"] = bool(cff)
    if cff.get("cid_keyed"):
        c2g = {}
        for g, nm in gi["names"].items():
            m = re.fullmatch(r"cid(\d+)", nm)
            if m:
                c2g.setdefault(int(m.group(1)), g)
        c2g.setdefault(0, 0)
        gi["cid_to_gid"] = c2g
    if data[:4] in (b"\0\1\0\0", b"true", b"OTTO") and len(data) >= 12:
        gi["sfnt"] = True
        try:
            _v, _dirs, tables = F.parse_sfnt(data, 0, Report("font", "font"), None)
        except (struct.error, IndexError, ValueError):
            tables = {}
        post = tables.get("post")
        if post and len(post) >= 32:
            try:
                _d, pn = F.dec_post(post, gi["num_glyphs"])
            except (struct.error, IndexError, ValueError):
                pn = {}
            if pn:
                for g, nm in pn.items():
                    gi["names"][g] = nm
            elif not cff:
                gi["names"] = {}  # glyf fonts without post names: the converter's U+XXXX labels are not glyph names
        elif not cff:
            gi["names"] = {}
        cm = tables.get("cmap")
        if cm and len(cm) >= 4:
            try:
                n = struct.unpack_from(">H", cm, 2)[0]
                for i in range(min(n, 64)):
                    pid, eid, off = struct.unpack_from(">HHI", cm, 4 + 8 * i)
                    try:
                        _fmt, codes = F._cmap_codes(cm, off)
                    except (struct.error, IndexError, ValueError):
                        codes = None
                    if codes and (pid, eid) not in gi["cmaps"]:
                        gi["cmaps"][(pid, eid)] = codes
            except (struct.error, IndexError):
                pass
        for key in ((3, 10), (0, 4), (0, 6), (3, 1), (0, 3), (0, 2), (0, 1), (0, 0)):
            codes = gi["cmaps"].get(key)
            if codes:
                for c in sorted(codes, key=lambda c: (0xE000 <= c <= 0xF8FF, c)):
                    if 0 < c <= 0x10FFFF and not 0xD800 <= c <= 0xDFFF:
                        gi["uni_rev"].setdefault(codes[c], chr(c))
                break
    gi["gid_of"] = {}
    for g in sorted(gi["names"], reverse=True):
        gi["gid_of"][gi["names"][g]] = g
    return gi


_FONTFILE_KIND = {"FontFile": "Type 1 (FontFile)", "FontFile2": "TrueType (FontFile2)"}
_FONTFILE3_EXT = {"Type1C": ".cff", "CIDFontType0C": ".cff", "OpenType": ".otf"}


def embedded_font_program(doc: Doc, font: Font, key: str, ref, st, sub) -> dict:
    """Decode one FontFile / FontFile2 / FontFile3 stream and convert it with the font converters as a child report.
    Identical programs (same stream object, or same decoded bytes) are converted once and shared."""
    num = ref.num if isinstance(ref, Ref) else None
    obj = repr(ref) if isinstance(ref, Ref) else None
    kind = _FONTFILE_KIND.get(key) or f"{sub or 'unknown subtype'} (FontFile3)"
    who = f"{font.name} ({font.base})" if font.base else str(font.name)
    base = {"key": key, "kind": kind, "object": obj}
    if sub is not None:
        base["stream_subtype"] = sub
    if num is not None and ("obj", num) in doc.font_program_keys:
        e = doc.font_programs[doc.font_program_keys[("obj", num)]]
        e["fonts"].append(who)
        return e
    if not isinstance(st, Stream):
        doc.rep.warn(f"font {who}: {key} {obj or ''} is {'missing' if st is None else 'not a stream'}; no font program")
        return dict(base, problem="missing" if st is None else f"not a stream ({type(st).__name__})")
    data = doc.decode_stream(st)
    if data is None:
        why = doc.stream_info.get(num, {}).get("problem", "undecodable")
        doc.rep.warn(f"font {who}: {key} {obj or ''} could not be decoded ({why}); stream kept raw")
        return dict(base, problem=f"stream not decoded: {why}")
    if not data:
        doc.rep.warn(f"font {who}: {key} {obj or ''} decodes to 0 bytes")
        return dict(base, problem="empty stream")
    if num is not None:
        doc.streams_used.add(num)
    h = hashlib.sha256(data).hexdigest()
    if ("sha", h) in doc.font_program_keys:
        i = doc.font_program_keys[("sha", h)]
        e = doc.font_programs[i]
        e["fonts"].append(who)
        e.setdefault("objects", [e["object"]]).append(obj)
        if num is not None:
            doc.font_program_keys[("obj", num)] = i
        return e
    dd = st.dict
    e = dict(base, decoded_length=len(data), sha256=h, fonts=[who], base_font=font.base, font_subtype=font.subtype)
    for k in ("Length1", "Length2", "Length3"):
        if dd.get(k) is not None:
            e[k.lower()] = _int(doc.r(dd.get(k)))
    if key == "FontFile3" and sub not in _FONTFILE3_EXT:
        doc.rep.warn(f"font {who}: FontFile3 /Subtype {sub} unknown; the font converters sniff the data")
    ext = ".t1" if key == "FontFile" else ".ttf" if key == "FontFile2" else _FONTFILE3_EXT.get(sub, ".bin")
    # data that does not look like the declared kind: say so (the converter still sniffs the real content)
    head = data[:8]
    looks = {"FontFile": head[:2] == b"%!" or head[:2] == b"\x80\x01", "FontFile2": head[:4] in (b"\0\1\0\0", b"true", b"ttcf", b"OTTO"),
             ".cff": head[:1] == b"\x01", ".otf": head[:4] in (b"OTTO", b"\0\1\0\0", b"true")}
    lk = looks.get(key) if key != "FontFile3" else looks.get(ext)
    if lk is False:
        e["problem"] = f"decoded data does not start like a {kind} program ({head[:4].hex()})"
        doc.rep.warn(f"font {who}: {key} {obj or ''}: {e['problem']}")
    safe = re.sub(r"[^A-Za-z0-9._+-]", "_", str(font.base or font.name or "font"))[:80]
    from .containers import convert_child
    from ..core import Options
    child = convert_child(data, f"font_{num if num is not None else len(doc.font_programs)}_{safe}{ext}", doc.opts or Options())
    if isinstance(child.data, dict):
        child.data["pdf_font_program"] = {"key": key, "kind": kind, "object": obj, "base_font": font.base,
                                          "font_subtype": font.subtype, "resource": font.name}
    e["report"] = child
    e["converter"] = child.format_id
    if child.errors:
        e["problem"] = "; ".join(str(x.get("error", x)) if isinstance(x, dict) else str(x) for x in child.errors)[:300]
        doc.rep.warn(f"font {who}: embedded {kind} program not fully decoded: {e['problem']}")
    bm = None
    cd = child.data if isinstance(child.data, dict) else {}
    t1 = cd.get("type1")
    cff = cd.get("cff")
    if isinstance(t1, dict) and isinstance(t1.get("encoding"), dict) and t1["encoding"].get("map"):
        bm = {int(c): n for c, n in t1["encoding"]["map"].items() if str(c).isdigit()}
    elif isinstance(cff, dict) and cff.get("encoding_map") and cd.get("sfnt_version") is None:
        bm = {int(c): n for c, n in cff["encoding_map"].items()}
    try:
        e["_glyph_info"] = _glyph_info(data, child)
    except Exception as ex:  # noqa: BLE001 — glyph-level extras only
        doc.rep.warn(f"font {who}: glyph map of the embedded program not built: {type(ex).__name__}: {ex}")
    if bm:
        e["builtin_map"] = bm
        e["builtin_encoding"] = "custom"
    elif isinstance(t1, dict):
        e["builtin_encoding"] = (t1.get("encoding") or {}).get("type")
    elif isinstance(cff, dict) and cd.get("sfnt_version") is None and cff.get("encoding"):
        e["builtin_encoding"] = cff.get("encoding")
    i = len(doc.font_programs)
    doc.font_programs.append(e)
    doc.font_program_keys[("sha", h)] = i
    if num is not None:
        doc.font_program_keys[("obj", num)] = i
    return e


# ------------------------------------------------------------------ content streams

def _mat(a, b):
    return [a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3], a[2] * b[0] + a[3] * b[2],
            a[2] * b[1] + a[3] * b[3], a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5]]


WORD_GAP = 0.15  # a gap wider than this fraction of the glyph height between glyphs on a line reads as a word break
WORD_GAP_LOOSE = 0.25  # Type 3 fonts and fonts whose widths had to be guessed (500/1000 units): advances unreliable


class TextRun:
    def __init__(self, doc: Doc, page_ctx):
        self.doc = doc
        self.ctx = page_ctx
        self.spans = []      # (x, y, size, text, x_end, synthetic, direction, y_end, word-gap factor)
        self.ops = 0
        self.images = []
        self.chars = 0
        self.unknown_ops = {}

    def run(self, data: bytes, resources, ctm, depth=0, where="page"):
        doc = self.doc
        r = doc.r
        res = resources if isinstance(resources, dict) else {}
        fonts_d = r(res.get("Font")) if isinstance(r(res.get("Font")), dict) else {}
        xobj_d = r(res.get("XObject")) if isinstance(r(res.get("XObject")), dict) else {}
        fonts = self.ctx["fonts"]
        gs = [list(ctm)]
        tm = [1, 0, 0, 1, 0, 0]
        tlm = list(tm)
        font = None
        size = 12.0
        tc = tw = rise = 0.0
        th = 1.0
        tl = 0.0
        operands = []
        lx = Lexer(data)
        while True:
            if self.ops > MAX_OPS:
                budget.note(doc.rep, "PDF content operators", MAX_OPS)
                return
            lx.skip_ws()
            if lx.p >= lx.end:
                break
            try:
                start = lx.p
                t = lx.token()
                if t is None:
                    break
                if t[0] != "kw" or t[1] in ("true", "false", "null"):
                    lx.p = start
                    operands.append(parse_object(lx))
                    if len(operands) > 10000:
                        operands = operands[-100:]
                    continue
            except PdfSyntax:
                break
            op = t[1]
            self.ops += 1
            try:
                if op == "BT":
                    tm, tlm = [1, 0, 0, 1, 0, 0], [1, 0, 0, 1, 0, 0]
                elif op == "q":
                    if len(gs) < 256:
                        gs.append(list(gs[-1]))
                elif op == "Q":
                    if len(gs) > 1:
                        gs.pop()
                elif op == "cm" and len(operands) >= 6:
                    gs[-1] = _mat([_num(x) for x in operands[-6:]], gs[-1])
                elif op == "Tf" and len(operands) >= 2:
                    fname, size = operands[-2], _num(operands[-1], 12.0)
                    key = (id(fonts_d), fname)
                    if key not in fonts:
                        fd = r(fonts_d.get(fname))
                        fonts[key] = Font(doc, fd, fname)
                        fref = fonts_d.get(fname)
                        self.ctx["font_refs"].setdefault(repr(fref) if isinstance(fref, Ref) else f"{where}:{fname}", fonts[key])
                    font = fonts[key]
                elif op == "Tc" and operands:
                    tc = _num(operands[-1])
                elif op == "Tw" and operands:
                    tw = _num(operands[-1])
                elif op == "Tz" and operands:
                    th = _num(operands[-1], 100.0) / 100.0
                elif op == "TL" and operands:
                    tl = _num(operands[-1])
                elif op == "Ts" and operands:
                    rise = _num(operands[-1])
                elif op in ("Td", "TD") and len(operands) >= 2:
                    tx, ty = _num(operands[-2]), _num(operands[-1])
                    if op == "TD":
                        tl = -ty
                    tlm = _mat([1, 0, 0, 1, tx, ty], tlm)
                    tm = list(tlm)
                elif op == "Tm" and len(operands) >= 6:
                    tlm = [_num(x) for x in operands[-6:]]
                    tm = list(tlm)
                elif op == "T*":
                    tlm = _mat([1, 0, 0, 1, 0, -tl], tlm)
                    tm = list(tlm)
                elif op in ("Tj", "TJ", "'", '"'):
                    if op in ("'", '"'):
                        if op == '"' and len(operands) >= 3:
                            tw, tc = _num(operands[-3]), _num(operands[-2])
                        tlm = _mat([1, 0, 0, 1, 0, -tl], tlm)
                        tm = list(tlm)
                    arg = operands[-1] if operands else b""
                    items = arg if op == "TJ" and isinstance(arg, list) else [arg]
                    if font is None:
                        font = Font(doc, {}, "<none>")
                    for it in items:
                        if isinstance(it, (int, float)):
                            adj = -_num(it) / 1000.0 * size * th
                            if adj > size * 0.2:
                                self._emit(tm, gs[-1], size, " ", 0, rise, synthetic=True)
                            tm = _mat([1, 0, 0, 1, adj, 0], tm)
                            continue
                        if not isinstance(it, bytes):
                            continue
                        for u, w, is_sp in font.decode(it):
                            adv = (w * size + tc + (tw if is_sp else 0)) * th
                            self._emit(tm, gs[-1], size, u, adv, rise, em=font.type3_em(),
                                       gap=WORD_GAP_LOOSE if font.subtype == "Type3" or font.width_guessed else WORD_GAP)
                            tm = _mat([1, 0, 0, 1, adv, 0], tm)
                elif op == "Do" and operands:
                    nm = operands[-1]
                    xo = r(xobj_d.get(nm))
                    if isinstance(xo, Stream):
                        sub = r(xo.dict.get("Subtype"))
                        if sub == "Form" and depth < 12:
                            data2 = doc.decode_stream(xo)
                            if data2 is not None:
                                if xo.ref:
                                    doc.streams_used.add(xo.ref.num)
                                m = r(xo.dict.get("Matrix"))
                                fm = [_num(r(x)) for x in m] if isinstance(m, list) and len(m) == 6 else [1, 0, 0, 1, 0, 0]
                                res2 = r(xo.dict.get("Resources"))
                                self.run(data2, res2 if isinstance(res2, dict) else res, _mat(fm, gs[-1]), depth + 1, f"form {nm}")
                        elif sub == "Image":
                            c = gs[-1]
                            self.images.append({"name": nm, "ref": repr(xo.ref) if xo.ref else None,
                                                "placed_at": [round(c[4], 2), round(c[5], 2)],
                                                "placed_size": [round((c[0] ** 2 + c[1] ** 2) ** .5, 2), round((c[2] ** 2 + c[3] ** 2) ** .5, 2)]})
                elif op == "BI":
                    d = {}
                    for i in range(0, len(operands) - 1, 2):
                        pass
                    # inline image dict follows: key value pairs until ID
                    ib = {}
                    while True:
                        t2 = lx.token()
                        if t2 is None or (t2[0] == "kw" and t2[1] == "ID"):
                            break
                        if t2[0] == "name":
                            ib[t2[1]] = parse_object(lx)
                    st = lx.p + 1
                    m = re.compile(rb"[\x00\t\n\x0c\r ]EI(?=[\x00\t\n\x0c\r ]|$)").search(data, st)
                    en = m.start() if m else len(data)
                    lx.p = m.end() if m else len(data)
                    self.images.append({"inline": True, "W": ib.get("W", ib.get("Width")), "H": ib.get("H", ib.get("Height")),
                                        "BPC": ib.get("BPC", ib.get("BitsPerComponent")), "CS": ib.get("CS", ib.get("ColorSpace")),
                                        "F": ib.get("F", ib.get("Filter")), "data_length": en - st, "offset_in_stream": st})
                    del d
                elif op in ("ET", "re", "m", "l", "c", "v", "y", "h", "S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n", "W", "W*",
                            "w", "J", "j", "M", "d", "ri", "i", "gs", "CS", "cs", "SC", "SCN", "sc", "scn", "G", "g", "RG", "rg",
                            "K", "k", "sh", "BMC", "BDC", "EMC", "MP", "DP", "d0", "d1", "BX", "EX", "Tr"):
                    pass
                else:
                    self.unknown_ops[op] = self.unknown_ops.get(op, 0) + 1
            except (PdfSyntax, ValueError, TypeError, IndexError, ZeroDivisionError, OverflowError) as ex:
                self.doc.rep.warn(f"content stream ({where}): operator {op}: {type(ex).__name__}: {ex}")
            operands = []

    def _emit(self, tm, ctm, size, u, adv, rise, synthetic=False, em=1.0, gap=WORD_GAP_LOOSE):
        if not u or self.chars > MAX_TEXT_CHARS:
            return
        m = _mat([size, 0, 0, size, 0, rise], _mat(tm, ctm))
        x, y = m[4], m[5]
        h = (m[2] ** 2 + m[3] ** 2) ** .5 or abs(size)
        # Type3: the FontMatrix (not 1/1000) maps glyph space, so the visual em is size * FontMatrix * 1000
        # (real files use Tf 0.24 with FontMatrix [1 0 0 1 0 0]); spacing/line thresholds need that em
        if em and em > 0 and em != 1.0:
            h *= min(em, 1e4)
        m2 = _mat([1, 0, 0, 1, adv, 0], _mat(tm, ctm))
        dx, dy = m[0], m[1]
        d = 0 if abs(dx) >= abs(dy) and dx >= 0 else 180 if abs(dx) >= abs(dy) else 90 if dy > 0 else 270
        self.spans.append((x, y, h, u, m2[4], synthetic, d, m2[5], gap))
        self.chars += len(u)


def layout(spans, rotate=0, box=None, stats=None) -> list:
    """Group glyph spans into lines (reading order: top-to-bottom, left-to-right in the dominant text
    direction, so text drawn rotated - or upright on a /Rotate page - reads as lines) -> list of strings.
    The same glyph drawn again within 0.1 em (at most 0.3 of its advance) horizontally and twice that vertically at
    the same size (fake bold, shadow / outline effects: 'gguueesstt') is kept once, like poppler's duplicate removal;
    stats['overprinted_glyphs'] counts the drops."""
    if not spans:
        return []
    dirs = {}
    for s in spans:
        dirs[s[6]] = dirs.get(s[6], 0) + 1
    rot = max(dirs, key=lambda k: (dirs[k], k == 0))
    pts = []
    for x, y, h, u, xe, syn, d, ye, gap in spans:
        if rot == 90:
            x, y, xe = y, -x, ye
        elif rot == 180:
            x, y, xe = -x, -y, -xe
        elif rot == 270:
            x, y, xe = -y, x, -ye
        pts.append((x, y, h, u, xe, syn, gap))
    pts.sort(key=lambda s: (-s[1], s[0]))
    lines = []
    for s in pts:
        if lines and abs(lines[-1]["y"] - s[1]) <= max(1.0, 0.35 * max(s[2], lines[-1]["h"])):
            lines[-1]["spans"].append(s)
        else:
            lines.append({"y": s[1], "h": s[2], "spans": [s]})
    out = []
    for ln in lines:
        ss = sorted(ln["spans"], key=lambda s: s[0])
        # letter-spaced lines (Tc / TJ kerning between every glyph, 'R E A S O N S'): when most gaps between
        # consecutive glyphs already exceed the threshold, a word break needs a clearly wider gap than the typical one
        gaps, le, wide = [], None, False
        for x, y, h, u, xe, syn, gap in ss:
            if syn or not u.strip():
                le = None
                wide = True  # a space glyph / TJ word-break marker: the line has wider gaps than its letter spacing
                continue
            if le is not None:
                gaps.append((x - le) / (h or 1.0))
            le = max(xe, x)
        spaced = 0.0
        if len(gaps) >= 4:
            med = sorted(gaps)[len(gaps) // 2]
            # only modest, bimodal letter spacing: uniform wide gaps are glyph grids / table cells and stay separated
            if WORD_GAP < med < 0.35 and (wide or max(gaps) >= 1.5 * med):
                spaced = med * 1.35
        txt = ""
        last_end = None
        recent = []
        for x, y, h, u, xe, syn, gap in ss:
            # the threshold is also capped by the glyph's own advance: h can be far larger than the glyph (Type 3
            # FontBBox em, anamorphic matrices), and a real double letter is one advance away
            adv = abs(xe - x)
            tol = min(0.1 * h, 0.3 * adv)  # zero-advance glyphs (combining marks) are never merged
            if (not syn and u.strip() and tol > 0 and "\ufffd" not in u and not unicodedata.category(u[0]).startswith("M")
                    and any(ru == u and abs(rx - x) < tol and abs(ry - y) < 2 * tol
                            and abs(rh - h) <= 0.02 * h for rx, ry, ru, rh in recent)):
                if stats is not None:
                    stats["overprinted_glyphs"] = stats.get("overprinted_glyphs", 0) + 1
                continue
            if not syn and u.strip():
                recent.append((x, y, u, h))
                if len(recent) > 8:
                    del recent[0]
            if syn:
                if txt and not txt.endswith(" "):
                    txt += " "
                continue
            if last_end is not None and x - last_end > max(gap, spaced) * h and not txt.endswith(" ") and u != " ":
                txt += " "
            txt += u
            last_end = max(xe, x) if last_end is None or xe > last_end else last_end
        out.append(re.sub(r" {2,}", " ", txt).rstrip())
    return out


# ------------------------------------------------------------------ converter

@register
class PdfConverter:
    id = "pdf"
    name = "PDF document"
    extensions = (".pdf", ".ai", ".fdf")
    description = ("Native PDF reader: header/version, xref tables + xref/object streams, incremental updates, trailer/Info, "
                   "XMP, encryption (empty-user-password RC4/AES-128 decrypted), page tree (sizes, rotation), per-page text in "
                   "reading order (Tj/TJ/'/\" with Standard/WinAnsi/MacRoman/Differences/ToUnicode/CID fonts), outlines, "
                   "annotations + links, AcroForm fields, embedded files and JPEG images as children, image XObjects, fonts; "
                   "Flate/LZW (+predictors)/ASCIIHex/ASCII85/RunLength; undecoded streams kept raw with offsets.")

    def sniff(self, head, path):
        i = head.find(b"%PDF-")
        if i == 0:
            return 1.0
        if 0 < i < 1024:
            return 0.9
        # no '%PDF-' header at all (pdf.js bug1606566: only the binary-marker comment, then objects) — readers accept
        # it when indirect objects follow; the binary marker or a .pdf name says it is meant to be a PDF
        if i < 0 and re.search(rb"(?<![0-9])\d{1,10}\s+\d{1,5}\s+obj\b", head[:1024]) and (
                re.match(rb"%[\x80-\xff]{4}", head) or str(path or "").lower().endswith(".pdf")):
            return 0.6
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        cov = Coverage(len(data))
        doc = Doc(data, rep, cov)
        doc.opts = opts
        hi = data.find(b"%PDF-", 0, 1024)
        m = re.match(rb"%PDF-(\d+\.\d+)", data[hi:hi + 16]) if hi >= 0 else None
        version = m.group(1).decode() if m else None
        if hi >= 0:
            e = data.find(b"\n", hi)
            e2 = data.find(b"\r", hi)
            e = min(x for x in (e, e2, hi + 64) if x >= 0)
            cov.mark(hi, e - hi + 1, "header")
            # binary marker comment
            m2 = re.match(rb"[\r\n]*%[^\r\n]*[\r\n]+", data[e:e + 64])
            if m2:
                cov.mark(e, m2.end(), "binary marker comment")
        eofs = [mm.start() for mm in re.finditer(rb"%%EOF", data)]
        for o in eofs:
            cov.mark(o, 5, "%%EOF")
        rep.data["header"] = {"offset": hi, "version": version, "eof_markers": eofs, "garbage_before_header": max(hi, 0)}
        if hi < 0:
            rep.warn("no '%PDF-' header in the first 1024 bytes; read as a PDF anyway (indirect objects present)")
        doc.load_xref()
        tr = doc.trailer
        # encryption
        enc_ref = tr.get("Encrypt")
        if enc_ref is not None:
            doc.encrypt_ref = enc_ref if isinstance(enc_ref, Ref) else None
            enc = doc.r(enc_ref)
            ids = tr.get("ID")
            fid = bytes(ids[0]) if isinstance(ids, list) and ids and isinstance(ids[0], bytes) else b""
            if isinstance(enc, dict):
                # /CF and its filter dictionaries may be indirect objects (pdf.js issue7665: /CF 7 0 R)
                cf = doc.r(enc.get("CF"))
                if isinstance(cf, dict):
                    enc = dict(enc)
                    enc["CF"] = {k: ({kk: doc.r(vv) for kk, vv in v.items()} if isinstance(v, dict) else v)
                                 for k, v in ((k, doc.r(v)) for k, v in cf.items())}
                try:
                    doc.crypt = Crypt(enc, fid, getattr(opts, "passwords", ()) or ())
                except Exception as ex:  # noqa: BLE001
                    rep.warn(f"encryption dictionary: {ex}")
                    doc.crypt = None
                if doc.crypt:
                    rep.data["encryption"] = doc.crypt.info
                    if not doc.crypt.key:
                        rep.warn(f"encrypted PDF ({doc.crypt.info.get('why_not')}); strings and streams stay encrypted (raw)")
                    # objects cached before the key was known must be re-read
                    doc.cache.clear()
                    doc.objstm_cache.clear()
                    doc.stream_info.clear()
        # version override in catalog
        root = doc.r(tr.get("Root"))
        if not (isinstance(root, dict) and root.get("Pages") is not None):
            cref = doc.find_catalog()
            if cref is not None:
                rep.warn(f"trailer /Root {_plain(doc, tr.get('Root'))} is not a catalog; using the /Type /Catalog "
                         f"object {cref.num} found by scanning")
                tr["Root"] = cref
                root = doc.r(cref)
        root = root if isinstance(root, dict) else {}
        cat_ver = doc.r(root.get("Version"))
        # xref summary + incremental updates
        rep.data["xref"] = {"sections": [{k: v for k, v in s.items() if k != "trailer"} | {"trailer_keys": sorted(s["trailer"].keys())}
                                         for s in doc.sections],
                            "objects": len(doc.xref),
                            "in_use": sum(1 for e in doc.xref.values() if e[0] != "f"),
                            "compressed": sum(1 for e in doc.xref.values() if e[0] == "c")}
        prev_rev = []
        for num, off, sec in doc.superseded[:100000]:
            e = {"num": num, "offset": off, "revision_from_end": sec}
            try:
                n2, g2, obj, end = doc.parse_indirect(off)
                cov.mark(off, end - off, f"superseded object {num}")
                e["value"] = _plain(doc, obj.dict if isinstance(obj, Stream) else obj, 3)
                if isinstance(obj, Stream):
                    e["raw"] = Blob(obj.raw, obj.offset, f"superseded stream {num}")
            except (PdfSyntax, ValueError, IndexError) as ex:
                e["problem"] = str(ex)
            prev_rev.append(e)
        rep.data["superseded_objects"] = prev_rev
        rep.data["incremental_updates"] = max(0, len(doc.sections) - 1 - sum(1 for s in doc.sections if s.get("hybrid")))
        rep.data["trailer"] = {k: _plain(doc, v) for k, v in tr.items() if k != "Encrypt"}
        info = doc.r(tr.get("Info"))
        info_out = {}
        if isinstance(info, dict):
            for k, v in info.items():
                v = doc.r(v)
                info_out[k] = text_string(v) if isinstance(v, bytes) else _plain(doc, v)
        rep.data["info"] = info_out
        # XMP
        xmp = None
        md = doc.r(root.get("Metadata"))
        if isinstance(md, Stream):
            raw = doc.decode_stream(md)
            if raw is not None:
                if md.ref:
                    doc.streams_used.add(md.ref.num)
                txt = raw.decode("utf-8", "replace")
                xmp = {"length": len(raw), "fields": _xmp_fields(txt), "xml": txt}
        rep.data["xmp"] = xmp
        # pages
        pages = []
        fonts_ctx = {"fonts": {}, "font_refs": {}}
        self._walk_pages(doc, doc.r(root.get("Pages")), {}, pages, 0, set())
        all_text = []
        images = {}
        page_out = []
        for i, pg in enumerate(pages):
            p = pg["dict"]
            mb = [_num(doc.r(x)) for x in pg["inh"].get("MediaBox", [])] if isinstance(pg["inh"].get("MediaBox"), list) else None
            cb = doc.r(p.get("CropBox", pg["inh"].get("CropBox")))
            cb = [_num(doc.r(x)) for x in cb] if isinstance(cb, list) else None
            rot = _int(doc.r(pg["inh"].get("Rotate")), 0) % 360
            res = doc.r(pg["inh"].get("Resources"))
            res = res if isinstance(res, dict) else {}
            ent = {"index": i + 1, "object": repr(pg["ref"]) if pg["ref"] else None}
            if mb and len(mb) == 4:
                w, h = abs(mb[2] - mb[0]), abs(mb[3] - mb[1])
                ent["media_box"] = mb
                ent["size_pt"] = [round(w, 2), round(h, 2)]
                ent["size_mm"] = [round(w * 25.4 / 72, 1), round(h * 25.4 / 72, 1)]
                ent["paper"] = _paper(w, h)
            if cb:
                ent["crop_box"] = cb
            ent["rotate"] = rot
            # content
            cont = doc.r(p.get("Contents"))
            parts = cont if isinstance(cont, list) else [cont] if cont is not None else []
            buf = bytearray()
            for c in parts:
                st = doc.r(c)
                if isinstance(st, Stream):
                    d = doc.decode_stream(st)
                    if d is not None:
                        buf += d + b"\n"
                        if st.ref:
                            doc.streams_used.add(st.ref.num)
                    else:
                        rep.warn(f"page {i + 1}: content stream {st.ref} not decodable")
            run = TextRun(doc, fonts_ctx)
            try:
                run.run(bytes(buf), res, [1, 0, 0, 1, 0, 0], 0, f"page {i + 1}")
            except RecursionError:
                rep.warn(f"page {i + 1}: content recursion too deep")
            lstats = {}
            lines = layout(run.spans, rot, stats=lstats)
            ent["text_direction"] = _dominant_dir(run.spans)
            if lstats.get("overprinted_glyphs"):
                ent["overprinted_glyphs_dropped"] = lstats["overprinted_glyphs"]
            ent["content_length"] = len(buf)
            ent["operators"] = run.ops
            if run.unknown_ops:
                ent["unknown_operators"] = run.unknown_ops
            ent["text"] = "\n".join(lines)
            n_bad = sum(ent["text"].count(c) for c in ("\ufffd", "\uffff"))
            if n_bad:
                ent["unmapped_glyphs"] = n_bad
                rep.warn(f"page {i + 1}: {n_bad} glyph(s) have no Unicode mapping (no usable ToUnicode/encoding); "
                         "shown as U+FFFD/U+FFFF")
            all_text.append(ent["text"])
            ent["images_drawn"] = run.images
            # XObject images in resources
            xo = doc.r(res.get("XObject"))
            if isinstance(xo, dict):
                for nm, ref in xo.items():
                    st = doc.r(ref)
                    if isinstance(st, Stream) and doc.r(st.dict.get("Subtype")) == "Image":
                        key = st.ref.num if st.ref else id(st)
                        images.setdefault(key, {"st": st, "names": set(), "pages": set()})
                        images[key]["names"].add(nm)
                        images[key]["pages"].add(i + 1)
            # annotations
            ent["annotations"] = self._annots(doc, p, i + 1, rep, fonts_ctx)
            page_out.append(ent)
        rep.data["pages"] = page_out
        # outlines
        outl = []
        o = doc.r(root.get("Outlines"))
        if isinstance(o, dict):
            self._outlines(doc, doc.r(o.get("First")), 0, outl, set(), pages)
        rep.data["outlines"] = outl
        # forms
        fields = []
        af = doc.r(root.get("AcroForm"))
        if isinstance(af, dict):
            fl = doc.r(af.get("Fields"))
            for f in fl if isinstance(fl, list) else []:
                self._field(doc, f, "", fields, set(), 0)
        rep.data["acroform"] = {"fields": fields, "xfa": af.get("XFA") is not None} if isinstance(af, dict) else None
        # embedded files
        emb = []
        names = doc.r(root.get("Names"))
        if isinstance(names, dict):
            ef = doc.r(names.get("EmbeddedFiles"))
            for nm, spec in self._name_tree(doc, ef, set(), 0):
                emb.append(("EmbeddedFiles", text_string(nm), spec))
        for ent in page_out:
            for a in ent["annotations"]:
                if a.get("_filespec") is not None:
                    emb.append((f"page {ent['index']} FileAttachment", None, a.pop("_filespec")))
        children = []
        from .containers import convert_child
        emb_out = []
        for where, nm, spec in emb:
            spec = doc.r(spec)
            if not isinstance(spec, dict):
                continue
            fname = text_string(doc.r(spec.get("UF"))) or text_string(doc.r(spec.get("F"))) or nm or "embedded.bin"
            efd = doc.r(spec.get("EF"))
            st = doc.r(efd.get("F")) if isinstance(efd, dict) else None
            e = {"where": where, "name": nm, "filename": fname, "description": text_string(doc.r(spec.get("Desc")))}
            if isinstance(st, Stream):
                e["subtype"] = doc.r(st.dict.get("Subtype"))
                prm = doc.r(st.dict.get("Params"))
                if isinstance(prm, dict):
                    e["declared_size"] = doc.r(prm.get("Size"))
                d = doc.decode_stream(st)
                if d is not None:
                    e["size"] = len(d)
                    e["child"] = len(children)
                    children.append(convert_child(d, fname, opts))
                    if st.ref:
                        doc.streams_used.add(st.ref.num)
            emb_out.append(e)
        rep.data["embedded_files"] = emb_out
        # images
        img_out = []
        for key, im in images.items():
            st = im["st"]
            dd = st.dict
            fl, _ = doc.filters(st)
            cs = doc.r(dd.get("ColorSpace"))
            e = {"object": repr(st.ref) if st.ref else None, "names": sorted(im["names"]), "pages": sorted(im["pages"]),
                 "width": doc.r(dd.get("Width")), "height": doc.r(dd.get("Height")),
                 "bits_per_component": doc.r(dd.get("BitsPerComponent")), "color_space": _plain(doc, cs, 2),
                 "filters": fl, "stream_offset": st.offset, "stream_length": len(st.raw),
                 "image_mask": bool(doc.r(dd.get("ImageMask"))), "soft_mask": dd.get("SMask") is not None}
            if fl and fl[-1] == "DCTDecode":
                data_j = st.raw
                if len(fl) > 1 or doc.crypt is not None:
                    doc.decode_stream(st)
                    data_j = doc.stream_info.get(st.ref.num if st.ref else None, {}).get("partially_decoded", st.raw)
                e["child"] = len(children)
                children.append(convert_child(bytes(data_j), f"image_{st.ref.num if st.ref else key}.jpg", opts))
                if st.ref:
                    doc.streams_used.add(st.ref.num)
            img_out.append(e)
        rep.data["images"] = img_out
        # fonts not selected by any text operator (unused resources, AcroForm /DR, Type 3 resources, stray font objects)
        try:
            n_unused = self._sweep_fonts(doc, pages, root, fonts_ctx)
        except (RecursionError, Exception) as ex:  # noqa: BLE001
            rep.warn(f"font sweep (resources not used by text) stopped: {type(ex).__name__}: {ex}")
            n_unused = 0
        # fonts: embedded font programs (FontFile / FontFile2 / FontFile3) as children, one per distinct program
        for fp in doc.font_programs:
            if fp.get("report") is not None:
                fp["child"] = len(children)
                children.append(fp["report"])
        rep.data["font_programs"] = [{("used_by" if k == "fonts" else k): v for k, v in fp.items()
                                      if k not in ("builtin_map", "report") and not k.startswith("_")} for fp in doc.font_programs]
        rep.data["fonts"] = [dict(f.describe(), object=k if k.endswith(" R") else None) for k, f in fonts_ctx["font_refs"].items()]
        # every object + raw streams
        objs = []
        for num in sorted(doc.xref):
            e = doc.xref[num]
            if e[0] == "f":
                continue
            obj = doc.get(num)
            entry = {"num": num, "where": f"offset {e[1]}" if e[0] == "n" else f"object stream {e[1]} #{e[2]}"}
            if isinstance(obj, Stream):
                fl, _ = doc.filters(obj)
                entry.update({"type": "stream", "dict_type": doc.r(obj.dict.get("Type")), "subtype": doc.r(obj.dict.get("Subtype")),
                              "filters": fl, "offset": obj.offset, "length": len(obj.raw)})
                si = doc.stream_info.get(num, {})
                if si.get("problem"):
                    entry["problem"] = si["problem"]
                if num not in doc.streams_used:
                    entry["raw"] = Blob(obj.raw, obj.offset, f"stream {num} ({'/'.join(fl) or 'unfiltered'})")
            else:
                entry["type"] = type(obj).__name__ if not isinstance(obj, dict) else "dict"
                if isinstance(obj, dict):
                    entry["dict_type"] = doc.r(obj.get("Type"))
                entry["value"] = _plain(doc, obj, 3)
            objs.append(entry)
            if len(objs) > MAX_OBJECTS:
                break
        rep.data["objects"] = objs
        for a, b in cov.gaps():
            seg = data[a:b]
            if seg.strip(WS):
                rep.unparsed.append(Blob(seg, a, "not covered by any PDF object/xref/trailer"))
        rep.children.extend(children)
        # summary
        text_chars = sum(len(t) for t in all_text)
        rep.summary.update({"version": version + (f" (catalog /Version {cat_ver})" if cat_ver else "") if version else None,
                            "pages": len(pages), "title": info_out.get("Title") or (xmp or {}).get("fields", {}).get("title"),
                            "author": info_out.get("Author"), "producer": info_out.get("Producer"),
                            "encrypted": (doc.crypt.info.get("method") + (f" (decrypted, {doc.crypt.info.get('opened_with')})" if doc.crypt.key else " (not decrypted)")) if doc.crypt else False,
                            "xref": "+".join(s["kind"] for s in doc.sections) or "scanned",
                            "incremental_updates": rep.data["incremental_updates"],
                            "text_chars": text_chars, "fonts": len(rep.data["fonts"]),
                            "embedded_font_programs": len(doc.font_programs), "fonts_not_used_in_text": n_unused, "images": len(img_out),
                            "outline_items": _count_outline(outl), "form_fields": len(fields), "embedded_files": len(emb_out),
                            "annotations": sum(len(p["annotations"]) for p in page_out)})
        if doc.crypt and not doc.crypt.key:
            for k in ("title", "author", "producer"):  # still-encrypted strings would be noise here (they stay in data.info)
                rep.summary[k] = None
        rep.stats["objects"] = len(objs)
        rep.stats["covered_bytes"] = cov.covered_bytes()
        if doc.scan_fixes:
            rep.data["xref"]["entries_repaired_by_scan"] = doc.scan_fixes
        rep.markdown_sections.append(("PDF", self._md(rep, opts)))
        return rep

    # ---- helpers
    def _walk_pages(self, doc, node, inh, out, depth, seen):
        if depth > MAX_DEPTH or len(out) >= MAX_PAGES:
            if len(out) >= MAX_PAGES:
                budget.note(doc.rep, "PDF pages", MAX_PAGES)
            return
        ref = None
        if isinstance(node, Ref):
            ref = node
            if node in seen:
                doc.rep.warn(f"page tree cycle at {node}")
                return
            seen.add(node)
            node = doc.get(node.num)
        if not isinstance(node, dict):
            return
        inh = dict(inh)
        for k in ("MediaBox", "CropBox", "Rotate", "Resources"):
            if k in node:
                inh[k] = doc.r(node[k])
        kids = doc.r(node.get("Kids"))
        t = doc.r(node.get("Type"))
        if t == "Pages" or (t != "Page" and isinstance(kids, list)):
            for k in kids if isinstance(kids, list) else []:
                self._walk_pages(doc, k, inh, out, depth + 1, seen)
        else:
            out.append({"dict": node, "inh": inh, "ref": ref})

    def _sweep_fonts(self, doc, pages, root, fonts_ctx):
        """Fonts no text operator selected: page / Form XObject / annotation appearance resources, AcroForm /DR, Type 3
        font resources, then every other /Type /Font object in the file. They get the same font records (program
        children, glyph maps, width checks) plus `found_in` (where they are listed) and `used_in_text: false`."""
        r = doc.r
        refs = fonts_ctx["font_refs"]
        seen = set()
        new = {}
        by_dict = {id(f.d): k for k, f in refs.items()}  # direct (non-reference) font dicts already used by text

        def place(key, where):
            f = refs[key]
            if key in new and where not in f.found_in and len(f.found_in) < 64:
                f.found_in.append(where)

        def add_fonts(fdict, where, depth):
            fdict = r(fdict)
            if not isinstance(fdict, dict):
                return
            for nm, fref in list(fdict.items())[:4096]:
                fd = r(fref)
                if not isinstance(fd, dict):
                    continue
                key = repr(fref) if isinstance(fref, Ref) else by_dict.get(id(fd), f"{where}:{nm}")
                if key not in refs:
                    f = Font(doc, fd, nm)
                    f.found_in = []
                    refs[key] = new[key] = f
                    by_dict[id(fd)] = key
                place(key, where)
                if r(fd.get("Subtype")) == "Type3" and fd.get("Resources") is not None:
                    walk(fd.get("Resources"), f"Type3 font {nm} resources", depth + 1)

        def walk(res, where, depth):
            rk = repr(res) if isinstance(res, Ref) else None
            res = r(res)
            if not isinstance(res, dict) or depth > 12 or len(seen) > 100_000:
                return
            k = rk or id(res)
            if (k, where) in seen:
                return
            seen.add((k, where))
            add_fonts(res.get("Font"), where, depth)
            xo = r(res.get("XObject"))
            for nm, x in list(xo.items())[:4096] if isinstance(xo, dict) else []:
                xs = r(x)
                if isinstance(xs, Stream) and r(xs.dict.get("Subtype")) == "Form" and xs.dict.get("Resources") is not None:
                    walk(xs.dict.get("Resources"), f"{where} > Form {nm}", depth + 1)

        for i, pg in enumerate(pages):
            walk(pg["inh"].get("Resources"), f"page {i + 1} resources", 0)
            an = r(pg["dict"].get("Annots"))
            for a in an[:4096] if isinstance(an, list) else []:
                a = r(a)
                ap = r(a.get("AP")) if isinstance(a, dict) else None
                for kind in ("N", "R", "D") if isinstance(ap, dict) else ():
                    n = r(ap.get(kind))
                    sts = [n] if isinstance(n, Stream) else [r(v) for v in n.values()][:64] if isinstance(n, dict) else []
                    for st in sts:
                        if isinstance(st, Stream) and st.dict.get("Resources") is not None:
                            walk(st.dict.get("Resources"), f"page {i + 1} annotation appearance /{kind}", 1)
        af = r(root.get("AcroForm"))
        if isinstance(af, dict) and af.get("DR") is not None:
            walk(af.get("DR"), "AcroForm /DR", 0)
        # anything else typed /Font (unreferenced fonts, fonts only reachable from odd places)
        for num in sorted(doc.xref)[:MAX_OBJECTS]:
            e = doc.xref[num]
            if e[0] == "f":
                continue
            key = f"{num} {e[2] if e[0] == 'n' else 0} R"
            if key in refs:
                continue
            obj = doc.get(num)
            if isinstance(obj, dict) and not isinstance(obj, Stream) and r(obj.get("Type")) == "Font" and \
                    r(obj.get("Subtype")) not in ("CIDFontType0", "CIDFontType2"):
                f = Font(doc, obj, None)
                f.found_in = ["object only (not listed in any resource dictionary walked)"]
                refs[key] = new[key] = f
                if r(obj.get("Subtype")) == "Type3" and obj.get("Resources") is not None:
                    walk(obj.get("Resources"), f"Type3 font {key} resources", 1)
        return len(new)

    def _annots(self, doc, p, pageno, rep, fonts_ctx=None):
        out = []
        an = doc.r(p.get("Annots"))
        for a in an if isinstance(an, list) else []:
            ref = a if isinstance(a, Ref) else None
            a = doc.r(a)
            if not isinstance(a, dict):
                continue
            e = {"subtype": doc.r(a.get("Subtype")), "object": repr(ref) if ref else None,
                 "rect": [round(_num(doc.r(x)), 2) for x in doc.r(a.get("Rect"))] if isinstance(doc.r(a.get("Rect")), list) else None}
            for k in ("Contents", "T", "NM", "M"):
                v = doc.r(a.get(k))
                if isinstance(v, bytes):
                    e[{"T": "author", "Contents": "contents", "NM": "name", "M": "modified"}[k]] = text_string(v)
            act = doc.r(a.get("A"))
            if isinstance(act, dict):
                s = doc.r(act.get("S"))
                e["action"] = s
                if s == "URI":
                    u = doc.r(act.get("URI"))
                    e["uri"] = bytes(u).decode("latin-1") if isinstance(u, bytes) else u
                elif s in ("GoTo", "GoToR", "Launch"):
                    e["dest"] = _plain(doc, doc.r(act.get("D")), 2)
                    if act.get("F") is not None:
                        e["file"] = _plain(doc, doc.r(act.get("F")), 2)
                elif s == "JavaScript":
                    js = doc.r(act.get("JS"))
                    e["javascript"] = text_string(js) if isinstance(js, bytes) else (doc.decode_stream(js) or b"").decode("latin-1") if isinstance(js, Stream) else None
                elif s == "Named":
                    e["named"] = doc.r(act.get("N"))
            if a.get("Dest") is not None:
                e["dest"] = _plain(doc, doc.r(a.get("Dest")), 2)
            if e["subtype"] == "FileAttachment" and a.get("FS") is not None:
                e["_filespec"] = a.get("FS")
            if e["subtype"] == "Widget":
                nm = doc.r(a.get("T"))
                e["field"] = text_string(nm) if isinstance(nm, bytes) else None
                # field value (widgets often have no /AP; viewers build it from /V + /DA); inherited via /Parent
                node, hops = a, 0
                while isinstance(node, dict) and hops < 32:
                    v = doc.r(node.get("V"))
                    if v is not None:
                        e["value"] = text_string(v) if isinstance(v, bytes) else v if isinstance(v, (str, int, float, bool)) else _plain(doc, v, 2)
                        break
                    node, hops = doc.r(node.get("Parent")), hops + 1
            if fonts_ctx is not None and e["subtype"] not in ("Link", "Popup"):
                # visible text of the normal appearance stream (what viewers and pdftotext show for
                # filled form fields, FreeText/stamp annotations), laid out like page text
                apt = self._appearance_text(doc, a, fonts_ctx, pageno, rep)
                if apt:
                    e["appearance_text"] = apt
            out.append(e)
        return out

    def _appearance_text(self, doc, a, fonts_ctx, pageno, rep):
        ap = doc.r(a.get("AP"))
        n = doc.r(ap.get("N")) if isinstance(ap, dict) else None
        if isinstance(n, dict) and not isinstance(n, Stream):
            as_ = doc.r(a.get("AS"))
            n = doc.r(n.get(as_)) if as_ is not None else None
        if not isinstance(n, Stream):
            return None
        data = doc.decode_stream(n)
        if not data or b"T" not in data:
            return None
        if n.ref:
            doc.streams_used.add(n.ref.num)
        run = TextRun(doc, fonts_ctx)
        try:
            run.run(bytes(data), doc.r(n.dict.get("Resources")), [1, 0, 0, 1, 0, 0], 1, f"page {pageno} annotation")
        except (RecursionError, Exception) as ex:  # noqa: BLE001
            rep.warn(f"page {pageno}: annotation appearance text: {ex}")
            return None
        return "\n".join(layout(run.spans, 0)).strip() or None

    def _dest_page(self, doc, dest, pages):
        dest = doc.r(dest)
        if isinstance(dest, dict):
            dest = doc.r(dest.get("D"))
        if isinstance(dest, list) and dest:
            for i, pg in enumerate(pages):
                if pg["ref"] is not None and dest[0] == pg["ref"]:
                    return i + 1
            if isinstance(dest[0], int):
                return dest[0] + 1
        return None

    def _outlines(self, doc, node, depth, out, seen, pages):
        n = 0
        while isinstance(node, dict) and n < MAX_OUTLINE_ITEMS and depth < MAX_DEPTH:
            key = id(node)
            if key in seen:
                doc.rep.warn("outline cycle")
                return
            seen.add(key)
            n += 1
            title = text_string(doc.r(node.get("Title")))
            e = {"title": title, "level": depth}
            dest = node.get("Dest")
            act = doc.r(node.get("A"))
            if dest is None and isinstance(act, dict):
                if doc.r(act.get("S")) == "URI":
                    u = doc.r(act.get("URI"))
                    e["uri"] = bytes(u).decode("latin-1") if isinstance(u, bytes) else u
                dest = act.get("D")
            if isinstance(doc.r(dest), (bytes, str)):
                e["named_dest"] = text_string(doc.r(dest)) if isinstance(doc.r(dest), bytes) else doc.r(dest)
                dest = self._named_dest(doc, doc.r(dest))
            pg = self._dest_page(doc, dest, pages)
            if pg:
                e["page"] = pg
            kids = []
            self._outlines(doc, doc.r(node.get("First")), depth + 1, kids, seen, pages)
            if kids:
                e["children"] = kids
            out.append(e)
            node = doc.r(node.get("Next"))

    def _named_dest(self, doc, name):
        root = doc.r(doc.trailer.get("Root"))
        if not isinstance(root, dict):
            return None
        names = doc.r(root.get("Names"))
        if isinstance(names, dict):
            for k, v in self._name_tree(doc, doc.r(names.get("Dests")), set(), 0):
                if k == name or text_string(k) == name:
                    return v
        dd = doc.r(root.get("Dests"))
        if isinstance(dd, dict):
            return dd.get(name if isinstance(name, str) else text_string(name))
        return None

    def _name_tree(self, doc, node, seen, depth):
        if not isinstance(node, dict) or depth > MAX_DEPTH or id(node) in seen:
            return
        seen.add(id(node))
        nm = doc.r(node.get("Names"))
        if isinstance(nm, list):
            for i in range(0, len(nm) - 1, 2):
                yield doc.r(nm[i]), nm[i + 1]
        kids = doc.r(node.get("Kids"))
        for k in kids if isinstance(kids, list) else []:
            yield from self._name_tree(doc, doc.r(k), seen, depth + 1)

    def _field(self, doc, f, prefix, out, seen, depth):
        if depth > MAX_DEPTH or len(out) >= MAX_FIELDS:
            return
        if isinstance(f, Ref):
            if f in seen:
                return
            seen.add(f)
        fd = doc.r(f)
        if not isinstance(fd, dict):
            return
        t = doc.r(fd.get("T"))
        name = text_string(t) if isinstance(t, bytes) else None
        full = ".".join(x for x in (prefix, name) if x)
        kids = doc.r(fd.get("Kids"))
        kid_fields = [k for k in kids if isinstance(doc.r(k), dict) and doc.r(k).get("T") is not None] if isinstance(kids, list) else []
        if fd.get("FT") is not None or not kid_fields:
            v = doc.r(fd.get("V"))
            e = {"name": full, "type": {"Tx": "text", "Btn": "button", "Ch": "choice", "Sig": "signature"}.get(doc.r(fd.get("FT")), doc.r(fd.get("FT"))),
                 "value": text_string(v) if isinstance(v, bytes) else _plain(doc, v, 2), "flags": _int(doc.r(fd.get("Ff")))}
            tu = doc.r(fd.get("TU"))
            if isinstance(tu, bytes):
                e["tooltip"] = text_string(tu)
            opt = doc.r(fd.get("Opt"))
            if isinstance(opt, list):
                e["options"] = [text_string(doc.r(x)) if isinstance(doc.r(x), bytes) else _plain(doc, doc.r(x), 2) for x in opt[:1000]]
            if name is not None or fd.get("FT") is not None:
                out.append(e)
        for k in kid_fields:
            self._field(doc, k, full, out, seen, depth + 1)

    def _md(self, rep, opts) -> str:
        d = rep.data
        out = []
        s = rep.summary
        out.append(f"**PDF {s.get('version')}**, {s['pages']} page(s), xref: {s['xref']}, incremental updates: {s['incremental_updates']}")
        if d.get("encryption"):
            e = d["encryption"]
            out.append(f"\n**Encryption:** {e.get('method')} V{e.get('V')} R{e.get('R')} — "
                       + (f"decrypted ({e.get('opened_with')})" if e.get("decrypted") else f"not decrypted: {e.get('why_not')}"))
        if d.get("info"):
            out.append("\n### Document info\n")
            out.append(table([{"key": k, "value": v} for k, v in d["info"].items()], opts))
        if d.get("xmp"):
            out.append("\n### XMP\n")
            out.append(table([{"field": k, "value": v} for k, v in d["xmp"]["fields"].items()], opts))
        if d["outlines"]:
            out.append("\n### Outline\n")

            def walk(items):
                for it in items:
                    out.append("  " * it["level"] + f"- {esc(it['title'])}" + (f" (p. {it['page']})" if it.get("page") else "")
                               + (f" <{it['uri']}>" if it.get("uri") else ""))
                    walk(it.get("children", []))
            walk(d["outlines"])
        for p in d["pages"]:
            out.append(f"\n### Page {p['index']}" + (f" — {p.get('paper') or ''} {p.get('size_pt')} pt" if p.get("size_pt") else "")
                       + (f", rotated {p['rotate']}°" if p.get("rotate") else ""))
            if p["text"]:
                out.append("\n```text\n" + p["text"].replace("```", "`\u200b``") + "\n```")
            else:
                out.append("\n_(no text)_")
            if p["annotations"]:
                out.append("\nAnnotations:\n")
                out.append(table([{k: v for k, v in a.items() if k in ("subtype", "rect", "uri", "dest", "contents", "field", "action")}
                                  for a in p["annotations"]], opts))
        if d["acroform"] and d["acroform"]["fields"]:
            out.append("\n### Form fields\n")
            out.append(table(d["acroform"]["fields"], opts))
        if d["fonts"]:
            out.append("\n### Fonts\n")
            out.append(table([{k: v for k, v in f.items() if k not in ("font_program", "builtin_encoding", "code_map", "cid_glyphs",
                                                                       "width_check")} |
                              ({"program": f"{f['font_program'].get('kind')} {f['font_program'].get('object') or ''}".strip()
                                + (f" -> child {f['font_program']['child']}" if "child" in f["font_program"] else "")
                                + (f" ({f['font_program']['problem']})" if f["font_program"].get("problem") else "")}
                               if f.get("font_program") else {}) for f in d["fonts"]], opts))
            for f in d["fonts"]:
                if f.get("builtin_encoding"):
                    out.append(f"\nBuilt-in encoding of {esc(str(f.get('base_font') or f.get('resource')))} (glyph name -> code): "
                               + esc(", ".join(f"{n}={c}" for n, c in f["builtin_encoding"].items())))
            for f in d["fonts"]:
                who = esc(str(f.get("base_font") or f.get("resource")))
                if f.get("code_map"):
                    out.append(f"\nGlyph map of {who} from the embedded program (code -> glyph): " + esc(", ".join(
                        f"{c}={v.get('glyph', '')}(gid {v['gid']}" + (f", {v['unicode']!r}" if v.get("unicode") else "")
                        + f", {v.get('via')})" for c, v in f["code_map"].items())))
                if f.get("cid_glyphs") is not None:
                    cg = f["cid_glyphs"]
                    shown = cg[:MD_CID_GLYPHS]
                    out.append(f"\nCID glyphs of {who} (CIDToGIDMap / charset: {esc(str(f.get('cid_to_gid')))}; {len(cg)} CIDs): " + esc(
                        ", ".join(f"{g['cid']}->gid {g['gid']}" + (f" {g['glyph']}" if g.get("glyph") else "")
                                  + (f" {g['unicode']!r}" if g.get("unicode") else "") for g in shown))
                               + (f" … ({len(cg) - len(shown)} more in the JSON)" if len(cg) > len(shown) else ""))
                wc = f.get("width_check")
                if wc:
                    out.append(f"\nWidths of {who} vs program advances (info): {wc['compared']} compared, {wc['matching']} matching, "
                               f"{wc['mismatching']} mismatching, {wc['no_program_glyph']} without a program glyph"
                               + ("; mismatches: " + esc(", ".join(
                                   f"{m.get('code', m.get('cid'))}: PDF {m['pdf_width']} vs program {m['program_advance']}"
                                   for m in wc.get("mismatches", []))) if wc.get("mismatches") else ""))
        if d.get("font_programs"):
            out.append("\n### Embedded font programs\n")
            out.append(table([{k: v for k, v in fp.items() if k not in ("sha256",)} for fp in d["font_programs"]], opts))
        if d["images"]:
            out.append("\n### Images\n")
            out.append(table([{k: v for k, v in i.items() if k != "color_space" or True} for i in d["images"]], opts))
        if d["embedded_files"]:
            out.append("\n### Embedded files\n")
            out.append(table(d["embedded_files"], opts))
        return "\n".join(out)


def _dominant_dir(spans):
    c = {}
    for s in spans:
        c[s[6]] = c.get(s[6], 0) + 1
    return max(c, key=c.get) if c else None


def _count_outline(items):
    return sum(1 + _count_outline(i.get("children", [])) for i in items)


def _plain(doc, v, depth=4):
    """JSON-friendly copy of a PDF value (refs shown as 'n g R', not followed)."""
    if depth < 0:
        return "…"
    if isinstance(v, Ref):
        return repr(v)
    if isinstance(v, Name):
        return "/" + v
    if isinstance(v, PStr) or isinstance(v, bytes):
        t = text_string(bytes(v))
        if v.startswith((b"\xfe\xff", b"\xef\xbb\xbf")) or all(32 <= c < 127 or c in b"\r\n\t" for c in v):
            return t
        return "<" + bytes(v[:256]).hex() + (">" if len(v) <= 256 else "…>")
    if isinstance(v, list):
        return [_plain(doc, x, depth - 1) for x in v[:200]] + (["…"] if len(v) > 200 else [])
    if isinstance(v, dict):
        return {k: _plain(doc, x, depth - 1) for k, x in list(v.items())[:200]}
    if isinstance(v, Stream):
        return {"stream": _plain(doc, v.dict, depth - 1)}
    return v


def _xmp_fields(txt: str) -> dict:
    out = {}
    for tag in ("dc:title", "dc:creator", "dc:description", "dc:subject", "xmp:CreatorTool", "xmp:CreateDate", "xmp:ModifyDate",
                "pdf:Producer", "pdf:Keywords", "pdfaid:part", "pdfaid:conformance", "xmpMM:DocumentID"):
        m = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", txt, re.S)
        val = None
        if m:
            lis = re.findall(r"<rdf:li\b[^>]*>(.*?)</rdf:li>", m.group(1), re.S)
            val = "; ".join(x.strip() for x in lis) if lis else m.group(1).strip()
        else:
            m = re.search(rf"\b{tag}=\"([^\"]*)\"", txt)
            val = m.group(1) if m else None
        if val:
            out[tag.split(":")[1].lower() if tag.startswith("dc:") else tag] = _xml_unescape(val)
    return out


def _xml_unescape(s):
    return s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&")


PAPERS = {"A4": (595, 842), "Letter": (612, 792), "Legal": (612, 1008), "A3": (842, 1191), "A5": (420, 595), "Tabloid": (792, 1224)}


def _paper(w, h):
    for nm, (a, b) in PAPERS.items():
        if abs(min(w, h) - a) < 3 and abs(max(w, h) - b) < 3:
            return nm + (" landscape" if w > h else "")
    return None
