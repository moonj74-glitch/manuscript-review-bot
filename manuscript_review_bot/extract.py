"""Pull the full text out of a .docx manuscript, notes included."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import docx
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.table import Table
from docx.text.paragraph import Paragraph

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"


def _equation(node) -> str:
    # Keep simple runs readable. Retain structure for fractions, powers, matrices,
    # etc. rather than turning x squared into x2 or a/b into ab.
    if all(child.tag == M + "r" for child in node):
        return "".join(t.text or "" for t in node.iter(M + "t"))
    return ET.tostring(node, encoding="unicode")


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
    # A row deletion is a marker in the row properties, not a wrapper.
    for row in list(body.iter(qn("w:tr"))):
        if row.find(f"{W}trPr/{W}del") is not None:
            below = next(row.itersiblings(qn("w:tr")), None)
            starts = {cell.grid_offset for cell in row.tc_lst if cell.vMerge == "restart"}
            for cell in below.tc_lst if below is not None else ():
                if cell.vMerge == "continue" and cell.grid_offset in starts:
                    cell.vMerge = "restart"  # its merged cell began in the deleted row
            row.getparent().remove(row)
    for gone in list(body.iter(qn("w:del"), qn("w:moveFrom"))):
        if gone.getparent() is not None:
            gone.getparent().remove(gone)
    # Keep the primary representation plus fallback boxes with no primary copy.
    mc = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
    for alt in reversed(list(body.iter(mc + "AlternateContent"))):
        choices = alt.findall(mc + "Choice") + alt.findall(mc + "Fallback")
        if not choices:
            continue
        primary = choices[0]
        seen = set()
        for choice in choices:
            boxes = list(choice.iter(qn("w:txbxContent")))
            texts = ["".join(t.text or "" for t in box.iter(qn("w:t"))) for box in boxes]
            for box, text in zip(boxes, texts):
                if choice is not primary and text not in seen:
                    primary.append(box)
            seen.update(texts)
        parent = alt.getparent()
        for child in list(primary):
            alt.addprevious(child)
        parent.remove(alt)
    settings = {qn(f"w:{name}") for name in ("sdtPr", "sdtEndPr", "smartTagPr", "customXmlPr")}
    for holder in list(body.iter(*(qn(f"w:{name}") for name in ("ins", "moveTo", "sdt", "sdtContent", "smartTag",
                                                                "customXml", "fldSimple")))):
        parent = holder.getparent()
        at = parent.index(holder)
        parent.remove(holder)
        for child in reversed([c for c in holder if c.tag not in settings]):
            parent.insert(at, child)
    # python-docx ignores Office Math when collecting a paragraph's runs.
    from docx.oxml import OxmlElement
    for math in list(body.iter(M + "oMathPara", M + "oMath")):
        if math.getparent().tag == M + "oMathPara":
            continue
        run = OxmlElement("w:r")
        run.text = " ".join(_equation(eq) for eq in math.iter(M + "oMath"))
        math.getparent().replace(math, run)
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
            if child.tag == M + "oMath":
                lines[-1:] = [(lines[-1] if lines else "") + _equation(child)]
                continue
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
        if note.get(f"{W}type", "normal") != "normal":
            continue
        text = _note_text(note)
        if text:
            notes.append(f"[{note_id}] {text}")
    return notes


def _table_lines(table: Table):
    for row in table.rows:
        cells = []
        for cell in row.cells:
            parts = []
            for block in cell.iter_inner_content():
                if isinstance(block, Table):
                    parts.extend(_table_lines(block))
                elif block.text.strip():
                    parts.append(block.text.strip())
            cells.append("\n".join(parts))
        if any(cells):
            yield " | ".join(cells)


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
            lines.extend(_table_lines(block))

    with zipfile.ZipFile(path) as zf:
        def read_notes(reltype, tag):
            parts = [rel.target_part.partname.lstrip("/") for rel in document.part.rels.values()
                     if rel.reltype == reltype and not rel.is_external]
            return [line for part in parts or [f"word/{tag}s.xml"] for line in _notes(zf, part, tag)]

        footnotes = read_notes(RT.FOOTNOTES, "footnote")
        endnotes = read_notes(RT.ENDNOTES, "endnote")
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
