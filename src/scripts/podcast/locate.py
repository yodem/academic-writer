#!/usr/bin/env python3
"""Fill the exact Trove page into a podcast's show notes.

Usage: locate.py <show-notes.md> --evidence <evidence.json> [--pages-dir DIR] [--aw PATH-OR-CMD] [--run ID]
                 [--project-dir P] [--data-dir D]

render.py writes one `<!-- locate -->` line after each quoted passage. For each one this finds the quote
on the pages of its source and writes `Trove: <sourceId>, page <N>`, or a flag when the quote is not there.
Pages come from `--pages-dir/<sourceId>.json` (the shape `aw library read` prints) or from `aw library read`.
With aw it reads only the pages the evidence cites: the page in the locator first, then the pages within two of
it, at most five pages per call (aw returns about 20 KB per call and lists the unread rest as missing_pages, which
are asked for again in smaller ranges). A locator without a page number is flagged.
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
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

sys.path.insert(0, str(Path(__file__).resolve().parent / "workers"))
import procs  # noqa: E402

PLACEHOLDER = "<!-- locate -->"
NEIGHBOURS = 2   # pages searched on each side of the cited page before a quote is flagged
MAX_RANGE = 5    # most pages asked of aw in one call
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


def _aw_read(source_id: str, args: argparse.Namespace, first: int, last: int) -> Dict[str, Any]:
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
    path = Path(args.pages_dir) / (source_id + ".json")
    try:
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


def place(passage: Dict[str, Any], pages: List[Dict[str, Any]]) -> str:
    """Place a quote among all the pages of its source (the --pages-dir path)."""
    quote = normalize_text(passage.get("quote", ""))
    hits = [p["page"] for p in pages if quote and quote in p["text"]]
    if not hits:
        return FLAG
    want = locator_number(passage.get("locator", ""))
    chosen = want if want in hits else hits[0]
    return _line(passage, chosen, hits)


def _line(passage: Dict[str, Any], chosen: int, hits: List[int]) -> str:
    line = "Trove: %s, page %s" % (passage["sourceId"], chosen)
    others = [str(h) for h in hits if h != chosen]
    if others:
        line += " (also p. %s)" % ", ".join(others)
    return line


def place_near(passage: Dict[str, Any], source: AwPages) -> str:
    """Place a quote on the cited page, else on a page within NEIGHBOURS of it; no page number in the locator: flag."""
    quote = normalize_text(passage.get("quote", ""))
    want = locator_number(passage.get("locator", ""))
    if not quote or want is None:
        return FLAG
    order = [want]
    for d in range(1, NEIGHBOURS + 1):
        order += [want - d, want + d]
    order = [n for n in order if n >= 1]
    for step in (order[:1], order[1:]):  # the cited page first; its neighbours only when it does not hold the quote
        source.ensure(step)
        hits = [n for n in order if n in source.text and quote in source.text[n]]
        if hits:
            chosen = want if want in hits else hits[0]
            return _line(passage, chosen, sorted(hits))
    return FLAG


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
    aw_by_source: Dict[str, AwPages] = {}
    placed = flagged = 0
    try:
        for i, passage in todo:
            result = FLAG
            if passage is not None:
                sid = passage["sourceId"]
                if args.pages_dir:
                    if sid not in pages_by_source:
                        pages_by_source[sid] = load_pages(sid, args)
                    result = place(passage, pages_by_source[sid])
                else:
                    if sid not in aw_by_source:
                        aw_by_source[sid] = AwPages(sid, args)
                    result = place_near(passage, aw_by_source[sid])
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
    return procs.stoppable(lambda: run(ap.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
