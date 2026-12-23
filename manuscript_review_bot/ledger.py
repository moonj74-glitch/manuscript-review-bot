"""Spending: the usage log, cost math and the monthly and per-run caps."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import Config

BATCH_DISCOUNT = 0.5        # the Message Batches API bills half price
CACHE_WRITE_FACTOR = 1.25   # 5-minute cache write, relative to input price
CACHE_READ_FACTOR = 0.10


def month_key(when: datetime | None = None) -> str:
    return (when or datetime.now()).strftime("%Y-%m")


def cost_of(cfg: Config, model: str, usage: dict, batch: bool = False) -> float:
    price_in, price_out = cfg.price_for(model)
    tokens_in = (
        usage.get("input_tokens", 0)
        + CACHE_WRITE_FACTOR * usage.get("cache_creation_input_tokens", 0)
        + CACHE_READ_FACTOR * usage.get("cache_read_input_tokens", 0)
    )
    dollars = (tokens_in * price_in + usage.get("output_tokens", 0) * price_out) / 1_000_000
    return dollars * (BATCH_DISCOUNT if batch else 1.0)


def worst_case_cost(cfg: Config, input_tokens: int, batch: bool = False) -> float:
    """The most one review could cost: its input plus a full-length answer."""
    usage = {"input_tokens": input_tokens, "output_tokens": cfg.max_output_tokens}
    return cost_of(cfg, cfg.model, usage, batch=batch)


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


class Ledger:
    """Append-only JSON-lines log of every billed call."""

    def __init__(self, path: Path):
        self.path = path

    def record(self, cfg: Config, manuscript: str, model: str, usage: dict,
               mode: str, outcome: str, batch: bool = False) -> UsageEntry:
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
            cost_usd=round(cost_of(cfg, model, usage, batch=batch), 6),
            outcome=outcome,
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry.__dict__) + "\n")
        return entry

    def record_unknown(self, manuscript: str, model: str, cost_usd: float, why: str) -> UsageEntry:
        """A call whose real cost never came back: log the most it could have cost."""
        now = datetime.now()
        entry = UsageEntry(
            when=now.isoformat(timespec="seconds"), month=month_key(now), manuscript=manuscript,
            model=model, mode="direct", input_tokens=0, output_tokens=0,
            cache_creation_input_tokens=0, cache_read_input_tokens=0,
            cost_usd=round(float(cost_usd), 6),
            outcome=f"cost unknown ({why}); the most it could be is counted",
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry.__dict__) + "\n")
        return entry

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return out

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
