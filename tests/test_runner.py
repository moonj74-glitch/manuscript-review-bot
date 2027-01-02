import json
import pytest
from pathlib import Path

import anthropic
import docx
import httpx2

from manuscript_review_bot import cli
from manuscript_review_bot.runner import Runner, scan
from manuscript_review_bot.state import FAILED, PENDING, RunLock, State

from conftest import FakeClient, fake_message, make_manuscript


def no_client():
    raise AssertionError("a dry run must not create an API client")


def runner_with(cfg, home, client):
    return Runner(cfg, home, client_factory=lambda: client)


def test_scan_picks_newest_full_manuscript_only(cfg, books):
    make_manuscript(books / "Third Presence", "TP Mv5 - The Third Presence.docx")
    newest = make_manuscript(books / "Third Presence", "TP Mv6 - The Third Presence.docx")
    make_manuscript(books / "Third Presence", "TP C3v2 - Chapter Three.docx")
    make_manuscript(books / "Third Presence", "TP Mv6 REV Claude - The Third Presence.docx")
    make_manuscript(books / "Third Presence", "TP Mv7 PROMPT - Next Round.docx")
    make_manuscript(books / "Awakened", "AW Mv11 - The Awakened Woman.docx", age_minutes=5)  # still syncing
    (books / "Third Presence" / "~$ Mv6 - lock.docx").write_bytes(b"x")
    assert scan(cfg) == [newest]


def test_dry_run_spends_nothing_and_writes_nothing(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    report = Runner(cfg, home, client_factory=no_client).run(dry_run=True)
    assert len(report.planned) == 1 and "TP Mv6 REV Claude - The Third Presence.docx" in report.planned[0]
    assert report.written == [] and report.spent_usd == 0
    assert not list(books.glob("*REV*"))
    assert not (home / "usage.jsonl").exists()


def test_direct_review_writes_docx_logs_cost_and_is_not_repeated(cfg, home, books):
    ms = make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    client = FakeClient()
    report = runner_with(cfg, home, client).run()
    out = books / "TP Mv6 REV Claude - The Third Presence.docx"
    assert out.exists(), report.lines()
    d = docx.Document(str(out))
    assert d.paragraphs[0].text == "TP Mv6 REV Claude - The Third Presence"

    kinds = [c[0] for c in client.calls]
    assert kinds == ["count_tokens", "beta_stream"]
    sent = client.calls[1][1]
    assert sent["model"] == "claude-opus-5-5"
    assert sent["fallbacks"] == [{"model": "claude-opus-5", "max_tokens": sent["max_tokens"]}] and sent["betas"] == ["server-side-fallback-2026-07-01"]
    assert sent["thinking"] == {"type": "adaptive"} and sent["output_config"] == {"effort": "high"}
    assert "Chapter 1: Beginnings" in sent["messages"][0]["content"]
    assert ms.name in sent["messages"][0]["content"]

    entries = [json.loads(l) for l in (home / "usage.jsonl").read_text().splitlines()]
    assert len(entries) == 1 and entries[0]["cost_usd"] == 0.8  # 100k in, 20k out at $4/$20
    assert round(report.spent_usd, 2) == 0.8

    again = FakeClient()
    report2 = runner_with(cfg, home, again).run()
    assert again.calls == [] and report2.written == []


def test_fallbacks_can_be_turned_off(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    cfg.use_fallbacks = False
    client = FakeClient()
    runner_with(cfg, home, client).run()
    assert [c[0] for c in client.calls] == ["count_tokens", "stream"]
    assert "fallbacks" not in client.calls[1][1]


def test_monthly_cap_stops_before_spending(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    cfg.monthly_cap_usd = 1.0  # one review could cost up to $3.78
    client = FakeClient()
    report = runner_with(cfg, home, client).run()
    assert [c[0] for c in client.calls] == ["count_tokens"]
    assert "monthly cap" in report.stopped_because


def test_per_run_cap_and_review_limit(cfg, home, books):
    for code in ("AA", "BB", "CC"):
        make_manuscript(books / code, f"{code} Mv1 - Book {code}.docx")
    cfg.per_run_cap_usd = 5.0  # each needs $3.78 of room (Opus 5.5, then Opus 5) and really costs $0.80, so two fit
    client = FakeClient()
    report = runner_with(cfg, home, client).run()
    assert len(report.written) == 2
    assert "per-run cap" in report.stopped_because
    client2 = FakeClient()
    report2 = runner_with(cfg, home, client2).run(limit=1)
    assert len(report2.written) == 1


def test_refusal_fails_without_a_file_and_is_not_retried(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    client = FakeClient([fake_message(text="", stop_reason="refusal", category="bio", output_tokens=10)])
    report = runner_with(cfg, home, client).run()
    assert report.failed and "bio" in report.failed[0]
    assert not list(books.glob("*REV*"))
    item = next(iter(State(home / "state.json").items.values()))
    assert item.status == FAILED
    client2 = FakeClient()
    runner_with(cfg, home, client2).run()
    assert client2.calls == []


def test_cut_off_review_is_saved_with_a_note(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    client = FakeClient([fake_message(stop_reason="max_tokens")])
    runner_with(cfg, home, client).run()
    d = docx.Document(str(books / "TP Mv6 REV Claude - The Third Presence.docx"))
    assert any("output length limit" in p.text for p in d.paragraphs)


def test_cut_off_keeps_text_and_reports_incomplete(cfg, home, books):
    ms = make_manuscript(books, "AB Mv1 - Amber Bay.docx")
    text = "The gull in chapter two returns just before"
    client = FakeClient([fake_message(text=text, stop_reason="max_tokens")])
    report = runner_with(cfg, home, client).run()
    entry = report.reviews[0]
    assert entry["cut_off"] is True
    assert any(text in p.text for p in docx.Document(entry["review"]).paragraphs)
    assert text in Path(entry["markdown"]).read_text(encoding="utf-8")
    assert json.loads((home / "state.json").read_text())["items"][str(ms)]["status"] == "incomplete"
    assert any(ms.name in line and "review stops early" in line for line in report.lines())


@pytest.mark.parametrize("text", ["A partial review", ""])
def test_cut_off_needs_explicit_rerun(cfg, home, books, text):
    ms = make_manuscript(books, "AB Mv1 - Amber Bay.docx")
    first = FakeClient([fake_message(text=text, stop_reason="max_tokens")])
    report = runner_with(cfg, home, first).run()
    if text:
        Path(report.reviews[0]["review"]).rename(home / "Moved review.docx")
    second = FakeClient()
    again = runner_with(cfg, home, second).run()
    assert second.calls == [] and again.spent_usd == 0
    assert State(home / "state.json").items[str(ms)].status == "incomplete"
    runner_with(cfg, home, second).run(force=True)
    assert [kind for kind, _ in second.calls] == ["count_tokens", "beta_stream"]
    assert State(home / "state.json").items[str(ms)].status == "done"


def test_legacy_cut_off_loads_as_incomplete(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"items": {
        "a": {"path": "a", "sha256": "abc", "status": "done", "cost_usd": 1.25,
              "note": "cut off at the length limit", "review_path": "a.docx"},
        "b": {"path": "b", "sha256": "def", "status": "done", "note": ""},
    }}), encoding="utf-8")
    items = State(path).items
    assert items["a"].status == "incomplete"
    assert items["a"].cost_usd == 1.25 and items["a"].review_path == "a.docx"
    assert items["b"].status == "done"


def test_cut_off_is_delivered_once_even_if_its_receipt_stays(cfg, home, books, monkeypatch):
    make_manuscript(books, "AB Mv1 - Amber Bay.docx")
    unlink = Path.unlink

    def held(self, *args, **kwargs):
        if "paid" in self.parts:
            raise PermissionError("held by another program")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", held)
    runner_with(cfg, home, FakeClient([fake_message(stop_reason="max_tokens")])).run()
    cost = [i.cost_usd for i in State(home / "state.json").items.values()]
    again = runner_with(cfg, home, FakeClient()).run()
    assert again.recovered == [] and again.reviews == []
    assert [i.cost_usd for i in State(home / "state.json").items.values()] == cost


def forget_answers(home):
    """Make the queue file and the receipt look as they did before answers had an id."""
    for path, change in ((home / "state.json", lambda d: [i.pop("answers") for i in d["items"].values()]),
                         (next((home / "paid").glob("*.json")), lambda d: d.pop("id"))):
        data = json.loads(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("earlier_version", [False, True])
def test_cut_off_that_could_not_be_saved_is_delivered_next_run(cfg, home, books, monkeypatch, earlier_version):
    from manuscript_review_bot import runner

    def full(*args, **kwargs):
        raise OSError("disk full")

    make_manuscript(books, "AB Mv1 - Amber Bay.docx")
    with monkeypatch.context() as m:
        m.setattr(runner, "build_review_docx", full)
        m.setattr(runner, "write_review_markdown", full)
        runner_with(cfg, home, FakeClient([fake_message(stop_reason="max_tokens")])).run()
    if earlier_version:
        forget_answers(home)
    second = FakeClient()
    cost = [(i.cost_usd, i.attempts) for i in State(home / "state.json").items.values()]
    report = runner_with(cfg, home, second).run()
    assert second.calls == [] and report.reviews[0]["cut_off"] is True and report.spent_usd == 0
    items = State(home / "state.json").items.values()
    assert [i.status for i in items] == ["incomplete"]
    assert [(i.cost_usd, i.attempts) for i in items] == cost  # its cost was counted when it was paid


@pytest.mark.parametrize("reason", ["max_tokens", "end_turn", "refusal"])
def test_a_receipt_that_stays_is_not_taken_for_a_new_answer(cfg, home, books, monkeypatch, reason):
    """Force asks for a new review. A receipt another program holds is an old answer: not delivered or counted again."""
    make_manuscript(books, "AB Mv1 - Amber Bay.docx")
    unlink = Path.unlink

    def held(self, *args, **kwargs):
        if "paid" in self.parts:
            raise PermissionError("held by another program")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", held)
    runner_with(cfg, home, FakeClient([fake_message(stop_reason=reason)])).run()
    once = next(iter(State(home / "state.json").items.values())).cost_usd
    quiet = runner_with(cfg, home, FakeClient()).run()
    assert quiet.recovered == [] and quiet.failed == []
    client = FakeClient([fake_message(stop_reason=reason)])
    forced = runner_with(cfg, home, client).run(force=True)
    assert [c[0] for c in client.calls if c[0] != "count_tokens"] == ["beta_stream"] and forced.recovered == []
    assert next(iter(State(home / "state.json").items.values())).cost_usd == pytest.approx(2 * once)
    assert len((home / "usage.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    assert runner_with(cfg, home, FakeClient()).run(force=False).recovered == []


def test_force_with_a_receipt_from_an_earlier_version(cfg, home, books, monkeypatch):
    """A delivered review whose receipt stayed, saved before the queue remembered answers."""
    make_manuscript(books, "AB Mv1 - Amber Bay.docx")
    unlink = Path.unlink
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError("held")) if "paid" in self.parts else unlink(self, *a, **k))
        runner_with(cfg, home, FakeClient([fake_message()])).run()
    forget_answers(home)
    client = FakeClient([fake_message()])
    report = runner_with(cfg, home, client).run(force=True)
    assert [c[0] for c in client.calls if c[0] != "count_tokens"] == ["beta_stream"] and report.recovered == []


def test_api_trouble_leaves_item_queued_for_next_run(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    client = FakeClient()

    def boom(**kw):
        raise anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com"))
    client.beta.messages.stream = boom
    report = runner_with(cfg, home, client).run()
    assert "busy or unreachable" in report.stopped_because
    item = next(iter(State(home / "state.json").items.values()))
    assert item.status == PENDING and item.attempts == 1
    report2 = runner_with(cfg, home, FakeClient()).run()
    assert len(report2.written) == 1


def test_bad_key_stops_the_run(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    client = FakeClient()

    def refused(**kw):
        resp = httpx2.Response(401, request=httpx2.Request("POST", "https://api.anthropic.com"))
        raise anthropic.AuthenticationError("bad key", response=resp, body=None)
    client.messages.count_tokens = refused
    report = runner_with(cfg, home, client).run()
    assert "API key" in report.stopped_because


def test_interrupted_review_resumes(home, tmp_path):
    state = State(home / "state.json")
    from manuscript_review_bot.state import Item
    state.items["x"] = Item(path="x", sha256="abc", status="working")
    state.save()
    assert State(home / "state.json").items["x"].status == PENDING


def test_force_writes_round_two_without_replacing(cfg, home, books):
    ms = make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    runner_with(cfg, home, FakeClient()).run()
    runner_with(cfg, home, FakeClient()).run(only_file=ms)
    names = sorted(p.name for p in books.glob("*REV*"))
    assert names == ["TP Mv6 REV Claude - Round 2.docx", "TP Mv6 REV Claude - The Third Presence.docx"]


def test_distinct_folders_never_share_a_markdown_review(cfg, home, books):
    make_manuscript(books / "one", "ZZ Mv1 - Fictional.docx")
    make_manuscript(books / "two", "ZZ Mv1 - Fictional.docx", words=500)
    client = FakeClient([fake_message(text="First fictitious review"),
                         fake_message(text="Second fictitious review")])
    report = runner_with(cfg, home, client).run()
    assert len(report.reviews) == 2
    markdown_paths = {Path(review["markdown"]) for review in report.reviews}
    assert len(markdown_paths) == 2
    contents = [path.read_text(encoding="utf-8") for path in markdown_paths]
    assert sum("First fictitious review" in text for text in contents) == 1
    assert sum("Second fictitious review" in text for text in contents) == 1
    assert len({review["review"] for review in report.reviews}) == 2


def test_review_name_race_preserves_the_other_file(cfg, home, books, monkeypatch):
    from manuscript_review_bot import runner

    make_manuscript(books, "ZZ Mv1 - Fictional.docx")
    original = runner.build_review_docx
    occupied = books / "ZZ Mv1 REV Claude - Fictional.docx"
    sentinel = b"review created elsewhere"

    def competing_writer(text, out_path, **kwargs):
        if out_path == occupied:
            occupied.write_bytes(sentinel)
        return original(text, out_path, **kwargs)

    monkeypatch.setattr(runner, "build_review_docx", competing_writer)
    client = FakeClient()
    report = runner_with(cfg, home, client).run()
    assert occupied.read_bytes() == sentinel
    assert len(report.reviews) == 1
    assert Path(report.reviews[0]["review"]).name == "ZZ Mv1 REV Claude - Round 2.docx"
    assert [call[0] for call in client.calls] == ["count_tokens", "beta_stream"]


def test_lock_blocks_a_second_copy(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    lock = RunLock(home / "run.lock")
    assert lock.acquire()
    client = FakeClient()
    report = runner_with(cfg, home, client).run()
    assert "already running" in report.stopped_because and client.calls == []
    lock.release()


def test_batch_mode_submits_then_collects_at_half_price(cfg, home, books):
    make_manuscript(books / "a", "AA Mv1 - Book A.docx")
    make_manuscript(books / "b", "BB Mv2 - Book B.docx")
    cfg.use_batch = True
    client = FakeClient()
    r1 = runner_with(cfg, home, client).run()
    assert sorted(r1.batched) == ["AA Mv1 - Book A.docx", "BB Mv2 - Book B.docx"]
    req = client.calls[-1][1]
    assert len(req) == 2 and "fallbacks" not in req[0]["params"] and "stream" not in req[0]["params"]
    state = State(home / "state.json")
    assert len(state.batches) == 1 and state.reserved() > 0

    r2 = runner_with(cfg, home, client).run()  # batch still running
    assert r2.written == []

    client.batch_store["msgbatch_1"]["ended"] = True
    r3 = runner_with(cfg, home, client).run()
    assert len(r3.written) == 2
    assert round(r3.spent_usd, 2) == 0.8  # two reviews at half of $0.80
    assert State(home / "state.json").batches == []


def test_cli_init_and_dry_run(home, books, capsys):
    assert cli.main(["init"]) == 0
    cfg_path = home / "config.toml"
    text = cfg_path.read_text()
    assert "monthly_cap_usd" in text
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    cfg_path.write_text(text.replace(
        "watch_folders = [\n  'C:\\Users\\jason\\iCloudDrive\\Books',\n  'C:\\Users\\jason\\Dropbox\\Moon Book',\n]",
        f"watch_folders = ['{books}']"))
    assert cli.main(["run", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Would review (dry run)" in out and "TP Mv6 - The Third Presence.docx" in out
    assert cli.main(["status"]) == 0
    assert cli.main(["usage"]) == 0
    assert (home / "run.log").exists()


def test_missing_settings_file_gives_a_plain_message(home, capsys):
    assert cli.main(["run"]) == 2
    assert "manuscript_review_bot init" in capsys.readouterr().out


def test_protected_version_and_identical_copy_are_skipped_but_new_version_is_allowed(cfg, home, books):
    from manuscript_review_bot.runner import sha256
    old = make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    copy = books / "ZZ Mv1 - Copy.docx"
    copy.write_bytes(old.read_bytes())
    new = make_manuscript(books, "TP Mv7 - The Third Presence.docx")
    d = docx.Document(str(new))
    d.add_paragraph("A new version with different material.")
    d.save(str(new))
    protection = home / "protected.json"
    home.mkdir(parents=True, exist_ok=True)
    protection.write_text(json.dumps({"format": 1, "items": [{"code": "TP", "version": 6, "sha256": sha256(old)}]}))
    changed_old = docx.Document(str(old))
    changed_old.add_paragraph("An edit to the same version must still remain protected.")
    changed_old.save(str(old))
    cfg.protected_versions_file = protection
    cfg.latest_version_only = False
    cfg.min_age_minutes = 0
    report = Runner(cfg, home, client_factory=no_client).run(dry_run=True)
    assert len(report.skipped) == 2
    assert len(report.planned) == 1 and "TP Mv7" in report.planned[0]
    assert not (home / "state.json").exists()
    single = Runner(cfg, home, client_factory=no_client).run(dry_run=True, only_file=old)
    assert not single.planned and len(single.skipped) == 1


def test_missing_protection_file_stops_before_api(cfg, home, books):
    from manuscript_review_bot.config import ConfigError
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    cfg.protected_versions_file = home / "missing.json"
    with pytest.raises(ConfigError, match="stopped safely"):
        Runner(cfg, home, client_factory=no_client).run()


def test_dry_run_preserves_existing_queue(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    existing = home / "state.json"
    home.mkdir(parents=True, exist_ok=True)
    existing.write_text('{"items": {}, "batches": []}', encoding="utf-8")
    before = existing.read_bytes()
    Runner(cfg, home, client_factory=no_client).run(dry_run=True)
    assert existing.read_bytes() == before
def test_review_also_saved_as_markdown_and_listed_in_report(cfg, home, books):
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    report = runner_with(cfg, home, FakeClient()).run()
    (entry,) = report.reviews
    md = Path(entry["markdown"])
    assert md.parent == home / "review-text" and md.name == "TP Mv6 REV Claude - The Third Presence.md"
    text = md.read_text(encoding="utf-8")
    assert text.startswith("# TP Mv6 REV Claude - The Third Presence\n") and "—" not in text
    assert entry["review"] == str(books / "TP Mv6 REV Claude - The Third Presence.docx")
    assert entry["usd"] == 0.8 and entry["cut_off"] is False
    assert not list(books.glob("*.md"))  # the reviews folder keeps only Word files
    assert json.loads(json.dumps(report.as_dict()))["reviews"] == [entry]


def test_cli_run_json_dry_run(home, books, capsys, monkeypatch):
    monkeypatch.setattr("manuscript_review_bot.runner.make_client", no_client)
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    assert cli.main(["init"]) == 0
    cfg_path = home / "config.toml"
    cfg_path.write_text(cfg_path.read_text().replace("watch_folders = [", f"watch_folders = ['{books}']\n_unused = [", 1))
    capsys.readouterr()
    assert cli.main(["run", "--dry-run", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["spent_usd"] == 0 and payload["reviews"] == []
    assert len(payload["planned"]) == 1 and "TP Mv6 REV Claude - The Third Presence.docx" in payload["planned"][0]


def test_a_paid_review_is_kept_when_the_word_file_cannot_be_saved(cfg, home, books, monkeypatch):
    # Claude Duet, 2026-12-21: a locked folder or full disk after paying lost the review, stopped
    # the run, and the next run paid again.
    from manuscript_review_bot import runner

    make_manuscript(books, "ZZ Mv1 - Fictional.docx")
    make_manuscript(books, "YY Mv1 - Invented.docx")

    def locked(text, out_path, **kwargs):
        if out_path.name.startswith("ZZ"):
            raise PermissionError(13, "The file is being used by another process")
        return original(text, out_path, **kwargs)

    original = runner.build_review_docx
    monkeypatch.setattr(runner, "build_review_docx", locked)
    client = FakeClient([fake_message(text="Invented review one"), fake_message(text="Invented review two")])
    report = runner_with(cfg, home, client).run()

    kept = home / "review-text" / "ZZ Mv1 REV Claude - Fictional.md"
    assert kept.exists() and "Invented review" in kept.read_text(encoding="utf-8")
    assert any("ZZ Mv1" in f and "kept in" in f for f in report.failed)
    assert (books / "YY Mv1 REV Claude - Invented.docx").exists(), "the rest of the run went on"
    assert len((home / "usage.jsonl").read_text().splitlines()) == 2

    monkeypatch.undo()
    again = FakeClient()
    runner_with(cfg, home, again).run()
    assert again.calls == [], "a review already paid for is not paid for again"


def test_nothing_saved_anywhere_still_is_not_paid_for_again_unasked(cfg, home, books, monkeypatch):
    from manuscript_review_bot import runner

    make_manuscript(books, "ZZ Mv1 - Fictional.docx")

    def full_disk(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(runner, "build_review_docx", full_disk)
    monkeypatch.setattr(runner, "write_review_markdown", full_disk)
    report = runner_with(cfg, home, FakeClient()).run()
    assert any("neither the Word file nor the text copy" in f for f in report.failed)
    assert State(home / "state.json").items[str(books / "ZZ Mv1 - Fictional.docx")].status == FAILED

    monkeypatch.undo()
    again = FakeClient()
    runner_with(cfg, home, again).run()
    assert again.calls == []


def test_a_text_copy_that_cannot_be_saved_does_not_undo_a_saved_review(cfg, home, books, monkeypatch):
    from manuscript_review_bot import runner

    make_manuscript(books, "ZZ Mv1 - Fictional.docx")

    def full_disk(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(runner, "write_review_markdown", full_disk)
    report = runner_with(cfg, home, FakeClient()).run()
    assert (books / "ZZ Mv1 REV Claude - Fictional.docx").exists()
    assert len(report.reviews) == 1 and report.reviews[0]["markdown"] == ""


PAID = ("stream", "create", "beta_stream", "batch_create")


def _paid(client):
    return [c for c in client.calls if c[0] in PAID]


def _final_state_save_fails(monkeypatch):
    """The state file cannot be replaced once a review has been paid for (locked by a sync program)."""
    real_save = State.save

    def save(self):
        if any(i.status in ("done", "failed") for i in self.items.values()):
            raise PermissionError(13, "state.json is locked by another program")
        real_save(self)

    monkeypatch.setattr(State, "save", save)


@pytest.mark.parametrize("text_copy_saved", [True, False])
def test_a_paid_review_is_not_paid_again_when_the_state_file_also_cannot_be_saved(
        cfg, home, books, monkeypatch, text_copy_saved):
    from manuscript_review_bot import runner

    make_manuscript(books, "ZZ Mv1 - Fictional.docx")

    def locked(*args, **kwargs):
        raise PermissionError(13, "The file is being used by another process")

    monkeypatch.setattr(runner, "build_review_docx", locked)
    if not text_copy_saved:
        monkeypatch.setattr(runner, "write_review_markdown", locked)
    _final_state_save_fails(monkeypatch)
    first = FakeClient([fake_message(text="Invented review one")])
    with pytest.raises(OSError):
        runner_with(cfg, home, first).run()
    assert len(_paid(first)) == 1
    assert len((home / "usage.jsonl").read_text().splitlines()) == 1

    monkeypatch.undo()  # storage works again; the program starts fresh
    again = FakeClient([fake_message(text="Invented review two")])
    runner_with(cfg, home, again).run()
    assert _paid(again) == [], "a review already paid for is not paid for again"
    assert len((home / "usage.jsonl").read_text().splitlines()) == 1
    review = books / "ZZ Mv1 REV Claude - Fictional.docx"
    assert review.exists(), "the paid review is delivered from what was kept"
    assert "Invented review one" in "\n".join(p.text for p in docx.Document(str(review)).paragraphs)
    item = State(home / "state.json").items[str(books / "ZZ Mv1 - Fictional.docx")]
    assert item.status == "done" and item.review_path == str(review)


def test_a_saved_review_whose_state_could_not_be_recorded_is_not_paid_again_or_copied(cfg, home, books, monkeypatch):
    make_manuscript(books, "ZZ Mv1 - Fictional.docx")
    _final_state_save_fails(monkeypatch)
    first = FakeClient([fake_message(text="Invented review one")])
    with pytest.raises(OSError):
        runner_with(cfg, home, first).run()
    monkeypatch.undo()
    again = FakeClient()
    runner_with(cfg, home, again).run()
    assert _paid(again) == []
    assert sorted(p.name for p in books.glob("*REV*")) == ["ZZ Mv1 REV Claude - Fictional.docx"], "no Round 2 copy"
    assert sorted(p.name for p in (home / "review-text").glob("*.md")) == ["ZZ Mv1 REV Claude - Fictional.md"]
    assert State(home / "state.json").items[str(books / "ZZ Mv1 - Fictional.docx")].status == "done"
    assert not list((home / "paid").glob("*.json")), "the receipt is settled once the state is recorded"


def test_a_declined_answer_whose_state_could_not_be_recorded_is_not_sent_again(cfg, home, books, monkeypatch):
    make_manuscript(books, "ZZ Mv1 - Fictional.docx")
    _final_state_save_fails(monkeypatch)
    first = FakeClient([fake_message(text="", stop_reason="refusal", category="other")])
    with pytest.raises(OSError):
        runner_with(cfg, home, first).run()
    monkeypatch.undo()
    again = FakeClient()
    runner_with(cfg, home, again).run()
    assert _paid(again) == []
    assert State(home / "state.json").items[str(books / "ZZ Mv1 - Fictional.docx")].status == FAILED


def test_a_review_kept_only_in_its_receipt_is_delivered_when_storage_works_again(cfg, home, books, monkeypatch):
    from manuscript_review_bot import runner

    make_manuscript(books, "ZZ Mv1 - Fictional.docx")

    def full_disk(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(runner, "build_review_docx", full_disk)
    monkeypatch.setattr(runner, "write_review_markdown", full_disk)
    report = runner_with(cfg, home, FakeClient([fake_message(text="Invented review one")])).run()
    assert any("kept in" in f for f in report.failed)
    monkeypatch.undo()
    again = FakeClient()
    report = runner_with(cfg, home, again).run()
    assert _paid(again) == []
    assert report.recovered == ["ZZ Mv1 - Fictional.docx"] and report.spent_usd == 0
    review = books / "ZZ Mv1 REV Claude - Fictional.docx"
    assert "Invented review one" in "\n".join(p.text for p in docx.Document(str(review)).paragraphs)
    assert len((home / "usage.jsonl").read_text().splitlines()) == 1


def test_a_dry_run_only_lists_a_kept_review(cfg, home, books, monkeypatch):
    make_manuscript(books, "ZZ Mv1 - Fictional.docx")
    _final_state_save_fails(monkeypatch)
    with pytest.raises(OSError):
        runner_with(cfg, home, FakeClient()).run()
    monkeypatch.undo()
    before = sorted(p.name for p in books.glob("*REV*"))
    report = runner_with(cfg, home, FakeClient()).run(dry_run=True)
    assert any("already paid for" in p for p in report.planned)
    assert sorted(p.name for p in books.glob("*REV*")) == before
    assert list((home / "paid").glob("*.json")), "a dry run settles nothing"


def test_a_finished_review_leaves_no_receipt_and_a_forced_rerun_still_pays(cfg, home, books):
    make_manuscript(books, "ZZ Mv1 - Fictional.docx")
    runner_with(cfg, home, FakeClient()).run()
    assert not list((home / "paid").glob("*.json"))
    rerun = FakeClient()
    runner_with(cfg, home, rerun).run(force=True)
    assert len(_paid(rerun)) == 1
    assert (books / "ZZ Mv1 REV Claude - Round 2.docx").exists()


def test_a_crash_between_receipt_and_ledger_line_neither_pays_again_nor_loses_the_cost(cfg, home, books, monkeypatch):
    from manuscript_review_bot.ledger import Ledger

    make_manuscript(books, "ZZ Mv1 - Fictional.docx")

    def crash(*args, **kwargs):
        raise KeyboardInterrupt("power cut right after the answer was kept")

    monkeypatch.setattr(Ledger, "record", crash)
    first = FakeClient([fake_message(text="Invented review one")])
    with pytest.raises(KeyboardInterrupt):
        runner_with(cfg, home, first).run()
    assert len(_paid(first)) == 1
    assert not (home / "usage.jsonl").exists(), "the crash came before the ledger line"
    kept = json.loads(next((home / "paid").glob("*.json")).read_text())
    assert kept["ledger_recorded"] is False and kept["text"] == "Invented review one"

    monkeypatch.undo()
    again = FakeClient([fake_message(text="Invented review two")])
    report = runner_with(cfg, home, again).run()
    assert _paid(again) == [], "the kept answer is delivered, not paid for again"
    assert report.recovered == ["ZZ Mv1 - Fictional.docx"]
    lines = (home / "usage.jsonl").read_text().splitlines()
    assert len(lines) == 1, "the missing ledger line is written once on recovery"
    assert json.loads(lines[0])["manuscript"] == "ZZ Mv1 - Fictional.docx"
    review = books / "ZZ Mv1 REV Claude - Fictional.docx"
    assert "Invented review one" in "\n".join(p.text for p in docx.Document(str(review)).paragraphs)
    assert not list((home / "paid").glob("*.json"))


def test_a_ledger_line_already_written_is_not_written_twice_on_recovery(cfg, home, books, monkeypatch):
    # The ledger line was written but the receipt could not be updated afterwards.
    make_manuscript(books, "ZZ Mv1 - Fictional.docx")
    _final_state_save_fails(monkeypatch)
    with pytest.raises(OSError):
        runner_with(cfg, home, FakeClient([fake_message(text="Invented review one")])).run()
    monkeypatch.undo()
    receipt = next((home / "paid").glob("*.json"))
    data = json.loads(receipt.read_text())
    data["ledger_recorded"] = False
    receipt.write_text(json.dumps(data))
    again = FakeClient()
    runner_with(cfg, home, again).run()
    assert _paid(again) == []
    assert len((home / "usage.jsonl").read_text().splitlines()) == 1


def test_a_receipt_from_before_this_change_is_read_as_already_logged(cfg, home, books, monkeypatch):
    make_manuscript(books, "ZZ Mv1 - Fictional.docx")
    _final_state_save_fails(monkeypatch)
    with pytest.raises(OSError):
        runner_with(cfg, home, FakeClient([fake_message(text="Invented review one")])).run()
    monkeypatch.undo()
    receipt = next((home / "paid").glob("*.json"))
    data = json.loads(receipt.read_text())
    for key in ("ledger_recorded", "answered_at"):
        data.pop(key, None)
    receipt.write_text(json.dumps(data))
    again = FakeClient()
    runner_with(cfg, home, again).run()
    assert _paid(again) == []
    assert len((home / "usage.jsonl").read_text().splitlines()) == 1


def test_a_batch_answer_collected_before_a_stop_is_not_logged_twice_or_copied(cfg, home, books, monkeypatch):
    make_manuscript(books / "a", "AA Mv1 - Book A.docx")
    cfg.use_batch = True
    client = FakeClient()
    runner_with(cfg, home, client).run()
    client.batch_store["msgbatch_1"]["ended"] = True
    _final_state_save_fails(monkeypatch)
    with pytest.raises(OSError):
        runner_with(cfg, home, client).run()
    monkeypatch.undo()
    assert len((home / "usage.jsonl").read_text().splitlines()) == 1
    report = runner_with(cfg, home, client).run()
    assert len((home / "usage.jsonl").read_text().splitlines()) == 1, "the batch answer's cost is logged once"
    assert report.recovered == ["AA Mv1 - Book A.docx"] and report.spent_usd == 0
    assert sorted(p.name for p in books.rglob("*REV*")) == ["AA Mv1 REV Claude - Book A.docx"], "no Round 2 copy"
    state = State(home / "state.json")
    item = state.items[str(books / "a" / "AA Mv1 - Book A.docx")]
    # Same end state as a batch collected without a stop (that path also ends "skipped" today).
    assert state.batches == [] and item.status in ("done", "skipped")
    assert item.review_path.endswith("AA Mv1 REV Claude - Book A.docx")
    assert not list((home / "paid").glob("*.json"))
