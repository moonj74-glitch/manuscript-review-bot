import os
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import docx
import pytest

from manuscript_review_bot.config import Config

REVIEW_TEXT = """# A title the model should not have written

## Scope and how I read it

I read the whole manuscript, about 1,000 words.

## The short version

It works, mostly — with one **big** fix needed.

### Must fix

- Chapter 1: the *date* is wrong.
1. First numbered fix

---
"""


def make_manuscript(folder: Path, name: str, words: int = 400, age_minutes: int = 120) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    d = docx.Document()
    d.add_heading("Chapter 1: Beginnings", level=1)
    d.add_paragraph(" ".join(["word"] * words))
    table = d.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Year"
    table.rows[0].cells[1].text = "1916"
    path = folder / name
    d.save(str(path))
    old = time.time() - age_minutes * 60
    os.utime(path, (old, old))
    return path


class FakeStream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.message


def fake_message(text=REVIEW_TEXT, stop_reason="end_turn", model="claude-opus-5-5",
                 input_tokens=100_000, output_tokens=20_000, category=None):
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason,
        stop_details=SimpleNamespace(category=category) if category else None,
        model=model,
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens,
                              cache_creation_input_tokens=0, cache_read_input_tokens=0),
    )


class FakeClient:
    """Stands in for anthropic.Anthropic; records every call, spends nothing."""

    def __init__(self, messages=None, tokens=100_000):
        self.queue = list(messages or [])
        self.calls = []
        self.tokens = tokens
        self.batch_store = {}
        self.lose_reply = None  # an exception: the batch arrives, but the reply does not
        outer = self

        class _Batches:
            def create(self, requests):
                outer.calls.append(("batch_create", requests))
                bid = f"msgbatch_{len(outer.batch_store) + 1}"
                outer.batch_store[bid] = {"requests": list(requests), "ended": False, "at": datetime.now(timezone.utc)}
                if outer.lose_reply is not None:
                    raise outer.lose_reply
                return SimpleNamespace(id=bid)

            def list(self, limit=20):
                for bid, b in reversed(outer.batch_store.items()):
                    yield SimpleNamespace(id=bid, created_at=b["at"], request_counts=SimpleNamespace(
                        processing=len(b["requests"]), succeeded=0, errored=0, canceled=0, expired=0))

            def retrieve(self, bid):
                return SimpleNamespace(processing_status="ended" if outer.batch_store[bid]["ended"] else "in_progress")

            def results(self, bid):
                for r in outer.batch_store[bid]["requests"]:
                    yield SimpleNamespace(custom_id=r["custom_id"],
                                          result=SimpleNamespace(type="succeeded", message=outer._next()))

        class _Messages:
            batches = _Batches()

            def count_tokens(self, **kw):
                outer.calls.append(("count_tokens", kw))
                return SimpleNamespace(input_tokens=outer.tokens)

            def stream(self, **kw):
                outer.calls.append(("stream", kw))
                return FakeStream(outer._next())

            def create(self, **kw):
                outer.calls.append(("create", kw))
                return outer._next()

        class _BetaMessages:
            def stream(self, **kw):
                outer.calls.append(("beta_stream", kw))
                return FakeStream(outer._next())

        self.messages = _Messages()
        self.beta = SimpleNamespace(messages=_BetaMessages())

    def _next(self):
        return self.queue.pop(0) if self.queue else fake_message()


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    monkeypatch.setenv("MRB_HOME", str(h))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("BACKGROUND_ANTHROPIC_API_KEY", raising=False)
    return h


@pytest.fixture
def books(tmp_path):
    return tmp_path / "Books"


@pytest.fixture
def cfg(books):
    return Config(watch_folders=[books], min_age_minutes=30)
