#!/usr/bin/env python3
"""Fill the exact Trove page into a podcast's show notes.

Usage: locate.py <show-notes.md> --evidence <evidence.json> [--pages-dir DIR] [--aw PATH-OR-CMD] [--run ID]
                 [--project-dir P] [--data-dir D]

render.py ends the line under each quoted passage with a hidden `<!-- locate:<id> <language> <title> -->`. For each
one this finds the quote on the pages of its source and writes `Trove: <title>, page <N>` in the episode's
language, or adds a flag when the quote is not there. The evidence's own citation is kept, as "cited as", only
when it does not name that page. Older notes have a bare `<!-- locate -->` line under `- <id> (...)`; those are
still filled with `Trove: <sourceId>, page <N>`.
Pages come from `--pages-dir/<sourceId>.json` (the shape `aw library read` prints) or from `aw library read`.
With aw it reads only the pages the evidence cites: the page in the locator first, then the pages within two of
it, at most five pages per call (aw returns about 20 KB per call and lists the unread rest as missing_pages, which
are asked for again in smaller ranges). A locator without a page number is flagged.
`aw` is the plugin's own bin/aw (two folders above this script) unless --aw names another one: a path to an
aw file (which may contain spaces) or a command line.
The file is replaced in one step, only after every quote was looked up. A sourceId that is not a plain id (or whose
pages file is not directly inside --pages-dir) stops the run.
Running it again on a filled file changes nothing. Prints {"placed": n, "flagged": m}.
Exit codes: 0 done (flags are visible in the file), 1 could not read or write something.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent / "workers"))
import procs  # noqa: E402

PLACEHOLDER = "<!-- locate -->"
NEIGHBOURS = 2   # pages searched on each side of the cited page before a quote is flagged
MAX_RANGE = 5    # most pages asked of aw in one call
FLAG = "\u26a0 could not place this quote in the source; check it by hand"
# The fixed words of the show notes, per episode language.
LABELS = {
    "en": {"segments": "Segments", "sources": "Sources", "page": "page", "also": "also p.", "cited": "cited as",
           "untitled": "Untitled source", "flag": FLAG,
           "no_quotes": "The quotes are not shown here: the notes were made without the evidence file."},
    "he": {"segments": "\u05e4\u05e8\u05e7\u05d9\u05dd", "sources": "\u05de\u05e7\u05d5\u05e8\u05d5\u05ea",
           "page": "\u05e2\u05de\u05d5\u05d3", "also": "\u05d2\u05dd \u05d1\u05e2\u05de\u05f3",
           "cited": "\u05e6\u05d5\u05d9\u05df \u05db\u05da", "untitled": "\u05de\u05e7\u05d5\u05e8 \u05dc\u05dc\u05d0 \u05e9\u05dd",
           "flag": "\u26a0 \u05dc\u05d0 \u05d4\u05e6\u05dc\u05d7\u05e0\u05d5 \u05dc\u05de\u05e6\u05d5\u05d0 \u05d0\u05ea \u05d4\u05e6\u05d9\u05d8\u05d5\u05d8 \u05d1\u05de\u05e7\u05d5\u05e8; \u05d9\u05e9 \u05dc\u05d1\u05d3\u05d5\u05e7 \u05d9\u05d3\u05e0\u05d9\u05ea",
           "no_quotes": "\u05d4\u05e6\u05d9\u05d8\u05d5\u05d8\u05d9\u05dd \u05d0\u05d9\u05e0\u05dd \u05de\u05d5\u05e6\u05d2\u05d9\u05dd \u05db\u05d0\u05df: \u05d4\u05d4\u05e2\u05e8\u05d5\u05ea \u05e0\u05d5\u05e6\u05e8\u05d5 \u05dc\u05dc\u05d0 \u05e7\u05d5\u05d1\u05e5 \u05d4\u05e8\u05d0\u05d9\u05d5\u05ea."},
}
_MARKER = re.compile(r"<!-- locate:([^ >]*) (he|en) ([^ >]*) -->\s*$")
_PLAIN_ID = re.compile(r"[A-Za-z0-9_.#:-]+")  # PLAIN_ID in src/cli/src/library/backends.ts


# Citations such as "p. 12", "pp. 3-4", "Printed page 40" or "Trove page 40"; anything else is free text.
_PAGE_CITATION = re.compile(r"(printed |trove )?(?:pages?|pp?\.)\s*(\d+(?:\s*[-\u2013\u2014]\s*\d+)?)", re.I)


def worded_locator(locator: str, language: str) -> str:
    """The evidence's citation as the reader sees it: in Hebrew notes a known page form is worded in Hebrew."""
    m = _PAGE_CITATION.fullmatch(locator.strip()) if language == "he" else None
    if not m:
        return locator
    kind, number = (m.group(1) or "").strip().lower(), m.group(2)
    word = "\u05e2\u05de\u05d5\u05d3\u05d9\u05dd" if re.search(r"\D", number) else LABELS["he"]["page"]
    if kind == "printed":
        return "%s \u05de\u05e7\u05d5\u05e8\u05d9 %s" % (word, number)
    return "%s %s%s" % (word, number, " \u05d1-Trove" if kind == "trove" else "")


def plain(text: str) -> str:
    """Text on one line with no control characters, so a title cannot send the terminal codes or start a line.
    The marks that direct Hebrew text stay."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "", " ".join(text.split()))


def md_text(text: str) -> str:
    """Text for one Markdown line: whitespace collapsed, and nothing in it starts formatting, a tag or a comment."""
    text = re.sub(r"([\\`*_\[\]#~])", r"\\\1", plain(text))
    return re.sub(r"&(?=\w+;)", "&amp;", text).replace("<", "&lt;")


def _hide(text: str) -> str:
    """Percent-encode what could end a comment or split its fields; `unquote` gives the text back exactly."""
    return re.sub(r"[%<>\s-]", lambda m: "".join("%%%02X" % b for b in m.group(0).encode("utf-8")), text)


def marker(passage_id: str, language: str, title: str) -> str:
    """The hidden placeholder render.py puts in the notes. ``title`` is the source's, or "" when it has none."""
    return "<!-- locate:%s %s %s -->" % (_hide(passage_id), language, _hide(title))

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


# How aw words its own time limits (src/cli/src/library/exec.ts and backends.ts).
AW_TIMED_OUT = ("did not answer within", "took too long")


class LocateError(Exception):
    pass


def aw_limit_seconds() -> float:
    """Longer than aw's own limit on one page read, so that aw gives up first and stops what it started."""
    total = json.loads(procs.BUNDLED.read_text(encoding="utf-8"))["library"]["timeoutMs"]["readTotal"]
    return total / 1000.0 + procs.limits()["awMarginSeconds"]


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
    if target.suffix == ".py":
        return [sys.executable, str(target)]
    node = shutil.which("node")
    if node and _is_node_script(target):
        return [node, str(target)]
    return [str(target)]


def check_source_id(source_id: Any) -> None:
    """Refuse a sourceId that is not a plain id: it becomes a file name and an aw argument. No leading "-" (it
    would read as an option) and no drive letter."""
    if (not isinstance(source_id, str) or not _PLAIN_ID.fullmatch(source_id) or source_id in (".", "..")
            or source_id.startswith("-") or re.match(r"[A-Za-z]:", source_id)):
        raise LocateError("the evidence file names a source in a way that is not allowed, so nothing was changed")


def _aw_read(source_id: str, args: argparse.Namespace, first: int, last: int) -> Dict[str, Any]:
    check_source_id(source_id)
    spec = str(first) if first == last else "%d-%d" % (first, last)
    cmd = aw_command(args.aw) + ["library", "read", "--source", source_id, "--pages", spec]
    if args.run:
        cmd += ["--run", args.run]
    if args.project_dir:
        cmd += ["--project-dir", args.project_dir]
    if args.data_dir:
        cmd += ["--data-dir", args.data_dir]
    done = procs.run(cmd, total_s=aw_limit_seconds(), check=True, text=False)
    return json.loads(done.stdout.decode("utf-8"))


def _page_list(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{"page": p["trove_page"], "text": normalize_text(p.get("text") or "")}
            for p in data.get("pages", []) if "trove_page" in p]


def load_pages(source_id: str, args: argparse.Namespace) -> List[Dict[str, Any]]:
    """Every page of a source from `--pages-dir/<sourceId>.json`."""
    check_source_id(source_id)
    folder = Path(args.pages_dir)
    path = folder / (source_id + ".json")
    try:
        if path.resolve().parent != folder.resolve():
            raise LocateError("a pages file points outside the pages folder, so nothing was changed")
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise LocateError("could not read the pages file for %s" % source_id)
    return _page_list(data)


class AwPages:
    """The pages of one source, read from aw on demand and kept. A page aw cannot give is remembered as absent."""

    def __init__(self, source_id: str, args: argparse.Namespace) -> None:
        self.source_id = source_id
        self.args = args
        self.text: Dict[int, str] = {}
        self.absent: Set[int] = set()
        self.worked = False

    def ensure(self, wanted: List[int]) -> None:
        todo = sorted({n for n in wanted if n >= 1 and n not in self.text and n not in self.absent})
        i = 0
        while i < len(todo):
            j = i
            while j + 1 < len(todo) and todo[j + 1] == todo[j] + 1 and j + 1 - i < MAX_RANGE:
                j += 1
            self.fetch(todo[i], todo[j])
            i = j + 1

    def fetch(self, first: int, last: int) -> None:
        try:
            data = _aw_read(self.source_id, self.args, first, last)
        except procs.ProcTimeout as exc:  # never "no such page": stop and say so
            raise LocateError("reading the pages of %s with aw took longer than %s"
                              % (self.source_id, procs.duration(exc.seconds)))
        except (OSError, ValueError, procs.ProcFailed) as exc:
            if any(words in getattr(exc, "stderr", "") for words in AW_TIMED_OUT):  # aw's own limit: also never "no such page"
                raise LocateError("reading the pages of %s took too long" % self.source_id)
            if first == last and self.worked:
                self.absent.add(first)  # most likely past the end of the book
                return
            raise LocateError("could not read the pages of %s with aw" % self.source_id)
        self.worked = True
        for p in _page_list(data):
            self.text[p["page"]] = p["text"]
        missing = sorted(n for n in range(first, last + 1) if n not in self.text)
        if not missing:
            return
        if first == last:
            self.absent.add(first)
            return
        start = 0
        while start < len(missing):
            end = start
            while end + 1 < len(missing) and missing[end + 1] == missing[end] + 1:
                end += 1
            c, d = missing[start], missing[end]
            if (c, d) == (first, last):
                mid = (c + d) // 2  # nothing came back: ask for less
                self.fetch(c, mid)
                self.fetch(mid + 1, d)
            else:
                self.fetch(c, d)
            start = end + 1


def locator_number(locator: str) -> Optional[int]:
    m = re.search(r"\d+", locator or "")
    return int(m.group(0)) if m else None


Found = Optional[Tuple[int, List[int]]]  # the page chosen and every page that holds the quote


def place(passage: Dict[str, Any], pages: List[Dict[str, Any]]) -> Found:
    """Place a quote among all the pages of its source (the --pages-dir path)."""
    quote = normalize_text(passage.get("quote", ""))
    hits = [p["page"] for p in pages if quote and quote in p["text"]]
    if not hits:
        return None
    want = locator_number(passage.get("locator", ""))
    return (want if want in hits else hits[0]), hits


def place_near(passage: Dict[str, Any], source: AwPages) -> Found:
    """Place a quote on the cited page, else on a page within NEIGHBOURS of it; no page number in the locator: none."""
    quote = normalize_text(passage.get("quote", ""))
    want = locator_number(passage.get("locator", ""))
    if not quote or want is None:
        return None
    order = [want]
    for d in range(1, NEIGHBOURS + 1):
        order += [want - d, want + d]
    order = [n for n in order if n >= 1]
    for step in (order[:1], order[1:]):  # the cited page first; its neighbours only when it does not hold the quote
        source.ensure(step)
        hits = [n for n in order if n in source.text and quote in source.text[n]]
        if hits:
            return (want if want in hits else hits[0]), sorted(hits)
    return None


def _line(name: str, found: Tuple[int, List[int]], words: Dict[str, str]) -> str:
    chosen, hits = found
    line = "Trove: %s, %s %s" % (name, words["page"], chosen)
    others = [str(h) for h in hits if h != chosen]
    if others:
        line += " (%s %s)" % (words["also"], ", ".join(others))
    return line


def old_line(passage: Optional[Dict[str, Any]], found: Found) -> str:
    """The line that replaces a bare placeholder of older notes."""
    if passage is None or found is None:
        return "  " + FLAG
    return "  " + _line(passage["sourceId"], found, LABELS["en"])


def new_line(line: str, mark: Any, passage: Optional[Dict[str, Any]], found: Found) -> str:
    """The line holding a placeholder, filled: the page replaces it; a flag is added to what it already says."""
    words = LABELS[mark.group(2)]
    if passage is None or found is None:
        kept = line[:mark.start()].rstrip()
        return "%s \u2014 %s" % (kept, words["flag"]) if kept else words["flag"]
    start = re.match(r"\s*(?:- )?", line).group(0)
    filled = start + _line(md_text(unquote(mark.group(3))) or words["untitled"], found, words)
    locator = passage.get("locator", "")
    if locator and locator_number(locator) != found[0]:
        filled += "; %s: %s" % (words["cited"], md_text(worded_locator(locator, mark.group(2))))
    return filled


def write_atomically(path: str, text: str) -> None:
    """Replace the file in one step: a temporary file beside it, then a rename over it."""
    target = Path(path).resolve()
    handle, temp = tempfile.mkstemp(dir=str(target.parent), prefix=".show-notes-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        shutil.copymode(str(target), temp)
        os.replace(temp, str(target))
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def run(args: argparse.Namespace) -> int:
    try:
        notes = Path(args.notes).read_text(encoding="utf-8")
        evidence = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("Could not read the show notes or the evidence file.", file=sys.stderr)
        return 1
    passages = {p["id"]: p for p in evidence.get("passages", [])}
    lines = notes.split("\n")
    todo: List[Tuple[int, Any, Optional[Dict[str, Any]]]] = []  # line number, placeholder (None: old), passage
    for i, line in enumerate(lines):
        mark = _MARKER.search(line)
        if mark:
            todo.append((i, mark, passages.get(unquote(mark.group(1)))))
        elif line.strip() == PLACEHOLDER:  # older notes: it belongs to the passage line just above it
            m = re.match(r"^- (\S+)", lines[i - 1]) if i > 0 else None
            todo.append((i, None, passages.get(m.group(1)) if m else None))
    pages_by_source: Dict[str, List[Dict[str, Any]]] = {}
    aw_by_source: Dict[str, AwPages] = {}
    placed = flagged = 0
    try:
        for i, mark, passage in todo:
            found: Found = None
            if passage is not None:
                sid = passage.get("sourceId")
                check_source_id(sid)
                if args.pages_dir:
                    if sid not in pages_by_source:
                        pages_by_source[sid] = load_pages(sid, args)
                    found = place(passage, pages_by_source[sid])
                else:
                    if sid not in aw_by_source:
                        aw_by_source[sid] = AwPages(sid, args)
                    found = place_near(passage, aw_by_source[sid])
            if found is None:
                flagged += 1
            else:
                placed += 1
            lines[i] = old_line(passage, found) if mark is None else new_line(lines[i], mark, passage, found)
        if todo:
            write_atomically(args.notes, "\n".join(lines))
    except LocateError as exc:
        print("Could not finish: %s." % exc, file=sys.stderr)
        return 1
    except OSError:
        print("Could not write the show notes, so they were not changed. Close any program that has them open and "
              "run again.", file=sys.stderr)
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
    return procs.stoppable(lambda: run(ap.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
