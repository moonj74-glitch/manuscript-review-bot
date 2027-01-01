import docx
from docx.opc.constants import CONTENT_TYPE as CT, RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from conftest import FakeClient, make_manuscript
from manuscript_review_bot.runner import Runner


def test_related_footnote(cfg, home, books):
    path = make_manuscript(books, "BB Mv1 - River.docx")
    doc = docx.Document(path)
    # The relationship identifies the part, not its ZIP filename.
    doc.paragraphs[1].add_run()._r.append(parse_xml(
        f'<w:footnoteReference {nsdecls("w")} w:id="1"/>'))
    xml = (f'<w:footnotes {nsdecls("w")}><w:footnote w:id="1">'
           '<w:p><w:r><w:t>Only note evidence</w:t></w:r></w:p>'
           '</w:footnote></w:footnotes>')
    part = Part(PackURI("/word/notes.xml"), CT.WML_FOOTNOTES,
                xml.encode(), doc.part.package)
    doc.part.relate_to(part, RT.FOOTNOTES)
    doc.save(path)
    client = FakeClient()
    report = Runner(cfg, home, lambda: client).run(only_file=path)
    if report.reviews and not report.reviews[0]["cut_off"]:
        request, = [params for op, params in client.calls if op.endswith("stream")]
        assert "Only note evidence" in request["messages"][0]["content"]
