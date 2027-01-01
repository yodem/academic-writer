# Academic Writer — Edit Article

Revise an existing article, or selected passages from it, with the `aw edit` command. This skill is for changes that span several passages or the whole article (tone, structure, evidence). For one focused section, hand off to `/academic-writer:write edit-section`.

## 1. Understand the change

0. Choose the run ID for this edit now (the run ID rule is below, under the edit step). Then record the run before anything else:

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --project-dir "$PWD" --data-dir "${CLAUDE_PLUGIN_DATA}" activity start --flow edit --run-id <run-id>
sh "${CLAUDE_PLUGIN_ROOT}/bin/aw-python" "${CLAUDE_PLUGIN_ROOT}/scripts/home.py" --data-dir "${CLAUDE_PLUGIN_DATA}" register --path "$PWD" --type project
```

`activity start` writes its opening line once per run, so it is safe to repeat. If `home.py register` says no home folder is set, skip it and tell the researcher once.

1. Read the target article. If the author named no file, list `articles/*.md` and ask which one.
2. If the author has not said what should change, ask in plain words, for example: "What would you like to change: the tone, the order of the argument, a specific passage, or the sources used?"
3. Keep every claim and citation the author did not ask to change. The citations were verified by the auditor; rewriting them casually would undo that check.

## 2. Run the edit

First see whether the article has a Word file. Once it does, the Word file is the article:

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" suggest text \
  --article <article> --out .academic-helper/runs/<run-id>/edit-old.md
```

- `"word"` names a file: use `edit-old.md` unchanged as `<text-file>`. It holds the current text, footnote marks as `[^w1]`. To edit only part of a long article, run the command again with `--range <from>-<to>` (paragraph numbers, listed in `edit-old.md.map.json`).
- `"word"` is null: there is no Word file yet; save the text the author chose to `<text-file>` yourself.
- `"choose": true`: the file the author named is not the latest one of the review. Ask with AskUserQuestion which one holds, naming both ("The latest file of the review" / "The file I named"), and run the same command again with `--take current` or `--take given`. Never choose for them; when `currentIsThere` is false the latest file has to be put back in its place before it can be used.
- Exit 3: the Word file is open. Ask the author to save and close it, then run it again.

Save the instruction to a temporary file inside the project (never outside it), then run. `aw edit` records its own `edit` step, so do not bracket it by hand:

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" edit \
  --text-file <text-file> --instruction-file <instruction-file> --lang <he|en> --run <run-id> --out <output-file>
```

- Choose one run ID for this edit, e.g. `edit-ashkenazi-creation-20261015-1430` (a short English label, then the date and time). Use only Latin letters, digits and hyphens: transliterate a Hebrew title or use a short English label, because the library refuses any other character in an id. Use the same `<run-id>` for the auditor.
- For a one-line instruction you may pass `--instruction <text>` instead of `--instruction-file`.
- Take the language from `.academic-helper/profile.md` (`targetLanguage`); ask the author if it is missing.
- The command prints `{"revised_text":"...","facts":{"changed":...,"differences":[...]}}` and, with `--out`, writes the output file. `facts` is a comparison by code of the numbers, Hebrew-letter years, quotations and citation marks of the old and new text. Tell the author every difference it lists. Whether the citation audit runs: **always when `facts.changed` is true**. When it is false, run it only if the meaning of a claim changed (the code does not see a dropped "not" or a number written as a word).

## 3. Check and apply

**With a Word file** (`"word"` was not null): do not replace or rewrite anything yourself. If the rule on `facts` above calls for the citation audit, audit first (the auditor call described in item 2 of the list below), with `PARAGRAPH_INDEX` counting the paragraphs of `<output-file>` from 0 (footnote definition lines are not paragraphs), and save the auditor's answer exactly as returned to `.academic-helper/runs/<run-id>/audit-edit.json`. Correct FAIL or PARTIAL paragraphs in `<output-file>` and audit again. Then turn the difference into suggestions:

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/aw" --data-dir "${CLAUDE_PLUGIN_DATA}" --project-dir "$PWD" suggest compare \
  --article <article> --old .academic-helper/runs/<run-id>/edit-old.md --new <output-file> --instruction-file <instruction-file>
```

Add `--audit .academic-helper/runs/<run-id>/audit-edit.json` when there was an audit: its notes become comments, and wording it failed is left out. Tell the author to open the file named in `word`, where each change is a suggestion to accept or reject, and tell them every entry of `notApplied` in plain words. The Markdown copy of the article is not updated.

**Without a Word file:**

1. Show the author what changed (a short before/after of each changed passage) before you replace anything in their article.
2. If the rule on `facts` above calls for the citation audit, send the whole edited unit to the `auditor` agent in one single batched call covering every paragraph, with `runId: <run-id>` (the `--run` value used for `aw edit`) in the prompt. The auditor is the plugin's only hard gate for citations, so it must see edited facts before they are accepted.
3. Commit the auditor's `taggedText` for PASS paragraphs only. Correct FAIL or PARTIAL paragraphs and audit them again before accepting them. When the answer is not readable JSON or leaves out a paragraph, run the same audit again, once, without changing the text; a paragraph that still has no verdict was not checked, so tell the author and do not commit it.
4. Tell the author which passages changed and whether any paragraph still carries a `[NEEDS REVIEW: ...]` tag they should check by hand.

Finally, end the run: `"${CLAUDE_PLUGIN_ROOT}/bin/aw" --project-dir "$PWD" --data-dir "${CLAUDE_PLUGIN_DATA}" activity end --run-id <run-id> --exit OK`. If the edit or the auditor check failed and you stop, use `--exit ERROR` instead. Ending a run that `aw edit` already ended is a no-op.

