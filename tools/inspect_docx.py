from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

from docx import Document
from lxml import etree


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def inspect(path: Path) -> dict:
    doc = Document(path)
    paragraphs = []
    for i, paragraph in enumerate(doc.paragraphs):
        text = paragraph.text.strip()
        if text:
            paragraphs.append({"index": i, "style": paragraph.style.name, "text": text})

    tables = []
    for ti, table in enumerate(doc.tables):
        rows = []
        for ri, row in enumerate(table.rows):
            rows.append({
                "row": ri,
                "cells": ["\n".join(p.text for p in cell.paragraphs).strip() for cell in row.cells],
            })
        tables.append({"table": ti, "rows": rows})

    comments = []
    tracked = {"insertions": 0, "deletions": 0}
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        if "word/comments.xml" in names:
            root = etree.fromstring(zf.read("word/comments.xml"))
            for node in root.findall(f"{W}comment"):
                comments.append({
                    "id": node.get(f"{W}id"),
                    "author": node.get(f"{W}author"),
                    "date": node.get(f"{W}date"),
                    "text": "".join(node.itertext()).strip(),
                })
        for name in names:
            if name.startswith("word/") and name.endswith(".xml"):
                try:
                    root = etree.fromstring(zf.read(name))
                except etree.XMLSyntaxError:
                    continue
                tracked["insertions"] += len(root.findall(f".//{W}ins"))
                tracked["deletions"] += len(root.findall(f".//{W}del"))

    return {
        "path": str(path),
        "paragraphs": paragraphs,
        "tables": tables,
        "comments": comments,
        "tracked_changes": tracked,
        "section_count": len(doc.sections),
        "inline_shapes": len(doc.inline_shapes),
    }


def main() -> None:
    output = [inspect(Path(p)) for p in sys.argv[1:]]
    json.dump(output, sys.stdout, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
