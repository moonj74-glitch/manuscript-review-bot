"""A direct review that breaks off, or that the program was in the middle of when it
stopped, may still have been charged. Its most possible cost goes in the usage log so the
monthly cap sees it, and a kept answer is never counted twice."""
import json

import anthropic
import httpx2
import pytest

from manuscript_review_bot import runner as runner_mod
from manuscript_review_bot.ledger import Ledger, worst_case_cost
from manuscript_review_bot.runner import Runner

from conftest import FakeClient, make_manuscript

REQ = httpx2.Request("POST", "https://api.anthropic.com")


def runner_with(cfg, home, client):
    return Runner(cfg, home, client_factory=lambda: client)


def ledger(home):
    return Ledger(home / "usage.jsonl").entries()


def worst(cfg):
    return round(worst_case_cost(cfg, 100_000), 6)


def failing_client(exc):
    client = FakeClient()

    def boom(**kw):
        raise exc
    client.beta.messages.stream = boom
    client.messages.stream = boom
    return client


def broke_off():
    return anthropic.APIConnectionError(request=REQ)


def could_not_connect():
    e = anthropic.APIConnectionError(request=REQ)
    e.__cause__ = type("ConnectError", (Exception,), {})("no route")
    return e


def status_error(code):
    resp = httpx2.Response(code, request=REQ)
    return anthropic.APIStatusError("x", response=resp, body=None)


def test_a_review_that_broke_off_is_counted_at_its_most(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    report = runner_with(cfg, home, failing_client(broke_off())).run()
    rows = ledger(home)
    assert len(rows) == 1 and rows[0]["cost_usd"] == pytest.approx(worst(cfg))
    assert rows[0]["outcome"].startswith("cost unknown")
    assert report.spent_usd == pytest.approx(worst(cfg))
    assert not (home / "call-in-progress.json").exists()


@pytest.mark.parametrize("exc", [could_not_connect, lambda: status_error(429),
                                 lambda: status_error(529), lambda: status_error(400)])
def test_a_call_that_was_turned_away_costs_nothing(cfg, home, books, exc):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    runner_with(cfg, home, failing_client(exc())).run()
    assert ledger(home) == []
    assert not (home / "call-in-progress.json").exists()


def test_a_server_error_may_have_been_charged(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    runner_with(cfg, home, failing_client(status_error(500))).run()
    assert [r["cost_usd"] for r in ledger(home)] == [pytest.approx(worst(cfg))]


def test_the_monthly_cap_sees_a_broken_call(cfg, home, books):
    """Before the fix the broken call logged $0, so the next run spent past the cap."""
    cfg.monthly_cap_usd = worst(cfg) * 1.5
    cfg.per_run_cap_usd = worst(cfg) * 1.5
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    runner_with(cfg, home, failing_client(broke_off())).run()
    client2 = FakeClient()
    report = runner_with(cfg, home, client2).run()
    assert not any(c[0] in ("stream", "beta_stream") for c in client2.calls)
    assert "monthly cap" in report.stopped_because
    assert sum(r["cost_usd"] for r in ledger(home)) <= cfg.monthly_cap_usd


def test_a_run_stopped_during_a_review_is_counted_by_the_next(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    with pytest.raises(KeyboardInterrupt):
        runner_with(cfg, home, failing_client(KeyboardInterrupt())).run()
    assert (home / "call-in-progress.json").exists() and ledger(home) == []
    report = runner_with(cfg, home, FakeClient()).run()
    rows = ledger(home)
    assert rows[0]["outcome"].startswith("cost unknown (an earlier run stopped")
    assert rows[0]["cost_usd"] == pytest.approx(worst(cfg))
    assert len(rows) == 2 and len(report.written) == 1
    assert not (home / "call-in-progress.json").exists()


def test_a_dry_run_leaves_the_note_alone(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    with pytest.raises(KeyboardInterrupt):
        runner_with(cfg, home, failing_client(KeyboardInterrupt())).run()
    Runner(cfg, home, client_factory=lambda: FakeClient()).run(dry_run=True)
    assert (home / "call-in-progress.json").exists() and ledger(home) == []


def test_a_kept_answer_is_not_counted_twice(cfg, home, books, monkeypatch):
    """Stopped after the answer was kept but before its usage line: the next run logs the
    real cost once from the receipt, not the most it could have cost as well."""
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    real = Ledger.record

    def stop(self, *a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(Ledger, "record", stop)
    with pytest.raises(KeyboardInterrupt):
        runner_with(cfg, home, FakeClient()).run()
    monkeypatch.setattr(Ledger, "record", real)
    client2 = FakeClient()
    report = runner_with(cfg, home, client2).run()
    rows = ledger(home)
    assert len(rows) == 1 and not rows[0]["outcome"].startswith("cost unknown")
    assert report.recovered
    assert not any(c[0] in ("stream", "beta_stream") for c in client2.calls)


def test_the_client_does_not_retry_by_itself(monkeypatch):
    seen = {}

    class Spy:
        def __init__(self, **kw):
            seen.update(kw)
    monkeypatch.setattr(runner_mod.anthropic, "Anthropic", Spy)
    monkeypatch.setenv("BACKGROUND_ANTHROPIC_API_KEY", "sk-ant-test")
    runner_mod.make_client()
    assert seen.get("max_retries") == 0


def test_a_broken_call_is_counted_even_when_the_note_could_not_be_written(cfg, home, books, monkeypatch):
    """Finding F1 (independent check, Dec 23): the note can't be written (Windows refuses while another
    program holds the file) and then the call breaks. The amount held in memory is logged, not $0."""
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    real = Runner._write_receipt

    def refuse_note(self, path, data):
        if path.name == "call-in-progress.json":
            return False  # what _write_receipt returns when the write is refused
        return real(self, path, data)
    monkeypatch.setattr(Runner, "_write_receipt", refuse_note)
    report = runner_with(cfg, home, failing_client(broke_off())).run()
    rows = ledger(home)
    assert len(rows) == 1 and rows[0]["cost_usd"] == pytest.approx(worst(cfg))
    assert "note was missing" in rows[0]["outcome"]
    assert report.spent_usd == pytest.approx(worst(cfg))


def test_an_unreadable_note_during_a_call_still_counts_once(cfg, home, books, monkeypatch):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    real = Runner._write_receipt

    def garble_note(self, path, data):
        if path.name == "call-in-progress.json":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{garbled", encoding="utf-8")
            return True
        return real(self, path, data)
    monkeypatch.setattr(Runner, "_write_receipt", garble_note)
    runner_with(cfg, home, failing_client(broke_off())).run()
    monkeypatch.setattr(Runner, "_write_receipt", real)
    runner_with(cfg, home, FakeClient()).run()  # the next run must not count it again
    unknown = [r for r in ledger(home) if r["outcome"].startswith("cost unknown")]
    assert len(unknown) == 1 and unknown[0]["cost_usd"] == pytest.approx(worst(cfg))


def test_a_run_stopped_with_no_note_counts_nothing_twice(cfg, home, books):
    """With no note and nothing held (a fresh run start), nothing is invented."""
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    runner_with(cfg, home, FakeClient()).run()
    assert not [r for r in ledger(home) if r["outcome"].startswith("cost unknown")]
