from shutil import copy2

from conftest import FakeClient, make_manuscript
from manuscript_review_bot.runner import Runner


def test_identical_synced_copies_cost_one_review(cfg, home, books):
    path = make_manuscript(books / "East", "BB Mv1 - River.docx")
    (books / "West").mkdir()
    copy2(path, books / "West" / path.name)
    client = FakeClient()
    Runner(cfg, home, lambda: client).run()
    assert sum(op.endswith("stream") for op, _ in client.calls) == 1
