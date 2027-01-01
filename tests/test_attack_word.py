from conftest import FakeClient, make_manuscript
from manuscript_review_bot import runner


def test_word_delivery_retries_after_temporary_lock(cfg, home, books, monkeypatch):
    make_manuscript(books, "BB Mv1 - River.docx")
    client = FakeClient()

    def locked(*args, **kwargs):
        raise PermissionError("locked folder")

    with monkeypatch.context() as patch:
        patch.setattr(runner, "build_review_docx", locked)
        assert runner.Runner(cfg, home, lambda: client).run().failed
    assert list((home / "review-text").glob("*.md"))
    runner.Runner(cfg, home, lambda: client).run()
    assert list(books.glob("*REV Claude*.docx"))
    assert sum(op.endswith("stream") for op, _ in client.calls) == 1
