"""The nine faults a full code check found on 2026-12-26. Made-up manuscripts and a fake client only."""
import io
import json
import sys

import docx
import pytest

from manuscript_review_bot import cli
from manuscript_review_bot.config import ConfigError, load_config
from manuscript_review_bot.runner import Runner, RunReport, scan
from manuscript_review_bot.state import DONE, SKIPPED, RunLock, State
from manuscript_review_bot.writer import build_review_docx

from conftest import FakeClient, make_manuscript


def bot(cfg, home, client):
    return Runner(cfg, home, client_factory=lambda: client)


def costs(home):
    return [json.loads(line) for line in (home / "usage.jsonl").read_text("utf-8").splitlines()]


def test_one_unreadable_manuscript_does_not_stop_the_others(cfg, home, books):
    good = make_manuscript(books / "a", "AA Mv1 - Book A.docx")
    bad = books / "b" / "TP Mv1 - X.docx"
    bad.mkdir(parents=True)  # reading it raises OSError, as a locked file does
    import os
    os.utime(bad, (1, 1))
    report = bot(cfg, home, None).run(dry_run=True)
    assert len(report.planned) == 1 and good.name in report.planned[0]
    assert len(report.failed) == 1 and bad.name in report.failed[0]


def test_a_lock_file_left_by_a_crash_does_not_block(home):
    home.mkdir()
    (home / "run.lock").write_text("4242")
    lock, other = RunLock(home / "run.lock"), RunLock(home / "run.lock")
    assert lock.acquire() and not other.acquire()
    lock.release()
    assert other.acquire()
    other.release()


def test_an_interrupted_batch_collection_carries_on_where_it_stopped(cfg, home, books):
    for code in "AA", "BB", "CC":
        make_manuscript(books / code, f"{code} Mv1 - Book.docx")
    cfg.use_batch = True
    client = FakeClient()
    bot(cfg, home, client).run()
    client.batch_store["msgbatch_1"]["ended"] = True
    whole = client.messages.batches.results
    stop = [True]

    def cut_short(bid):
        for n, result in enumerate(whole(bid)):
            if n == 2 and stop:
                stop.clear()
                raise ConnectionError("the download broke off")
            yield result
    client.messages.batches.results = cut_short
    with pytest.raises(ConnectionError):
        bot(cfg, home, client).run()
    assert len(costs(home)) == 2
    report = bot(cfg, home, client).run()
    assert len(report.written) == 1 and len(costs(home)) == 3
    assert not list(books.rglob("*Round 2*")) and State(home / "state.json").batches == []


def test_a_review_that_could_not_be_finished_stays_on_the_batch_list(cfg, home, books, monkeypatch):
    make_manuscript(books, "AA Mv1 - Book.docx")
    cfg.use_batch = True
    client = FakeClient()
    bot(cfg, home, client).run()
    client.batch_store["msgbatch_1"]["ended"] = True
    runner = bot(cfg, home, client)

    def broken(*_a, **_k):
        raise RuntimeError("stopped")
    monkeypatch.setattr(runner, "_finish", broken)
    with pytest.raises(RuntimeError):
        runner.run()
    assert len(runner.state.batches[0].custom_ids) == 1
    assert len(bot(cfg, home, client).run().written) == 1


def test_a_file_named_without_its_folder_is_the_same_file(cfg, home, books, monkeypatch):
    from pathlib import Path
    ms = make_manuscript(books, "TP Mv6 - X.docx")
    cfg.use_batch = True
    client = FakeClient()
    monkeypatch.chdir(books)
    bot(cfg, home, client).run(only_file=Path(ms.name))
    bot(cfg, home, client).run()
    assert [kind for kind, _ in client.calls].count("batch_create") == 1
    assert list(State(home / "state.json").items) == [str(ms)]


def test_a_finished_review_stays_finished_when_its_file_is_moved(cfg, home, books):
    make_manuscript(books, "TP Mv6 - X.docx")
    client = FakeClient()
    review = bot(cfg, home, client).run().reviews[0]["review"]
    assert bot(cfg, home, client).run().written == []
    from pathlib import Path
    Path(review).unlink()
    before = len(client.calls)
    assert bot(cfg, home, client).run().written == [] and len(client.calls) == before
    assert [i.status for i in State(home / "state.json").items.values()] == [DONE]


def test_a_review_an_older_bot_marked_skipped_is_not_paid_for_again(cfg, home, books):
    from pathlib import Path
    make_manuscript(books, "TP Mv6 - X.docx")
    client = FakeClient()
    Path(bot(cfg, home, client).run().reviews[0]["review"]).unlink()
    state = State(home / "state.json")
    [item] = state.items.values()
    item.status = SKIPPED
    state.save()
    before = len(client.calls)
    assert bot(cfg, home, client).run().written == [] and len(client.calls) == before


@pytest.mark.parametrize("typed, watched", [("Books/tp mv6 - x.docx", None), ("Books/TP Mv6 - X.docx", "Books")], ids=["letter case", "short folder"])
def test_a_file_typed_another_way_is_the_same_file(cfg, home, books, monkeypatch, typed, watched):
    from pathlib import Path
    ms = make_manuscript(books, "TP Mv6 - X.docx")
    monkeypatch.chdir(books.parent)
    typed = Path(typed.replace("Books", books.name))
    if not typed.exists():
        pytest.skip("this disk tells capital letters apart")
    if watched:
        cfg.watch_folders = [Path(books.name)]
    cfg.use_batch = True
    client = FakeClient()
    bot(cfg, home, client).run(only_file=typed)
    bot(cfg, home, client).run()
    assert [kind for kind, _ in client.calls].count("batch_create") == 1 and len(State(home / "state.json").items) == 1


def test_an_older_version_waits_while_a_newer_one_is_being_saved(cfg, books):
    old = make_manuscript(books, "TP Mv6 - X.docx")
    new = make_manuscript(books, "TP Mv7 - X.docx", age_minutes=5)
    assert scan(cfg) == []
    cfg.latest_version_only = False
    assert scan(cfg) == [old]
    cfg.latest_version_only, cfg.min_age_minutes = True, 1
    assert scan(cfg) == [new]


@pytest.mark.parametrize("line", ['watch_folders = ["C:\\Users\\Someone\\Books"]', 'watch_folders = ["D:\\books\\new"]', 'output_dir = "C:\\temp\\reviews"'])
def test_a_windows_path_in_double_quotes_is_explained(tmp_path, line):
    settings = tmp_path / "config.toml"
    settings.write_text(line, "utf-8")
    with pytest.raises(ConfigError, match="single quotes"):
        load_config(settings)


def test_every_numbered_list_keeps_its_own_numbers(tmp_path):
    out = tmp_path / "TP Mv1 REV Claude - X.docx"
    build_review_docx("1. a\n2. b\n\n## Next\n\n1. c", out, title="T", reviewer="R", manuscript_name="m", model="m")
    assert [p.text for p in docx.Document(str(out)).paragraphs][-4:] == ["1. a", "2. b", "Next", "1. c"]


def test_the_plain_report_goes_through_an_old_windows_pipe(home, monkeypatch):
    pipe = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", pipe)
    monkeypatch.setattr(cli, "cmd_usage", lambda args, home: print("Łódź Mv1 - Story.docx") or 0)
    assert cli.main(["usage"]) == 0
    pipe.flush()
    assert b"\\u0141\xf3d\\u017a Mv1 - Story.docx" in pipe.buffer.getvalue()


def test_json_goes_through_an_old_windows_pipe(monkeypatch):
    pipe = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", pipe)
    report = RunReport()
    report.reviews.append({"manuscript": "Łódź Mv1 - Story.docx"})
    cli._report(report, as_json=True)
    pipe.flush()
    assert json.loads(pipe.buffer.getvalue())["reviews"][0]["manuscript"] == "Łódź Mv1 - Story.docx"


def test_another_file_of_the_same_name_that_cannot_be_opened_is_passed_over(cfg, home, books, monkeypatch):
    from pathlib import Path
    make_manuscript(books / "a", "TP Mv6 - X.docx")
    ms = make_manuscript(books / "b", "TP Mv6 - X.docx")
    real = Path.samefile

    def samefile(self, other):
        if self.parent.name == "a":
            raise FileNotFoundError(2, "gone")
        return real(self, other)
    monkeypatch.setattr(Path, "samefile", samefile)
    report = bot(cfg, home, None).run(dry_run=True, only_file=ms)
    assert len(report.planned) == 1


def test_a_manuscript_replaced_during_the_scan_does_not_stop_it(cfg, books, monkeypatch):
    from pathlib import Path
    old, new = (make_manuscript(books, f"TP Mv{n} - X.docx") for n in (6, 7))
    real, seen = Path.stat, []

    def stat(self, **k):
        if self.name == new.name:
            seen.append(1)
            if len(seen) > 1:
                raise FileNotFoundError(2, "gone")
        return real(self, **k)
    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "exists", lambda self, **k: True)
    assert scan(cfg) == [new]


def test_an_answer_an_older_bot_delivered_is_not_delivered_again(cfg, home, books):
    ms = make_manuscript(books, "TP Mv6 - X.docx")
    cfg.use_batch = True
    client = FakeClient()
    bot(cfg, home, client).run()
    state = State(home / "state.json")
    state.items[str(ms)].status = DONE
    state.save()
    client.batch_store["msgbatch_1"]["ended"] = True
    report = bot(cfg, home, client).run()
    assert report.reviews == [] and report.spent_usd == 0 and State(home / "state.json").batches == []


def test_a_manuscript_outside_the_folders_is_one_entry_from_any_folder(cfg, tmp_path, monkeypatch):
    from manuscript_review_bot.runner import scan_name
    from pathlib import Path
    ms = make_manuscript(tmp_path / "elsewhere", "TP Mv9 - X.docx")
    names = set()
    for sub in ("one", "one/two"):
        (tmp_path / "elsewhere" / sub).mkdir(exist_ok=True)
        monkeypatch.chdir(tmp_path / "elsewhere" / sub)
        names.add(str(scan_name(cfg, Path("../" * (sub.count("/") + 1)) / ms.name)))
    assert names == {str(ms)}
