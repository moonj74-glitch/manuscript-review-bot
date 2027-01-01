import docx
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from conftest import FakeClient, make_manuscript
from manuscript_review_bot.runner import Runner


def test_fallback_text_box(cfg, home, books):
    path = make_manuscript(books, "BB Mv1 - River.docx")
    doc = docx.Document(path)
    # The alternate representation has no Word text; only the fallback does.
    doc.paragraphs[1]._p.append(parse_xml(
        f'<mc:AlternateContent {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml" '
        'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
        'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        '<mc:Choice Requires="wps"><w:r><w:t>Caption</w:t></w:r></mc:Choice>'
        '<mc:Fallback><w:r><w:pict><v:shape><v:textbox><w:txbxContent>'
        '<w:p><w:r><w:t>Only boxed evidence</w:t></w:r></w:p>'
        '</w:txbxContent></v:textbox></v:shape></w:pict></w:r></mc:Fallback>'
        '</mc:AlternateContent>'))
    doc.save(path)
    client = FakeClient()
    report = Runner(cfg, home, lambda: client).run(only_file=path)
    if report.reviews and not report.reviews[0]["cut_off"]:
        request, = [params for op, params in client.calls if op.endswith("stream")]
        assert "Only boxed evidence" in request["messages"][0]["content"]
