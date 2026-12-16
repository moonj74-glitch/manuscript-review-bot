from pathlib import Path

from manuscript_review_bot.naming import parse_name, review_filename


def test_review_name_follows_convention():
    assert review_filename(Path("TP Mv6 - The Third Presence.docx")) == \
        "TP Mv6 REV Claude - The Third Presence.docx"


def test_multiword_code_and_apostrophe_and_long_title():
    p = Path("WPB M 2026-12-08 - A Woman's Place Is in Battle Across Centuries.docx")
    parsed = parse_name(p)
    assert parsed.is_manuscript and parsed.code == "WPB"
    assert review_filename(p) == "WPB M 2026-12-08 REV Claude - A Womans Place Is in Battle.docx"
    q = parse_name(Path("Need to Insert Mv3 - The Need to Insert.docx"))
    assert q.code == "Need to Insert" and q.version == 3 and q.is_manuscript


def test_types_and_chapters_are_not_manuscripts():
    assert parse_name(Path("TP Mv6 REV Claude - The Third Presence.docx")).is_other_type
    assert parse_name(Path("TP C3v2 PROMPT - Chapter Three.docx")).is_other_type
    chapter = parse_name(Path("TP C3v2 - Chapter Three.docx"))
    assert not chapter.is_manuscript and chapter.version == 2


def test_no_underscores_in_output():
    assert "_" not in review_filename(Path("AW_Mv11 - Awakened_Woman.docx"))


def test_lowercase_mv6_is_a_manuscript():
    p = parse_name(Path("TP mv6 - The Third Presence.docx"))
    assert p.is_manuscript and p.code == "TP" and p.version == 6
    assert review_filename(Path("TP mv6 - The Third Presence.docx")) == "TP mv6 REV Claude - The Third Presence.docx"
    q = parse_name(Path("Need to Insert MV3 - The Need to Insert.docx"))
    assert q.is_manuscript and q.code == "Need to Insert" and q.version == 3
    m = parse_name(Path("WPB m - A Woman's Place.docx"))
    assert m.is_manuscript and m.version == -1
