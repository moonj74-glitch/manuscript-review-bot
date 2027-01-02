"""Claude (claude-opus-5-6), 2027-01-02. Found by Vibe Computer Code in 31efcf6: a copy with another date was paid for again."""
import os
from shutil import copyfile

import pytest

from conftest import FakeClient, make_manuscript
from manuscript_review_bot.runner import Runner


def paid(client):
    return sum(op.endswith("stream") for op, _ in client.calls)


@pytest.mark.parametrize("copied", ["before the first run", "after it"])
def test_a_copy_with_another_date_is_not_paid_for_again(cfg, home, books, copied):
    path, client = make_manuscript(books / "East", "BB Mv1 - River.docx"), FakeClient()
    (books / "West").mkdir()
    copy = books / "West" / path.name

    def make_copy():
        copyfile(path, copy)
        os.utime(copy, (path.stat().st_mtime - 90000,) * 2)
    if copied.startswith("before"):
        make_copy()
    first = Runner(cfg, home, lambda: client).run()
    if copied.startswith("after"):
        make_copy()
    second = Runner(cfg, home, lambda: client).run()
    assert paid(client) == 1
    assert any("same book as" in s for s in first.skipped + second.skipped)
    Runner(cfg, home, lambda: client).run(force=True, only_file=copy)  # a person can still ask for another one
    assert paid(client) == 2


def test_a_changed_copy_is_another_book(cfg, home, books):
    client = FakeClient()
    make_manuscript(books / "East", "BB Mv1 - River.docx", words=400)
    make_manuscript(books / "West", "BB Mv1 - River.docx", words=500)
    Runner(cfg, home, lambda: client).run()
    assert paid(client) == 2
