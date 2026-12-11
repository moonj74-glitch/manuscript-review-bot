import docx

from manuscript_review_bot.extract import extract_text, word_count
from manuscript_review_bot.writer import build_review_docx, tidy

from conftest import REVIEW_TEXT, make_manuscript


def test_extract_keeps_headings_and_tables(tmp_path):
    path = make_manuscript(tmp_path, "TP Mv1 - Test.docx", words=50)
    text = extract_text(path)
    assert "# Chapter 1: Beginnings" in text
    assert "Year | 1916" in text
    assert word_count(text) >= 50


def test_tidy_removes_title_rules_and_em_dashes():
    out = tidy(REVIEW_TEXT)
    assert "—" not in out
    assert not out.startswith("# ")
    assert "---" not in out


def test_review_docx_layout(tmp_path):
    out = tmp_path / "TP Mv1 REV Claude - Test.docx"
    build_review_docx(REVIEW_TEXT, out, title=out.stem, reviewer="Claude",
                      manuscript_name="TP Mv1 - Test.docx", model="claude-opus-5-5")
    d = docx.Document(str(out))
    paras = [(p.style.name, p.text) for p in d.paragraphs]
    assert paras[0] == ("Heading 1", "TP Mv1 REV Claude - Test")
    assert paras[1][1] == "Reviewer: Claude"
    assert ("Heading 2", "Scope and how I read it") in paras
    assert ("Heading 3", "Must fix") in paras
    assert ("List Bullet", "Chapter 1: the date is wrong.") in paras
    assert ("List Number", "First numbered fix") in paras
    bold = [r.text for p in d.paragraphs for r in p.runs if r.bold]
    assert "big" in bold
    assert not any(n.endswith(".partial.docx") for n in (p.name for p in tmp_path.iterdir()))
