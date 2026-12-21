#!/usr/bin/env python3
"""Fill the exact Trove page into a podcast's show notes.

Usage: locate.py <show-notes.md> --evidence <evidence.json> [--pages-dir DIR] [--aw PATH-OR-CMD] [--run ID]
                 [--project-dir P] [--data-dir D]

render.py writes one `<!-- locate -->` line after each quoted passage. For each one this finds the quote
on the pages of its source and writes `Trove: <sourceId>, page <N>`, or a flag when the quote is not there.
Pages come from `--pages-dir/<sourceId>.json` (the shape `aw library read` prints) or from `aw library read`.
`aw` is the plugin's own bin/aw (two folders above this script) unless --aw names another one: a path to an
aw file (which may contain spaces) or a command line.
Running it again on a filled file changes nothing. Prints {"placed": n, "flagged": m}.
Exit codes: 0 done (flags are visible in the file), 1 could not read or write something.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

PLACEHOLDER = "<!-- locate -->"
FLAG = "\u26a0 could not place this quote in the source; check it by hand"

# Port of normalizeText in src/cli/src/library/textmatch.ts: keep the character classes in step with it.
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
_HEBREW_MARKS = re.compile("[\u0591-\u05bd\u05bf\u05c1\u05c2\u05c4\u05c5\u05c7]")
_INWORD_QUOTES = re.compile("[\"'`\u05f3\u05f4\u2018\u2019\u201c\u201d]")
_SPACES = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """NFC, no niqqud or cantillation, no bidi marks, quotes inside words dropped, other punctuation to spaces, lower case."""
    text = unicodedata.normalize("NFC", text)
    text = _INVISIBLE.sub("", text)
    text = _HEBREW_MARKS.sub("", text)
    text = _INWORD_QUOTES.sub("", text)
    text = "".join(" " if unicodedata.category(c)[0] in ("P", "S") else c for c in text)
    return _SPACES.sub(" ", text.lower()).strip()


class LocateError(Exception):
    pass


def bundled_aw() -> Path:
    """The plugin's own aw: scripts/podcast/locate.py -> <plugin root>/bin/aw."""
    return Path(__file__).resolve().parent.parent.parent / "bin" / "aw"


def _is_node_script(path: Path) -> bool:
    if path.suffix in (".js", ".mjs", ".cjs"):
        return True
    try:
        with open(str(path), "r", encoding="utf-8", errors="replace") as fh:
            return "node" in fh.readline()
    except OSError:
        return False


def aw_command(aw: Optional[str] = None) -> List[str]:
    """The aw command as an argument list. No --aw: the bundled bin/aw. An --aw naming an existing file is used
    the same way (so a path with spaces works); any other --aw is split like a shell command line. A node
    script is run through node, because a Windows checkout loses its executable bit."""
    target = Path(aw).expanduser() if aw else bundled_aw()
    if aw and not target.is_file():
        return shlex.split(aw)
    node = shutil.which("node")
    if node and _is_node_script(target):
        return [node, str(target)]
    return [str(target)]


def load_pages(source_id: str, args: argparse.Namespace) -> List[Dict[str, Any]]:
    if args.pages_dir:
        path = Path(args.pages_dir) / (source_id + ".json")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise LocateError("could not read the pages file for %s" % source_id)
    else:
        cmd = aw_command(args.aw) + ["library", "read", "--source", source_id, "--all"]
        if args.run:
            cmd += ["--run", args.run]
        if args.project_dir:
            cmd += ["--project-dir", args.project_dir]
        if args.data_dir:
            cmd += ["--data-dir", args.data_dir]
        try:
            done = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            data = json.loads(done.stdout.decode("utf-8"))
        except (OSError, ValueError, subprocess.CalledProcessError):
            raise LocateError("could not read the pages of %s with aw" % source_id)
    return [{"page": p["trove_page"], "text": normalize_text(p.get("text") or "")}
            for p in data.get("pages", []) if "trove_page" in p]


def locator_number(locator: str) -> Optional[int]:
    m = re.search(r"\d+", locator or "")
    return int(m.group(0)) if m else None


def place(passage: Dict[str, Any], pages: List[Dict[str, Any]]) -> str:
    quote = normalize_text(passage.get("quote", ""))
    hits = [p["page"] for p in pages if quote and quote in p["text"]]
    if not hits:
        return FLAG
    want = locator_number(passage.get("locator", ""))
    chosen = want if want in hits else hits[0]
    line = "Trove: %s, page %s" % (passage["sourceId"], chosen)
    others = [str(h) for h in hits if h != chosen]
    if others:
        line += " (also p. %s)" % ", ".join(others)
    return line


def run(args: argparse.Namespace) -> int:
    try:
        notes = Path(args.notes).read_text(encoding="utf-8")
        evidence = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("Could not read the show notes or the evidence file.", file=sys.stderr)
        return 1
    passages = {p["id"]: p for p in evidence.get("passages", [])}
    lines = notes.split("\n")
    # Each placeholder belongs to the passage line just above it.
    todo = []
    for i, line in enumerate(lines):
        if line.strip() == PLACEHOLDER:
            m = re.match(r"^- (\S+)", lines[i - 1]) if i > 0 else None
            todo.append((i, passages.get(m.group(1)) if m else None))
    pages_by_source: Dict[str, List[Dict[str, Any]]] = {}
    placed = flagged = 0
    try:
        for i, passage in todo:
            result = FLAG
            if passage is not None:
                sid = passage["sourceId"]
                if sid not in pages_by_source:
                    pages_by_source[sid] = load_pages(sid, args)
                result = place(passage, pages_by_source[sid])
            if result == FLAG:
                flagged += 1
            else:
                placed += 1
            lines[i] = "  " + result
        if todo:
            with open(args.notes, "w", encoding="utf-8", newline="") as fh:
                fh.write("\n".join(lines))
    except (LocateError, OSError) as exc:
        print("Could not finish: %s." % exc, file=sys.stderr)
        return 1
    print(json.dumps({"placed": placed, "flagged": flagged}))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Fill exact Trove pages into podcast show notes.")
    ap.add_argument("notes")
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--pages-dir")
    ap.add_argument("--aw", help="path to an aw file or a command line (default: the plugin's bin/aw)")
    ap.add_argument("--run")
    ap.add_argument("--project-dir")
    ap.add_argument("--data-dir")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
