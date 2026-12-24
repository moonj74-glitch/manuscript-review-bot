"""A batch is written down before it is sent, so a crash or a lost reply never sends the books twice,
and a usage log that can't be read stops the spending."""
import anthropic
import httpx2
import pytest

from manuscript_review_bot import runner as runner_mod
from manuscript_review_bot.runner import Runner
from manuscript_review_bot.state import State

from conftest import FakeClient, make_manuscript

REQ = httpx2.Request("POST", "https://api.anthropic.com")


@pytest.fixture
def bot(cfg, home, books):
    make_manuscript(books / "a", "AA Mv1 - Book A.docx")
    make_manuscript(books / "b", "BB Mv2 - Book B.docx")
    cfg.use_batch = True

    class Bot:
        client = FakeClient()

        def run(self):
            return Runner(cfg, home, client_factory=lambda: self.client).run()

        def state(self):
            return State(home / "state.json")

        def later(self, monkeypatch, seconds=1000):
            real = runner_mod.time.time
            monkeypatch.setattr(runner_mod.time, "time", lambda: real() + seconds)

        @property
        def sent(self):
            return sum(kind == "batch_create" for kind, _ in self.client.calls)
    return Bot()


@pytest.mark.parametrize("lost", [anthropic.APIConnectionError(request=REQ), KeyboardInterrupt()])
def test_a_batch_whose_reply_was_lost_is_found_and_not_sent_again(bot, lost):
    bot.client.lose_reply = lost
    if isinstance(lost, KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            bot.run()
    else:
        assert "may have arrived" in bot.run().stopped_because
    assert bot.state().reserved() > 0  # the caps already count it
    bot.client.lose_reply = None
    bot.run()
    assert bot.sent == 1 and bot.state().batches[0].batch_id == "msgbatch_1"
    bot.client.batch_store["msgbatch_1"]["ended"] = True
    assert len(bot.run().written) == 2 and bot.sent == 1 and bot.state().batches == []


def test_a_batch_that_never_arrived_goes_back_in_line_after_a_while(bot, monkeypatch):
    bot.client.lose_reply = anthropic.APIConnectionError(request=REQ)
    bot.run()
    bot.client.batch_store.clear()
    bot.client.lose_reply = None
    bot.run()
    assert bot.sent == 1  # it could still be on its way
    bot.later(monkeypatch)
    bot.run()
    assert bot.sent == 2 and [b.batch_id for b in bot.state().batches] == ["msgbatch_1"]


def test_a_batch_the_api_turned_away_is_sent_again(bot):
    refused = anthropic.APIStatusError("no", response=httpx2.Response(429, request=REQ), body=None)
    bot.client.lose_reply = refused
    bot.run()
    bot.client.batch_store.clear()
    assert bot.state().batches == []
    bot.client.lose_reply = None
    bot.run()
    assert bot.sent == 2 and len(bot.state().batches) == 1


def test_two_possible_batches_are_left_for_a_person(bot, monkeypatch):
    bot.client.lose_reply = anthropic.APIConnectionError(request=REQ)
    bot.run()
    bot.client.batch_store["msgbatch_9"] = dict(bot.client.batch_store["msgbatch_1"])
    bot.client.lose_reply = None
    bot.later(monkeypatch)
    report = bot.run()
    assert "2 batches could be the one" in report.failed[0] and bot.sent == 1 and len(bot.state().batches) == 1


@pytest.mark.parametrize("line", ["not json", '{"month": "2026-12"}', '{"month": "2026-12", "cost_usd": NaN}', "[1]"])
def test_a_usage_line_that_cannot_be_read_stops_the_spending(bot, home, line):
    home.mkdir(exist_ok=True)
    (home / "usage.jsonl").write_text(line + "\n", encoding="utf-8")
    report = bot.run()
    assert "line 1" in report.stopped_because and "Nothing was sent" in report.stopped_because
    assert bot.client.calls == []
