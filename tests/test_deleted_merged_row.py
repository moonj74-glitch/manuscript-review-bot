import docx
import pytest
from docx.oxml import OxmlElement

from manuscript_review_bot.extract import extract_text


@pytest.mark.parametrize("gone, left", [((0,), ["| r1c1", "r2c0 | r2c1"]), ((0, 1), ["r2c0 | r2c1"]), ((1,), ["top | r0c1", "r2c0 | r2c1"])])
def test_deleted_row_of_a_merged_cell_does_not_stop_the_book(tmp_path, gone, left):
    document = docx.Document()
    table = document.add_table(3, 2)
    for r in range(3):
        for c in range(2):
            table.cell(r, c).text = f"r{r}c{c}"
    table.cell(1, 0).text = ""
    table.cell(0, 0).merge(table.cell(1, 0)).text = "top"
    for r in gone:
        table.rows[r]._tr.get_or_add_trPr().append(OxmlElement("w:del"))
    path = tmp_path / "book.docx"
    document.save(path)
    assert [line.strip() for line in extract_text(path).split("\n") if line.strip()] == left
