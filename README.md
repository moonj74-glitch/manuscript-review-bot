# Manuscript Review Bot

Runs full-manuscript content reviews overnight on the Claude API, so the monthly API credits get used on real work. It runs in the background with no windows, reads each manuscript end to end, and saves a Word review next to it, named the usual way:

`TP Mv6 - The Third Presence.docx` gets `TP Mv6 REV Claude - The Third Presence.docx`

It never takes over the screen, mouse, keyboard or browser. It only reads the watch folders, calls the API, and writes review files.

## What it does each run

1. Picks up any half-price batch results that finished since the last run (batch mode only).
2. Looks through the watch folders for full manuscripts (`CODE Mv# - Title.docx`). In each folder it takes only the newest version of each book, skips chapter files, prompts, research and reviews, and waits for files changed in the last 30 minutes (still syncing).
3. Skips any manuscript that already has a `REV Claude` file, so nothing is reviewed twice. Another copy of the same book in another folder (same name, same contents) is not reviewed again either; `--force` asks for a new review. If you change a book and keep its name, the report says once that it has changed since its review. The same goes for a book you change while its review is being made: that answer is kept in the `paid` folder, and a review of the new text is made only when you ask for it with `--file` and `--force`.
4. For each one left, asks the API to count its tokens, works out the most that review could cost, and starts it only if that still fits under both spending caps.
5. Streams the review from `claude-opus-5-5` (adaptive thinking, effort `high`), writes the `.docx`, and logs the real cost.

A typical 90,000-word book is about 130,000 tokens in. At Opus 5.5 prices ($4 in, $20 out per million tokens) a review costs roughly $0.75 to $1.50. The cap check uses the worst case (input plus a full 64,000-token answer from Opus 5.5 and from the second model, about $4.05 for that book), so the caps cannot be passed.

## Install on Windows (once)

You need Python 3.11 or newer (`py --version`).

1. Download or clone this repository, for example to `C:\Users\jason\Programs\manuscript-review-bot`.
2. In a terminal in that folder:

   ```
   py -m pip install .
   ```

3. Set the API key from the Claude Console (console.anthropic.com > API keys) as a user environment variable, then sign out of Windows and back in once so background tasks can see it:

   ```
   setx BACKGROUND_ANTHROPIC_API_KEY "sk-ant-..."
   ```

   Use this name, not ANTHROPIC_API_KEY. If ANTHROPIC_API_KEY is set for your whole account, Claude Code on this PC would bill your API credits instead of your Claude plan. If you set ANTHROPIC_API_KEY earlier, remove it with `reg delete HKCU\Environment /v ANTHROPIC_API_KEY /f`.

4. Create the settings file and open it:

   ```
   py -m manuscript_review_bot init
   notepad %LOCALAPPDATA%\ManuscriptReviewBot\config.toml
   ```

   Set `watch_folders` to the book folders (iCloud Drive and Dropbox "Moon Book"), and the caps if you want different ones. In iCloud for Windows, set those folders to "Always keep on this device" so the files are really on the PC at night.

5. Check it without spending anything:

   ```
   py -m manuscript_review_bot run --dry-run
   ```

   This lists which manuscripts it would review, the review file names, and the likely and highest cost of each. No API calls, no files.

6. Optional: one tiny paid call (a fraction of a cent) to prove the key works:

   ```
   py -m manuscript_review_bot smoke
   ```

7. Schedule it nightly (1:00 AM, no window):

   ```
   powershell -ExecutionPolicy Bypass -File .\windows\schedule-nightly.ps1
   ```

   Add `-Time "2:30AM"` to change the time, or `-WakeToRun` to wake a sleeping PC for it.

## Commands

| Command | What it does |
|---|---|
| `py -m manuscript_review_bot run` | One pass, then exits (what the nightly task runs) |
| `run --dry-run` | Show what would happen; spends nothing |
| `run --limit 3` | Start at most 3 reviews this run |
| `run --file "path\to\TP Mv6 - The Third Presence.docx"` | Review this one now, even if it has a review (the new one is named `... REV Claude - Round 2.docx`) |
| `run --force` | Review again even where a review exists |
| `run --batch` | Use the half-price Batches API this run |
| `watch --every 60` | Keep running and check every 60 minutes |
| `status` | Queue, open batches and this month's spending |
| `usage` | Spending by month |
| `smoke` | One tiny paid call to check the key |

For scripts and AI agents (Vibe, GPT): add `--json` to `run`, `status`, `usage` or `smoke`. Standard output is then one JSON object; for `run` it lists each review written (manuscript, Word file, Markdown copy, cost, whether it was cut off), what was planned, failed or skipped, and the spend. The log stays on standard error. `watch` and `init` have no JSON mode.

## Settings (`config.toml`)

| Setting | Default | Meaning |
|---|---|---|
| `watch_folders` | (none) | Folders to look in |
| `output_dir` | next to each manuscript | Where reviews go |
| `monthly_cap_usd` | 150 | Spending limit per calendar month |
| `per_run_cap_usd` | 25 | Spending limit per run |
| `max_reviews_per_run` | 10 | Most reviews one run starts |
| `model` | `claude-opus-5-5` | Claude model |
| `effort` | `high` | low, medium, high, xhigh or max |
| `max_output_tokens` | 64000 | Longest review allowed |
| `use_fallbacks` | true | If Opus declines for a policy reason, the API finishes on a second model (Opus 5.5 hands over to Opus 5). The caps count both |
| `use_batch` | false | Half price; results arrive by the next run. The batch is written down before it is sent, and a batch whose reply was lost is looked up, not sent again |
| `only_full_manuscripts` | true | Only `CODE Mv#` files |
| `latest_version_only` | true | Only the newest version of each book per folder |
| `min_age_minutes` | 30 | Leave recently changed files alone |
| `prompt_file` | built in | Your own review instructions |
| `extra_instructions` | empty | Added to every review |

The built-in review instructions are in `manuscript_review_bot/prompts/review_system.md`. Every finding is asked for as location (chapter and a short exact quote), problem, and "Fix:". They follow the section layout of the December 2026 Claude reviews (scope, short version, argument, structure, accuracy, sources, fairness, gaps, teaching comparisons, invented-autobiography check, voice, repetition, comparable books, prioritized fixes).

## Files it keeps

All in `%LOCALAPPDATA%\ManuscriptReviewBot\`:

- `config.toml`: settings
- `state.json`: the queue. If the PC shuts down mid-review, that book goes back in line next run.
- `usage.jsonl`: every paid call with tokens and dollars. If a line in it can't be read, no review is sent until it is fixed
- `run.log`: what each run did
- `review-text\`: a Markdown copy of every review (same name as the Word file), for GPT or other tools. It is kept here, not in the reviews folder, so that folder holds only Word files.
- `call-in-progress.json`: written just before each direct review is sent, with the most that review could cost. If the call breaks off partway, times out or hits a server error, or the program stops during it (a crash, a power cut), that most is written to `usage.jsonl` as "cost unknown", so the monthly cap still counts money the API may have charged. A call that was turned away before any work (too many requests, overloaded, refused, no connection) costs nothing and is not logged. If the review's answer was already kept in `paid\`, the kept answer is logged instead, once. The program does not let the API library retry a call by itself, since each retry could be charged; a busy call waits for the next run.
- `paid\`: a receipt for each review that has been paid for but not yet fully recorded. If the Word file, the text copy or the queue file can't be saved (a locked file, a full disk), the next run delivers the review from its receipt instead of paying again. A receipt belongs to one file at one path with its exact content; it is removed once the review is delivered and recorded. The receipt is written before the usage log line, so even if the program stops between the two, the next run delivers the kept review without paying again and writes the missing usage line once.

## For developers

```
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[test]"
pytest
```

The tests use a fake API client; they spend nothing and need no key.
