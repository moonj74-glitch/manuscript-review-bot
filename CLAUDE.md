# Manuscript Review Bot

Background Python program for Jason's Windows PC. Reviews book manuscripts (.docx) on the Claude API overnight and writes `CODE Mv# REV Claude - Title.docx` next to each.

Rules for anyone changing it (Claude, Claude Code, GPT):
- Never take over the screen, mouse, keyboard or browser; no GUI windows. Headless only.
- Never store the API key in the repo. It comes from BACKGROUND_ANTHROPIC_API_KEY only. Never read or tell him to set ANTHROPIC_API_KEY: set system-wide, it makes Claude Code on his PC bill API credits instead of his plan.
- Spending caps must hold: reserve the worst-case cost before every call (see `ledger.py`).
- Tests use the fake client in `tests/conftest.py`; never spend credits in tests.
- File names follow Jason's naming convention: no underscores, no FINAL/DRAFT words, titles of 6 words or fewer.
- Default model `claude-opus-5-5`; model IDs come from Anthropic's current list, never guessed.
- Run `pytest` before every push.
