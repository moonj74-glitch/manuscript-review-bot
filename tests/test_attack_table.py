import docx

from conftest import FakeClient, make_manuscript
from manuscript_review_bot.runner import Runner


def test_nested_table(cfg, home, books):
    path = make_manuscript(books, "BB Mv1 - River.docx")
    doc = docx.Document(path)
    cell = doc.tables[0].cell(0, 0)
    cell.add_table(rows=1, cols=1).cell(0, 0).text = "Only nested evidence"
    doc.save(path)
    client = FakeClient()
    report = Runner(cfg, home, lambda: client).run(only_file=path)
    if report.reviews and not report.reviews[0]["cut_off"]:
        request, = [params for op, params in client.calls if op.endswith("stream")]
        assert "Only nested evidence" in request["messages"][0]["content"]
