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


def as_it_reads(document) -> None:
    """Changes the opened document, in memory only, to what it says with its tracked changes accepted.

    python-docx passes over text that a tracked insertion, a content control, a smart tag or a simple field holds, and
    over text boxes, without a word: "The harbor was not safe" with "not" just inserted came out as "The harbor was safe"."""
    from docx.oxml.ns import qn

    body = document.element.body
    # Word's second copy of a text box, for old versions. (python-docx does not know this prefix.)
    fallback = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
    for gone in list(body.iter(qn("w:del"), qn("w:moveFrom"), fallback)):
        if gone.getparent() is not None:
            gone.getparent().remove(gone)
    settings = {qn(f"w:{name}") for name in ("sdtPr", "sdtEndPr", "smartTagPr", "customXmlPr")}
    for holder in list(body.iter(*(qn(f"w:{name}") for name in ("ins", "moveTo", "sdt", "sdtContent", "smartTag",
                                                                "customXml", "fldSimple")))):
        parent = holder.getparent()
        at = parent.index(holder)
        parent.remove(holder)
        for child in reversed([c for c in holder if c.tag not in settings]):
            parent.insert(at, child)
    for box in reversed(list(body.iter(qn("w:txbxContent")))):  # its paragraphs follow the one it is anchored in
        anchor = box.getparent()
        while anchor is not None and anchor.tag != qn("w:p"):
            anchor = anchor.getparent()
        for child in reversed(list(box)) if anchor is not None else ():
            anchor.addnext(child)


def _note_text(note) -> str:
    """The words of one note: its paragraphs apart, a real hyphen kept, and text moved elsewhere left out."""
    lines = []

    def walk(element) -> None:
        for child in element:
            name = child.tag.rsplit("}", 1)[-1]
            if name in ("moveFrom", "Fallback", "pPr"):
                continue
            if name == "p":
                lines.append("")
            elif name == "t":
                lines[-1:] = [(lines[-1] if lines else "") + (child.text or "")]
            elif name in ("tab", "br", "cr", "noBreakHyphen"):
                lines[-1:] = [(lines[-1] if lines else "") + ("-" if name == "noBreakHyphen" else " ")]
            walk(child)

    walk(note)
    return " ".join(line.strip() for line in lines if line.strip())


def _notes(zf: zipfile.ZipFile, part: str, tag: str) -> list[str]:
    if part not in zf.namelist():
        return []
    root = ET.fromstring(zf.read(part))
    notes = []
    for note in root.iter(f"{W}{tag}"):
        note_id = note.get(f"{W}id", "")
        if note_id in {"-1", "0"}:  # separator notes Word adds itself
            continue
        text = _note_text(note)
        if text:
            notes.append(f"[{note_id}] {text}")
    return notes


def extract_text(path: Path) -> str:
    document = docx.Document(str(path))
    as_it_reads(document)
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
