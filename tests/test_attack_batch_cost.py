from conftest import FakeClient, make_manuscript
from manuscript_review_bot.runner import Runner


def test_both_completed_batches_are_billed_to_ledger(cfg, home, books):
    cfg.use_batch = True
    client = FakeClient()
    for length in (400, 650):
        make_manuscript(books, "BB Mv1 - River.docx", words=length)
        Runner(cfg, home, lambda: client).run(force=True)  # an edited book is sent again only when asked
    assert len(client.batch_store) == 2
    for batch in client.batch_store.values():
        batch["ended"] = True
    Runner(cfg, home, lambda: client).run()
    assert len((home / "usage.jsonl").read_text(encoding="utf-8").splitlines()) == 2
