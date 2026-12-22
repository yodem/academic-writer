#!/usr/bin/env python3
"""Small helpers for the podcast phase. Standard library only; Python 3.9-safe.

Usage:
  intent.py build --topic "..." --sources id1,id2 --outline outline.json --out PATH [--core ID]
  intent.py freeze-check before.json after.json

build writes an author-intent file for `aw evidence build --intent`. The thesis is the topic (or the
episode's premise), the core text is --core or else the first source, the moves are the outline's segment
titles and mustUse is the chosen source ids, each once. The outline is a JSON list of segments, or an
object with a "segments" list; a segment is a title string or an object with a "title".

freeze-check compares two episode files and exits 1 when any claim turn (kind "claim") was added, removed
or changed in its text or claims, or when any turn kept from the first file has another speaker or stands in
another order. The wording of framing and question turns may change; those that are new, or changed in text, kind
or claims, are listed to be fact-checked again. Turns are matched on (segment id, turn id); a repeated key in either file is refused.
Exit codes: 0 fine, 1 something frozen changed or a duplicate id (freeze-check), 2 bad arguments or unreadable
input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple


class InputError(Exception):
    pass


class DuplicateIdError(Exception):
    """Two turns share a (segment id, turn id) key in one file: the comparison cannot be trusted."""


def _load(path: str) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        raise InputError("Cannot read %s: %s" % (path, exc))


def turn_hash(turn: Dict[str, Any]) -> str:
    """A short sha256 of what a fact check covers: the turn's text, speaker, kind and claims."""
    covered = [turn.get(key) for key in ("text", "speaker", "kind", "claims")]
    return hashlib.sha256(json.dumps(covered, sort_keys=True).encode("ascii")).hexdigest()[:16]


def segment_titles(outline: Any) -> List[str]:
    segments = outline.get("segments") if isinstance(outline, dict) else outline
    if not isinstance(segments, list):
        raise InputError("The outline must be a list of segments or an object with a 'segments' list.")
    titles: List[str] = []
    for seg in segments:
        title = seg.get("title") if isinstance(seg, dict) else seg
        if not isinstance(title, str) or not title.strip():
            raise InputError("Every outline segment needs a title.")
        titles.append(title.strip())
    return titles


def build_intent(topic: str, sources: Sequence[str], outline: Any, core: Optional[str] = None) -> Dict[str, Any]:
    ids: List[str] = []
    for item in sources:
        item = item.strip()
        if item and item not in ids:
            ids.append(item)
    if not topic.strip():
        raise InputError("The topic must not be empty.")
    if not ids:
        raise InputError("At least one source id is needed.")
    core_id = (core or "").strip() or ids[0]
    if core_id not in ids:
        ids.insert(0, core_id)
    return {"thesis": topic.strip(), "coreTextSourceId": core_id, "moves": segment_titles(outline), "mustUse": ids}


def claim_turns(episode: Any, label: str = "episode") -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Claim turns keyed on (segment id, turn id). A repeated key is an error, so no entry is silently lost."""
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for seg in (episode.get("segments") or []) if isinstance(episode, dict) else []:
        for turn in seg.get("turns") or []:
            if turn.get("kind") == "claim":
                key = (str(seg.get("id")), str(turn.get("id")))
                if key in out:
                    raise DuplicateIdError("the %s file has two claim turns with the same segment and turn id: %s/%s"
                                     % (label, key[0], key[1]))
                out[key] = {"text": turn.get("text"), "claims": turn.get("claims")}
    return out


def _all_turns(episode: Any, label: str) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Every turn in spoken order, keyed on (segment id, turn id)."""
    seen: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for seg in (episode.get("segments") or []) if isinstance(episode, dict) else []:
        for turn in seg.get("turns") or []:
            key = (str(seg.get("id")), str(turn.get("id")))
            if key in seen:
                raise DuplicateIdError("the %s file has two turns with the same segment and turn id: %s/%s"
                                 % (label, key[0], key[1]))
            seen[key] = turn
    return seen


def freeze_diff(before: Any, after: Any) -> List[str]:
    old, new = _all_turns(before, "before"), _all_turns(after, "after")
    a, b = claim_turns(before, "before"), claim_turns(after, "after")
    name = "%s/%s"
    problems = ["claim turn %s was removed or is no longer a claim" % (name % k) for k in a if k not in b]
    problems += ["claim turn %s was added" % (name % k) for k in b if k not in a]
    problems += ["claim turn %s changed" % (name % k) for k in a if k in b and a[k] != b[k]]
    problems += ["turn %s has another speaker" % (name % k) for k in old
                 if k in new and old[k].get("speaker") != new[k].get("speaker")]
    if [k for k in old if k in new] != [k for k in new if k in old]:
        problems.append("the turns are in another order")
    return problems


def reworded(before: Any, after: Any) -> List[str]:
    """Ids of turns that are new or changed in what was checked: their earlier audit no longer covers them."""
    old, new = _all_turns(before, "before"), _all_turns(after, "after")
    return [k[1] for k, turn in new.items() if k not in old or turn_hash(old[k]) != turn_hash(turn)]


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Podcast phase helpers.")
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("build", help="write an author-intent file")
    b.add_argument("--topic", required=True)
    b.add_argument("--sources", required=True, help="comma-separated source ids")
    b.add_argument("--outline", required=True, help="outline JSON")
    b.add_argument("--out", required=True)
    b.add_argument("--core", help="core text source id (default: the first source)")
    f = sub.add_parser("freeze-check", help="fail when a claim turn changed")
    f.add_argument("before")
    f.add_argument("after")
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_usage(sys.stderr)
        return 2
    try:
        if args.cmd == "build":
            intent = build_intent(args.topic, args.sources.split(","), _load(args.outline), args.core)
            with open(args.out, "w", encoding="utf-8") as fh:
                json.dump(intent, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            print("wrote %s" % args.out)
            return 0
        before, after = _load(args.before), _load(args.after)
        problems = freeze_diff(before, after)
    except InputError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except DuplicateIdError as exc:
        print("FROZEN: %s" % exc, file=sys.stderr)
        return 1
    if problems:
        for line in problems:
            print("FROZEN: " + line, file=sys.stderr)
        return 1
    print("claim turns unchanged")
    again = reworded(before, after)
    if again:
        print("check again: %s" % ", ".join(again))
    return 0


if __name__ == "__main__":
    sys.exit(main())
