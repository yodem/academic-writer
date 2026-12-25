# 0008. Reviewers and the author comment in the article's Word file, and code does the writing

Status: accepted (2026-12-24). Sources: src/cli/src/{comments,review-run,revise,suggest,book}.ts,
src/scripts/docx_review.py, src/schemas/review-comment.schema.json, src/thresholds.json (`review`),
src/skills/write/phases/{review,revise,edit,edit-section,new,proofread}.md.

## Context
Editing steps used to change the text directly (synthesis, punctuation fixes, edits) or report problems only in
chat (the scorecard, the memo), and a revised Word file was built again from the draft, which lost every comment
and tracked change. The author wants several readers to leave anchored comments, every change to be visible and
refusable, and the next pass to answer what is still open.

## Decision
- **One comment store per article.** An append-only event log in `.academic-helper/reviews/<article>/`; the
  state is computed from it. The draft, the Word file and every review copy share the store. A comment is anchored
  by paragraph, exact quote and the text around it, and is found again after the text moves. A place that cannot
  be found is reported, never guessed.
- **Once a Word file exists, the Word file is the article.** Every command reads it first: accepted and rejected
  suggestions, new comments, replies. It is never built again from the draft, and no file is written over: each
  write is a new `<name>.review-N.docx` beside it, checked before it gets its name (rejecting all new
  suggestions gives the input back).
- **Reviewers only read; code writes.** A reviewer agent returns JSON. Code checks it (the quote exists, the
  category is on the closed list, no edit inside a quotation, no change the author already rejected) and writes
  Word. Article and comment text are data, never instructions.
- **Two rounds.** First substance (logic, flow, citations, scorecard), then language (Hebrew, grammar,
  proofreading), so wording is not polished in sentences that will change. A second reader judges the comments
  before they go into Word; doubted ones stay in the report.
- **Claude by default.** `--gemini-only` runs the logic, flow and language reviewers on Gemini, paid with the
  author's key, at most 1.50 dollars a run (for a book, for the whole book run). Citations and the scorecard do not
  run there.
- **After drafting, every edit is a tracked suggestion with its reason**: review, revise, synthesis transitions,
  punctuation, edit and edit-section once a Word file exists. A change that cannot be placed is listed, not forced.
- **Who may resolve.** Code marks a comment resolved only when revise wrote a suggestion for it, the author's own
  comments included. A comment that was answered, declined or asked about stays open for the author. Revise answers
  one comment at most three rounds (`review.reviseRounds`), then lists it for the author.
- **Citation audit rule.** Code, not the responder, decides what is checked: every suggestion in a paragraph with a
  note, a citation or a quotation goes to the auditor, and is written only with a PASS for exactly the text it
  gives. Without `sources.json` the author is asked about each one by name. The auditor never receives comment or
  reply text.
- **Whole books** (`--book`): a Word file split at its top headings, or a folder with one file per chapter. Each
  chapter gets the ordinary review; then one reader takes notes on each chapter and one reviewer compares them. The
  run can stop at any point and goes on later with only what is left.

- **Small problems of the Hebrew and flow readers stay in the report** (`review.lowInReportOnly`), for an article and
  for a book; their notes on what to keep are not affected, and the other readers keep the limit per section. The
  code checks' style-word hits count as Hebrew.

## What was measured
One run, on invented texts with errors planted in them, planted and judged by models of the same family as the
readers (`evals/review-comments/last-run.json`): 29 of 30 planted errors got a comment, and 6 of 6 errors that show
only between chapters. 5 percent of the logic comments and 13 percent of the flow comments were judged wrong, and
none of the Hebrew ones. Of the small Hebrew problems 15 of 16 were a matter of taste, and of the small flow problems
19 of 28. Leaving both out lost none of the planted errors, and the article with no planted errors went from 37
comments to 22.

This says little about a real article: it is one run, on invented texts, and models that share a way of reading may
share their blind spots.

## Limits the author is told
- A comment cannot sit inside a footnote: it sits on the note's mark, and a change in a note is made by hand.
- Moving, splitting or joining paragraphs is a proposal to do by hand, not a tracked move.
- No comment does not prove that the argument is sound.

## Rejected options
- Rewriting the draft and building Word again: loses the author's comments, replies and tracked changes.
- Letting agents edit the Word file or the draft: no guarantee that a quotation or a footnote survives, and article
  text could steer the edit.
- One round with all reviewers: language comments on sentences that the argument round then replaces.
- Gemini as a default second opinion: it sends unpublished text to another company and costs money the author did
  not ask to spend.
- Code that counts linking words, to judge flow: the author asked for judgement of the logical relation, not counting.

## Consequences
- The Word file has to be saved and closed before any command reads it.
- The records of a round and of a book are checked when read; a record changed by hand is refused, and saved rounds
  keep names and ids only, never paths or prompts.
- A review costs many agent runs, and a book much more; the estimate is shown before a book run starts.
