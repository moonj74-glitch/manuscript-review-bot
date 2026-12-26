"""Command line: init, run, watch, status, usage, smoke."""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import time
from importlib import resources
from pathlib import Path

from . import __version__, api
from .config import ConfigError, data_dir, load_config
from .ledger import Ledger, month_key
from .runner import Runner, make_client, scan
from .state import State

log = logging.getLogger("mrb")


def setup_logging(home: Path, verbose: bool = False) -> None:
    home.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(home / "run.log", encoding="utf-8")]
    if sys.stderr is not None:  # pythonw.exe has no console at all
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)


def cmd_init(args, home: Path) -> int:
    target = home / "config.toml"
    if target.exists() and not args.overwrite:
        print(f"Settings file already exists: {target}")
        return 0
    home.mkdir(parents=True, exist_ok=True)
    example = resources.files("manuscript_review_bot").joinpath("config.example.toml")
    with resources.as_file(example) as src:
        shutil.copyfile(src, target)
    print(f"Created {target}")
    print("Open it in Notepad and fill in watch_folders, then run: py -m manuscript_review_bot run --dry-run")
    return 0


def _report(report, as_json: bool = False) -> int:
    for line in report.lines():
        if not as_json:
            print(line)
        log.info(line)
    if as_json:
        print(json.dumps(report.as_dict(), indent=2))
    return 0


def cmd_run(args, home: Path) -> int:
    cfg = load_config(Path(args.config) if args.config else None)
    if args.batch:
        cfg.use_batch = True
    runner = Runner(cfg, home)
    report = runner.run(dry_run=args.dry_run, limit=args.limit, force=args.force,
                        only_file=Path(args.file) if args.file else None)
    return _report(report, args.json)


def cmd_watch(args, home: Path) -> int:
    cfg = load_config(Path(args.config) if args.config else None)
    print(f"Watching every {args.every} minutes. Press Ctrl+C to stop.")
    try:
        while True:
            _report(Runner(cfg, home).run())
            time.sleep(max(1, args.every) * 60)
    except KeyboardInterrupt:
        return 0


def cmd_status(args, home: Path) -> int:
    cfg = load_config(Path(args.config) if args.config else None)
    state = State(home / "state.json")
    ledger = Ledger(home / "usage.jsonl")
    spent = ledger.spent()
    held = state.reserved()
    unreadable = ledger.unreadable_lines()
    counts: dict[str, int] = {}
    for item in state.items.values():
        counts[item.status] = counts.get(item.status, 0) + 1
    ready = scan(cfg)
    if args.json:
        print(json.dumps({
            "month": month_key(),
            "spent_usd": round(spent, 6),
            "reserved_usd": round(held, 6),
            "monthly_cap_usd": cfg.monthly_cap_usd,
            "unreadable_usage_lines": unreadable,
            "queue": counts,
            "items": [
                {"status": item.status, "file": Path(item.path).name, "note": item.note}
                for item in sorted(state.items.values(), key=lambda i: i.updated, reverse=True)[:20]
            ],
            "open_batches": [
                {"batch_id": b.batch_id, "reviews": len(b.custom_ids), "submitted": b.submitted}
                for b in state.batches
            ],
            "manuscripts_found": len(ready),
        }, indent=2))
        return 0
    print(f"Month {month_key()}: spent ${spent:.2f}, held for open batches ${held:.2f}, "
          f"cap ${cfg.monthly_cap_usd:.2f}")
    if unreadable:
        print(f"Lines that can't be read in {ledger.path}: {unreadable}. No review is sent until they are fixed.")
    print("Queue: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "empty"))
    for item in sorted(state.items.values(), key=lambda i: i.updated, reverse=True)[:20]:
        note = f"  ({item.note})" if item.note else ""
        print(f"  {item.status:8} {Path(item.path).name}{note}")
    for b in state.batches:
        print(f"Open batch {b.batch_id or '(not confirmed yet)'}: {len(b.custom_ids)} reviews, sent {b.submitted}")
    print(f"Manuscripts in the watch folders right now: {len(ready)}")
    return 0


def cmd_usage(args, home: Path) -> int:
    ledger = Ledger(home / "usage.jsonl")
    rows = ledger.by_month()
    if args.json:
        print(json.dumps({
            "months": [{"month": m, "calls": c, "usd": round(d, 6)} for m, (c, d) in sorted(rows.items())],
            "total_usd": round(sum(d for _, d in rows.values()), 6),
        }, indent=2))
        return 0
    if not rows:
        print("No paid calls logged yet.")
    for month, (count, dollars) in rows.items():
        print(f"{month}: {count} calls, ${dollars:.2f}")
    return 0


def cmd_smoke(args, home: Path) -> int:
    cfg = load_config(Path(args.config) if args.config else None)
    result = api.smoke_test(make_client(), cfg)
    entry = Ledger(home / "usage.jsonl").record(cfg, "(smoke test)", result.model, result.usage,
                                                mode="smoke", outcome=result.stop_reason)
    if args.json:
        print(json.dumps({"model": result.model, "answer": result.text.strip(), "usd": round(entry.cost_usd, 6)}))
        return 0
    print(f"Model {result.model} answered: {result.text.strip()!r} (cost ${entry.cost_usd:.4f})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="manuscript-review-bot",
                                description="Overnight full-manuscript reviews on the Claude API.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--config", help="use a settings file other than the default one")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="create the settings file")
    s.add_argument("--overwrite", action="store_true")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("run", help="one pass: review what is waiting, then exit")
    s.add_argument("--dry-run", action="store_true", help="show what would happen; no API calls, no files")
    s.add_argument("--limit", type=int, help="most reviews to start this run")
    s.add_argument("--force", action="store_true", help="review again even if a review exists")
    s.add_argument("--file", help="review this one manuscript now")
    s.add_argument("--batch", action="store_true", help="use the half-price Batches API this run")
    s.add_argument("--json", action="store_true", help="print machine-readable JSON for scripts and AI agents")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("watch", help="keep running, checking the folders every so often")
    s.add_argument("--every", type=int, default=60, help="minutes between checks (default 60)")
    s.set_defaults(func=cmd_watch)

    st = sub.add_parser("status", help="queue, open batches and this month's spending")
    st.add_argument("--json", action="store_true", help="print machine-readable JSON for scripts and AI agents")
    st.set_defaults(func=cmd_status)
    us = sub.add_parser("usage", help="spending by month")
    us.add_argument("--json", action="store_true", help="print machine-readable JSON for scripts and AI agents")
    us.set_defaults(func=cmd_usage)
    sm = sub.add_parser("smoke", help="one tiny paid call to check the API key")
    sm.add_argument("--json", action="store_true", help="print machine-readable JSON for scripts and AI agents")
    sm.set_defaults(func=cmd_smoke)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")  # an old Windows pipe cannot take every letter in a title
    home = data_dir()
    setup_logging(home, args.verbose)
    try:
        return args.func(args, home)
    except ConfigError as e:
        print(e)
        log.error("%s", e)
        return 2
