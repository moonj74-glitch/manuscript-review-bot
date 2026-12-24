"""The resumable queue, saved as JSON so a crash or reboot loses nothing."""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

PENDING, WORKING, BATCHED, DONE, FAILED, SKIPPED = (
    "pending", "working", "batched", "done", "failed", "skipped",
)


@dataclass
class Item:
    path: str
    sha256: str
    status: str = PENDING
    attempts: int = 0
    note: str = ""
    review_path: str = ""
    cost_usd: float = 0.0
    updated: str = ""


@dataclass
class OpenBatch:
    batch_id: str  # "" from just before it is sent until the API's answer is saved
    reserved_usd: float
    custom_ids: dict[str, str] = field(default_factory=dict)  # custom_id -> path
    submitted: str = ""
    sent_at: float = 0.0


class State:
    def __init__(self, path: Path):
        self.path = path
        self.items: dict[str, Item] = {}
        self.batches: list[OpenBatch] = []
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.items = {k: Item(**v) for k, v in raw.get("items", {}).items()}
        self.batches = [OpenBatch(**b) for b in raw.get("batches", [])]
        # A review that was running when the program stopped goes back in line.
        for item in self.items.values():
            if item.status == WORKING:
                item.status = PENDING

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        data = {
            "items": {k: asdict(v) for k, v in self.items.items()},
            "batches": [asdict(b) for b in self.batches],
        }
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def set(self, item: Item, status: str, note: str = "") -> None:
        item.status = status
        if note or status in (DONE, PENDING):
            item.note = note
        item.updated = time.strftime("%Y-%m-%d %H:%M:%S")
        self.save()

    def reserved(self) -> float:
        return sum(b.reserved_usd for b in self.batches)


class RunLock:
    """Stops two copies of the bot from reviewing at the same time."""

    STALE_SECONDS = 12 * 3600

    def __init__(self, path: Path):
        self.path = path
        self.held = False

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and time.time() - self.path.stat().st_mtime > self.STALE_SECONDS:
            self.path.unlink(missing_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        self.held = True
        return True

    def release(self) -> None:
        if self.held:
            self.path.unlink(missing_ok=True)
            self.held = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
