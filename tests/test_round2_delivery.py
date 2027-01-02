import json

from conftest import FakeClient, fake_message, make_manuscript
from manuscript_review_bot.extract import extract_text
from manuscript_review_bot.runner import Runner


def test_missing_batch_row_does_not_resubmit(cfg, home, books, monkeypatch):
    cfg.use_batch = True
    make_manuscript(books, "AA Mv1 - Cedar.docx")
    client = FakeClient()
    Runner(cfg, home, lambda: client).run()
    client.batch_store["msgbatch_1"]["ended"] = True
    monkeypatch.setattr(client.messages.batches, "results", lambda bid: iter(()))
    Runner(cfg, home, lambda: client).run()
    assert len(client.batch_store) == 1


def test_old_batches_cannot_borrow_latest_hash(cfg, home, books):
    cfg.use_batch = True
    client = FakeClient([fake_message("ONLY THE SHORT BOOK"), fake_message("Long book")])
    for words in (400, 800):
        make_manuscript(books, "AA Mv1 - Cedar.docx", words=words)
        Runner(cfg, home, lambda: client).run(force=True)  # an edited book is sent again only when asked
    state = home / "state.json"
    old = json.loads(state.read_text(encoding="utf-8"))
    assert len(old["batches"]) == 2
    for batch in old["batches"]:
        batch.pop("hashes", None)  # main stored paths only
    state.write_text(json.dumps(old), encoding="utf-8")
    client.batch_store["msgbatch_1"]["ended"] = True
    Runner(cfg, home, lambda: client).run()
    assert all("ONLY THE SHORT BOOK" not in extract_text(p)
               for p in books.glob("*REV Claude*.docx"))


def test_one_batch_answer_logged_once_when_receipt_locked(cfg, home, books):
    cfg.use_batch = True
    path = make_manuscript(books, "AA Mv1 - Cedar.docx")
    client = FakeClient()
    bot = Runner(cfg, home, lambda: client)
    bot.run()
    bot._receipt_path(bot.state.items[str(path)]).with_suffix(".tmp").mkdir(parents=True)
    make_manuscript(books, path.name, words=800)
    client.batch_store["msgbatch_1"]["ended"] = True
    for _ in range(2):
        Runner(cfg, home, lambda: client).run(limit=0)
    assert len(bot.ledger.entries()) == 1


def test_changed_book_keeps_paid_text_if_receipt_fails(cfg, home, books, monkeypatch):
    path = make_manuscript(books, "AA Mv1 - Cedar.docx")
    client = FakeClient()

    def answer():
        make_manuscript(books, path.name, words=800)
        return fake_message("Irreplaceable cedar answer")

    monkeypatch.setattr(client, "_next", answer)
    home.mkdir()
    (home / "paid").write_text("blocked", encoding="utf-8")
    Runner(cfg, home, lambda: client).run()
    assert any(b"Irreplaceable cedar answer" in p.read_bytes()
               for p in home.rglob("*") if p.is_file())
