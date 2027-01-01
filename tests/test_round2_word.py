import docx
from docx.opc.constants import CONTENT_TYPE as CT, RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from conftest import make_manuscript
from manuscript_review_bot.extract import extract_text


def test_second_choice_box_survives(books):
    path = make_manuscript(books, "AA Mv1 - Cedar.docx")
    doc = docx.Document(path)
    doc.paragraphs[1]._p.append(parse_xml(
        f'<mc:AlternateContent {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml" '
        'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
        'xmlns:new="urn:synthetic:extension">'
        '<mc:Choice Requires="new"><w:r><new:graphic/></w:r></mc:Choice>'
        '<mc:Choice Requires="v"><w:r><w:pict><v:shape><v:textbox><w:txbxContent>'
        '<w:p><w:r><w:t>Only surviving caption</w:t></w:r></w:p>'
        '</w:txbxContent></v:textbox></v:shape></w:pict></w:r></mc:Choice>'
        '</mc:AlternateContent>'))
    doc.save(path)
    assert "Only surviving caption" in extract_text(path)


def test_referenced_normal_note_zero_is_read(books):
    path = make_manuscript(books, "AA Mv1 - Cedar.docx")
    doc = docx.Document(path)
    doc.paragraphs[1].add_run()._r.append(parse_xml(
        f'<w:footnoteReference {nsdecls("w")} w:id="0"/>'))
    xml = (f'<w:footnotes {nsdecls("w")}><w:footnote w:id="0" w:type="normal">'
           '<w:p><w:r><w:t>Only witness account</w:t></w:r></w:p>'
           '</w:footnote></w:footnotes>')
    part = Part(PackURI("/word/footnotes.xml"), CT.WML_FOOTNOTES,
                xml.encode(), doc.part.package)
    doc.part.relate_to(part, RT.FOOTNOTES)
    doc.save(path)
    assert "Only witness account" in extract_text(path)
