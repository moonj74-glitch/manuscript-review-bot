import docx
import pytest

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


def test_review_writer_refuses_to_replace_an_existing_file(tmp_path):
    out = tmp_path / "existing.docx"
    original = b"existing review"
    out.write_bytes(original)
    with pytest.raises(FileExistsError):
        build_review_docx(REVIEW_TEXT, out, title="Test", reviewer="Tester",
                          manuscript_name="Fictional.docx", model="fake")
    assert out.read_bytes() == original
    assert list(tmp_path.iterdir()) == [out]


def test_tidy_em_dash_spacing():
    assert tidy("It works, mostly — with one fix—and another.") == "It works, mostly, with one fix, and another."


def test_review_round_trips_from_markdown_to_word(tmp_path):
    """Synthetic review: every heading, bullet and sentence in the Markdown reaches the Word file, in order."""
    import re
    md = tidy(REVIEW_TEXT + "\n## Prioritized fixes\n### Should fix\n- Chapter 2, \"a phrase\": too long. Fix: cut it.\n")
    expected = []
    for line in md.splitlines():
        line = line.strip()
        if not line:
            continue
        h = re.match(r"^(#+)\s+(.*)$", line)
        if h:
            expected.append((f"Heading {len(h.group(1))}", h.group(2)))
        elif re.match(r"^[-*+]\s", line):
            expected.append(("List Bullet", re.sub(r"\*", "", line[2:])))
        elif re.match(r"^\d+[.)]\s", line):
            expected.append(("List Number", re.sub(r"^\d+[.)]\s+", "", line)))
        else:
            expected.append(("Normal", re.sub(r"\*", "", line)))
    out = tmp_path / "TP Mv1 REV Claude - Test.docx"
    build_review_docx(REVIEW_TEXT + "\n## Prioritized fixes\n### Should fix\n- Chapter 2, \"a phrase\": too long. Fix: cut it.\n",
                      out, title=out.stem, reviewer="Claude", manuscript_name="TP Mv1 - Test.docx", model="m")
    body = [(p.style.name, p.text) for p in docx.Document(str(out)).paragraphs][3:]  # after title, reviewer, source
    assert body == expected
