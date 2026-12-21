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
or changed in its text or claims. Framing and question turns may change freely.
Exit codes: 0 fine, 1 a claim turn changed (freeze-check), 2 bad arguments or unreadable input.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Sequence


class InputError(Exception):
    pass


def _load(path: str) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        raise InputError("Cannot read %s: %s" % (path, exc))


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


def claim_turns(episode: Any) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for seg in (episode.get("segments") or []) if isinstance(episode, dict) else []:
        for turn in seg.get("turns") or []:
            if turn.get("kind") == "claim":
                out[str(turn.get("id"))] = {"text": turn.get("text"), "claims": turn.get("claims")}
    return out


def freeze_diff(before: Any, after: Any) -> List[str]:
    a, b = claim_turns(before), claim_turns(after)
    problems = ["claim turn %s was removed or is no longer a claim" % tid for tid in a if tid not in b]
    problems += ["claim turn %s was added" % tid for tid in b if tid not in a]
    problems += ["claim turn %s changed" % tid for tid in a if tid in b and a[tid] != b[tid]]
    return problems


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
        problems = freeze_diff(_load(args.before), _load(args.after))
    except InputError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    if problems:
        for line in problems:
            print("FROZEN: " + line, file=sys.stderr)
        return 1
    print("claim turns unchanged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
