import docx
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from conftest import FakeClient, make_manuscript
from manuscript_review_bot.runner import Runner


def test_tracked_row_deletion(cfg, home, books):
    path = make_manuscript(books, "BB Mv1 - River.docx")
    doc = docx.Document(path)
    row = doc.tables[0].add_row()
    row.cells[0].text = "Withdrawn claim"
    row._tr.get_or_add_trPr().append(parse_xml(
        f'<w:del {nsdecls("w")} w:id="8" w:author="Author"/>'))
    doc.save(path)
    client = FakeClient()
    report = Runner(cfg, home, lambda: client).run(only_file=path)
    if report.reviews and not report.reviews[0]["cut_off"]:
        request, = [params for op, params in client.calls if op.endswith("stream")]
        assert "Withdrawn claim" not in request["messages"][0]["content"]
