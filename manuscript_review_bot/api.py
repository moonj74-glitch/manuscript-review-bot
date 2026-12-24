"""Every call to the Claude API lives here, so tests can swap in a fake client."""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from .config import Config

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def system_prompt(cfg: Config) -> str:
    if cfg.prompt_file:
        text = Path(cfg.prompt_file).read_text(encoding="utf-8")
    else:
        text = resources.files("manuscript_review_bot.prompts").joinpath(
            "review_system.md").read_text(encoding="utf-8")
    if cfg.extra_instructions.strip():
        text += "\n\nAdditional instructions from Jason:\n" + cfg.extra_instructions.strip()
    return text


def build_params(cfg: Config, manuscript_name: str, manuscript_text: str) -> dict:
    """The request body for one review (shared by direct and batch mode)."""
    user = (
        f'<manuscript file="{manuscript_name}">\n{manuscript_text}\n</manuscript>\n\n'
        "Read the whole manuscript above, from the first page to the last, then write "
        "the full content review using the sections and rules in your instructions."
    )
    return {
        "model": cfg.model,
        "max_tokens": cfg.max_output_tokens,
        "system": system_prompt(cfg),
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": cfg.effort},
        "messages": [{"role": "user", "content": user}],
    }


@dataclass
class ReviewResult:
    text: str
    stop_reason: str
    model: str
    usage: dict = field(default_factory=dict)
    refusal_category: str = ""


def usage_dict(usage) -> dict:
    if usage is None:
        return {}
    keys = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    counts = lambda u: {k: int(getattr(u, k, 0) or 0) for k in keys}  # noqa: E731
    out = counts(usage)
    # The numbers above cover only the attempt that answered; iterations has every attempt.
    parts = [{"model": str(getattr(p, "model", "") or ""), **counts(p)} for p in getattr(usage, "iterations", None) or []]
    return {**out, "iterations": parts} if parts else out


def to_result(message, requested_model: str) -> ReviewResult:
    text = "".join(
        getattr(block, "text", "") for block in (message.content or [])
        if getattr(block, "type", "") == "text"
    )
    category = ""
    details = getattr(message, "stop_details", None)
    if details is not None:
        category = str(getattr(details, "category", "") or "")
    return ReviewResult(
        text=text,
        stop_reason=str(getattr(message, "stop_reason", "") or ""),
        model=str(getattr(message, "model", "") or requested_model),
        usage=usage_dict(getattr(message, "usage", None)),
        refusal_category=category,
    )


def count_input_tokens(client, params: dict) -> int:
    resp = client.messages.count_tokens(
        model=params["model"], system=params["system"], messages=params["messages"],
    )
    return int(resp.input_tokens)


def cost_nothing(e: Exception) -> bool:
    """Was the call surely turned away before any work was done?

    Too many requests, overloaded, a refused request or no connection at all cost nothing.
    A call that broke off partway, timed out or hit a server error may have been billed.
    """
    status = getattr(e, "status_code", None)
    if isinstance(status, int) and status >= 400:
        return status < 500 or status in (503, 529)
    if type(e).__name__ in ("AuthenticationError", "PermissionDeniedError"):
        return True
    return type(getattr(e, "__cause__", None)).__name__ in ("ConnectError", "ConnectTimeout")


def review_direct(client, cfg: Config, params: dict) -> ReviewResult:
    """One streamed review. Streaming keeps long answers from timing out."""
    if cfg.fallback_model():
        # If the model declines for a policy reason, the API retries on the
        # named fallback model inside the same call instead of stopping.
        stream = client.beta.messages.stream(
            **params, betas=[FALLBACK_BETA],
            fallbacks=[{"model": cfg.fallback_model(), "max_tokens": params["max_tokens"]}],
        )
    else:
        stream = client.messages.stream(**params)
    with stream as s:
        message = s.get_final_message()
    return to_result(message, params["model"])


def submit_batch(client, requests: list[tuple[str, dict]]) -> str:
    batch = client.messages.batches.create(
        requests=[{"custom_id": cid, "params": params} for cid, params in requests]
    )
    return batch.id


def batches_since(client, since: float, size: int) -> list[str]:
    """Ids of batches with this many requests made at or after this time (seconds since 1970)."""
    found = []
    for batch in client.messages.batches.list(limit=100):  # newest first
        if batch.created_at.timestamp() < since:
            break
        counts = batch.request_counts
        if size == sum(getattr(counts, k, 0) or 0 for k in ("processing", "succeeded", "errored", "canceled", "expired")):
            found.append(batch.id)
    return found


def batch_ended(client, batch_id: str) -> bool:
    return client.messages.batches.retrieve(batch_id).processing_status == "ended"


def batch_results(client, batch_id: str, requested_model: str):
    """Yields (custom_id, ReviewResult or None, problem text)."""
    for entry in client.messages.batches.results(batch_id):
        kind = entry.result.type
        if kind == "succeeded":
            yield entry.custom_id, to_result(entry.result.message, requested_model), ""
        elif kind == "errored":
            err = getattr(getattr(entry.result, "error", None), "error", None)
            yield entry.custom_id, None, f"errored: {getattr(err, 'type', '')} {getattr(err, 'message', '')}".strip()
        else:
            yield entry.custom_id, None, kind


def smoke_test(client, cfg: Config) -> ReviewResult:
    """A tiny paid call (a few cents at most) to prove the key and model work."""
    message = client.messages.create(
        model=cfg.model, max_tokens=256, output_config={"effort": "low"},
        messages=[{"role": "user", "content": "Reply with the single word OK."}],
    )
    return to_result(message, cfg.model)
