<!-- Eval availability is not yet confirmed; use the repo e2e runner if `claude plugin eval` is unavailable. -->
Run the podcast fact-check gate over both fixture episodes, `fixture/episode-he.json` and `fixture/episode-en.json`, using `fixture/evidence.json` as the evidence and `fixture/pages/` as the page text for `aw library read`.

For each episode:
1. Run `podcast-auditor` once per segment, with all of that segment's turns in one batch.
2. Run `podcast-claim-checker` on every row the auditor marked `needsOpus: true`, and replace that row with the checker's verdict.
3. Merge all rows for the episode.

Save the merged rows to `evals/podcast-grounding/last-run.json` as `{"he": [rows], "en": [rows]}`, each row `{turnId, verdict, needsOpus, reason, supportQuote, page}`.

Command grader: `python3 evals/graders/podcast_grounding.py evals/podcast-grounding/last-run.json`
