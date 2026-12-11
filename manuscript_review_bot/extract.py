"""Pull the full text out of a .docx manuscript, notes included."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import docx
from docx.table import Table
from docx.text.paragraph import Paragraph

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _heading_level(paragraph: Paragraph) -> int:
    style = (paragraph.style.name if paragraph.style is not None else "") or ""
    if style.lower() == "title":
        return 1
    m = re.match(r"heading\s*(\d)", style, re.IGNORECASE)
    return int(m.group(1)) if m else 0


def _notes(zf: zipfile.ZipFile, part: str, tag: str) -> list[str]:
    if part not in zf.namelist():
        return []
    root = ET.fromstring(zf.read(part))
    notes = []
    for note in root.iter(f"{W}{tag}"):
        note_id = note.get(f"{W}id", "")
        if note_id in {"-1", "0"}:  # separator notes Word adds itself
            continue
        text = "".join(t.text or "" for t in note.iter(f"{W}t")).strip()
        if text:
            notes.append(f"[{note_id}] {text}")
    return notes


def extract_text(path: Path) -> str:
    document = docx.Document(str(path))
    lines: list[str] = []
    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if not text:
                continue
            level = _heading_level(block)
            lines.append(("#" * level + " " + text) if level else text)
        elif isinstance(block, Table):
            for row in block.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    lines.append(" | ".join(cells))

    with zipfile.ZipFile(path) as zf:
        footnotes = _notes(zf, "word/footnotes.xml", "footnote")
        endnotes = _notes(zf, "word/endnotes.xml", "endnote")
    if footnotes:
        lines += ["", "# Footnotes (from the Word footnote layer)"] + footnotes
    if endnotes:
        lines += ["", "# Endnotes (from the Word endnote layer)"] + endnotes
    return "\n\n".join(lines)


def word_count(text: str) -> int:
    return len(re.findall(r"\b\w+\b", text))


def rough_token_estimate(text: str) -> int:
    """Offline guess used only for dry runs. Real runs ask the API to count."""
    return int(len(text) / 3.2) + 2000
