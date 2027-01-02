"""Claude (claude-opus-5-6), 2027-01-02. Found by Vibe Computer Code in 7269c69: a book edited while its
half-price review was out was sent, and paid for, a second time."""
import json
import os
import time

import pytest

from conftest import FakeClient, FakeStream, make_manuscript
from manuscript_review_bot.runner import Runner

NAME = "BB Mv1 - River.docx"


def edit(books, words):
    path = make_manuscript(books, NAME, words=words)
    when = time.time() - 7200 + words
    os.utime(path, (when, when))
    return path


def sent(client):
    return sum(name in ("batch_create", "stream", "beta_stream", "create") for name, _ in client.calls)


def said(report):
    return sum("changed while its review was being made" in s for s in report.skipped)


@pytest.fixture
def out(cfg, home, books):
    """A book whose half-price review is out."""
    cfg.use_batch = True
    edit(books, 400)
    client = FakeClient()

    def run(**k):
        return Runner(cfg, home, lambda: client).run(**k)
    assert run().batched == [NAME]
    return client, run


@pytest.mark.parametrize("looked", [True, False])
def test_an_edited_book_is_not_sent_again_unasked(out, books, looked):
    client, run = out
    path = edit(books, 650)
    words = [said(run(dry_run=True)), said(run()), said(run())] if looked else []
    client.batch_store["msgbatch_1"]["ended"] = True
    reports = [run(), run()]
    assert (words or [said(r) for r in reports]) == ([1, 1, 0] if looked else [1, 0])
    assert any("answer kept in" in s for s in reports[0].failed)
    assert sent(client) == 1
    assert said(run()) == 0 and sent(client) == 1
    edit(books, 700)
    assert said(run()) == 1 and sent(client) == 1  # once for each change
    assert run(only_file=path, force=True).batched == [NAME]
    assert sent(client) == 2


def test_the_old_text_put_back_gets_the_review_already_paid_for(out, books):
    client, run = out
    original = (books / NAME).read_bytes()
    path = edit(books, 650)
    run()
    client.batch_store["msgbatch_1"]["ended"] = True
    run()
    path.write_bytes(original)
    os.utime(path, (time.time() - 7200,) * 2)
    assert run().recovered == [NAME]
    assert sent(client) == 1 and list(books.glob("*REV*.docx"))


def test_a_batch_that_cost_nothing_lets_the_new_text_take_its_turn(out, books, monkeypatch):
    client, run = out
    edit(books, 650)
    assert said(run()) == 1
    client.batch_store["msgbatch_1"]["ended"] = True
    monkeypatch.setattr("manuscript_review_bot.runner.api.batch_results",
                        lambda c, bid, model: [(r["custom_id"], None, "expired") for r in c.batch_store[bid]["requests"]])
    assert run().batched == [NAME]
    assert sent(client) == 2


def test_a_batch_that_never_arrived_lets_the_new_text_take_its_turn(out, home, books):
    client, run = out
    client.batch_store.clear()
    data = json.loads((home / "state.json").read_text(encoding="utf-8"))
    data["batches"][0]["batch_id"] = ""
    (home / "state.json").write_text(json.dumps(data), encoding="utf-8")
    edit(books, 650)
    assert said(run()) == 1  # it could still be on its way
    data = json.loads((home / "state.json").read_text(encoding="utf-8"))
    data["batches"][0]["sent_at"] -= 1000
    (home / "state.json").write_text(json.dumps(data), encoding="utf-8")
    assert run().batched == [NAME]


def test_a_book_edited_during_a_full_price_review_is_not_sent_again_unasked(cfg, home, books, monkeypatch):
    client = FakeClient()
    edit(books, 400)
    answer = FakeStream.get_final_message

    def slow(self):
        edit(books, 650)
        return answer(self)
    monkeypatch.setattr(FakeStream, "get_final_message", slow)
    reports = [Runner(cfg, home, lambda: client).run() for _ in range(3)]
    assert any("answer kept in" in s for s in reports[0].failed)
    assert [said(r) for r in reports] == [0, 1, 0]
    assert sent(client) == 1
