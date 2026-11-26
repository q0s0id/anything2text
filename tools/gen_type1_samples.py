"""Generate the Type 1 font samples in tests/samples/fonts (stdlib only; own eexec / charstring encryption, so the
samples do not depend on a2t's decoder):

* ``t1_tiny.pfb``: synthetic PFB (ASCII / binary / ASCII / EOF segments), custom Encoding array, lenIV 4,
  RD/ND/NP procedures; hand-written charstrings exercising every Type 1 operator: hsbw, sbw, rmoveto / hmoveto /
  vmoveto, rlineto / hlineto / vlineto, rrcurveto / hvcurveto / vhcurveto, closepath, callsubr / return, flex via
  Subrs 0-2 (OtherSubrs 1 / 2 / 0 + pop pop setcurrentpoint), hint replacement (OtherSubrs 3 + pop + callsubr),
  hstem / vstem / hstem3 / vstem3, dotsection, div, 32-bit numbers (255 prefix), seac (Aacute = A + acute),
  an open path ended by the next rmoveto and a trailing lone rmoveto.
* ``t1_tiny.pfa``: the same glyphs as a PFA with the eexec section in hex, StandardEncoding, lenIV 0 and the
  ``-|`` / ``|-`` / ``|`` procedure names.
* ``p052_roman_subset.pfb``: real URW P052-Roman (AGPL + font exception, like p052_subset.otf) cut down to a few
  glyphs (CharStrings dict rewritten, eexec re-encrypted, all Subrs kept) when the system font is present.
* ``cff_tiny.cff``: the raw 'CFF ' table of cff_tiny.otf (bare CFF file).
* ``../swf/definefont4_cff.swf``: SWF 10 with a DefineFont4 tag whose FontData is cff_tiny.otf.
"""
import os
import re
import struct

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
F = os.path.join(ROOT, "tests", "samples", "fonts")
SWF = os.path.join(ROOT, "tests", "samples", "swf")
P052 = "/usr/share/fonts/X11/Type1/P052-Roman.pfb"

OPS = {"hstem": 1, "vstem": 3, "vmoveto": 4, "rlineto": 5, "hlineto": 6, "vlineto": 7, "rrcurveto": 8, "closepath": 9,
       "callsubr": 10, "return": 11, "hsbw": 13, "endchar": 14, "rmoveto": 21, "hmoveto": 22, "vhcurveto": 30,
       "hvcurveto": 31, "dotsection": (12, 0), "vstem3": (12, 1), "hstem3": (12, 2), "seac": (12, 6), "sbw": (12, 7),
       "div": (12, 12), "callothersubr": (12, 16), "pop": (12, 17), "setcurrentpoint": (12, 33)}


def enc_num(v):
    if -107 <= v <= 107:
        return bytes([v + 139])
    if 108 <= v <= 1131:
        v -= 108
        return bytes([247 + (v >> 8), v & 255])
    if -1131 <= v <= -108:
        v = -v - 108
        return bytes([251 + (v >> 8), v & 255])
    return b"\xff" + struct.pack(">i", v)


def compile_cs(prog):
    out = b""
    for t in prog:
        if isinstance(t, str):
            o = OPS[t]
            out += bytes(o) if isinstance(o, tuple) else bytes([o])
        elif isinstance(t, int):
            out += enc_num(t)
        else:
            raise ValueError(t)
    return out


def encrypt(data, r):
    out = bytearray()
    for p in data:
        c = p ^ (r >> 8)
        out.append(c)
        r = ((c + r) * 52845 + 22719) & 0xFFFF
    return bytes(out)


def decrypt(data, r):
    out = bytearray()
    for c in data:
        out.append(c ^ (r >> 8))
        r = ((c + r) * 52845 + 22719) & 0xFFFF
    return bytes(out)


def cs_crypt(prog, leniv):
    if leniv < 0:                      # lenIV -1: charstrings stored unencrypted
        return compile_cs(prog)
    return encrypt(bytes(range(17, 17 + leniv)) + compile_cs(prog), 4330)


def flex(ref, pts, end_abs, fd=50):
    """Standard flex call sequence: reference point + 6 points (each relative to the previous)."""
    seq = [1, "callsubr"]
    for dx, dy in [ref] + pts:
        seq += [dx, dy, "rmoveto", 2, "callsubr"]
    return seq + [fd, end_abs[0], end_abs[1], 0, "callsubr"]


SUBRS = [
    [3, 0, "callothersubr", "pop", "pop", "setcurrentpoint", "return"],      # 0: flex end
    [0, 1, "callothersubr", "return"],                                       # 1: flex start
    [0, 2, "callothersubr", "return"],                                       # 2: flex point
    ["return"],                                                              # 3: hint replacement no-op
    [0, 40, "hstem", 300, 50, "vstem", "return"],                            # 4: replacement hints
    [100, 0, "rlineto", 0, 100, "rlineto", "return"],                        # 5: drawing subr
    [5, "callsubr", -100, 0, "rlineto", "return"],                           # 6: nested subr
]
# C: start (50, 300) after hsbw 50; flex: ref (+100,0) then 6 points; absolute end (50+300, 300)
C_FLEX = flex((100, 0), [(-50, 0), (50, 20), (50, 0), (50, 0), (50, -20), (50, 0)], (350, 300))
GLYPHS = {
    ".notdef": [0, 500, "hsbw", "endchar"],
    "space": [0, 250, "hsbw", "endchar"],
    "A": [50, 700, "hsbw", 0, 40, "hstem", 660, 40, "hstem", 50, 60, "vstem",
          0, 20, 300, 20, 600, 20, "hstem3", 50, 30, 300, 30, 550, 30, "vstem3",
          0, 0, "rmoveto", 500, "hlineto", 300, 700, "rlineto", -200, -50, "rlineto", 20, "vlineto", -100, 30,
          "rlineto", "closepath", "dotsection", 150, "hmoveto", 50, "vmoveto", 100, 0, "rlineto", 0, 50, "rlineto",
          "closepath", "dotsection", "endchar"],
    "B": [40, 640, "hsbw", 10, 20, "rmoveto", 10, 20, 30, 40, 50, 60, "rrcurveto",
          30, 40, 50, 60, "hvcurveto", 10, 20, 30, 40, "vhcurveto", -200, "hlineto", "closepath", "endchar"],
    "C": [50, 800, "hsbw", 0, 300, "rmoveto"] + C_FLEX + [0, -100, "rlineto", -300, 0, "rlineto", "closepath",
          4, 1, 3, "callothersubr", "pop", "callsubr", 0, 300, "rmoveto", 100, 0, "rlineto", 0, 50, "rlineto",
          "closepath", "endchar"],
    "D": [0, 600, "hsbw", 100, 100, "rmoveto", 6, "callsubr", "closepath", "endchar"],
    "E": [70000, 1000, "div", 650, "hsbw", 1000, 3, "div", 0, "rmoveto", 70000, 0, "rlineto",   # 32-bit numbers
          -50000, 1000, "div", 25, 2, "div", "rlineto", "closepath", "endchar"],
    "F": [20, 10, 600, 0, "sbw", 30, 40, "rmoveto", 100, 0, "rlineto", 0, 100, "rlineto", "closepath", "endchar"],
    "G": [0, 500, "hsbw", 100, 100, "rmoveto", 50, 0, "rlineto", 0, 50, "rlineto",                # open path
          100, 0, "rmoveto", 30, 30, "rlineto", -30, 0, "rlineto", 200, 0, "rmoveto", "endchar"],  # trailing lone move
    "acute": [100, 400, "hsbw", 100, 600, "rmoveto", 80, 100, "rlineto", -40, 10, "rlineto", "closepath", "endchar"],
    "Aacute": [30, 700, "hsbw", 20, 100, 50, 65, 194, "seac"],
}
CUSTOM_ENC = {32: "space", 65: "A", 66: "B", 67: "C", 68: "D", 69: "E", 70: "F", 71: "G", 194: "acute", 193: "Aacute",
              200: "A"}


def font_program(name, glyphs, subrs, std_encoding, leniv, rd=("RD", "ND", "NP")):
    RD, ND, NP = rd
    clear = [f"%!PS-AdobeFont-1.0: {name} 001.000", "%%Title: a2t Type 1 test font", f"11 dict begin",
             "/FontInfo 9 dict dup begin", "/version (001.000) readonly def",
             "/Notice (a2t test font \\(synthetic\\)) readonly def", "/FullName (a2t Type1 Tiny) readonly def",
             "/FamilyName (a2t Type1) readonly def", "/Weight (Regular) readonly def", "/ItalicAngle -12.5 def",
             "/isFixedPitch false def", "/UnderlinePosition -100 def", "/UnderlineThickness 50 def", "end readonly def",
             f"/FontName /{name} def", "/PaintType 0 def", "/FontType 1 def",
             "/FontMatrix [0.001 0 0 0.001 0 0] readonly def", "/UniqueID 4999999 def"]
    if std_encoding:
        clear.append("/Encoding StandardEncoding def")
    else:
        clear.append("/Encoding 256 array")
        clear.append("0 1 255 {1 index exch /.notdef put} for")
        clear += [f"dup {c} /{n} put" for c, n in sorted(CUSTOM_ENC.items())]
        clear.append("readonly def")
    clear += ["/FontBBox {-100 -200 1200 900} readonly def", "currentdict end", "currentfile eexec"]
    clear_b = ("\n".join(clear) + "\n").encode()
    priv = [b"dup /Private 12 dict dup begin",
            f"/{RD}{{string currentfile exch readstring pop}}executeonly def".encode(),
            f"/{ND}{{noaccess def}}executeonly def".encode(), f"/{NP}{{noaccess put}}executeonly def".encode(),
            b"/BlueValues [-10 0 700 710] def", b"/OtherBlues [-200 -190] def", b"/BlueScale 0.039625 def",
            b"/StdHW [40] def", b"/StdVW [60] def", b"/StemSnapH [40 44] def", b"/StemSnapV [60 64] def",
            b"/ForceBold false def", f"/lenIV {leniv} def".encode(), b"/MinFeature {16 16} def", b"/password 5839 def",
            b"/OtherSubrs [{}{}{}{systemdict /internaldict known not {pop 3} {1183615869 systemdict /internaldict get exec "
            b"dup /startlock known {/startlock get exec} {dup /strtlck known {/strtlck get exec} {pop 3} ifelse} ifelse} "
            b"ifelse} executeonly] noaccess def",
            f"/Subrs {len(subrs)} array".encode()]
    body = b"\n".join(priv) + b"\n"
    for i, s in enumerate(subrs):
        e = cs_crypt(s, leniv)
        body += f"dup {i} {len(e)} {RD} ".encode() + e + f" {NP}\n".encode()
    body += f"{ND}\n2 index /CharStrings {len(glyphs)} dict dup begin\n".encode()
    for g, p in glyphs.items():
        e = cs_crypt(p, leniv)
        body += f"/{g} {len(e)} {RD} ".encode() + e + f" {ND}\n".encode()
    body += b"end\nend\nreadonly put\nnoaccess put\ndup/FontName get exch definefont pop\nmark currentfile closefile\n"
    enc = encrypt(b"\x11\x22\x33\x44" + body, 55665)
    trailer = ("\n" + "\n".join(["0" * 64] * 8) + "\ncleartomark\n").encode()
    return clear_b, enc, trailer


def pfb(clear, enc, trailer):
    seg = lambda t, b: b"\x80" + bytes([t]) + struct.pack("<I", len(b)) + b
    return seg(1, clear) + seg(2, enc) + seg(1, trailer) + b"\x80\x03"


def pfa(clear, enc, trailer):
    h = enc.hex()
    return clear + "\n".join(h[i:i + 64] for i in range(0, len(h), 64)).encode() + trailer


def p052_subset(keep):
    data = open(P052, "rb").read()
    segs, p = [], 0
    while p < len(data) and data[p] == 0x80 and data[p + 1] != 3:
        ln = struct.unpack_from("<I", data, p + 2)[0]
        segs.append((data[p + 1], data[p + 6:p + 6 + ln]))
        p += 6 + ln
    clear = b"".join(b for t, b in segs if t == 1 and b is segs[0][1])
    enc = b"".join(b for t, b in segs if t == 2)
    trailer = segs[-1][1]
    plain = decrypt(enc, 55665)
    m = re.search(rb"/CharStrings (\d+) dict dup begin\s*", plain)
    head, rest = plain[:m.start()], plain[m.end():]
    out, i, names = [], 0, []
    pat = re.compile(rb"/(\S+) (\d+) RD ")
    while True:
        mm = pat.match(rest, i)
        if not mm:
            break
        ln = int(mm.group(2))
        end = mm.end() + ln
        nd = rest.index(b"\n", end) + 1
        if mm.group(1).decode() in keep:
            out.append(rest[i:nd])
            names.append(mm.group(1).decode())
        i = nd
    tail = rest[i:]
    new = head + b"/CharStrings %d dict dup begin\n" % len(out) + b"".join(out) + tail
    return pfb(clear, encrypt(new, 55665), trailer), names


def cff_from_otf(path):
    d = open(path, "rb").read()
    n = struct.unpack_from(">H", d, 4)[0]
    for k in range(n):
        tag, _cs, off, ln = struct.unpack_from(">4sIII", d, 12 + 16 * k)
        if tag == b"CFF ":
            return d[off:off + ln]
    raise SystemExit("no CFF table")


def swf_definefont4(font_data):
    def tag(code, body):
        return struct.pack("<H", (code << 6) | 0x3F) + struct.pack("<I", len(body)) + body
    rect = bytes([0x78, 0x00, 0x05, 0x5F, 0x00, 0x00, 0x0F, 0xA0, 0x00])   # nbits=15: 0 11000 0 8000 twips
    body = rect + struct.pack("<HH", 24 << 8, 1)
    body += tag(69, struct.pack("<I", 0))                                     # FileAttributes
    body += tag(91, struct.pack("<HB", 1, 0x04) + b"A2TCffTiny\0" + font_data)  # DefineFont4, HasFontData
    body += struct.pack("<H", 1 << 6) + struct.pack("<H", 0)                  # ShowFrame, End
    return b"FWS" + bytes([10]) + struct.pack("<I", 8 + len(body)) + body


def main():
    clear, enc, tr = font_program("A2TType1Tiny", GLYPHS, SUBRS, False, 4)
    open(os.path.join(F, "t1_tiny.pfb"), "wb").write(pfb(clear, enc, tr))
    clear, enc, tr = font_program("A2TType1Tiny", GLYPHS, SUBRS, True, 0, ("-|", "|-", "|"))
    open(os.path.join(F, "t1_tiny.pfa"), "wb").write(pfa(clear, enc, tr))
    if os.path.exists(P052):
        data, names = p052_subset({".notdef", "space", "A", "B", "O", "a", "e", "g", "ampersand", "at", "fi", "Aacute",
                                   "acute", "Q", "S", "dollar"})
        open(os.path.join(F, "p052_roman_subset.pfb"), "wb").write(data)
        print("p052 subset glyphs:", names)
    open(os.path.join(F, "cff_tiny.cff"), "wb").write(cff_from_otf(os.path.join(F, "cff_tiny.otf")))
    open(os.path.join(SWF, "definefont4_cff.swf"), "wb").write(swf_definefont4(open(os.path.join(F, "cff_tiny.otf"), "rb").read()))
    for n in ("t1_tiny.pfb", "t1_tiny.pfa", "p052_roman_subset.pfb", "cff_tiny.cff"):
        p = os.path.join(F, n)
        if os.path.exists(p):
            print(n, os.path.getsize(p))


if __name__ == "__main__":
    main()
