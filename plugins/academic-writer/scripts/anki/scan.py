#!/usr/bin/env python3
"""Compare a lesson's text with the page images it was read from, and keep the corrections.

    scan.py write <course> --lesson N --out FILE --images DIR [--offset WORK=N]...
    scan.py apply <course> --lesson N FILE...

write puts each planned paragraph beside the images of its pages (PyMuPDF). A page is found by the PDF's text;
a scan without text is taken by position, and --offset w2=7 says that book page p is PDF page p+7.
apply takes an agent's {"fixes": [{"para", "sentence", "wrong", "right", "published"}], "unreadable": [...]}: each
wrong must stand once in its sentence. "published" marks a printed correction of a translation, added in square
brackets after the words. The corrections are kept in text-fixes-<n>.json and every later gather applies them.
Both print JSON. Exit 2: cannot run.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import batch
import collect
import deck

IMAGE_HEIGHT = 1500  # pixels, enough to read small type


def render_pages(pdf: Path, paragraphs: List[dict], pages: List[int], images: Path, offset: Optional[int],
                 rtl: bool) -> Dict[str, List[str]]:
    """{paragraph id: its page images}. A wide page is a photographed spread and gives two halves."""
    try:
        import fitz  # PyMuPDF, optional
    except ImportError:
        raise deck.DeckError("PyMuPDF is not installed (python3 -m pip install --user pymupdf)")
    images.mkdir(parents=True, exist_ok=True)
    out: Dict[str, List[str]] = {}
    made: Dict[int, List[str]] = {}
    with fitz.open(str(pdf)) as document:
        texts = [set(re.findall(r"\w{3,}", page.get_text().lower())) for page in document]

        def place(paragraph: dict) -> Optional[int]:
            words = re.findall(r"\w{3,}", paragraph["text"].lower())
            if words and any(texts) and offset is None:
                best = max(range(len(texts)), key=lambda i: sum(w in texts[i] for w in words))
                if 2 * sum(w in texts[best] for w in words) >= len(words):
                    return best
            book = int(paragraph["id"].split("-")[1])  # the id names the book page
            if offset is not None:
                at = book + offset - 1
            elif document.page_count == len(pages):
                at = pages.index(book)
            else:
                at = book - 1
            return at if 0 <= at < document.page_count else None

        def draw(work: str, at: int) -> List[str]:
            if at not in made:
                page = document[at]
                r = page.rect
                halves = [("", r)]
                if r.width > r.height:
                    halves = [("L", fitz.Rect(r.x0, r.y0, r.x0 + r.width * 0.52, r.y1)),
                              ("R", fitz.Rect(r.x0 + r.width * 0.48, r.y0, r.x1, r.y1))]
                    halves = halves[::-1] if rtl else halves
                made[at] = []
                for side, clip in halves:
                    name = images / f"{work}-{at + 1}{side}.png"
                    zoom = IMAGE_HEIGHT / clip.height
                    page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip).save(str(name))
                    made[at].append(str(name.resolve()))
            return made[at]

        for paragraph in paragraphs:
            at = place(paragraph)
            if at is None:
                continue
            work = paragraph["id"].split("-")[0]
            files = draw(work, at)
            if "-" in (paragraph.get("page") or "") and at + 1 < document.page_count:
                files = files + draw(work, at + 1)
            out[paragraph["id"]] = files
    return out


def _need(folder: Path, kind: str, lesson: Optional[int] = None) -> Dict[str, Any]:
    doc = deck.load(folder, kind, lesson)
    if doc is None:
        raise deck.DeckError(f"missing {deck.path_for(folder, kind, lesson)}")
    return doc


def write(folder: Path, number: int, out: Path, images: Path, project: Path,
          offsets: Optional[Dict[str, int]] = None, renderer: Callable[..., Dict[str, List[str]]] = render_pages) -> dict:
    lesson = deck.lesson_of(_need(folder, "course"), number)
    pack = _need(folder, "pack", number)
    plan = deck.load(folder, "plan", number)
    wanted = {e["id"] for e in plan["paragraphs"] if e["ideas"]} if plan else None
    blocks: List[batch.Block] = []
    no_pdf: List[str] = []
    no_image: List[str] = []
    used: set = set()
    for work, reading in zip(pack["works"], lesson["readings"]):
        paragraphs = [p for p in work["paragraphs"] if wanted is None or p["id"] in wanted]
        if not paragraphs:
            continue
        if not reading.get("pdf"):
            no_pdf.append(work["title"])
            continue
        pdf = Path(reading["pdf"]) if os.path.isabs(reading["pdf"]) else project / reading["pdf"]
        if not pdf.is_file():
            raise deck.DeckError(f"no file {pdf}")
        found = renderer(pdf, paragraphs, collect.assigned_pages(lesson, reading), images,
                         (offsets or {}).get(work["id"]), work["language"] == "he")
        for p in paragraphs:
            if p["id"] not in found:
                no_image.append(p["id"])
                continue
            used.update(found[p["id"]])
            blocks.append([f"=== {p['id']} (printed page {p['page'] or 'none'})"]
                          + batch.wrap(" ".join(found[p["id"]]), "images: ") + batch.numbered(p["sentences"]))
    return {"files": batch.write(str(out), blocks) if blocks else [], "paragraphs": len(blocks), "images": len(used),
            "noPdf": no_pdf, "noImage": no_image}


def apply(folder: Path, number: int, files: Sequence[str]) -> dict:
    pack = _need(folder, "pack", number)
    paragraphs = {p["id"]: p for work in pack["works"] for p in work["paragraphs"]}
    path = folder / f"text-fixes-{number}.json"
    stored = deck._read(path)["fixes"] if path.is_file() else []
    seen = {(f["para"], f["sentence"], f["wrong"], f["right"]) for f in stored}
    applied = 0
    missed: List[Any] = []
    unreadable: List[Any] = []
    for name in files:
        doc = deck._read(Path(name))
        if not isinstance(doc, dict) or not isinstance(doc.get("fixes"), list):
            raise deck.DeckError(f'{name}: expected {{"fixes": [...]}}')
        unreadable += doc.get("unreadable", [])
        for fix in doc["fixes"]:
            if not (isinstance(fix, dict) and type(fix.get("sentence")) is int
                    and all(isinstance(fix.get(k), str) for k in ("para", "wrong", "right")) and fix["wrong"]):
                missed.append(fix)
                continue
            right = f"{fix['wrong']} [{fix['right']}]" if fix.get("published") else fix["right"]
            key = (fix["para"], fix["sentence"], fix["wrong"], right)
            if key in seen or right == fix["wrong"]:
                continue
            paragraph = paragraphs.get(fix["para"])
            at = fix["sentence"] - 1
            if not paragraph or not 0 <= at < len(paragraph["sentences"]) \
                    or paragraph["sentences"][at].count(fix["wrong"]) != 1:
                missed.append(fix)
                continue
            was = paragraph["sentences"][at]
            now = was.replace(fix["wrong"], right)
            if not now.strip():
                missed.append(fix)
                continue
            collect.set_sentences(paragraph, paragraph["sentences"][:at] + [now] + paragraph["sentences"][at + 1:])
            stored.append({"para": fix["para"], "sentence": fix["sentence"], "wrong": fix["wrong"], "right": right,
                           "was": was})
            seen.add(key)
            applied += 1
    deck.save(folder, "pack", pack, number)
    deck.write_json(path, {"version": 1, "fixes": stored})
    return {"applied": applied, "notApplied": missed, "unreadable": unreadable}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Correct a lesson's text against its page images.")
    sub = ap.add_subparsers(dest="command", required=True)
    commands = {}
    for name in ("write", "apply"):
        command = commands[name] = sub.add_parser(name)
        command.add_argument("course")
        command.add_argument("--lesson", type=int, required=True)
        deck.add_registry_args(command)
    commands["write"].add_argument("--out", required=True)
    commands["write"].add_argument("--images", required=True, help="the folder for the page images")
    commands["write"].add_argument("--offset", action="append", default=[], metavar="WORK=N")
    commands["write"].add_argument("--project-dir", help="the folder a reading's relative pdf path starts from")
    commands["apply"].add_argument("files", nargs="+")
    args = ap.parse_args(argv)
    try:
        folder = deck.find_course_dir(args.course, args.term, args.data_dir)
        if args.command == "apply":
            report = apply(folder, args.lesson, args.files)
        else:
            offsets = {work: int(n) for work, _, n in (value.partition("=") for value in args.offset)}
            project = Path(args.project_dir or os.environ.get("CLAUDE_PROJECT_DIR") or ".")
            report = write(folder, args.lesson, Path(args.out), Path(args.images), project, offsets)
    except (deck.DeckError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
