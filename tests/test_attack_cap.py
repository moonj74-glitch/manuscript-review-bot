import pytest

from conftest import FakeClient, fake_message, make_manuscript
from manuscript_review_bot.ledger import worst_case_cost
from manuscript_review_bot.runner import Runner


def test_superseded_receipt_still_counts_toward_cap(cfg, home, books, monkeypatch):
    cfg.use_fallbacks = False
    cfg.monthly_cap_usd = worst_case_cost(cfg, 100_000)
    client = FakeClient([fake_message(output_tokens=cfg.max_output_tokens)])
    make_manuscript(books, "BB Mv1 - River.docx")
    runner = Runner(cfg, home, lambda: client)

    def stop(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "_record_paid", stop)
    with pytest.raises(KeyboardInterrupt):
        runner.run()
    assert list((home / "paid").glob("*.json"))
    make_manuscript(books, "BB Mv2 - River.docx")
    Runner(cfg, home, lambda: client).run()
    assert sum(op.endswith("stream") for op, _ in client.calls) == 1
