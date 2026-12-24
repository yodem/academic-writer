#!/usr/bin/env python3
"""Write last-run.json from the review folders of finished runs.

    collect_run.py --out LAST-RUN.json [--judgements JUDGED.json] [--about TEXT] NAME=FOLDER[,FOLDER ...] ...

NAME is an article of fixture/expected.json (planted, clean, book). FOLDER is a review folder of the run,
.academic-helper/reviews/<article>, with its events.jsonl; a book reviewed chapter by chapter has several.
A comment the second reader doubted gets the verdict "doubted", every other one "kept". The hashes are
those of the files as they are now, so collect before you change a prompt. Exit 2: nothing was written.
"""
import argparse
import datetime
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals" / "graders"))
import review_comments as grader  # noqa: E402

EXPECTED = Path(__file__).resolve().parent / "fixture" / "expected.json"
FIELDS = ("id", "reviewer", "kind", "category", "severity", "part", "p", "quote", "prefix", "suffix", "occurrence",
          "body", "replacement", "secondQuote")


def comments_of(folder):
    """The comments of one review folder as the reviewers made them."""
    found, doubted, seen = {}, set(), set()
    for line in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if event["id"] in seen:
            continue
        seen.add(event["id"])
        if event["type"] == "added" and event["comment"]["reviewer"] not in ("author", "editor"):
            found.setdefault(event["comment"]["id"], {k: event["comment"][k] for k in FIELDS if k in event["comment"]})
        elif event["type"] == "status" and event["status"] == "doubted":
            doubted.add(event["comment"])
    return [dict(c, verdict="doubted" if c["id"] in doubted else "kept") for c in found.values()]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Write last-run.json from the review folders of finished runs.")
    parser.add_argument("articles", nargs="+", metavar="NAME=FOLDER[,FOLDER]")
    parser.add_argument("--out", required=True)
    parser.add_argument("--judgements", help='JSON: {"planted": {"c-...": {"judged": "right", "reason": "..."}}}')
    parser.add_argument("--about", default="", help="plugin commit, models, anything a reader should know")
    args = parser.parse_args(argv)
    try:
        judged = json.loads(Path(args.judgements).read_text(encoding="utf-8")) if args.judgements else {}
        articles = {}
        for pair in args.articles:
            name, _, folders = pair.partition("=")
            rows = [c for folder in folders.split(",") for c in comments_of(Path(folder))]
            for comment in rows:
                comment.update(judged.get(name, {}).get(comment["id"], {}))
            articles[name] = {"comments": rows}
        run = {"v": 1, "date": datetime.date.today().isoformat(), "about": args.about,
               "files": grader.used_files(ROOT, grader.load(EXPECTED), EXPECTED.parent), "articles": articles}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, grader.Unusable) as error:
        print("cannot collect: %r" % error, file=sys.stderr)
        return 2
    Path(args.out).write_text(json.dumps(run, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(", ".join("%s: %d comments" % (n, len(a["comments"])) for n, a in articles.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
