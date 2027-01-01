from conftest import FakeClient, fake_message, make_manuscript
from manuscript_review_bot.runner import Runner, sha256
from manuscript_review_bot.state import DONE


def test_old_batch_cannot_complete_changed_book(cfg, home, books):
    cfg.use_batch = True
    path = make_manuscript(books, "BB Mv1 - River.docx")
    client = FakeClient([fake_message("Only the original was read.")])
    Runner(cfg, home, lambda: client).run()
    first = client.batch_store["msgbatch_1"]
    original = sha256(path)
    make_manuscript(books, path.name, words=650)
    assert original != sha256(path)
    Runner(cfg, home, lambda: client).run()  # rescan while original is pending
    first["ended"] = True
    runner = Runner(cfg, home, lambda: client)
    runner.run()
    item = runner.state.items[str(path)]
    assert not (item.sha256 == sha256(path) and item.status == DONE)
