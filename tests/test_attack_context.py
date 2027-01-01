from conftest import FakeClient, fake_message, make_manuscript
from manuscript_review_bot.runner import Runner


def test_context_limit_is_not_a_complete_review(cfg, home, books):
    make_manuscript(books, "BB Mv1 - River.docx", words=150_000)
    client = FakeClient([fake_message("The first issue is",
                                      stop_reason="model_context_window_exceeded",
                                      input_tokens=190_000)], tokens=190_000)
    report = Runner(cfg, home, lambda: client).run()
    assert not report.reviews or report.reviews[0]["cut_off"]
