"""The resumable queue, saved as JSON so a crash or reboot loses nothing."""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

PENDING, WORKING, BATCHED, DONE, INCOMPLETE, FAILED, SKIPPED = (
    "pending", "working", "batched", "done", "incomplete", "failed", "skipped",
)
CUT_OFF_REASON = "cut off at the length limit"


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
    # Paid answers by id: "counted" (in cost_usd) or "settled" (delivered too, but its receipt could not be removed).
    answers: dict[str, str] = field(default_factory=dict)
    mtime_ns: int | None = None  # not used any more; queue files of earlier versions have it


@dataclass
class OpenBatch:
    batch_id: str  # "" from just before it is sent until the API's answer is saved
    reserved_usd: float
    custom_ids: dict[str, str] = field(default_factory=dict)  # custom_id -> path
    submitted: str = ""
    sent_at: float = 0.0
    hashes: dict[str, str] = field(default_factory=dict)  # custom_id -> submitted content
    holds: dict[str, float] = field(default_factory=dict)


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
        # Only the batch explicitly named by an old queue item can claim its hash.
        for batch in self.batches:
            for cid, path in batch.custom_ids.items():
                item = self.items.get(path)
                if item and batch.batch_id and item.note == f"in batch {batch.batch_id}":
                    batch.hashes.setdefault(cid, item.sha256)
        # A review that was running when the program stopped goes back in line.
        for item in self.items.values():
            if item.status == WORKING:
                item.status = PENDING
            elif item.status == DONE and item.note == CUT_OFF_REASON:
                item.status = INCOMPLETE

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
    """Stops two copies of the bot from reviewing at the same time. Windows holds the lock, not the
    file's existence, so a crash or a reboot lets go of it at once."""

    def __init__(self, path: Path):
        self.path = path
        self.held = None  # the open file while this copy has the lock

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "ab")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self.held = handle
        return True

    def release(self) -> None:
        if self.held:
            if os.name == "nt":
                import msvcrt
                self.held.seek(0)
                msvcrt.locking(self.held.fileno(), msvcrt.LK_UNLCK, 1)
            self.held.close()  # the empty file stays; removing it could take it from the next copy
            self.held = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
