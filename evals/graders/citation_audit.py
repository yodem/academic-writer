#!/usr/bin/env python3
"""Score the citation auditor against planted errors.

    python3 evals/graders/citation_audit.py <run.json> [--expected FILE] [--strict]

A planted error counts as caught only when its verdict is FAIL or PARTIAL (neither reaches the article unmarked).
A missing or repeated verdict is not a catch. A correct paragraph that did not get PASS is a false alarm.
Exit 0, or with --strict 1 when an error was missed; 2 on unreadable input. This is the only reader of expected.json.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

DEFAULT = Path(__file__).resolve().parent.parent / "citation-audit" / "fixture" / "expected.json"


def score(rows, expected):
    """-> per-class [caught, total], missed cases, false alarms, number of correct paragraphs judged"""
    kinds, missed, alarms, right = {}, [], [], 0
    for row in rows:
        prefix = row["unit"] + "/"
        got = Counter()
        verdict, note = {}, {}
        for result in row.get("results") or []:
            if isinstance(result, dict):
                key = "%s%s" % (prefix, result.get("paragraphIndex"))
                got[key] += 1
                verdict[key], note[key] = str(result.get("verdict", "")).upper(), str(result.get("feedback") or "")
        for key, want in expected.items():
            if not key.startswith(prefix):
                continue
            usable = got[key] == 1
            if want["verdict"] == "fail":
                tally = kinds.setdefault(want["class"], [0, 0])
                tally[1] += 1
                if usable and verdict[key] in ("FAIL", "PARTIAL"):
                    tally[0] += 1
                else:
                    missed.append((row.get("run", 1), key, want["class"], verdict.get(key, "no verdict"), want.get("why", "")))
            else:
                right += 1
                if not usable or verdict[key] != "PASS":
                    alarms.append((row.get("run", 1), key, verdict.get(key, "no verdict"), note.get(key, "")))
    return kinds, missed, alarms, right


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path)
    parser.add_argument("--expected", type=Path, default=DEFAULT)
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--quiet", action="store_true", help="totals only, so that a held-out set stays unseen")
    options = parser.parse_args(argv)
    try:
        rows = json.loads(options.run.read_text(encoding="utf-8"))
        expected = json.loads(options.expected.read_text(encoding="utf-8"))
        kinds, missed, alarms, right = score(rows, expected)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print("cannot score: %s" % error, file=sys.stderr)
        return 2
    caught, total = sum(k[0] for k in kinds.values()), sum(k[1] for k in kinds.values())
    print("caught %d of %d planted errors; %d false alarms on %d correct paragraphs" % (caught, total, len(alarms), right))
    if not options.quiet:
        for kind in sorted(kinds):
            print("  %-20s %d/%d" % (kind, *kinds[kind]))
        for run, key, kind, verdict, why in missed:
            print("MISSED run %s %s (%s): %s; %s" % (run, key, kind, verdict, why))
        for run, key, verdict, note in alarms:
            print("FALSE ALARM run %s %s: %s; %s" % (run, key, verdict, note[:400]))
    return 1 if options.strict and missed else 0


if __name__ == "__main__":
    sys.exit(main())
