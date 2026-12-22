#!/usr/bin/env python3
"""Check the model's list of ideas for a lesson and count the cards it gives.

Usage:
  plan.py check  <course> --lesson N [--term T] [--data-dir D]
  plan.py topics <course> --lesson N [--transcript PATH] [--term T] [--data-dir D]
  plan.py show   <course> --lesson N [--term T] [--data-dir D]

check fails when a paragraph or lecture topic of the pack is missing from the plan, a sentence number does
not exist, a type is not in the domain set, or an entry without ideas has no reason. It lists the sentences
no idea covers. One idea is one card: nothing is capped, dropped or added here.
topics fails when the lecture topics do not follow each other or do not cover the whole transcript. The
transcript is --transcript, else what the pack holds (lecture raw text, lecture sentences).
show prints the counts per paragraph, layer and type, and the days they take.
Exit codes: 0 fine, 1 the check failed, 2 bad arguments or unreadable input.
"""
from __future__ import annotations

import argparse
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import deck

LAYER_OF_TYPE = {"term": "terms", "overview": "overview"}
LAYER_LABELS = {"lecture": "הרצאה", "text": "טקסט המקור", "overview": "מבט־על", "terms": "מונחים"}


def _pack_items(pack: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    """(group title, group kind, paragraph or topic) in reading order."""
    deck.pack_index(pack)  # an id used twice would hide a paragraph
    out = [(work["title"], "work", p) for work in pack["works"] for p in work["paragraphs"]]
    return out + [("הרצאה", "lecture", t) for t in (pack.get("lecture") or {}).get("topics", [])]


def check(course_map: Dict[str, Any], pack: Dict[str, Any],
          made: Dict[str, Any]) -> Tuple[List[str], Dict[str, List[int]]]:
    """The problems in a plan, and per paragraph the sentence numbers no idea covers."""
    lesson = made["lesson"]
    allowed = deck.lesson_types(course_map, lesson)
    items = {item["id"]: (kind, item) for _, kind, item in _pack_items(pack)}
    problems: List[str] = []
    for name, doc in (("plan", made), ("pack", pack)):
        if doc["course"] != course_map["course"] or doc["lesson"] != lesson:
            problems.append(f"the {name} is of {doc['course']} lesson {doc['lesson']}")

    reading_ideas = {idea["id"] for e in made["paragraphs"] if items.get(e["id"], ("",))[0] == "work"
                     for idea in e["ideas"]}
    seen_entries: set = set()
    seen_ideas: set = set()
    covered: Dict[str, set] = {}
    for entry in made["paragraphs"]:
        ident = entry["id"]
        if ident in seen_entries:
            problems.append(f"{ident}: listed twice")
        seen_entries.add(ident)
        if ident not in items:
            problems.append(f"{ident}: not a paragraph or topic of the pack")
            continue
        kind, item = items[ident]
        if not entry["ideas"] and not entry.get("reason", "").strip():
            problems.append(f"{ident}: no card and no reason")
        count = len(item["sentences"])
        for idea in entry["ideas"]:
            name = idea["id"]
            if name in seen_ideas:
                problems.append(f"{name}: idea id used twice")
            seen_ideas.add(name)
            if idea["type"] not in allowed:
                problems.append(f"{name}: type {idea['type']!r} is not in this lesson's set")
            wrong = [n for n in idea["sentences"] if not 1 <= n <= count]
            if wrong:
                problems.append(f"{name}: {ident} has {count} sentences, not {', '.join(map(str, wrong))}")
            covered.setdefault(ident, set()).update(idea["sentences"])
            if "link" in idea and (kind != "lecture" or idea["link"] not in reading_ideas):
                problems.append(f"{name}: link {idea['link']} must go from a lecture idea to a reading idea")
    problems += [f"{ident}: missing from the plan" for ident in items if ident not in seen_entries]

    uncovered: Dict[str, List[int]] = {}
    for ident, (_, item) in items.items():
        left = [n for n in range(1, len(item["sentences"]) + 1) if n not in covered.get(ident, ())]
        if left:
            uncovered[ident] = left
    return problems, uncovered


def counts(pack: Dict[str, Any], made: Dict[str, Any]) -> Dict[str, Any]:
    """One card per idea, counted per paragraph (pack order), layer and type. The plan must pass check()."""
    entries = {e["id"]: e for e in made["paragraphs"]}
    paragraphs: List[Tuple[str, int]] = []
    layers: Counter = Counter()
    kinds: Counter = Counter()
    for _, group, item in _pack_items(pack):
        ideas = entries[item["id"]]["ideas"]
        paragraphs.append((item["id"], len(ideas)))
        for idea in ideas:
            layers["lecture" if group == "lecture" else LAYER_OF_TYPE.get(idea["type"], "text")] += 1
            kinds[idea["type"]] += 1
    return {"paragraphs": paragraphs, "layers": dict(layers), "types": dict(kinds),
            "total": sum(n for _, n in paragraphs)}


def days(total: int, per_day: int) -> int:
    return -(-total // per_day)


def render(course_map: Dict[str, Any], pack: Dict[str, Any], made: Dict[str, Any]) -> str:
    counted = counts(pack, made)
    labels = {key: t["label"] for key, t in deck.lesson_types(course_map, made["lesson"]).items()}
    entries = {e["id"]: e for e in made["paragraphs"]}
    number = dict(counted["paragraphs"])
    lines = [f"שיעור {made['lesson']}: כרטיסים לכל פסקה"]
    title = None
    for group, _, item in _pack_items(pack):
        if group != title:
            title = group
            lines.append(f"\n{title}")
        ident = item["id"]
        note = "" if number[ident] else f"  (בלי כרטיס: {entries[ident]['reason']})"
        lines.append(f"  {ident}: {number[ident]}{note}")
    lines.append("\nלפי שכבה")
    lines += [f"  {LAYER_LABELS[key]}: {counted['layers'][key]}" for key in LAYER_LABELS if key in counted["layers"]]
    lines.append("\nלפי סוג")
    lines += [f"  {labels[key]}: {counted['types'][key]}" for key in labels if key in counted["types"]]
    per_day = deck.thresholds()["newCardsPerDay"]
    needed = days(counted["total"], per_day)
    span = "יום אחד" if needed == 1 else f"{needed} ימים"
    lines.append(f"\nסה\"כ {counted['total']} כרטיסים, {span} "
                 f"בקצב של {per_day} כרטיסים חדשים ביום")
    return "\n".join(lines)


def _clean(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _tiling(whole: List[str], parts: List[Tuple[str, List[str]]], unit: str) -> List[str]:
    """The parts, in order, must be exactly the whole."""
    at = 0
    for ident, part in parts:
        if whole[at:at + len(part)] != part:
            return [f"{ident}: does not follow on from {unit} {at + 1} of the transcript"]
        at += len(part)
    if at < len(whole):
        after = parts[-1][0] if parts else "the start"
        return [f"{len(whole) - at} {unit}s after {after} are in no topic"]
    return []


def topic_problems(lecture: Dict[str, Any], transcript: Optional[str] = None) -> List[str]:
    """Compare by words with the raw transcript and by sentence with the pack's sentence list."""
    topics = lecture.get("topics", [])
    raw = transcript if transcript is not None else lecture.get("raw")
    sentences = lecture.get("sentences")
    if raw is None and sentences is None:
        return ["there is no whole transcript to compare the topics with (give --transcript)"]
    out: List[str] = []
    if raw is not None:
        out += _tiling(_clean(raw).split(), [(t["id"], _clean(t["raw"]).split()) for t in topics], "word")
    if sentences is not None:
        out += _tiling([_clean(s) for s in sentences],
                       [(t["id"], [_clean(s) for s in t["sentences"]]) for t in topics], "sentence")
    return out


def _need(folder: Path, kind: str, lesson: Optional[int] = None) -> Dict[str, Any]:
    doc = deck.load(folder, kind, lesson)
    if doc is None:
        raise deck.DeckError(f"missing {deck.path_for(folder, kind, lesson)}")
    return doc


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Check and count the card plan of a lesson.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "topics", "show"):
        p = sub.add_parser(name)
        p.add_argument("course")
        p.add_argument("--lesson", type=int, required=True)
        deck.add_registry_args(p)
        if name == "topics":
            p.add_argument("--transcript", help="the raw transcript file, when the pack does not hold it")
    args = ap.parse_args(argv)
    try:
        folder = deck.find_course_dir(args.course, args.term, args.data_dir)
        pack = _need(folder, "pack", args.lesson)
        if args.cmd == "topics":
            if pack.get("lecture") is None:
                print("no lecture in this lesson")
                return 0
            transcript = None
            if args.transcript:
                transcript = Path(args.transcript).read_text(encoding="utf-8")
            problems = topic_problems(pack["lecture"], transcript)
            print("\n".join(problems) if problems else "the topics cover the whole transcript")
            return 1 if problems else 0
        course_map = _need(folder, "course")
        made = _need(folder, "plan", args.lesson)
        if made["lesson"] != args.lesson:
            raise deck.DeckError(f"the plan file is of lesson {made['lesson']}")
        problems, uncovered = check(course_map, pack, made)
        if problems:
            print("\n".join(problems))
            return 1
        if args.cmd == "show":
            print(render(course_map, pack, made))
            return 0
        print(f"the plan is fine: {counts(pack, made)['total']} cards")
        for ident, left in uncovered.items():
            print(f"{ident}: no idea covers sentences {', '.join(map(str, left))}")
        return 0
    except (deck.DeckError, OSError, UnicodeError) as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
