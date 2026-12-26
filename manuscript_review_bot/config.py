"""Settings, read from config.toml in the bot's data folder."""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MODEL = "claude-opus-5-5"

# US dollars per million tokens: (input, output). Edit in config.toml under
# [prices] if Anthropic changes them. A model not listed here is charged at
# the highest listed price so the caps stay safe.
DEFAULT_PRICES: dict[str, tuple[float, float]] = {
    "claude-fable-5-2": (8.00, 40.00),
    "claude-fable-5-1": (10.00, 50.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
# A prompt over this many tokens is billed at every price above times this factor.
# (platform.claude.com, "Pricing", read 2026-12-24)
LONG_PROMPT = {"claude-haiku-5-5": (100_000, 5)}
# Which model may answer when the requested one declines. Named here, not left to the API's "default",
# because the most a review can cost is only known when every model that might run is known.
FALLBACK_FOR = {
    "claude-fable-5-2": "claude-opus-5",
    "claude-fable-5-1": "claude-opus-5",
    "claude-opus-5-5": "claude-opus-5",
    "claude-opus-5": "claude-opus-4-8",
    "claude-sonnet-5-5": "claude-sonnet-5",
}


def data_dir() -> Path:
    """Where config.toml, the queue, the usage log and the run log live."""
    override = os.environ.get("MRB_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "ManuscriptReviewBot"
    return Path.home() / ".manuscript-review-bot"


@dataclass
class Config:
    watch_folders: list[Path] = field(default_factory=list)
    output_dir: Path | None = None
    recursive: bool = True
    only_full_manuscripts: bool = True
    latest_version_only: bool = True
    min_age_minutes: int = 30
    model: str = DEFAULT_MODEL
    effort: str = "high"
    max_output_tokens: int = 64000
    use_fallbacks: bool = True
    use_batch: bool = False
    monthly_cap_usd: float = 150.0
    per_run_cap_usd: float = 25.0
    max_reviews_per_run: int = 10
    max_attempts: int = 3
    reviewer_name: str = "Claude"
    protected_versions_file: Path | None = None
    prompt_file: Path | None = None
    extra_instructions: str = ""
    prices: dict[str, tuple[float, float]] = field(
        default_factory=lambda: dict(DEFAULT_PRICES)
    )

    def fallback_model(self) -> str | None:
        return FALLBACK_FOR.get(self.model) if self.use_fallbacks else None

    def price_for(self, model: str) -> tuple[float, float]:
        if model in self.prices:
            return self.prices[model]
        # Snapshot-style names (e.g. a dated id) map to their base model.
        for name, price in self.prices.items():
            if model.startswith(name):
                return price
        return max(self.prices.values(), key=lambda p: p[0] + p[1])


class ConfigError(Exception):
    pass


EFFORTS = {"low", "medium", "high", "xhigh", "max"}


def load_config(path: Path | None = None) -> Config:
    path = path or data_dir() / "config.toml"
    if not path.exists():
        raise ConfigError(
            f"No settings file at {path}. Run 'py -m manuscript_review_bot init' first."
        )
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except ValueError as e:
        raise ConfigError(f"The settings file {path} can't be read: {e}. "
                          "Put Windows paths in single quotes, like 'C:\\Books'.") from e

    paths = [*raw.get("watch_folders", []), *(raw.get(k, "") for k in ("output_dir", "prompt_file", "protected_versions_file"))]
    if odd := [p for p in paths if any(ord(c) < 32 for c in str(p))]:  # "D:\\new" in double quotes holds a line break
        raise ConfigError(f"The settings file {path} has a path that can't be right: {odd[0]!r}. "
                          "Put Windows paths in single quotes, like 'C:\\Books'.")

    cfg = Config()
    cfg.watch_folders = [Path(p).expanduser() for p in raw.get("watch_folders", [])]
    out = raw.get("output_dir", "")
    cfg.output_dir = Path(out).expanduser() if out else None
    for key in (
        "recursive",
        "only_full_manuscripts",
        "latest_version_only",
        "use_fallbacks",
        "use_batch",
    ):
        if key in raw:
            setattr(cfg, key, bool(raw[key]))
    for key in ("min_age_minutes", "max_output_tokens", "max_reviews_per_run", "max_attempts"):
        if key in raw:
            setattr(cfg, key, int(raw[key]))
    for key in ("monthly_cap_usd", "per_run_cap_usd"):
        if key in raw:
            setattr(cfg, key, float(raw[key]))
    for key in ("model", "effort", "reviewer_name", "extra_instructions"):
        if key in raw:
            setattr(cfg, key, str(raw[key]))
    pf = raw.get("prompt_file", "")
    cfg.prompt_file = Path(pf).expanduser() if pf else None
    protected = raw.get("protected_versions_file", "")
    cfg.protected_versions_file = Path(protected).expanduser() if protected else None
    for model, pair in (raw.get("prices") or {}).items():
        cfg.prices[model] = (float(pair[0]), float(pair[1]))

    if cfg.effort not in EFFORTS:
        raise ConfigError(f"effort must be one of {sorted(EFFORTS)}, not {cfg.effort!r}")
    if cfg.monthly_cap_usd <= 0 or cfg.per_run_cap_usd <= 0:
        raise ConfigError("monthly_cap_usd and per_run_cap_usd must be above zero")
    if not 1024 <= cfg.max_output_tokens <= 128000:
        raise ConfigError("max_output_tokens must be between 1024 and 128000")
    return cfg
