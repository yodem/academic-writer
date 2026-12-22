#!/usr/bin/env python3
"""Check the fact check's saved replies and write the audit results. Standard library only; Python 3.9-safe.

Usage:
  verdicts.py <episode.json> --turns t1,t2 --audit auditor-reply.json --evidence evidence.json
              [--second checker-reply.json]

One call covers one batch: the turns sent to one podcast-auditor. A reply is the agent's answer as it came, bare
JSON or one code fence around all of it: {"segment": ..., "results": [{"turnId", "verdict": "pass"|"fail",
"needsOpus", "reason", "clauses": [{"text", "verdict": "supported"|"not_factual"|"failed", "reason", "passage", "locatorPage"}]}]}.

The clause texts must rebuild the turn's spoken text: each is an exact, non-blank piece of it (no Unicode
normalising, line breaks inside a piece included), in order, and only white space may be left out between two
pieces or at either end. A turn gets exactly one row, a turn marked pass has no failed clause, and a turn with
no claims has no supported clause. Every turn the auditor marks needsOpus must have exactly one row in --second,
which may hold no other turn; that row decides the turn.

On a passed turn that has claims, every supported clause names the passage it rests on (one the turn cites) and
locatorPage, the page as that passage's locator in the evidence numbers it (a printed page stays the printed page;
it is not trove_page). The page must be one the locator names: the numbers after a page word, or else a single
number or range standing alone. A locator with no number is not compared; one whose numbers cannot be read for
certain stops the run (exit 2) until the evidence says "p. N". At least one clause must be supported. A failed turn, or one with no claims, needs none of this.

Each written result carries "sha", a hash of the text, speaker, kind and claims it was given for; the render
refuses a pass whose line has changed since.

Nothing is written unless everything holds. Exit codes: 0 audit fields written, 1 a reply was refused (send the
named turns again), 2 the check cannot run (bad arguments, unreadable episode or evidence, an uncertain
page, or it could not be saved),
3 the named turns still need the second check.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from intent import turn_hash  # noqa: E402
from locate import plain, write_atomically  # noqa: E402

WRITTEN, REFUSED, CANNOT_RUN, NEEDS_SECOND = 0, 1, 2, 3
CLAUSE_VERDICTS = ("supported", "not_factual", "failed")
# A locator is read by what it is allowed to say; anything else with a number in it is not guessed at.
_NUMBER = r"\d+(?:ff|[abf])?(?![^\W_])"  # "12a" and "12ff" are pages, the 2 of "2nd" is not
_RANGE = r"%s(?:\s*(?:[-\u2012\u2013\u2014\u05be]|to(?![a-z])|\u05e2\u05d3)\s*%s)?" % (_NUMBER, _NUMBER)
_AND = r"(?:\s*(?:[,;&]|and(?![a-z])|\u05d5[-\u05be]?))+\s*"
_PREFIX = r"[\u05d5\u05d1\u05dc\u05de\u05d4\u05e9\u05db\u05d3]{0,3}-?"  # Hebrew "and", "in", "on" and the like
_NOTE_SAFE = _PREFIX.replace(r"\u05d4", "")  # "he" before the short page word is a footnote, not "the page"
# may stand between a page word and its number: "original", "printed", "(original)" and the Hebrew for them
_WHICH = (r"(?:\(?(?:original|printed|\u05d4?(?:\u05de\u05e7\u05d5\u05e8\u05d9(?:\u05d9\u05dd)?|"
          r"\u05de\u05d5\u05d3\u05e4\u05e1(?:\u05d9\u05dd)?))\)?\s*)?")
# the numbers after a page word, in English or Hebrew; "chap. 3" is not "p. 3"
_PAGES = re.compile(r"(?<![^\W\d_])(?:pages?|pgs?\.?|pp?\.?|orig\.?|" +
                    _PREFIX + r"(?:\u05e2\u05de\u05d5\u05d3(?:\u05d9\u05dd)?|\u05e2\u05de['\u05f3\u2019.]?)|" +
                    _NOTE_SAFE + r"\u05e2['\u05f3\u2019])"
                    r"\s*" + _WHICH + r"(%s(?:%s%s)*)" % (_RANGE, _AND, _RANGE), re.I)
_IN_TROVE = r"\s*(?:\u05d1[-\u05be]?|in )trove"  # "page 40 in Trove": Trove's own page number
# with no page word: one number or range, alone or after a section or folio word
_BARE = re.compile(r"[\s(\[]*(?:(?:\u00a7|sec(?:tion|\.)?|fol(?:io|\.)?|" + _PREFIX +
                   r"(?:\u05e1\u05e2\u05d9\u05e3|\u05e1\u05d9\u05de\u05df|\u05d3\u05e4\u05d9\u05dd|\u05d3\u05e3))\s*)?"
                   r"(%s)[\s.)\]]*" % _RANGE, re.I)
_YEAR = re.compile(r"(?:1[5-9]|20)\d\d")
FENCE = re.compile(r"\A```(?:json)?[ \t]*\r?\n(.*?)\r?\n```\Z", re.S)


class CannotRun(Exception):
    pass


def rebuilds(text: str, pieces: Sequence[str]) -> bool:
    """True when the pieces are the whole text in order, leaving out only white space between and around them."""
    at = 0
    for piece in pieces:
        if not piece.strip():
            return False
        while at < len(text) and text[at].isspace() and not text.startswith(piece, at):
            at += 1
        if not text.startswith(piece, at):
            return False
        at += len(piece)
    return not text[at:].strip()


def _span(ends: Sequence[str]) -> Optional[Tuple[int, int]]:
    """(first, last) of a number or range as written, or None when it can be taken two ways."""
    first, last = ends[0], ends[-1]
    low, high = int(first), int(last)
    if high >= low:
        return low, high
    if len(last) == len(first):  # "48-46": a range written right to left
        return high, low
    full = int(first[:-len(last)] + last)  # "123-5" means 123 to 125
    return (low, full) if 0 <= full - low < low - high else None


def locator_pages(locator: str) -> Optional[List[Tuple[int, int]]]:
    """The pages a locator names, as (first, last). Empty when it has no number to compare; None when it has
    numbers but which of them is the page is not certain."""
    if not re.search(r"\d", locator):
        return []
    named = list(_PAGES.finditer(locator))
    named = [m for m in named  # "orig. 1923" is the year the work first appeared
             if not (m.group(0).lower().startswith("orig") and _YEAR.match(m.group(1)))]
    printed = [m for m in named if not re.search(r"trove\W*\Z", locator[:m.start()], re.I)
               and not re.compile(_IN_TROVE, re.I).match(locator, m.end())]
    for m in printed or named:  # "p. 12, 3 vols.": a later number with a word of its own may count something else
        if len(re.findall(_RANGE, m.group(1))) > 1 and re.match(r"\s*[^\W\d_]", locator[m.end():]):
            return None
    listed = [m.group(1) for m in printed or named]
    if not listed:
        bare = _BARE.fullmatch(locator)
        if not bare or _YEAR.match(bare.group(1)):
            return None
        listed = [bare.group(1)]
    pages = []
    for group in listed:
        items = [re.findall(r"\d+", item) for item in re.findall(_RANGE, group)]
        for n, ends in enumerate(items):
            if n and len(items[0][0]) < len(ends[0]) and _YEAR.fullmatch(ends[0]):
                break  # "p. 12, 1998": the year of the book
            span = _span(ends)
            if span is None:
                return None
            pages.append(span)
    return pages


def load_locators(path: str) -> Dict[str, str]:
    """Passage id -> locator, from the evidence file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        locators: Dict[str, str] = {}
        for p in data["passages"]:
            if str(p["id"]) in locators:
                raise CannotRun("The evidence file gives two passages the id %s: give each passage its own id and "
                                "run this again." % plain(str(p["id"])))
            locators[str(p["id"])] = str(p.get("locator") or "")
        return locators
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise CannotRun("The evidence file could not be read.")


def support_problem(clauses: Sequence[Dict[str, Any]], turn: Dict[str, Any],
                    locators: Dict[str, str]) -> Optional[str]:
    """For a passed turn with claims: every supported piece rests on a page the turn cites."""
    cited = [pid for claim in turn["claims"] for pid in claim.get("passages", [])]
    supported = [c for c in clauses if c["verdict"] == "supported"]
    if not supported:
        return "it is marked pass, but no piece says which cited page supports it"
    for clause in supported:
        passage, page = clause.get("passage"), clause.get("locatorPage")
        if passage not in cited or passage not in locators:
            return "a piece rests on a passage that the turn does not cite"
        pages = locator_pages(locators[passage])
        if pages is None:  # the reply is not at fault, so it is not sent again
            raise CannotRun("Nothing was written, because the page of passage %s cannot be read for certain: in the "
                            "podcast's evidence file, write its locator as \"p. N\", as the source numbers the page, "
                            "and run this again." % passage)
        if pages and not (type(page) is int and any(first <= page <= last for first, last in pages)):
            return ("a piece rests on a page other than the one its passage cites (%s)"
                    % ", ".join(str(a) if a == b else "%d-%d" % (a, b) for a, b in pages))
    return None


def _each_key_once(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    """A repeated key would silently keep only its last value, such as a "pass" after a "fail"."""
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a key is repeated")
    return dict(pairs)


def read_rows(path: str) -> Optional[List[Any]]:
    """The result rows of one saved reply, or None when it cannot be read."""
    try:
        raw = Path(path).read_text(encoding="utf-8-sig").strip()
        fenced = FENCE.match(raw)
        data = json.loads(fenced.group(1) if fenced else raw, object_pairs_hook=_each_key_once)
    except (OSError, ValueError):
        return None
    rows = data.get("results") if isinstance(data, dict) else None
    return rows if isinstance(rows, list) else None


def row_problem(row: Dict[str, Any], turn: Dict[str, Any], second: bool,
                locators: Dict[str, str]) -> Optional[str]:
    if row.get("verdict") not in ("pass", "fail"):
        return "the verdict is not pass or fail"
    if not isinstance(row.get("needsOpus"), bool):
        return "needsOpus is not true or false"
    if second and row["needsOpus"]:
        return "the second check is the last one and may not ask for another"
    if not isinstance(row.get("reason"), str):
        return "there is no reason"
    clauses = row.get("clauses")
    if not isinstance(clauses, list) or not all(isinstance(c, dict) and isinstance(c.get("text"), str)
                                                for c in clauses):
        return "the pieces of the spoken line are missing"
    for clause in clauses:
        if clause.get("verdict") not in CLAUSE_VERDICTS:
            return "a piece has a verdict that is not supported, not_factual or failed"
        reason = clause.get("reason")
        if clause["verdict"] == "failed" and not (isinstance(reason, str) and reason.strip()):
            return "a failed piece gives no reason"
        if clause["verdict"] == "supported" and not turn.get("claims"):
            return "a piece is called supported, but the turn names no passage"
    if not rebuilds(str(turn.get("text")), [c["text"] for c in clauses]):
        return "the pieces do not add up to the spoken line, word for word"
    if row["verdict"] == "pass" and any(c["verdict"] == "failed" for c in clauses):
        return "the turn is marked pass although a piece failed"
    if row["verdict"] == "pass" and turn.get("claims"):
        return support_problem(clauses, turn, locators)
    return None


def check_reply(path: str, batch: Sequence[str], turns: Dict[str, Dict[str, Any]],
                second: bool, locators: Dict[str, str]) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """(turn id -> its row, what is wrong). ``batch`` is exactly the turns this reply had to answer. Ids that a
    reply made up are never repeated back."""
    rows = read_rows(path)
    if rows is None:
        return {}, ["the saved reply cannot be read"]
    problems: List[str] = []
    found: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        tid = row.get("turnId") if isinstance(row, dict) else None
        if isinstance(tid, str) and tid in batch:
            found.setdefault(tid, []).append(row)
        else:
            problems.append("the reply has a row for something that was not asked about")
    good: Dict[str, Dict[str, Any]] = {}
    for tid in batch:
        answers = found.get(tid, [])
        if len(answers) != 1:
            problems.append("turn %s has %s" % (tid, "more than one row" if answers else "no row"))
            continue
        problem = row_problem(answers[0], turns[tid], second, locators)
        if problem:
            problems.append("turn %s: %s" % (tid, problem))
        else:
            good[tid] = answers[0]
    return good, problems


def refuse(who: str, ids: Sequence[str], problems: Sequence[str]) -> int:
    print("Nothing was written. Send these turns to %s again: %s." % (who, ", ".join(ids)), file=sys.stderr)
    for line in dict.fromkeys(problems):
        print("- " + line, file=sys.stderr)
    return REFUSED


def audit_of(row: Dict[str, Any], by: str, turn: Dict[str, Any]) -> Dict[str, str]:
    failed = [c["reason"].strip() for c in row["clauses"] if c["verdict"] == "failed"]
    if row["verdict"] == "pass":
        return {"status": "pass", "by": by, "sha": turn_hash(turn)}
    note = row["reason"].strip() or "; ".join(failed) or "failed the fact check"
    return {"status": "fail", "note": note, "by": by, "sha": turn_hash(turn)}


def load_episode(path: str) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    """(the episode, turn id -> turn)."""
    unreadable = CannotRun("The episode file could not be read.")
    turns: Dict[str, Dict[str, Any]] = {}
    repeated: Set[str] = set()
    try:
        episode = json.loads(Path(path).read_text(encoding="utf-8"))
        for seg in episode["segments"]:
            for turn in seg["turns"]:
                if turn["id"] in turns:
                    repeated.add(turn["id"])
                turns[turn["id"]] = turn
    except (OSError, ValueError, KeyError, TypeError):
        raise unreadable
    if repeated:
        raise CannotRun("The episode file uses the same turn id twice: %s." % ", ".join(sorted(map(str, repeated))))
    return episode, turns


def run(args: argparse.Namespace) -> int:
    episode, turns = load_episode(args.episode)
    locators = load_locators(args.evidence)
    batch = [t.strip() for t in args.turns.split(",") if t.strip()]
    if not batch or len(set(batch)) != len(batch) or any(t not in turns for t in batch):
        raise CannotRun("The list of turns sent must name turns of this episode, each once.")
    first, problems = check_reply(args.audit, batch, turns, False, locators)
    if problems:
        return refuse("the podcast auditor", batch, problems)
    flagged = [t for t in batch if first[t]["needsOpus"]]
    second: Dict[str, Dict[str, Any]] = {}
    if args.second is not None:
        if not flagged:
            print("Nothing was written. No turn needs the second check, so run this again without --second.",
                  file=sys.stderr)
            return REFUSED
        second, problems = check_reply(args.second, flagged, turns, True, locators)
        if problems:
            return refuse("the second check", flagged, problems)
    elif flagged:
        print("Nothing was written yet. These turns need the second check: %s." % ", ".join(flagged),
              file=sys.stderr)
        return NEEDS_SECOND
    for tid in batch:
        row = second.get(tid)
        turns[tid]["audit"] = (audit_of(row, "podcast-claim-checker", turns[tid]) if row
                               else audit_of(first[tid], "podcast-auditor", turns[tid]))
    try:
        write_atomically(args.episode, json.dumps(episode, ensure_ascii=False, indent=2) + "\n")
    except (OSError, ValueError):
        raise CannotRun("The episode file could not be saved, so it is unchanged: close any program that has it "
                        "open and run this again.")
    failed = [t for t in batch if turns[t]["audit"]["status"] == "fail"]
    print("Checked %d turns: %d passed, %d failed%s." % (len(batch), len(batch) - len(failed), len(failed),
                                                        " (%s)" % ", ".join(failed) if failed else ""))
    return WRITTEN


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Check the fact check's replies and write the audit results.")
    ap.add_argument("episode")
    ap.add_argument("--turns", required=True, help="comma-separated turn ids sent to the auditor")
    ap.add_argument("--audit", required=True, help="the auditor's saved reply")
    ap.add_argument("--evidence", required=True, help="the episode's evidence.json")
    ap.add_argument("--second", help="the claim checker's saved reply")
    try:
        return run(ap.parse_args(argv))
    except CannotRun as exc:
        print(str(exc), file=sys.stderr)
        return CANNOT_RUN


if __name__ == "__main__":
    sys.exit(main())
