#!/usr/bin/env python3
"""Check a finished review run from the outside.

    python3 tests/check_review_run.py PROJECT_FOLDER

A script, not a test file. PROJECT_FOLDER is the project of the run: the original article (Word or
markdown), its review copies, and .academic-helper/reviews/<article>/events.jsonl. For every review folder:

- rejecting every suggestion in the last review copy gives the text of the original, notes included;
- every comment that is in the Word file has an outcome, and at least one of them is the author's own, answered
  by revise. What was kept out of Word (doubted, small points in the report) needs none, and neither does a keep note;
- every comment and reply that a person wrote in the last copy was read, and every reply got an answer;
- each of the six reviewers finished, or is recorded as not run with a reason, in every chapter reviewed.

It is for a run in which nobody accepted a suggestion. It reads Word files with code of its own, not with
the code of the plugin. Exit 0: all good. Exit 1: something is wrong. Exit 2: this is not a finished run.
"""
import json
import re
import sys
import unicodedata
import zipfile
from pathlib import Path
from xml.etree import ElementTree

REVIEWERS = ("logic", "flow", "citations", "hebrew", "grammar", "proofread")
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
LETTERS = {W + "tab": "\t", W + "br": "\n", W + "cr": "\n", W + "noBreakHyphen": "\u2011", W + "softHyphen": "\u00ad"}
AFTER_OUTCOME = {"suggest": "suggested", "answer": "answered", "ask-author": "needs-author", "decline": "declined"}


class NotARun(Exception):
    """The folder does not hold what a finished run leaves behind."""


# ---------------------------------------------------------------- Word files, every suggestion rejected

def rejected_text(node):
    """Text of a paragraph without what was inserted and with what was deleted; note marks are kept as marks."""
    out = []
    for child in node:
        if child.tag in (W + "ins", W + "moveTo", W + "pPr", W + "rPr", MC + "Fallback", W + "p"):
            continue
        if child.tag in (W + "t", W + "delText"):
            out.append(child.text or "")
        elif child.tag in LETTERS:
            out.append(LETTERS[child.tag])
        elif child.tag in (W + "footnoteReference", W + "endnoteReference"):
            out.append("[note]")
        else:
            out.append(rejected_text(child))
    return "".join(out)


def rejected_paragraphs(root):
    out, joined = [], False
    for p in root.iter(W + "p"):
        text = rejected_text(p)
        if joined:
            out[-1] += text
        else:
            out.append(text)
        joined = p.find("%spPr/%srPr/%sins" % (W, W, W)) is not None  # an inserted paragraph end: the next one belongs here
    return out


def read_word(path):
    """{'body': paragraphs, 'notes': paragraphs}, and how many tracked changes the file holds."""
    parts, changes = {"body": [], "notes": []}, 0
    try:
        with zipfile.ZipFile(path) as word:
            for name, kind in (("word/document.xml", "body"), ("word/footnotes.xml", "notes"), ("word/endnotes.xml", "notes")):
                if name not in word.namelist():
                    continue
                root = ElementTree.fromstring(word.read(name))
                changes += sum(1 for el in root.iter() if el.tag in (W + "ins", W + "del"))
                if kind == "body":
                    parts[kind] += rejected_paragraphs(root)
                    continue
                for note in root:
                    if note.get(W + "type") not in ("separator", "continuationSeparator", "continuationNotice"):
                        parts[kind] += rejected_paragraphs(note)
    except (OSError, zipfile.BadZipFile, ElementTree.ParseError) as error:
        raise NotARun("cannot read %s: %s" % (path.name, error))
    return parts, changes


def read_markdown(path):
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    notes = dict(re.findall(r"(?m)^\[\^([^\]]+)\]:[ \t]*(.*)$", text))
    body = re.sub(r"(?m)^\[\^[^\]]+\]:.*$", "", text)
    order = re.findall(r"\[\^([^\]]+)\]", body)
    body = re.sub(r"\[\^[^\]]+\]", "[note]", body)
    return {"body": re.split(r"\n\s*\n", body), "notes": [notes.get(n, "") for n in order]}


def simple(paragraphs, markdown):
    """Nothing is forgiven between two Word files. Against markdown, its marks, line breaks and empty lines are."""
    lines = [unicodedata.normalize("NFC", p) for p in paragraphs]
    if not markdown:
        return lines
    lines = [re.sub(r"[*_`]", "", re.sub(r"^\s*(#+|>|[-*])\s+", "", p)) for p in lines]
    lines = [" ".join(p.split()) for p in lines]
    return [p for p in lines if p]


def text_problems(original, last):
    copy, changes = read_word(last)
    markdown = original.suffix.lower() != ".docx"
    source = read_markdown(original) if markdown else read_word(original)[0]
    out = []
    for part in ("body", "notes"):
        was, now = simple(source[part], markdown), simple(copy[part], markdown)
        if was == now:
            continue
        at = next((i for i, (a, b) in enumerate(zip(was, now)) if a != b), min(len(was), len(now)))
        out.append("rejecting every suggestion in %s does not give the original text: %s, paragraph %d" % (last.name, part, at + 1))
    return out, changes


def person_comments(path, ours):
    """(author, text) of every comment and reply in the file that nobody of `ours` signed."""
    with zipfile.ZipFile(path) as word:
        if "word/comments.xml" not in word.namelist():
            return []
        root = ElementTree.fromstring(word.read("word/comments.xml"))
    return [(c.get(W + "author", ""), words("\n".join("".join((t.text or "") if t.tag == W + "t" else LETTERS.get(t.tag, "") for t in p.iter()) for p in c.iter(W + "p"))))
            for c in root.iter(W + "comment") if c.get(W + "author", "") not in ours]


def words(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


# ---------------------------------------------------------------- the store

def read_events(folder):
    events, seen = [], set()
    for line in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue  # a command stopped in the middle leaves a cut line
        if isinstance(event, dict) and event.get("id") not in seen:
            seen.add(event.get("id"))
            events.append(event)
    return events


def state_of(events):
    comments, files, runs = {}, [], {}
    for e in events:
        kind = e["type"]
        if kind == "added":
            comments.setdefault(e["comment"]["id"], dict(e["comment"], answered=False, written=False, lost=False, asks=False,
                                                                    word=e["comment"]["reviewer"] == "author"))
        elif kind == "responded":
            for outcome in e["outcomes"]:
                if outcome["id"] in comments:
                    comments[outcome["id"]].update(status=AFTER_OUTCOME[outcome["outcome"]], answered=True, written=False, asks=False)
        elif kind == "marked":
            files.append(e["file"])
            done = {i["id"] for i in e["written"] if i["revisionIds"]}
            for item in e["written"]:
                if item["wordId"] is not None and item["id"] in comments:
                    comments[item["id"]]["word"] = True
            for i in done & set(comments):
                comments[i]["written"] = True
                if comments[i]["status"] == "open":
                    comments[i]["status"] = "suggested"
            for item in e["skipped"]:
                comment = comments.get(item["id"])
                if comment and item["what"] == "suggestion" and item["id"] not in done and comment["status"] in ("open", "suggested"):
                    comment["status"] = "needs-author" if item["reason"] == "note-edit" else "open"
        elif kind == "file":
            files.append(e["file"])
        elif kind == "reviewer":
            runs[(e["reviewer"], e.get("chapter"))] = e
        elif e.get("comment") in comments:
            comment = comments[e["comment"]]
            if kind == "status":
                comment.update(status=e["status"], reason=e.get("reason"))
            elif kind == "reply" and not e["reply"]["own"]:
                comment["asks"] = True
            elif kind == "anchor":
                comment["lost"] = e["anchor"] is None
    return comments, files, runs


def comment_problems(comments):
    out = []
    for c in comments.values():
        if not c["word"]:
            continue
        name = "%s (%s)" % (c["id"], c["reviewer"])
        if c["asks"] and c.get("reason") != "removed in Word":  # the author may take a thread away
            out.append("a reply of the author under %s got no answer" % name)
        if c["status"] == "orphaned" or c["lost"]:
            out.append("%s lost its place in the text" % name)
        elif c["status"] == "open":
            if c["kind"] == "problem":
                out.append("%s has no outcome" % name)
        elif c["status"] == "suggested" and not c["written"]:
            out.append("the suggestion of %s was never written into the Word file" % name)
    if not any(c["reviewer"] == "author" and c["answered"] for c in comments.values()):
        out.append("no comment of the author got an outcome from revise")
    return out


def unread_problems(events, last):
    """What a person wrote in the last copy and the store does not hold."""
    ours, held = set(), set()
    for e in events:
        if e["type"] == "marked":
            ours |= {i["author"] for i in e["written"]}
        elif e["type"] == "added" and e["comment"]["reviewer"] == "author":
            held |= {words(one["body"]) for one in [e["comment"]] + e["comment"].get("replies", [])}
        elif e["type"] == "reply":
            held.add(words(e["reply"]["body"]))
        elif e["type"] == "edited":
            held.add(words(e["body"]))
    return ["what %s wrote in a comment in %s was never read" % (author or "somebody", last.name) for author, text in person_comments(last, ours) if text and text not in held]


def reviewer_problems(runs):
    out, chapters = [], {chapter for _, chapter in runs if chapter is not None}
    for reviewer in REVIEWERS:
        mine = {chapter: e for (name, chapter), e in runs.items() if name == reviewer}
        if not mine:
            out.append("the %s reviewer never ran and there is no reason for it" % reviewer)
            continue
        for chapter, e in mine.items():
            where = "" if chapter is None else " in chapter %s" % chapter
            if e["state"] == "started":
                out.append("the %s reviewer started and did not finish%s" % (reviewer, where))
            elif e["state"] == "failed" and not (e.get("reason") or "").strip():
                out.append("the %s reviewer did not run%s and gives no reason" % (reviewer, where))
        if None not in mine:
            out += ["the %s reviewer skipped chapter %s" % (reviewer, c) for c in sorted(chapters - set(mine))]
    return out


# ---------------------------------------------------------------- one review folder

def find_original(project, files):
    """The Word file or the markdown file the first review started from, beside the last copy."""
    for ref in files:
        if ref["round"] == 0:
            path = project / ref["path"]
            if path.is_file():
                return path
    last = project / files[-1]["path"]
    stem = re.sub(r"\.review-\d+$", "", last.stem)
    for ending in (".docx", ".md", ".markdown"):
        path = last.with_name(stem + ending)
        if path.is_file():
            return path
    raise NotARun("the original of %s is missing" % last.name)


def check(project, folder):
    events = read_events(folder)
    comments, files, runs = state_of(events)
    copies = [f for f in files if f["round"] > 0]
    if not copies or not (project / copies[-1]["path"]).is_file():
        raise NotARun("%s: there is no review copy" % folder.name)
    last = project / copies[-1]["path"]
    problems, changes = text_problems(find_original(project, files), last)
    if not changes and any(c["written"] and c["status"] == "suggested" for c in comments.values()):
        problems.append("%s holds no suggestion although the record says it does" % last.name)
    return problems + comment_problems(comments) + unread_problems(events, last) + reviewer_problems(runs), len(comments), changes


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    project, failed = Path(argv[0]), False
    try:
        folders = sorted(p.parent for p in (project / ".academic-helper" / "reviews").glob("*/events.jsonl"))
        if not folders:
            raise NotARun("no review folder under %s" % project)
        for folder in folders:
            problems, comments, changes = check(project, folder)
            for problem in problems:
                print("FAIL %s: %s" % (folder.name, problem))
            failed = failed or bool(problems)
            if not problems:
                print("ok %s: %d comments, %d tracked changes" % (folder.name, comments, changes))
    except (NotARun, KeyError, TypeError, OSError) as error:
        print("cannot check: %s" % (error if isinstance(error, NotARun) else repr(error)), file=sys.stderr)
        return 2
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
