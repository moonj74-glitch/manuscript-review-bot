"""Synthetic manuscripts, local files and a fake reviewer only."""
import os

import docx
import pytest
from docx.oxml import parse_xml

from conftest import FakeClient, fake_message, make_manuscript
from manuscript_review_bot import runner
from manuscript_review_bot.extract import extract_text
from manuscript_review_bot.ledger import worst_case_cost
from manuscript_review_bot.runner import Runner


BOOK = "AA Mv1 - Cedar.docx"


def test_two_launches_share_one_batch_reservation(cfg, home, books):
    cfg.use_batch = True
    cfg.monthly_cap_usd = worst_case_cost(cfg, 100_000, batch=True)
    make_manuscript(books, BOOK)
    client = FakeClient()
    # Both processes start. The second pauses before acquiring the run lock.
    first = Runner(cfg, home, lambda: client)
    second = Runner(cfg, home, lambda: client)
    first.run()
    assert len(client.batch_store) == 1
    second.run()
    assert len(client.batch_store) == 1, "two orders against a one-order cap"


def test_move_while_reviewing_does_not_reorder(cfg, home, books, monkeypatch):
    src = make_manuscript(books / "Drafts", BOOK)
    dst = books / BOOK
    client = FakeClient()
    with monkeypatch.context() as patch:
        def finish():
            src.rename(dst)  # same bytes, filename and timestamp in a new folder
            return fake_message("Paid Cedar review")
        patch.setattr(client, "_next", finish)
        Runner(cfg, home, lambda: client).run()
    Runner(cfg, home, lambda: client).run()
    assert sum(op.endswith("stream") for op, _ in client.calls) == 1


def test_restart_preserves_flushed_paid_text(cfg, home, books, monkeypatch):
    make_manuscript(books, BOOK)
    client = FakeClient([fake_message("First paid assessment"), fake_message("Second assessment")])
    replace = os.replace

    def stop_before_publish(src, dst):
        if dst.parent == home / "paid":
            assert "First paid assessment" in src.read_text("utf-8")
            raise KeyboardInterrupt
        return replace(src, dst)

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(os, "replace", stop_before_publish)
        Runner(cfg, home, lambda: client).run()
    Runner(cfg, home, lambda: client).run()
    assert sum(op.endswith("stream") for op, _ in client.calls) == 1


def test_restart_does_not_certify_replaced_word_review(cfg, home, books, monkeypatch):
    make_manuscript(books, BOOK)
    client = FakeClient([fake_message("Paid Cedar assessment")])
    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        def stop(*args):
            raise KeyboardInterrupt
        patch.setattr(runner, "write_review_markdown", stop)
        Runner(cfg, home, lambda: client).run()
    saved, = books.glob("*REV Claude*.docx")
    assert "Paid Cedar assessment" in extract_text(saved)
    other = docx.Document()
    other.add_paragraph("Review of River, a different book")
    other.save(saved)  # a synced replacement arrives before restart
    report = Runner(cfg, home, lambda: client).run()
    for delivery in report.reviews:
        assert "Paid Cedar assessment" in extract_text(delivery["review"])


def test_word_equation_reaches_reviewer(cfg, home, books):
    path = make_manuscript(books, BOOK)
    doc = docx.Document(path)
    p = doc.add_paragraph("The central claim of this chapter is ")
    p._p.append(parse_xml(
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        '<m:r><m:t>H(t)=0</m:t></m:r></m:oMath>'))
    doc.save(path)
    cfg.min_age_minutes = 0
    client = FakeClient()
    Runner(cfg, home, lambda: client).run()
    sent, = [kw["messages"][0]["content"] for op, kw in client.calls if op.endswith("stream")]
    assert "The central claim" in sent and "H(t)=0" in sent
