# Citation check: does it catch a wrong citation?

Runs the plugin's real auditor (`src/agents/auditor.md`) over paragraphs whose errors are known. The paragraphs cite real
texts, in Hebrew and English. Some are right; the others carry one planted error: a changed or spliced quotation, a wrong
page, number or speaker, a dropped condition, a rejected view given as the conclusion, and so on. It uses your Claude
allowance: about 1 dollar and 1 minute for the short set.

```bash
npm run build
python3 evals/citation-audit/run.py --jobs 6
python3 evals/graders/citation_audit.py evals/citation-audit/last-run.json --strict
```

Long paragraphs with about six citations each, one wrong at most, where the auditor has the most to do:

```bash
python3 evals/citation-audit/run.py --cases evals/citation-audit/fixture/long-cases.json --out /tmp/long.json --jobs 8 --runs 2
python3 evals/graders/citation_audit.py /tmp/long.json --expected evals/citation-audit/fixture/long-expected.json --strict
```

- A planted error counts as caught only on `FAIL` or `PARTIAL`. No verdict, or two, is a miss.
- `unusable answers` counts audits that ended without the JSON block. It must be 0: then a whole section has no verdict.
- The auditor never sees `expected.json`. Web search is off, so a run depends only on the fixture.
- The errors were planted by hand. Real errors can be subtler, and a source that is not in the library is not covered here.

## The texts

`fixture/pages/` holds short parts of each work, with its edition and licence in the file. Bavli Gittin 60a–61b, Bavli Kiddushin
34a–35b and Mishneh Torah, Laws of Repentance 1–5 are from Hebrew Wikisource through Sefaria, under
[CC BY-SA](https://creativecommons.org/licenses/by-sa/3.0/); Genesis, Isaiah and Friedländer's 1903 translation of the Guide
for the Perplexed are in the public domain.
