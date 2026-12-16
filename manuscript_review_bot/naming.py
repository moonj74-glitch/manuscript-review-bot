"""File-name rules that follow Jason's book naming convention.

A manuscript is named like "TP Mv6 - The Third Presence.docx": the code
("TP", or several words like "Need to Insert"), the unit and version
("Mv6"), then " - " and a short title. Its review is named
"TP Mv6 REV Claude - The Third Presence.docx".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# Words that mark a file as something other than manuscript text.
TYPE_WORDS = {"REV", "PROMPT", "RES", "CHANGES", "AUDIO", "PACKET"}
MANUSCRIPT_UNIT = re.compile(r"^M(?:v(\d+))?$", re.IGNORECASE)  # matches "Mv6", "mv6", "MV6", "M"
ANY_VERSION = re.compile(r"v(\d+)$", re.IGNORECASE)
MAX_TITLE_WORDS = 6


@dataclass(frozen=True)
class ParsedName:
    head: str          # e.g. "TP Mv6"
    title: str         # e.g. "The Third Presence" ("" when absent)
    code: str          # e.g. "TP"
    version: int       # 6 for Mv6, -1 when there is no version number
    is_manuscript: bool
    is_other_type: bool


def _clean(text: str) -> str:
    text = text.replace("_", " ").replace("%20", " ")
    text = text.replace("'", "").replace("\u2019", "")
    text = re.sub(r"[^A-Za-z0-9 \-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_name(path: Path) -> ParsedName:
    stem = path.stem
    if " - " in stem:
        head, title = stem.split(" - ", 1)
    else:
        head, title = stem, ""
    head = head.strip()
    tokens = head.split()
    is_other_type = any(t.strip("[]").upper() in TYPE_WORDS for t in tokens)

    unit_index = None
    for i, tok in enumerate(tokens):
        if i > 0 and MANUSCRIPT_UNIT.match(tok):
            unit_index = i
            break

    if unit_index is not None:
        code = " ".join(tokens[:unit_index])
        m = MANUSCRIPT_UNIT.match(tokens[unit_index])
        version = int(m.group(1)) if m and m.group(1) else -1
        is_manuscript = not is_other_type
    else:
        code = tokens[0] if tokens else stem
        version = -1
        for tok in tokens[1:]:
            vm = ANY_VERSION.search(tok)
            if vm:
                version = int(vm.group(1))
                break
        is_manuscript = False

    return ParsedName(
        head=head,
        title=title.strip(),
        code=code,
        version=version,
        is_manuscript=is_manuscript,
        is_other_type=is_other_type,
    )


def review_filename(path: Path, reviewer: str = "Claude") -> str:
    parsed = parse_name(path)
    head = _clean(parsed.head) or "Manuscript"
    title_words = _clean(parsed.title).split()[:MAX_TITLE_WORDS]
    name = f"{head} REV {_clean(reviewer) or 'Claude'}"
    if title_words:
        name += " - " + " ".join(title_words)
    return name + ".docx"


def review_prefix(path: Path, reviewer: str = "Claude") -> str:
    """The part of the review name that does not depend on the title."""
    return f"{_clean(parse_name(path).head)} REV {_clean(reviewer) or 'Claude'}"
