#!/usr/bin/env python3
"""The feedback loop: what the student did with the cards, and the rules they accepted from it. Never writes to Anki.

    learn.py look [<course>] --out FILE      new evidence, from every course of the term unless one is named
    learn.py decide <proposals.json> --evidence FILE [--accept N...] [--reject N...]
    learn.py list                            the accepted rules
    learn.py remove <rule id>

look reports cards edited (before and after), deleted, suspended, flagged or forgotten often, the reasons cards
failed review, and the points the gap check found. With Anki closed it reports the last two only. It keeps every
gap check run with its causes, and proposes the rule for the most frequent cause not yet decided. decide records
the student's answer to each proposal of {"rules": [{"rule", "evidence"}]} (numbers from 1) and that the
evidence was weighed. Rules live in anki-rules.json beside the registry's anki folder; batch.py gives the accepted
ones, from every term, to the planner, the writer and the reviewer. All take --data-dir and --term.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import batch
import connect
import deck
import load
import notecard

READS = ("getActiveProfile", "notesInfo", "findNotes", "findCards", "getDecks")
FILE = "anki-rules.json"
SHOWN = 300  # characters of one field
MARKS = (("suspended", "is:suspended"), ("flagged", "-flag:0"), ("failing", "prop:lapses>="))
CAUSE_RULES = {
    "covered-wrongly": "Mark a paragraph covered only after reading the named idea: every side, reason, condition "
                       "and first premise of the paragraph must be in it.",
    "second-point": "Do not stop at the first point of a paragraph: read it to the end and list each further claim, "
                    "reason, limit and objection.",
    "side": "Before calling a point side, check whether the author or the lecturer builds on it, calls it "
            "important or returns to it.",
    "example": "An example that is analysed, or that the lecture returns to, earns a card saying what it shows.",
    "left-out-of-main": "In the main depth keep a definition, a reason, an interpretation or a criticism before "
                        "a restatement.",
    "other": "Read notes, closing remarks, appendices and short lecture remarks as closely as the main sections.",
}


class Reader:
    """An Anki client that can only read."""

    def __init__(self, client: connect.Client) -> None:
        self._client = client

    def call(self, action: str, **params: Any) -> Any:
        if action not in READS:
            raise connect.AnkiError(f"learn.py only reads Anki; it will not send {action}")
        return self._client.call(action, **params)


# --- rules ----------------------------------------------------------------------------------------

def rules_path(folder: Path) -> Path:
    """For a course folder <registry>/anki/<course>."""
    return Path(folder).parent.parent / FILE


def _rule_files(registry: Path) -> List[Path]:
    """This term's file first, then the other terms'."""
    found = [registry / FILE]
    if registry.parent.name == "terms":
        found += [p for p in sorted(registry.parent.glob(f"*/{FILE}")) if p.parent != registry]
    return [p for p in found if p.is_file()]


def _load(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {"version": 1, "rules": [], "seen": []}
    doc = deck._read(path)
    deck.check_valid(doc, "rules")
    return doc


def _rules(registry: Path, status: str = "accepted") -> List[dict]:
    return [rule for path in _rule_files(registry) for rule in _load(path)["rules"] if rule["status"] == status]


def accepted(registry: Path) -> List[str]:
    return list(dict.fromkeys(rule["rule"] for rule in _rules(Path(registry))))


def accepted_ids(registry: Path) -> List[str]:
    return sorted({rule["id"] for rule in _rules(Path(registry))})


def _rule_id(text: str) -> str:
    return "r" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


# --- evidence -------------------------------------------------------------------------------------

def _plain(markup: str) -> str:
    return " ".join(t for t in load.normal(markup) if isinstance(t, str))[:SHOWN]


def _about(card: Optional[dict]) -> List[str]:
    return [f"question: {card['question']}", f"answer: {card['short']}"] if card else []


def _anki(reader: Reader, folder: Path, slug: str) -> List[dict]:
    log = deck.load(folder, "loadLog")
    if not log or (log.get("profile") and log["profile"] != reader.call("getActiveProfile")):
        return []
    course_map = deck.load(folder, "course")
    cards = {card["id"]: card for card in deck.load_cards(folder)}
    logged = {entry["noteId"]: card_id for card_id, entry in log["cards"].items()}
    notes = {n["noteId"]: n for n in reader.call("notesInfo", notes=sorted(logged)) if n} if logged else {}
    items: List[dict] = []

    def item(kind: str, card_id: str, lines: List[str]) -> None:
        items.append({"kind": kind, "course": slug, "card": card_id, "lines": lines})

    gone = [card_id for note_id, card_id in logged.items() if note_id not in notes]
    if 2 * len(gone) <= len(logged):  # most missing means another collection, not the student's choice
        for card_id in gone:
            item("deleted", card_id, _about(cards.get(card_id)))
    for note_id, note in notes.items():
        card_id = logged[note_id]
        entry, card = log["cards"][card_id], cards.get(card_id)
        current = {name: field["value"] for name, field in note["fields"].items()}
        if note["modelName"] != notecard.NOTE_TYPE or load.fields_hash(current) == entry["fieldsHash"]:
            continue
        lines = _about(card)
        if card and deck.content_hash(card) == entry["hash"]:  # the card as loaded, so "before" is known
            number = card["lesson"]
            named = deck.lesson_of(course_map, number).get("domain") if number else None
            before = notecard.fields(card, deck.load_domain(named or course_map["domain"]))
            for name in notecard.FIELDS:
                if load.normal(before.get(name, "")) != load.normal(current.get(name, "")):
                    lines += [f"{name} before: {_plain(before.get(name, ''))}",
                              f"{name} after: {_plain(current.get(name, ''))}"]
        else:
            lines += [f"now: {_plain(current.get('Question', ''))} / {_plain(current.get('Short', ''))}"]
        item("edited", card_id, lines)
    least = deck.thresholds()["learnFailingLapses"]
    by_card = {c: logged[n] for n, note in notes.items() for c in note["cards"]}
    for kind, search in MARKS:
        search += str(least) if kind == "failing" else ""
        for found in reader.call("findCards", query=f'"tag:aw::{slug}" {search}'):
            if found in by_card:
                item(kind, by_card[found], _about(cards.get(by_card[found])))
    return items


def _local(folder: Path, slug: str) -> List[dict]:
    items: List[dict] = []
    cards = {card["id"]: card for card in deck.load_cards(folder)}
    log = folder / "review-log.json"
    for row in deck._read(log)["failed"] if log.is_file() else []:
        items.append({"kind": "review", "course": slug, "card": row["id"],
                      "lines": _about(cards.get(row["id"])) + [f"failed: {p}" for p in row["problems"]]})
    for path in sorted(folder.glob("gaps-*.json")):
        for point in deck._read(path).get("add", []):
            lines = [f"missing: {point.get('gist')}", f"why: {point.get('why')}"]
            if point.get("cause"):
                lines.append(f"missed because: {point['cause']} ({point.get('source')})")
            items.append({"kind": "gap", "course": slug, "card": "", "lines": lines})
    return items


def _keep_runs(registry: Path, folders: Sequence[Path]) -> List[dict]:
    """Add each new gap check run to the rules file; all runs, oldest first."""
    doc = _load(registry / FILE)
    runs = doc.get("runs", [])
    known = {(r["course"], r["lesson"], r["at"]) for r in runs}
    new = [dict(run, course=folder.name) for folder in folders for path in sorted(folder.glob("gaps-*.json"))
           for run in deck._read(path).get("runs", []) if (folder.name, run["lesson"], run["at"]) not in known]
    if new:
        runs = sorted(runs + new, key=lambda r: r["at"])
        deck.write_json(registry / FILE, dict(doc, runs=runs))
    return runs


def _from_causes(registry: Path, runs: List[dict]) -> List[dict]:
    """The rule for the most frequent cause the student has not decided on."""
    totals: Counter = Counter()
    for run in runs:
        totals.update(run["causes"])
    decided = {r["id"] for status in ("accepted", "rejected") for r in _rules(registry, status)}
    for cause, number in totals.most_common():
        rule = CAUSE_RULES.get(cause)
        if rule and number and _rule_id(rule) not in decided:
            return [{"rule": rule, "evidence": f"the gap check added {number} points for this reason ({cause}) "
                                               f"in {sum(cause in r['causes'] for r in runs)} runs"}]
    return []


def _key(item: dict) -> str:
    return hashlib.sha256(json.dumps(item, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _seen_file(evidence: str) -> Path:
    return Path(evidence).with_suffix(".seen.json")


def look(registry: Path, course: Optional[str], out: str, url: Optional[str] = None) -> dict:
    base = registry / "anki"
    folders = [base / course] if course else sorted(p.parent for p in base.glob("*/course.json"))
    reader: Optional[Reader] = Reader(connect.Client(url))
    notes: List[str] = []
    items: List[dict] = []
    try:
        reader.call("getActiveProfile")
    except connect.AnkiError as exc:
        notes.append(str(exc))
        reader = None
    for folder in folders:
        if reader:
            try:
                items += _anki(reader, folder, folder.name)
            except connect.AnkiError as exc:
                notes.append(str(exc))
                reader = None
        items += _local(folder, folder.name)
    seen = {key for path in _rule_files(registry) for key in _load(path)["seen"]}
    fresh = [item for item in items if _key(item) not in seen]
    counts: Dict[str, int] = {}
    blocks: List[batch.Block] = []
    for item in fresh:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
        blocks.append([f"=== {item['kind']} {item['course']} {item['card']}".rstrip()]
                      + [line for text in item["lines"] for line in batch.wrap(text)])
    if blocks:
        current = [[f"- {rule}"] for rule in accepted(registry)]
        rejected = [[f"- (rejected) {rule['rule']}"] for rule in _rules(registry, "rejected")]
        blocks = ([["=== rules already decided; do not propose them again"]] + current + rejected
                  if current or rejected else []) + blocks
    runs = _keep_runs(registry, folders)
    deck.write_json(_seen_file(out), [_key(item) for item in fresh])
    return {"anki": reader is not None, "counts": counts, "files": batch.write(out, blocks) if blocks else [],
            "gapRuns": [{k: r.get(k) for k in ("course", "lesson", "at", "ideas", "added", "causes", "sources",
                                               "rules")} for r in runs],
            "proposals": _from_causes(registry, runs), "notes": notes}


def decide(registry: Path, proposals: str, accept: Sequence[int], reject: Sequence[int], evidence: str) -> dict:
    found = deck._read(Path(proposals)).get("rules", [])
    doc = _load(registry / FILE)
    for number, status in [(n, "accepted") for n in accept] + [(n, "rejected") for n in reject]:
        if not 1 <= number <= len(found) or not found[number - 1].get("rule"):
            raise deck.DeckError(f"there is no proposal {number}")
        rule = found[number - 1]
        ident = _rule_id(rule["rule"])
        doc["rules"] = [r for r in doc["rules"] if r["id"] != ident]
        doc["rules"].append({"id": ident, "rule": rule["rule"], "evidence": rule.get("evidence") or "-",
                             "status": status, "added": datetime.date.today().isoformat()})
    weighed = _seen_file(evidence)
    if weighed.is_file():
        doc["seen"] = sorted(set(doc["seen"]) | set(deck._read(weighed)))
    deck.check_valid(doc, "rules")
    deck.write_json(registry / FILE, doc)
    return {"accepted": len(accept), "rejected": len(reject), "file": str(registry / FILE)}


def remove(registry: Path, ident: str) -> dict:
    for path in _rule_files(registry):
        doc = _load(path)
        kept = [r for r in doc["rules"] if r["id"] != ident]
        if len(kept) != len(doc["rules"]):
            deck.write_json(path, dict(doc, rules=kept))
            return {"removed": ident}
    raise deck.DeckError(f"there is no rule {ident}")


def _registry(term: Optional[str], data_dir: Optional[str]) -> Path:
    if data_dir:
        os.environ["CLAUDE_PLUGIN_DATA"] = data_dir
    sys.path.insert(0, str(deck.HERE.parent / "courses"))
    try:
        import courses  # late: it needs fcntl
        return courses.registry_dir(term)
    except ValueError as exc:
        raise deck.DeckError(str(exc))
    finally:
        sys.path.pop(0)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Learn from what the student did with the cards. Never writes to Anki.")
    sub = ap.add_subparsers(dest="command", required=True)
    commands = {}
    for name in ("look", "decide", "list", "remove"):
        commands[name] = sub.add_parser(name)
        deck.add_registry_args(commands[name])
    commands["look"].add_argument("course", nargs="?")
    commands["look"].add_argument("--out", required=True)
    commands["look"].add_argument("--url", help=argparse.SUPPRESS)
    commands["decide"].add_argument("proposals")
    commands["decide"].add_argument("--evidence", required=True, help="the --out file of the look it answers")
    commands["decide"].add_argument("--accept", nargs="+", type=int, default=[], metavar="N")
    commands["decide"].add_argument("--reject", nargs="+", type=int, default=[], metavar="N")
    commands["remove"].add_argument("rule")
    args = ap.parse_args(argv)
    try:
        registry = _registry(args.term, args.data_dir)
        if args.command == "look":
            report: Any = look(registry, args.course, args.out, args.url)
        elif args.command == "decide":
            report = decide(registry, args.proposals, args.accept, args.reject, args.evidence)
        elif args.command == "remove":
            report = remove(registry, args.rule)
        else:
            report = [{k: r[k] for k in ("id", "rule", "evidence", "added")} for r in _rules(registry)]
    except (deck.DeckError, connect.AnkiError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
