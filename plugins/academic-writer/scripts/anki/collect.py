#!/usr/bin/env python3
"""Gather one lesson for Anki cards: rebuild its paragraphs, clean its lecture and write the pack.

    collect.py status <course> [--term T] [--data-dir D] [--project-dir P]
    collect.py lesson <course> --lesson N [--split PARA:SENTENCE]... [--join PARA]...
    collect.py sentences <course> --lesson N [--out PATH]
    collect.py topics <course> --lesson N --starts FILE|-

Paragraphs come from the Trove page text; the reading's PDF, when there is one and PyMuPDF is installed, says
where they break. --split and --join answer the pack's uncertainBreaks and are remembered in breaks-<n>.json.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import deck

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "courses"))

# --- page text ------------------------------------------------------------------------------------

# A marker is a whole line. The number is the printed page; anything else it names is no page.
MARKERS = (re.compile(r"# Printed page (\d+|[ivxlc]+|\(unnumbered, PDF p\. \d+\))"), re.compile(r"\[עמ['׳] (\d+)\]"))
SCAN_HEADERS = (re.compile(r"#+ .+ · סריקה \d+.*"), re.compile(r"> Load this page when.*"))
BARE_NUMBER = re.compile(r"\[?\s*\d{1,4}\s*\]?")
ENDS = re.compile(r"[.!?…][\"”'’)\]]*$")
OPENS = re.compile(r"[\"“'(\[–—-]*\s*[A-Zא-ת0-9]")
LINE_HYPHEN = re.compile(r"\w-$")
NOTE_MARK = re.compile(r"[*†‡^]{1,3}|\d{1,2}|[a-z]")  # a footnote's mark on a line of its own
RAISED_MARK = re.compile(r"(\S*[.,;:!?\"”'’)])([*†‡^]{1,3})(?!\w)")  # one the PDF sets at full size

# Break certainty before a line.
YES, NO, ASK_SPLIT, ASK_JOIN = "yes", "no", "ask-split", "ask-join"
INDENT, CENTRED = 5.0, 25.0  # points

SENTENCE_END = re.compile(r"[.!?…][\"”'’)\]]*(?=\s+[\"“(\[]?(?:[-–—]\s*)?[A-Zא-ת0-9])")
ABBREVIATIONS = {"e.g", "i.e", "cf", "p", "pp", "vs", "mr", "mrs", "dr", "st", "ed", "trans", "vol", "no", "ibid",
                 "עמ'", "עמ׳"}


def split_sentences(text: str) -> List[str]:
    out, start = [], 0
    for match in SENTENCE_END.finditer(text):
        before = text[start:match.start()].split()
        word = before[-1].lstrip("([\"“") if before else ""
        if text[match.start()] == "." and (word.lower() in ABBREVIATIONS or (len(word) == 1 and word.isalpha())):
            continue
        out.append(text[start:match.end()].strip())
        start = match.end()
    out.append(text[start:].strip())
    return [sentence for sentence in out if sentence]


def _key(text: str) -> str:
    """Letters and digits only, for matching a page line to a PDF line."""
    return "".join(c for c in unicodedata.normalize("NFKD", text).lower() if c.isalnum())


def _marker(line: str) -> Optional[Tuple[Optional[str]]]:
    for pattern in MARKERS:
        found = pattern.fullmatch(line)
        if found:
            value = found.group(1)
            return (None if value.startswith("(") else value,)
    return None


def _segments(text: str, removed: list, number: int) -> List[dict]:
    """A Trove page as runs of lines under one marker, in page order where a spread lists them backwards."""
    segments: List[dict] = [{"page": None, "lines": []}]
    blank = False
    for raw in text.splitlines():
        line = raw.strip()
        marker = _marker(line)
        if marker:
            segments.append({"page": marker[0], "lines": []})
        elif not line:
            blank = True
            continue
        elif any(p.fullmatch(line) for p in SCAN_HEADERS):
            removed.append((number, line))
        else:
            segments[-1]["lines"].append({"text": line, "blank": blank and bool(segments[-1]["lines"])})
        blank = False
    head, rest = segments[0], segments[1:]
    if len(rest) > 1 and all(s["page"] and s["page"].isdigit() for s in rest):
        rest.sort(key=lambda s: int(s["page"]))
    return [s for s in [head] + rest if s["lines"]]


def _running_heads(layout: Optional[list], pages: Dict[int, str]) -> set:
    """Top lines that repeat from page to page: in the PDF on three pages, without one on two pages read."""
    if layout:
        tops = [[l["text"] for l in page["lines"][:2]] for page in layout]
        needed = 3
    else:
        tops = [[l.strip() for l in text.splitlines() if l.strip() and not _marker(l.strip())][:2]
                for text in pages.values()]
        needed = 2
    seen: Dict[str, int] = {}
    for top in tops:
        for key in {re.sub(r"\d", "", _key(line)) for line in top if len(line) < 60 and not ENDS.search(line)}:
            seen[key] = seen.get(key, 0) + 1
    return {key for key, count in seen.items() if key and count >= needed}


# --- PDF layout ------------------------------------------------------------------------------------

def read_pdf_layout(path: Path) -> list:
    """[{"lines": [{text, x0, x1, y0, size, sups}]}] per PDF page. sups are [word before, footnote mark]."""
    try:
        import fitz  # PyMuPDF, optional
    except ImportError:
        raise deck.DeckError("PyMuPDF is not installed (python3 -m pip install --user pymupdf)")
    out = []
    with fitz.open(str(path)) as document:
        for page in document:
            lines = []
            for block in page.get_text("dict")["blocks"]:
                for found in block.get("lines", []):
                    spans = found["spans"]
                    text = "".join(s["text"] for s in spans).strip()
                    if not text:
                        continue
                    size = max(s["size"] for s in spans)
                    sups, before = [], ""
                    for span in spans:
                        mark = span["text"].strip()
                        words = before.split()
                        if (span["size"] < 0.8 * size and (len(mark) == 1 or (len(mark) == 2 and mark.isdigit())) and words and not before[-1].isspace()
                                and words[-1][-1] in ".,;:!?\"”’)"):
                            sups.append([words[-1], mark])
                        before += span["text"]
                    lines.append({"text": text, "x0": found["bbox"][0], "x1": found["bbox"][2],
                                  "y0": found["bbox"][1], "size": size, "sups": sups})
            out.append({"lines": lines})
    return out


def _spellings(lines: List[dict]) -> List[List[str]]:
    """The keys each PDF line may have in the page text, which moves a broken word to one of its two lines."""
    out = [[_key(line["text"])] for line in lines]
    for i, (first, second) in enumerate(zip(lines, lines[1:])):
        if LINE_HYPHEN.search(first["text"]):
            word, _, rest = second["text"].partition(" ")
            out[i].append(_key(first["text"] + word))
            out[i + 1].append(_key(rest))
    return [[key for key in keys if key] for keys in out]


def _note_block(lines: List[dict]) -> set:
    """The lines of the small type at the foot of a PDF page."""
    if not lines:
        return set()
    body = sorted(l["size"] for l in lines)[3 * len(lines) // 4]
    block: set = set()
    for i in sorted(range(len(lines)), key=lambda n: -lines[n]["y0"]):
        line = lines[i]
        if line["size"] < 0.55 * body or (line["size"] > 0.85 * body and BARE_NUMBER.fullmatch(line["text"].strip())):
            continue  # a download stamp or the page number
        if line["size"] > 0.85 * body:
            break
        block.add(i)
    return block


class Layout:
    """Finds each page-text line in the PDF and says how it sits on its page."""

    def __init__(self, pages: list, rtl: bool):
        self.pages, self.rtl = pages, rtl
        self.index: Dict[str, set] = {}
        self.keys = [_spellings(page["lines"]) for page in pages]
        for number, page in enumerate(self.keys):
            for keys in page:
                for key in keys:
                    self.index.setdefault(key, set()).add(number)
        self.used: set = set()

    def match(self, lines: List[dict]) -> None:
        """Set line["pdf"] = (page, line number) on the lines of one Trove page that the PDF has."""
        score: Dict[int, int] = {}
        for line in lines:
            for number in self.index.get(_key(line["text"]), ()):
                score[number] = score.get(number, 0) + 1
        near = [n for n, count in score.items() if count >= min(3, max(score.values()))]
        candidates = [((n, i), key) for n in sorted(near) for i, keys in enumerate(self.keys[n]) for key in keys]
        for line in lines:
            key, best, ratio = _key(line["text"]), None, 0.8
            for at, other in candidates:
                matcher = difflib.SequenceMatcher(None, key, other, autojunk=False)
                if key and matcher.quick_ratio() > ratio and matcher.ratio() > ratio:
                    best, ratio = at, matcher.ratio()
            if best:
                line["pdf"] = best
                self.used.add(best[0])

    def take_notes(self, lines: List[dict]) -> List[dict]:
        """Remove from the end of a Trove page the notes the PDF has at that page's foot, and return them."""
        blocks = {n: _note_block(self.pages[n]["lines"]) for n in {l["pdf"][0] for l in lines if "pdf" in l}}
        text = "".join(_key(self.pages[n]["lines"][i]["text"]) for n, block in sorted(blocks.items())
                       for i in sorted(block))
        count, proven = 0, False
        for line in reversed(lines):
            key, at = _key(line["text"]), line.get("pdf")
            found = bool(at and at[1] in blocks[at[0]]) or (len(key) >= 3 and key in text)
            if not found and not (text and NOTE_MARK.fullmatch(line["text"])):
                break
            count, proven = count + 1, proven or found
        taken = lines[len(lines) - count:] if proven else []
        del lines[len(lines) - len(taken):]
        return self._cut_note(lines, blocks) + taken

    def _cut_note(self, lines: List[dict], blocks: Dict[int, set]) -> List[dict]:
        """A note the page text ran into its last body line, losing that line's hyphen."""
        for number, block in blocks.items():
            for i in block:
                note = self.pages[number]["lines"][i]["text"]
                if lines and len(_key(note)) >= 8 and lines[-1]["text"].endswith(note) and lines[-1]["text"] != note:
                    last, body = lines[-1], lines[-1]["text"][:-len(note)].rstrip()
                    word = body.split()[-1]
                    if any(l["text"].endswith(word + "-") for l in self.pages[number]["lines"]):
                        body, last["restored"] = body + "-", word
                    last["text"] = body
                    return [dict(last, text=note)]
        return []

    def place(self, at: Tuple[int, int]) -> dict:
        lines = self.pages[at[0]]["lines"]
        line = lines[at[1]]
        near = lines[max(0, at[1] - 3):at[1] + 4]  # a skewed scan drifts, so the margin is the neighbours'
        if self.rtl:
            start = max(l["x1"] for l in near) - line["x1"]
            end = line["x0"] - statistics.median(l["x0"] for l in lines)
        else:
            start = line["x0"] - min(l["x0"] for l in near)
            end = statistics.median(l["x1"] for l in lines) - line["x1"]
        gaps = [b["y0"] - a["y0"] for a, b in zip(lines, lines[1:]) if b["y0"] > a["y0"]]
        gap = at[1] > 0 and bool(gaps) and line["y0"] - lines[at[1] - 1]["y0"] > 1.5 * statistics.median(gaps)
        body = statistics.median(l["size"] for l in lines)  # type size differs from one scanned page to the next
        return {"page": at[0], "size": line["size"] - body, "indented": start >= INDENT, "gap": gap,
                "centred": start >= CENTRED and end >= CENTRED}

    def hyphens(self) -> List[Tuple[str, str]]:
        """(wrong, right) spellings of words the PDF breaks at a line end, only where the PDF proves which."""
        inside = " ".join(" ".join(l["text"].split()[:-1] if l["text"].endswith("-") else l["text"].split())
                          for page in self.pages for l in page["lines"]).lower()
        words = {w.strip(".,;:!?\"“”'’()[]") for w in inside.split()}
        out = []
        for number in sorted(self.used):
            lines = self.pages[number]["lines"]
            for first, second in zip(lines, lines[1:]):
                if not LINE_HYPHEN.search(first["text"]):
                    continue
                a = first["text"].split()[-1][:-1].lstrip("\"“'([")
                b = re.match(r"[\w-]*", second["text"]).group(0)
                if not a or not b:
                    continue
                joined, hyphened = a + b, f"{a}-{b}"
                if ("-" in a or hyphened.lower() in words) and joined.lower() not in words:
                    out.append((joined, hyphened))
                elif joined.lower() in words and hyphened.lower() not in words:
                    out.append((hyphened, joined))
        return out

    def footnotes(self) -> List[Tuple[str, str]]:
        out = []
        for number in sorted(self.used):
            lines = self.pages[number]["lines"]
            block = _note_block(lines)
            for i, line in enumerate(lines):
                out += [(word + mark, word) for word, mark in line.get("sups", [])]
                if block and i not in block:  # the page has notes, so a mark after a word points at one
                    out += [(word + mark, word) for word, mark in RAISED_MARK.findall(line["text"])]
        return out


def _repair(text: str, fixes: List[tuple]) -> Tuple[str, list]:
    done = []
    for wrong, right, why in fixes:
        text, count = re.subn(rf"(?<![\w-]){re.escape(wrong)}(?![\w-])", lambda _: right, text)
        done += [{"from": wrong, "to": right, "why": why}] * count
    return text, done


# --- marks and corrections -------------------------------------------------------------------------

MARK, BROKEN = "footnote mark, link or markup", "word broken at a line end"
MARKUP = [(re.compile(pattern), new) for pattern, new in (
    (r"<sup>.*?</sup>", ""), (r"<br\s*/?>", " "), (r"</?(?:sup|sub|i|b|em|strong|span|a)\b[^>]*>", ""),
    (r"\s?\[\\?\^?\d{1,3}\]\([^)]*\)", ""),  # a footnote's link
    (r"\[([^\]]*)\]\([^)]*\)", r"\1"), (r"\s?\(\.\./[^)]*\)", ""), (r"\s?\[\\?\^\d{1,3}\]", ""),
    (r"\s?\$\s*\^?\{?\d{1,3}\}?\s*\$", ""), (r"\s?\^\{?\d{1,3}\}?\^?", ""),
    (r"(?<![\d\s])[¹²³⁰⁴-⁹]+", ""), (r"\\?\*+|[†‡]|__", ""), (r"^#+\s*", ""),
    (r"(?<=\S)\s?•(?=[\s.,;:]|$)", ""),
    # digits glued to a word or to its punctuation; "p.12", "עמ'12" and "ה18" stay
    (r"(?<=[א-ת]{3})\d{1,3}(?=\s|$)", ""),
    (r"(?<=[א-תA-Za-z][.,;!?\"”])(?<!\bp\.)(?<!pp\.)(?<!no\.)(?<!ol\.)(?<!ch\.)\d{1,3}(?=\s|$)", ""))]
STEPHANUS = re.compile(r"\s*(?:\[(\d{2,4}[a-e]?)\]|(?<![\w.])(\d{2,4}[a-e])(?!\w))")


def tidy(text: str, stephanus: bool = False, words: frozenset = frozenset()) -> Tuple[str, list]:
    """The text without footnote signs, link remains and markup, broken words joined; and what was done.

    words are the reading's own words: "gar- den" is joined only when "garden" is one of them. With stephanus,
    the Stephanus numbers go too (the caller reads them first). Text with nothing to remove is returned as is."""
    done: List[dict] = []

    def cut(pattern: Any, new: Any, value: str, why: str) -> str:
        def replace(match: Any) -> str:
            out = new(match) if callable(new) else match.expand(new)
            if out != match.group(0):
                done.append({"from": match.group(0).strip() or match.group(0), "to": out, "why": why})
            return out
        return pattern.sub(replace, value)

    out = cut(re.compile("\u00ad\\s*"), "", text, BROKEN)
    out = cut(re.compile(r"\b([a-z]+)- ([a-z]+)\b"),
              lambda m: m.group(1) + m.group(2) if m.group(1) + m.group(2) in words else m.group(0), out, BROKEN)
    for i, (pattern, new) in enumerate(MARKUP):
        if stephanus and i == len(MARKUP) - 2:  # before the glued digits would take them
            out = STEPHANUS.sub("", out)
        out = cut(pattern, new, out, MARK)
    if out != text:
        out = re.sub(r"  +", " ", re.sub(r"\s+([.,;:?!])", r"\1", out)).strip()
    return out, done


def _stephanus_pages(paragraphs: List[dict], marks: List[tuple]) -> None:
    """Each paragraph's place from the Stephanus numbers: (the numbers in it, whether it opens with one)."""
    if not any(numbers for numbers, _ in marks):
        return
    current = None
    for paragraph, (numbers, opens) in zip(paragraphs, marks):
        start = current
        if numbers:
            first = numbers[0]
            if opens:
                start = first
            elif not start:  # the text before the first number stands on the page before it
                start = str(int(first) - 1) if first.isdigit() else first
            current = numbers[-1]
        paragraph["page"] = start if not current or start == current else f"{start}-{current}"


def set_sentences(paragraph: dict, sentences: List[str]) -> None:
    """New sentences into the paragraph, its text following; in order, so a repeated sentence is not mixed up."""
    text, at, out = paragraph["text"], 0, []
    for old, new in zip(paragraph["sentences"], sentences):
        start = text.index(old, at)
        out += [text[at:start], new]
        at = start + len(old)
    paragraph["text"] = "".join(out) + text[at:]
    paragraph["sentences"] = sentences


def apply_fixes(paragraphs: List[dict], fixes: List[dict]) -> Tuple[int, List[dict]]:
    """Apply stored corrections, in order. (how many, those whose words are no longer there)."""
    done, missed = 0, []
    for fix in fixes:
        ordered = sorted(paragraphs, key=lambda p: p["id"] != fix["para"])
        found = next(((p, i) for p in ordered for i, s in enumerate(p["sentences"]) if s == fix.get("was")), None)
        if not found:  # the source changed around it: the named place, if the wrong words are still there once
            found = next(((p, fix["sentence"] - 1) for p in ordered if p["id"] == fix["para"]
                          and 0 < fix["sentence"] <= len(p["sentences"])), None)
        if not found or found[0]["sentences"][found[1]].count(fix["wrong"]) != 1:
            missed.append(fix)
            continue
        paragraph, at = found
        sentences = list(paragraph["sentences"])
        sentences[at] = sentences[at].replace(fix["wrong"], fix["right"])
        set_sentences(paragraph, sentences)
        done += 1
    return done, missed


# --- paragraphs ------------------------------------------------------------------------------------

def _join(lines: List[dict]) -> str:
    text = ""
    for line in lines:
        text += ("" if not text or LINE_HYPHEN.search(text) else " ") + line["text"]
    return text


def _anchor(work: str, line: dict) -> str:
    return f"{work}|{line['book']}|{line['text']}"


def _break_before(previous: dict, line: dict, short: float, ended: bool) -> str:
    """ended: the text so far closes a sentence. Where it does not, only a heading breaks without asking."""
    a, b = previous["page"], line["page"]
    jump = a and b and a.isdigit() and b.isdigit() and int(b) - int(a) not in (0, 1)
    if line["text"].startswith("#") or previous["text"].startswith("#"):
        return YES
    if line["book"] - previous["book"] > 1 or jump or line["blank"]:
        heading = (previous.get("place") or {}).get("centred") or (line.get("place") or {}).get("centred")
        return YES if ended or heading else ASK_JOIN
    here, there = line.get("place"), previous.get("place")
    if here and there:
        if here["centred"] and there["centred"]:
            return NO
        if here["centred"] or there["centred"]:
            return YES
        if not ended:
            return NO
        if here["indented"] or abs(here["size"] - there["size"]) > 0.75 \
                or (here["gap"] and here["page"] == there["page"]):  # a page's first line sits under its running head
            return YES
        return NO
    if not (ended and OPENS.match(line["text"])):
        return NO
    return ASK_JOIN if len(previous["text"]) < short else ASK_SPLIT


def rebuild(pages: Dict[int, str], layout: Optional[list], work: str, rtl: bool = False, untrusted=(),
            answers: Optional[dict] = None, stephanus: bool = False) -> dict:
    """Paragraphs of one reading. Returns paragraphs, uncertain breaks, their anchors and the lines removed."""
    answers = answers or {}
    heads = _running_heads(layout, pages)
    found = Layout(layout, rtl) if layout else None
    removed: List[tuple] = []
    footnotes: List[tuple] = []
    lines: List[dict] = []
    for number in sorted(pages):
        segments = _segments(pages[number], removed, number)
        for segment in segments:
            body = segment["lines"]
            for i, end in ((0, 0), (0, 0), (-1, 1)):  # two head lines at most, then the foot
                if not body:
                    break
                text = body[i]["text"]
                if BARE_NUMBER.fullmatch(text) or (not end and re.sub(r"\d", "", _key(text)) in heads):
                    removed.append((number, body.pop(i)["text"]))
                    if body:
                        body[0]["blank"] = False
            for line in body:
                line["book"] = number
                line["page"] = None if number in untrusted else segment["page"]
        flat = [line for segment in segments for line in segment["lines"]]
        if found:
            found.match(flat)
            for line in flat:
                if "pdf" in line:
                    line["place"] = found.place(line["pdf"])
            footnotes += [(number, line["page"], line["text"]) for line in found.take_notes(flat)]
        lines += flat

    fixes: List[tuple] = []
    if found:
        fixes = [(a, b, "line-end hyphen, seen in the PDF") for a, b in dict.fromkeys(found.hyphens())]
        fixes += [(a, b, "footnote mark, seen in the PDF") for a, b in dict.fromkeys(found.footnotes())]

    words = frozenset(re.findall(r"[a-z]+", " ".join(pages.values()).lower()))
    short = deck.thresholds()["shortLineRatio"] * statistics.median([len(l["text"]) for l in lines] or [0])
    groups: List[List[dict]] = []
    for i, line in enumerate(lines):
        kind = YES if i == 0 else _break_before(lines[i - 1], line, short,
                                                bool(ENDS.search(tidy(_repair(lines[i - 1]["text"], fixes)[0])[0])))
        anchor = _anchor(work, line)
        if i and anchor in answers.get("split", []):
            kind = YES
        elif i and anchor in answers.get("join", []):
            kind = NO
        line["kind"] = kind
        if kind in (YES, ASK_JOIN):
            groups.append([line])
        else:
            groups[-1].append(line)

    paragraphs, uncertain, anchors, count, heading, marks = [], [], {}, {}, False, []
    for index, group in enumerate(groups):
        first = group[0]
        count[first["book"]] = count.get(first["book"], 0) + 1
        ident = f"{work}-{first['book']}-{count[first['book']]}"
        text, repairs = _repair(_join(group), fixes)
        repairs += [{"from": l["restored"], "to": l["restored"] + "-", "why": "line-end hyphen, seen in the PDF"}
                    for l in group if "restored" in l]
        found_marks = [a or b for a, b in STEPHANUS.findall(text)] if stephanus else []
        opens = bool(stephanus and STEPHANUS.match(text))
        text, cleaned = tidy(text, stephanus, words)
        repairs += cleaned
        if not text:  # a footnote mark on its own
            continue
        marks.append((found_marks, opens))
        numbers = [l["page"] for l in group]
        page = None
        if all(n and re.fullmatch(r"[0-9]+|[ivxlc]+", n) for n in numbers):
            page = numbers[0] if numbers[0] == numbers[-1] else f"{numbers[0]}-{numbers[-1]}"
        following = groups[index + 1][0] if index + 1 < len(groups) else None
        centred = bool(first.get("place") and first["place"]["centred"])
        summary = heading and not centred and bool(following and following.get("place") and following["place"]["gap"])
        heading = centred
        paragraph = {"id": ident, "text": text, "sentences": split_sentences(text), "page": page,
                     "role": "summary" if summary else "body"}
        if repairs:
            paragraph["repairs"] = repairs
        paragraphs.append(paragraph)
        if first["kind"] == ASK_JOIN:
            uncertain.append({"para": ident, "why": "a short line ends before it; join it to the one above?"})
            anchors[ident] = _anchor(work, first)
        if any("place" not in l and (NOTE_MARK.fullmatch(l["text"]) or l["text"].startswith(("* ", "** ")))
               for l in group):
            uncertain.append({"para": ident, "why": "a footnote may be inside this paragraph; check it"})
        for at, line in enumerate(group):
            if line["kind"] == ASK_SPLIT:
                before = tidy(_repair(_join(group[:at]), fixes)[0], stephanus, words)[0]
                sentence = len(split_sentences(before)) + 1
                if sentence <= len(paragraph["sentences"]):
                    uncertain.append({"para": ident, "sentence": sentence,
                                      "why": "a line ends before this sentence; new paragraph?"})
                    anchors[f"{ident}:{sentence}"] = _anchor(work, line)
    if stephanus:
        _stephanus_pages(paragraphs, marks)
    return {"paragraphs": paragraphs, "uncertain": uncertain, "anchors": anchors, "removed": removed,
            "footnotes": footnotes}


# --- lecture ---------------------------------------------------------------------------------------

FILLERS = {"אה", "אמ", "אהה", "אממ", "אהם", "um", "uh", "uhm", "erm"}
LABEL_WORDS = {"סעיף", "בסעיף", "פרק", "בפרק", "חלק", "בחלק", "שאלה", "אות", "נספח", "טור", "סמסטר", "שלב", "מכתב",
               "במכתב", "שיעור", "בשיעור", "מועד", "סוג", "כיתה"}  # "א" after one of these is a number
DOUBLES = {"את", "של", "זה", "זאת", "הוא", "היא", "הם", "אני", "אנחנו", "מה", "על", "גם", "כי", "אם", "עם", "אז", "יש",
           "ה", "ו", "ש", "אבל", "the", "a", "an", "and", "of", "to", "is", "it", "we", "i", "so", "in"}
PUNCTUATION = ".,;:!?…"


def clean_sentence(sentence: str, corrections=()) -> str:
    """Drop the listed fillers and doubled words and correct the listed names. Nothing else changes."""
    kept: List[str] = []
    for i, token in enumerate(sentence.split()):
        core = token.rstrip(PUNCTUATION)
        tail = token[len(core):]
        filler = core.lower() in FILLERS or (core == "א" and not tail and not (kept and kept[-1] in LABEL_WORDS))
        if filler or (i == 0 and token == "אז"):
            if kept and tail.strip(",") and kept[-1][-1] not in PUNCTUATION:
                kept[-1] += tail.lstrip(",")
            continue
        if kept and core.lower() in DOUBLES and kept[-1].lower() == core.lower():
            kept[-1] = token
            continue
        kept.append(token)
    text = " ".join(kept)
    for pair in corrections:
        pattern = rf"(?<!\w)([ובלמשכה]{{0,2}}){re.escape(pair['wrong'])}(?!\w)"
        text = re.sub(pattern, lambda m: m.group(1) + pair["right"], text)
    return text


def _lecture_pairs(raw: str, corrections) -> List[List[str]]:
    """[raw, clean] per sentence; a sentence that was only fillers keeps its raw words on a neighbour."""
    pairs: List[List[str]] = []
    waiting = ""
    for sentence in split_sentences(" ".join(raw.split())):
        clean = clean_sentence(sentence, corrections)
        if _key(clean):
            pairs.append([f"{waiting} {sentence}".strip(), clean])
            waiting = ""
        elif pairs:
            pairs[-1][0] += f" {sentence}"
        else:
            waiting = f"{waiting} {sentence}".strip()
    return pairs


def build_lecture(recording: str, raw: str, corrections=()) -> dict:
    sentences = [clean for _, clean in _lecture_pairs(raw, corrections)]
    return {"recording": recording, "raw": raw.strip(), "text": " ".join(sentences), "sentences": sentences,
            "topics": [], "unclear": []}


def topics_from_starts(lecture: dict, starts: List[int], corrections=(), titles: Optional[List[str]] = None) -> list:
    """Topics from the sentence numbers (from 1) where each begins. corrections are the lesson's nameCorrections."""
    pairs = _lecture_pairs(lecture["raw"], corrections)
    if [clean for _, clean in pairs] != lecture["sentences"]:
        raise deck.DeckError("the lecture sentences no longer match the raw text; collect the lesson again")
    if not starts or starts[0] != 1 or starts != sorted(set(starts)) or starts[-1] > len(pairs):
        raise deck.DeckError(f"topic starts must begin at 1, rise, and stay within {len(pairs)}")
    if titles is not None and len(titles) != len(starts):
        raise deck.DeckError("one title per topic start")
    topics = []
    for i, start in enumerate(starts):
        part = pairs[start - 1:(starts[i + 1] - 1 if i + 1 < len(starts) else len(pairs))]
        topic = {"id": f"l{i + 1}", "raw": " ".join(r for r, _ in part), "text": " ".join(c for _, c in part),
                 "sentences": [c for _, c in part]}
        if titles:
            topic["title"] = titles[i]
        topics.append(topic)
    return topics


def unclear_words(sentences: List[str], other: List[str]) -> list:
    """Words the two transcripts of one lecture disagree on."""
    def flat(items):
        return [(n, word) for n, sentence in enumerate(items, 1) for word in sentence.split() if _key(word)]

    a, b = flat(sentences), flat(other)
    matcher = difflib.SequenceMatcher(None, [_key(w) for _, w in a], [_key(w) for _, w in b], autojunk=False)
    out = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal" and a:
            out.append({"sentence": a[min(i1, len(a) - 1)][0], "a": " ".join(w for _, w in a[i1:i2]),
                        "b": " ".join(w for _, w in b[j1:j2])})
    return out


def _pack_with_lecture(folder: Path, number: int) -> dict:
    pack = deck.load(folder, "pack", number)
    if not pack or not (pack.get("lecture") or {}).get("sentences"):
        raise deck.DeckError(f"lesson {number} has no collected lecture; run collect.py lesson first")
    return pack


def numbered_sentences(folder: Path, number: int) -> str:
    sentences = _pack_with_lecture(folder, number)["lecture"]["sentences"]
    return "".join(f"{n}\t{sentence}\n" for n, sentence in enumerate(sentences, 1))


def mark_topics(folder: Path, number: int, source: str) -> dict:
    """Save the topics named by a [{"start": n, "title": "..."}] file, or stdin for "-"."""
    try:
        rows = json.loads(sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise deck.DeckError(f"cannot read the topic starts: {exc}")
    if not isinstance(rows, list) or not rows or not all(
            isinstance(r, dict) and type(r.get("start")) is int and isinstance(r.get("title"), str)
            and r["title"].strip() for r in rows):
        raise deck.DeckError('topic starts must be a list of {"start": number, "title": "text"}')
    pack = _pack_with_lecture(folder, number)
    course_map = deck.load(folder, "course")
    if course_map is None:
        raise deck.DeckError(f"no course map: {folder / 'course.json'}")
    corrections = deck.lesson_of(course_map, number).get("nameCorrections", [])
    starts = [r["start"] for r in rows]
    topics = topics_from_starts(pack["lecture"], starts, corrections, [r["title"].strip() for r in rows])
    pack["lecture"]["topics"] = topics
    deck.pack_index(pack)
    deck.save(folder, "pack", pack, number)
    limits = deck.thresholds()
    low, high = limits["lectureTopicMinWords"], limits["lectureTopicMaxWords"]
    listed = [{"id": t["id"], "title": t["title"], "start": start, "words": len(t["text"].split())}
              for t, start in zip(topics, starts)]
    return {"topics": listed, "notes": [f"{t['id']} has {t['words']} words, outside {low}-{high}"
                                        for t in listed if not low <= t["words"] <= high]}


# --- gathering -------------------------------------------------------------------------------------

def _numbers(spec: str) -> List[int]:
    out: List[int] = []
    for part in spec.split(","):
        first, _, last = part.partition("-")
        out += range(int(first), int(last or first) + 1)
    return out


def _spec(numbers: List[int]) -> str:
    runs: List[List[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def assigned_pages(lesson: dict, reading: dict) -> List[int]:
    """The reading's book pages less the excluded ones."""
    excluded = set()
    for item in lesson.get("exclusions", []):
        if item.get("book") in (None, reading["book"]):
            excluded.update(_numbers(item["pages"]))
    return sorted(set(_numbers(reading["pages"])) - excluded)


def read_pages(lesson: dict, reading: dict, runner: Callable[..., Any]) -> Dict[int, str]:
    import courses  # late: it needs fcntl
    wanted = assigned_pages(lesson, reading)
    if not wanted:
        return {}
    try:
        got = courses.read_page_range(reading["book"], _spec(wanted), runner=runner)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise deck.DeckError(f"cannot read {reading['title']} from Trove: {exc}")
    missing = [n for n in wanted if n not in got]
    if missing:
        raise deck.DeckError(f"Trove returned no page {_spec(missing)} of {reading['title']}")
    return {n: got[n] for n in wanted}


def _transcript(folder: Path, slug: str, key: Optional[str]) -> Optional[str]:
    path = folder.parent.parent / "lessons" / slug / str(key) / "transcript.txt"
    if not key or not path.is_file():
        return None
    return path.read_text(encoding="utf-8").strip() or None


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def fingerprint(folder: Path, slug: str, lesson: dict, pages: List[Dict[int, str]]) -> dict:
    keys = [lesson["canonical"]] + lesson.get("alternates", [])[:1]
    return {"map": _sha(json.dumps(lesson, ensure_ascii=False, sort_keys=True)),
            "transcripts": _sha(json.dumps([_transcript(folder, slug, k) for k in keys], ensure_ascii=False)),
            "pages": _sha(json.dumps(pages, ensure_ascii=False, sort_keys=True))}


def status(folder: Path, slug: str, runner: Callable[..., Any]) -> dict:
    course_map = deck.load(folder, "course")
    if course_map is None:
        raise deck.DeckError(f"no course map: {folder / 'course.json'}")
    rows, mapped = [], set()
    for lesson in course_map["lessons"]:
        mapped.update([lesson["canonical"]] + lesson.get("alternates", []))
        missing, changed, notes = [], [], []
        if _transcript(folder, slug, lesson["canonical"]) is None:
            missing.append("lecture transcript")
        if not lesson["readings"]:
            missing.append("readings")
        saved_path = folder / f"inputs-{lesson['number']}.json"
        collected = deck.path_for(folder, "pack", lesson["number"]).is_file() and saved_path.is_file()
        if collected:
            saved = deck._read(saved_path)
            try:
                pages = [read_pages(lesson, r, runner) for r in lesson["readings"]]
            except deck.DeckError as exc:
                pages, notes = None, [str(exc)]
            now = fingerprint(folder, slug, lesson, pages or [])
            changed = [name for name in now if now[name] != saved.get(name) and (name != "pages" or pages is not None)]
        state = "missing" if missing else "changed" if changed else "ready"
        rows.append({"number": lesson["number"], "title": lesson["title"], "state": state, "collected": collected,
                     "missing": missing, "changed": changed, "notes": notes})
    record = folder.parent.parent / f"{slug}.json"
    recordings = deck._read(record).get("lessons", [])
    return {"course": slug, "lessons": rows,
            "newRecordings": [r["lesson_key"] for r in recordings if r.get("lesson_key") not in mapped]}


def gather(folder: Path, slug: str, number: int, project: Path, runner: Callable[..., Any],
           split=(), join=(), layout_reader: Callable[[Path], list] = read_pdf_layout) -> dict:
    course_map = deck.load(folder, "course")
    if course_map is None:
        raise deck.DeckError(f"no course map: {folder / 'course.json'}")
    lesson = deck.lesson_of(course_map, number)
    answers_path = folder / f"breaks-{number}.json"
    answers = deck._read(answers_path) if answers_path.is_file() else {"split": [], "join": []}
    warnings, pages_read, inputs = [], [], []
    for reading in lesson["readings"]:
        pages = read_pages(lesson, reading, runner)
        layout = None
        if reading.get("pdf"):
            pdf = Path(reading["pdf"]) if os.path.isabs(reading["pdf"]) else project / reading["pdf"]
            try:
                if not pdf.is_file():
                    raise deck.DeckError(f"no file {pdf}")
                layout = layout_reader(pdf)
            except deck.DeckError as exc:
                warnings.append(f"{reading['title']}: breaks from the page text only ({exc})")
        pages_read.append(pages)
        inputs.append((reading, pages, layout))

    def build() -> List[dict]:
        return [rebuild(pages, layout, f"w{i}", rtl=reading["language"] == "he",
                        untrusted=reading.get("untrustedMarkers", []), answers=answers,
                        stephanus=reading["cite"]["style"] == "stephanus")
                for i, (reading, pages, layout) in enumerate(inputs, 1)]

    built = build()
    if split or join:
        anchors = {ref: anchor for result in built for ref, anchor in result["anchors"].items()}
        for name, refs in (("split", split), ("join", join)):
            for ref in refs:
                if ref not in anchors or (":" in ref) != (name == "split"):
                    raise deck.DeckError(f"--{name} {ref} is not in the uncertain breaks")
                answers[name].append(anchors[ref])
        built = build()

    works = []
    for i, ((reading, _, _), result) in enumerate(zip(inputs, built), 1):
        work = {"id": f"w{i}", "title": reading["title"], "language": reading["language"], "cite": reading["cite"],
                "paragraphs": result["paragraphs"]}
        if reading.get("thinker"):
            work["thinker"] = reading["thinker"]
        works.append(work)

    corrections = lesson.get("nameCorrections", [])
    lecture = None
    raw = _transcript(folder, slug, lesson["canonical"])
    if raw:
        lecture = build_lecture(lesson["canonical"], raw, corrections)
        if not lecture["sentences"]:
            lecture = None
    if lecture:
        for key in lesson.get("alternates", [])[:1]:
            other = _transcript(folder, slug, key)
            if other:
                lecture["unclear"] = unclear_words(lecture["sentences"],
                                                   build_lecture(key, other, corrections)["sentences"])
            else:
                warnings.append(f"the second transcript {key} is missing")
        old = deck.load(folder, "pack", number)
        if old and old.get("lecture") and old["lecture"].get("sentences") == lecture["sentences"]:
            lecture["topics"] = old["lecture"]["topics"]  # topic marks survive an unchanged lecture
    else:
        warnings.append("no lecture transcript")

    stored = folder / f"text-fixes-{number}.json"
    applied, missed = apply_fixes([p for work in works for p in work["paragraphs"]],
                                  deck._read(stored)["fixes"] if stored.is_file() else [])
    if missed:
        warnings.append(f"{len(missed)} text corrections no longer fit the source; run the scan again")

    pack = {"version": 1, "course": slug, "lesson": number, "works": works, "lecture": lecture,
            "uncertainBreaks": [u for result in built for u in result["uncertain"]]}
    deck.pack_index(pack)
    path = deck.save(folder, "pack", pack, number)
    if split or join:
        deck.write_json(answers_path, answers)
    deck.write_json(folder / f"inputs-{number}.json", fingerprint(folder, slug, lesson, pages_read))

    limits = deck.thresholds()
    paragraphs = [p for work in works for p in work["paragraphs"]]
    return {"pack": str(path), "paragraphs": {w["id"]: len(w["paragraphs"]) for w in works},
            "lectureSentences": len(lecture["sentences"]) if lecture else 0,
            "unclearWords": len(lecture["unclear"]) if lecture else 0,
            "uncertainBreaks": pack["uncertainBreaks"],
            "repairs": [dict(r, para=p["id"]) for p in paragraphs for r in p.get("repairs", [])],
            "removedLines": [{"page": n, "line": text} for result in built for n, text in result["removed"]],
            "outliers": [p["id"] for p in paragraphs
                         if not limits["paragraphMinWords"] <= len(p["text"].split()) <= limits["paragraphMaxWords"]],
            "removedFootnotes": [{"bookPage": n, "page": page, "line": text}
                                 for result in built for n, page, text in result["footnotes"]],
            "textFixes": {"applied": applied, "notApplied": missed}, "warnings": warnings}


def main(argv: Optional[List[str]] = None, runner: Callable[..., Any] = subprocess.run) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    commands = {}
    for name in ("status", "lesson", "sentences", "topics"):
        command = commands[name] = sub.add_parser(name)
        command.add_argument("course")
        command.add_argument("--project-dir", help="the folder a reading's relative pdf path starts from "
                                                   "(defaults to CLAUDE_PROJECT_DIR, then the current folder)")
        deck.add_registry_args(command)
        if name != "status":
            command.add_argument("--lesson", type=int, required=True)
    commands["sentences"].add_argument("--out", help="write the sentences to this file instead of printing them")
    commands["topics"].add_argument("--starts", required=True, metavar="FILE|-")
    command = commands["lesson"]
    command.add_argument("--split", action="append", default=[], metavar="PARA:SENTENCE")
    command.add_argument("--join", action="append", default=[], metavar="PARA")
    args = parser.parse_args(argv)
    try:
        folder = deck.find_course_dir(args.course, args.term, args.data_dir)
        if args.command == "sentences":
            listing = numbered_sentences(folder, args.lesson)
            if not args.out:
                sys.stdout.write(listing)
                return 0
            try:
                Path(args.out).write_text(listing, encoding="utf-8")
            except OSError as exc:
                raise deck.DeckError(f"cannot write {args.out}: {exc}")
            return 0
        if args.command == "topics":
            report = mark_topics(folder, args.lesson, args.starts)
        elif args.command == "status":
            report = status(folder, args.course, runner)
        else:
            project = Path(args.project_dir or os.environ.get("CLAUDE_PROJECT_DIR") or ".")
            report = gather(folder, args.course, args.lesson, project, runner, args.split, args.join)
    except deck.DeckError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
