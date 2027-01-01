import json
from shutil import copy2

import pytest

from conftest import FakeClient, fake_message, make_manuscript
from manuscript_review_bot.ledger import worst_case_cost
from manuscript_review_bot.runner import Runner


def streams(client):
    return sum(op.endswith("stream") for op, _ in client.calls)


def test_missing_usage_cannot_free_the_next_order(cfg, books, home):
    cfg.use_fallbacks = False
    cfg.monthly_cap_usd = worst_case_cost(cfg, 100_000)
    make_manuscript(books, "AA Mv1 - Cedar.docx")
    make_manuscript(books, "BB Mv1 - River.docx")
    answer = fake_message()
    answer.usage = None
    client = FakeClient([answer])
    Runner(cfg, home, lambda: client).run()
    assert streams(client) == 1


def test_no_order_without_durable_hold(cfg, books, home):
    make_manuscript(books, "AA Mv1 - Cedar.docx")
    client = FakeClient()
    bot = Runner(cfg, home, lambda: client)
    # Only the pre-send note's temporary filename is unavailable.
    bot._call_path.with_suffix(".tmp").mkdir(parents=True)
    bot.run()
    assert streams(client) == 0


def test_legacy_payment_cannot_absorb_new_answer(cfg, books, home, monkeypatch):
    name = "AA Mv1 - Cedar.docx"
    make_manuscript(books, name)
    client = FakeClient()
    bot = Runner(cfg, home, lambda: client)

    def stop(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(bot, "_record_paid", stop)
    with pytest.raises(KeyboardInterrupt):
        bot.run()
    receipt, = (home / "paid").glob("*.json")
    data = json.loads(receipt.read_text(encoding="utf-8"))
    # Same second and token totals, but a distinct, pre-upgrade batch payment.
    bot.ledger.record(cfg, name, data["model"], data["usage"], "batch", "end_turn", batch=True)
    Runner(cfg, home, lambda: client).run()
    assert len(bot.ledger.entries()) == 2


def test_pre_upgrade_synced_copy_not_rebilled(cfg, books, home):
    path = make_manuscript(books / "East", "AA Mv1 - Cedar.docx")
    client = FakeClient()
    Runner(cfg, home, lambda: client).run()
    state = home / "state.json"
    old = json.loads(state.read_text(encoding="utf-8"))
    old["items"][str(path)].pop("mtime_ns", None)
    state.write_text(json.dumps(old), encoding="utf-8")
    west = books / "West"
    west.mkdir()
    copy2(path, west / path.name)
    cfg.watch_folders = [west, path.parent]
    Runner(cfg, home, lambda: client).run()
    assert streams(client) == 1
