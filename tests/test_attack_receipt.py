from pathlib import Path

import pytest

from conftest import FakeClient, fake_message, make_manuscript
from manuscript_review_bot.extract import extract_text
from manuscript_review_bot.runner import Runner


def test_locked_receipt_survives_restart(cfg, home, books, monkeypatch):
    make_manuscript(books, "BB Mv1 - River.docx")
    client = FakeClient([fake_message("Irreplaceable first answer.")])
    runner = Runner(cfg, home, lambda: client)

    def stop(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "_record_paid", stop)
    with pytest.raises(KeyboardInterrupt):
        runner.run()
    receipt, = (home / "paid").glob("*.json")
    read = Path.read_text

    def locked(path, *args, **kwargs):
        if path == receipt:
            raise PermissionError("temporary read failure")
        return read(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", locked)
        Runner(cfg, home, lambda: client).run()
    copies = [receipt, *(home / "review-text").glob("*.md")]
    saved = [p.read_text(encoding="utf-8") for p in copies if p.exists()]
    saved.extend(extract_text(p) for p in books.glob("*REV Claude*.docx"))
    assert any("Irreplaceable first answer." in text for text in saved)
