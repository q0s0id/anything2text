"""Hand-written RTF samples for tests/samples/rtf/:

* doc.rtf        fonts (Cyrillic charset 204 font, symbol), colours, stylesheet with headings, \\info (title/author/
                 creatim/revtim/nofwords), bold/italic/underline/strike/super runs, \\u with \\uc1 fallback, surrogate
                 pair, \\'hh in a cp1251 font, \\~ \\_ \\emdash, table 3x2, bullet + numbered lists (\\listtext), HYPERLINK
                 field, footnote, header/footer, PNG \\pict (hex) inside \\*\\shppict + \\nonshppict WMF alternate,
                 \\bin picture, OLE1 Package object (\\objdata) carrying hello.txt, \\*\\unknown ignorable destination,
                 \\*\\themedata hex zip.
* outlook-html.rtf  Outlook HTML-in-RTF (\\fromhtml1, \\*\\htmltag, \\htmlrtf) for de-encapsulation.
* sjis.rtf       \\ansicpg932 with DBCS \\'hh pairs and a \\fcharset128 font.

  python3 tools/gen_rtf_samples.py [outdir]
"""
import io
import os
import struct
import sys
import zipfile

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360f8cfc000000301010018dd8db00000000049454e44ae426082")
WMF = bytes.fromhex("0100090000030f0000000000000000000000") + b"\x03\x00\x00\x00\x00\x00"


def hexlines(b, w=64):
    h = b.hex()
    return "\n".join(h[i:i + w] for i in range(0, len(h), w))


def lpstr(s):
    b = s.encode("cp1252") + b"\0"
    return struct.pack("<I", len(b)) + b


def ole1_package(name, payload):
    native = b"\x02\x00" + name.encode() + b"\0" + ("C:\\tmp\\" + name).encode() + b"\0" + b"\x00\x00\x03\x00"
    tmp = ("C:\\Users\\q0s\\AppData\\Local\\Temp\\" + name).encode() + b"\0"
    native = b"\x02\x00" + name.encode() + b"\0" + ("C:\\tmp\\" + name).encode() + b"\0" + b"\x03\x00" + struct.pack("<I", len(tmp)) + tmp
    native += struct.pack("<I", len(payload)) + payload
    return struct.pack("<II", 0x00000501, 2) + lpstr("Package") + lpstr("") + lpstr("") + struct.pack("<I", len(native)) + native + \
        struct.pack("<II", 0x00000501, 0)  # presentation header stub (NULL)


def theme_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("theme/theme/theme1.xml", '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Office"/>')
    return buf.getvalue()


DOC = r"""{\rtf1\ansi\ansicpg1252\deff0\uc1
{\fonttbl{\f0\froman\fcharset0\fprq2 Times New Roman;}{\f1\fswiss\fcharset204 Arial Cyr;}{\f2\fnil\fcharset2 Symbol;}
{\f3\fmodern\fcharset0 Courier New{\*\falt Courier};}}
{\colortbl;\red255\green0\blue0;\red0\green102\blue204;}
{\stylesheet{\s0\ql Normal;}{\s1\sbasedon0\snext0\outlinelevel0\b\fs32 heading 1;}{\s2\sbasedon0\snext0\b\fs28 heading 2;}{\*\cs10 Default Paragraph Font;}}
{\*\generator q0gen 1.0;}
{\info{\title q0editor notes}{\author \u1040?\u1088?\u1090?\u1077?\u1084?}{\company q0id.com}{\keywords rtf, test}
{\creatim\yr2026\mo11\dy26\hr7\min30}{\revtim\yr2026\mo11\dy26\hr7\min45\sec10}{\version3}{\nofwords42}{\doccomm made by hand}}
{\header \pard\plain Page header text\par}
{\footer \pard\plain Footer \chpgn\par}
{\*\unknowndest this text must not reach the body}
\pard\plain\s1\outlinelevel0\b\fs32 Introduction\par
\pard\plain\s0 Plain text with \b bold\b0 , \i italic\i0 , \ul underline\ulnone , \strike gone\strike0  and H\sub 2\nosupersub O.\par
\pard\plain Unicode: caf\u233?, \u-3913? ok, emoji \u-10179?\u-8704? and {\f1 \'cf\'f0\'e8\'e2\'e5\'f2} plus nbsp\~here, nb\_hyphen \emdash dash.\par
\pard\plain\s2\b\fs28 Table\par
\pard\plain
\trowd\trgaph108\cellx3000\cellx6000\intbl Tool\cell Ext\cell\row
\trowd\cellx3000\cellx6000\intbl q0editor\cell .q1s\cell\row
\trowd\cellx3000\cellx6000\intbl q0v\cell .q0v | lossless\cell\row
\pard\plain After the table.\par
{\listtext\pard\plain \f2 \'b7\tab}\pard\plain\ls1\ilvl0 First bullet\par
{\listtext\pard\plain \f2 \'b7\tab}\pard\plain\ls1\ilvl1 Nested bullet\par
{\listtext\pard\plain 1.\tab}\pard\plain\ls2\ilvl0 Numbered one\par
{\listtext\pard\plain 2.\tab}\pard\plain\ls2\ilvl0 Numbered two\par
\pard\plain See {\field{\*\fldinst{HYPERLINK "https://q0id.com/"}}{\fldrslt{\ul\cf2 q0id.com}}} for more{\super\chftn{\footnote\pard\plain{\super\chftn} A footnote about q0lang.}}.\par
\pard\plain Picture: {\*\shppict{\pict\pngblip\picw1\pich1\picwgoal15\pichgoal15
@PNG@
}}{\nonshppict{\pict\wmetafile8\picw1\pich1 @WMF@}}\par
\pard\plain Binary picture: {\pict\jpegblip\picw1\pich1\bin4 @BIN@}\par
\pard\plain Object: {\object\objemb{\*\objclass Package}\objw100\objh100{\*\objdata
@OLE@
}{\result {\pict\wmetafile8 @WMF@}}}\par
{\*\themedata @THEME@}
\pard\plain Last line\line second line.\par
}"""

HTML = r"""{\rtf1\ansi\ansicpg1252\fromhtml1 \fbidis \deff0{\fonttbl
{\f0\fswiss\fcharset0 Arial;}{\f1\fmodern Courier New;}}
{\colortbl\red0\green0\blue0;\red0\green0\blue255;}
\uc1\pard\plain\deftab360 \f0\fs24
{\*\htmltag19 <html>}{\*\htmltag34 <head>}{\*\htmltag41 <title>}Outlook HTML{\*\htmltag49 </title>}{\*\htmltag1 }{\*\htmltag42 </head>}
{\*\htmltag50 <body>}\htmlrtf {\htmlrtf0
{\*\htmltag64 <h1>}\htmlrtf {\b\fs32 \htmlrtf0 Weekly update\htmlrtf }\htmlrtf0 {\*\htmltag72 </h1>}
{\*\htmltag64 <p>}\htmlrtf {\htmlrtf0 Hello {\*\htmltag84 <b>}\htmlrtf {\b \htmlrtf0 team\htmlrtf }\htmlrtf0 {\*\htmltag92 </b>}, see {\*\htmltag84 <a href="https://q0id.com/">}\htmlrtf {\field{\*\fldinst{HYPERLINK "https://q0id.com/"}}{\fldrslt\cf1\ul \htmlrtf0 q0id.com\htmlrtf }}\htmlrtf0 {\*\htmltag92 </a>} \'e9t\'e9.
\htmlrtf\par\htmlrtf0}\htmlrtf0 {\*\htmltag72 </p>}
{\*\htmltag64 <ul>}{\*\htmltag64 <li>}one{\*\htmltag72 </li>}{\*\htmltag64 <li>}two{\*\htmltag72 </li>}{\*\htmltag72 </ul>}
\htmlrtf }\htmlrtf0 {\*\htmltag58 </body>}{\*\htmltag27 </html>}}"""

SJIS = r"""{\rtf1\ansi\ansicpg932\deff0{\fonttbl{\f0\fnil\fcharset128 MS Gothic;}}
\pard\plain \'93\'fa\'96\'7b\'8c\'ea\'82\'cc\'83\'65\'83\'4c\'83\'58\'83\'67 q0lang\par
}"""


def main(out):
    os.makedirs(out, exist_ok=True)
    doc = DOC.replace("@PNG@", hexlines(PNG)).replace("@WMF@", WMF.hex()).replace("@OLE@", hexlines(ole1_package("hello.txt", b"hello from an OLE package\n")))
    doc = doc.replace("@THEME@", hexlines(theme_zip()))
    b = doc.encode("latin-1").replace(b"@BIN@", b"\xff\xd8\xff\xd9")
    files = {"doc.rtf": b, "outlook-html.rtf": HTML.encode("latin-1"), "sjis.rtf": SJIS.encode("latin-1")}
    for n, d in files.items():
        with open(os.path.join(out, n), "wb") as f:
            f.write(d)
        print(n, len(d))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "rtf"))
