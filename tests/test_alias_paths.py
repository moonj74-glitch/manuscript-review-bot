"""One physical manuscript reached by several watch-folder spellings is reviewed (and paid for) once.
Separate files stay separate. Made-up manuscripts and the fake client only; nothing is sent anywhere."""
import os
from pathlib import Path

import pytest

from manuscript_review_bot.runner import Runner, scan
from manuscript_review_bot.state import State

from conftest import FakeClient, make_manuscript


def bot(cfg, home, client):
    return Runner(cfg, home, client_factory=lambda: client)


def sent(client) -> int:
    """How many reviews were sent to the (fake) API, direct or in a batch."""
    direct = sum(1 for kind, _ in client.calls if kind in ("stream", "beta_stream"))
    batched = sum(len(reqs) for kind, reqs in client.calls if kind == "batch_create")
    return direct + batched


def link_folder(link: Path, target: Path) -> None:
    """A second name for a folder: a junction on Windows (no admin needed), else a symlink."""
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
        return
    except (ImportError, AttributeError):
        pass
    except OSError as e:
        pytest.skip(f"cannot make a junction here: {e}")
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"cannot make a folder link here: {e}")


@pytest.mark.parametrize("use_batch", [False, True], ids=["direct", "batch"])
def test_a_folder_listed_under_two_spellings_reviews_its_manuscript_once(cfg, home, books, monkeypatch, use_batch):
    ms = make_manuscript(books, "TP Mv6 - X.docx")
    monkeypatch.chdir(books.parent)
    cfg.watch_folders = [books, Path(books.name)]  # absolute and relative: one folder
    cfg.use_batch = use_batch
    client = FakeClient()
    bot(cfg, home, client).run()
    assert sent(client) == 1
    assert list(State(home / "state.json").items) == [str(ms)]
    assert not list(books.glob("*Round 2*"))


def test_overlapping_watch_folders_review_a_manuscript_once(cfg, home, books):
    ms = make_manuscript(books / "Series", "TP Mv6 - X.docx")
    cfg.watch_folders = [books, books / "Series"]  # the second is inside the first (recursive scan)
    cfg.latest_version_only = False
    assert scan(cfg) == [ms]
    client = FakeClient()
    bot(cfg, home, client).run()
    assert sent(client) == 1
    assert not list(books.rglob("*Round 2*"))


def test_a_folder_reached_through_a_link_reviews_its_manuscript_once(cfg, home, books, tmp_path):
    ms = make_manuscript(books, "TP Mv6 - X.docx")
    alias = tmp_path / "Alias"
    link_folder(alias, books)
    assert (alias / ms.name).exists()
    cfg.watch_folders = [books, alias]
    assert scan(cfg) == [ms]
    client = FakeClient()
    bot(cfg, home, client).run()
    assert sent(client) == 1
    assert list(State(home / "state.json").items) == [str(ms)]


def test_separate_copies_and_versions_are_still_each_reviewed(cfg, home, books, monkeypatch):
    files = [make_manuscript(books / "a", "TP Mv6 - X.docx"),   # two books with one name
             make_manuscript(books / "b", "TP Mv6 - X.docx", words=500),
             make_manuscript(books / "c", "TP Mv6 - Y.docx"),   # two versions
             make_manuscript(books / "c", "TP Mv7 - Y.docx")]
    monkeypatch.chdir(books.parent)
    cfg.watch_folders = [books, Path(books.name)]  # every file is also seen under a second spelling
    cfg.latest_version_only = False
    assert sorted(scan(cfg)) == sorted(files)
    client = FakeClient()
    bot(cfg, home, client).run()
    assert sent(client) == 4
    assert sorted(State(home / "state.json").items) == sorted(str(f) for f in files)
