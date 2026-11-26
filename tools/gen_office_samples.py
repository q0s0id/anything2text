"""Synthetic Office samples (stdlib zipfile + hand-written XML) for tests/samples/office/.

  python3 tools/gen_office_samples.py [outdir]
"""
import os
import sys
import zipfile

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKGREL = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360f8cfc000000301010018dd8db00000000049454e44ae426082")
CORE = ('<?xml version="1.0" encoding="UTF-8"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/"><dc:title>{t}</dc:title><dc:creator>Q0S0ID</dc:creator>'
        '<cp:lastModifiedBy>Артем</cp:lastModifiedBy><dcterms:created>2026-11-26T02:40:00Z</dcterms:created></cp:coreProperties>')
APP = '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>q0gen</Application><Pages>1</Pages></Properties>'


def rels(items):
    return f'<?xml version="1.0"?><Relationships {PKGREL}>' + "".join(
        f'<Relationship Id="{i}" Type="{REL}/{t}" Target="{g}"{" TargetMode=\"External\"" if ext else ""}/>' for i, t, g, ext in items) + "</Relationships>"


def ct(over):
    return ('<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="png" ContentType="image/png"/>' + "".join(f'<Override PartName="/{p}" ContentType="{c}"/>' for p, c in over) + "</Types>")


def root_rels(main):
    return rels([("rId1", "officeDocument", main, False), ("rId2", "metadata/core-properties", "docProps/core.xml", False),
                 ("rId3", "extended-properties", "docProps/app.xml", False)])


def write(path, parts):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in parts:
            z.writestr(n, d if isinstance(d, bytes) else d.encode("utf-8"))


def r(text, rpr=""):
    return f'<w:r>{"<w:rPr>" + rpr + "</w:rPr>" if rpr else ""}<w:t xml:space="preserve">{text}</w:t></w:r>'


def p(inner, style=None, num=None):
    ppr = ""
    if style or num:
        ppr = "<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "") + (f'<w:numPr><w:ilvl w:val="{num[1]}"/><w:numId w:val="{num[0]}"/></w:numPr>' if num else "") + "</w:pPr>"
    return f"<w:p>{ppr}{inner}</w:p>"


def docx(out):
    img = ('<w:r><w:drawing><wp:inline><wp:extent cx="914400" cy="914400"/><wp:docPr id="1" name="Logo" descr="q0 logo"/><a:graphic><a:graphicData>'
           '<pic:pic><pic:blipFill><a:blip r:embed="rId9"/></pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')
    body = "".join([
        p(r("Anything2text Report"), "Title"),
        p(r("Introduction"), "Heading1"),
        p(r("Plain, ") + r("bold", "<w:b/>") + r(" and ") + r("italic", "<w:i/>") + r(" and ") + r("under", '<w:u w:val="single"/>') +
          r(" H") + r("2", '<w:vertAlign w:val="subscript"/>') + r("O ") + r("gone", "<w:strike/>") + r(" end.")),
        p('<w:commentRangeStart w:id="0"/>' + r("See ") + f'<w:hyperlink r:id="rId8">{r("q0id.com", "<w:rStyle w:val=\"Hyperlink\"/>")}</w:hyperlink>' +
          r(" for more") + '<w:r><w:footnoteReference w:id="1"/></w:r>' + '<w:commentRangeEnd w:id="0"/><w:r><w:commentReference w:id="0"/></w:r>'),
        p(r("Details"), "Heading2"),
        p(r("First bullet"), "ListParagraph", ("1", 0)),
        p(r("Nested bullet"), "ListParagraph", ("1", 1)),
        p(r("Second bullet"), "ListParagraph", ("1", 0)),
        p(r("Step one"), None, ("2", 0)),
        p(r("Step two"), None, ("2", 0)),
        p(r("Edited: ") + '<w:ins w:id="5" w:author="Артем" w:date="2026-11-26T02:00:00Z">' + r("added words") + "</w:ins>" +
          '<w:del w:id="6" w:author="Goji" w:date="2026-11-26T02:01:00Z"><w:r><w:delText>removed words</w:delText></w:r></w:del>' + r(".") +
          '<w:r><w:endnoteReference w:id="2"/></w:r>'),
        '<w:tbl><w:tr><w:trPr><w:tblHeader/></w:trPr><w:tc><w:p><w:r><w:t>Format</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Ext</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:p><w:r><w:t>q0lang</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>.q0l</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p><w:r><w:t>spans both</w:t></w:r></w:p></w:tc></w:tr></w:tbl>',
        p(img),
        '<w:sdt><w:sdtContent>' + p(r("Inside content control")) + '</w:sdtContent></w:sdt>',
        '<w:sectPr><w:headerReference w:type="default" r:id="rId6"/><w:footerReference w:type="default" r:id="rId7"/><w:pgSz w:w="11906" w:h="16838"/></w:sectPr>'])
    doc = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W}><w:body>{body}</w:body></w:document>'
    styles = (f'<w:styles {W}><w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/></w:style>'
              '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style>'
              '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Heading1"/></w:style>'
              '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/></w:style>'
              '<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/></w:style></w:styles>')
    numbering = (f'<w:numbering {W}><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl><w:lvl w:ilvl="1"><w:numFmt w:val="bullet"/></w:lvl></w:abstractNum>'
                 '<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/></w:lvl></w:abstractNum>'
                 '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num><w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num></w:numbering>')
    notes = lambda k: (f'<w:{k}s {W}><w:{k} w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:{k}>'
                       f'<w:{k} w:id="{1 if k == "footnote" else 2}"><w:p><w:r><w:t>{"A footnote about q0id." if k == "footnote" else "An endnote."}</w:t></w:r></w:p></w:{k}></w:{k}s>')
    comments = f'<w:comments {W}><w:comment w:id="0" w:author="Goji" w:initials="G" w:date="2026-11-26T02:30:00Z"><w:p><w:r><w:t>Check this link</w:t></w:r></w:p></w:comment></w:comments>'
    hdr = f'<w:hdr {W}><w:p><w:r><w:t>Header text</w:t></w:r></w:p></w:hdr>'
    ftr = f'<w:ftr {W}><w:p><w:r><w:t>Page footer</w:t></w:r></w:p></w:ftr>'
    drels = rels([("rId1", "styles", "styles.xml", False), ("rId2", "numbering", "numbering.xml", False), ("rId3", "footnotes", "footnotes.xml", False),
                  ("rId4", "endnotes", "endnotes.xml", False), ("rId5", "comments", "comments.xml", False), ("rId6", "header", "header1.xml", False),
                  ("rId7", "footer", "footer1.xml", False), ("rId8", "hyperlink", "https://q0id.com/", True), ("rId9", "image", "media/image1.png", False)])
    write(out, [("[Content_Types].xml", ct([("word/document.xml", "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml")])),
                ("_rels/.rels", root_rels("word/document.xml")), ("docProps/core.xml", CORE.format(t="Sample DOCX")), ("docProps/app.xml", APP),
                ("word/document.xml", doc), ("word/_rels/document.xml.rels", drels), ("word/styles.xml", styles), ("word/numbering.xml", numbering),
                ("word/footnotes.xml", notes("footnote")), ("word/endnotes.xml", notes("endnote")), ("word/comments.xml", comments),
                ("word/header1.xml", hdr), ("word/footer1.xml", ftr), ("word/media/image1.png", PNG),
                ("word/customXml/unknown.bin", b"\x00\x01opaque")])


S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
C = 'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def xlsx(out):
    wb = (f'<workbook {S}><workbookPr/><sheets><sheet name="Data" sheetId="1" r:id="rId1"/><sheet name="Secret" sheetId="2" state="hidden" r:id="rId2"/></sheets>'
          '<definedNames><definedName name="Total">Data!$C$5</definedName><definedName name="Local" localSheetId="1">Secret!$A$1</definedName></definedNames>'
          '<calcPr calcId="191029"/></workbook>')
    wrels = rels([("rId1", "worksheet", "worksheets/sheet1.xml", False), ("rId2", "worksheet", "worksheets/sheet2.xml", False),
                  ("rId3", "sharedStrings", "sharedStrings.xml", False), ("rId4", "styles", "styles.xml", False)])
    sst = (f'<sst {S} count="5" uniqueCount="5"><si><t>Item</t></si><si><t>Price</t></si><si><t>Qty</t></si><si><r><t>Ap</t></r><r><rPr><b/></rPr><t>ple</t></r></si>'
           '<si><t>Banana</t><rPh sb="0" eb="1"><t>バ</t></rPh></si></sst>')
    styles = (f'<styleSheet {S}><numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd hh:mm"/></numFmts>'
              '<cellXfs count="5"><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="10"/><xf numFmtId="164"/><xf numFmtId="4"/></cellXfs></styleSheet>')
    sh1 = (f'<worksheet {S}><dimension ref="A1:D6"/><sheetData>'
           '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c><c r="D1" t="inlineStr"><is><t>When</t></is></c></row>'
           '<row r="2"><c r="A2" t="s"><v>3</v></c><c r="B2" s="4"><v>1234.5</v></c><c r="C2"><v>3</v></c><c r="D2" s="1"><v>46352</v></c></row>'
           '<row r="3"><c r="A3" t="s"><v>4</v></c><c r="B3"><v>0.25</v></c><c r="C3"><v>7</v></c><c r="D3" s="3"><v>46352.75</v></c></row>'
           '<row r="4"><c r="A4" t="b"><v>1</v></c><c r="B4" s="2"><v>0.125</v></c><c r="C4" t="e"><v>#DIV/0!</v></c></row>'
           '<row r="5"><c r="A5" t="str"><f>"Sum"</f><v>Sum</v></c><c r="B5"><f t="shared" ref="B5:C5" si="0">SUM(B2:B3)</f><v>1234.75</v></c>'
           '<c r="C5"><f t="shared" si="0"/><v>10</v></c></row>'
           '<row r="6" hidden="1"><c r="A6"><v>99</v></c></row></sheetData>'
           '<mergeCells count="1"><mergeCell ref="A7:D7"/></mergeCells></worksheet>')
    s1rels = rels([("rId1", "comments", "../comments1.xml", False), ("rId2", "drawing", "../drawings/drawing1.xml", False)])
    sh2 = f'<worksheet {S}><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>hidden data</t></is></c></row></sheetData></worksheet>'
    comments = f'<comments {S}><authors><author>Артем</author></authors><commentList><comment ref="B2" authorId="0"><text><r><t>price in RUB</t></r></text></comment></commentList></comments>'
    drawing = '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"/>'
    drels = rels([("rId1", "chart", "../charts/chart1.xml", False)])
    chart = (f'<c:chartSpace {C}><c:chart><c:title><c:tx><c:rich><a:p><a:r><a:t>Prices</a:t></a:r></a:p></c:rich></c:tx></c:title><c:plotArea>'
             '<c:barChart><c:ser><c:tx><c:strRef><c:f>Data!$B$1</c:f><c:strCache><c:pt idx="0"><c:v>Price</c:v></c:pt></c:strCache></c:strRef></c:tx>'
             '<c:cat><c:strRef><c:f>Data!$A$2:$A$3</c:f></c:strRef></c:cat><c:val><c:numRef><c:f>Data!$B$2:$B$3</c:f><c:numCache><c:pt idx="0"><c:v>1234.5</c:v></c:pt>'
             '<c:pt idx="1"><c:v>0.25</c:v></c:pt></c:numCache></c:numRef></c:val></c:ser></c:barChart></c:plotArea></c:chart></c:chartSpace>')
    write(out, [("[Content_Types].xml", ct([("xl/workbook.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml")])),
                ("_rels/.rels", root_rels("xl/workbook.xml")), ("docProps/core.xml", CORE.format(t="Sample XLSX")), ("docProps/app.xml", APP),
                ("xl/workbook.xml", wb), ("xl/_rels/workbook.xml.rels", wrels), ("xl/sharedStrings.xml", sst), ("xl/styles.xml", styles),
                ("xl/worksheets/sheet1.xml", sh1), ("xl/worksheets/_rels/sheet1.xml.rels", s1rels), ("xl/worksheets/sheet2.xml", sh2),
                ("xl/comments1.xml", comments), ("xl/drawings/drawing1.xml", drawing), ("xl/drawings/_rels/drawing1.xml.rels", drels),
                ("xl/charts/chart1.xml", chart)])


PM = "application/vnd.openxmlformats-officedocument.presentationml."
P = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def sp(name, ph, paras, idx=None):
    phx = f'<p:ph type="{ph}"{f" idx=\"{idx}\"" if idx else ""}/>' if ph else ""
    body = "".join(f'<a:p><a:pPr lvl="{lv}"/><a:r><a:rPr lang="en-US"/><a:t>{t}</a:t></a:r></a:p>' for lv, t in paras)
    return f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="{name}"/><p:cNvSpPr/><p:nvPr>{phx}</p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/>{body}</p:txBody></p:sp>'


def pptx(out):
    pres = (f'<p:presentation {P}><p:sldIdLst><p:sldId id="257" r:id="rId3"/><p:sldId id="256" r:id="rId2"/><p:sldId id="258" r:id="rId4"/></p:sldIdLst>'
            '<p:sldSz cx="12192000" cy="6858000"/></p:presentation>')
    prels = rels([("rId2", "slide", "slides/slide1.xml", False), ("rId3", "slide", "slides/slide2.xml", False), ("rId4", "slide", "slides/slide3.xml", False)])
    tree = lambda x: f'<p:sld {P}><p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>{x}</p:spTree></p:cSld></p:sld>'
    s2 = tree(sp("Title 1", "ctrTitle", [(0, "q0idmation")]) + sp("Subtitle 2", "subTitle", [(0, "Toolkit overview")]))
    tbl = ('<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="4" name="Table 3"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm/>'
           '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl><a:tr><a:tc><a:txBody><a:p><a:r><a:t>Tool</a:t></a:r></a:p></a:txBody></a:tc>'
           '<a:tc><a:txBody><a:p><a:r><a:t>Role</a:t></a:r></a:p></a:txBody></a:tc></a:tr><a:tr><a:tc><a:txBody><a:p><a:r><a:t>q0editor</a:t></a:r></a:p></a:txBody></a:tc>'
           '<a:tc><a:txBody><a:p><a:r><a:t>editor</a:t></a:r></a:p></a:txBody></a:tc></a:tr></a:tbl></a:graphicData></a:graphic></p:graphicFrame>')
    pic = ('<p:pic><p:nvPicPr><p:cNvPr id="5" name="Picture 4" descr="screenshot"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="rId3"/></p:blipFill><p:spPr/></p:pic>')
    s1 = tree(sp("Title 1", "title", [(0, "Components")]) + sp("Content 2", "body", [(0, "q0editor"), (1, "Rust stroke drawing"), (0, "q0player")], idx="1") + tbl + pic)
    s3 = tree(sp("Title 1", "title", [(0, "Hidden slide")])).replace("<p:sld ", '<p:sld show="0" ', 1)
    layout = f'<p:sldLayout {P} type="obj"><p:cSld name="Title and Content"><p:spTree/></p:cSld></p:sldLayout>'
    tlayout = f'<p:sldLayout {P} type="title"><p:cSld name="Title Slide"><p:spTree/></p:cSld></p:sldLayout>'
    master = f'<p:sldMaster {P}><p:cSld name="Office Theme"><p:spTree/></p:cSld></p:sldMaster>'
    notes = f'<p:notes {P}><p:cSld><p:spTree>{sp("Notes 1", "body", [(0, "Mention the Discord community.")], idx="1")}</p:spTree></p:cSld></p:notes>'
    over = [("ppt/presentation.xml", PM + "presentation.main+xml")] + [(f"ppt/slides/slide{i}.xml", PM + "slide+xml") for i in (1, 2, 3)] + \
        [(f"ppt/slideLayouts/slideLayout{i}.xml", PM + "slideLayout+xml") for i in (1, 2)] + [("ppt/slideMasters/slideMaster1.xml", PM + "slideMaster+xml"),
                                                                                         ("ppt/notesSlides/notesSlide1.xml", PM + "notesSlide+xml")]
    write(out, [("[Content_Types].xml", ct(over)),
                ("_rels/.rels", root_rels("ppt/presentation.xml")), ("docProps/core.xml", CORE.format(t="Sample PPTX")), ("docProps/app.xml", APP),
                ("ppt/presentation.xml", pres), ("ppt/_rels/presentation.xml.rels", prels),
                ("ppt/slides/slide1.xml", s1), ("ppt/slides/_rels/slide1.xml.rels", rels([("rId1", "slideLayout", "../slideLayouts/slideLayout2.xml", False),
                                                                                           ("rId2", "notesSlide", "../notesSlides/notesSlide1.xml", False),
                                                                                           ("rId3", "image", "../media/image1.png", False)])),
                ("ppt/slides/slide2.xml", s2), ("ppt/slides/_rels/slide2.xml.rels", rels([("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml", False)])),
                ("ppt/slides/slide3.xml", s3), ("ppt/slides/_rels/slide3.xml.rels", rels([("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml", False)])),
                ("ppt/slideLayouts/slideLayout1.xml", tlayout), ("ppt/slideLayouts/slideLayout2.xml", layout),
                ("ppt/slideLayouts/_rels/slideLayout1.xml.rels", rels([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml", False)])),
                ("ppt/slideLayouts/_rels/slideLayout2.xml.rels", rels([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml", False)])),
                ("ppt/slideMasters/slideMaster1.xml", master), ("ppt/notesSlides/notesSlide1.xml", notes), ("ppt/media/image1.png", PNG)])


O = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
     'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
     'xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0" xmlns:xlink="http://www.w3.org/1999/xlink" '
     'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:meta="urn:oasis:names:tc:opendocument:xmlns:meta:1.0" office:version="1.3"')


def odf(out, mt, body, extra=()):
    meta = f'<office:document-meta {O}><office:meta><dc:title>Sample {mt}</dc:title><meta:initial-creator>Q0S0ID</meta:initial-creator></office:meta></office:document-meta>'
    content = f'<office:document-content {O}><office:automatic-styles>{extra[0] if extra else ""}</office:automatic-styles><office:body>{body}</office:body></office:document-content>'
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), f"application/vnd.oasis.opendocument.{mt}", compress_type=zipfile.ZIP_STORED)
        z.writestr("content.xml", content)
        z.writestr("meta.xml", meta)
        z.writestr("META-INF/manifest.xml", '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"/>')
        z.writestr("Pictures/a.png", PNG)


def odt(out):
    lst = '<text:list-style style:name="L1" xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"><text:list-level-style-number text:level="1"/></text:list-style>'
    body = ('<office:text><text:tracked-changes><text:changed-region text:id="ct1"><text:insertion><office:change-info><dc:creator>Артем</dc:creator>'
            '<dc:date>2026-11-26T02:00:00</dc:date></office:change-info></text:insertion></text:changed-region></text:tracked-changes>'
            '<text:h text:outline-level="1">ODT Heading</text:h><text:p>Hello<text:s text:c="2"/>ODF <text:a xlink:href="https://q0id.com/">link</text:a>'
            '<text:note text:id="n1" text:note-class="footnote"><text:note-citation>1</text:note-citation><text:note-body><text:p>ODF footnote</text:p></text:note-body></text:note>'
            '<office:annotation><dc:creator>Goji</dc:creator><text:p>ODF comment</text:p></office:annotation></text:p>'
            '<text:list text:style-name="L1"><text:list-item><text:p>one</text:p></text:list-item><text:list-item><text:p>two</text:p>'
            '<text:list><text:list-item><text:p>two-a</text:p></text:list-item></text:list></text:list-item></text:list>'
            '<table:table table:name="T1"><table:table-row><table:table-cell><text:p>a</text:p></table:table-cell><table:table-cell><text:p>b</text:p></table:table-cell></table:table-row></table:table>'
            '<text:p><draw:frame draw:name="img"><draw:image xlink:href="Pictures/a.png"/></draw:frame></text:p></office:text>')
    odf(out, "text", body, (lst,))


def ods(out):
    body = ('<office:spreadsheet><table:table table:name="Sheet1"><table:table-row><table:table-cell office:value-type="string"><text:p>Name</text:p></table:table-cell>'
            '<table:table-cell office:value-type="float" office:value="42"><text:p>42</text:p></table:table-cell>'
            '<table:table-cell table:formula="of:=[.B1]*2" office:value-type="float" office:value="84"><text:p>84</text:p></table:table-cell></table:table-row>'
            '<table:table-row table:number-rows-repeated="2"><table:table-cell table:number-columns-repeated="2" office:value-type="date" office:date-value="2026-11-26"><text:p>26.11.26</text:p></table:table-cell></table:table-row>'
            '<table:table-row table:number-rows-repeated="1048570"><table:table-cell table:number-columns-repeated="1024"/></table:table-row></table:table>'
            '<table:table table:name="Hidden" table:display="false"><table:table-row><table:table-cell office:value-type="string"><text:p>x</text:p></table:table-cell></table:table-row></table:table>'
            '<table:named-expressions><table:named-range table:name="Answer" table:cell-range-address="$Sheet1.$B$1"/></table:named-expressions></office:spreadsheet>')
    odf(out, "spreadsheet", body)


def odp(out):
    body = ('<office:presentation><draw:page draw:name="page1" draw:master-page-name="Default"><draw:frame presentation:class="title"><draw:text-box><text:p>ODP Title</text:p></draw:text-box></draw:frame>'
            '<draw:frame presentation:class="outline"><draw:text-box><text:p>Point A</text:p><text:p>Point B</text:p></draw:text-box></draw:frame>'
            '<draw:frame><draw:image xlink:href="Pictures/a.png"/></draw:frame>'
            '<presentation:notes><draw:frame presentation:class="notes"><draw:text-box><text:p>ODP notes</text:p></draw:text-box></draw:frame></presentation:notes></draw:page></office:presentation>')
    odf(out, "presentation", body)


def main():
    d = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "samples", "office")
    os.makedirs(d, exist_ok=True)
    for name, fn in (("sample.docx", docx), ("sample.xlsx", xlsx), ("sample.pptx", pptx), ("sample.odt", odt), ("sample.ods", ods), ("sample.odp", odp)):
        fn(os.path.join(d, name))
        print(name)


if __name__ == "__main__":
    main()
