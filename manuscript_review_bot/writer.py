"""Turn the review text into a Word document."""

from __future__ import annotations

import os
import re
import tempfile
from datetime import date
from pathlib import Path

import docx
from docx.shared import Pt

INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*)")


def _add_runs(paragraph, text: str) -> None:
    for piece in INLINE.split(text):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            paragraph.add_run(piece[2:-2]).bold = True
        elif piece.startswith("*") and piece.endswith("*") and len(piece) > 2:
            paragraph.add_run(piece[1:-1]).italic = True
        else:
            paragraph.add_run(piece)


def tidy(text: str) -> str:
    """Small clean-ups: no em dashes, no stray rules or title lines."""
    text = re.sub(r"\s*—\s*", ", ", text)
    lines = [ln for ln in text.splitlines() if not re.fullmatch(r"\s*(-{3,}|\*{3,}|_{3,})\s*", ln)]
    while lines and re.match(r"^#\s", lines[0]):  # the program writes the title itself
        lines.pop(0)
    return "\n".join(lines).strip()


def _publish_new(out_path: Path, write) -> None:
    """Publish a complete file without replacing a destination created by anyone else."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=out_path.parent, prefix=".review-",
            suffix=f".partial{out_path.suffix}", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            write(stream)
        if os.name == "nt":
            # Windows rename fails if the destination already exists.
            os.rename(temporary, out_path)
        else:
            # POSIX rename may replace a destination; a hard link cannot.
            os.link(temporary, out_path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_review_markdown(text: str, out_path: Path) -> None:
    _publish_new(out_path, lambda stream: stream.write(text.encode("utf-8")))


def build_review_docx(review_text: str, out_path: Path, title: str, reviewer: str,
                      manuscript_name: str, model: str, note: str = "",
                      when: date | None = None) -> Path:
    document = docx.Document()
    style = document.styles["Normal"]
    style.font.name = "Georgia"
    style.font.size = Pt(12)

    document.add_heading(title, level=1)
    document.add_paragraph(f"Reviewer: {reviewer}")
    when = when or date.today()
    document.add_paragraph(
        f"Manuscript reviewed: {manuscript_name}, read in full on {when.isoformat()} "
        f"(model {model}, run by Manuscript Review Bot)"
    )
    if note:
        p = document.add_paragraph()
        p.add_run(note).bold = True

    paragraph_lines: list[str] = []

    def flush() -> None:
        if paragraph_lines:
            p = document.add_paragraph()
            _add_runs(p, " ".join(s.strip() for s in paragraph_lines))
            paragraph_lines.clear()

    for line in tidy(review_text).splitlines():
        stripped = line.strip()
        if not stripped:
            flush()
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        bullet = re.match(r"^[-*+]\s+(.*)$", stripped)
        numbered = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if heading:
            flush()
            level = min(len(heading.group(1)), 3)
            document.add_heading(heading.group(2).replace("**", ""), level=level)
        elif bullet:
            flush()
            _add_runs(document.add_paragraph(style="List Bullet"), bullet.group(1))
        elif numbered:
            flush()
            _add_runs(document.add_paragraph(), stripped)  # Word would carry one list's numbers on into the next
        elif stripped.startswith(">"):
            flush()
            p = document.add_paragraph()
            p.add_run(stripped.lstrip("> ")).italic = True
        else:
            paragraph_lines.append(stripped)
    flush()

    _publish_new(out_path, document.save)
    return out_path
