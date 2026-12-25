#!/usr/bin/env python3
"""Turn fixture articles into Word files with the plugin's own generator.

    make_docx.py OUT.docx ARTICLE.md [NEXT_CHAPTER.md ...]

Several files make one Word file, a whole book: each chapter title is a main heading, the sections inside
it are second-level headings, and the notes are numbered through. Exit 1 when the generator fails.
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NOTE = re.compile(r"\[\^([^\]]+)\]")


def paragraph(block, notes):
    """One paragraph for generate-docx.py, whose notes are placed after a text that is unique in it."""
    text, last, marks = "", 0, []
    for mark in NOTE.finditer(block):
        text += block[last:mark.start()]
        marks.append((len(text), notes[mark.group(1)]))
        last = mark.end()
    text += block[last:]
    placed = []
    for at, note in marks:
        size = min(12, at)
        while size < at and text.count(text[at - size:at]) > 1:
            size += 1
        placed.append({"after": text[at - size:at], "text": note})
    return {"text": text, "footnotes": placed}


def article(paths):
    book = len(paths) > 1
    title, sections = "", []
    for path in paths:
        source = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        notes = dict(re.findall(r"(?m)^\[\^([^\]]+)\]:[ \t]*(.*)$", source))
        for block in re.split(r"\n\s*\n", re.sub(r"(?m)^\[\^[^\]]+\]:.*$", "", source)):
            block = block.strip()
            if not block:
                continue
            heading = re.match(r"(#+)[ \t]+(.*)$", block)
            if not heading:
                if not sections:
                    sections.append({"title": "", "paragraphs": []})
                sections[-1]["paragraphs"].append(paragraph(block, notes))
            elif len(heading.group(1)) == 1 and not book:
                title = heading.group(2)
            else:
                sections.append({"title": heading.group(2), "level": len(heading.group(1)) if book else 1, "paragraphs": []})
    return {"title": title or "הספרייה המהלכת של עמק תמנע", "sections": sections, "format": {"showSectionTitles": True, "toc": False}}


def main(argv):
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "article.json"
        source.write_text(json.dumps(article([Path(p) for p in argv[1:]]), ensure_ascii=False), encoding="utf-8")
        script = ROOT / "src" / "scripts" / "generate-docx.py"
        return int(subprocess.run([sys.executable, str(script), "--input", str(source), "--output", argv[0]]).returncode != 0)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
