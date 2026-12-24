#!/usr/bin/env python3
"""Score the reviewers' comments on articles with planted errors.

    review_comments.py LAST-RUN.json EXPECTED.json --max-wrong-share X --min-recall X --min-book-recall X

The shapes of both files are in evals/review-comments/prompt.md.

A comment finds a planted error when one of its places overlaps one of the error's quotes and the error
accepts its reviewer, or its reviewer and category. One comment finds at most one error and an error is
found once. Every other comment needs a judgement (right, wrong or taste, with a reason), except a
comment on a trap, a correct passage that looks wrong: that one is wrong by definition. A comment that
overlaps an error but was judged wrong does not find it.

"Before" counts every comment, "after" only those the second reader kept: the ones the author sees.
The floors are checked on "after", for each reviewer by itself, and for the book as a whole.

Exit 1: a floor was missed, a judgement is missing, or a prompt, agent or article changed since the run.
Exit 2: the input cannot be used.
"""
import argparse
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = Path("src/schemas/review-comment.schema.json")
PROMPTS = ("src/agents/*-reviewer.md", "src/agents/comment-checker.md", "src/cli/src/prompts/review-*.md")
JUDGED = ("right", "wrong", "taste")
KINDS = ("article", "clean", "book")


class Unusable(Exception):
    """The run or the answer key cannot be scored."""


def need(condition, message):
    if not condition:
        raise Unusable(message)


# ---------------------------------------------------------------- the texts

def plain(markdown):
    """The words of the article as Word shows them: no heading marks, no note marks."""
    text = unicodedata.normalize("NFC", markdown.replace("\r\n", "\n"))
    text = re.sub(r"(?m)^(#+[ \t]+|\[\^[^\]]+\]:[ \t]*)", "", text)
    return re.sub(r"\[\^[^\]]+\]", "", text)


def fold(text):
    """Letters and digits only: a changed quotation mark, dash or space never moves a place."""
    return "".join(c for c in unicodedata.normalize("NFC", text).casefold() if c.isalnum())


def find_all(text, part):
    found, at = [], text.find(part)
    while at >= 0:
        found.append(at)
        at = text.find(part, at + 1)
    return found


def spans_of(place, folded):
    """Where a comment sits. The text around the quote decides between several appearances of it."""
    before, quote, after = (fold(place.get(k) or "") for k in ("prefix", "quote", "suffix"))
    for left, right in ((before, after), ("", "")):
        key = left + quote + right
        starts = [at + len(left) for at in find_all(folded, key)] if key else []
        if starts:
            # a quote of marks only has no letters: it touches the letter on each side
            return [(s, s + len(quote)) if quote else (s - 1, s + 1) for s in starts]
    return []


def overlap(spans, others):
    return any(a < d and c < b for a, b in spans for c, d in others)


def read_article(folder, article):
    text = "\n".join(plain((folder / name).read_text(encoding="utf-8")) for name in article["files"])
    return text, fold(text)


# ---------------------------------------------------------------- the answer key

def check_expected(expected, folder, contract):
    """Every reason the answer key does not fit its articles."""
    problems, ids = [], set()
    categories = contract["$defs"]["categories"]
    for name, article in expected["articles"].items():
        if article["kind"] not in KINDS:
            problems.append("%s: unknown kind %s" % (name, article["kind"]))
        text, folded = read_article(folder, article)
        taken = []
        rows = [(e["id"], q) for e in article["errors"] for q in e["quotes"]] + [(t["id"], t["quote"]) for t in article["traps"]]
        for item, quote in rows:
            count = len(find_all(text, unicodedata.normalize("NFC", quote)))
            if count != 1:
                problems.append("%s: the quote of %s stands %d times in the text, not once: %s" % (name, item, count, quote))
                continue
            hits = find_all(folded, fold(quote))
            if len(hits) != 1:
                problems.append("%s: without its marks the quote of %s is not unique: %s" % (name, item, quote))
                continue
            span = [(hits[0], hits[0] + len(fold(quote)))]
            problems += ["%s: the quotes of %s and %s overlap" % (name, other, item) for other, there in taken if overlap(span, there)]
            taken.append((item, span))
        for item in article["errors"] + article["traps"]:
            if item["id"] in ids:
                problems.append("the id %s is used twice" % item["id"])
            ids.add(item["id"])
        for error in article["errors"]:
            owners = {pair.split("/")[0] for pair in error["accept"]}
            if not error["quotes"] or not error["answer"] or error["reviewer"] not in owners:
                problems.append("%s needs a quote, an answer and its own reviewer among the accepted" % error["id"])
            for pair in error["accept"]:
                reviewer, _, category = pair.partition("/")
                if reviewer not in categories or (category and category not in categories[reviewer]["enum"]):
                    problems.append("%s accepts %s, which is not in the contract" % (error["id"], pair))
    return problems


# ---------------------------------------------------------------- the prompts of the run

def digest(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def used_files(root, expected, folder):
    """Every prompt, agent and article of a run, with its hash."""
    paths = {p for pattern in PROMPTS for p in root.glob(pattern)}
    paths |= {folder / name for article in expected["articles"].values() for name in article["files"]}
    return {p.resolve().relative_to(root.resolve()).as_posix(): digest(p) for p in sorted(paths)}


def changed_files(recorded, root, expected, folder):
    now = used_files(root, expected, folder)
    for name in recorded:
        if name not in now and (root / name).is_file():
            now[name] = digest(root / name)
    return sorted(n for n in set(now) | set(recorded) if now.get(n) != recorded.get(n))


# ---------------------------------------------------------------- the score

def accepts(error, comment):
    return comment["reviewer"] in error["accept"] or "%s/%s" % (comment["reviewer"], comment["category"]) in error["accept"]


def most_found(pairs):
    """Give each error its own comment so that as many errors as possible are found. {error: comment}"""
    owner = {}

    def give(comment, seen):
        for error in pairs[comment]:
            if error not in seen:
                seen.add(error)
                if error not in owner or give(owner[error], seen):
                    owner[error] = comment
                    return True
        return False

    for comment in pairs:
        give(comment, set())
    return owner


def check_comment(comment, where, categories):
    need(isinstance(comment, dict), "%s: a comment is not an object" % where)
    where = "%s, comment %s" % (where, comment.get("id"))
    for field in ("id", "reviewer", "category", "quote", "body", "verdict"):
        need(isinstance(comment.get(field), str), "%s: %s is missing" % (where, field))
    reviewer = comment["reviewer"]
    need(reviewer in categories and reviewer not in ("author", "editor"), "%s: %s is not a reviewer" % (where, reviewer))
    need(comment["category"] in categories[reviewer]["enum"], "%s: %s is not a category of %s" % (where, comment["category"], reviewer))
    need(comment["verdict"] in ("kept", "doubted"), "%s: verdict must be kept or doubted" % where)
    need(comment.get("kind", "problem") in ("problem", "keep"), "%s: unknown kind" % where)
    need(comment.get("judged") is None or comment["judged"] in JUDGED, "%s: judged must be %s" % (where, ", ".join(JUDGED)))


def grade_article(name, comments, article, folder, categories):
    text, folded = read_article(folder, article)
    errors = {e["id"]: (e, [s for q in e["quotes"] for s in spans_of({"quote": q}, folded)]) for e in article["errors"]}
    traps = {t["id"]: spans_of({"quote": t["quote"]}, folded) for t in article["traps"]}
    rows, ids = [], set()
    for comment in comments:
        check_comment(comment, name, categories)
        need(comment["id"] not in ids, "%s: comment %s is there twice" % (name, comment["id"]))
        ids.add(comment["id"])
        spans = spans_of(comment, folded)
        need(spans, "%s: the quote of comment %s is not in the article" % (name, comment["id"]))
        second = comment.get("secondQuote")
        if second:
            more = spans_of(second, folded)
            need(more, "%s: the second quote of comment %s is not in the article" % (name, comment["id"]))
            spans = spans + more
        row = {"id": comment["id"], "reviewer": comment["reviewer"], "shown": comment["verdict"] == "kept",
               "keep": comment.get("kind", "problem") == "keep", "errors": [], "traps": [], "outcome": None}
        rows.append(row)
        if row["keep"]:
            continue
        judged = comment.get("judged")
        if judged != "wrong":
            row["errors"] = [i for i, (error, there) in errors.items() if accepts(error, comment) and overlap(spans, there)]
        row["traps"] = [] if row["errors"] else [i for i, there in traps.items() if overlap(spans, there)]
        if row["errors"]:
            row["outcome"] = "found"
        elif row["traps"]:
            row["outcome"] = "wrong"
        elif judged and str(comment.get("reason") or "").strip():
            row["outcome"] = judged
    found = {}
    for stage, chosen in (("before", [r for r in rows if r["errors"]]), ("after", [r for r in rows if r["errors"] and r["shown"]])):
        found[stage] = most_found({r["id"]: r["errors"] for r in chosen})
    return {"rows": rows, "found": found, "errors": article["errors"], "words": len(text.split())}


def share(part, whole):
    return round(part / whole, 3) if whole else 0.0


def recall(graded, errors_of):
    out = {}
    pairs = [(g, e["id"]) for g in graded for e in errors_of(g)]
    for stage in ("before", "after"):
        out[stage] = share(sum(i in g["found"][stage] for g, i in pairs), len(pairs))
    out["planted"] = len(pairs)
    out["missed"] = [i for g, i in pairs if i not in g["found"]["after"]]
    return out


def report(graded, kinds):
    names = sorted({r["reviewer"] for g in graded.values() for r in g["rows"]} | {e["reviewer"] for g in graded.values() for e in g["errors"]})
    words = sum(g["words"] for g in graded.values())
    articles = [g for n, g in graded.items() if kinds[n] != "book"]
    out = {"words": words, "reviewers": {}}
    for name in names:
        mine = [r for g in graded.values() for r in g["rows"] if r["reviewer"] == name]
        problems = [r for r in mine if not r["keep"]]
        shown = [r for r in problems if r["shown"]]

        def count(rows, outcome):
            return sum(r["outcome"] == outcome for r in rows)

        out["reviewers"][name] = {
            "recall": recall(articles, lambda g: [e for e in g["errors"] if e["reviewer"] == name]),
            "comments": {"before": len(problems), "after": len(shown)},
            "wrong_share": {"before": share(count(problems, "wrong"), len(problems)), "after": share(count(shown, "wrong"), len(shown))},
            "taste_share": share(count(shown, "taste"), len(shown)),
            "right_not_planted": count(shown, "right"),
            "on_traps": sorted({t for r in shown for t in r["traps"]}),
            "per_1000_words": round(1000 * len(shown) / words, 2),
            "keep_notes": sum(r["keep"] and r["shown"] for r in mine),
        }
    books = {n: recall([g], lambda g: g["errors"]) for n, g in graded.items() if kinds[n] == "book"}
    out["books"] = books
    # which comment found which error, so that a person can check it
    out["found_by"] = {n: g["found"]["after"] for n, g in graded.items()}
    return out


def misses(result, args):
    out = []
    for name, r in result["reviewers"].items():
        if r["recall"]["planted"] and r["recall"]["after"] < args.min_recall:
            out.append("%s found %.2f of its planted errors, below %.2f" % (name, r["recall"]["after"], args.min_recall))
        if r["wrong_share"]["after"] > args.max_wrong_share:
            out.append("%.2f of the comments of %s are wrong, above %.2f" % (r["wrong_share"]["after"], name, args.max_wrong_share))
    for name, r in result["books"].items():
        if r["after"] < args.min_book_recall:
            out.append("%s: %.2f of the errors across chapters were found, below %.2f" % (name, r["after"], args.min_book_recall))
    return out


def load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise Unusable("cannot read %s: %s" % (path, error))
    need(isinstance(data, dict), "%s is not a JSON object" % path)
    return data


def grade(args):
    root, folder = Path(args.root), Path(args.expected).resolve().parent
    run, expected, contract = load(args.last_run), load(args.expected), load(root / CONTRACT)
    try:
        faults = check_expected(expected, folder, contract)
    except (KeyError, TypeError, AttributeError, OSError) as error:
        raise Unusable("the answer key is damaged: %r" % error)
    need(not faults, "the answer key does not fit its articles:\n  " + "\n  ".join(faults))
    need(run.get("v") == 1 and isinstance(run.get("files"), dict) and run["files"] and isinstance(run.get("articles"), dict),
         "last-run.json needs v 1, files and articles")
    graded, kinds = {}, {}
    for name, entry in run["articles"].items():
        need(isinstance(entry, dict) and isinstance(entry.get("comments"), list), "%s: comments is missing" % name)
        article = expected["articles"].get(entry.get("fixture", name))
        need(article, "%s is not an article of the answer key" % name)
        graded[name] = grade_article(name, entry["comments"], article, folder, contract["$defs"]["categories"])
        kinds[name] = article["kind"]
    covered = {entry.get("fixture", name) for name, entry in run["articles"].items()}
    absent = sorted(set(expected["articles"]) - covered)
    need(not absent, "the run has no comments list for: " + ", ".join(absent))
    result = report(graded, kinds)
    result["needs_judgement"] = {n: [r["id"] for r in g["rows"] if not r["keep"] and r["outcome"] is None] for n, g in graded.items()}
    result["changed_files"] = changed_files(run["files"], root, expected, folder)
    problems = misses(result, args)
    problems += ["%s: no judgement with a reason for %s" % (n, ", ".join(ids)) for n, ids in result["needs_judgement"].items() if ids]
    if result["changed_files"]:
        problems.append("changed since the run, so run it again: " + ", ".join(result["changed_files"]))
    return result, problems


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Score the reviewers' comments on articles with planted errors.")
    parser.add_argument("last_run")
    parser.add_argument("expected")
    for name in ("--max-wrong-share", "--min-recall", "--min-book-recall"):
        parser.add_argument(name, type=float, required=True)
    parser.add_argument("--root", default=str(ROOT), help="the repository whose prompts the run used")
    args = parser.parse_args(argv)
    try:
        result, problems = grade(args)
    except Unusable as error:
        print("cannot grade: %s" % error, file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=1))
    for problem in problems:
        print("FAIL: " + problem, file=sys.stderr)
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())
