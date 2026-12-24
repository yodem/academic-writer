Measure the reviewers on articles whose errors we planted ourselves. Everything in `fixture/` is invented: the people, the places, the works and the sources.

| File | What it is |
|---|---|
| `fixture/planted.md` | An article with 30 planted errors (9 logic, 5 flow, 5 Hebrew, 6 grammar, 5 proofreading) and 10 traps: correct passages that look wrong |
| `fixture/clean.md` | Another article, with no planted error |
| `fixture/book/` | Three chapters with 6 errors that show only when the chapters are read together, and 3 traps |
| `fixture/expected.json` | The answer key. Only the grader and the author of this eval read it; a reviewer, a second reader or a judge never does |

## 1. Set up (from the repository root)

Work in a project folder of its own, outside the repository, and give the files names that say nothing. No agent may read this repository's `evals/` folder.

```bash
RUN="$(mktemp -d)"; F=evals/review-comments/fixture
python3 evals/review-comments/make_docx.py "$RUN/article-a.docx" "$F/planted.md"
python3 evals/review-comments/make_docx.py "$RUN/article-b.docx" "$F/clean.md"
python3 evals/review-comments/make_docx.py "$RUN/book.docx" "$F"/book/chapter-*.md
echo "$RUN"
```

The last line makes the whole book one Word file. For a run with a file per chapter, call it once per chapter (`part-1.docx`, `part-2.docx`, `part-3.docx`).

## 2. Run the reviewers

Build the plugin from this branch, set up the project folder, and run `/academic-writer:write review` on each Word file with the logic, flow, Hebrew, grammar and proofreading reviewers and the second reader. Leave the citations reviewer out: the sources do not exist, so it has nothing to check. Stop before `write revise`; the grader reads what the reviewers said, not what revise did with it.

Run the book as one Word file, stop it in the middle, and continue it once.

## 3. Collect, judge, grade

Collect straight after the run, before any prompt changes, because this step records the hash of every prompt:

```bash
R="$RUN/.academic-helper/reviews"
python3 evals/review-comments/collect_run.py --out "$RUN/last-run.json" --about "plugin commit, models" \
  planted="$R"/article-a-* clean="$R"/article-b-* book="$R"/book-*
```

For a book reviewed per chapter, give its folders with commas between them: `book=folder1,folder2,folder3`.

Grade once. It fails and prints, under `needs_judgement`, the comments that found no planted error and touch no trap: every comment on the clean article is among them.

```bash
python3 evals/graders/review_comments.py "$RUN/last-run.json" evals/review-comments/fixture/expected.json --max-wrong-share 0.34 --min-recall 0.5 --min-book-recall 0.5
```

A separate judge, an agent that wrote none of the comments, or a person, reads the article and those comments. It is not told which reviewer wrote a comment, whether the second reader kept it, or what the answer key says. For each comment it writes one word and one line of reason:

- `right`: the problem is really there, and a careful editor would want to know;
- `wrong`: the problem is not there, or the proposed change would make the text worse or change its meaning;
- `taste`: neither; another good editor would leave the passage alone.

Save the answers as `{"planted": {"c-...": {"judged": "wrong", "reason": "..."}}, "clean": {...}, "book": {...}}`, collect again with `--judgements` and that file and with `--out evals/review-comments/last-run.json`, and grade that file with the same command. If a prompt was changed in the meantime, the hashes would be wrong: run the reviewers again instead.

Read `found_by` in the report as well. A match says that a comment stands on the right passage with an accepted category, not that it says the right thing. If it speaks of something else, judge it `wrong` in the judgements file: a comment judged wrong finds nothing.

## 4. What the grader checks

- **Recall**: the share of planted errors that were found, for each reviewer by itself (an error belongs to one reviewer, and counts also when a neighbour named in the answer key found it). `before` counts every comment, `after` only those the second reader kept. The floor is on `after`.
- **Wrong share**: of the comments shown to the author, those judged wrong and those on a trap. The limit holds for each reviewer by itself.
- **Book recall**: the same as recall, for the 6 errors of the book together.
- **Taste share** and **comments per 1,000 words** are reported and have no floor. Notes on what to keep are counted apart and are not graded.

Exit 1: a floor was missed, a judgement is missing, or a prompt, agent or article changed since the run. Exit 2: the input cannot be used.

## 5. The shape of last-run.json

```json
{
 "v": 1,
 "date": "2026-01-31",
 "about": "plugin commit, models",
 "files": {"src/agents/logic-reviewer.md": "sha256 of the file, line endings as \\n"},
 "articles": {
  "planted": {"comments": [
   {"id": "c-0123456789ab", "reviewer": "logic", "kind": "problem", "category": "overclaim", "severity": "high",
    "part": "body", "p": 12, "quote": "...", "prefix": "...", "suffix": "...", "occurrence": 1, "body": "...",
    "secondQuote": {"part": "body", "p": 3, "quote": "..."},
    "verdict": "kept", "judged": "right", "reason": "..."}]},
  "clean": {"comments": []},
  "book": {"comments": []}
 }
}
```

`files` holds every reviewer agent, the second reader, every reviewer prompt and the articles. A comment has the fields of the comment store (`src/schemas/review-comment.schema.json`), plus `verdict` (`kept` or `doubted`) and, where one is needed, `judged` and `reason`. Its place is found by its quote, helped by `prefix` and `suffix`; `p` is not used. A second run of the same article can stand beside the first under another name with `"fixture": "book"`.

## 6. Check a whole run

One more run goes to the end, on any article: all six reviewers, one comment added by the author in Word, and `write revise`, with no suggestion accepted. Then:

```bash
python3 tests/check_review_run.py <project folder>
```

It fails unless rejecting every suggestion gives the original text, every comment has an outcome, the author's own included, and each of the six reviewers ran or is recorded as not run with a reason.
