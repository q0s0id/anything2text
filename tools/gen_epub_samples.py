"""Hand-made EPUB samples for tests/samples/epub/ (stdlib zipfile, hand-written OPF/NCX/nav/XHTML):

* book3.epub  EPUB 3: nav (toc + landmarks + page-list) and NCX, refines metadata, 3 spine items (one
  non-linear), a chapter with a table/list/image/footnote link, cover image, CSS, IDPF-obfuscated font.
* book2.epub  EPUB 2: NCX only, opf:role/file-as, guide, named HTML entities, OPF in a sub folder, an
  Adobe-obfuscated font and a spine item via a manifest fallback.

  python3 tools/gen_epub_samples.py [outdir]
"""
import hashlib
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360f8cfc000000301010018dd8db00000000049454e44ae426082")
FONT = open(os.path.join(HERE, "..", "tests", "samples", "fonts", "tiny.ttf"), "rb").read()
CONTAINER = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="{opf}" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""


def xhtml(title, body):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en">
<head><title>{title}</title><link rel="stylesheet" type="text/css" href="../css/style.css"/></head>
<body>{body}</body></html>"""


def idpf_obfuscate(data, uid):
    key = hashlib.sha1("".join(uid.split()).encode()).digest()
    return bytes(b ^ key[i % 20] for i, b in enumerate(data[:1040])) + data[1040:]


def adobe_obfuscate(data, uuid):
    key = bytes.fromhex(uuid.replace("urn:uuid:", "").replace("-", ""))
    return bytes(b ^ key[i % 16] for i, b in enumerate(data[:1024])) + data[1024:]


def write(path, parts):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        for n, d in parts:
            z.writestr(n, d if isinstance(d, bytes) else d.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)


def book3(out):
    uid = "urn:uuid:12345678-1234-5678-1234-567812345678"
    opf = f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id" xml:lang="en">
 <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
  <dc:identifier id="pub-id">{uid}</dc:identifier>
  <dc:identifier id="isbn">9780000000002</dc:identifier>
  <meta refines="#isbn" property="identifier-type" scheme="onix:codelist5">15</meta>
  <dc:title id="t1">The q0idmation Handbook</dc:title>
  <meta refines="#t1" property="title-type">main</meta>
  <dc:title id="t2">Drawing with strokes</dc:title>
  <meta refines="#t2" property="title-type">subtitle</meta>
  <dc:creator id="c1">Артем</dc:creator>
  <meta refines="#c1" property="role" scheme="marc:relators">aut</meta>
  <meta refines="#c1" property="file-as">Q0S0ID</meta>
  <dc:contributor id="c2">Goji</dc:contributor>
  <meta refines="#c2" property="role" scheme="marc:relators">edt</meta>
  <dc:language>en</dc:language>
  <dc:publisher>q0id.com</dc:publisher>
  <dc:date>2026-11-26</dc:date>
  <dc:subject>Animation</dc:subject><dc:subject>Rust</dc:subject>
  <dc:description>&lt;p&gt;A short &lt;b&gt;guide&lt;/b&gt; to q0editor.&lt;/p&gt;</dc:description>
  <meta property="dcterms:modified">2026-11-26T04:00:00Z</meta>
  <meta property="belongs-to-collection" id="s1">q0 docs</meta>
  <meta name="cover" content="cover-img"/>
 </metadata>
 <manifest>
  <item id="nav" href="text/nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
  <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
  <item id="cover-img" href="images/cover.png" media-type="image/png" properties="cover-image"/>
  <item id="css" href="css/style.css" media-type="text/css"/>
  <item id="font" href="fonts/tiny.ttf" media-type="font/ttf"/>
  <item id="ch1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>
  <item id="ch2" href="text/ch%202.xhtml" media-type="application/xhtml+xml"/>
  <item id="notes" href="text/notes.xhtml" media-type="application/xhtml+xml"/>
 </manifest>
 <spine toc="ncx" page-progression-direction="ltr">
  <itemref idref="ch1"/><itemref idref="ch2"/><itemref idref="notes" linear="no"/>
 </spine>
</package>"""
    nav = xhtml("Contents", """<nav epub:type="toc" id="toc"><h1>Contents</h1><ol>
<li><a href="ch1.xhtml">1. Getting started</a><ol><li><a href="ch1.xhtml#install">Install</a></li></ol></li>
<li><a href="ch%202.xhtml">2. Strokes &amp; fills</a></li>
<li><span>Back matter</span><ol><li><a href="notes.xhtml">Notes</a></li></ol></li></ol></nav>
<nav epub:type="landmarks"><ol><li><a epub:type="bodymatter" href="ch1.xhtml">Start</a></li></ol></nav>
<nav epub:type="page-list" hidden=""><ol><li><a href="ch1.xhtml#p1">1</a></li><li><a href="ch%202.xhtml#p2">2</a></li></ol></nav>""")
    ncx = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head><meta name="dtb:uid" content="urn:uuid:12345678-1234-5678-1234-567812345678"/><meta name="dtb:depth" content="2"/></head>
<docTitle><text>The q0idmation Handbook</text></docTitle><navMap>
<navPoint id="n1" playOrder="1"><navLabel><text>1. Getting started</text></navLabel><content src="text/ch1.xhtml"/>
 <navPoint id="n2" playOrder="2"><navLabel><text>Install</text></navLabel><content src="text/ch1.xhtml#install"/></navPoint></navPoint>
<navPoint id="n3" playOrder="3"><navLabel><text>2. Strokes &amp; fills</text></navLabel><content src="text/ch%202.xhtml"/></navPoint>
</navMap></ncx>"""
    ch1 = xhtml("Getting started", """<section epub:type="chapter"><h1>Getting started</h1><span id="p1" epub:type="pagebreak"/>
<p>q0editor is a <strong>Rust</strong> animation editor.<a epub:type="noteref" href="notes.xhtml#n1">1</a></p>
<h2 id="install">Install</h2><ol><li>Download beta.6</li><li>Run <code>q0e</code></li></ol>
<figure><img src="../images/cover.png" alt="cover art"/><figcaption>The cover</figcaption></figure></section>""")
    ch2 = xhtml("Strokes", """<h1>Strokes &amp; fills</h1><span id="p2"/><table><tr><th>Tool</th><th>Key</th></tr><tr><td>Brush</td><td>B</td></tr><tr><td>Fill</td><td>F</td></tr></table>
<blockquote><p>Every stroke is a vector.</p></blockquote>""")
    notes = xhtml("Notes", """<aside epub:type="footnote" id="n1"><p>1. Linux port planned for beta.6.</p></aside>""")
    write(os.path.join(out, "book3.epub"), [
        ("META-INF/container.xml", CONTAINER.format(opf="OEBPS/content.opf")),
        ("META-INF/encryption.xml", """<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
<enc:EncryptedData><enc:EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/><enc:CipherData><enc:CipherReference URI="OEBPS/fonts/tiny.ttf"/></enc:CipherData></enc:EncryptedData></encryption>"""),
        ("OEBPS/content.opf", opf), ("OEBPS/toc.ncx", ncx), ("OEBPS/text/nav.xhtml", nav), ("OEBPS/text/ch1.xhtml", ch1),
        ("OEBPS/text/ch 2.xhtml", ch2), ("OEBPS/text/notes.xhtml", notes), ("OEBPS/images/cover.png", PNG),
        ("OEBPS/css/style.css", "body { font-family: serif; }\nh1 { color: #333; }\n"),
        ("OEBPS/fonts/tiny.ttf", idpf_obfuscate(FONT, uid)),
    ])


def book2(out):
    uuid = "urn:uuid:0f0e0d0c-0b0a-0908-0706-050403020100"
    opf = f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">
 <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
  <dc:title>q0lang Pocket Guide</dc:title>
  <dc:creator opf:role="aut" opf:file-as="Q0S0ID">Q0S0ID</dc:creator>
  <dc:language>ru</dc:language>
  <dc:identifier id="BookId" opf:scheme="UUID">{uuid}</dc:identifier>
  <dc:date opf:event="publication">2026</dc:date>
  <meta name="calibre:series" content="q0 docs"/>
 </metadata>
 <manifest>
  <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
  <item id="intro" href="intro.html" media-type="application/xhtml+xml"/>
  <item id="dtb" href="cmds.xml" media-type="application/x-custom+xml" fallback="cmds"/>
  <item id="cmds" href="cmds.html" media-type="application/xhtml+xml"/>
  <item id="font" href="tiny.ttf" media-type="application/x-font-truetype"/>
 </manifest>
 <spine toc="ncx"><itemref idref="intro"/><itemref idref="dtb"/></spine>
 <guide><reference type="text" title="Start" href="intro.html"/></guide>
</package>"""
    ncx = """<?xml version="1.0"?><!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head/><docTitle><text>q0lang</text></docTitle>
<navMap><navPoint id="a" playOrder="1"><navLabel><text>Введение</text></navLabel><content src="intro.html"/></navPoint>
<navPoint id="b" playOrder="2"><navLabel><text>Commands</text></navLabel><content src="cmds.html"/></navPoint></navMap>
<pageList><pageTarget value="1" type="normal"><navLabel><text>1</text></navLabel><content src="intro.html#p1"/></pageTarget></pageList></ncx>"""
    intro = """<?xml version="1.0" encoding="utf-8"?><!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" "http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Intro</title></head><body><h1>Введение</h1>
<p>q0lang&nbsp;runs on a VM&mdash;commands end in <code>!</code>.</p></body></html>"""
    cmds = """<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Commands</title></head><body><h2>Commands</h2>
<ul><li><code>do!</code></li><li><code>gorun!</code></li><li><code>gostop!</code></li></ul></body></html>"""
    write(os.path.join(out, "book2.epub"), [
        ("META-INF/container.xml", CONTAINER.format(opf="content/book.opf")),
        ("META-INF/encryption.xml", """<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><EncryptedData xmlns="http://www.w3.org/2001/04/xmlenc#">
<EncryptionMethod Algorithm="http://ns.adobe.com/pdf/enc#RC"/><CipherData><CipherReference URI="content/tiny.ttf"/></CipherData></EncryptedData></encryption>"""),
        ("content/book.opf", opf), ("content/toc.ncx", ncx), ("content/intro.html", intro), ("content/cmds.xml", "<cmds><c>do!</c></cmds>"),
        ("content/cmds.html", cmds), ("content/tiny.ttf", adobe_obfuscate(FONT, uuid)),
    ])


def main(out):
    os.makedirs(out, exist_ok=True)
    book3(out)
    book2(out)
    for n in sorted(os.listdir(out)):
        print(n, os.path.getsize(os.path.join(out, n)))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "tests", "samples", "epub"))
