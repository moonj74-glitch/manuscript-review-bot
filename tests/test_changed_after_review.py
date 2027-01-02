"""Claude (claude-opus-5-6), 2027-01-02. Found by Vibe Computer Code in 5343279: an edited book was only called reviewed."""
import os

import pytest

from conftest import FakeClient, make_manuscript
from manuscript_review_bot.runner import Runner


@pytest.mark.parametrize("review", ["made by the bot", "already there"])
def test_a_book_edited_under_the_same_name_is_named_once(cfg, home, books, review):
    client = FakeClient()
    path = make_manuscript(books / "East", "BB Mv1 - River.docx", words=400)
    if review == "already there":
        make_manuscript(books / "East", "BB Mv1 REV Claude - River.docx")
    first = Runner(cfg, home, lambda: client).run()
    assert not any("changed since" in s for s in first.skipped)
    calls, when = len(client.calls), path.stat().st_mtime - 7200
    path.unlink()
    os.utime(make_manuscript(books / "East", path.name, words=500), (when, when))
    reports = [Runner(cfg, home, lambda: client).run() for _ in range(2)]
    assert [sum("changed since its review" in s for s in r.skipped) for r in reports] == [1, 0]
    assert len(client.calls) == calls  # the word is free
