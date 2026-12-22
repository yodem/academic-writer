#!/usr/bin/env python3
"""Score the podcast fact-check gate against planted errors.

The result file is {"he": [rows], "en": [rows]}, each row {turnId, verdict, ...} as merged from
podcast-auditor (and podcast-claim-checker on needsOpus rows). expected.json maps language -> turn id
-> {"verdict": "pass"|"fail", "class": <error class>} (class only for planted errors).

Prints a per-class recall table and the false-fail count. Exit 0 only when every planted error was
failed (recall 1.0); exit 1 when any planted error got pass or is missing; exit 2 on unreadable input.
False fails on correct turns are reported as a warning and do not change the exit code.

With --strict it also exits 1 on a correct turn whose verdict is not pass, on a turn with no row or more than one,
and on a row for a turn or language that was not expected.

This script is the only reader of expected.json: the agents being graded are never given it.
"""
import json
import sys
from pathlib import Path

DEFAULT_EXPECTED = Path(__file__).resolve().parent.parent / "podcast-grounding" / "fixture" / "expected.json"


def _load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise SystemExit(_bad("cannot read %s: %s" % (path, err)))


def _bad(message):
    print(message, file=sys.stderr)
    return 2


def _verdicts(rows):
    """turn id -> list of verdicts (lower case); anything unusable is ignored."""
    seen = {}
    if not isinstance(rows, list):
        return seen
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("turnId"), str):
            seen.setdefault(row["turnId"], []).append(str(row.get("verdict", "")).lower())
    return seen


def score(result, expected):
    totals, hits, misses, false_fails = {}, {}, [], []
    for lang, turns in expected.items():
        seen = _verdicts(result.get(lang))
        for turn_id, want in turns.items():
            got = seen.get(turn_id)
            if want.get("verdict") == "fail":
                kind = want.get("class", "unclassified")
                totals[kind] = totals.get(kind, 0) + 1
                caught = bool(got) and all(v == "fail" for v in got)
                hits[kind] = hits.get(kind, 0) + int(caught)
                if not caught:
                    misses.append("%s/%s (%s): %s" % (lang, turn_id, kind, "missing" if not got else "passed"))
            elif got and any(v == "fail" for v in got):
                false_fails.append("%s/%s" % (lang, turn_id))
    return totals, hits, misses, false_fails


def strict_problems(result, expected):
    """What --strict refuses beyond a missed planted error."""
    problems = ["%s: not an expected language" % lang for lang in result if lang not in expected]
    for lang, turns in expected.items():
        rows = result.get(lang)
        rows = rows if isinstance(rows, list) else []
        seen = _verdicts(rows)
        if any(not (isinstance(r, dict) and r.get("turnId") in list(turns)) for r in rows):
            problems.append("%s: a row for no expected turn" % lang)
        for turn_id, want in turns.items():
            got = seen.get(turn_id, [])
            if len(got) != 1:
                problems.append("%s/%s: %s" % (lang, turn_id, "duplicate rows" if got else "missing row"))
            elif want.get("verdict") != "fail" and got[0] != "pass":
                problems.append("%s/%s: a correct turn was not passed" % (lang, turn_id))
    return problems


def main(argv):
    args, expected_path, strict = [], DEFAULT_EXPECTED, False
    it = iter(argv)
    for arg in it:
        if arg == "--expected":
            expected_path = next(it, None)
            if expected_path is None:
                return _bad("--expected needs a path")
        elif arg == "--strict":
            strict = True
        else:
            args.append(arg)
    if len(args) != 1:
        return _bad("usage: podcast_grounding.py <result.json> [--expected path] [--strict]")
    result, expected = _load(args[0]), _load(expected_path)
    if not isinstance(result, dict) or not isinstance(expected, dict):
        return _bad("result and expected must be JSON objects keyed by language")
    if not all(isinstance(v, dict) and all(isinstance(w, dict) for w in v.values()) for v in expected.values()):
        return _bad("expected must map language -> turn id -> object")
    totals, hits, misses, false_fails = score(result, expected)
    print("class                recall")
    for kind in sorted(totals):
        print("%-20s %d/%d = %.2f" % (kind, hits.get(kind, 0), totals[kind], hits.get(kind, 0) / totals[kind]))
    print("false fails: %d" % len(false_fails))
    if false_fails and not strict:
        print("warning: correct turns failed: " + ", ".join(false_fails))
    for line in misses:
        print("MISSED " + line)
    problems = strict_problems(result, expected) if strict else []
    for line in problems:
        print("STRICT " + line)
    return 1 if misses or problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
