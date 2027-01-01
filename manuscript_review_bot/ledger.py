"""Spending: the usage log, cost math and the monthly and per-run caps."""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import LONG_PROMPT, Config

BATCH_DISCOUNT = 0.5        # the Message Batches API bills half price
CACHE_WRITE_FACTOR = 1.25   # 5-minute cache write, relative to input price
CACHE_READ_FACTOR = 0.10


def month_key(when: datetime | None = None) -> str:
    return (when or datetime.now()).strftime("%Y-%m")


def cost_of(cfg: Config, model: str, usage: dict, batch: bool = False) -> float:
    """Counts every attempt: when a second model answered, the first one may have been billed too."""
    dollars = 0.0
    for part in usage.get("iterations") or [usage]:
        name = part.get("model") or model
        price_in, price_out = cfg.price_for(name)
        fresh, written, read = (part.get(k, 0) for k in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        cost = ((fresh + CACHE_WRITE_FACTOR * written + CACHE_READ_FACTOR * read) * price_in
                + part.get("output_tokens", 0) * price_out) / 1_000_000
        for base, (limit, factor) in LONG_PROMPT.items():
            if name.startswith(base) and fresh + written + read > limit:
                cost *= factor
        dollars += cost
    return dollars * (BATCH_DISCOUNT if batch else 1.0)


def worst_case_cost(cfg: Config, input_tokens: int, batch: bool = False) -> float:
    """The most one review could cost: its input plus a full-length answer, from every model that may run.
    A batch never falls back to a second model."""
    usage = {"input_tokens": input_tokens, "output_tokens": cfg.max_output_tokens}
    models = [cfg.model] + ([cfg.fallback_model()] if cfg.fallback_model() and not batch else [])
    return sum(cost_of(cfg, m, usage, batch=batch) for m in models)


@dataclass
class UsageEntry:
    when: str
    month: str
    manuscript: str
    model: str
    mode: str
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    cost_usd: float
    outcome: str
    answer_id: str = ""


class Ledger:
    """Append-only JSON-lines log of every billed call."""

    def __init__(self, path: Path):
        self.path = path

    def record(self, cfg: Config, manuscript: str, model: str, usage: dict,
               mode: str, outcome: str, batch: bool = False, answer_id: str = "") -> UsageEntry:
        now = datetime.now()
        entry = UsageEntry(
            when=now.isoformat(timespec="seconds"),
            month=month_key(now),
            manuscript=manuscript,
            model=model,
            mode=mode,
            input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
            cache_creation_input_tokens=int(usage.get("cache_creation_input_tokens", 0)),
            cache_read_input_tokens=int(usage.get("cache_read_input_tokens", 0)),
            cost_usd=cost_of(cfg, model, usage, batch=batch),
            outcome=outcome,
            answer_id=answer_id,
        )
        return self._append(entry)

    def record_unknown(self, manuscript: str, model: str, cost_usd: float, why: str,
                       answer_id: str = "", mode: str = "direct") -> UsageEntry:
        """A call whose real cost never came back: log the most it could have cost."""
        now = datetime.now()
        entry = UsageEntry(
            when=now.isoformat(timespec="seconds"), month=month_key(now), manuscript=manuscript,
            model=model, mode=mode, input_tokens=0, output_tokens=0, answer_id=answer_id,
            cache_creation_input_tokens=0, cache_read_input_tokens=0,
            cost_usd=float(cost_usd),
            outcome=f"cost unknown ({why}); the most it could be is counted",
        )
        return self._append(entry)

    def _append(self, entry: UsageEntry) -> UsageEntry:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry.__dict__) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return entry

    def _read(self) -> tuple[list[dict], list[int]]:
        """The entries, and the numbers of the lines that can't be counted."""
        out, bad = [], []
        if self.path.exists():
            with open(self.path, encoding="utf-8", errors="replace") as f:
                for number, line in enumerate(f, 1):
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                        ok = (isinstance(row["month"], str) and not isinstance(row["cost_usd"], bool)
                              and 0 <= row["cost_usd"] < math.inf)
                    except (ValueError, KeyError, TypeError):
                        ok = False
                    if ok:
                        out.append(row)
                    else:
                        bad.append(number)
        return out, bad

    def entries(self) -> list[dict]:
        return self._read()[0]

    def unreadable_lines(self) -> list[int]:
        """Lines whose cost can't be counted. While there are any, the caps can't be trusted."""
        return self._read()[1]

    def spent(self, month: str | None = None) -> float:
        month = month or month_key()
        return sum(e.get("cost_usd", 0.0) for e in self.entries() if e.get("month") == month)

    def by_month(self) -> dict[str, tuple[int, float]]:
        totals: dict[str, tuple[int, float]] = {}
        for e in self.entries():
            count, dollars = totals.get(e.get("month", "?"), (0, 0.0))
            totals[e.get("month", "?")] = (count + 1, dollars + e.get("cost_usd", 0.0))
        return dict(sorted(totals.items()))


class Budget:
    """Tracks the caps during one run.

    Before each review the bot reserves its worst-case cost. A review only
    starts when that reservation still fits under both caps, so neither cap
    can be passed even if a review runs to its full length.
    """

    def __init__(self, cfg: Config, spent_this_month: float, reserved_elsewhere: float = 0.0):
        self.cfg = cfg
        self.month_used = spent_this_month + reserved_elsewhere
        self.run_used = 0.0

    def fits(self, worst_case: float) -> tuple[bool, str]:
        if self.month_used + worst_case > self.cfg.monthly_cap_usd:
            return False, (
                f"monthly cap: ${self.month_used:.2f} used or held of "
                f"${self.cfg.monthly_cap_usd:.2f}, next review could cost up to ${worst_case:.2f}"
            )
        if self.run_used + worst_case > self.cfg.per_run_cap_usd:
            return False, (
                f"per-run cap: ${self.run_used:.2f} used this run of "
                f"${self.cfg.per_run_cap_usd:.2f}, next review could cost up to ${worst_case:.2f}"
            )
        return True, ""

    def charge(self, dollars: float) -> None:
        self.month_used += dollars
        self.run_used += dollars
