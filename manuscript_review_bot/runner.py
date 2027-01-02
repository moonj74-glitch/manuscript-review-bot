"""One pass of the bot: collect finished batches, find manuscripts, review them."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import anthropic

from . import api
from .config import Config, ConfigError
from .extract import extract_text, rough_token_estimate, word_count
from .ledger import Budget, Ledger, cost_of, worst_case_cost
from .naming import parse_name, review_filename, review_prefix
from .state import (BATCHED, CUT_OFF_REASON, DONE, FAILED, INCOMPLETE, PENDING,
                    SKIPPED, WORKING, Item, OpenBatch, RunLock, State)
from .writer import build_review_docx, tidy, write_review_markdown

log = logging.getLogger("mrb")

CUT_OFF_NOTE = ("Note: this review reached the output length limit and stops early. "
                "Raise max_output_tokens in config.toml and run it again with --force "
                "to get the full review.")

NOT_SAVED = "paid for, but neither the Word file nor the text copy could be saved"
MIDWAY = "changed while its review was being made; for a review of the new text, ask for this one file with --file and --force"


class ReceiptError(Exception):
    """An uncertain payment record must block new spending."""


@dataclass
class RunReport:
    written: list[str] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    planned: list[str] = field(default_factory=list)
    batched: list[str] = field(default_factory=list)
    stopped_because: str = ""
    spent_usd: float = 0.0
    reviews: list[dict] = field(default_factory=list)  # one entry per review written, for --json
    recovered: list[str] = field(default_factory=list)  # paid earlier, delivered now without a new charge

    def as_dict(self) -> dict:
        return {
            "reviews": self.reviews, "batched": self.batched, "planned": self.planned,
            "failed": self.failed, "skipped": self.skipped, "recovered": self.recovered,
            "incomplete": self.incomplete,
            "stopped_because": self.stopped_because, "spent_usd": round(self.spent_usd, 6),
        }

    def lines(self) -> list[str]:
        out = []
        for label, items in (("Reviews written", self.written),
                             ("Incomplete reviews", self.incomplete),
                             ("Already paid for, delivered now (no new charge)", self.recovered),
                             ("Sent as a batch", self.batched),
                             ("Would review (dry run)", self.planned), ("Failed", self.failed),
                             ("Skipped", self.skipped)):
            if items:
                out.append(f"{label}:")
                out += [f"  {i}" for i in items]
        if self.stopped_because:
            out.append(f"Stopped early: {self.stopped_because}")
        out.append(f"Spent this run: ${self.spent_usd:.2f}")
        return out


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def protected_versions(cfg: Config) -> tuple[set[tuple[str, int]], set[str]]:
    """Load the explicitly protected backlog; fail closed if it is unavailable."""
    if cfg.protected_versions_file is None:
        return set(), set()
    try:
        data = json.loads(cfg.protected_versions_file.read_text(encoding="utf-8"))
        if data.get("format") != 1 or not isinstance(data.get("items"), list) or not data["items"]:
            raise ValueError("expected a nonempty version 1 protection list")
        versions, hashes = set(), set()
        for entry in data["items"]:
            code, version, digest = entry["code"], entry["version"], entry["sha256"]
            if not isinstance(code, str) or not code.strip() or not isinstance(version, int) or version < 0:
                raise ValueError("invalid manuscript version")
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                raise ValueError("invalid manuscript hash")
            versions.add((code.casefold(), version))
            hashes.add(digest)
        return versions, hashes
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigError(f"Cannot read protected manuscript list {cfg.protected_versions_file}; stopped safely: {exc}") from exc


def output_folder(cfg: Config, manuscript: Path) -> Path:
    return cfg.output_dir or manuscript.parent


def existing_review(cfg: Config, manuscript: Path) -> Path | None:
    folder = output_folder(cfg, manuscript)
    if not folder.exists():
        return None
    prefix = review_prefix(manuscript, cfg.reviewer_name).lower()
    for f in folder.glob("*.docx"):
        if f.name.lower().startswith(prefix):
            return f
    return None


def free_review_path(cfg: Config, manuscript: Path, *, folder: Path | None = None,
                     markdown_folder: Path | None = None) -> Path:
    """The review's file name. A rerun gets 'Round 2', 'Round 3' instead of
    replacing the earlier review."""
    if folder is None:
        folder = output_folder(cfg, manuscript)
    name = review_filename(manuscript, cfg.reviewer_name)
    path = folder / name
    round_no = 2
    def occupied(candidate: Path) -> bool:
        if candidate.is_symlink() or candidate.exists():
            return True
        if markdown_folder is None:
            return False
        markdown = markdown_folder / f"{candidate.stem}.md"
        return markdown.is_symlink() or markdown.exists()

    while occupied(path):
        path = folder / f"{review_prefix(manuscript, cfg.reviewer_name)} - Round {round_no}.docx"
        round_no += 1
    return path


def _listed(cfg: Config, folder: Path):
    return folder.glob("**/*.docx" if cfg.recursive else "*.docx")


def scan_name(cfg: Config, file: Path) -> Path:
    """The file under the exact name the nightly scan gives it, so it is one manuscript in the queue, however it was typed."""
    for folder in cfg.watch_folders:
        for path in _listed(cfg, folder):
            try:
                if path.name.casefold() == file.name.casefold() and path.samefile(file):
                    return path
            except OSError:
                continue  # another file of that name that can't be opened is not this one
    full = file.absolute()  # the folder without "..", so it is one entry; the name as it is (Windows would cut a last dot)
    return Path(os.path.normpath(full.parent)) / full.name


def _file_identity(path: Path, st: os.stat_result) -> tuple:
    """Which physical file this is: the volume and file number (NTFS file index on Windows),
    or, where the disk gives no file number, the fully resolved path."""
    if st.st_ino:
        return ("file", st.st_dev, st.st_ino)
    return ("path", os.path.normcase(str(path.resolve())))


def scan(cfg: Config, now: float | None = None) -> list[Path]:
    """Manuscripts in the watch folders that are ready for review."""
    now = now or time.time()
    found: list[Path] = []
    young: set[Path] = set()
    changed: dict[Path, float] = {}  # looked up once: Word may replace a file while the scan runs
    seen: set = set()  # one physical file is one manuscript, however many folders or spellings reach it
    for folder in cfg.watch_folders:
        if not folder.exists():
            log.warning("Watch folder not found: %s", folder)
            continue
        for path in _listed(cfg, folder):
            name = path.name
            if name.startswith("~$") or name.startswith(".") or ".partial." in name:
                continue
            parsed = parse_name(path)
            if parsed.is_other_type:
                continue
            if cfg.only_full_manuscripts and not parsed.is_manuscript:
                continue
            try:
                st = path.stat()
                identity = _file_identity(path, st)
            except OSError:
                continue
            if identity in seen:  # the same file through another watch folder or spelling
                continue
            seen.add(identity)
            changed[path] = st.st_mtime
            found.append(path)
            if (now - changed[path]) / 60 < cfg.min_age_minutes:
                young.add(path)

    if cfg.latest_version_only:
        newest: dict[tuple[str, str], Path] = {}
        for path in found:
            key = (str(path.parent).lower(), parse_name(path).code.lower())
            best = newest.get(key)
            if best is None or _rank(path, changed) > _rank(best, changed):
                newest[key] = path
        found = list(newest.values())

    # After the newest is chosen: an older version is not reviewed while a newer one is still being saved.
    for path in [p for p in found if p in young]:
        log.info("Waiting, changed in the last %d minutes: %s", cfg.min_age_minutes, path)
        found.remove(path)

    return sorted(found, key=changed.get, reverse=True)


def _rank(path: Path, changed: dict[Path, float]) -> tuple[int, float]:
    return (parse_name(path).version, changed[path])


# The bot reads its own variable, not ANTHROPIC_API_KEY. A system-wide
# ANTHROPIC_API_KEY would make Claude Code on the same PC bill the API
# credits instead of the Claude plan.
KEY_ENV = "BACKGROUND_ANTHROPIC_API_KEY"


def make_client() -> anthropic.Anthropic:
    key = os.environ.get(KEY_ENV, "").strip()
    if not key:
        raise ConfigError(f"{KEY_ENV} is not set. Set it with: setx {KEY_ENV} \"sk-ant-...\" "
                          "then sign out of Windows and back in.")
    # No retries inside the library: a retried call can be billed twice and never logged.
    # A busy or failed call waits for the next run instead.
    return anthropic.Anthropic(api_key=key, max_retries=0)


class Runner:
    def __init__(self, cfg: Config, home: Path, client_factory=make_client):
        self.cfg = cfg
        self.home = home
        self.state = State(home / "state.json")
        self.ledger = Ledger(home / "usage.jsonl")
        self._moved: dict[tuple[str, str], Path] = {}
        self.client_factory = client_factory
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = self.client_factory()
        return self._client

    # ---------------------------------------------------------------- queue
    def queue(self, candidates: list[Path], force: bool, report: RunReport, override_protected: bool = False) -> list[Item]:
        pending: list[Item] = []
        versions, hashes = protected_versions(self.cfg)
        in_flight = {(path, batch.hashes.get(cid)) for batch in self.state.batches
                     for cid, path in batch.custom_ids.items()}
        out = {path for path, _ in in_flight}
        # One name with the same contents is one book, whatever date a copy carries: paid for once. --force asks again.
        owners = {}
        for i in self.state.items.values():
            if i.status not in (DONE, INCOMPLETE, BATCHED) and not i.answers and not i.review_path:
                continue
            owners[Path(i.path).name.casefold(), i.sha256] = i.path
        for path in candidates:
            key = str(path)
            try:
                digest = sha256(path)
            except OSError as e:  # locked, no permission, or only online: the others still get their review
                report.failed.append(f"{path.name}: could not read the file ({e})")
                continue
            parsed = parse_name(path)
            if not override_protected and ((parsed.code.casefold(), parsed.version) in versions or digest in hashes):
                report.skipped.append(f"{path.name} (protected existing version)")
                continue
            identity = (path.name.casefold(), digest)
            owner = owners.setdefault(identity, key)
            if identity in self._moved and not Path(owner).exists():
                owner = owners[identity] = key
            if not force and owner != key:
                report.skipped.append(f"{path} (same book as {owner})")
                continue
            item = self.state.items.get(key)
            changed = item is not None and item.sha256 != digest and item.status in (DONE, SKIPPED)
            midway = (item is None or item.sha256 != digest) and (key in out or self._held(item))
            if item is None or item.sha256 != digest:
                item = Item(path=key, sha256=digest)
                self.state.items[key] = item
            if (key, digest) in in_flight or (key, None) in in_flight:
                item.status = BATCHED
                continue
            if item.status == BATCHED:
                continue
            kept = self._receipt_for(item)
            if kept is not None and item.status in (DONE, INCOMPLETE):
                item.answers[self._answer_id(kept[1])] = "settled"  # delivered; only its receipt could not be removed
            elif kept is not None:
                # Paid for by an earlier run that could not finish recording it: deliver, don't resend.
                item.status = PENDING
                pending.append(item)
                continue
            if not force:
                if midway:
                    self.state.set(item, SKIPPED, MIDWAY)
                    report.skipped.append(f"{path.name} ({MIDWAY})")
                if self._held(item):
                    continue
                if item.status == INCOMPLETE:
                    continue  # A missing or moved review is not permission to pay again.
                done_file = existing_review(self.cfg, path)
                if done_file is not None:
                    if item.status not in (SKIPPED, DONE):
                        word = "changed since its review; give it a new version number, or ask for this one file with --file and --force" if changed else "review already exists"
                        self.state.set(item, SKIPPED, f"{word}: {done_file.name}")
                        report.skipped.append(f"{path.name} ({word})")
                    continue
                if item.status == DONE or (item.status == SKIPPED and item.review_path):  # older queue files call it skipped
                    continue
                if item.status == FAILED and item.attempts >= self.cfg.max_attempts:
                    continue
            item.status = PENDING
            pending.append(item)
        self.state.save()
        return pending

    @staticmethod
    def _held(item: Item | None) -> bool:
        """Edited after it was sent: one review was paid for, and only a person orders another."""
        return item is not None and item.status == SKIPPED and item.note == MIDWAY

    # ------------------------------------------------------------- results
    # ------------------------------------------------------- paid receipts
    # A review that has been paid for is written to the bot's own "paid" folder right after the
    # ledger line, before anything else can fail. Until the review is delivered and the queue
    # file says so, that receipt is how a restart knows not to pay again: the next run delivers
    # the kept text instead of sending the manuscript. A receipt belongs to one file and one
    # version (its path and its exact content), never to a title.
    def _receipt_path(self, item: Item) -> Path:
        tag = hashlib.sha1(item.path.encode()).hexdigest()[:12]
        return self.home / "paid" / f"{item.sha256}-{tag}.json"

    def _receipt_paths(self, item: Item) -> tuple[Path, Path]:
        # The home directory already accepted the reservation. No second folder required.
        primary = self._receipt_path(item)
        return primary, self.home / f"recovery-{primary.name}"

    # ------------------------------------------------- calls in progress
    # A direct review is noted before it is sent, with the most it could cost. If the
    # program stops during the call (a crash, a power cut) or the call breaks off, that
    # most is logged, so the monthly cap still sees money the API may have charged.

    @property
    def _call_path(self) -> Path:
        return self.home / "call-in-progress.json"

    def _note_call(self, item: Item, model: str, worst: float) -> None:
        note = {"path": item.path, "manuscript": Path(item.path).name, "model": model,
                "usd": worst, "started_at": datetime.now().isoformat(timespec="seconds")}
        if not self._write_receipt(self._call_path, note):
            # If publication failed, never overwrite an uncertain temporary hold.
            try:
                with self._call_path.with_suffix(".tmp").open("x", encoding="utf-8") as f:
                    json.dump(note, f)
                    f.flush()
                    os.fsync(f.fileno())
            except OSError as e:
                raise ReceiptError(f"Cannot reserve this review; nothing sent: {e}") from e

    def _clear_call(self) -> None:
        for path in (self._call_path, self._call_path.with_suffix(".tmp")):
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                log.warning("Could not remove %s: %s", path, e)

    def _count_call(self, why: str, held: tuple[str, str, float] | None = None) -> float:
        """Log the most the noted call could have cost, then forget it. Returns that amount.

        held is (manuscript, model, worst case) for a call this run is making right now. It is
        used when the note can't be read back, for instance because it could not be written in
        the first place (another program held the file), so a broken call is never logged as $0.
        """
        try:
            note = json.loads(self._call_path.read_text(encoding="utf-8"))
            usd = float(note["usd"])
        except FileNotFoundError:
            note = None
            if held is None:
                return 0.0
        except (OSError, ValueError, KeyError, TypeError) as e:
            note = None
            if held is None:
                log.error("Could not read %s (%s); leaving it for the next run", self._call_path, e)
                return 0.0
            log.error("Could not read %s (%s); counting the amount held for this call", self._call_path, e)
        if note is None:
            manuscript, model, usd = held
            self.ledger.record_unknown(manuscript, model, usd,
                                       why + "; the in-progress note was missing, so the amount held for it is used")
            log.warning("Counting $%.2f for %s: %s", usd, manuscript, why)
            self._clear_call()
            return usd
        self.ledger.record_unknown(note.get("manuscript", ""), note.get("model", ""), usd, why)
        log.warning("Counting $%.2f for %s: %s", usd, note.get("manuscript", "?"), why)
        self._clear_call()
        return usd

    def _settle_earlier_call(self) -> None:
        """A review an earlier run was in the middle of: count it, unless its answer was kept."""
        try:
            tmp = self._call_path.with_suffix(".tmp")
            if tmp.exists():
                if self._call_path.exists() or not tmp.is_file():
                    raise ReceiptError(f"Check the unfinished call record: {tmp}")
                os.replace(tmp, self._call_path)
            note = json.loads(self._call_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            raise ReceiptError(f"Cannot verify earlier call {self._call_path}: {e}") from e
        if (not isinstance(note, dict) or type(note.get("usd")) not in (int, float)
                or not math.isfinite(note["usd"]) or note["usd"] <= 0):
            raise ReceiptError(f"Invalid earlier call record: {self._call_path}")
        item = self.state.items.get(note.get("path", "")) if isinstance(note, dict) else None
        if item is not None and self._receipt_for(item, exact=True) is not None:
            self._clear_call()  # the kept answer is delivered and logged from its receipt
            return
        self._count_call("an earlier run stopped during this review")

    def _review_direct(self, item: Item, params: dict, worst: float, budget: Budget,
                       report: RunReport) -> api.ReviewResult:
        """Send one direct review. If it fails in a way the API may still have charged for,
        log the most it could have cost before passing the error on."""
        self._note_call(item, self.cfg.model, worst)
        try:
            return api.review_direct(self.client, self.cfg, params)
        except BaseException as e:
            if isinstance(e, Exception) and api.cost_nothing(e):
                self._clear_call()
            elif isinstance(e, Exception):
                counted = self._count_call(f"the call ended with {type(e).__name__}",
                                           held=(Path(item.path).name, self.cfg.model, worst))
                budget.charge(counted)
                report.spent_usd += counted
                item.cost_usd += counted
            # Anything else (Ctrl+C, the program being stopped) leaves the note for the next run.
            raise

    def _write_receipt(self, path: Path, data: dict) -> bool:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            return True
        except OSError as e:
            log.error("Could not save the paid-review receipt %s: %s", path, e)
            return False

    def _read_receipt(self, path: Path) -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not data.get("path") or not data.get("sha256"):
                raise ValueError("missing receipt identity")
            return data
        except (FileNotFoundError, NotADirectoryError):
            raise
        except (OSError, ValueError) as e:
            raise ReceiptError(f"Cannot verify paid receipt {path}: {e}") from e

    def _receipt_for(self, item: Item, *, exact: bool = False) -> tuple[Path, dict] | None:
        for path in reversed(self._receipt_paths(item)):
            try:
                data = self._read_receipt(path)
                if data["path"] != item.path:
                    raise ReceiptError(f"Paid receipt identity mismatch: {path}")
                break
            except (FileNotFoundError, NotADirectoryError):
                continue
        else:
            # A different path's answer may be delivered, but must never
            # discharge a separate pending call or batch reservation.
            if exact:
                return None
            path = self._moved.get((Path(item.path).name.casefold(), item.sha256))
            if path is None or not path.exists():
                return None
            data = self._read_receipt(path)
            original = Path(data["path"])
            if original.exists() or original.name.casefold() != Path(item.path).name.casefold():
                raise ReceiptError(f"Cannot verify moved manuscript for {path}")
        if data["sha256"] != item.sha256:
            raise ReceiptError(f"Paid receipt identity mismatch: {path}")
        if item.answers.get(self._answer_id(data)) == "settled":
            return None
        return path, data

    @staticmethod
    def _answer_id(data: dict) -> str:
        return data.get("id") or data.get("answered_at") or ""  # receipts of earlier versions have no id

    def _settle(self, receipt: Path, item: Item, data: dict) -> None:
        """The queue file now records the outcome, so the receipt is no longer needed."""
        try:
            receipt.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            log.warning("Could not remove the settled receipt %s: %s", receipt, e)
            item.answers[self._answer_id(data)] = "settled"
            self.state.save()

    def _record_paid(self, name: str, data: dict) -> float:
        """Write the ledger line for a paid answer and note it in the receipt data."""
        batch = bool(data.get("batch"))
        usage = data.get("usage") or {}
        mode = "batch" if batch else "direct"
        model, answer_id = data.get("model", ""), data.get("id", "")
        if any(part.get("input_tokens", 0) <= 0 or part.get("output_tokens", 0) <= 0
               for part in usage.get("iterations") or [usage]):
            hold = data.get("hold_usd")
            if not hold:
                raise ReceiptError(f"Missing usage and reserve for {name}; reconcile before spending")
            amount = max(hold, cost_of(self.cfg, model, usage, batch=batch))
            entry = self.ledger.record_unknown(name, model, amount, "missing usage", answer_id, mode)
        else:
            entry = self.ledger.record(self.cfg, name, model, usage, mode=mode,
                                       outcome=data.get("stop_reason") or "unknown", batch=batch,
                                       answer_id=answer_id)
        data.update(paid_at=entry.when, cost_usd=entry.cost_usd, ledger_recorded=True)
        return entry.cost_usd

    def _logged_cost(self, name: str, data: dict) -> float | None:
        """Reuse the original charge, including an unknown-cost reserve."""
        usage = data.get("usage", {}) or {}
        since = data.get("answered_at") or ""
        for row in self.ledger.entries():
            if row.get("answer_id") or data.get("id"):
                if row.get("answer_id") == data.get("id"):
                    return row["cost_usd"]
                continue
            if (row.get("mode") == ("batch" if data.get("batch") else "direct")
                    and row.get("manuscript") == name and row.get("model") == data.get("model", "")
                    and str(row.get("when", "")) >= since
                    and int(row.get("input_tokens", -1)) == int(usage.get("input_tokens", 0))
                    and int(row.get("output_tokens", -1)) == int(usage.get("output_tokens", 0))):
                return row["cost_usd"]
        return None

    def _reconcile_receipts(self) -> None:
        # Do not depend on a manuscript still being selected, present, or unchanged.
        self._moved.clear()
        try:
            paths = [p for p in self.home.iterdir() if p.name.startswith("recovery-")]
            try:
                paths.extend((self.home / "paid").iterdir())
            except (FileNotFoundError, NotADirectoryError):
                pass
        except OSError as e:
            raise ReceiptError(f"Cannot verify paid receipts: {e}") from e
        # A power cut can leave a complete, fsynced answer just before rename.
        for tmp in paths.copy():
            if tmp.suffix != ".tmp" or tmp.is_dir():
                continue
            data = self._read_receipt(tmp)
            item = Item(path=data["path"], sha256=data["sha256"])
            dest = tmp.with_suffix(".json")
            choices = self._receipt_paths(item)
            if dest not in choices or not data.get("id") or "text" not in data:
                raise ReceiptError(f"Check unfinished paid receipt: {tmp}")
            try:
                published = next((p for p in choices if p.exists()), None)
                if published is None:
                    os.replace(tmp, dest)
                    paths.append(dest)
                else:
                    saved = self._read_receipt(published)
                    if any(saved.get(k) != data[k] for k in ("id", "text", "path", "sha256")):
                        raise ReceiptError(f"Conflicting paid receipts: {tmp} and {published}")
                    tmp.unlink()  # the identical answer is already durable
            except OSError as exc:
                raise ReceiptError(f"Cannot recover {tmp}: {exc}") from exc
        for path in paths:
            if path.suffix != ".json":
                continue
            data = self._read_receipt(path)
            if not data.get("ledger_recorded", True):
                self._log_kept(path, data)
            original = Path(data["path"])
            old = self.state.items.get(data["path"])
            if not original.exists() and not (old and old.answers.get(self._answer_id(data)) == "settled"):
                self._moved[original.name.casefold(), data["sha256"]] = path

    def _log_kept(self, receipt: Path, data: dict) -> None:
        name = Path(data["path"]).name
        recorded = self._logged_cost(name, data)
        if recorded is None:
            self._record_paid(name, data)
        else:
            data.update(ledger_recorded=True, cost_usd=recorded)
        self._write_receipt(receipt, data)

    def _recover(self, item: Item, report: RunReport) -> None:
        """Deliver a review that an earlier run paid for but could not finish recording."""
        receipt, data = self._receipt_for(item)
        result = api.ReviewResult(text=data.get("text", ""), stop_reason=data.get("stop_reason", ""),
                                  model=data.get("model", ""), usage=data.get("usage", {}),
                                  refusal_category=data.get("refusal_category", ""))
        log.info("Delivering %s from the review already paid for (no new charge)", Path(item.path).name)
        report.recovered.append(Path(item.path).name)
        self._finish(item, result, batch=bool(data.get("batch")), report=report,
                     kept=(receipt, data))

    # ------------------------------------------------------------- finish
    def _finish(self, item: Item, result: api.ReviewResult, batch: bool,
                report: RunReport, kept: tuple[Path, dict] | None = None, hold: float = 0.0) -> float:
        """Record a paid answer and deliver it. Returns what this call cost now
        (0 when delivering a review an earlier run already paid for)."""
        manuscript = Path(item.path)
        if kept is None:
            # The receipt is written first, before the ledger line, so a crash between the two
            # still leaves a record that this answer was paid for. A restart then delivers it
            # and writes the missing ledger line instead of paying again.
            receipt_data = {"id": uuid.uuid4().hex, "path": item.path, "sha256": item.sha256,
                            "answered_at": datetime.now().isoformat(timespec="seconds"),
                            "paid_at": None, "cost_usd": None, "ledger_recorded": False,
                            "batch": batch, "model": result.model, "hold_usd": hold,
                            "stop_reason": result.stop_reason, "refusal_category": result.refusal_category,
                            "usage": result.usage, "text": result.text, "outputs": {}}
            for receipt in self._receipt_paths(item):
                if self._write_receipt(receipt, receipt_data):
                    break
            else:
                raise ReceiptError(f"Cannot store the paid answer for {manuscript}; reservation retained")
            if not batch:
                self._clear_call()  # the receipt now stands for this call
            charged_now = cost = self._record_paid(manuscript.name, receipt_data)
            self._write_receipt(receipt, receipt_data)
        else:
            receipt, receipt_data = kept
            if not receipt_data.get("ledger_recorded", True):
                # An earlier run stopped between keeping the answer and logging what it cost.
                # Log it now (once), so the month's spend stays true; nothing is sent again.
                self._log_kept(receipt, receipt_data)
            cost, charged_now = float(receipt_data.get("cost_usd") or 0.0), 0.0
        # A paid answer belongs to the submitted bytes, not whatever now has that name.
        try:
            matches = sha256(manuscript) == item.sha256
        except OSError:
            matches = False
        if not matches or self.state.items.get(item.path) is not item:
            if not manuscript.exists():  # the scan after batch collection may find the new path now
                self._moved[manuscript.name.casefold(), item.sha256] = receipt
            report.failed.append(f"{manuscript}: source changed or unavailable; answer kept in {receipt}")
            if self.state.items.get(item.path) is item:
                item.status = PENDING
                if manuscript.exists():
                    item.status, item.note = SKIPPED, MIDWAY
            self.state.save()
            return charged_now
        outputs = receipt_data.setdefault("outputs", {})
        # Earlier versions kept no id. Their failed save left this note, written after the cost was counted.
        counted = "id" not in receipt_data and item.note.startswith(NOT_SAVED)
        if self._answer_id(receipt_data) not in item.answers and not counted:
            item.cost_usd += cost
            item.attempts += 1
            item.answers[self._answer_id(receipt_data)] = "counted"

        if result.stop_reason == "refusal":
            reason = f"declined by the model ({result.refusal_category or 'no category given'})"
            item.attempts = max(item.attempts, self.cfg.max_attempts)  # retrying would only decline again
            self.state.set(item, FAILED, reason)
            self._settle(receipt, item, receipt_data)
            report.failed.append(f"{manuscript.name}: {reason}")
            return charged_now
        note = CUT_OFF_NOTE if result.stop_reason == "max_tokens" else ""
        if result.stop_reason == "model_context_window_exceeded":
            note = "Note: this review reached the context window limit and stops early."
        if note:
            limit = "context window" if result.stop_reason != "max_tokens" else "output length"
            report.incomplete.append(f"{manuscript.name}: review stops early ({limit} limit)")
        if not result.text.strip():
            status = PENDING if item.attempts < self.cfg.max_attempts else FAILED
            reason = "the answer had no review text"
            if note:
                status, reason = INCOMPLETE, f"{CUT_OFF_REASON}; {reason}"
            self.state.set(item, status, reason)
            self._settle(receipt, item, receipt_data)
            report.failed.append(f"{manuscript.name}: {reason}")
            return charged_now

        def kept_file(kind: str) -> Path | None:
            p = outputs.get(kind)
            fingerprint = outputs.get(kind + "_sha256")
            if p and fingerprint and Path(p).exists() and sha256(Path(p)) == fingerprint:
                return Path(p)
            return None  # never certify a replacement; write a fresh, non-overwriting copy

        folder = output_folder(self.cfg, manuscript)
        if not folder.exists():
            folder = self.home / "reviews"
        markdown_folder = self.home / "review-text"
        word_error: OSError | None = None
        out_path = kept_file("word")
        text_kept = kept_file("text")
        if out_path is not None:
            title = out_path.stem
        else:
            # A text copy saved by an earlier attempt fixes the name, so the Word file matches it.
            first_choice = folder / f"{text_kept.stem}.docx" if text_kept is not None else None
            while True:
                if first_choice is not None:
                    out_path, first_choice = first_choice, None
                else:
                    out_path = free_review_path(self.cfg, manuscript, folder=folder,
                                                markdown_folder=markdown_folder)
                title = out_path.stem
                try:
                    build_review_docx(result.text, out_path, title=title,
                                      reviewer=self.cfg.reviewer_name,
                                      manuscript_name=manuscript.name, model=result.model, note=note)
                    outputs["word_sha256"] = sha256(out_path)
                except FileExistsError:
                    # Another writer selected the same name. Keep its file and try the next round.
                    if not (out_path.is_symlink() or out_path.exists()):
                        raise
                    continue
                except OSError as e:
                    # The review is already paid for: a locked folder or a full disk must not lose it
                    # or stop the run. The plain-text copy below and the receipt keep it, and the
                    # item is not sent again.
                    word_error = e
                    log.error("Could not save %s: %s", out_path, e)
                else:
                    outputs["word"] = str(out_path)
                    self._write_receipt(receipt, receipt_data)
                break
        # Plain-text copy for GPT/Vibe, kept in the bot's own folder so the reviews folder holds only Word files.
        md_path: Path | None = text_kept
        if md_path is None:
            md_path = markdown_folder / f"{title}.md"
            markdown_text = f"# {title}\n\n" + (f"**{note}**\n\n" if note else "") + tidy(result.text) + "\n"
            copy_no = 2
            while True:
                try:
                    write_review_markdown(markdown_text, md_path)
                    outputs["text_sha256"] = sha256(md_path)
                except FileExistsError:
                    # Preserve the existing copy even if it appeared after the Word file was saved.
                    if not (md_path.is_symlink() or md_path.exists()):
                        raise
                    md_path = markdown_folder / f"{title} - Copy {copy_no}.md"
                    copy_no += 1
                    continue
                except OSError as e:
                    log.error("Could not save the plain-text copy %s: %s", md_path, e)
                    md_path = None
                else:
                    outputs["text"] = str(md_path)
                    self._write_receipt(receipt, receipt_data)
                break
        if word_error is not None:
            if md_path is not None:
                why = (f"paid for, but the Word file could not be saved ({word_error}); "
                       f"the review text is kept in {md_path}")
                item.review_path = str(md_path)
                self.state.set(item, FAILED, f"{CUT_OFF_REASON}; {why}" if note else why)
                # Keep the receipt and text path to retry only the missing Word file.
            else:
                why = f"{NOT_SAVED} ({word_error}); the review text is kept in {receipt}"
                item.attempts = max(item.attempts, self.cfg.max_attempts)  # never paid for again unasked
                self.state.set(item, FAILED, why)
                # The receipt stays: it holds the only copy, and the next run delivers it.
            report.failed.append(f"{manuscript.name}: {why}")
            return charged_now
        report.reviews.append({"manuscript": str(manuscript), "review": str(out_path),
                               "markdown": str(md_path) if md_path else "",
                               "usd": round(cost, 6), "model": result.model, "cut_off": bool(note)})
        item.review_path = str(out_path)
        self.state.set(item, INCOMPLETE if note else DONE, CUT_OFF_REASON if note else "")
        self._settle(receipt, item, receipt_data)
        report.written.append(f"{out_path}  (${cost:.2f})")
        log.info("Wrote %s for $%.2f", out_path, cost)
        return charged_now

    def _find_batch(self, batch: OpenBatch, report: RunReport) -> bool:
        """An earlier run stopped, or lost the connection, while sending this batch. Ask the API whether it
        arrived. True: found. False: it never arrived (its books go back in line) or it is not certain yet."""
        known = {b.batch_id for b in self.state.batches}
        waiting = f"{len(batch.custom_ids)} reviews sent {batch.submitted} are not settled, so they are not sent again"
        try:
            # shortcut: five minutes of slack for this PC's clock, raise it if the clock is further off
            found = [b for b in api.batches_since(self.client, batch.sent_at - 300, len(batch.custom_ids)) if b not in known]
        except anthropic.APIError as e:
            log.warning("%s: %s", waiting, e)
            return False
        if len(found) == 1:
            batch.batch_id = found[0]
            self.state.save()
            return True
        if found:
            report.failed.append(f"{waiting}: {len(found)} batches could be the one ({', '.join(found)})")
            return False
        if time.time() - batch.sent_at < 900:  # it could still be on its way
            log.warning("%s: checking again next run", waiting)
            return False
        for cid, path in batch.custom_ids.items():
            item = self.state.items.get(path)
            if self._held(item) or item is not None and item.status == BATCHED and item.sha256 == batch.hashes.get(cid):
                item.status, item.note = PENDING, "the batch never reached the API"
        batch.custom_ids = {}
        return False

    def collect_batches(self, report: RunReport) -> None:
        still_open = []
        for batch in self.state.batches:
            if not batch.batch_id and not self._find_batch(batch, report):
                if batch.custom_ids:
                    still_open.append(batch)
                continue
            try:
                ended = api.batch_ended(self.client, batch.batch_id)
            except anthropic.APIError as e:
                log.warning("Could not check batch %s: %s", batch.batch_id, e)
                still_open.append(batch)
                continue
            if not ended:
                log.info("Batch %s is still running", batch.batch_id)
                still_open.append(batch)
                continue
            for custom_id, result, problem in api.batch_results(self.client, batch.batch_id,
                                                                self.cfg.model):
                # Taken off the list here and saved together with its result, so an interrupted
                # collection carries on after the reviews it already delivered.
                path = batch.custom_ids.pop(custom_id, None)
                item = self.state.items.get(path) if path else None
                digest = batch.hashes.get(custom_id)
                if path and not digest:
                    # Old path-only submission: keep its text, never guess its book.
                    digest = f"unverified-{batch.batch_id}-{custom_id}"
                if path and (item is None or item.sha256 != digest):
                    # A newer submission now owns the queue slot. Account for this
                    # answer separately, without changing the newer item's status.
                    if result is None:
                        if self._held(item):  # nothing was paid, so the new text takes its turn
                            self.state.set(item, PENDING)
                        continue
                    item = Item(path=path, sha256=digest)
                if item is None or item.status in (DONE, INCOMPLETE):  # already delivered
                    continue
                try:
                    if result is None:
                        item.attempts += 1
                        status = PENDING if item.attempts < self.cfg.max_attempts else FAILED
                        self.state.set(item, status, f"batch {problem}")
                        report.failed.append(f"{Path(path).name}: batch {problem}")
                    elif self._receipt_for(item, exact=True) is not None:
                        # An earlier run collected this answer and logged its cost, then stopped before
                        # recording it. Deliver what was kept; reading the batch again costs nothing and
                        # must not log the cost twice or write a second copy.
                        self._recover(item, report)
                    else:
                        hold = batch.holds.get(custom_id, batch.reserved_usd)
                        report.spent_usd += self._finish(item, result, batch=True, report=report, hold=hold)
                except BaseException:
                    batch.custom_ids[custom_id] = path
                    raise
            if batch.custom_ids:
                still_open.append(batch)
                report.failed.append(f"Batch {batch.batch_id}: missing results; keeping the reservation")
        self.state.batches = still_open
        self.state.save()

    # ----------------------------------------------------------------- run
    def run(self, dry_run: bool = False, limit: int | None = None, force: bool = False,
            only_file: Path | None = None) -> RunReport:
        report = RunReport()
        lock = RunLock(self.home / "run.lock")
        if not dry_run and not lock.acquire():
            report.stopped_because = "another copy of the bot is already running"
            return report
        save = self.state.save
        if dry_run:
            self.state.save = lambda: None
        try:
            if not dry_run:
                self.state.load()  # another launcher may have reserved money before we got the lock
            return self._run(report, dry_run, limit, force, only_file)
        except ReceiptError as e:
            report.stopped_because = str(e)
            return report
        finally:
            self.state.save = save
            if dry_run:
                self.state = State(self.home / "state.json")
            lock.release()

    def _run(self, report, dry_run, limit, force, only_file) -> RunReport:
        cfg = self.cfg
        protected_versions(cfg)  # Validate before making any API calls, including batch polling.
        if not dry_run:
            self._reconcile_receipts()
            self._settle_earlier_call()
        if not dry_run and self.state.batches:
            self.collect_batches(report)

        if only_file is not None:
            if not only_file.exists():
                report.stopped_because = f"file not found: {only_file}"
                return report
            candidates = [scan_name(cfg, only_file)]
        else:
            candidates = scan(cfg)
        pending = self.queue(candidates, force=force or only_file is not None, report=report,
                             override_protected=force)

        # Reviews already paid for are delivered first, from what was kept, with no API call.
        for item in [i for i in pending if self._receipt_for(i) is not None]:
            pending.remove(item)
            if dry_run:
                report.planned.append(f"{Path(item.path).name}: already paid for; the kept review "
                                      "would be delivered (no new charge)")
                continue
            self._recover(item, report)

        bad = self.ledger.unreadable_lines()
        if bad:
            report.stopped_because = (f"line {bad[0]} of {self.ledger.path} can't be read"
                                      + (f" (and {len(bad) - 1} more)" if len(bad) > 1 else "")
                                      + ", so this month's spending can't be checked. Nothing was sent")
            return report

        budget = Budget(cfg, self.ledger.spent(), self.state.reserved())
        budget.run_used = report.spent_usd  # batch results collected above count toward this run
        max_reviews = limit if limit is not None else cfg.max_reviews_per_run
        batch_requests: list[tuple[str, dict]] = []
        batch_items: list[tuple[Item, float]] = []
        started = 0

        for item in pending:
            if started >= max_reviews:
                report.stopped_because = report.stopped_because or (
                    f"reached the limit of {max_reviews} reviews for one run")
                break
            manuscript = Path(item.path)
            try:
                text = extract_text(manuscript)
                if sha256(manuscript) != item.sha256:
                    raise ValueError("manuscript changed during extraction")
            except Exception as e:  # damaged or locked file
                self.state.set(item, FAILED, f"could not read the file: {e}")
                report.failed.append(f"{manuscript.name}: could not read the file ({e})")
                continue
            if word_count(text) < 200:
                self.state.set(item, FAILED, "the file has almost no text")
                report.failed.append(f"{manuscript.name}: the file has almost no text")
                continue

            params = api.build_params(cfg, manuscript.name, text)
            if dry_run:
                tokens = rough_token_estimate(text)
            else:
                try:
                    tokens = api.count_input_tokens(self.client, params)
                except anthropic.AuthenticationError:
                    report.stopped_because = "the API key was refused (check BACKGROUND_ANTHROPIC_API_KEY)"
                    break
                except anthropic.APIError:
                    report.stopped_because = "Cannot verify the input count; no review ordered for this book"
                    break
                if tokens <= 0:
                    report.stopped_because = "Invalid input count; no review ordered for this book"
                    break
            worst = worst_case_cost(cfg, tokens, batch=cfg.use_batch)
            ok, why = budget.fits(worst)
            if not ok:
                report.stopped_because = why
                log.info("Holding %s: %s", manuscript.name, why)
                continue

            if dry_run:
                typical = cost_of(cfg, cfg.model, {"input_tokens": tokens, "output_tokens": 25000},
                                  batch=cfg.use_batch)
                report.planned.append(
                    f"{manuscript.name} -> {review_filename(manuscript, cfg.reviewer_name)} "
                    f"(about {tokens:,} tokens in; likely ${typical:.2f}, at most ${worst:.2f})")
                budget.charge(worst)
                started += 1
                continue

            if cfg.use_batch:
                custom_id = "m" + hashlib.sha1(item.path.encode()).hexdigest()[:20]
                batch_requests.append((custom_id, params))
                batch_items.append((item, worst))
                budget.charge(worst)
                started += 1
                continue

            started += 1
            self.state.set(item, WORKING)
            log.info("Reviewing %s (%s input tokens, at most $%.2f)", manuscript.name, f"{tokens:,}", worst)
            try:
                result = self._review_direct(item, params, worst, budget, report)
            except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
                self.state.set(item, PENDING, "waiting for a working API key")
                report.stopped_because = "the API key was refused (check BACKGROUND_ANTHROPIC_API_KEY)"
                break
            except anthropic.NotFoundError:
                self.state.set(item, PENDING, f"model {cfg.model} was not found")
                report.stopped_because = f"model {cfg.model} was not found; check 'model' in config.toml"
                break
            except anthropic.BadRequestError as e:
                item.attempts += 1
                self.state.set(item, FAILED, f"request refused: {e.message}")
                report.failed.append(f"{manuscript.name}: request refused ({e.message})")
                continue
            except (anthropic.RateLimitError, anthropic.APIConnectionError,
                    anthropic.InternalServerError, anthropic.APIStatusError) as e:
                item.attempts += 1
                status = PENDING if item.attempts < cfg.max_attempts else FAILED
                self.state.set(item, status, f"API trouble, will retry next run: {e}")
                report.failed.append(f"{manuscript.name}: API trouble ({type(e).__name__})")
                report.stopped_because = "the API was busy or unreachable; the rest wait for the next run"
                break
            # Swap the worst-case hold for the real cost.
            spent = self._finish(item, result, batch=False, report=report, hold=worst)
            budget.charge(spent)
            report.spent_usd += spent

        if batch_requests:
            # Written down before it is sent: a crash or a lost reply must never mean sending the books twice.
            note = OpenBatch(
                batch_id="", reserved_usd=sum(w for _, w in batch_items),
                custom_ids={cid: item.path for (cid, _), (item, _) in zip(batch_requests, batch_items)},
                hashes={cid: item.sha256 for (cid, _), (item, _) in zip(batch_requests, batch_items)},
                holds={cid: cost for (cid, _), (_, cost) in zip(batch_requests, batch_items)},
                submitted=time.strftime("%Y-%m-%d %H:%M:%S"), sent_at=time.time())
            self.state.batches.append(note)
            for item, _ in batch_items:
                item.status = BATCHED
            self.state.save()
            try:
                note.batch_id = api.submit_batch(self.client, batch_requests)
            except anthropic.APIError as e:
                report.stopped_because = f"could not send the batch: {e}"
                if api.cost_nothing(e):
                    self.state.batches.remove(note)
                    for item, _ in batch_items:
                        item.status = PENDING
                    self.state.save()
                else:
                    report.stopped_because += ". It may have arrived, so the next run looks for it before sending anything again"
            else:
                for item, _ in batch_items:
                    self.state.set(item, BATCHED, f"in batch {note.batch_id}")
                    report.batched.append(Path(item.path).name)
        return report
